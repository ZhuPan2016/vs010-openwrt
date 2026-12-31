#!/usr/bin/env python3
"""Flash an OpenWrt UBI image to the Unicom VS010 while stock firmware runs.

Stock keeps two rootfs slots (rootfs = mtd16, rootfs_1 = mtd15) and a slot
selector in /proc/boot_info/rootfs/primaryboot. This script only touches the
slot that is NOT running, then flips the selector, so the stock system in the
other slot stays untouched as a fallback.

Steps (nothing is written before --confirm):
  1. read slot state (/proc/boot_info/rootfs/*) and refuse anything unexpected
  2. serve the image over HTTP from this PC, download it to /tmp on the router
     (wget runs from a pushed script: the stock telnet pty wraps lines >80)
  3. check size + md5 on the router
  4. ubiformat the inactive slot with the image
  5. flip primaryboot, sync, reboot

Usage:
    python flash_from_stock.py --image ../../openwrt-...-squashfs-factory.ubi --confirm
"""
import argparse
import hashlib
import http.server
import os
import re
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vs010_telnet import Vs010Telnet

STATE_SCRIPT = r"""#!/bin/sh
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
echo "model=$(cat /proc/device-tree/model | tr -d '\0')"
echo "primary=$(cat /proc/boot_info/rootfs/primaryboot)"
echo "upgrade=$(cat /proc/boot_info/rootfs/upgradepartition)"
echo "ubi0_mtd=$(cat /sys/class/ubi/ubi0/mtd_num 2>/dev/null)"
grep -E '"(rootfs|rootfs_1)"' /proc/mtd
"""


class OneShotHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("http: " + fmt % args + "\n")


def serve_once(image_path, pc_ip, port):
    directory = os.path.dirname(os.path.abspath(image_path))
    fname = os.path.basename(image_path)

    class Handler(OneShotHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=directory, **kw)

    srv = http.server.ThreadingHTTPServer((pc_ip, port), Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, fname


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--host", default="192.168.2.234")
    ap.add_argument("--pc-ip", default=None)
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--confirm", action="store_true",
                    help="really write the flash (default: print the plan only)")
    args = ap.parse_args()

    image = os.path.abspath(args.image)
    if not os.path.isfile(image):
        print("image not found:", image)
        return 2
    size = os.path.getsize(image)
    md5 = hashlib.md5(open(image, "rb").read()).hexdigest()
    print("image: %s (%d bytes, md5 %s)" % (os.path.basename(image), size, md5))

    pc_ip = args.pc_ip
    if not pc_ip:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((args.host, 23))
        pc_ip = s.getsockname()[0]
        s.close()

    t = Vs010Telnet(host=args.host)

    # 1. sanity checks on the running stock system
    st = t.run(STATE_SCRIPT, name="/tmp/st.sh", timeout=30)
    print("--- router state ---\n" + st)
    def field(k):
        m = re.search(r"^%s=(.*)$" % k, st, re.M)
        return m.group(1).strip() if m else ""
    model, prim, upart = field("model"), field("primary"), field("upgrade")
    act = field("ubi0_mtd")
    if "5018" not in model:
        print("!! unexpected model, refusing")
        return 1
    if prim not in ("0", "1") or not upart:
        print("!! could not read stock A/B slot state, refusing")
        return 1
    m = re.search(r'^\s*(mtd\d+):\s+[0-9a-f]+\s+[0-9a-f]+\s+"%s"' % re.escape(upart), st, re.M)
    if not m:
        print("!! slot partition %s not in /proc/mtd, refusing" % upart)
        return 1
    dev = "/dev/" + m.group(1)
    if act and m.group(1) == "mtd" + act:
        print("!! %s is the running rootfs slot, refusing" % dev)
        return 1
    print("target slot: %s -> %s (running UBI is on mtd%s)" % (upart, dev, act))

    if not args.confirm:
        print("dry run only: add --confirm to write %s to %s and toggle primaryboot" % (image, dev))
        t.close()
        return 0

    # 2. serve + download, using a pushed script for the long wget line
    srv, fname = serve_once(image, pc_ip, args.port)
    try:
        dl = r"""#!/bin/sh
rm -f /tmp/fw.ubi
wget -q -O /tmp/fw.ubi http://%s:%d/%s
echo "WGET_RC=$?"
echo "SIZE=$(stat -c %%s /tmp/fw.ubi 2>/dev/null)"
echo "MD5=$(md5sum /tmp/fw.ubi 2>/dev/null | cut -d' ' -f1)"
""" % (pc_ip, args.port, fname)
        out = t.run(dl, name="/tmp/dl.sh", timeout=240)
        print(out[-400:])
        rsize = re.search(r"^SIZE=(\d+)", out, re.M)
        rmd5 = re.search(r"^MD5=([0-9a-f]{32})", out, re.M)
        if not rsize or rsize.group(1) != str(size) or not rmd5 or rmd5.group(1) != md5:
            print("!! download verification failed (router %s/%s, local %d/%s), aborting"
                  % (rsize.group(1) if rsize else "?", rmd5.group(1) if rmd5 else "?", size, md5))
            return 1
        print("download verified (size + md5 ok)")

        # 3. ubiformat the inactive slot; log goes to /tmp/uf.log
        fl = r"""#!/bin/sh
ubidetach -p %s >/dev/null 2>&1
ubiformat %s -y -f /tmp/fw.ubi >/tmp/uf.log 2>&1
echo "UF_RC=$?"
tail -n 6 /tmp/uf.log
""" % (dev, dev)
        out = t.run(fl, name="/tmp/fl.sh", timeout=600)
        print("--- ubiformat ---\n" + out[-1200:])
        if "UF_RC=0" not in out:
            print("!! flash failed, slot selector NOT touched; stock still active")
            return 1
        print("slot written ok")

        # 4. flip the slot selector in memory, then persist BOOTCONFIG.
        # bootconfig.ko has no mtd_write: writing /proc/boot_info/.../primaryboot
        # only changes the in-memory copy. The stock upgrader persists it with
        # do_flash_bootconfig: cat /proc/boot_info/getbinary_bootconfig (336
        # bytes) and write it to 0:BOOTCONFIG and 0:BOOTCONFIG1 with mtd.
        new = "0" if prim == "1" else "1"
        print("toggling primaryboot %s -> %s" % (prim, new))
        sw = """#!/bin/sh
echo %s > /proc/boot_info/rootfs/primaryboot
cat /proc/boot_info/getbinary_bootconfig > /tmp/bootconfig.bin
cat /proc/boot_info/getbinary_bootconfig1 > /tmp/bootconfig1.bin
echo "NOW=$(cat /proc/boot_info/rootfs/primaryboot)"
echo "V0=$(dd if=/tmp/bootconfig.bin bs=1 skip=128 count=4 2>/dev/null | hexdump -v -e '4/1 "%%02x"')"
echo "V1=$(dd if=/tmp/bootconfig1.bin bs=1 skip=128 count=4 2>/dev/null | hexdump -v -e '4/1 "%%02x"')"
echo "LEN=$(wc -c < /tmp/bootconfig.bin)"
""" % new
        out = t.run(sw, name="/tmp/sw.sh", timeout=30)
        print(out)
        m2 = re.search(r"^NOW=(\d)", out, re.M)
        v0 = re.search(r"^V0=([0-9a-f]{8})", out, re.M)
        v1 = re.search(r"^V1=([0-9a-f]{8})", out, re.M)
        want = "00000000" if new == "0" else "01000000"
        if not m2 or m2.group(1) != new or not v0 or not v1 or v0.group(1) != want or v1.group(1) != want:
            print("!! in-memory bootconfig check failed, restoring primaryboot; NOT writing flash")
            t.run("#!/bin/sh\necho %s > /proc/boot_info/rootfs/primaryboot\n" % prim, name="/tmp/sw.sh", timeout=20)
            return 1

        pw = """#!/bin/sh
dd if=/tmp/bootconfig.bin bs=2048 conv=sync 2>/dev/null | mtd -e /dev/mtd2 write - /dev/mtd2
echo "MTD2_RC=$?"
dd if=/tmp/bootconfig1.bin bs=2048 conv=sync 2>/dev/null | mtd -e /dev/mtd3 write - /dev/mtd3
echo "MTD3_RC=$?"
sync
echo "R0=$(dd if=/dev/mtd2 bs=1 count=336 2>/dev/null | md5sum | cut -d' ' -f1)"
echo "R1=$(dd if=/dev/mtd3 bs=1 count=336 2>/dev/null | md5sum | cut -d' ' -f1)"
echo "E0=$(md5sum /tmp/bootconfig.bin | cut -d' ' -f1)"
echo "B2=$(dd if=/dev/mtd2 bs=1 skip=128 count=4 2>/dev/null | hexdump -v -e '4/1 "%%02x"')"
echo "B3=$(dd if=/dev/mtd3 bs=1 skip=128 count=4 2>/dev/null | hexdump -v -e '4/1 "%%02x"')"
"""
        out = t.run(pw, name="/tmp/pw.sh", timeout=120)
        print("--- persist bootconfig ---\n" + out)
        r0 = re.search(r"^R0=([0-9a-f]{32})", out, re.M)
        r1 = re.search(r"^R1=([0-9a-f]{32})", out, re.M)
        e0 = re.search(r"^E0=([0-9a-f]{32})", out, re.M)
        b2 = re.search(r"^B2=([0-9a-f]{8})", out, re.M)
        b3 = re.search(r"^B3=([0-9a-f]{8})", out, re.M)
        ok = ("MTD2_RC=0" in out and "MTD3_RC=0" in out and r0 and r1 and e0
              and r0.group(1) == r1.group(1) == e0.group(1)
              and b2 and b3 and b2.group(1) == want and b3.group(1) == want)
        if not ok:
            print("!! BOOTCONFIG write/verify failed; NOT rebooting (stock slot still active)")
            return 1
        print("BOOTCONFIG written and verified (rootfs value now %s)" % new)
        t.raw("reboot", wait=1.0)
    finally:
        srv.shutdown()
        try:
            t.close()
        except Exception:
            pass

    print("rebooting... ~60-90 s later the router should answer on 192.168.2.1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
