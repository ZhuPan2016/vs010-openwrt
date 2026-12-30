#!/usr/bin/env python3
"""Full backup of the VS010 stock flash over telnet + netcat (no USB/UART).

The router pushes every raw MTD partition to this PC using its built-in
busybox `nc`; nothing on the router is written or modified.

Usage:
    python backup_stock.py [--host 192.168.2.234] [--pc-ip 192.168.2.109]
                           [--out backup/stock-full] [--part mtd13 ...]

The result is a directory with one file per raw partition, a manifest.json
(size + md5 of every partition, checked against md5sum on the router) and
copies of /proc/mtd and fw_printenv. mtd13 (0:ART) holds the per-unit Wi-Fi
calibration data - without it 5 GHz cannot be brought back up.
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vs010_telnet import Vs010Telnet


def recv_all(conn, timeout=60):
    conn.settimeout(timeout)
    buf = bytearray()
    while True:
        try:
            d = conn.recv(1 << 16)
        except socket.timeout:
            break
        if not d:
            break
        buf += d
    return bytes(buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.2.234")
    ap.add_argument("--pc-ip", default=None, help="this PC's IP in the router LAN")
    ap.add_argument("--port", type=int, default=15551)
    ap.add_argument("--out", default="backup/stock-full")
    ap.add_argument("--part", action="append", default=None,
                    help="only these mtd ids/names (default: all raw partitions)")
    args = ap.parse_args()

    pc_ip = args.pc_ip
    if not pc_ip:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((args.host, 23))
        pc_ip = s.getsockname()[0]
        s.close()
    print("router %s -> pc %s:%d" % (args.host, pc_ip, args.port))

    os.makedirs(args.out, exist_ok=True)
    t = Vs010Telnet(host=args.host)

    mtd = t.cmd("cat /proc/mtd", timeout=15)
    parts = []
    for line in mtd.splitlines():
        m = re.match(r'\s*(mtd\d+):\s+([0-9a-f]+)\s+([0-9a-f]+)\s+"([^"]+)"', line)
        if m:
            # raw NAND partitions use the 128 KiB erase size (0x20000); entries
            # with 0x1f000 are UBI volumes on top of them and are not dumped
            if int(m.group(3), 16) == 0x20000:
                parts.append((m.group(1), int(m.group(2), 16), m.group(4)))
    if args.part:
        want = set(args.part)
        parts = [p for p in parts if p[0] in want or p[2] in want]

    env = t.cmd("fw_printenv", timeout=15)
    bootinfo = {}
    for p in ("primaryboot", "upgradepartition"):
        bootinfo[p] = t.cmd("cat /proc/boot_info/rootfs/%s" % p, timeout=10).strip()
    version = t.cmd("cat /proc/version", timeout=10).strip()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", args.port))
    srv.listen(1)

    manifest = {"host": args.host, "version": version,
                "fw_printenv": env.splitlines(), "boot_info": bootinfo, "parts": []}
    ok = True

    for dev, size, name in parts:
        c = "dd if=/dev/%s bs=131072 2>/dev/null | nc %s %d" % (dev, pc_ip, args.port)
        t.sock.sendall((c + "\n").encode())
        srv.settimeout(30)
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            print("!! %s (%s): no connection from the router" % (dev, name), flush=True)
            ok = False
            continue
        data = recv_all(conn, timeout=30)
        conn.close()
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        fn = os.path.join(args.out, "%s_%s.bin" % (dev, safe))
        open(fn, "wb").write(data)
        local_md5 = hashlib.md5(data).hexdigest()
        # compare with the router's own view of the partition
        out = t.cmd("dd if=/dev/%s 2>/dev/null | md5sum" % dev, timeout=180)
        m = re.search(r"\b([0-9a-f]{32})\b", out)
        dev_md5 = m.group(1) if m else ""
        good = len(data) == size and (not dev_md5 or dev_md5 == local_md5)
        ok = ok and good
        print("%-6s %-14s size=%9d expect=%9d md5=%s %s" %
              (dev, name, len(data), size, local_md5,
               "OK" if good else "MISMATCH router=%s" % dev_md5), flush=True)
        manifest["parts"].append({"dev": dev, "name": name, "size": len(data),
                                  "md5": local_md5, "file": os.path.basename(fn), "ok": good})

    srv.close()
    manifest["ok"] = ok
    with open(os.path.join(args.out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    open(os.path.join(args.out, "fw_printenv.txt"), "w").write(env)
    open(os.path.join(args.out, "proc_mtd.txt"), "w").write(mtd)
    t.close()
    print("manifest:", os.path.join(args.out, "manifest.json"),
          "ALL OK" if ok else "HAS ERRORS")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
