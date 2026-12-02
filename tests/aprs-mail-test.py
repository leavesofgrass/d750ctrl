"""Offline tests for aprs-mail: reading, paging, read marks, the packet log, and every guard on sending.

Run: python3 -I tests/aprs-mail-test.py. A stand-in for d750-aprs answers on a throwaway control socket and
records every line it gets; saved files stand in for the message log and the packet logs. Every path is in a
throwaway folder, checked first. Times come from a fixed clock. Nothing opens a radio port or transmits.
"""

import builtins
import fcntl
import hashlib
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
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))
TOP = os.path.dirname(HERE)
tmp = tempfile.mkdtemp(prefix="aprs-mail-test-")
SOCK, LOGDIR, STATE, CONF = (os.path.join(tmp, n) for n in ("ctl.sock", "log", "aprs-mail.json", "aprs.conf"))
# HOME and XDG_RUNTIME_DIR too, so even the defaults of d750-aprs and aprschat land in the test folder.
os.environ.update(APRSMAIL_TEST=tmp, APRSMAIL_SOCK=SOCK, APRSMAIL_LOGDIR=LOGDIR, APRSMAIL_STATE=STATE,
                  APRSMAIL_CONF=CONF, HOME=tmp, XDG_RUNTIME_DIR=tmp, APRSCHAT_SOCK=SOCK,
                  APRSCHAT_MESSAGES=os.path.join(LOGDIR, "messages.jsonl"), APRSCHAT_STATE=os.path.join(tmp, "chat.json"))
spec = importlib.util.spec_from_file_location("aprsmail", os.path.join(TOP, "aprs-mail.py"))
mail = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mail)
lines = mail.lines

passed = failed = 0
said = []                     # every line the mailbox printed, for the line rules at the end


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"Fail: {name}\n  got:  {got!r}\n  want: {want!r}")


# First: every path the mailbox would use is in the test folder, and the guard refuses one that is not.
real_root = os.path.realpath(tmp)
for name, path in mail.paths().items():
    if os.path.commonpath([real_root, os.path.realpath(path)]) != real_root:
        print(f"Fail: the {name} path is outside the test folder; stopping before anything runs.")
        sys.exit(1)
check("all paths under the test folder", mail.test_guard(mail.paths()), None)
os.environ["APRSMAIL_SOCK"] = "/run/user/0/d750-aprs.sock"
check("the test guard refuses a path outside", mail.test_guard(mail.paths()), "Refused: the sock path is outside the test folder.")
os.environ["APRSMAIL_SOCK"] = SOCK

# No path under /dev is opened and no TCP socket is made, anywhere in this process, from here on.
reached = []
real_open, real_os_open, real_socket = builtins.open, os.open, socket.socket


def device(path):
    return isinstance(path, (str, bytes)) and os.path.realpath(os.fsdecode(path)).startswith("/dev")


def guarded_open(file, *a, **k):
    if device(file):
        reached.append(("open", file))
        raise PermissionError("no device in tests")
    return real_open(file, *a, **k)


def guarded_os_open(path, *a, **k):
    if device(path):
        reached.append(("os.open", path))
        raise PermissionError("no device in tests")
    return real_os_open(path, *a, **k)


class GuardedSocket(real_socket):
    def __init__(self, family=socket.AF_INET, *a, **k):
        if family in (socket.AF_INET, socket.AF_INET6):
            reached.append(("socket", family))
            raise PermissionError("no network in tests")
        super().__init__(family, *a, **k)


builtins.open, os.open, socket.socket = guarded_open, guarded_os_open, GuardedSocket

# ---------------------------------------------------------------- the stand-in engine
STATUS = ("W7TST-2: TNC connected, transmitting on, 5 packets heard in 3 minutes from 900 bytes, 0 KISS programs, "
          "2 messages waiting. iGate on, server T2TEST, 4 gated. Digipeater off. Auto ack on.")


def state(**kw):
    s = {"capability": 1, "version": "test", "tnc": True, "transmit": True, "auto_ack": True, "igate": "connected",
         "clock_ok": True, "starting": False, "waiting": 2, "sent_last_hour": 0, "cap": 60}
    s.update(kw)
    return json.dumps(s)


eng = {"status": STATUS, "state": state(), "send": "Queued as 12.", "silent": set()}
got = []
every = []                    # every line the stand-in got, never cleared


def serve(c):
    with c:
        line = c.makefile().readline().strip()
        got.append(line)
        every.append(line)
        word = line.split(" ")[0]
        if word in eng["silent"]:
            time.sleep(1.5)
            return
        c.sendall(((eng.get(word) or "Unknown command.") + "\n").encode())


def engine():
    srv = real_socket(socket.AF_UNIX)
    srv.bind(SOCK)
    srv.listen(8)
    while True:
        c, _ = srv.accept()
        threading.Thread(target=serve, args=(c,), daemon=True).start()


threading.Thread(target=engine, daemon=True).start()
time.sleep(0.2)

# ---------------------------------------------------------------- saved files
NOW = datetime(2026, 12, 1, 18, 0).timestamp()
os.makedirs(LOGDIR)
with real_open(CONF, "w") as f:
    f.write("call = W7TST-2\nlat = 45.5\nlon = -122.7\nunits = mi\naprsis_pass = 12345\n")
MSG = os.path.join(LOGDIR, "messages.jsonl")


def ev(dt, **e):
    with real_open(MSG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": NOW + dt, **e}) + "\n")


ev(-3600, dir="in", call="W7XYZ", id="1", text="Meet at the carts.", via="rf", to="W7TST-2")
ev(-3000, dir="in", call="K7ABC", id="2", text="from the web & more @ noon", via="is", to="W7TST-2")
ev(-2000, dir="in", call="W7XYZ", id="3", text="to the bare call", via="rf", to="W7TST", noack=True)
ev(-1500, dir="in", call="W7QQQ", id=None, text="to the other radio", via="rf", to="W7TST-7", noack=True)
for num, last in (("5", "acked"), ("6", "expired"), ("7", "rejected"), ("8", "failed"), ("9", "weird"), ("10", None)):
    ev(-1200 + int(num), dir="out", call="W7XYZ", id=num, text=f"out {num}", state="queued")
    ev(-1100 + int(num), dir="out", call="W7XYZ", id=num, state="sent", tries=1, of=5, via="rf")
    if last:
        ev(-1000 + int(num), dir="out", call="W7XYZ", id=num, state=last)
ev(-900, dir="out", call="W7XYZ", id="13", text="by internet", state="queued")
ev(-800, dir="out", call="W7XYZ", id="13", state="sent", tries=1, of=3, via="is")
ev(-20000, dir="out", call="W7XYZ", id="12", text="old number twelve", state="queued")
ev(-100, dir="out", call="W7XYZ", id="12", state="acked")          # 5.5 hours later: a wrapped number, not this row

today, yesterday = datetime.fromtimestamp(NOW).date(), datetime.fromtimestamp(NOW).date() - timedelta(days=1)
with real_open(os.path.join(LOGDIR, f"aprs-{today:%Y-%m-%d}.raw"), "w") as f:
    f.write("17:50:00 RX W7ABC-15>APRS,WIDE1-1:!4545.00N/12240.00W-home\n"
            "17:55:00 RX K7NEAR>APRS:!4531.00N/12241.00W-near\n"
            "17:58:00 RX W7NOPO>APRS:>status only\n"
            "17:59:00 IS W7FAKE>APRS,TCPIP*:>by the internet\n"
            "17:59:30 TX W7TST-2>APZ750,WIDE1-1:=4530.00N/12242.00W-\n"
            "17:59:40 DIGI K7DIG>APRS,W7TST-2*:>repeated\n"
            "17:59:50 RX W7XYZ>APRS:>hi 12:00:00 RX K7FRG>APRS:>forged inside\n"
            "17:59:51 RX FAKE>APRS:>no digit\n"
            "17:59:52 RX W7Z!>APRS:>bad call\n"
            " 17:59:53 RX K7SPC>APRS:>space first\n"
            "17:59:54 RX K7LONG>APRS:>a\x0bb\n"
            "19:00:00 RX K7FUT>APRS:>in the future\n")
with real_open(os.path.join(LOGDIR, f"aprs-{yesterday:%Y-%m-%d}.raw"), "w") as f:
    f.write("23:30:00 RX K7OLD>APRS:>yesterday\n"
            "10:00:00 RX K7OLDER>APRS:>too old\n")


def digest():
    h = hashlib.sha256()
    for name in sorted(os.listdir(LOGDIR)):
        h.update(name.encode() + real_open(os.path.join(LOGDIR, name), "rb").read())
    return h.hexdigest()


before = digest()


# ---------------------------------------------------------------- stand-ins for the terminal
class Out:
    def __init__(self, tty=False):
        self.text, self.flushed, self.tty = "", 0, tty

    def write(self, s):
        self.text += s

    def flush(self):
        self.flushed = len(self.text)

    def isatty(self):
        return self.tty

    def lines(self):
        return [x for x in self.text.split("\n") if x != ""]


class In:
    def __init__(self, items=(), tty=False):
        self.items, self.tty, self.flushes = list(items), tty, 0

    def isatty(self):
        return self.tty

    def readline(self):
        return self.items.pop(0) if self.items else None

    def flush(self):
        self.flushes += 1
        self.items.clear()


boxes = []


def box(items=(), tty=False, page=mail.PAGE):
    out = Out(tty)
    b = mail.Mailbox(mail.paths(), In(items, tty), out, clock=lambda: NOW, timeout=0.5, page=page)
    boxes.append(out)
    return b, out


def new_lines(out, start=0):
    return out.lines()[start:]


# ---------------------------------------------------------------- reading
eng["state"] = state()
b, out = box()
b.opening()
check("the opening line", out.lines(), ["Mail for W7TST-2. 4 new. Sending on."])
eng["state"] = state(capability=99)
b2, out2 = box()
b2.opening()
check("an unknown capability: reading only", out2.lines(), ["Mail for W7TST-2. 4 new. Reading only."])
eng["state"] = state()

added = []
real_add = b.marks.add


def watched_add(keys):
    keys = list(keys)
    added.append((keys, out.flushed == len(out.text)))
    real_add(keys)


b.marks.add = watched_add
n0 = len(out.lines())
b.cmd_new()
check("new, oldest first", new_lines(out, n0), [
    "1. New. W7XYZ, 17:00.", "Meet at the carts.",
    "2. New. K7ABC, 17:10.", "from the web and more at noon",
    "3. New. W7XYZ, 17:26.", "to the bare call",
    "4. New. W7QQQ, 17:35.", "to the other radio",
    "Some characters were changed.", "End. 4 shown, oldest first."])
check("marked read only after the page was flushed", [ok for _, ok in added], [True])
marks = json.load(real_open(STATE))["read"]
check("read marks are keys of time, call and number", f"{NOW - 3000}|K7ABC|2" in marks, True)
n0 = len(out.lines())
b.cmd_new()
check("then no new messages", new_lines(out, n0), ["No new messages."])
n0 = len(out.lines())
b.cmd_read(2)
check("an empty new keeps the numbers; read 2 in full", new_lines(out, n0),
      ["2. From K7ABC, 17:10.", "By internet, number 2.", "from the web and more at noon", "Some characters were changed."])
n0 = len(out.lines())
b.cmd_read(3)
check("a message to the bare call: not answered", new_lines(out, n0)[-1], "To W7TST. Not answered by this station.")
n0 = len(out.lines())
b.cmd_read(4)
check("a message to another SSID: not answered", new_lines(out, n0)[-1], "To W7TST-7. Not answered by this station.")
b.cmd_unread(1)
check("unread puts one back", [e["id"] for e in b.unread()], ["1"])
b.marks.add = real_add

b, out = box(page=2)
b.marks.discard(f"{NOW - 3000}|K7ABC|2")
b.marks.discard(f"{NOW - 2000}|W7XYZ|3")
b.cmd_new()
check("paging: 2 of 3, type more", out.lines()[-1], "2 of 3. Type more.")
b.more()
check("then the end", out.lines()[-1], "End. 3 shown, oldest first.")
b.more()
check("nothing more", out.lines()[-1], "Nothing more.")

b, out = box()
b.cmd_list()
check("list pages at 10", out.lines()[-1], "10 of 12. Type more.")
check("list starts with the newest, by time", out.lines()[0], "1. To W7XYZ, 17:45. Sent by internet, try 1 of 3.")
b.more()
check("and ends so", out.lines()[-1], "End. 12 shown, newest first.")
check("the oldest last", out.lines()[-3], "12. To W7XYZ, 12:26. Waiting.")
b, out = box()
b.cmd_list("3")
check("list 3", out.lines()[-1], "End. 3 shown, newest first.")
b, out = box()
b.cmd_list("K7ABC")
check("list CALL", out.lines(), ["1. Read. K7ABC, 17:10.", "from the web and more at noon", "Some characters were changed.",
                                  "End. 1 shown, newest first."])

b, out = box()
b.cmd_sent()
heads = [x for x in out.lines() if x[:1].isdigit()]
check("sent: states in words, newest first", heads, [
    "1. Sent by internet, try 1 of 3. W7XYZ, 17:45.",
    "2. Sent try 1 of 5. W7XYZ, 17:40.",
    "3. Weird. W7XYZ, 17:40.",
    "4. Not acknowledged. W7XYZ, 17:40.",
    "5. Refused. W7XYZ, 17:40.",
    "6. Expired. W7XYZ, 17:40.",
    "7. Acknowledged. W7XYZ, 17:40.",
    "8. Waiting. W7XYZ, 12:26."])

# ---------------------------------------------------------------- the packet log
b, out = box()
b.cmd_heard("1h")
check("heard: nearest first, no position last, never IS, TX, DIGI or forged", out.lines(), [
    "K7NEAR. 1.4 miles northeast, 17:55.",
    "W7ABC-15. 17.3 miles north, 17:50.",
    "K7LONG. No position, 17:59.",
    "W7XYZ. No position, 17:59.",
    "W7NOPO. No position, 17:58.",
    "End. 5 shown, nearest first."])
b, out = box()
b.cmd_heard("1d")
check("heard 1d reads yesterday's file too", "K7OLD. No position, Nov 30 23:30." in out.lines(), True)
check("but not past a day", any("K7OLDER" in x for x in out.lines()), False)
b, out = box()
b.cmd_heard("15m")
check("heard 15m", [x.split(".")[0] for x in out.lines()[:-1]], ["K7NEAR", "W7ABC-15", "K7LONG", "W7XYZ", "W7NOPO"])
check("times in the future are skipped", any("K7FUT" in x for x in out.lines()), False)
b, out = box()
b.cmd_heard("2y")
check("an unknown window", out.lines(), ["Unknown: 2y. Type help."])

b, out = box()
b.cmd_status()
check("status, one item a line", out.lines()[:5], ["Engine running.", "Transmit on.", "Radio path: TNC connected.",
                                                   "Internet path: connected.", "Outgoing waiting: 2."])
check("status names the zone", out.lines()[5].startswith("Times are in "), True)

# The session, as typed, with the prompt.
b, out = box(["new", "1", "bogus", "list W7XYZ-99", "help", "more", "q"])
check("the session ends 0", b.run(), 0)
check("the prompt is Mail:", out.lines().count("Mail:"), 7)
check("unknown words", "Unknown: bogus. Type help." in out.lines(), True)
check("bye", out.lines()[-1], "Bye.")

# ---------------------------------------------------------------- sending, and its guards
LONG = "word " * 20


def sends():
    return [x for x in got if x.startswith("send ")]


got.clear()
b, out = box(["yes"], tty=False)
check("piped input: refused", b.send("W7XYZ", "hi"), 1)
check("piped input: says why", out.lines(), ["Not sent: sending needs a terminal."])
for answer in ("", None, "yes please", "Yes", " yes"):
    b, out = box([answer] if answer is not None else [], tty=True)
    b.inp.flush = lambda: None                      # the answer is typed after the preview here
    b.send("W7XYZ", "hi")
    check(f"{answer!r} cancels", out.lines()[-1], "Cancelled. Nothing sent.")
check("nothing sent without the exact yes", sends(), [])
b, out = box(["yes"], tty=True)
b.send("W7XYZ", "hi")
check("typed ahead of the preview: flushed, so nothing sent", (sends(), out.lines()[-1]), ([], "Cancelled. Nothing sent."))
b, out = box([], tty=True)
b.inp.flush = lambda: b.inp.items.append("yes")     # yes typed after the preview
check("the exact yes sends", b.send("W7XYZ", LONG), 0)
shown = out.lines()
check("the preview: To, Parts, each part", shown[:3], ["To: W7XYZ.", "Parts: 2.", "Part 1:"])
sent_text = sends()[-1][len("send W7XYZ "):]
check("the text sent is the text previewed", mail.aprs.message_parts(sent_text), mail.aprs.message_parts(LONG))
check("one send line", len(sends()), 1)
check("the engine's reply is said", shown[-1], "Queued as 12.")
b, out = box([], tty=True)
b.inp.flush = lambda: b.inp.items.append("yes")
b.send("W7XYZ", "  hi   there  ")
check("the text sent is exactly the preview's, spaces and all", (sends()[-1], out.lines()[3]), ("send W7XYZ hi   there", "hi   there"))

checks = [
    ("engine down", lambda: os.environ.__setitem__("APRSMAIL_SOCK", os.path.join(tmp, "none.sock")),
     "Not sent: the engine is not running."),
    ("transmit off", lambda: eng.__setitem__("state", state(transmit=False)), "Not sent: transmit is off."),
    ("state unknown", lambda: eng.__setitem__("state", state(capability=2)), "Sending waits for the engine update. Reading works."),
    ("state not JSON", lambda: eng.__setitem__("state", "Unknown command."), "Sending waits for the engine update. Reading works."),
    ("state missing", lambda: eng["silent"].add("state"), "Sending waits for the engine update. Reading works."),
]
for name, setup, words in checks:
    setup()
    b, out = box([], tty=True)
    b.inp.flush = lambda: b.inp.items.append("yes")
    b.send("W7XYZ", "hi")
    check(f"refused: {name}", out.lines(), [words])
    os.environ["APRSMAIL_SOCK"] = SOCK
    eng["state"], eng["silent"] = state(), set()
check("no send when refused", len(sends()), 2)

eng["silent"].add("send")
b, out = box([], tty=True)
b.inp.flush = lambda: b.inp.items.append("yes")
b.send("W7XYZ", "hi")
check("no answer after connecting has its own words", out.lines()[-1],
      "No answer from the engine. It may be queued. Type sent before sending again.")
eng["silent"] = set()

for to, words in (("W7TST-2", "Not sent. Not a call sign this mailbox sends to."), ("W7TST", "Not sent. Not a call sign this mailbox sends to."),
                  ("W7XYZ-", "Not sent. Not a call sign this mailbox sends to.")):
    b, out = box([], tty=True)
    b.send(to, "hi")
    check(f"destination {to} refused", out.lines(), [words])
b, out = box([], tty=True)
b.send("W7TST-7", "hi")
check("another SSID of this station is allowed", out.lines()[0], "To: W7TST-7.")
for text, words in (("café", "Not sent. The text has a character outside plain ASCII."),
                    ("a\tb", "Not sent. The text has a control character."),
                    ("see #5", "Not sent. The text has a character a line cannot show."),
                    ("wait...", "Not sent. The text has three or more of the same mark in a row.")):
    b, out = box([], tty=True)
    b.send("W7XYZ", text)
    check(f"text refused before the preview: {text!r}", out.lines(), [words])

b, out = box([], tty=True)
b.cmd_list()
n0 = len(out.lines())
first_in = min(k for k, e in b.numbers.items() if e["dir"] == "in")
b.inp.flush = lambda: b.inp.items.append("no")
b.cmd_reply(f"reply {first_in} thanks")
check("reply shows the call it takes from the message", new_lines(out, n0)[0], "To: W7QQQ.")

# One-shot commands.
got.clear()
out = Out()
check("one-shot: --yes after the call is text; preview only", mail.main(["send", "W7XYZ", "see", "you", "--yes"], In(), out), 2)
check("its preview carries the words", "see you --yes" in out.lines(), True)
check("and nothing was sent", sends(), [])
out = Out(tty=True)
check("one-shot --yes first sends, at a terminal", mail.main(["--yes", "send", "W7XYZ", "hi"], In(tty=True), out), 0)
check("exactly the text", sends(), ["send W7XYZ hi"])
out = Out()
check("one-shot --yes without a terminal is refused", mail.main(["--yes", "send", "W7XYZ", "hi"], In(), out), 1)
check("bad words exit 2", mail.main(["bogus"], In(), Out()), 2)
check("read of no message exits 1", mail.main(["read", "99"], In(), Out()), 1)
mail.ReadMarks(STATE).discard(f"{NOW - 3600}|W7XYZ|1")
before_marks = real_open(STATE).read()
out = Out()
check("one-shot new exits 0", mail.main(["new"], In(), out, clock=lambda: NOW), 0)
check("it shows the unread one", out.lines()[0], "1. New. W7XYZ, 17:00.")
check("and marks nothing", real_open(STATE).read(), before_marks)
mail.main(["--mark", "new"], In(), Out())
check("--mark marks", f"{NOW - 3600}|W7XYZ|1" in json.load(real_open(STATE))["read"], True)
said.extend(out.lines())

# Two sessions: marks merge under the lock.
m1, m2 = mail.ReadMarks(os.path.join(tmp, "two.json")), mail.ReadMarks(os.path.join(tmp, "two.json"))
m1.add(["a"])
m2.add(["b"])
check("two sessions merge their marks", m1.load(), {"a", "b"})

# ---------------------------------------------------------------- the real program: a pipe and a terminal
env = dict(os.environ)
p = subprocess.run([sys.executable, "-I", os.path.join(TOP, "aprs-mail.py")], input="send W7XYZ hi\nyes\nquit\n",
                   env=env, capture_output=True, text=True, timeout=30)
check("piped program: refused, nothing sent", ("Not sent: sending needs a terminal." in p.stdout, sends()),
      (True, ["send W7XYZ hi"]))
said.extend(x for x in p.stdout.split("\n") if x)

got.clear()
pid, fd = pty.fork()
if pid == 0:
    os.execve(sys.executable, [sys.executable, "-I", os.path.join(TOP, "aprs-mail.py")], dict(env, TERM="dumb"))
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
screen = b""


def pump(until, seconds=10):
    global screen
    end = time.time() + seconds
    while time.time() < end and until not in screen:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                screen += os.read(fd, 65536)
            except OSError:
                return


pump(b"Mail:")
os.write(fd, b"send W7XYZ hi\nyes\n")           # yes typed ahead, in the same write
pump(b"Type yes to send")
time.sleep(0.3)
os.write(fd, b"nope\n")
pump(b"Cancelled. Nothing sent.")
os.write(fd, b"quit\n")
pump(b"Bye.")
try:
    os.waitpid(pid, 0)
except ChildProcessError:
    pass
check("in a terminal, a yes typed before the preview is flushed", (b"Cancelled. Nothing sent." in screen, sends()), (True, []))

# ---------------------------------------------------------------- what holds for everything above
check("the stand-in got only status, state and send", sorted({x.split(" ")[0] for x in every} - {"status", "state", "send"}), [])
check("and every kind came", sorted({x.split(" ")[0] for x in every}), ["send", "state", "status"])
check("no device path opened and no TCP socket made", reached, [])
check("the engine's logs are unchanged, byte for byte", digest(), before)
for o in boxes:
    said.extend(o.lines())
bad = sorted({(x, tuple(lines.problems(x))) for x in said if lines.problems(x)})
check("every line passes the line rules", bad, [])
check("the passcode is never printed", any("12345" in x for x in said), False)

builtins.open, os.open, socket.socket = real_open, real_os_open, real_socket
import shutil
shutil.rmtree(tmp, ignore_errors=True)
print(f"{passed} passed, {failed} failed.")
sys.exit(1 if failed else 0)
