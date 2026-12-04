"""Offline tests for aprschat: the history, line mode, and the screen under a pseudo terminal.

Run: python3 -I tests/aprschat-test.py. A stand-in for d750-aprs answers on a throwaway control socket and
writes the history events the real one would. Nothing here opens the radio or transmits.
"""

import fcntl
import importlib.util
import json
import os
import pty
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
TOP = os.path.dirname(HERE)
tmp = tempfile.mkdtemp(prefix="aprschat-test-")
MSG, SOCK, STATE = (os.path.join(tmp, n) for n in ("messages.jsonl", "ctl.sock", "state.json"))
os.environ.update(APRSCHAT_MESSAGES=MSG, APRSCHAT_SOCK=SOCK, APRSCHAT_STATE=STATE)
spec = importlib.util.spec_from_file_location("aprschat", os.path.join(TOP, "aprschat.py"))
chat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chat)

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"Fail: {name}\n  got:  {got!r}\n  want: {want!r}")


def event(**e):
    with open(MSG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.time(), **e}) + "\n")


# A stand-in for d750-aprs: answers status and send, and acknowledges each message a moment later.
sent = []


def fake_daemon():
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(SOCK)
    srv.listen(4)
    n = 0
    while True:
        c, _ = srv.accept()
        line = c.makefile().readline().strip()
        if line == "status":
            c.sendall(b"N0CALL-2: TNC connected, transmitting on.\n")
        elif line.startswith("send "):
            _, call, text = line.split(" ", 2)
            n += 1
            sent.append((call, text))
            event(dir="out", call=call.upper(), id=str(n), text=text, state="queued")
            c.sendall(f"Queued as {n}.\n".encode())
            threading.Timer(0.3, event, kwargs=dict(dir="out", call=call.upper(), id=str(n), state="acked")).start()
        c.close()


threading.Thread(target=fake_daemon, daemon=True).start()
time.sleep(0.2)

# The history: conversations, our messages with their state, a part that is not ours ignored.
event(dir="in", call="W7ABC-7", id="1", text="hello from the window", via="rf")
event(dir="out", call="W7ABC-7", id="5", text="hi back", state="queued")
event(dir="out", call="W7ABC-7", id="5", state="sent", tries=1)
event(dir="in", call="W7XYZ", id="2", text="from the web", via="is")
event(dir="out", call="NOBODY", id="99", state="acked")
h = chat.History(MSG)
h.poll()
check("two conversations", sorted(h.conv), ["W7ABC-7", "W7XYZ"])
check("our message, sent once", (h.conv["W7ABC-7"][1]["state"], h.conv["W7ABC-7"][1]["tries"]), ("sent", 1))
line = chat.entry_line(h.conv["W7ABC-7"][1], "W7ABC-7", "N0CALL-2")
check("our line says what became of it", line.split(" ", 1)[1], "N0CALL-2: hi back. Sent, try 1 of 5, waiting for the acknowledgement.")
check("an internet message says so", chat.entry_line(h.conv["W7XYZ"][0], "W7XYZ", "X").split(" ", 1)[1],
      "W7XYZ: from the web (through the internet)")
event(dir="out", call="W7ABC-7", id="5", state="acked")
check("an update comes back as one change", [(k, c) for k, c, _ in h.poll()], [("update", "W7ABC-7")])
check("acknowledged in words", chat.entry_line(h.conv["W7ABC-7"][1], "W7ABC-7", "X").endswith("hi back. Acknowledged."), True)
# One rule for the engine and the chat: N0CALL, bulletin names, a trailing hyphen and SSID 0 are refused.
check("call signs", [chat.valid_call(x) for x in ("w7abc-7", "W7ABC", "hello", "W7X-16", "AB", "N0CALL", "N0CALL-7",
                                                  "W7XYZ-", "W7XYZ-0", "BLN1")],
      ["W7ABC-7", "W7ABC", None, None, None, None, None, None, None, None])
check("the chat uses the engine's valid_call", chat.valid_call is chat.aprs.valid_call, True)

# The history keeps id, to, via, of and noack, and a flat list of every event.
h2 = chat.History(MSG)
h2.poll()
check("a flat list of every event", len(h2.events), 3)
check("an in event keeps its number and to", (h2.events[0]["id"], h2.events[0]["call"], h2.events[0]["noack"]), ("1", "W7ABC-7", False))
event(dir="out", call="W7ABC-7", id="6", text="by the internet", state="queued")
event(dir="out", call="W7ABC-7", id="6", state="sent", tries=1, of=3, via="is")
h2.poll()
check("of and via come from the event", chat.entry_line(h2.events[-1], "W7ABC-7", "X").split(" ", 1)[1],
      "X: by the internet. Sent by internet, try 1 of 3, waiting for the acknowledgement.")
check("the line mode update says of 3", chat.update_line(h2.events[-1], "W7ABC-7").split(" ", 1)[1],
      "Sent by internet to W7ABC-7, try 1 of 3: by the internet")
event(dir="out", call="W7ABC-7", id="6", state="acked", t=time.time() + 3 * 3600)
h2.poll()
check("an update more than 2 hours after its row is not put on it", h2.events[-1]["state"], "sent")
event(dir="out", call="W7ABC-7", id="6", state="expired")
h2.poll()
check("expired in words", chat.entry_line(h2.events[-1], "W7ABC-7", "X").endswith("Expired, not sent."), True)
h.poll()

# Line mode, as a screen reader would use it.
env = dict(os.environ, HOME=tmp)
p = subprocess.Popen([sys.executable, "-I", os.path.join(TOP, "aprschat.py"), "--line", "w7abc-7"], env=env,
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
p.stdin.write("line mode test\n")
p.stdin.flush()
time.sleep(1.5)
p.stdin.write("/quit\n")
p.stdin.flush()
out = p.communicate(timeout=10)[0]
check("line mode shows the conversation", "W7ABC-7: hello from the window" in out, True)
check("line mode sends", sent[-1], ("W7ABC-7", "line mode test"))
check("line mode says it was queued", "to W7ABC-7: line mode test. Queued as" in out, True)
check("line mode says the acknowledgement", "W7ABC-7 acknowledged: line mode test" in out, True)

# A one-command SSH session has no XDG_RUNTIME_DIR: the chat finds the engine in the user's /run/user folder.
# A made-up folder stands in for /run/user; the real /run is never touched.
RUN = os.path.join(tmp, "run")
os.makedirs(os.path.join(RUN, str(os.getuid())))
RUN_SOCK = os.path.join(RUN, str(os.getuid()), "d750-aprs.sock")
run_lines = []


def run_daemon():
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(RUN_SOCK)
    srv.listen(4)
    while True:
        c, _ = srv.accept()
        run_lines.append(c.makefile().readline().strip())
        c.sendall(b"N0CALL-2: TNC connected, transmitting on, found in the run folder.\n")
        c.close()


threading.Thread(target=run_daemon, daemon=True).start()
time.sleep(0.2)


def line_run(env, name):
    """aprschat --line with /status then /quit; its output, or a Fail when it does not end by itself in 15 s."""
    q = subprocess.Popen([sys.executable, "-I", os.path.join(TOP, "aprschat.py"), "--line"], env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        return q.communicate("/status\n/quit\n", timeout=15)[0]
    except subprocess.TimeoutExpired:
        q.kill()
        q.communicate()
        check(f"aprschat ended by itself: {name}", False, True)
        return ""


bare = {k: v for k, v in env.items() if k not in ("XDG_RUNTIME_DIR", "APRSCHAT_SOCK")}
out = line_run(dict(bare, D750_APRS_RUN_USER=RUN), "the run folder")
check("no XDG_RUNTIME_DIR: the chat finds the engine in the run folder", ("found in the run folder" in out, "status" in run_lines),
      (True, True))
EMPTY_RUN = os.path.join(tmp, "empty-run")
os.makedirs(EMPTY_RUN)
out = line_run(dict(bare, D750_APRS_RUN_USER=EMPTY_RUN), "no socket")
cache_sock = os.path.join(tmp, ".cache", "d750-aprs.sock")
check("no socket anywhere: it says where it looked and what to check, not that the engine is stopped",
      (f"Cannot reach the engine at {cache_sock}. Check: systemctl --user status d750-aprs" in out, "not running" in out),
      (True, False))

# The screen, in a pseudo terminal: F2 and a call sign, a typed line, Enter, F10.
pid, fd = pty.fork()
if pid == 0:
    os.execvpe(sys.executable, [sys.executable, "-I", os.path.join(TOP, "aprschat.py")],
               dict(env, TERM="xterm", LINES="24", COLUMNS="100"))
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
screen = b""


def pump(seconds):
    global screen
    end = time.time() + seconds
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                screen += os.read(fd, 65536)
            except OSError:
                return


def keys(text, wait=0.8):
    os.write(fd, text.encode())
    pump(wait)


pump(1.5)
check("screen opens on the last conversation", b"with W7ABC-7" in screen, True)
keys("\x1bOQ")                      # F2
check("F2 asks for a call sign", b"Station call sign" in screen, True)
keys("w7xyz\r")
check("talking with W7XYZ", b"To W7XYZ:" in screen, True)
keys("screen test\r", 1.5)
check("the screen sends", sent[-1], ("W7XYZ", "screen test"))
# curses writes only what changes: "Waiting to go out." first, then "Acknowledged." over it.
at = screen.find(b"screen test. Waiting to go out.")
check("the screen shows it waiting, then acknowledged", at >= 0 and b"Acknowledged." in screen[at:], True)
event(dir="in", call="W7ABC-7", id="3", text="are you there", via="rf")
pump(1.5)
check("a message from another station is said", b"New message from W7ABC-7: are you there" in screen, True)
keys("\x1b[21~", 1.0)               # F10
try:
    os.waitpid(pid, 0)
    check("F10 quits", True, True)
except ChildProcessError:
    check("F10 quits", True, True)

# ack_bare_call: the history keeps acked_as beside noack. Made-up calls; no call-sign series begins with Q.
BARE = os.path.join(tmp, "bare-messages.jsonl")
with open(BARE, "w", encoding="utf-8") as f:
    for e in ({"dir": "in", "call": "Q1ABC", "id": "5", "text": "acked", "via": "rf", "to": "Q0TST", "acked_as": "Q0TST"},
              {"dir": "in", "call": "Q1ABC", "id": "6", "text": "not acked", "via": "rf", "to": "Q0TST", "noack": True}):
        f.write(json.dumps({"t": time.time(), **e}) + "\n")
h3 = chat.History(BARE)
h3.poll()
check("the history keeps acked_as beside noack", [(e.get("acked_as"), e["noack"]) for e in h3.events],
      [("Q0TST", False), ("", True)])

import shutil
shutil.rmtree(tmp, ignore_errors=True)
print(f"{passed} passed, {failed} failed.")
sys.exit(1 if failed else 0)
