"""aprs-mail: the APRS mailbox, one line at a time, like a BBS.

For a screen reader or a Braille display, over SSH or at the console. It reads d750-aprs's message log
and packet log, and asks the engine on its control socket for status and state. Its one write to the
engine is the existing send command, and only after a preview and a typed yes at a terminal. It never
opens a radio port and never prints the settings file, which holds the APRS-IS passcode.

Sending stays locked until the engine answers the state command with a capability this mailbox knows.
Written Tuesday, December 1, 2026.
"""

import importlib.util
import json
import os
import re
import socket
import sys
import textwrap
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


chat = _load("aprschat", os.path.join(HERE, "aprschat.py"))
aprs = chat.aprs                      # the d750-aprs.py that aprschat loaded: one copy, one valid_call
lines = _load("d750ui_lines", os.path.join(HERE, "d750ui", "lines.py"))

PAGE = 10                             # items a page
TIMEOUT = 5                           # seconds to wait for the engine's answer
KNOWN_CAPABILITIES = (1,)             # the engine's state capabilities this mailbox can send with
WIDTH = lines.CELLS
WINDOWS = {"15m": 900, "1h": 3600, "1d": 86400}
RX_LINE = re.compile(r"(\d\d):(\d\d):(\d\d) RX ([A-Z0-9-]{3,9})>([^:\s]+):(.*)")

MENU = [
    "1. New messages.",
    "2. All messages.",
    "3. Read a message.",
    "4. Sent messages.",
    "5. Send a message.",
    "6. Reply to a message.",
    "7. Stations heard.",
    "8. Station status.",
    "9. Help.",
    "0. Quit.",
]
CHOICES = {"1": "new", "2": "list", "3": "read", "4": "sent", "5": "send", "6": "reply", "7": "heard",
           "8": "status", "9": "help", "0": "quit"}
PROMPT = "Mail, choice: "               # at a terminal; written alone on a line elsewhere, without the space
NEXT = "Type m for the menu."
NEXT_LIST = "Type a message number to read it, or m."
NEXT_MORE = "Type a message number, more, or m."
NEXT_MORE_ROWS = "Type more, or m."
HOW = "Type a number, then Enter."
CANCEL_SEND = "Cancelled. Nothing was sent."
NO_NUMBER = "No such message number. Type 2 to list them."
NONE_YET = "No messages to read yet."
# Why the opening says Reading only, from the line the send would refuse with.
NOT_REACHED = "Not sent: cannot reach the engine."     # the socket did not answer; that says not that it is stopped
REASONS = {
    "Not sent: sending needs a terminal.": "Sending needs a terminal.",
    NOT_REACHED: "Cannot reach the engine.",
    "Not sent: transmit is off.": "Transmit is off.",
    "Sending waits for the engine update. Reading works.": "The engine needs an update.",
}

HELP = [
    "Help: APRS mail, ten lines a page.",
    "Mailbox: the APRS messages to you.",
    "It reads what d750-aprs has logged.",
    "Menu: a number or a word, then Enter.",
    "1, new or n: messages not read yet.",
    "2, list or l: all, newest first.",
    "3, read or r: one message in full.",
    "4, sent or s: sent messages and their state.",
    "5, send: a message, step by step.",
    "6, reply: answer a message to you.",
    "7, heard or h: stations heard, 1 hour.",
    "8, status or st: the engine and paths.",
    "9, help or ?: this help.",
    "0, quit, q or bye: leave the mailbox.",
    "m, menu or Enter alone: the menu again.",
    "After a list: a number reads that one.",
    "more: the next 10 of a list.",
    "read 3, list 50, list CALL: in one line.",
    "heard 15m or heard 1d: another window.",
    "unread 3: message 3 is new again.",
    "Sending: questions, then a preview.",
    "Preview: exactly what will go.",
    "Then type yes to send. Only yes sends.",
    "Anything else cancels; nothing goes.",
    "Typed ahead of the preview: dropped.",
    "Questions: Enter alone or q cancels.",
    "In one line: send CALL TEXT.",
    "In one line: reply 3 TEXT.",
    "Terminal: sending needs one, ssh -t.",
    "Reading only: sending is off for now.",
    "The reason is on the line after it.",
    "Cannot reach the engine: it says where.",
    "Check: systemctl --user status d750-aprs",
    "Transmit is off: d750-aprs transmit on.",
    "Engine update: update d750-aprs.",
    "Reading works in every one of these.",
]
USAGE = [
    "Usage: aprs-mail, then use the menu.",
    "One-shot: aprs-mail new, list N, read N,",
    "sent, heard 15m, 1h or 1d, or status.",
    "Option first: --mark marks them read.",
    "Send: aprs-mail --yes send CALL TEXT.",
]


def paths():
    """Every path the mailbox uses, from the APRSMAIL variables or d750-aprs's own."""
    return {
        "sock": os.environ.get("APRSMAIL_SOCK") or aprs.SOCK,
        "logdir": os.environ.get("APRSMAIL_LOGDIR") or aprs.LOGDIR,
        "state": os.environ.get("APRSMAIL_STATE") or os.path.expanduser("~/.local/state/d750ctrl/aprs-mail.json"),
        "conf": os.environ.get("APRSMAIL_CONF") or aprs.CONF,
    }


def test_guard(p):
    """With APRSMAIL_TEST set to a folder, every path must be under it; the words of a refusal, or None."""
    root = os.environ.get("APRSMAIL_TEST")
    if not root:
        return None
    root = os.path.realpath(root)
    for name, path in p.items():
        real = os.path.realpath(path)
        if os.path.commonpath([root, real]) != root:
            return f"Refused: the {name} path is outside the test folder."
    return None


# ---------------------------------------------------------------- the engine's socket

class NoConnect(Exception):
    """The socket could not be reached. Nothing was sent. It does not show that the engine is stopped: the
    socket may be elsewhere, so the words say where it looked."""


class NoAnswer(Exception):
    """Connected, but no whole answer came: the engine may have acted."""


def ask(sock_path, line, timeout=TIMEOUT):
    """One line to the engine's control socket and its one line back."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        try:
            s.connect(sock_path)
        except OSError:
            raise NoConnect() from None
        data = b""
        try:
            s.sendall((line + "\n").encode())
            while not data.endswith(b"\n") and len(data) < 65536:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        except OSError:
            raise NoAnswer() from None
        if not data.endswith(b"\n"):
            raise NoAnswer()
        return data.decode("utf-8", "replace").strip()
    finally:
        s.close()


# ---------------------------------------------------------------- input, with a flush for the confirm

class Input:
    """Lines from standard input. At a terminal they are read straight from the descriptor, one line a read,
    so flush() can drop everything typed or pasted ahead."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdin
        try:
            self.fd = self.stream.fileno()
        except (AttributeError, OSError, ValueError):
            self.fd = None
        self.buf = b""

    def isatty(self):
        return self.fd is not None and os.isatty(self.fd)

    def readline(self):
        """One line without its ending, or None at the end of input."""
        if not self.isatty():
            line = self.stream.readline()
            return None if line == "" else line.rstrip("\r\n")
        while b"\n" not in self.buf:
            chunk = os.read(self.fd, 4096)
            if not chunk:
                if self.buf:
                    line, self.buf = self.buf, b""
                    return line.decode("utf-8", "replace").rstrip("\r")
                return None
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        return line.decode("utf-8", "replace").rstrip("\r")

    def flush(self):
        self.buf = b""
        if self.isatty():
            import termios
            termios.tcflush(self.fd, termios.TCIFLUSH)


# ---------------------------------------------------------------- read marks

class ReadMarks:
    """The keys of messages read (time, call, number), in a file under a lock, written whole and renamed.
    Each change reads the file again under the lock, so two sessions merge."""

    def __init__(self, path):
        self.path = path

    def _read(self):
        try:
            data = json.load(open(self.path, encoding="utf-8"))
            return {str(k) for k in data.get("read", [])}
        except (OSError, ValueError, AttributeError, TypeError):
            return set()

    def _write(self, marks):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "read": sorted(marks)}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def _locked(self, change=None):
        import fcntl
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            marks = self._read()
            if change is not None:
                new = change(set(marks))
                if new != marks:
                    self._write(new)
                marks = new
            return marks
        finally:
            os.close(fd)

    def load(self):
        return self._locked()

    def add(self, keys):
        keys = set(keys)
        if keys:
            self._locked(lambda s: s | keys)

    def discard(self, key):
        self._locked(lambda s: s - {key})


def number(word):
    """A number typed in ASCII digits only, or None: str.isdigit() also takes such as a superscript two."""
    word = (word or "").strip()
    return int(word) if word and word.isascii() and word.isdigit() else None


def rx_station(raw, day, mycall):
    """One line of a packet log, as bytes, read as a station heard on the air: (call, time, position or None),
    or None when the line is not exactly HH:MM:SS RX CALL>...:info with a valid call other than mycall. Shared
    with aprs-bridge, which keeps its list between reads."""
    m = RX_LINE.fullmatch(raw.decode("utf-8", "replace").rstrip("\n"))
    if not m:
        return None
    hh, mm, ss, call = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    if hh > 23 or mm > 59 or ss > 59 or aprs.valid_call(call) != call or call == mycall:
        return None
    t = datetime(day.year, day.month, day.day, hh, mm, ss).timestamp()
    try:
        p = aprs.parse(call, m.group(5).split(",")[0], m.group(6))
    except Exception:
        return call, t, None
    return call, t, ((p["lat"], p["lon"]) if "lat" in p and not p.get("third_party") else None)


def key(entry):
    return f"{entry.get('t')}|{entry.get('call')}|{entry.get('id')}"


# ---------------------------------------------------------------- the mailbox

class Mailbox:
    def __init__(self, p, inp=None, out=None, clock=time.time, timeout=TIMEOUT, page=PAGE):
        self.p, self.clock, self.timeout, self.page = p, clock, timeout, page
        self.inp = inp or Input()
        self.out = out or sys.stdout
        conf = aprs.load_conf(p["conf"])
        self.call = aprs.valid_call(conf.get("call", "")) or lines.clean(conf.get("call", ""), 9).upper() or "N0CALL"
        self.base = self.call.split("-")[0]
        try:
            self.home = (float(conf["lat"]), float(conf["lon"]))
        except (KeyError, ValueError):
            self.home = None
        self.units = conf.get("units", "mi")
        self.hist = chat.History(os.path.join(p["logdir"], "messages.jsonl"))
        self.marks = ReadMarks(p["state"])
        self.numbers = {}             # item number -> entry, kept until a list shows something
        self.pending = None           # the rest of a paged list or of the help, for more
        self.list_mode = False        # right after a list of messages: a bare number reads one
        self.interactive = False      # in the session, where the menu's choices can be named
        self.hint_after = False       # whether the last command is followed by a next-step line
        self.wants_menu = False       # m or menu was typed at a question: the menu follows the cancel

    # -- output
    def write(self, line):
        self.out.write(line + "\n")

    def flush(self):
        self.out.flush()

    def say(self, line):
        self.write(line)
        self.flush()

    def wrap(self, text):
        for part in textwrap.wrap(text, WIDTH, break_on_hyphens=False) or [""]:
            self.write(part)

    def out_isatty(self):
        try:
            return self.out.isatty()
        except (AttributeError, ValueError):
            return False

    def when(self, t):
        try:
            lt = time.localtime(float(t))
        except (TypeError, ValueError, OverflowError, OSError):
            return "an unknown time"
        return time.strftime("%H:%M" if lt[:3] == time.localtime(self.clock())[:3] else "%b %d %H:%M", lt)

    @staticmethod
    def text_lines(text):
        """Text from the air as lines of at most 40 cells: @ as at, & as and, then the line rules' clean, then
        wrapped here. With it, whether anything was changed."""
        text = str(text or "")
        said = text.replace("@", " at ").replace("&", " and ")
        clean = lines.clean(said, limit=1000000)
        changed = clean != " ".join(text.split())
        return textwrap.wrap(clean, WIDTH, break_on_hyphens=False) or ["No text."], changed

    @staticmethod
    def name(call):
        return lines.clean(str(call or ""), 12) or "unknown"

    # -- the messages
    def poll(self):
        """Every message event, oldest first by its time (the file's order where times are equal)."""
        self.hist.poll()
        return sorted(self.hist.events, key=lambda e: e["t"] if isinstance(e.get("t"), (int, float)) else 0)

    def inbound(self):
        return [e for e in self.poll() if e["dir"] == "in"]

    def unread(self):
        read = self.marks.load()
        return [e for e in self.inbound() if key(e) not in read]

    @staticmethod
    def state_words(e):
        s = e.get("state")
        try:
            tries, of = int(e.get("tries") or 0), int(e.get("of") or chat.TRIES)
        except (TypeError, ValueError):
            tries, of = 0, chat.TRIES
        if s == "sent":
            return f"Sent by internet, try {tries} of {of}." if e.get("via") == "is" else f"Sent try {tries} of {of}."
        words = {"queued": "Waiting.", "acked": "Acknowledged.", "rejected": "Refused.", "failed": "Not acknowledged.",
                 "expired": "Expired."}
        if s in words:
            return words[s]
        w = lines.clean(str(s), 20) or "Unknown"
        return w[0].upper() + w[1:] + "."

    # -- lists, ten a page
    def show(self, rows, order, render, empty, mark=False, numbered=True):
        if not rows:
            self.say(empty)
            return
        if numbered:
            self.numbers = {}
            self.list_mode = True
        self.pending = {"rows": rows, "pos": 0, "order": order, "render": render, "mark": mark, "numbered": numbered}
        self.more()

    def more(self):
        pg = self.pending
        if not pg:
            self.say("Nothing more.")
            return
        if pg.get("kind") == "help":
            chunk = HELP[pg["pos"]:pg["pos"] + self.page] if self.page else HELP[pg["pos"]:]
            for line in chunk:
                self.write(line)
            pg["pos"] += len(chunk)
            if pg["pos"] < len(HELP):
                self.write("Type more, or m.")
            else:
                self.write("End of help. Type m for the menu.")
                self.pending = None
            self.flush()
            return
        rows, start = pg["rows"], pg["pos"]
        chunk = rows[start:start + self.page] if self.page else rows[start:]
        changed = False
        for n, e in enumerate(chunk, start + 1):
            if pg["numbered"]:
                self.numbers[n] = e
            changed = pg["render"](n, e) or changed
        pg["pos"] += len(chunk)
        if changed:
            self.write("Some characters were changed.")
        if pg["pos"] < len(rows):
            # In the session the next-step line after it names more; one line, not two that disagree.
            self.write(f"{pg['pos']} of {len(rows)}." if self.interactive else f"{pg['pos']} of {len(rows)}. Type more.")
        else:
            self.write(f"End. {len(rows)} shown, {pg['order']}.")
            self.pending = None
        self.flush()
        if pg["mark"]:                # only after the page's lines were written and flushed
            self.marks.add(key(e) for e in chunk if e["dir"] == "in")

    def render_item(self, n, e, label=None):
        if e["dir"] == "in":
            self.write(f"{n}. {label}. {self.name(e['call'])}, {self.when(e['t'])}." if label else
                       f"{n}. From {self.name(e['call'])}, {self.when(e['t'])}.")
        else:
            self.write(f"{n}. To {self.name(e['call'])}, {self.when(e['t'])}. {self.state_words(e)}")
        text, changed = self.text_lines(e.get("text"))
        for line in text:
            self.write(line)
        return changed

    def cmd_new(self, mark=True):
        rows = self.unread()
        self.show(rows, "oldest first", lambda n, e: self.render_item(n, e, "New"), "No new messages.", mark=mark)

    def cmd_list(self, arg=None):
        rows = list(reversed(self.poll()))
        if arg:
            if number(arg) is not None:
                rows = rows[:number(arg)]
            else:
                call = aprs.valid_call(arg)
                if not call:
                    self.say(f"Unknown: {self.name(arg)}. Type help.")
                    return 2
                rows = [e for e in rows if e["call"] == call]
        read = self.marks.load()

        def render(n, e):
            if e["dir"] == "in":
                return self.render_item(n, e, "Read" if key(e) in read else "New")
            return self.render_item(n, e)

        self.show(rows, "newest first", render, "No messages.")
        return 0

    def cmd_sent(self):
        rows = [e for e in reversed(self.poll()) if e["dir"] == "out"]

        def render(n, e):
            self.write(f"{n}. {self.state_words(e)} {self.name(e['call'])}, {self.when(e['t'])}.")
            text, changed = self.text_lines(e.get("text"))
            for line in text:
                self.write(line)
            return changed

        self.show(rows, "newest first", render, "No messages sent.")

    def no_such(self):
        """The line for a number that names no message: none at all yet, or how to see the numbers."""
        if not self.poll():
            self.say(NONE_YET)
        else:
            self.say(NO_NUMBER if self.interactive else "No such message number.")

    def ensure_numbers(self):
        """Before any list was shown, numbers are those of a whole list: every message, newest first."""
        if not self.numbers:
            self.numbers = {n: e for n, e in enumerate(reversed(self.poll()), 1)}

    def cmd_read(self, n, mark=True):
        e = self.numbers.get(n)
        if not e:
            self.no_such()
            return 1
        if e["dir"] == "in":
            self.write(f"{n}. From {self.name(e['call'])}, {self.when(e['t'])}.")
            how = "internet" if e.get("via") == "is" else "radio"
            num = lines.clean(str(e.get("id") or ""), 5)
            self.write(f"By {how}, number {num}." if num else f"By {how}, no number.")
        else:
            self.write(f"{n}. To {self.name(e['call'])}, {self.when(e['t'])}.")
            self.write(self.state_words(e))
        text, changed = self.text_lines(e.get("text"))
        for line in text:
            self.write(line)
        if changed:
            self.write("Some characters were changed.")
        if e["dir"] == "in" and e.get("acked_as") and not e.get("noack"):
            # A message to the bare call that the engine acknowledged, with ack_bare_call on.
            to = self.name(e.get("to")) if e.get("to") else ""
            self.write(f"To {to}. Acknowledged by this station." if to else "Acknowledged by this station.")
        elif e["dir"] == "in" and (e.get("noack") or (e.get("to") and e["to"] != self.call)):
            to = self.name(e.get("to")) if e.get("to") else ""
            self.write(f"To {to}. Not answered by this station." if to else "Not answered by this station.")
        self.flush()
        if mark and e["dir"] == "in":
            self.marks.add([key(e)])
        return 0

    def cmd_unread(self, n):
        e = self.numbers.get(n)
        if not e:
            self.no_such()
            return 1
        if e["dir"] != "in":
            self.say(f"Not changed: {n} is a message out.")
            return 1
        self.marks.discard(key(e))
        self.say(f"Unread again: message {n}.")
        return 0

    # -- the packet log
    def stations(self, window):
        now = self.clock()
        today = datetime.fromtimestamp(now).date()
        found = {}
        for day in (today - timedelta(days=1), today):
            path = os.path.join(self.p["logdir"], f"aprs-{day:%Y-%m-%d}.raw")
            try:
                f = open(path, "rb")
            except OSError:
                continue
            with f:
                for raw in f:
                    heard = rx_station(raw, day, self.call)
                    if not heard:
                        continue
                    call, t, pos = heard
                    if t > now or now - t > window:
                        continue
                    st = found.setdefault(call, {"t": 0.0, "pos": None, "pos_t": 0.0})
                    st["t"] = max(st["t"], t)
                    if pos and t >= st["pos_t"]:
                        st["pos"], st["pos_t"] = pos, t
        return found

    def cmd_heard(self, word="1h"):
        if word not in WINDOWS:
            self.say(f"Unknown: {self.name(word)}. Type help.")
            return 2
        found = self.stations(WINDOWS[word])
        rows = []
        for call, st in found.items():
            if self.home and st["pos"]:
                km, brg = aprs.distance_bearing(self.home[0], self.home[1], st["pos"][0], st["pos"][1])
                rows.append(((0, km, -st["t"]), call, st, km, brg))
            else:
                rows.append(((1, 0, -st["t"]), call, st, None, None))
        rows.sort(key=lambda r: r[0])

        def render(n, r):
            _, call, st, km, brg = r
            if km is not None:
                dist = f"{km:.1f} km" if self.units == "km" else f"{km / 1.609344:.1f} miles"
                self.write(f"{call}. {dist} {aprs.dir_word(brg)}, {self.when(st['t'])}.")
            elif self.home:
                self.write(f"{call}. No position, {self.when(st['t'])}.")
            else:
                self.write(f"{call}. Heard {self.when(st['t'])}.")
            return False

        self.show(rows, "nearest first", render, "Nobody heard.", numbered=False)
        return 0

    # -- the engine
    def unreachable(self):
        """Where it looked and what to check, from d750-aprs's own words, the path made safe for a line."""
        return aprs.unreachable_lines(lines.clean(self.p["sock"], 200))

    def refuse(self, why):
        """A refusal line; when the engine could not be reached, where it looked and what to check too."""
        self.write(why)
        if why == NOT_REACHED:
            for line in self.unreachable()[1:]:
                self.write(line)
        self.flush()

    def cmd_status(self):
        zone = lines.clean(time.strftime("%Z", time.localtime(self.clock())), 12) or "local time"
        try:
            s = ask(self.p["sock"], "status", self.timeout)
        except NoConnect:
            for line in self.unreachable():
                self.write(line)
            self.write(f"Times are in {zone}.")
            self.flush()
            return 1
        except NoAnswer:
            self.write("Engine: no answer.")
            self.write(f"Times are in {zone}.")
            self.flush()
            return 1
        self.write("Engine running.")
        self.write("Transmit on." if "transmitting on" in s else "Transmit off.")
        self.write("Radio path: off, APRS-IS only." if "rf is off" in s else
                   "Radio path: TNC not connected." if "TNC not connected" in s else
                   "Radio path: TNC connected." if "TNC connected" in s else "Radio path: unknown.")
        self.write("Internet path: connected." if "iGate on, server" in s or "APRS-IS only, server" in s else
                   "Internet path: not connected." if "iGate on, not connected" in s
                   or "APRS-IS only, not connected" in s else
                   "Internet path: off." if "iGate off" in s else "Internet path: unknown.")
        m = re.search(r"(\d+) messages? waiting", s)
        self.write(f"Outgoing waiting: {m.group(1)}." if m else "Outgoing waiting: unknown.")
        self.write(f"Times are in {zone}.")
        self.flush()
        return 0

    def sending_state(self):
        """None when sending may go on; else the line that says why not. Every failure keeps sending locked."""
        try:
            raw = ask(self.p["sock"], "state", self.timeout)
        except NoConnect:
            return NOT_REACHED
        except Exception:
            return "Sending waits for the engine update. Reading works."
        try:
            st = json.loads(raw)
            ok = isinstance(st, dict) and type(st.get("capability")) is int and st["capability"] in KNOWN_CAPABILITIES
        except Exception:
            ok = False
        if not ok:
            return "Sending waits for the engine update. Reading works."
        if st.get("transmit") is not True:
            return "Not sent: transmit is off."
        return None

    def check_call(self, word):
        call = aprs.valid_call(word or "")
        if not call or call in (self.call, self.base):
            return None
        return call

    def preview(self, call, text):
        """The preview lines and the one text to send, or a refusal line and None."""
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
            return "Not sent. The text has a control character.", None
        if not text.isascii():
            return "Not sent. The text has a character outside plain ASCII.", None
        joined = " ".join(aprs.message_parts(text))
        parts = aprs.message_parts(joined)        # what the engine will make of it, exactly
        if not parts:
            return "Not sent. There is no text.", None
        shown = [f"To: {call}.", f"Parts: {len(parts)}."]
        for n, part in enumerate(parts, 1):
            shown.append(f"Part {n}:")
            shown += textwrap.wrap(part, WIDTH, break_on_hyphens=False)
        for line in shown:
            found = lines.problems(line)
            if lines.NOT_ALLOWED in found:
                return "Not sent. The text has a character a line cannot show.", None
            if found:
                return f"Not sent. The text has {found[0]}.", None
        return shown, joined

    def send(self, call_word, text, yes=False, one_shot=False):
        """The send: refusals first, then the preview, then a fresh yes, then one send line. An exit code:
        0 queued, 1 refused or not sent, 2 a one-shot preview without --yes."""
        if one_shot and not yes:
            call = self.check_call(call_word)
            if not call:
                self.say("Not sent. Not a call sign this mailbox sends to.")
                return 1
            shown, joined = self.preview(call, text)
            if joined is None:
                self.say(shown)
                return 1
            for line in shown:
                self.write(line)
            self.say("Not sent: put --yes first to send.")
            return 2
        if not (self.inp.isatty() and self.out_isatty()):
            self.say("Not sent: sending needs a terminal.")
            return 1
        why = self.sending_state()
        if why:
            self.refuse(why)
            return 1
        call = self.check_call(call_word)
        if not call:
            self.say("Not sent. Not a call sign this mailbox sends to.")
            return 1
        shown, joined = self.preview(call, text)
        if joined is None:
            self.say(shown)
            return 1
        for line in shown:
            self.write(line)
        self.flush()
        if not yes:
            self.inp.flush()               # whatever was typed or pasted before the preview is dropped
            self.say("Type yes to send. Anything else cancels.")
            answer = self.inp.readline()
            if answer != "yes":
                self.wants_menu = (answer or "").strip().lower() in ("m", "menu")
                self.cancel(CANCEL_SEND)
                return 1
        try:
            reply = ask(self.p["sock"], f"send {call} {joined}", self.timeout)
        except NoConnect:
            self.refuse(NOT_REACHED)
            return 1
        except NoAnswer:
            self.say("No answer from the engine. It may be queued. Type sent before sending again.")
            return 1
        self.wrap(lines.clean(reply, 200) or "The engine gave an empty answer.")
        self.flush()
        return 0 if reply.startswith("Queued") else 1

    def ask_line(self, prompt):
        self.say(prompt)
        line = self.inp.readline()
        return None if line is None else line.strip()

    def ask_answer(self, prompt):
        """One guided question; None when the answer is empty, q, m, menu or the end of input. m and menu also
        ask for the menu after the cancel line, so neither is ever taken as a call sign or a text."""
        answer = self.ask_line(prompt)
        if answer and answer.lower() in ("m", "menu"):
            self.wants_menu = True
            return None
        if not answer or answer.lower() == "q":
            return None
        return answer

    def cancel(self, words):
        """The cancel line, then the menu when m or menu was the answer."""
        self.say(words)
        if self.wants_menu:
            self.wants_menu = False
            self.hint_after = self.list_mode = False
            self.menu()

    def send_refusal(self):
        """The line a send would be refused with before any question, or None: the terminal first, then the
        engine, as send() checks them. send() checks them all again before it sends."""
        if not (self.inp.isatty() and self.out_isatty()):
            return "Not sent: sending needs a terminal."
        return self.sending_state()

    def cmd_send(self, line):
        m = re.match(r"\s*\S+(?:\s+(\S+))?(?:\s+(.*\S))?\s*$", line)
        call, text = (m.group(1), m.group(2)) if m else (None, None)
        if call and text:
            return self.send(call, text)           # the one-line form, as before
        why = self.send_refusal()                  # nothing is asked when it could not go
        if why:
            self.refuse(why)
            return 1
        if not call:
            call = self.ask_answer("To which call sign?")
            if not call:
                self.cancel(CANCEL_SEND)
                return 1
        if not self.check_call(call):
            self.say("Not sent. Not a call sign this mailbox sends to.")
            return 1
        text = self.ask_answer("Your message?")
        if not text:
            self.cancel(CANCEL_SEND)
            return 1
        return self.send(call, text)

    def cmd_reply(self, line):
        m = re.match(r"\s*\S+(?:\s+(\S+))?(?:\s+(.*\S))?\s*$", line)
        num, text = (m.group(1), m.group(2)) if m else (None, None)
        if num is not None and number(num) is None:
            self.say("Unknown: give reply N TEXT. Type help.")
            return 2
        if not any(e["dir"] == "in" for e in self.poll()):
            self.say("No messages to reply to yet.")
            return 1
        self.ensure_numbers()
        if num is None:
            why = self.send_refusal()
            if why:
                self.refuse(why)
                return 1
            num = self.ask_answer("Which message number?")
            if not num:
                self.cancel(CANCEL_SEND)
                return 1
        e = self.numbers.get(number(num))
        if not e or e["dir"] != "in":
            self.say("No such message to you. Type 2 to list them.")
            return 1
        if not text:
            why = self.send_refusal()
            if why:
                self.refuse(why)
                return 1
            text = self.ask_answer("Your message?")
            if not text:
                self.cancel(CANCEL_SEND)
                return 1
        return self.send(e["call"], text)

    def cmd_read_ask(self):
        """Choice 3: asks which message, then reads it."""
        if not self.poll():
            self.say(NONE_YET)
            return 1
        self.ensure_numbers()
        answer = self.ask_answer("Which message number?")
        if not answer:
            self.cancel("Cancelled.")              # nothing was being sent
            return 1
        if number(answer) is None:
            self.say(NO_NUMBER)
            return 1
        return self.cmd_read(number(answer))

    def cmd_help(self):
        self.pending = {"kind": "help", "pos": 0}
        self.more()

    # -- the session
    def menu(self):
        for line in MENU:
            self.write(line)
        self.flush()

    def opening(self):
        inbound = self.inbound()
        new = len(self.unread())
        why = self.send_refusal()
        self.write(f"APRS mail for {self.call}.")
        if not inbound:
            self.write("No messages yet.")
            self.write(f"Mail sent to {self.call} shows up here.")
        else:
            count = "No new messages." if new == 0 else "1 new message." if new == 1 else f"{new} new messages."
            self.write(f"{count} {len(inbound)} in all.")
        if why:
            self.write("Reading only.")
            self.write(REASONS.get(why, "Sending is locked."))
            if why == NOT_REACHED:
                for line in self.unreachable()[1:]:
                    self.write(line)
        else:
            self.write("Sending is on.")
        self.write(HOW)
        self.menu()

    def command(self, line):
        """One command typed at the prompt. Sets self.hint_after to whether a next-step line follows."""
        self.hint_after = True
        words = line.split()
        if not words:
            self.hint_after = self.list_mode = False
            self.menu()
            return None
        w, rest = words[0].lower(), words[1:]
        if number(w) is not None and not rest:
            n = number(w)
            if (self.list_mode and n in self.numbers) or w not in CHOICES:
                return self.cmd_read(n)            # right after a list, or a number past the menu
            w = CHOICES[w]
        if w in ("quit", "q", "bye") and not rest:
            return "quit"
        if w in ("m", "menu") and not rest:
            self.hint_after = self.list_mode = False
            self.menu()
            return None
        if w in ("help", "?") and not rest:
            self.hint_after = self.list_mode = False
            return self.cmd_help()
        if w == "more" and not rest:
            if self.pending and self.pending.get("kind") == "help":
                self.hint_after = False
            return self.more()
        if w in ("read", "r") and len(rest) == 1 and number(rest[0]) is not None:
            return self.cmd_read(number(rest[0]))
        if w in ("read", "r") and not rest:
            return self.cmd_read_ask()
        if w == "unread" and len(rest) == 1 and number(rest[0]) is not None:
            return self.cmd_unread(number(rest[0]))
        if w == "send":
            return self.cmd_send(line)
        if w == "reply":
            return self.cmd_reply(line)
        # The lists and status end the numbers' list meaning; a list that shows messages turns it on again.
        if w in ("new", "n") and not rest:
            self.list_mode = False
            return self.cmd_new()
        if w in ("list", "l") and len(rest) <= 1:
            self.list_mode = False
            return self.cmd_list(rest[0] if rest else None)
        if w in ("sent", "s") and not rest:
            self.list_mode = False
            return self.cmd_sent()
        if w in ("heard", "h") and len(rest) <= 1:
            self.list_mode = False
            return self.cmd_heard(rest[0].lower() if rest else "1h")
        if w in ("status", "st") and not rest:
            self.list_mode = False
            return self.cmd_status()
        self.hint_after = False                    # the line below says what to do; nothing else happens
        self.say(f"Unknown: {self.name(w)}. Type help.")
        return None

    def hint(self):
        pg = self.pending
        if pg and pg.get("kind") != "help":
            self.say(NEXT_MORE if pg["numbered"] else NEXT_MORE_ROWS)
        else:
            self.say(NEXT_LIST if self.list_mode else NEXT)

    def prompt(self):
        if self.out_isatty():
            self.out.write(PROMPT)               # the answer is typed after the space
            self.flush()
        else:
            self.say(PROMPT.rstrip())            # a line of its own: no space at its end

    def run(self):
        self.interactive = True
        self.opening()
        while True:
            self.prompt()
            line = self.inp.readline()
            if line is None or self.command(line) == "quit":
                self.say("Bye.")
                return 0
            if self.hint_after:
                self.hint()


# ---------------------------------------------------------------- one-shot commands and the start

def one_shot(box, args, mark):
    cmd, rest = args[0].lower(), args[1:]
    box.page = None
    if cmd == "new" and not rest:
        box.cmd_new(mark=mark)
        return 0
    if cmd == "list" and len(rest) <= 1:
        return box.cmd_list(rest[0] if rest else None)
    if cmd == "sent" and not rest:
        box.cmd_sent()
        return 0
    if cmd == "heard" and len(rest) <= 1:
        return box.cmd_heard(rest[0].lower() if rest else "1h")
    if cmd == "status" and not rest:
        return box.cmd_status()
    if cmd == "read" and len(rest) == 1 and number(rest[0]) is not None:
        # One-shot numbers are those of a whole list: every message, newest first.
        box.numbers = {n: e for n, e in enumerate(reversed(box.poll()), 1)}
        return box.cmd_read(number(rest[0]), mark=mark)
    box.say(f"Unknown: {box.name(cmd)}. Type help.")
    return 2


def main(argv, inp=None, out=None, clock=time.time):
    out = out or sys.stdout
    p = paths()
    refused = test_guard(p)
    if refused:
        out.write(refused + "\n")
        return 1
    args, opts = list(argv), []
    while args and args[0].startswith("-"):
        opts.append(args.pop(0))
    if args and args[0].lower() == "send":
        args.pop(0)
        while args and args[0].startswith("-"):     # options only before CALL; after it, all is text
            opts.append(args.pop(0))
        args = ["send"] + args
    if "--help" in opts or "-h" in opts:
        for line in USAGE:
            out.write(line + "\n")
        return 0
    if any(o not in ("--mark", "--yes") for o in opts):
        out.write("Unknown option. Type aprs-mail --help.\n")
        return 2
    box = Mailbox(p, inp, out, clock)
    if not args:
        if opts:
            out.write("Options go with a one-shot command.\n")
            return 2
        try:
            return box.run()
        except KeyboardInterrupt:
            box.say("Bye.")
            return 0
    if args[0] == "send":
        if len(args) < 3:
            box.say("Usage: aprs-mail --yes send CALL TEXT.")
            return 2
        return box.send(args[1], " ".join(args[2:]), yes="--yes" in opts, one_shot=True)
    return one_shot(box, args, "--mark" in opts)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
