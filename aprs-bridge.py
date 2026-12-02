"""aprs-bridge: the radio computer's half of APRS messages on the roost's web page.

A small HTTP service for one client, the roost's page on the page's server. It reads d750-aprs's message log and packet
log, and asks the engine on its control socket for state and status. Its one write to the engine is the
existing send command, for one message that the bridge itself checked, once, through a one-time id.

It never opens a radio port, has no route that touches transmit, the settings, the radio or the KISS port,
and returns only the fields listed in the roost spec (docs/aprs-bridge.md), never the settings file, which
holds the APRS-IS passcode, and never a traceback.

Every request but /health carries X-Bridge-Auth: v1 TIME NONCE MAC, an HMAC-SHA256 with the shared key over
the lines v1, the method, the path with its query, TIME, NONCE and the SHA-256 of the body. The key never
travels. The peer address, read from the socket, is a second lock.

It shares the mailbox's code by import: aprs-mail.py's Mailbox reads the history, checks the call sign and
the text, and reads the engine's sending state; nothing was moved out of aprs-mail.py.

Written Wednesday, December 2, 2026.
"""

import argparse
import hashlib
import hmac
import http.server
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mail = _load("aprsmail", os.path.join(HERE, "aprs-mail.py"))
aprs, lines = mail.aprs, mail.lines

DEFAULT_PORT = 8010      # the address to listen on and the one to take requests from have no default: both are given
KEY_PATH = os.path.expanduser("~/.config/d750ctrl/aprs-bridge.key")
STATE_PATH = os.path.expanduser("~/.local/state/d750ctrl/aprs-bridge.json")
TAILNET = ipaddress.ip_network("100.64.0.0/10")

SKEW = 60                 # seconds a request's TIME may differ from the bridge's clock
NONCE_KEEP = 300          # seconds a nonce is remembered; a second use is refused
NONCES_MAX = 10000        # past this many remembered nonces, requests are refused: it fails closed
ID_KEEP = 300             # seconds a one-time id from /check is good for
IDS_MAX = 50              # one-time ids kept at once; the oldest goes first
RESULT_KEEP = 1800        # seconds the answer of a used id is kept, so a repeat returns it and sends nothing
REPEAT_KEEP = 600         # the same to and text within this many seconds is refused unless again is true
MAX_BODY = 2048           # bytes in a request body
MAX_PARTS = 3             # parts in one send
PER_MINUTE = 10           # sends a minute
HOUR = 3600
PER_HOUR = aprs.MSG_CAP   # parts an hour, counted by the bridge in its own file, as the engine counts its own
ASK_TIMEOUT = 3           # seconds to wait for the engine's state or status
HANDOVER = 3              # seconds from a /send request to the engine being asked, or it is not sent
SEND_TIMEOUT = 8         # seconds to wait for the engine's answer to send: longer than the mailbox's 5
REQUEST_TIMEOUT = 10      # seconds a request may take to arrive
EVENTS = 500              # message rows in /mailbox
HEARD_WINDOW = 86400      # stations heard: the last day's files only

ENGINE_FIELDS = ("reachable", "sending", "reason", "transmit", "auto_ack", "tnc", "starting", "clock_ok", "igate",
                 "hour_used", "hour_cap")
MESSAGE_FIELDS = ("dir", "call", "to", "text", "id", "t", "via", "state", "tries", "of")
HEARD_FIELDS = ("call", "miles", "direction", "t", "how")
CHECK_FIELDS = ("ok", "reason", "to", "text", "parts", "replaced", "id", "expires", "hour_left")
SEND_FIELDS = ("ok", "reply", "numbers", "may_be_queued", "reason")
REPLACED = "|~{"          # what the message format replaces: | as /, ~ as -, { as (

AUTH = re.compile(r"v1 ([0-9]{1,12}) ([0-9a-f]{32}) ([0-9a-f]{64})")
ESCAPES = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)?|[@-Z\\-_])")


def clean_air(value):
    """Text from the air made safe to leave the bridge: escape codes out, control characters as spaces, every
    other control, format, private-use, surrogate or unassigned character out (right-to-left overrides and
    zero-width characters among them), runs of space as one, ends trimmed. None stays None."""
    if value is None:
        return None
    text = ESCAPES.sub("", str(value))
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cc":
            out.append(" ")
        elif not cat.startswith("C"):
            out.append(ch)
    return " ".join("".join(out).split())


CONTROL_NAMES = {0: "null", 7: "bell", 8: "backspace", 9: "tab", 11: "vertical tab", 12: "form feed", 27: "escape",
                 127: "delete"}


def refused_character(text):
    """The first character of text the mailbox's preview refuses, named for a reason line: a control character
    in words, any other as itself. The characters the message format replaces (| ~ {) are not refused. None
    when no single character is to blame."""
    for ch in text:
        n = ord(ch)
        if n < 0x20 or 0x7F <= n <= 0x9F:
            return CONTROL_NAMES.get(n, f"control character number {n}")
        if ch in REPLACED or ch == " " or ch in lines.MARKS or ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9"):
            continue
        return ch
    return None


def listen_refusal(address):
    """None when the bridge may listen on address; else why not. Never every address, never the tailnet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return f"Refused: {address or 'an empty address'} is not one address."
    if ip.is_unspecified:
        return "Refused: the bridge never listens on every address."
    if ip.is_multicast or (ip.version == 4 and ip in TAILNET):
        return "Refused: the bridge listens on the home address only, never the tailnet's."
    return None


def read_key(path):
    """The 32-byte key from its file of 64 hex characters, or a refusal in words. The key is never shown."""
    try:
        st = os.stat(path)
    except OSError:
        return None, f"Refused: no key file at {path}. Run aprs-bridge-setup."
    if st.st_mode & 0o077:
        return None, f"Refused: the key file {path} can be read by others. It must be mode 0400."
    try:
        with open(path, encoding="ascii") as f:
            text = f.read().strip()
        if not re.fullmatch(r"[0-9a-f]{64}", text):
            raise ValueError
    except (OSError, ValueError, UnicodeDecodeError):
        return None, f"Refused: the key file {path} does not hold 64 hex characters."
    return bytes.fromhex(text), None


def mac(key, method, target, stamp, nonce, body):
    """The hex HMAC-SHA256 of the request, as both halves make it: the lines joined by LF, no line end after."""
    text = "\n".join(["v1", method, target, stamp, nonce, hashlib.sha256(body).hexdigest()])
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


class _NoInput:
    def isatty(self):
        return False

    def readline(self):
        return None

    def flush(self):
        pass


class _NoOutput:
    def write(self, s):
        pass

    def flush(self):
        pass

    def isatty(self):
        return False


class Count:
    """The bridge's own sends of the last hour, in a small file written whole and renamed, so a restart does
    not reset them. A file that cannot be read counts as a full hour from when it was found."""

    def __init__(self, path, clock):
        self.path, self.clock = path, clock
        self.sends = []
        self.full_until = 0.0
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            sends = data["sends"]
            if not isinstance(sends, list):
                raise ValueError
            for s in sends:
                if not (isinstance(s, dict) and isinstance(s.get("t"), (int, float)) and isinstance(s.get("parts"), int)):
                    raise ValueError
            self.sends = sends
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            self.full_until = clock() + HOUR

    def recent(self, keep):
        now = self.clock()
        return [s for s in self.sends if now - s["t"] < keep]      # a time in the future still counts

    def hour_left(self):
        if self.clock() < self.full_until:
            return 0
        return max(0, PER_HOUR - sum(s["parts"] for s in self.recent(HOUR)))

    def minute_used(self):
        return len(self.recent(60))

    def save(self, sends):
        """Writes the list whole, synced, then renames; raises on failure, and then nothing changed."""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "sends": sends}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self.sends = sends

    def add(self, entry):
        keep = [s for s in self.sends if self.clock() - s["t"] < HOUR]
        self.save(keep + [entry])

    def update(self, entry, **changes):
        sends = [dict(s, **changes) if s is entry else s for s in self.sends]
        self.save(sends)


class Bridge:
    """Everything the routes do, apart from HTTP. One Mailbox, read under a lock; one send at a time."""

    def __init__(self, paths, key, allow, state_path=STATE_PATH, clock=time.time, log=None,
                 ask_timeout=ASK_TIMEOUT, send_timeout=SEND_TIMEOUT):
        self.p, self.key, self.allow, self.clock = paths, key, allow, clock
        self.ask_timeout, self.send_timeout = ask_timeout, send_timeout
        self.log_line = log or (lambda line: print(line, flush=True))
        self.box = mail.Mailbox(paths, _NoInput(), _NoOutput(), clock=clock, timeout=ask_timeout)
        self.count = Count(state_path, clock)
        self.read_lock = threading.Lock()          # the Mailbox and its history are read by one thread at a time
        self.send_lock = threading.Lock()          # one send at a time; taken without waiting, else 429
        self.meta_lock = threading.Lock()          # nonces, ids and results
        self.nonces = {}
        self.ids = {}
        self.results = {}
        self.heard_files = {}                      # path: what was read of it, kept between reads

    def log(self, words):
        self.log_line(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.clock()))} {words}")

    # -- the two locks on every request
    def address_ok(self, peer):
        return peer == self.allow

    def auth_ok(self, method, target, header, body):
        m = AUTH.fullmatch(header or "")
        if not m:
            return False
        stamp, nonce, got = m.groups()
        now = self.clock()
        if abs(now - int(stamp)) > SKEW:
            return False
        if not hmac.compare_digest(mac(self.key, method, target, stamp, nonce, body), got):
            return False
        with self.meta_lock:
            for n, t in list(self.nonces.items()):
                if now - t > NONCE_KEEP:
                    del self.nonces[n]
            if nonce in self.nonces or len(self.nonces) >= NONCES_MAX:
                return False
            self.nonces[nonce] = now
        return True

    # -- the engine
    def unreachable(self, sending):
        words = aprs.unreachable_lines(lines.clean(self.p["sock"], 200))
        return (mail.NOT_REACHED + " " + " ".join(words[1:])) if sending else " ".join(words)

    def silent(self, sending):
        """The words for an engine that took the connection and did not answer: its own state, apart from an
        engine that cannot be reached and from a bridge that does not answer."""
        words = f"the engine does not answer. {aprs.CHECK_ENGINE}"
        return ("Not sent: " if sending else "") + (words if sending else words[:1].upper() + words[1:])

    def engine_state(self, timeout=None):
        """One ask of the engine's state: (reachable, why not, state). reachable is False when the socket cannot
        be reached or the engine did not answer; why not is None when it would take a send, else the reason
        in a send's words; state is the engine's state when its capability is known, else None."""
        try:
            raw = mail.ask(self.p["sock"], "state", self.ask_timeout if timeout is None else timeout)
        except mail.NoConnect:
            return False, self.unreachable(True), None
        except mail.NoAnswer:
            return False, self.silent(True), None
        try:
            st = json.loads(raw)
        except ValueError:
            st = None
        if not (isinstance(st, dict) and type(st.get("capability")) is int and st["capability"] in mail.KNOWN_CAPABILITIES):
            return True, "Sending waits for the engine update. Reading works.", None
        if st.get("transmit") is not True:
            return True, "Not sent: transmit is off.", st
        return True, None, st

    def engine(self):
        """The engine's part of /mailbox, from one ask of its state."""
        e = dict.fromkeys(ENGINE_FIELDS)
        reachable, why, st = self.engine_state()
        if st:
            for f in ("transmit", "auto_ack", "tnc", "starting", "clock_ok"):
                e[f] = st[f] if isinstance(st.get(f), bool) else None
            e["igate"] = clean_air(st["igate"]) if isinstance(st.get("igate"), str) else None
            e["hour_used"] = st["sent_last_hour"] if type(st.get("sent_last_hour")) is int else None
            e["hour_cap"] = st["cap"] if type(st.get("cap")) is int else None
        e["reachable"], e["sending"] = reachable, why is None
        if why == self.unreachable(True):
            why = self.unreachable(False)
        elif why == self.silent(True):
            why = self.silent(False)
        e["reason"] = why
        return e

    def hour_left(self, st=None):
        left = self.count.hour_left()
        if st and type(st.get("sent_last_hour")) is int and type(st.get("cap")) is int:
            left = min(left, max(0, st["cap"] - st["sent_last_hour"]))
        return left

    # -- GET /mailbox
    def mailbox(self, since=None):
        with self.read_lock:
            rows = self.box.poll()
            if since is not None:
                rows = [e for e in rows if isinstance(e.get("t"), (int, float)) and e["t"] >= since]
            messages = []
            for e in rows[-EVENTS:]:
                if e.get("dir") not in ("in", "out"):
                    continue
                messages.append({
                    "dir": e["dir"], "call": clean_air(e.get("call")), "to": clean_air(e.get("to")),
                    "text": clean_air(e.get("text")), "id": clean_air(e.get("id")),
                    "t": e["t"] if isinstance(e.get("t"), (int, float)) else None,
                    "via": clean_air(e.get("via")), "state": clean_air(e.get("state")),
                    "tries": e["tries"] if type(e.get("tries")) is int else None,
                    "of": e["of"] if type(e.get("of")) is int else None})
            heard = self.heard()
        engine = self.engine()                           # one ask of the engine, outside the read lock
        return {"read_at": self.clock(), "engine": engine, "messages": messages, "heard": heard}

    def stations(self, window):
        """The mailbox's stations heard, kept between reads: each of the two day files is read again only from
        where the last read stopped, when its size or time changed, and whole when it was replaced or cut."""
        now = self.clock()
        today = datetime.fromtimestamp(now).date()
        wanted = {}
        for day in (today - timedelta(days=1), today):
            path = os.path.join(self.p["logdir"], f"aprs-{day:%Y-%m-%d}.raw")
            wanted[path] = day
            try:
                st = os.stat(path)
            except OSError:
                self.heard_files.pop(path, None)
                continue
            seen = self.heard_files.get(path)
            sign = (st.st_ino, st.st_size, st.st_mtime_ns)
            if seen and seen["sign"] == sign:
                continue
            if not seen or seen["ino"] != st.st_ino or st.st_size < seen["pos"]:
                seen = {"ino": st.st_ino, "sign": None, "pos": 0, "calls": {}, "later": []}
            with open(path, "rb") as f:
                f.seek(seen["pos"])
                data = f.read(max(0, st.st_size - seen["pos"]))
            end = data.rfind(b"\n") + 1                # a line still being written waits for the next read
            for raw in data[:end].split(b"\n")[:-1]:
                heard = mail.rx_station(raw + b"\n", day, self.box.call)
                if heard:
                    seen["later"].append(heard)
            seen["pos"] += end
            seen["sign"] = sign if end == len(data) else None
            self.heard_files[path] = seen
        for path in list(self.heard_files):
            if path not in wanted:
                del self.heard_files[path]
        found = {}
        for seen in self.heard_files.values():
            keep = []
            for call, t, pos in seen["later"]:
                if t > now:                                # a time ahead of the clock waits for it
                    keep.append((call, t, pos))
                    continue
                rec = seen["calls"].setdefault(call, {"t": 0.0, "pos": None, "pos_t": 0.0})
                rec["t"] = max(rec["t"], t)
                if pos and t >= rec["pos_t"]:
                    rec["pos"], rec["pos_t"] = pos, t
            seen["later"] = keep
            for call, rec in seen["calls"].items():
                if now - rec["t"] > window:
                    continue
                st = found.setdefault(call, {"t": 0.0, "pos": None, "pos_t": 0.0})
                st["t"] = max(st["t"], rec["t"])
                if rec["pos"] and now - rec["pos_t"] <= window and rec["pos_t"] >= st["pos_t"]:
                    st["pos"], st["pos_t"] = rec["pos"], rec["pos_t"]
        return found

    def heard(self):
        box, rows = self.box, []
        for call, st in self.stations(HEARD_WINDOW).items():
            if box.home and st["pos"]:
                km, brg = aprs.distance_bearing(box.home[0], box.home[1], st["pos"][0], st["pos"][1])
                rows.append(((0, km, -st["t"]), {"call": clean_air(call), "miles": round(km / 1.609344, 1),
                                                 "direction": aprs.dir_word(brg), "t": st["t"], "how": "radio"}))
            else:
                rows.append(((1, 0, -st["t"]), {"call": clean_air(call), "miles": None, "direction": None,
                                                "t": st["t"], "how": "radio"}))
        return [r for _, r in sorted(rows, key=lambda r: r[0])]

    # -- POST /check
    def prepare(self, to, text):
        """The cleaned call and text, the parts and what was replaced, or a refusal: (fields, reason)."""
        text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
        fields = {"to": None, "text": None, "parts": [], "replaced": []}
        call = self.box.check_call(to)
        if not call:
            return fields, "Not sent: not a call sign this station sends to."
        fields["to"] = call
        shown, joined = self.box.preview(call, text)
        if joined is None:
            ch = refused_character(text)
            if ch:
                return fields, f"Not sent: the character {ch} cannot be sent."
            rest = shown[len("Not sent. "):] if shown.startswith("Not sent. ") else shown   # the mailbox's words
            return fields, "Not sent: " + rest[:1].lower() + rest[1:]
        parts = aprs.message_parts(joined)
        fields.update(text=joined, parts=parts, replaced=sorted({ch for ch in text if ch in REPLACED}))
        if len(parts) > MAX_PARTS:
            return fields, f"Not sent: the text makes {len(parts)} parts; at most {MAX_PARTS} go at once."
        return fields, None

    def limits(self, parts, hour_left):
        if self.count.minute_used() >= PER_MINUTE:
            return f"Not sent: {PER_MINUTE} sends in the last minute, the bridge's limit. Try again in a minute."
        if hour_left < parts:
            return f"Not sent: the hour's limit; {hour_left} parts left this hour."
        return None

    def check(self, to, text):
        answer = dict.fromkeys(CHECK_FIELDS)
        answer.update(ok=False, parts=[], replaced=[])
        fields, why = self.prepare(to, text)                 # the checks read no history: no read lock
        answer.update(fields)
        _, engine_why, st = self.engine_state()
        hour_left = self.hour_left(st)
        answer["hour_left"] = hour_left
        why = why or engine_why or self.limits(len(fields["parts"]), hour_left)
        if why:
            answer["reason"] = why
            return answer
        now = self.clock()
        new_id = secrets.token_hex(16)
        with self.meta_lock:
            self._prune(now)
            while len(self.ids) >= IDS_MAX:
                self.ids.pop(next(iter(self.ids)))
            self.ids[new_id] = {"to": fields["to"], "text": fields["text"], "parts": len(fields["parts"]),
                                "expires": now + ID_KEEP}
        answer.update(ok=True, id=new_id, expires=now + ID_KEEP)
        return answer

    def _prune(self, now):
        for k, v in list(self.ids.items()):
            if now > v["expires"]:
                del self.ids[k]
        for k, v in list(self.results.items()):
            if now - v[0] > RESULT_KEEP:
                del self.results[k]

    # -- POST /send
    @staticmethod
    def refusal(reason, **kw):
        a = {"ok": False, "reply": None, "numbers": [], "may_be_queued": False, "reason": reason}
        a.update(kw)
        return a

    def send(self, the_id, again=False):
        """(HTTP status, answer). One send at a time: a second while one is in hand is 429 at once."""
        started = time.monotonic()
        if not self.send_lock.acquire(blocking=False):
            return 429, self.refusal("Not sent: another send is in hand. Try again in a moment.")
        try:
            return 200, self._send(the_id, again, started + HANDOVER)
        finally:
            self.send_lock.release()

    def _send(self, the_id, again, deadline):
        """The send: handed to the engine within HANDOVER seconds of the request, or not at all. It takes no
        read lock, so a slow /mailbox never holds it back."""
        now = self.clock()
        with self.meta_lock:
            self._prune(now)
            if the_id in self.results:
                return self.results[the_id][1]          # the first answer; nothing is sent again
            held = self.ids.get(the_id)
        if not held:
            return self.refusal("Not sent: that check is unknown or more than 5 minutes old. Check again.")
        # A repeat is one that went, or may have: queued, or no answer. One the engine refused or that never
        # reached it is not a repeat.
        earlier = [s for s in self.count.recent(REPEAT_KEEP) if s.get("to") == held["to"] and s.get("text") == held["text"]
                   and (s.get("ok") or s.get("may_be_queued"))]
        if earlier and not again:
            e = earlier[-1]
            minutes = max(0, int((now - e["t"]) // 60))
            # A repeat says so: repeat, when the first was handed over, and the first one's result, so the page
            # can never show the first one's words as this press's.
            return self.refusal(f"Not sent now: the same message to {held['to']} went {minutes} minutes ago. "
                                "Send again only on purpose.",
                                reply=e.get("reply"), numbers=list(e.get("numbers") or []),
                                may_be_queued=bool(e.get("may_be_queued")), repeat=True, first_at=e["t"],
                                first_ok=bool(e.get("ok")))
        fields, why = self.prepare(held["to"], held["text"])      # everything checked again, just before it goes
        if not why and (fields["to"], fields["text"]) != (held["to"], held["text"]):
            why = "Not sent: the text would change. Check again."
        if not why:
            left = deadline - time.monotonic()
            _, why, st = self.engine_state(timeout=max(0.05, min(self.ask_timeout, left)))
            why = why or self.limits(len(fields["parts"]), self.hour_left(st))
        if not why and time.monotonic() > deadline:
            why = f"Not sent: the checks took longer than {HANDOVER} seconds. Nothing went; try again."
        if why:
            return self.refusal(why)
        with self.meta_lock:
            if self.ids.pop(the_id, None) is None:      # one use: gone before the engine is asked
                return self.refusal("Not sent: that check is unknown or more than 5 minutes old. Check again.")
        entry = {"t": now, "to": held["to"], "text": held["text"], "parts": len(fields["parts"]),
                 "reply": None, "numbers": [], "may_be_queued": True}
        try:
            self.count.add(entry)                        # counted before it goes; a failed save sends nothing
        except OSError:
            answer = self.refusal("Not sent: the bridge could not save its count of the hour.")
            self.log(f"Send to {held['to']}: not sent, the count could not be saved.")
            return answer
        try:
            reply = mail.ask(self.p["sock"], f"send {held['to']} {held['text']}", self.send_timeout)
        except mail.NoConnect:
            answer = self.refusal(self.unreachable(True))
        except mail.NoAnswer:
            answer = self.refusal("No answer from the engine. It may be queued. Look at the sent messages "
                                  "before sending again.", may_be_queued=True)
        else:
            reply = clean_air(reply) or ""
            if reply.startswith("Queued"):
                numbers = re.findall(r"[A-Za-z0-9]+", reply.split(" as ", 1)[1]) if " as " in reply else []
                answer = {"ok": True, "reply": reply, "numbers": numbers, "may_be_queued": False, "reason": None}
            else:
                answer = self.refusal(reply or "The engine gave an empty answer.", reply=reply)
        try:
            self.count.update(entry, reply=answer["reply"], numbers=answer["numbers"], ok=answer["ok"],
                              may_be_queued=answer["may_be_queued"])
        except OSError:
            pass                                         # the send already happened; its count is saved
        with self.meta_lock:
            self.results[the_id] = (now, answer)
        said = answer["reply"] if answer["ok"] else answer["reason"]
        self.log(f"Send to {held['to']}: {lines.clean(said or '', 160)}")
        return answer


class Handler(http.server.BaseHTTPRequestHandler):
    """The routes, and nothing else. No CORS, no OPTIONS, no detail in a refusal."""
    server_version = "aprs-bridge"
    sys_version = ""
    timeout = REQUEST_TIMEOUT
    bridge = None                                       # set by make_server

    def log_message(self, *args):                       # the bridge logs its own lines, never a header
        pass

    def send_error(self, code, message=None, explain=None):
        self._bare(code)

    def _bare(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _json(self, code, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code, text):
        body = text.encode("ascii")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, why):
        self.bridge.log(f"Refused: {why}, from {lines.clean(str(self.client_address[0]), 60)}.")
        self._bare(403)

    def _route(self, method):
        b = self.bridge
        try:
            if not b.address_ok(self.client_address[0]):
                return self._refuse("an address that is not the page's")
            path = urllib.parse.urlsplit(self.path).path
            if method == "GET" and path == "/health" and self.path == "/health":
                return self._text(200, "ok")
            body = b""
            if method == "POST":
                try:
                    n = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    return self._bare(411)
                if n < 0 or n > MAX_BODY:
                    return self._bare(413)
                body = self.rfile.read(n)
                if len(body) != n:
                    return self._bare(400)
            elif self.headers.get("Content-Length") not in (None, "0"):
                return self._bare(400)
            if method not in ("GET", "POST") or not b.auth_ok(method, self.path, self.headers.get("X-Bridge-Auth"), body):
                return self._refuse("a request without a good signature")
            if method == "GET" and path == "/mailbox":
                return self._mailbox()
            if method == "POST" and path in ("/check", "/send") and self.path == path:
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return self._bare(415)
                try:
                    data = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    return self._json(400, {"reason": "Fail: the body is not JSON."})
                return self._check(data) if path == "/check" else self._send(data)
            return self._bare(404)
        except Exception as e:                           # never a traceback to the page
            b.log(f"Error: {type(e).__name__} in {method}.")
            try:
                self._json(500, {"reason": "Fail: the bridge met an error. Its log says which."})
            except Exception:
                pass

    def _mailbox(self):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
        if set(query) - {"since"} or len(query.get("since", [])) > 1:
            return self._json(400, {"reason": "Fail: the only question is since."})
        since = None
        if "since" in query:
            try:
                since = float(query["since"][0])
            except ValueError:
                return self._json(400, {"reason": "Fail: since is a number of seconds."})
        return self._json(200, self.bridge.mailbox(since))

    def _check(self, data):
        if not (isinstance(data, dict) and set(data) == {"to", "text"} and isinstance(data["to"], str)
                and isinstance(data["text"], str) and len(data["to"]) <= 20):
            return self._json(400, {"reason": "Fail: give to and text, as text, and nothing else."})
        return self._json(200, self.bridge.check(data["to"], data["text"]))

    def _send(self, data):
        if not (isinstance(data, dict) and "id" in data and set(data) <= {"id", "again"}
                and isinstance(data["id"], str) and re.fullmatch(r"[0-9a-f]{32}", data["id"])
                and isinstance(data.get("again", False), bool)):
            return self._json(400, {"reason": "Fail: give id, and again as true or false, and nothing else."})
        code, answer = self.bridge.send(data["id"], data.get("again", False))
        return self._json(code, answer)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_HEAD(self):
        self._route("HEAD")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def do_PATCH(self):
        self._route("PATCH")

    def do_OPTIONS(self):
        self._route("OPTIONS")


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(bridge, listen, port):
    """The server on one address and port; raises the bind's OSError, refuses every-address and the tailnet."""
    why = listen_refusal(listen)
    if why:
        raise ValueError(why)
    handler = type("BridgeHandler", (Handler,), {"bridge": bridge})
    return Server((listen, port), handler)


def serve(bridge, listen, port, tries=30, wait=10, sleep=time.sleep):
    """Binds, retrying while the home address is not up yet, then serves. Returns an exit code."""
    for n in range(tries):
        try:
            server = make_server(bridge, listen, port)
            break
        except OSError as e:
            if n == 0:
                bridge.log(f"Waiting: cannot listen on {listen} port {port} yet ({lines.clean(e.strerror or 'error', 60)}). "
                           f"Trying every {wait} seconds.")
            sleep(wait)
    else:
        bridge.log(f"Fail: could not listen on {listen} port {port}. The service will start it again.")
        return 1
    bridge.log(f"Listening on {listen} port {server.server_address[1]}, for {bridge.allow} only.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv, clock=time.time, log=None, sleep=time.sleep):
    ap = argparse.ArgumentParser(prog="aprs-bridge", description="The roost's way to APRS messages, through d750-aprs.")
    ap.add_argument("--listen", help="the one address to listen on; no default, it must be given")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--allow", help="the one address requests may come from; no default, it must be given")
    ap.add_argument("--key", default=KEY_PATH)
    ap.add_argument("--state", default=STATE_PATH)
    args = ap.parse_args(argv)
    say = log or (lambda line: print(line, flush=True))
    if args.listen is None:
        say("Refused: give --listen ADDRESS, the station computer's address to listen on.")
        return 2
    if args.allow is None:
        say("Refused: give --allow ADDRESS, the page's server's address, the one requests may come from.")
        return 2
    why = listen_refusal(args.listen)
    if why:
        say(why)
        return 2
    try:
        ipaddress.ip_address(args.allow)
    except ValueError:
        say("Refused: --allow is one address.")
        return 2
    key, why = read_key(args.key)
    if why:
        say(why)
        return 1
    paths = {"sock": aprs.SOCK, "logdir": aprs.LOGDIR, "conf": aprs.CONF,
             "state": os.path.expanduser("~/.local/state/d750ctrl/aprs-mail.json")}   # the mailbox's; never written here
    bridge = Bridge(paths, key, args.allow, args.state, clock=clock, log=log)
    return serve(bridge, args.listen, args.port, sleep=sleep)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
