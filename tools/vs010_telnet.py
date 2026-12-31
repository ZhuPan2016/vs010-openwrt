#!/usr/bin/env python3
"""Tiny telnet helper for the Unicom VS010 stock firmware (root, no password).

The stock telnetd runs on a serial-like pty that wraps long echoed input lines
at 80 columns, so commands are kept short and a short marker terminates every
command instead of relying on the prompt.
"""
import re
import select
import socket
import time

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


def _negotiate(data):
    out = bytearray()
    i = 0
    while i < len(data):
        b = data[i]
        if b != IAC:
            out.append(b)
            i += 1
            continue
        if i + 1 >= len(data):
            break
        cmd = data[i + 1]
        if cmd in (DO, DONT, WILL, WONT) and i + 2 < len(data):
            opt = data[i + 2]
            out += bytes([IAC, WONT if cmd in (DO, WILL) else DONT, opt])
            i += 3
        elif cmd == SB:
            j = data.find(bytes([IAC, SE]), i + 2)
            i = (j + 2) if j != -1 else len(data)
        elif cmd == IAC:
            out.append(IAC)
            i += 2
        else:
            i += 2
    return bytes(out)


class Vs010Telnet:
    def __init__(self, host="192.168.2.234", port=23, timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(0.3)
        self._login()

    def _recv(self, wait=0.25):
        data = bytearray()
        while True:
            r, _, _ = select.select([self.sock], [], [], wait)
            if not r:
                break
            try:
                d = self.sock.recv(65536)
            except (socket.timeout, ConnectionResetError):
                break
            if not d:
                break
            data += _negotiate(d)
            wait = 0.2
        return bytes(data)

    def _expect(self, pat, timeout=12):
        buf = b""
        end = time.time() + timeout
        while time.time() < end:
            buf += self._recv(0.3)
            if re.search(pat, buf.decode("utf-8", "replace"), re.I):
                break
        return buf.decode("utf-8", "replace")

    def _login(self):
        buf = self._expect(r"login:|[#\$] ?$")
        if re.search(r"login:", buf, re.I) and not re.search(r"[#\$] ?$", buf):
            self.sock.sendall(b"root\n")
            buf = self._expect(r"Password:|[#\$] ?$", timeout=8)
            if re.search(r"password:", buf, re.I):
                self.sock.sendall(b"\n")
                self._expect(r"[#\$] ?$", timeout=8)

    def raw(self, command, wait=1.0):
        """Send a command without parsing the answer (long lines, reboot...)."""
        self.sock.sendall((command + "\n").encode())
        data = b""
        end = time.time() + wait
        while time.time() < end:
            d = self._recv(0.15)
            data += d
            if d:
                end = time.time() + 0.3
        return data.decode("utf-8", "replace")

    def cmd(self, command, timeout=30, marker=None):
        """Run `command` and return its output (echo line and marker stripped).

        Keep `command` under ~60 characters: longer lines wrap in the pty echo
        and the parser cannot tell the wrapped echo from real output.
        """
        marker = marker or ("E%d" % (int(time.time() * 1000) % 100000))
        self.sock.sendall((" %s; echo %s\n" % (command, marker)).encode())
        end = time.time() + timeout
        data = b""
        while time.time() < end:
            data += self._recv(0.3)
            if data.count(marker.encode()) >= 2:
                data += self._recv(0.2)
                break
        lines = data.decode("utf-8", "replace").splitlines()
        if lines and (command[:15] in lines[0] or lines[0].strip().startswith(" ")):
            lines = lines[1:]
        res = []
        for line in lines:
            if marker in line:
                # output without a trailing newline (e.g. /proc/device-tree/model)
                # shares its line with the marker: keep what comes before it
                head = line.split(marker, 1)[0]
                if head.strip() and not head.strip().startswith(" "):
                    res.append(head)
                break
            res.append(line)
        while res and res[-1].strip() == "":
            res.pop()
        return "\n".join(res)

    def push(self, remote, content, mode="755", tmp="/tmp/p.b64"):
        """Write a local text file to the router (base64 chunks, echo-safe).

        Every command stays well under the 80-column pty wrap so nothing is
        split between echoed lines. One temp file is reused for all pushes.
        """
        import base64
        b64 = base64.b64encode(content.encode()).decode()
        self.cmd("rm -f %s" % tmp, timeout=8)
        for i in range(0, len(b64), 40):
            self.cmd("echo %s>>%s" % (b64[i:i + 40], tmp), timeout=8)
        self.cmd("base64 -d %s>%s" % (tmp, remote), timeout=8)
        self.cmd("chmod %s %s" % (mode, remote), timeout=8)
        self.cmd("rm -f %s" % tmp, timeout=8)

    def run(self, script, name="/tmp/r.sh", timeout=120):
        """Push a shell script and run it (short command line on the wire)."""
        self.push(name, script)
        return self.cmd("sh %s" % name, timeout=timeout)

    def run_script(self, script, timeout=120):
        self.push("/tmp/s.sh", script)
        out = self.cmd("sh /tmp/s.sh 2>&1", timeout=timeout)
        return out

    def close(self):
        try:
            self.sock.sendall(b"exit\n")
            time.sleep(0.2)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
