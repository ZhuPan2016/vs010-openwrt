#!/usr/bin/env python3
"""Flash an OpenWrt image to the Unicom VS010 while stock firmware is running.

Stock keeps two rootfs slots (rootfs / rootfs_1) and a boot selector at
/proc/boot_info/rootfs/primaryboot. This script only touches the slot that is
NOT running (upgradepartition), then flips the selector, so the running stock
system in the other slot stays untouched as a fallback.

Steps (nothing is written before --confirm):
  1. read slot state (/proc/boot_info/rootfs/*) and refuse anything unexpected
  2. serve the image over HTTP from this PC, download it to /tmp on the router
  3. check size + md5 on the router
  4. ubiformat the inactive rootfs slot with the image
  5. flip primaryboot, sync, reboot

Usage:
    python flash_from_stock.py --image openwrt-...-initramfs-factory.ubi --confirm
    python flash_from_stock.py --image openwrt-...-squashfs-factory.ubi --confirm
"""
import argparse
import hashlib
import http.server
import os
import re
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vs010_telnet import Vs010Telnet

FLASH_SCRIPT = r"""#!/bin/sh
# $1 = mtd device (e.g. /dev/mtd15), $2 = image file in /tmp
DEV="$1"
IMG="$2"
NUM="${DEV#/dev/mtd}"

if [ ! -e "$DEV" ] || [ ! -s "$IMG" ]; then
	echo "FLASH_RC=2 missing device or image"
	exit 2
fi

# the slot being written must not be the attached UBI device
for u in /sys/class/ubi/ubi*; do
	[ -e "$u/mtd_num" ] || continue
	if [ "$(cat "$u/mtd_num")" = "$NUM" ]; then
		echo "FLASH_RC=3 $DEV is already attached as $(basename "$u")"
		exit 3
	fi
done

ubidetach -p "$DEV" >/dev/null 2>&1

echo "=== ubiformat $DEV ==="
ubiformat "$DEV" -y -f "$IMG"
rc=$?
echo "UBIFORMAT_RC=$rc"
sync
exit $rc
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
    model = t.cmd("cat /proc/device-tree/model", timeout=10)
    print("router model:", model.strip())
    if "5018" not in model:
        print("!! unexpected model, refusing")
        return 1
    t.cmd("ls /proc/boot_info/rootfs/primaryboot >/dev/null 2>&1 || echo NOBOOTINFO", timeout=8)
    prim = t.cmd("cat /proc/boot_info/rootfs/primaryboot", timeout=8).strip()
    upart = t.cmd("cat /proc/boot_info/rootfs/upgradepartition", timeout=8).strip()
    print("primaryboot=%r upgradepartition=%r" % (prim, upart))
    if prim not in ("0", "1") or not upart:
        print("!! could not read stock A/B slot state, refusing")
        return 1

    mtd = t.cmd("cat /proc/mtd", timeout=15)
    m = re.search(r'^\s*(mtd\d+):\s+[0-9a-f]+\s+[0-9a-f]+\s+"%s"' % re.escape(upart), mtd, re.M)
    if not m:
        print("!! slot partition %s not in /proc/mtd, refusing" % upart)
        return 1
    dev = "/dev/" + m.group(1)
    active = t.cmd("cat /sys/class/ubi/ubi0/mtd_num", timeout=8).strip()
    if active and m.group(1) == "mtd" + active:
        print("!! %s is the running rootfs slot, refusing" % dev)
        return 1
    print("target slot: %s -> %s (running UBI is on mtd%s)" % (upart, dev, active))

    if not args.confirm:
        print("dry run only: add --confirm to flash %s to %s and toggle primaryboot" % (dev, upart))
        t.close()
        return 0

    # 2. serve + download
    srv, fname = serve_once(image, pc_ip, args.port)
    try:
        t.cmd("rm -f /tmp/fw.ubi", timeout=10)
        dl = t.cmd("wget -q -O /tmp/fw.ubi http://%s:%d/%s" % (pc_ip, args.port, fname), timeout=180)
        rsize = t.cmd("stat -c %%s /tmp/fw.ubi", timeout=15).strip()
        print("router downloaded: %s bytes" % rsize)
        if rsize != str(size):
            print("!! size mismatch (router %s != local %d), aborting" % (rsize, size))
            return 1
        rmd5_out = t.cmd("md5sum /tmp/fw.ubi", timeout=60)
        mm = re.search(r"\b([0-9a-f]{32})\b", rmd5_out)
        rmd5 = mm.group(1) if mm else ""
        if rmd5 != md5:
            print("!! md5 mismatch (router %s != local %s), aborting" % (rmd5, md5))
            return 1
        print("download verified (md5 ok)")

        # 3. ubiformat the inactive slot
        t.push("/tmp/flash.sh", FLASH_SCRIPT)
        out = t.cmd("sh /tmp/flash.sh %s /tmp/fw.ubi; echo RC=$?" % dev, timeout=300)
        print(out[-3000:])
        if "UBIFORMAT_RC=0" not in out or "RC=0" not in out:
            print("!! flash failed, slot selector NOT touched; nothing to recover")
            return 1

        # 4. flip the slot selector
        new = "0" if prim == "1" else "1"
        print("toggling primaryboot %s -> %s" % (prim, new))
        t.raw("echo %s > /proc/boot_info/rootfs/primaryboot" % new, wait=1.0)
        back = t.cmd("cat /proc/boot_info/rootfs/primaryboot", timeout=8).strip()
        print("primaryboot now:", back)
        if back != new:
            print("!! failed to toggle the boot slot, NOT rebooting")
            return 1
        t.raw("sync; reboot", wait=0.5)
    finally:
        srv.shutdown()
        try:
            t.close()
        except Exception:
            pass

    print("rebooting... wait ~60-90 s, then the router should come up on 192.168.2.1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
