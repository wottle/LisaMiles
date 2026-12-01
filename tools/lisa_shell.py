#!/usr/bin/env python3
"""Drive the Lisa Workshop over the serial console (a LisaEm pseudo-tty, or a real Serial B), and show its output.

The Workshop's console must be on Serial B first: on the Lisa, R then <ALEX/TRANSFER_NOHS (the same as for sending
files). Everything the Workshop would print then comes here, and what is typed here is its keyboard.

  lisa_shell.py keys "<text>" [seconds]    type keys literally (\\r = RETURN, \\e = ESC, \\x20 etc.), show the answer
  lisa_shell.py run "<keys>"  [minutes]    type a command and wait for the Workshop's main prompt to come back; presses
                                           SPACE at "continue" pauses; reports *** Error lines; exit 1 if any
  lisa_shell.py make LSTORE/MAKE [min]     = run "R<LSTORE/MAKE\\r" (an exec file)
  lisa_shell.py main                       hand the console back to the Lisa's screen (System-mgr, Console, Main, Yes)

Options: --port /tmp/b. Uses pyserial (the venv the transfer script uses: ~/.venvs/lisa/bin/python).
Never types E at an error prompt (that would open the editor, which cannot be driven from here).
"""
import argparse
import re
import sys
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/tmp/b")
    ap.add_argument("what", choices=["keys", "run", "make", "main"])
    ap.add_argument("arg", nargs="?", default="")
    ap.add_argument("limit", nargs="?", type=float)
    a = ap.parse_args()
    lisa = Lisa(a.port)
    if a.what == "keys":
        lisa.type(unescape(a.arg))
        lisa.read_for(a.limit or 4)
        print()
        return 0
    if a.what == "main":
        lisa.type(b"\r")
        lisa.read_for(2, echo=False)
        for k in b"scmy":
            lisa.type(bytes([k]))
            lisa.read_for(2, echo=False)
        ok = b"Moving Console to Main" in lisa.buf
        print("console moved to Main" if ok else "no confirmation seen; check the Lisa screen")
        return 0 if ok else 1
    keys = unescape(a.arg) if a.what == "run" else b"R<" + a.arg.encode("latin-1") + b"\r"
    lisa.type(b"\r")                         # wake the prompt (see lisa_console_main.py)
    lisa.read_for(1.5, echo=False)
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
