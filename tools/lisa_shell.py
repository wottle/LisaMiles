#!/usr/bin/env python3
"""Drive the Lisa Workshop over the serial console (a LisaEm pseudo-tty, or a real Serial B), and show its output.

The Workshop's console must be on Serial B first: on the Lisa, R then <ALEX/TRANSFER_NOHS (the same as for sending
files). Everything the Workshop would print then comes here, and what is typed here is its keyboard.

  lisa_shell.py keys "<text>" [seconds]    type keys literally (\\r = RETURN, \\e = ESC, \\x20 etc.), show the answer
  lisa_shell.py run "<keys>"  [minutes]    type a command and wait for the Workshop's main prompt to come back; presses
                                           SPACE at "continue" pauses; reports *** Error lines; exit 1 if any
  lisa_shell.py make LSTORE/MAKE [min]     = run "R<LSTORE/MAKE\\r" (an exec file)
  lisa_shell.py main                       hand the console back to the Lisa's screen (System-mgr, Console, Main, Yes)
  lisa_shell.py send FILE.TEXT...          send source files (NAME-PART.TEXT arrives as NAME/PART.TEXT), with Alex's
                                           receiver protocol; --receiver ALEX/RECEIVEA on Serial A, --gap ms per byte
  lisa_shell.py setup-a                    once, over the Serial B console: make the Serial A receiver and transfer
                                           exec from your LisaSourceCompilation copy, send them and build the receiver

Serial A (LisaEm FujiNet fork: Serial A can be a PseudoTTY, so Serial B stays the FujiNet): after setup-a, start
the console with <ALEX/TRANSFERA and use --port /tmp/a --receiver ALEX/RECEIVEA.

Options: --port /tmp/b. Uses pyserial (the venv the transfer script uses: ~/.venvs/lisa/bin/python).
Never types E at an error prompt (that would open the editor, which cannot be driven from here).
"""
import argparse
import os
import re
import sys
import tempfile
import time

import serial

MAIN_PROMPT = re.compile(rb"WORKSHOP\b[^\r\n]*\?\s*$")      # the Workshop's main command line, as last line
CONTINUE = re.compile(rb"(?i)(space|<space>)[^\r\n]{0,40}continue")
ERROR = re.compile(rb"\*\*\*\s*Error", re.I)


def clean(b: bytes) -> str:
    """The console's bytes as plain text: the Workshop's screen codes dropped (ESC = row col: cursor position;
    ESC + one letter: clear screen, clear line, ...), CR as a line end, other control characters removed."""
    out = bytearray()
    i = 0
    while i < len(b):
        c = b[i]
        if c == 0x1B:
            if i + 1 < len(b) and b[i + 1] == ord("="):
                i += 4                      # ESC = row col
                out += b"\n"
            else:
                i += 2
            continue
        if c == 0x0D:
            out += b"\n"
        elif c == 0x0A:
            if not (i > 0 and b[i - 1] == 0x0D):     # CR LF is one line end
                out += b"\n"
        elif c == 0x09 or 0x20 <= c < 0x7F:
            out.append(c)
        i += 1
    text = out.decode("ascii", "replace")
    return re.sub(r"\n{3,}", "\n\n", text)


def unescape(s: str) -> bytes:
    return s.encode("latin-1").decode("unicode_escape").replace("\\e", "\x1b").encode("latin-1")


class Lisa:
    def __init__(self, port):
        self.s = serial.Serial(port=port, baudrate=9600, timeout=0.2)
        self.buf = b""

    def type(self, keys: bytes, gap=0.15):
        for k in keys:                       # one at a time: the Workshop reads the keyboard slowly
            self.s.write(bytes([k]))
            self.s.flush()
            time.sleep(gap)

    def read_for(self, seconds, echo=True):
        end = time.time() + seconds
        got = b""
        while time.time() < end:
            d = self.s.read(4096)
            if d:
                got += d
                if echo:
                    sys.stdout.write(clean(d))
                    sys.stdout.flush()
        self.buf += got
        return got

    def known_state(self):
        """Bring the Workshop to its main command line, one checked key at a time: n answers a (Y or N) question
        (No), q leaves a submenu, and the main prompt's own quit question gets n. Never RETURN (a prompt's default
        could run something). After TRANSFER_NOHS the Workshop sits in SYSTEM-MGR. True when the main prompt shows."""
        self.s.reset_input_buffer()
        key = b"n"                                   # harmless at a menu (a bell), No at a question
        for _ in range(6):
            self.s.write(key)
            got = self.read_for(2.5, echo=False)
            tail = clean(got[-400:]) if got else ""
            last = tail.strip().split("\n")[-1] if tail.strip() else ""
            if MAIN_PROMPT.search(last.encode()):
                return True
            key = b"n" if "(Y or N)" in last or "(Y/N)" in last else b"q"
        return False

    def wait_prompt(self, minutes, settle=10.0):
        """Read until the main prompt has been the last thing on screen for `settle` quiet seconds (an exec file
        shows it between its steps too); SPACE at continue pauses. False on time-out."""
        end = time.time() + minutes * 60
        since = b""
        last = time.time()
        while time.time() < end:
            d = self.s.read(4096)
            if d:
                since += d
                last = time.time()
                sys.stdout.write(clean(d))
                sys.stdout.flush()
                if CONTINUE.search(since[-300:]):
                    self.type(b" ")
                    since += b"\n"
            elif since and time.time() - last > settle and MAIN_PROMPT.search(clean(since[-300:]).encode()):
                return since, True
        return since, False


ALEX = os.path.expanduser("~/Documents/Development/LisaSourceCompilation/src")


def lisa_name(path):
    """LSTORE-MAIN.TEXT -> LSTORE/MAIN.TEXT, as lisa_serial_transfer.py names files on the Lisa."""
    n = os.path.basename(path).upper().replace(".UNIX.TXT", "").replace(".", "/").replace("-", "/")
    return n[:-5] + "." + n[-4:]


def lisa_text(data: bytes) -> bytes:
    """CR line ends, as the Lisa wants, without the trailing 0xFF some files carry."""
    data = data.split(b"\xff", 1)[0]
    data = data.replace(b"\r\n", b"\r").replace(b"\n", b"\r")
    return data if data.endswith(b"\r") else data + b"\r"


def send_file(lisa, path, receiver, gap_ms):
    name = lisa_name(path)
    data = lisa_text(open(path, "rb").read())
    lisa.s.reset_input_buffer()
    lisa.s.write(b"r" + receiver.encode() + b"\r" + name.encode() + b"\r")
    want = b"Ready to receive data for file: " + name.encode()
    got = b""
    end = time.time() + 60
    while want not in got and time.time() < end:
        got += lisa.s.read(4096)
    if want not in got:
        print("%s: the receiver did not start (is the console on this port?)" % name)
        return False
    t0 = time.time()
    for i in range(len(data)):
        lisa.s.write(data[i:i + 1])
        if gap_ms:
            time.sleep(gap_ms / 1000.0)
        if i % 2048 == 0:
            sys.stdout.write("\r%s: %d%%" % (name, 100 * i // len(data)))
            sys.stdout.flush()
        if lisa.s.in_waiting:
            lisa.s.read(lisa.s.in_waiting)          # the receiver's progress lines
    lisa.s.write(b"\x03\x03\x03\r")                 # its end-of-file mark
    got = b""
    end = time.time() + 600
    while b"That's all folks!" not in got and time.time() < end:
        got += lisa.s.read(4096)
    ok = b"That's all folks!" in got
    print("\r%s: %s (%d bytes, %.0f s)" % (name, "saved" if ok else "NOT confirmed", len(data), time.time() - t0))
    return ok


def setup_a(lisa):
    """The Serial A receiver and transfer exec, made from the local LisaSourceCompilation copy (not redistributed),
    sent over this (Serial B) console, and the receiver built."""
    rec = open(os.path.join(ALEX, "ALEX-RECEIVE.TEXT"), "rb").read()
    tra = open(os.path.join(ALEX, "ALEX-TRANSFER.TEXT"), "rb").read()
    assert rec.count(b"-RS232B-") == 1, "ALEX-RECEIVE.TEXT is not what this expects"
    rec = rec.replace(b"-RS232B-", b"-RS232A-")
    for old, new in [(b"{RS-232}B", b"{RS-232}A"), (b"1{DTR Output Handshake}", b"0{DTR Output Handshake}"),
                     (b"1{DTR Input Handshake}", b"0{DTR Input Handshake}"), (b"R{s232}BY", b"R{s232}AY")]:
        assert tra.count(old) == 1, "ALEX-TRANSFER.TEXT is not what this expects: %r" % old
        tra = tra.replace(old, new)
    mk = (b"$EXEC\r\rP{ascal Compile}ALEX/RECEIVEA.TEXT\r{No listing file}\r{Output same as input}\r\r"
          b"L{inker}ALEX/RECEIVEA.OBJ\rIOSPASLIB.OBJ\r{No more input files}\r{No listing file}\r"
          b"ALEX/RECEIVEA.OBJ {Output file}\r\r$ENDEXEC\r")
    d = tempfile.mkdtemp()
    files = []
    for name, data in [("ALEX-RECEIVEA.TEXT", rec), ("ALEX-TRANSFERA.TEXT", tra), ("ALEX-MAKERECVA.TEXT", mk)]:
        open(os.path.join(d, name), "wb").write(data)
        files.append(os.path.join(d, name))
    for f in files:
        if not send_file(lisa, f, "ALEX/RECEIVE", 5):
            return 1
    lisa.type(b"\r")
    lisa.read_for(1.5, echo=False)
    lisa.type(b"R<ALEX/MAKERECVA\r")
    out, ok = lisa.wait_prompt(10)
    text = clean(out)
    good = ok and "no errors found" in text and not ERROR.search(out)
    print("\n---\n" + ("ALEX/RECEIVEA built. Next: Serial A = PseudoTTY in LisaEm, then <ALEX/TRANSFERA on the Lisa."
                         if good else "the build did not finish cleanly; see above"))
    return 0 if good else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/tmp/b")
    ap.add_argument("--receiver", default="ALEX/RECEIVE")
    ap.add_argument("--gap", type=float, default=5.0, help="ms between bytes when sending (the receiver has no handshake)")
    ap.add_argument("what", choices=["keys", "run", "make", "main", "send", "setup-a"])
    ap.add_argument("arg", nargs="*", default=[])
    a = ap.parse_args()
    lisa = Lisa(a.port)
    if a.what in ("send", "setup-a", "run", "make") and not lisa.known_state():
        print("the Workshop did not answer on %s: is its console on this port (TRANSFER_NOHS / TRANSFERA)?" % a.port)
        return 1
    if a.what == "send":
        bad = [f for f in a.arg if not send_file(lisa, f, a.receiver, a.gap)]
        return 1 if bad else 0
    if a.what == "setup-a":
        return setup_a(lisa)
    a.limit = float(a.arg[1]) if len(a.arg) > 1 else None
    a.arg = a.arg[0] if a.arg else ""
    if a.what == "keys":
        lisa.type(unescape(a.arg))
        lisa.read_for(a.limit or 4)
        print()
        return 0
    if a.what == "main":
        if not lisa.known_state():
            print("the Workshop did not answer on %s: the console is probably on Main already" % a.port)
            return 1
        for k in b"scmy":
            lisa.type(bytes([k]))
            lisa.read_for(2, echo=False)
        ok = b"Moving Console to Main" in lisa.buf
        print("console moved to Main" if ok else "no confirmation seen; check the Lisa screen")
        return 0 if ok else 1
    keys = unescape(a.arg) if a.what == "run" else b"R<" + a.arg.encode("latin-1") + b"\r"
    lisa.type(keys)
    out, ok = lisa.wait_prompt(a.limit or (20 if a.what == "make" else 5))
    text = clean(out)
    errors = [l for l in text.split("\n") if ERROR.search(l.encode())]
    print("\n---")
    units = re.findall(r"Compilation complete[^\n]*?(\d+) lines", text)
    if units:
        print("%d compile(s) complete, %d lines" % (len(units), sum(int(n) for n in units)))
    if "successfully installed" in text:
        print("installed in the Office System")
    if not ok:
        print("the Workshop prompt did not come back in time; check the Lisa")
    if errors:
        print("%d error line(s):" % len(errors))
        for l in errors:
            print("  " + l.strip())
    elif ok:
        print("done, no *** Error lines")
    return 0 if ok and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
