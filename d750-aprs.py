"""d750-aprs: APRS through the TM-D750's own TNC in KISS mode.

The daemon reads KISS frames from the radio's TNC port, says each packet as
one plain line, beacons the home station on a timer, sends and acknowledges
APRS messages, and shares the TNC with other programs on KISS TCP.

Nothing transmits until transmitting is switched on. With it off, beacons,
acknowledgements, messages and frames from KISS clients are all held back.

With rf = off it leaves the radio alone and works over APRS-IS only: it never
opens the TNC port, shares no KISS, never digipeats and sends nothing on the
air, while the beacon, the status message and messages go by APRS-IS.

As an iGate (igate = rx) it also passes what the radio hears to APRS-IS, by
the usual rules, and never transmits anything from the internet on the air.
Through the same login it sends this station's own messages and
acknowledgements to APRS-IS when needed: an acknowledgement for a message
that came by APRS-IS, and a message the radio could not deliver.

The station's own messages and acknowledgements have limits of their own:
acknowledgements only for this exact call (and, with ack_bare_call on, for the
bare call, sent from the bare call) and per sender and per hour, 60
messages an hour, nothing in the first minute after a start or while the
clock reads earlier than the saved state, and nothing older than 30 minutes.
The waiting messages are kept in aprs-outbox.json beside the state file, and
one lock lets only one daemon run.
"""

import asyncio
import json
import math
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

CONF = os.path.expanduser("~/.config/d750ctrl/aprs.conf")
STATE = os.path.expanduser("~/.local/state/d750ctrl/aprs.json")
LOGDIR = os.path.expanduser("~/.local/share/d750ctrl/log")
MESSAGES = os.path.join(LOGDIR, "messages.jsonl")   # every APRS message to or from us, one JSON event a line
RUN_USER = "/run/user"    # where the login manager keeps each user's runtime folder; D750_APRS_RUN_USER moves it for tests


def runtime_dir(env=None):
    """The runtime folder, the same for the daemon and every client: XDG_RUNTIME_DIR when it is set; else
    /run/user/UID when that folder exists and belongs to this user (a one-command SSH session has no
    XDG_RUNTIME_DIR, yet the daemon under systemd listens there); else ~/.cache, as before."""
    env = os.environ if env is None else env
    if env.get("XDG_RUNTIME_DIR"):
        return env["XDG_RUNTIME_DIR"]
    uid = os.getuid()
    folder = os.path.join(env.get("D750_APRS_RUN_USER") or RUN_USER, str(uid))
    try:
        st = os.stat(folder)
        if os.path.isdir(folder) and st.st_uid == uid:
            return folder
    except OSError:
        pass
    return os.path.expanduser("~/.cache")


SOCK = os.path.join(runtime_dir(), "d750-aprs.sock")
CHECK_ENGINE = "Check: systemctl --user status d750-aprs"


def unreachable_lines(path):
    """What a client says when the socket cannot be reached: not that the engine is stopped, which it cannot
    know, but where it looked and what to check. Each line keeps the line rules."""
    return ["Cannot reach the engine.", f"Looked at the socket: {path}.", CHECK_ENGINE]
VERSION = "0.2.0-alpha.1"
BEACON_WAIT = 60          # seconds to watch APRS-IS for our beacon after it goes out on the air
DIGI_PER_MINUTE = 20      # the digipeater repeats at most this many packets a minute
DIGI_WORDS = {"off": "Digipeater off", "fillin": "Fill-in digipeater", "wide": "Wide digipeater"}
# Uptime Kuma push URLs: each file holds one push URL, nothing else. Each push is skipped while its file is missing.
PUSH_FILES = {w: f"~/.config/kuma-push-url-aprs-{w}" for w in ("tnc", "igate", "heard", "beacon")}
HEARTBEAT = 300           # seconds between pushes that say the TNC and the iGate link are up
CHECK_AFTER = 120         # seconds after the radio comes back before the TNC reset, then the check beacon
CYCLE_GAP = 1800          # at most one automatic power cycle in this many seconds
RESTART_GAP = 180         # the TNC port back within this many seconds: the radio restarted, not switched off
RESTART_FOLD = 120        # a second restart within this many seconds of the last is the same one: it dropped twice
# The station's own messages and acknowledgements.
HOUR = 3600
START_HOLD = 60           # seconds after a start before any message or acknowledgement of its own goes out
EXPIRE = 1800             # no try of a message starts later than this many seconds after it was queued
RF_TRIES = 5              # radio tries, at 0, 30, 90, 210 and 450 seconds
RF_WAITS = (30, 60, 120, 240, 480)   # the wait after radio try 1, 2, 3, 4 and 5
IS_TRIES = 3              # APRS-IS tries, after the radio's
IS_GAP = 60               # seconds between APRS-IS tries
TNC_DOWN = 60             # seconds the TNC is down before a waiting message moves to APRS-IS
RF_TO_IS = 30             # no APRS-IS try within this many seconds of the same message's last radio try
MSG_CAP = 60              # messages queued in any hour, each part counted
ACK_PER_SENDER = 10       # acknowledgements to one sender in any hour
ACK_ALL = 120             # acknowledgements to all senders in any hour
PUSH_CAP = 20             # message notices in any hour
SEEN_KEEP = 1800          # seconds a message is remembered, so a repeat is not a new one
OWN_KEEP = 120            # seconds a frame this station sent is remembered, so the digipeater never repeats it
LOCKED_WORDS = "Another d750-aprs daemon holds the lock. This one stops."
REFUSED_NAMES = ("BLN", "NWS", "SKY", "CWA", "BOM")


def radio_on_usb(vendor="2166"):
    """Whether the TM-D750 shows on USB at all. Switched off, both its USB devices are gone; that is the
    radio off, a normal state at night, not a fault."""
    import glob
    for f in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        try:
            if open(f).read().strip() == vendor:
                return True
        except OSError:
            pass
    return False


def _quietly(*cmd_or_url):
    """Run a command or fetch a URL in the background; errors are dropped, nothing waits on it."""
    def work():
        try:
            if cmd_or_url[0].startswith("http"):
                urllib.request.urlopen(cmd_or_url[0], timeout=10).read()
            else:
                subprocess.run(cmd_or_url, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


def push_url(base, msg, up=True):
    """A Kuma push URL from the one in the file, with this status and message."""
    return base.split("?", 1)[0] + "?" + urllib.parse.urlencode({"status": "up" if up else "down", "msg": msg, "ping": ""})


def span_words(seconds):
    """A time span as a notice says it: under a minute, 13 min, 2 h, 3 h 4 min."""
    m = int(seconds // 60)
    if m < 1:
        return "under a minute"
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h" + (f" {m % 60} min" if m % 60 else "")


def valid_call(text):
    """A call sign in capitals, or None: ASCII only, a base of 3 to 6 letters and digits with at least one
    of each, then optionally - and an SSID of 1 to 15 without a leading zero. N0CALL and names that start
    BLN, NWS, SKY, CWA or BOM are refused. Never raises."""
    if not isinstance(text, str):
        return None
    call = text.strip()
    if not call.isascii():
        return None
    call = call.upper()
    if not re.fullmatch(r"[A-Z0-9]{3,6}(?:-(?:[1-9]|1[0-5]))?", call):
        return None
    base = call.split("-")[0]
    if not (any(c.isdigit() for c in base) and any(c.isalpha() for c in base)):
        return None
    if base == "N0CALL" or base.startswith(REFUSED_NAMES):
        return None
    return call


def no_controls(text):
    """Text with every control character (C0, DEL and C1) replaced by a space, so it stays one line."""
    return "".join(" " if ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F else ch for ch in text)

DEFAULTS = {
    "call": "N0CALL",
    "tnc": "/dev/d750-tnc",
    "lat": "",
    "lon": "",
    "symbol": "/-",
    "comment": "",
    "beacon_freq": "",
    "rf": "on",
    "path": "WIDE1-1,WIDE2-1",
    "interval": "30",
    "transmit": "off",
    "auto_ack": "on",
    "ack_bare_call": "off",
    "kiss_listen": "127.0.0.1:8001",
    "units": "mi",
    "tocall": "APZ750",
    "tnc_lines": "raised",
    "igate": "off",
    "aprsis_server": "noam.aprs2.net:14580",
    "aprsis_pass": "",
    "aprsis_beacon": "fallback",
    "digi": "off",
    "digi_aliases": "",
    "digi_max_hops": "2",
    "digi_viscous": "0",
    "digi_dupe": "30",
    "notify": "on",
    "notify_topic": "aprs",
    "restart_check": "on",
    "deaf_minutes": "90",
    "notify_restarts": "all",
    "restart_cycle_minutes": "184",
    "restart_slack_minutes": "10",
    "restart_limit": "8",
    "notify_good_news": "on",
    "daily_note": "",
    "power_cycle_cmd": "",
    "status": "",
    "status_interval": "360",
    "kiss_txdelay": "30",
    "kiss_persist": "255",
    "kiss_slottime": "10",
}

# ---------------------------------------------------------------- settings


RF_LINE = re.compile(r"rf\s*[=:]\s*(.*)", re.IGNORECASE)


def _conf_lines(path):
    """(line number, text without its comment) for each line of the settings file that holds anything. utf-8-sig,
    so a byte-order mark on the first line is not part of the first key."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return [(n, t) for n, t in ((n, line.split("#", 1)[0].strip()) for n, line in enumerate(f, 1)) if t]


def load_conf(path=CONF):
    """The settings: key = value, a # starts a comment. rf alone is read however it is written, RF or rf, with =
    or :, since a wrong form must never leave the radio's TNC opened by mistake; conf_notes says so in the log."""
    conf = dict(DEFAULTS)
    for _, line in _conf_lines(path):
        if "=" in line:
            k, v = line.split("=", 1)
            conf[k.strip()] = v.strip()
        m = RF_LINE.fullmatch(line)
        if m:
            conf["rf"] = m.group(1).strip()
    return conf


def conf_notes(path=CONF):
    """A line for the log for each line of the settings file that is not a known key = value: ignored, or, for
    rf, read anyway and how it should be written."""
    notes = []
    for n, line in _conf_lines(path):
        m = RF_LINE.fullmatch(line)
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key in DEFAULTS:
            continue
        if m:
            notes.append(f"aprs.conf line {n}: read as rf = {no_controls(m.group(1).strip())[:20] or 'nothing'}. "
                         f"Write it as rf = value.")
        elif key is None:
            notes.append(f"aprs.conf line {n} is not key = value, so it is ignored.")
        else:
            notes.append(f"aprs.conf line {n}: unknown setting {no_controls(key)[:20]}, ignored.")
    return notes


def set_conf(key, value, path=CONF):
    """Change one key in the settings file, keeping its comments and order."""
    lines = open(path, encoding="utf-8-sig").read().splitlines() if os.path.exists(path) else []
    done = False
    for i, line in enumerate(lines):
        if re.match(rf"^\s*{re.escape(key)}\s*=", line):
            lines[i] = f"{key} = {value}"
            done = True
    if not done:
        lines.append(f"{key} = {value}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # The settings hold the exact home position: owner only, whatever the umask.
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path + ".tmp", 0o600)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- KISS framing

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD


def kiss_params(conf):
    """KISS settings for the TNC: TX delay (10 ms units), persistence, slot time (10 ms units), half duplex.
    Sent on every connect: after a brownout restart on November 11, 2026 the TM-D750's TNC took commands
    but sent no frames until these were set again; a power cycle did not clear it."""
    out = b""
    for cmd, key in ((1, "kiss_txdelay"), (2, "kiss_persist"), (3, "kiss_slottime")):
        out += bytes([0xC0, cmd, max(0, min(255, int(conf.get(key) or DEFAULTS[key]))), 0xC0])
    return out + bytes([0xC0, 5, 0, 0xC0])


def kiss_encode(data, port=0):
    out = bytearray([FEND, (port << 4) & 0xF0])
    for b in data:
        if b == FEND:
            out += bytes([FESC, TFEND])
        elif b == FESC:
            out += bytes([FESC, TFESC])
        else:
            out.append(b)
    out.append(FEND)
    return bytes(out)


class KissReader:
    """Collects bytes and gives back whole data frames, without the command byte."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        frames = []
        for b in data:
            if b == FEND:
                if self.buf:
                    frame = self._unescape(self.buf)
                    if frame and frame[0] & 0x0F == 0:
                        frames.append(frame[1:])
                self.buf = bytearray()
            else:
                self.buf.append(b)
        return frames

    @staticmethod
    def _unescape(buf):
        out, esc = bytearray(), False
        for b in buf:
            if esc:
                out.append(FEND if b == TFEND else FESC if b == TFESC else b)
                esc = False
            elif b == FESC:
                esc = True
            else:
                out.append(b)
        return bytes(out)


# ---------------------------------------------------------------- AX.25 UI frames


def _addr_decode(b):
    call = "".join(chr(c >> 1) for c in b[:6]).strip()
    ssid = (b[6] >> 1) & 0x0F
    return (f"{call}-{ssid}" if ssid else call), bool(b[6] & 0x80), bool(b[6] & 0x01)


def _addr_encode(text, last=False, repeated=False):
    call, _, ssid = text.upper().partition("-")
    call = call[:6].ljust(6)
    b = bytearray((ord(c) << 1) for c in call)
    b.append(0x60 | ((int(ssid or 0) & 0x0F) << 1) | (0x80 if repeated else 0) | (0x01 if last else 0))
    return bytes(b)


def ax25_decode(frame):
    """An AX.25 UI frame as (source, dest, [(digi, repeated)], info), or None."""
    addrs, i = [], 0
    while i + 7 <= len(frame):
        call, hbit, last = _addr_decode(frame[i:i + 7])
        addrs.append((call, hbit))
        i += 7
        if last:
            break
    else:
        return None
    if len(addrs) < 2 or i + 2 > len(frame):
        return None
    control, pid = frame[i], frame[i + 1]
    if control & 0xEF != 0x03 or pid != 0xF0:
        return None
    dest, source = addrs[0][0], addrs[1][0]
    digis = addrs[2:]
    info = frame[i + 2:].decode("latin-1")
    return source, dest, digis, info


def ax25_encode(source, dest, path, info):
    digis = [p for p in path if p]
    out = bytearray(_addr_encode(dest))
    out += _addr_encode(source, last=not digis)
    for n, d in enumerate(digis):
        out += _addr_encode(d, last=n == len(digis) - 1)
    out += bytes([0x03, 0xF0]) + info.encode("latin-1", "replace")
    return bytes(out)


def tnc2(source, dest, digis, info):
    """The packet in the usual one-line text form: SOURCE>DEST,DIGI*:info."""
    last_rep = max((n for n, (_, rep) in enumerate(digis) if rep), default=-1)
    path = [d + ("*" if n == last_rep else "") for n, (d, _) in enumerate(digis)]
    return f"{source}>{','.join([dest] + path)}:{info}"


# ---------------------------------------------------------------- digipeater

MAX_DIGIS = 8   # AX.25 allows eight digipeater addresses


def next_hop(digis, mycall, mode, aliases=(), max_hops=2):
    """The path after this station repeats a packet, as ([(call, used)], kind), or (None, None) to stay quiet.

    The first unused hop decides:
    - our call, or an alias: it is marked used, an alias replaced by our call. Kind "call".
    - WIDE1-1 (fill-in and wide): replaced by our call, used. Kind "fillin".
    - WIDEn-N, n from 2 up to max_hops (wide only): our call goes in front, used, and N drops by one; at 0
      the WIDEn is used up. With eight hops already, only N drops. Kind "wide".
    Never: a packet we have repeated already, WIDEn-N asking more than max_hops, or N above n.
    """
    me = mycall.upper()
    if mode not in ("fillin", "wide") or any(d.upper() == me and used for d, used in digis):
        return None, None
    i = next((n for n, (_, used) in enumerate(digis) if not used), None)
    if i is None:
        return None, None
    hop = digis[i][0].upper()
    names = {me} | {a.upper() for a in aliases if a}
    if hop in names:
        return digis[:i] + [(mycall, True)] + digis[i + 1:], "call"
    m = re.fullmatch(r"WIDE([1-7])-([1-7])", hop)
    if not m:
        return None, None
    n, left = int(m.group(1)), int(m.group(2))
    if left > n or n > max_hops:
        return None, None
    if n == 1:
        return digis[:i] + [(mycall, True)] + digis[i + 1:], "fillin"
    if mode != "wide":
        return None, None
    left -= 1
    wide = (f"WIDE{n}-{left}" if left else f"WIDE{n}", left == 0)
    new = digis[:i] + [(mycall, True), wide] + digis[i + 1:]
    if len(new) > MAX_DIGIS:
        new = digis[:i] + [wide] + digis[i + 1:]
    return new, "wide"


def frame_key(frame):
    """The same packet by any path: (source, destination, everything after the addresses), or None."""
    i = 0
    while i + 7 <= len(frame):
        last = frame[i + 6] & 0x01
        i += 7
        if last:
            break
    else:
        return None
    if i < 14:
        return None
    return _addr_decode(frame[7:14])[0].upper(), _addr_decode(frame[0:7])[0].upper(), frame[i:]


def digi_frame(frame, mycall, mode, aliases=(), max_hops=2):
    """The whole frame to send when repeating an APRS packet heard, as (frame, kind), or None.

    APRS only: a UI frame with PID F0. Only the digipeater addresses change; the destination, the source
    and everything after the addresses go out byte for byte as heard.
    """
    addrs, i = [], 0
    while i + 7 <= len(frame):
        call, hbit, last = _addr_decode(frame[i:i + 7])
        addrs.append((call, hbit))
        i += 7
        if last:
            break
    else:
        return None
    if len(addrs) < 3 or i + 2 > len(frame) or frame[i] & 0xEF != 0x03 or frame[i + 1] != 0xF0:
        return None
    rest = frame[i:]
    new, kind = next_hop(addrs[2:], mycall, mode, aliases, max_hops)
    if new is None:
        return None
    out = bytearray(frame[:14])
    for n, (d, used) in enumerate(new):
        out += _addr_encode(d, last=n == len(new) - 1, repeated=used)
    return bytes(out) + rest, kind


# ---------------------------------------------------------------- APRS-IS

NOGATE = {"TCPIP", "TCPXX", "NOGATE", "RFONLY"}


def aprsis_passcode(call):
    """The APRS-IS passcode for a call sign: the usual hash of the call without its SSID."""
    c = call.split("-")[0].upper()
    h = 0x73E2
    for i in range(0, len(c), 2):
        h ^= ord(c[i]) << 8
        if i + 1 < len(c):
            h ^= ord(c[i + 1])
    return h & 0x7FFF


def igate_line(source, dest, digis, info, igate_call):
    """The APRS-IS line for a packet heard on the air, or None when the iGate rules say not to gate it.

    Not gated: an empty packet, a query (?), a third-party packet (}), a packet with NUL in it, and one
    whose path names TCPIP, TCPXX, NOGATE or RFONLY. The information field ends at the first line break.
    """
    info = re.split(r"[\r\n]", info, maxsplit=1)[0]
    if not info or info[0] in "?}" or "\x00" in info:
        return None
    if any(d.split("-")[0].upper() in NOGATE for d, _ in digis):
        return None
    last_rep = max((n for n, (_, rep) in enumerate(digis) if rep), default=-1)
    path = [d + ("*" if n == last_rep else "") for n, (d, _) in enumerate(digis)]
    return f"{source}>{','.join([dest] + path + ['qAR', igate_call])}:{info}"


def igate_of(line):
    """Who passed a packet to APRS-IS, from the q construct in its path: (q code, call), or None."""
    header = line.split(":", 1)[0]
    m = re.search(r",(qA[A-Za-z]),([^,]+)", header)
    return (m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------- APRS parsing

MICE_MESSAGES = {
    "111": "Off Duty", "110": "En Route", "101": "In Service", "100": "Returning",
    "011": "Committed", "010": "Special", "001": "Priority", "000": "Emergency",
}

SYMBOLS = {
    "/-": "home", "/>": "car", "/k": "truck", "/u": "truck", "/v": "van", "/j": "jeep", "/b": "bicycle",
    "/[": "walker", "/<": "motorcycle", "/R": "RV", "/U": "bus", "/f": "fire truck", "/a": "ambulance",
    "/s": "boat", "/Y": "sailboat", "/^": "aircraft", "/'": "small aircraft", "/O": "balloon",
    "/#": "digipeater", "\\#": "digipeater", "/&": "gateway", "\\&": "gateway", "/r": "repeater",
    "/_": "weather station", "\\_": "weather station", "/y": "home with yagi", "/n": "node",
    "/!": "police", "/+": "Red Cross", "/o": "EOC", "/h": "hospital", "/W": "weather service",
}


def b91(s):
    n = 0
    for c in s:
        n = n * 91 + (ord(c) - 33)
    return n


def _uncompressed(s):
    """Lat and lon from DDMM.hhN/DDDMM.hhW (19 chars); spaces from ambiguity count as zero."""
    m = re.match(r"^(\d{2})([\d ]{2})\.([\d ]{2})([NS])(.)(\d{3})([\d ]{2})\.([\d ]{2})([EW])(.)", s)
    if not m:
        return None
    z = lambda t: t.replace(" ", "0")
    lat = int(m.group(1)) + float(z(m.group(2)) + "." + z(m.group(3))) / 60
    lon = int(m.group(6)) + float(z(m.group(7)) + "." + z(m.group(8))) / 60
    if m.group(4) == "S":
        lat = -lat
    if m.group(9) == "W":
        lon = -lon
    return lat, lon, m.group(5) + m.group(10), s[19:]


def _compressed(s):
    if len(s) < 13 or not re.match(r"^[/\\A-Za-j]", s):
        return None
    try:
        lat = 90 - b91(s[1:5]) / 380926
        lon = -180 + b91(s[5:9]) / 190463
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    out = {"lat": lat, "lon": lon, "symbol": s[0] + s[9]}
    c, sp = s[10], s[11]
    if c != " " and 0 <= ord(c) - 33 <= 89:
        out["course"] = (ord(c) - 33) * 4
        out["speed_kn"] = 1.08 ** (ord(sp) - 33) - 1
    return out, s[13:]


def _position(body):
    """Parse a position body, compressed or not, with course and speed when given."""
    p = _uncompressed(body)
    if p:
        lat, lon, sym, rest = p
        out = {"lat": lat, "lon": lon, "symbol": sym}
        m = re.match(r"^(\d{3})/(\d{3})", rest)
        if m and sym[1] != "_":
            out["course"], out["speed_kn"] = int(m.group(1)), int(m.group(2))
            rest = rest[7:]
        return out, rest
    c = _compressed(body)
    if c:
        return c
    return None, body


def _altitude(comment):
    m = re.search(r"/A=(-?\d{6})", comment)
    return (int(m.group(1)), comment[:m.start()] + comment[m.end():]) if m else (None, comment)


def _mice(dest, info):
    d = dest.split("-")[0]
    if len(d) != 6 or len(info) < 9:
        return None
    digits, bits = "", ""
    for ch in d:
        if ch.isdigit():
            digits += ch
            bits += "0"
        elif "A" <= ch <= "J":
            digits += str(ord(ch) - 65)
            bits += "1"
        elif "P" <= ch <= "Y":
            digits += str(ord(ch) - 80)
            bits += "1"
        elif ch in "KLZ":
            digits += "0"
            bits += "1" if ch != "L" else "0"
        else:
            return None
    lat = int(digits[:2]) + float(digits[2:4] + "." + digits[4:6]) / 60
    if not ("P" <= d[3] <= "Z"):
        lat = -lat
    lon_deg = ord(info[1]) - 28
    if "P" <= d[4] <= "Z":
        lon_deg += 100
    if 180 <= lon_deg <= 189:
        lon_deg -= 80
    elif 190 <= lon_deg <= 199:
        lon_deg -= 190
    lon_min = ord(info[2]) - 28
    if lon_min >= 60:
        lon_min -= 60
    lon = lon_deg + (lon_min + (ord(info[3]) - 28) / 100) / 60
    if "P" <= d[5] <= "Z":
        lon = -lon
    sp, dc, se = ord(info[4]) - 28, ord(info[5]) - 28, ord(info[6]) - 28
    speed = sp * 10 + dc // 10
    if speed >= 800:
        speed -= 800
    course = (dc % 10) * 100 + se
    if course >= 400:
        course -= 400
    out = {"lat": lat, "lon": lon, "symbol": info[8] + info[7], "speed_kn": speed, "course": course}
    std = any("P" <= ch <= "Z" for ch in d[:3])
    if std or bits[:3] == "000":
        out["status"] = MICE_MESSAGES.get(bits[:3], "")
    comment = _mice_type_code(info[9:])
    m = re.search(r"(.{3})\}", comment)
    if m:
        try:
            out["alt_m"] = b91(m.group(1)) - 10000
        except ValueError:
            pass
        comment = comment[:m.start()] + " " + comment[m.end():]
    out["comment"] = " ".join(comment.split())
    return out


def _mice_type_code(c):
    """Drop the radio's type code from a Mic-E comment: > and ] for Kenwood, with = ^ or & after
    (TH-D72, TH-D74, TH-D75, TM-D710); ` and ' with two characters after (Yaesu _x, Byonics |3)."""
    if c[:1] in (">", "]"):
        c = c[1:]
        if c[-1:] in ("=", "^", "&"):
            c = c[:-1]
    elif c[:1] in ("`", "'"):
        c = c[1:]
        if len(c) >= 2 and c[-2] in "_|":
            c = c[:-2]
    return c


def _weather(text):
    w = {}
    for key, name in (("c", "dir"), ("s", "wind"), ("g", "gust"), ("t", "temp"), ("h", "humidity")):
        m = re.search(rf"{key}(-?\d{{2,3}})", text)
        if m:
            w[name] = int(m.group(1))
    return w


def parse(source, dest, info):
    """What one APRS packet says, as a dict with a "type"."""
    info = info.rstrip("\r\n")
    p = {"source": source, "dest": dest, "raw": info}
    if not info:
        p["type"] = "empty"
        return p
    t, body = info[0], info[1:]
    if t == "}":
        m = re.match(r"^([^>]+)>([^,:]+)[^:]*:(.*)$", body)
        if m:
            inner = parse(m.group(1), m.group(2), m.group(3))
            inner["third_party"] = True
            return inner
    if t in "`'\x1c\x1d":
        m = _mice(dest, info)
        if m:
            p.update(m, type="position")
            return p
    if t in "!=/@":
        if t in "/@":
            body = body[7:]
        pos, rest = _position(body)
        if pos:
            p.update(pos, type="position")
            alt, rest = _altitude(rest)
            if alt is not None:
                p["alt_ft"] = alt
            if p["symbol"][1] == "_":
                w = _weather(rest)
                m = re.match(r"^(\d{3})/(\d{3})", rest)
                if m:
                    w.setdefault("dir", int(m.group(1)))
                    w.setdefault("wind", int(m.group(2)))
                p["weather"] = w
            p["comment"] = rest.strip()
            return p
    if t == ">":
        p.update(type="status", text=body.strip())
        return p
    if t == ":" and len(body) >= 10 and body[9] == ":":
        to, text = body[:9].strip(), body[10:]
        m = re.match(r"^(ack|rej)([A-Za-z0-9}]{1,5})\s*$", text)
        if m:
            p.update(type=m.group(1), to=to, id=m.group(2).split("}")[0])
            return p
        msgid = None
        m = re.search(r"\{([A-Za-z0-9]{1,5})(\}.*)?$", text)
        if m:
            msgid, text = m.group(1), text[:m.start()]
        p.update(type="message", to=to, text=text.strip(), id=msgid)
        return p
    if t == ";" and len(body) >= 17:
        name, live, rest = body[:9].strip(), body[9], body[17:]
        pos, rest = _position(rest)
        p.update(pos or {}, type="object", name=name, alive=live == "*", comment=rest.strip())
        return p
    if t == ")":
        m = re.match(r"^([^!_]{3,9})([!_])(.*)$", body)
        if m:
            pos, rest = _position(m.group(3))
            p.update(pos or {}, type="object", name=m.group(1), alive=m.group(2) == "!", comment=rest.strip())
            return p
    if t == "_":
        p.update(type="weather", weather=_weather(body))
        return p
    if t == "T":
        p["type"] = "telemetry"
        return p
    p["type"] = "other"
    return p


# ---------------------------------------------------------------- distance and words

DIRS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]


def distance_bearing(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * r * math.asin(math.sqrt(a))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return km, (math.degrees(math.atan2(y, x)) + 360) % 360


def dir_word(deg):
    return DIRS[int(((deg + 22.5) % 360) // 45)]


def dist_words(km, units):
    if units == "km":
        return f"{km:.1f} km" if km < 10 else f"{km:.0f} km"
    mi = km / 1.609344
    return f"{mi:.1f} mi" if mi < 10 else f"{mi:.0f} mi"


def speed_words(kn, units):
    return f"{kn * 1.852:.0f} km/h" if units == "km" else f"{kn * 1.150779:.0f} mph"


def heard_via(digis):
    reps = [d for d, rep in digis if rep]
    if not reps:
        return "direct"
    return "via " + reps[-1]


def describe(p, digis, home, units, mycall):
    """One plain line for a packet, after the time: the call first, then what it says."""
    line = _describe(p, digis, home, units, mycall)
    return " ".join("".join(ch if ch.isprintable() else " " for ch in line).split()) if line else line


def _comment(c):
    """A comment as words: the APRS frequency field (146.520MHz T100 +060) runs straight into the text after it."""
    return re.sub(r"^(\d{3}\.\d{2,3}MHz(?: [A-Za-z]\w{3})?(?: [+-]\d{3})?)(?=\S)", r"\1 ", c)


def _describe(p, digis, home, units, mycall):
    src, kind = p["source"], p["type"]
    via = heard_via(digis) if not p.get("third_party") else "through the internet"
    sym = SYMBOLS.get(p.get("symbol", ""), "")
    where = ""
    if "lat" in p and home:
        km, brg = distance_bearing(home[0], home[1], p["lat"], p["lon"])
        where = f"{dist_words(km, units)} {dir_word(brg)}"
    if kind == "position":
        if src.upper() == mycall.upper():
            return f"Our beacon, repeated {via}" if via != "direct" else None
        parts = [where] if where else []
        if p.get("speed_kn"):
            parts.append(f"{speed_words(p['speed_kn'], units)} {dir_word(p.get('course', 0))}")
        if p.get("status"):
            parts.append(p["status"])
        if p.get("weather"):
            w = p["weather"]
            if "temp" in w:
                parts.append(f"{w['temp']} F")
            if "wind" in w:
                parts.append(f"wind {w['wind']} mph {dir_word(w.get('dir', 0))}")
        if p.get("comment"):
            parts.append(_comment(p["comment"])[:60])
        head = f"{src}{' ' + sym if sym else ''}"
        return f"{head}: {', '.join(parts)}, {via}" if parts else f"{head}, {via}"
    if kind == "status":
        return f"{src} status: {p['text'][:80]}, {via}"
    if kind == "message":
        return f"{src} to {p['to']}: {p['text']}"
    if kind in ("ack", "rej"):
        return None
    if kind == "object":
        state = "" if p.get("alive", True) else " removed"
        bits = [where] if where else []
        if p.get("comment"):
            bits.append(_comment(p["comment"])[:60])
        return f"Object {p['name']}{state} from {src}" + (f": {', '.join(bits)}" if bits else "")
    if kind == "weather":
        w = p.get("weather", {})
        bits = []
        if "temp" in w:
            bits.append(f"{w['temp']} F")
        if "wind" in w:
            bits.append(f"wind {w['wind']} mph {dir_word(w.get('dir', 0))}")
        return f"{src} weather: {', '.join(bits) or 'report'}, {via}"
    if kind == "telemetry":
        return f"{src} telemetry, {via}"
    return f"{src}: {p['raw'][:60]}, {via}"


# ---------------------------------------------------------------- the home beacon


def lat_text(lat):
    h = "N" if lat >= 0 else "S"
    lat = abs(lat)
    d = int(lat)
    m = round((lat - d) * 60, 2)
    if m >= 60:
        d, m = d + 1, 0.0
    return f"{d:02d}{m:05.2f}{h}"


def lon_text(lon):
    h = "E" if lon >= 0 else "W"
    lon = abs(lon)
    d = int(lon)
    m = round((lon - d) * 60, 2)
    if m >= 60:
        d, m = d + 1, 0.0
    return f"{d:03d}{m:05.2f}{h}"


def freq_text(value):
    """A frequency for the start of a beacon comment, as APRS 1.2 (chapter 19) writes it: FFF.FFFMHz, ten
    bytes, MHz in mixed case. From 100 to 999.999 MHz only, since the format has three digits before the
    point. None for an empty value or anything else; never raises."""
    text = (value or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{2}(?:\.[0-9]{1,3})?", text):     # no leading zero: 099.5 is refused
        return None
    mhz = float(text)
    if not 100 <= mhz < 1000:
        return None
    return f"{mhz:07.3f}MHz"


def beacon_info(conf):
    lat, lon = float(conf["lat"]), float(conf["lon"])
    sym = conf["symbol"] if len(conf["symbol"]) == 2 else "/-"
    comment = conf["comment"]
    freq = freq_text(conf.get("beacon_freq", ""))
    if freq:
        comment = f"{freq} {comment}" if comment else freq
    return f"={lat_text(lat)}{sym[0]}{lon_text(lon)}{sym[1]}{comment}"[:80]


def message_parts(text, limit=67):
    """A message as parts of at most limit characters, split between words, without the characters APRS
    keeps for itself (| ~ {) or control characters."""
    text = "".join(ch for ch in text if ch.isprintable()).translate(str.maketrans("|~{", "/-(")).strip()
    parts = []
    while len(text) > limit:
        cut = text.rfind(" ", 0, limit + 1)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return parts + ([text] if text else [])


def parse_tnc2(line):
    """An APRS-IS line, SOURCE>DEST,PATH:info, as (source, dest, [(digi, used)], info), or None."""
    head, sep, info = line.partition(":")
    if not sep or ">" not in head:
        return None
    source, _, rest = head.partition(">")
    dest, *path = rest.split(",")
    return source, dest, [(d.rstrip("*"), d.endswith("*")) for d in path], info


def message_info(to, text, msgid):
    return f":{to.upper():<9}:{text[:67]}" + (f"{{{msgid}" if msgid else "")


# ---------------------------------------------------------------- the daemon


class Daemon:
    def __init__(self, conf):
        self.conf = conf
        self.call = conf["call"].upper()
        self.units = conf["units"]
        self.home = (float(conf["lat"]), float(conf["lon"])) if conf["lat"] and conf["lon"] else None
        self.path = [p.strip() for p in conf["path"].split(",") if p.strip()]
        self.transmit = conf["transmit"].lower() in ("on", "yes", "true")
        self.auto_ack_word = conf.get("auto_ack", DEFAULTS["auto_ack"])
        self.auto_ack = self.auto_ack_word.strip().lower() == "on"     # any word but on means off
        # Acknowledge a numbered message to the bare call too, from the bare call. Read once, at the start.
        self.ack_bare_call_word = conf.get("ack_bare_call", DEFAULTS["ack_bare_call"])
        self.ack_bare_call = self.ack_bare_call_word.strip().lower() == "on"     # any word but on means off
        # rf = off: APRS-IS only. The TNC port is never opened, and nothing goes on the air. Read once, at the
        # start. Any word but on means off, so a mistyped word leaves the radio alone.
        self.rf_word = conf.get("rf", DEFAULTS["rf"])
        self.rf = self.rf_word.strip().lower() == "on"
        self.own_sent = {}            # frame key -> monotonic time, for every frame sent in the last OWN_KEEP
        self.kiss = KissReader()
        self.clients = set()
        self.serial = None
        # Clocks, kept as attributes so the tests give their own: wall time, and one that never steps.
        self.clock = time.time
        self.mono = time.monotonic
        self.started_mono = self.mono()
        # The waiting list, on disk beside the state file. Loaded only after the lock is taken (run).
        self.outbox_path = os.path.join(os.path.dirname(STATE), "aprs-outbox.json")
        self.lock_fd = None
        self.outbox = {}
        self.cap_times = []            # wall times of message numbers queued, kept in the outbox file
        self.cap_mono = []             # the same, by this process's monotonic clock
        self.cap_full_until = 0.0      # wall time: the cap counts as full until then (a bad outbox file)
        self.cap_full_mono = None      # the same, monotonic
        self.last_rf_mono = {}         # message number -> monotonic time of its last radio try
        self.tnc_down_since = self.started_mono     # counted from the start when the TNC never came up
        self.ack_times = []            # (monotonic time, sender) of each acknowledgement sent
        self.push_times = []           # monotonic times of message notices
        self.clock_said = False
        self.seen_msgs = {}
        self.state = self._load_state()
        self.clock_floor = self._state_floor()
        self.last_beacon = float(self.state.get("last_beacon", 0.0))   # kept, so a restart keeps the schedule
        self.started = time.time()
        self.heard = 0
        self.bytes_in = 0
        self.igate = conf["igate"].lower() in ("rx", "on", "yes")
        self.is_writer = None          # the APRS-IS connection, when logged in and verified
        self.is_server = ""
        self.is_task = None
        self.is_problem = None
        self.gated = 0
        self.gate_seen = {}
        self.beacon_watch = None
        self.watch_up = False
        self.radio_off_since = None    # when the radio was last seen gone from USB: switched off
        self.port_lost_at = None
        self.return_token = None       # the latest return of the TNC port; an older one's reset is dropped
        self.restart_at = None         # when the radio last restarted by itself, while this daemon ran
        self.heard_since_restart = False
        self.deaf_said = False
        self.carried_said = False
        self.last_cycle = float(self.state.get("last_power_cycle", 0.0))
        self.digi = conf["digi"].lower() if conf["digi"].lower() in DIGI_WORDS and self.rf else "off"
        self.digi_aliases = [a.strip() for a in conf["digi_aliases"].replace(",", " ").split() if a.strip()]
        self.repeated = 0
        self.heard_keys = {}           # packet key -> when first heard, for the duplicate check
        self.digi_pending = {}         # packet key -> timer, while a fill-in repeat waits (viscous delay)
        self.digi_times = []
        self.digi_limit_said = False

    # -- state, logs
    def _load_state(self):
        try:
            return json.load(open(STATE))
        except (OSError, ValueError):
            return {"msgno": 0}

    def _save_state(self):
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE + ".tmp", "w") as f:
            json.dump(self.state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(STATE + ".tmp", STATE)

    def _state_floor(self):
        """The newest time in aprs.json: a clock earlier than this is not plausible."""
        times = [v for k, v in self.state.items() if k.startswith("last_") and isinstance(v, (int, float))]
        return max(times, default=0.0)

    # -- the lock and the waiting list on disk
    def take_lock(self):
        """An exclusive lock on the file beside the outbox, held while the daemon runs. False when another
        daemon holds it; then this one must stop before it opens any port or socket."""
        import fcntl
        os.makedirs(os.path.dirname(self.outbox_path), exist_ok=True)
        fd = os.open(self.outbox_path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.lock_fd = fd
        return True

    @staticmethod
    def _entry_ok(k, m):
        if not (isinstance(k, str) and k.isdigit() and isinstance(m, dict)):
            return False
        need = {"to": str, "text": str, "group": str, "part": int, "parts": int, "tries": int, "path": str,
                "is_tries": int, "next": (int, float), "queued": (int, float), "last_rf": (int, float)}
        return all(isinstance(m.get(f), t) and not isinstance(m.get(f), bool) for f, t in need.items()) and m["path"] in ("rf", "is")

    def _load_outbox(self):
        """Read aprs-outbox.json. A file that does not parse is renamed aside to a .bad name, never deleted;
        the list starts empty and the cap counts as full for an hour."""
        try:
            raw = open(self.outbox_path, encoding="utf-8").read()
        except FileNotFoundError:
            return
        except OSError:
            raw = None
        try:
            data = json.loads(raw)
            entries, cap = data["entries"], data["cap"]
            if data.get("version") != 1 or not isinstance(entries, dict) or not isinstance(cap, list):
                raise ValueError("not version 1")
            if not all(self._entry_ok(k, m) for k, m in entries.items()):
                raise ValueError("an entry is not whole")
            if not all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in cap):
                raise ValueError("a cap time is not a number")
            full = data.get("cap_full_until", 0.0)
            if not isinstance(full, (int, float)) or isinstance(full, bool):
                raise ValueError("cap_full_until is not a number")
        except Exception:
            self._outbox_bad()
            return
        self.outbox, self.cap_times = entries, cap
        now, mono = self.clock(), self.mono()
        if full > now:
            self.cap_full_until, self.cap_full_mono = full, mono + (full - now)
        times = cap + [m["queued"] for m in entries.values()] + [m["last_rf"] for m in entries.values()]
        self.clock_floor = max([self.clock_floor] + times)
        # Each entry is checked as a send is: a destination this station sends to, and text exactly as the
        # message cleaner leaves it (one line, no APRS characters, at most 67). One that fails never goes.
        bad = sorted({m["group"] for m in entries.values() if not self._entry_sendable(m)})
        for group in bad:
            ids = sorted(k for k, m in self.outbox.items() if m["group"] == group)
            gone = [self.outbox.pop(k) for k in ids]
            for k, m in zip(ids, gone):
                self.msg_event(dir="out", call=no_controls(m["to"])[:12], id=k, state="expired")
            self.say(f"A waiting message to {no_controls(gone[0]['to'])[:12]} in the outbox file is not a message "
                     f"this station sends: expired, not sent.")
        if bad:
            self._save_outbox()

    def _entry_sendable(self, m):
        call = valid_call(m["to"])
        return (call == m["to"] and call not in (self.call, self.call.split("-")[0])
                and message_parts(m["text"]) == [m["text"]])

    def _outbox_bad(self):
        now, mono = self.clock(), self.mono()
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
        n, bad = 0, f"{self.outbox_path}.{stamp}.bad"
        while os.path.exists(bad):                 # never replace an older .bad file
            n += 1
            bad = f"{self.outbox_path}.{stamp}-{n}.bad"
        try:
            os.rename(self.outbox_path, bad)
            where = f"kept as {os.path.basename(bad)}"
        except OSError:
            where = "and could not be renamed"
        self.outbox, self.cap_times, self.cap_mono = {}, [], []
        self.cap_full_until, self.cap_full_mono = now + HOUR, mono + HOUR
        self.say(f"The message outbox file could not be read, {where}. Starting with no waiting messages; "
                 f"no new message is queued for 60 minutes.")
        self.notify(self.conf["notify_topic"], "APRS outbox file unreadable",
                    f"Kept aside, {where}. No waiting messages; no new message for 60 minutes.", 3)
        self._save_outbox()

    def _save_outbox(self):
        """Write the waiting list: a temporary file, flushed and synced, then renamed. Owner only."""
        data = {"version": 1, "entries": self.outbox, "cap": self.cap_times, "cap_full_until": self.cap_full_until}
        os.makedirs(os.path.dirname(self.outbox_path), exist_ok=True)
        tmp = self.outbox_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.outbox_path)

    def push(self, what, msg, up=True):
        try:
            base = open(os.path.expanduser(PUSH_FILES[what]), encoding="utf-8").read().strip()
        except OSError:
            return
        _quietly(push_url(base, msg, up))

    def notify(self, topic, title, message, priority=3):
        """One ntfy message through the notify command, when notify = on and the command is there."""
        exe = shutil.which("notify") or os.path.expanduser("~/.local/bin/notify")
        if self.conf["notify"].lower() in ("on", "yes") and os.path.exists(exe):
            _quietly(exe, topic, title, message, str(priority))

    def say(self, line):
        now = datetime.now()
        text = f"{now:%H:%M} {no_controls(line)}"
        print(text, flush=True)
        os.makedirs(LOGDIR, exist_ok=True)
        with open(os.path.join(LOGDIR, f"aprs-{now:%Y-%m-%d}.txt"), "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def raw(self, line):
        # Text from the air has its control characters made spaces, so no packet can forge a line here.
        now = datetime.now()
        os.makedirs(LOGDIR, exist_ok=True)
        with open(os.path.join(LOGDIR, f"aprs-{now:%Y-%m-%d}.raw"), "a", encoding="utf-8") as f:
            f.write(f"{now:%H:%M:%S} {no_controls(line)}\n")

    # -- sending
    def send_frame(self, info, path=None, why="", *, source=None):
        """One frame on the air, from the station's call. Only _ack passes source, and only the bare call, worked
        out from the settings; any other source is refused. Every frame sent is remembered for OWN_KEEP seconds.
        With rf off nothing goes, whatever else is set."""
        if not self.rf:
            self.say(f"Not sent on the air, rf is off: {why or info[:40]}")
            return False
        if not self.transmit:
            self.say(f"Held back, transmitting is off: {why or info[:40]}")
            return False
        if not self.serial:
            self.say(f"Not sent, the TNC is not connected: {why or info[:40]}")
            return False
        src = self.call if source is None else source
        if src not in (self.call, self.call.split("-")[0]):
            self.say(f"Not sent, not a source this station sends from: {why or info[:40]}")
            return False
        frame = ax25_encode(src, self.conf["tocall"], self.path if path is None else path, info)
        self._own_remember(frame)
        self.serial.write(kiss_encode(frame))
        self.raw("TX " + tnc2(src, self.conf["tocall"], [(p, False) for p in (self.path if path is None else path)], info))
        for w in list(self.clients):
            self._client_write(w, kiss_encode(frame))
        return True

    def _own_prune(self):
        """Forget the frames sent more than OWN_KEEP seconds ago, by the clock that never steps."""
        mono = self.mono()
        self.own_sent = {k: t for k, t in self.own_sent.items() if 0 <= mono - t < OWN_KEEP}
        return mono

    def _own_remember(self, frame):
        """Remember a frame this station sends, by its key: source, destination and everything after the
        addresses. The path is left out, since a digipeater changes it and the copy heard back must match."""
        mono = self._own_prune()
        key = frame_key(frame)
        if key:
            self.own_sent[key] = mono

    def beacon(self, why="timer"):
        if not self.home:
            self.say("No beacon: the home position is not set. Set lat and lon in aprs.conf.")
            return
        if not self.rf:
            self._is_beacon()
            return
        if self.send_frame(beacon_info(self.conf), why="the home beacon"):
            self.last_beacon = time.time()
            self.state["last_beacon"] = self.last_beacon
            self._save_state()
            self.say(f"Beacon sent: {self.call} at home, path {','.join(self.path)}")
            mode = self.conf["aprsis_beacon"].lower()
            if self.is_writer and mode in ("on", "yes"):
                self._is_send(self._direct_beacon())
            elif self.watch_up and mode in ("watch", "fallback"):
                # Watch APRS-IS for the beacon gated from the air; the radio never hears its own.
                token = self.beacon_watch = time.time()
                self._later(BEACON_WAIT, self._beacon_check, token)

    def _is_beacon(self):
        """The beacon with rf off: straight to APRS-IS, under the same transmit switch as everything else of the
        station's own. True when it went."""
        if not self.transmit:
            self.say("Held back, transmitting is off: the beacon to APRS-IS")
            return False
        if not self.is_writer:
            self.say("No beacon: rf is off and APRS-IS is not connected.")
            return False
        if not self._is_send(self._direct_beacon()):
            self.say("No beacon: the APRS-IS write failed.")
            return False
        self.last_beacon = time.time()
        self.state["last_beacon"] = self.last_beacon
        self._save_state()
        self.say(f"Beacon sent to APRS-IS: {self.call} at home.")
        self.push("beacon", "beacon sent to APRS-IS")
        return True

    def msg_event(self, **event):
        """One line in the message history that aprschat reads: time, direction, call, and what happened."""
        event = {"t": round(self.clock(), 1), **event}
        os.makedirs(LOGDIR, exist_ok=True)
        with open(MESSAGES, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def announce(self, why="timer"):
        """The station's status message, on the air and straight to APRS-IS, so aprs.fi always shows it."""
        text = "".join(ch for ch in self.conf["status"] if ch.isprintable()).strip()[:62]
        if not text:
            return False
        info = ">" + text
        sent = self.send_frame(info, why="the status message") if self.rf else False
        if self.is_writer and self.transmit:          # transmit off holds back the APRS-IS copy too
            sent = self._is_send(f"{self.call}>{self.conf['tocall']},TCPIP*:{info}") or sent
        if sent:
            self.state["last_status"] = time.time()
            self._save_state()
            self.say(f"Status sent: {text}")
        return sent

    def _next_msgno(self):
        """One more than the larger of aprs.json's msgno and every number in the outbox, past 999 back to 1,
        skipping numbers still waiting."""
        nums = [int(k) for k in self.outbox if k.isdigit()]
        n = max([int(self.state.get("msgno", 0) or 0)] + nums)
        for _ in range(999):
            n = n % 999 + 1
            if str(n) not in self.outbox:
                return n
        return None

    def _cap_used(self, now, mono):
        """Message numbers queued in the last hour, the stricter of the wall clock and the monotonic count."""
        self.cap_times = [t for t in self.cap_times if now - t < HOUR]      # a time in the future still counts
        self.cap_mono = [t for t in self.cap_mono if mono - t < HOUR]
        return max(len(self.cap_times), len(self.cap_mono))

    def _cap_next(self, now, mono, n):
        """None when n more message numbers fit in the cap; else the wall time when they would."""
        holds = []
        if self.cap_full_until and now < self.cap_full_until:
            holds.append(self.cap_full_until)
        if self.cap_full_mono is not None and mono < self.cap_full_mono:
            holds.append(now + self.cap_full_mono - mono)
        self._cap_used(now, mono)
        if n > MSG_CAP:
            holds.append(now + HOUR)
        for times, here in ((sorted(self.cap_times), now), (sorted(self.cap_mono), mono)):
            need = len(times) + n - MSG_CAP
            if 0 < need <= len(times):
                holds.append(now + times[need - 1] + HOUR - here)
        return max(holds) if holds else None

    def send_message(self, to, text):
        """Queue a message, in parts when it is long: the message numbers, one per part, or a refusal in
        words. Nothing is queued with transmit off, to a name that is not a call sign, to this station's own
        call or bare call, or past the cap of MSG_CAP an hour."""
        if not self.transmit:
            return "Not queued: transmit is off."
        call = valid_call(to)
        if not call or call in (self.call, self.call.split("-")[0]):
            return "Not queued: that is not a call sign this station sends to."
        parts = message_parts(text)
        if not parts:
            return "Nothing to send."
        now, mono = self.clock(), self.mono()
        held = self._cap_next(now, mono, len(parts))
        if held is not None:
            return (f"Not queued: {MSG_CAP} messages in the last hour, the limit. "
                    f"The next can go at {datetime.fromtimestamp(held):%H:%M}.")
        ids, group, msgno = [], None, self.state.get("msgno", 0)
        for n, part in enumerate(parts, 1):
            num = self._next_msgno()
            if num is None:
                for k in ids:
                    self.outbox.pop(k, None)
                del self.cap_times[len(self.cap_times) - len(ids):]
                del self.cap_mono[len(self.cap_mono) - len(ids):]
                self.state["msgno"] = msgno
                return "Not queued: every message number is waiting."
            self.state["msgno"] = num
            msgid = str(num)
            group = group or msgid
            self.outbox[msgid] = {"to": call, "text": part, "group": group, "part": n, "parts": len(parts),
                                  "tries": 0, "path": "rf" if self.rf else "is", "is_tries": 0, "next": now, "queued": now, "last_rf": 0.0}
            self.cap_times.append(now)
            self.cap_mono.append(mono)
            ids.append(msgid)
        # The numbers and the entries are saved before anything goes out, so a crash never reuses a number.
        # A save that fails takes the new entries out again: nothing unsaved is ever queued.
        try:
            self._save_state()
        except Exception:
            self.state["msgno"] = msgno
            return self._unqueue(ids, "the state file could not be saved")
        try:
            self._save_outbox()
        except Exception:
            return self._unqueue(ids, "the outbox file could not be saved")
        for msgid in ids:
            m = self.outbox[msgid]
            self.msg_event(dir="out", call=call, id=msgid, text=m["text"], state="queued")
            self.say(f"Message to {call} queued: {m['text']}.")
        return ids

    def _unqueue(self, ids, why):
        for k in ids:
            self.outbox.pop(k, None)
        if ids:
            del self.cap_times[len(self.cap_times) - len(ids):]
            del self.cap_mono[len(self.cap_mono) - len(ids):]
        self.say(f"Message not queued: {why}.")
        return f"Not queued: {why}."

    def _ack(self, to, msgid, via="rf", source=None, why=None):
        """Acknowledge the way the message came: on the air for the air, through APRS-IS for APRS-IS, never
        the other way. Only to a valid sender, with auto_ack and transmit on, past the first minute, with a
        plausible clock, and within the caps per sender and in all. True when it went. source is the bare call
        for an acknowledgement to the bare call, and None for every other. When it does not go, the reason, in
        the words it logs, is added to the list why, when one is given."""
        def no(reason):
            if why is not None:
                why.append(reason)
            return False

        to = to.upper()
        if not valid_call(to) or to in (self.call, self.call.split("-")[0]):
            self.raw(f"Not acknowledged, not a sender this station answers: {msgid} from {to[:12]}")
            return no("not a sender this station answers")
        if not self.auto_ack:
            self.say(f"Not acknowledged, auto_ack is off: {msgid} from {to}")
            return no("auto_ack is off")
        if not self.transmit:
            self.say(f"Held back, transmitting is off: the acknowledgement to {to}")
            return no("transmitting is off")
        mono = self.mono()
        if mono - self.started_mono < START_HOLD or not self._clock_ok():
            self.raw(f"Not acknowledged, the daemon is starting or the clock is not plausible: {msgid} from {to}")
            return no("the daemon is starting or the clock is not plausible")
        self.ack_times = [(t, c) for t, c in self.ack_times if mono - t < HOUR]
        if (sum(1 for _, c in self.ack_times if c == to) >= ACK_PER_SENDER or len(self.ack_times) >= ACK_ALL):
            self.raw(f"Not acknowledged, past the hourly acknowledgement cap: {msgid} from {to}")
            return no("past the hourly acknowledgement cap")
        info = f":{to:<9}:ack{msgid}"
        if via == "is" and not self.is_writer:
            self.raw(f"Not acknowledged, it came by APRS-IS and the link is down: {msgid} from {to}")
            return no("it came by APRS-IS and the link is down")
        sent, reason = self._send_ack(to, info, via, source)
        if sent:
            self.ack_times.append((mono, to))
            return True
        return no(reason)

    def _send_ack(self, to, info, via, source=None):
        """Send one acknowledgement, already allowed by _ack: by APRS-IS or on the air, from source when given
        (the bare call) or the station's call. Its own transmit check, beside _ack's, since _is_send has none.
        Gives (sent, the reason when not sent)."""
        if not self.transmit:
            return False, "transmitting is off"
        src = self.call if source is None else source
        if via == "is":
            if src not in (self.call, self.call.split("-")[0]):      # the same source check as send_frame's
                return False, "not a source this station sends from"
            if not self.is_writer:
                return False, "it came by APRS-IS and the link is down"
            if self._is_send(f"{src}>{self.conf['tocall']},TCPIP*:{info}"):
                return True, None
            return False, "the APRS-IS write failed"
        if source is None:
            sent = self.send_frame(info, why=f"the acknowledgement to {to}")
        else:
            sent = self.send_frame(info, why=f"the acknowledgement to {to}", source=source)
        if sent:
            return True, None
        if not self.rf:
            return False, "rf is off"
        if not self.transmit:
            return False, "transmitting is off"
        return False, "the TNC is not connected" if not self.serial else "not a source this station sends from"

    def _clock_ok(self, now=None):
        """The clock is plausible: later than the newest time in the saved state. Said once while it is not."""
        now = self.clock() if now is None else now
        if now > self.clock_floor:
            self.clock_said = False
            return True
        if not self.clock_said:
            self.clock_said = True
            self.say("The clock reads earlier than the station's saved state, so no message or acknowledgement "
                     "of its own goes out until it is set.")
        return False

    # -- receiving
    def on_frame(self, frame, from_client=None):
        if from_client is None:
            self._heard_air()          # a data frame from the TNC: the radio hears, whatever the packet says
        note = self._digi_consider(frame)
        d = ax25_decode(frame)
        if not d:
            return
        source, dest, digis, info = d
        self.raw("RX " + tnc2(source, dest, digis, info))
        self.heard += 1
        if time.time() - getattr(self, "_heard_pushed", 0) > 60:
            self._heard_pushed = time.time()
            self.push("heard", f"heard {source}")
        if self.is_writer:
            self._gate(source, dest, digis, info)
        p = parse(source, dest, info)
        to = p.get("to", "").upper()
        base = self.call.split("-")[0]
        if p["type"] in ("message", "ack", "rej") and to in (self.call, base):
            self._for_us(p)
            return
        if p["type"] == "message" and to.startswith(base + "-"):
            self._other_ssid(p)          # another of this station's SSIDs: kept, never answered, never pushed
        line = describe(p, digis, self.home, self.units, self.call)
        if line:
            self.say(line + (f", {note}" if note else ""))

    def _seen(self, key):
        """Whether a message was seen in the last SEEN_KEEP seconds; old keys are dropped on every message."""
        now = self.clock()
        self.seen_msgs = {k: t for k, t in self.seen_msgs.items() if 0 <= now - t <= SEEN_KEEP}
        fresh = key not in self.seen_msgs
        self.seen_msgs[key] = now
        return not fresh

    def _other_ssid(self, p):
        src, to = p["source"].upper(), p["to"].upper()
        if self._seen((src, to, p.get("id"), p["text"])):
            return
        self.msg_event(dir="in", call=src, id=p.get("id"), text=p["text"], via="rf", to=to, noack=True)

    def _push_message(self, src, text):
        """A notice for a message, at most PUSH_CAP an hour; past that it is logged only."""
        mono = self.mono()
        self.push_times = [t for t in self.push_times if mono - t < HOUR]
        if len(self.push_times) >= PUSH_CAP:
            self.raw(f"No notice for the message from {src}: {PUSH_CAP} notices in the last hour")
            return
        self.push_times.append(mono)
        self.notify(self.conf["notify_topic"], f"APRS from {src}", text, 4)

    def _for_us(self, p, via="rf"):
        src = p["source"].upper()
        to = p.get("to", "").upper()
        if p["type"] == "message":
            exact = to == self.call
            base = self.call.split("-")[0]           # from the settings, never from the packet
            if self.ack_bare_call and not exact and to == base:
                self._for_bare_call(p, src, to, base, via)
                return
            if not self._seen((src, to, p.get("id"), p["text"])):
                inet = " through the internet" if via == "is" else ""
                if exact:
                    self.say(f"Message from {src}{inet}: {p['text']}")
                    self.msg_event(dir="in", call=src, id=p.get("id"), text=p["text"], via=via, to=to)
                else:
                    self.say(f"Message from {src}{inet}: {p['text']}. Sent to {to}, not answered by this station")
                    self.msg_event(dir="in", call=src, id=p.get("id"), text=p["text"], via=via, to=to, noack=True)
                self._push_message(src, p["text"])
            if p.get("id") and exact:
                self._ack(src, p["id"], via)
        elif p["type"] in ("ack", "rej"):
            m = self.outbox.get(p["id"])
            if not m:
                return
            if to != self.call or src != m["to"]:
                self.raw(f"{p['type']} from {src[:12]} for {p['id']} does not match, ignored")
                return
            self.outbox.pop(p["id"])
            self.last_rf_mono.pop(p["id"], None)
            self._save_outbox()
            if p["type"] == "ack":
                self.say(f"Message to {m['to']} acknowledged")
                self.msg_event(dir="out", call=m["to"], id=p["id"], state="acked")
            else:
                self.say(f"Message to {m['to']} was refused")
                self.msg_event(dir="out", call=m["to"], id=p["id"], state="rejected")
                self._end_group(m["group"], "failed")      # the other parts go no further

    def _for_bare_call(self, p, src, to, base, via):
        """A message to the bare call, with ack_bare_call on. Every copy with a number is acknowledged, within
        the caps, from base: the station's own call with its SSID removed, worked out by the caller from the
        settings. The ack is tried first; then the line and the event say truly whether it went, and why not.
        A repeat writes no line, no event and no notice. When the ack's write raises, the message is still
        logged, kept and noticed with the reason, and then the error goes on to the caller, as on the exact-call
        path, where the line comes before the ack."""
        why, failed = [], None
        if p.get("id"):
            try:
                sent = self._ack(src, p["id"], via, source=base, why=why)
            except Exception as e:
                sent, failed = False, e
                why.append(f"the acknowledgement could not be sent: {type(e).__name__}")
        else:
            sent = False
            why.append("no message number")
        if self._seen((src, to, p.get("id"), p["text"])):
            if failed is not None:
                raise failed
            return
        inet = " through the internet" if via == "is" else ""
        if sent:
            self.say(f"Message from {src}{inet}: {p['text']}. Sent to {to}, acknowledged by this station")
            self.msg_event(dir="in", call=src, id=p.get("id"), text=p["text"], via=via, to=to, acked_as=base)
        else:
            reason = why[0] if why else "not sent"
            self.say(f"Message from {src}{inet}: {p['text']}. Sent to {to}, not answered by this station: {reason}")
            self.msg_event(dir="in", call=src, id=p.get("id"), text=p["text"], via=via, to=to, noack=True)
        self._push_message(src, p["text"])
        if failed is not None:
            raise failed

    def _from_is(self, line):
        """A line from APRS-IS: a message, acknowledgement or refusal for us, sent through the internet."""
        d = parse_tnc2(line)
        if not d:
            return
        p = parse(d[0], d[1], d[3])
        if p["type"] in ("message", "ack", "rej") and p.get("to", "").upper() in (self.call, self.call.split("-")[0]):
            self.raw("IS in " + line)
            self._for_us(p, via="is")

    # -- the digipeater
    def _digi_consider(self, frame):
        """Decide on repeating a frame just heard; a few words for its line when it is repeated."""
        key = frame_key(frame)
        if not key:
            return None
        now = time.time()
        keep = max(5, int(self.conf["digi_dupe"]))
        self.heard_keys = {k: t for k, t in self.heard_keys.items() if now - t < keep}
        waiting = self.digi_pending.pop(key, None)
        if waiting:
            waiting.cancel()
            self.raw(f"DIGI skipped {key[0]}: another station repeated it first")
        seen = key in self.heard_keys
        self.heard_keys.setdefault(key, now)
        self._own_prune()
        own = key in self.own_sent         # a frame this station sent, heard back or echoed, whatever its source
        if (self.digi == "off" or not self.rf or seen or own or key[0] == self.call.upper()
                or not (self.transmit and self.serial)):
            return None
        out = digi_frame(frame, self.call, self.digi, self.digi_aliases, int(self.conf["digi_max_hops"]))
        if not out:
            return None
        new, kind = out
        wait = int(self.conf["digi_viscous"])
        if kind == "fillin" and wait > 0:
            self.digi_pending[key] = asyncio.get_running_loop().call_later(wait, self._digi_send, key, new)
            return f"repeating in {wait} seconds unless another digipeater does"
        return "repeated" if self._digi_send(None, new) else None

    def _digi_send(self, key, frame):
        if key is not None:
            self.digi_pending.pop(key, None)
        now = time.time()
        self.digi_times = [t for t in self.digi_times if now - t < 60]
        if len(self.digi_times) >= DIGI_PER_MINUTE:
            if not self.digi_limit_said:
                self.say(f"The digipeater repeated {DIGI_PER_MINUTE} packets in the last minute, its limit. "
                         "It skips packets until the minute is over.")
                self.digi_limit_said = True
            return False
        self.digi_limit_said = False
        if not (self.rf and self.transmit and self.serial):
            return False
        self.serial.write(kiss_encode(frame))
        self.digi_times.append(now)
        self.repeated += 1
        d = ax25_decode(frame)
        self.raw("DIGI " + (tnc2(*d) if d else frame.hex()))
        for w in list(self.clients):
            self._client_write(w, kiss_encode(frame))
        return True

    def _digi_state(self):
        if not self.rf:
            return "Digipeater off: rf is off."
        if self.digi == "off":
            return "Digipeater off."
        tail = "" if self.transmit else ", but transmitting is off, so it repeats nothing"
        return f"{DIGI_WORDS[self.digi]} on{tail}. {self.repeated} repeated."

    # -- after a restart: count it, reset the TNC, and say only what is known: whether the radio hears.
    # Nothing here claims the radio transmits or not. An iGate carrying the beacon is good news, but here one
    # carried it twice in ten days, so none carrying it proves nothing and raises no alarm.
    def _port_lost_flag(self):
        return getattr(self, "_port_lost", False)

    def radio_off(self):
        """True while the radio is switched off: no TNC port and nothing from it on USB."""
        if self.serial or radio_on_usb():
            return False
        self.radio_off_since = self.radio_off_since or time.time()
        return True

    def _restart_seen(self, now=None):
        """The TNC port came back within RESTART_GAP: the radio restarted by itself. One notice with the day's
        count, kept in the state file so a restart of this daemon keeps it. False for a second drop within
        RESTART_FOLD, which is the same restart."""
        now = time.time() if now is None else now
        last = float(self.state.get("last_restart", 0.0))
        if last and 0 <= now - last < RESTART_FOLD:
            self.say(f"The radio dropped again, {int(now - last)} seconds after it came back: "
                     f"the same restart as {datetime.fromtimestamp(last):%H:%M}.")
            return False
        day = f"{datetime.fromtimestamp(now):%Y-%m-%d}"
        count = self.state.get("restarts_today", 0) + 1 if self.state.get("restarts_day") == day else 1
        self.state.update(restarts_day=day, restarts_today=count, last_restart=now)
        self._save_state()
        self.restart_at, self.heard_since_restart, self.deaf_said, self.carried_said = now, False, False, False
        when = f"{datetime.fromtimestamp(now):%H:%M}"
        gap = f" {span_words(now - last)} after the last one." if last and now > last else ""
        self.say(f"The radio restarted at {when}: restart {count} today.{gap}")
        why = self._restart_unusual(count, last, now)
        self._tally("restarts")
        if why:
            self._tally("restarts_unusual")
        mode = self.conf.get("notify_restarts", "all").lower()
        if mode == "all":
            self.notify("alerts", f"TM-D750 restarted, {when}", f"Restart {count} today.{gap} TNC reset follows.", 3)
        elif mode == "unusual" and why:
            self.notify("alerts", f"TM-D750 restarted, {when}",
                        f"Restart {count} today.{gap} {why} TNC reset follows.", 4)
        deaf = int(self.conf.get("deaf_minutes") or 0)
        if deaf > 0:
            self._later(deaf * 60, self._deaf_check, now)
        return True

    def _restart_unusual(self, count, last, now):
        """Why a restart breaks the usual pattern, in words, or "" when it fits: more than restart_limit in a
        day, or a gap from the last restart more than restart_slack_minutes away from restart_cycle_minutes.
        The first restart this daemon sees has no gap to judge."""
        def num(key, default):
            try:
                return float(self.conf.get(key) or default)
            except ValueError:
                return float(default)
        limit = int(num("restart_limit", 8))
        if limit > 0 and count > limit:
            return f"More than {limit} today."
        if last and now > last:
            gap_min = (now - last) / 60
            cycle, slack = num("restart_cycle_minutes", 184), num("restart_slack_minutes", 10)
            if cycle > 0 and abs(gap_min - cycle) > slack:
                return f"Off the usual {int(cycle)}-minute cycle."
        return ""

    def _tally(self, key):
        """Count one event for the daily note, kept in the state file."""
        tallies = self.state.setdefault("tallies", {})
        tallies[key] = int(tallies.get(key, 0)) + 1
        self._save_state()

    def _daily_note_delay(self, now=None):
        """Seconds until the next daily_note time (HH:MM), or None when it is off or not a time."""
        spec = (self.conf.get("daily_note") or "").strip()
        try:
            hour, minute = (int(x) for x in spec.split(":"))
            if not (0 <= hour < 24 and 0 <= minute < 60):
                return None
        except ValueError:
            return None
        now = time.time() if now is None else now
        at = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
        delay = at.timestamp() - now
        return delay if delay > 0 else delay + 86400

    def _schedule_daily_note(self, now=None):
        delay = self._daily_note_delay(now)
        if delay is not None:
            self._later(delay, self._daily_note)

    def _daily_note(self, now=None):
        """One short summary of the radio's day on alerts, priority 2, then the tallies start again."""
        now = time.time() if now is None else now
        t = self.state.get("tallies", {})
        since = float(self.state.get("tallies_since", 0.0))
        since_words = f"Since {datetime.fromtimestamp(since):%a %H:%M}" if since else "Since the last note"
        restarts, odd = int(t.get("restarts", 0)), int(t.get("restarts_unusual", 0))
        lines = [f"{since_words}: {restarts} restarts, {odd} off pattern."]
        lines.append(f"Heard again after {int(t.get('heard', 0))}. Beacon carried after {int(t.get('carried', 0))}.")
        lines.append(f"Nothing heard for {self.conf.get('deaf_minutes') or 0} minutes: {int(t.get('deaf', 0))}.")
        self.say("Daily note: " + " ".join(lines))
        self.notify("alerts", f"TM-D750 daily note, {datetime.fromtimestamp(now):%a %H:%M}", " ".join(lines), 2)
        self.state["tallies"] = {}
        self.state["tallies_since"] = now
        self._save_state()
        self._schedule_daily_note(now + 60)

    def _after_return(self):
        """After every return of the TNC port: a TNC reset at CHECK_AFTER, then the check beacon. A second
        return before then, the double drop, replaces the first, so the reset runs once."""
        token = self.return_token = object()
        self._later(CHECK_AFTER, self._reset_after_return, token, 1)

    def _reset_after_return(self, token, attempt):
        """The TNC reset after a return, without waiting for any test. d750d reopens its own port up to about
        45 seconds after the radio is back, so an unconfirmed reset is tried once more a minute later."""
        if token is not self.return_token:
            return
        ok = self._reset_tnc()
        if not ok and attempt == 1:
            self.say("TNC reset after the radio came back, but d750d did not confirm it. Trying once more in a minute.")
            self._later(60, self._reset_after_return, token, 2)
            return
        self.say("TNC reset after the radio came back: the radio confirmed it." if ok else
                 "TNC reset tried twice after the radio came back: the radio did not confirm it.")
        self._check_beacon("the radio came back on USB")

    def _check_beacon(self, reason):
        """One beacon, watched on APRS-IS. An iGate carrying it is good news; none carrying it is usual here."""
        if not self.rf or self.conf["restart_check"].lower() not in ("on", "yes"):
            return
        if not (self.transmit and self.serial and self.watch_up and self.home):
            self.say(f"No check beacon after {reason}: transmitting is off, the TNC is not connected, "
                     "or the APRS-IS watch is down.")
            return
        self.say(f"Check beacon after {reason}.")
        self.beacon("check")

    def _heard_air(self, now=None):
        """A frame from the radio's TNC. The first after a restart says the radio hears again."""
        if self.restart_at is None or self.heard_since_restart:
            return
        now = time.time() if now is None else now
        self.heard_since_restart = True
        since = f"{span_words(now - self.restart_at)} after the {datetime.fromtimestamp(self.restart_at):%H:%M} restart."
        self.say(f"First packet heard {since}")
        self._tally("heard")
        if self._good_news():
            self.notify("alerts", f"TM-D750 hearing again, {datetime.fromtimestamp(now):%H:%M}", f"First packet {since}", 2)

    def _good_news(self):
        return self.conf.get("notify_good_news", "on").lower() in ("on", "yes")

    def _deaf_check(self, token, now=None):
        """deaf_minutes after a restart with nothing heard: one notice for that restart. None when a later
        restart came, a packet came, or the radio is switched off, a normal state."""
        if token != self.restart_at or self.heard_since_restart or self.deaf_said:
            return
        if not self.serial and self.radio_off():
            return
        self.deaf_said = True
        when = f"{datetime.fromtimestamp(token):%H:%M}"
        mins = int(self.conf.get("deaf_minutes") or 0)
        self.say(f"Nothing heard since the radio restarted at {when}, {mins} minutes ago.")
        self._tally("deaf")
        self.notify("alerts", f"TM-D750 has heard nothing since {when}", f"{mins} min since it restarted. Check the radio.", 4)

    def _cat(self, line):
        """One Kenwood command through d750d's command port; its answer, or "" when d750d does not answer.
        With rf off nothing is sent: the radio's TNC belongs to another program then."""
        if not self.rf:
            return ""
        try:
            with socket.create_connection(("127.0.0.1", 4533), 3) as c:
                c.sendall((line + "\n").encode())
                return c.makefile().readline().strip()
        except OSError:
            return ""

    def _later(self, delay, fn, *args):
        asyncio.get_running_loop().call_later(delay, fn, *args)

    def _reset_tnc(self):
        """Out of KISS and back in by CAT, then the KISS settings again: what brought sending back. Never with
        rf off."""
        if not self.rf:
            return False
        off, on = self._cat("TN 0,1"), self._cat("TN 2,1")
        if self.serial:
            try:
                self.serial.write(kiss_params(self.conf))
            except Exception:
                pass
        return off.startswith("TN") and on.startswith("TN 2")

    def _keyed(self):
        try:
            with socket.create_connection(("127.0.0.1", 4533), 3) as c:
                c.sendall(b"state\n")
                return "; keyed" in c.makefile().readline()
        except OSError:
            return False

    def power_cycle_after_transmit_check(self, reason):
        """Run power_cycle_cmd once: at most once in CYCLE_GAP, never while xara is keyed. True when it ran.

        Nothing calls this yet. A real check that the radio transmits will call it later; the iGate test is not
        one, since an iGate here carries the beacon only now and then. It sends no notice: the caller says what
        it knows."""
        cmd, now = self.conf["power_cycle_cmd"].strip(), time.time()
        if not cmd or now - self.last_cycle <= CYCLE_GAP or self._keyed():
            return False
        self.last_cycle = now
        self.state["last_power_cycle"] = now
        self._save_state()
        self.say(f"Power cycling the radio, after {reason}: {cmd}")
        _quietly(*shlex.split(cmd))
        return True

    # -- the iGate
    def _direct_beacon(self):
        return f"{self.call}>{self.conf['tocall']},TCPIP*:{beacon_info(self.conf)}"

    def _own_seen(self, line, now=None):
        """Our own call came back from APRS-IS: an iGate passed the beacon on. Good news, and the first time
        after a restart it is said on ntfy too."""
        if not self.beacon_watch:
            return
        self.beacon_watch = None
        who = igate_of(line)
        self.say(f"Our beacon reached APRS-IS through {who[1]}." if who else "Our beacon reached APRS-IS.")
        self.push("beacon", f"beacon carried by {who[1]}" if who else "beacon on APRS-IS")
        if self.restart_at is not None and not self.carried_said:
            self.carried_said = True
            self._tally("carried")
            now = time.time() if now is None else now
            if self._good_news():
                self.notify("alerts", f"TM-D750 beacon carried by {who[1] if who else 'an iGate'}, "
                            f"{datetime.fromtimestamp(now):%H:%M}",
                            f"First beacon carried since the {datetime.fromtimestamp(self.restart_at):%H:%M} restart.", 2)

    def _beacon_check(self, token):
        """No iGate carried the beacon. Usual at this station, so a line in the log and nothing more: no notice,
        no TNC reset and no power cycle because of it."""
        if self.beacon_watch != token:
            return
        self.beacon_watch = None
        usual = "That is usual here and says nothing about sending."
        if (self.conf["aprsis_beacon"].lower() == "fallback" and self.transmit and self.is_writer
                and self._is_send(self._direct_beacon())):
            self.say(f"No iGate passed our beacon to APRS-IS in {BEACON_WAIT} seconds. {usual} Sent it there directly.")
        else:
            self.say(f"No iGate passed our beacon to APRS-IS in {BEACON_WAIT} seconds. {usual}")

    def _gate(self, source, dest, digis, info):
        line = igate_line(source, dest, digis, info, self.call)
        if not line:
            return
        now = time.time()
        self.gate_seen = {k: t for k, t in self.gate_seen.items() if now - t < 30}
        key = (source.upper(), line.split(":", 1)[1])
        if key in self.gate_seen:
            return
        self.gate_seen[key] = now
        if self._is_send(line):
            self.gated += 1

    def _is_send(self, line):
        try:
            self.is_writer.write(line.encode("latin-1", "replace") + b"\r\n")
        except Exception:
            return False
        self.raw("IS " + line)
        return True

    def _is_say(self, problem):
        """Say an APRS-IS problem once, not on every retry."""
        if problem != self.is_problem:
            self.say(problem)
            self.is_problem = problem

    async def _beacon_watcher(self):
        """Read-only APRS-IS link that sees our own packets: APRS-IS never sends a client the packets from
        its own login call, so this logs in as N0CALL, read only, with a filter for our call."""
        host, _, port = self.conf["aprsis_server"].rpartition(":")
        wait = 10
        while True:
            writer = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 30)
                writer.write(f"user N0CALL pass -1 vers d750-aprs {VERSION} filter b/{self.call}\r\n".encode())
                await writer.drain()
                self.watch_up = True
                wait = 10
                while True:
                    raw = await asyncio.wait_for(reader.readline(), 120)
                    if not raw:
                        raise ConnectionError("the server closed the connection")
                    text = raw.decode("latin-1").strip()
                    if text.upper().startswith(self.call + ">"):
                        self.raw("IS heard " + text)
                        self._own_seen(text)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            self.watch_up = False
            if writer:
                try:
                    writer.close()
                except Exception:
                    pass
            await asyncio.sleep(wait)
            wait = min(wait * 2, 600)

    def igate_start(self):
        if self.is_task is None or self.is_task.done():
            self.is_task = asyncio.get_running_loop().create_task(self._aprsis())

    def igate_stop(self):
        if self.is_task:
            self.is_task.cancel()
            self.is_task = None
        if self.is_writer:
            try:
                self.is_writer.close()
            except Exception:
                pass
        self.is_writer = None
        self.is_problem = None

    async def _aprsis(self):
        host, _, port = self.conf["aprsis_server"].rpartition(":")
        passcode = self.conf["aprsis_pass"].strip()
        if not passcode:
            self.say("The iGate is on, but aprsis_pass is not set in aprs.conf, so nothing is gated." if self.rf else
                     "RF is off and aprsis_pass is not set in aprs.conf, so the station is not on APRS-IS at all.")
            return
        wait = 10
        while True:
            writer = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 30)
                await asyncio.wait_for(reader.readline(), 30)
                base = self.call.split("-")[0]
                # g/ brings messages addressed to us that were sent through the internet, aprs.fi for one.
                writer.write(f"user {self.call} pass {passcode} vers d750-aprs {VERSION} filter g/{self.call}/{base}\r\n".encode())
                await writer.drain()
                while True:
                    # Servers send a keepalive line every 20 seconds; two minutes of silence is a dead link.
                    raw = await asyncio.wait_for(reader.readline(), 120)
                    if not raw:
                        raise ConnectionError("the server closed the connection")
                    text = raw.decode("latin-1").strip()
                    if text and not text.startswith("#"):
                        self._from_is(text)
                        continue
                    if not text.startswith("# logresp"):
                        continue
                    if " verified" not in text:
                        self._is_say("APRS-IS did not verify the passcode, so nothing is gated. Check aprsis_pass." if self.rf
                                     else "APRS-IS did not verify the passcode, so nothing is sent there. Check aprsis_pass.")
                        writer.close()
                        await asyncio.sleep(1800)
                        break
                    self.is_server = text.rsplit("server", 1)[-1].strip() if "server" in text else host
                    self.is_writer = writer
                    self.is_problem = None
                    wait = 10
                    self.say(f"iGate on: passing what the radio hears to APRS-IS, server {self.is_server}." if self.rf
                             else f"On APRS-IS, server {self.is_server}: the beacon and messages go this way.")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                why = str(e) or type(e).__name__
                self._is_say(f"Lost APRS-IS ({why}). Trying again, every few minutes at most.")
            self.is_writer = None
            if writer:
                try:
                    writer.close()
                except Exception:
                    pass
            await asyncio.sleep(wait)
            wait = min(wait * 2, 600)

    # -- the loops
    async def run(self):
        # The lock comes before anything else: before the outbox is read, and before _start_servers unlinks
        # the control socket. A second daemon stops here, having opened no port and no socket.
        if self.lock_fd is None and not self.take_lock():
            self.say(LOCKED_WORDS)
            raise SystemExit(1)
        self._load_outbox()
        if not self.rf:
            await self._run_is_only()
            return
        import serial
        self.started, self.started_mono = time.time(), self.mono()
        self.tnc_down_since = self.started_mono
        if not self.state.get("tallies_since"):
            self.state["tallies_since"] = time.time()
            self._save_state()
        self._schedule_daily_note()
        self.say(f"d750-aprs for {self.call} starting. Transmitting is {'on' if self.transmit else 'off'}.")
        self._conf_check()
        self.say(f"Auto ack is {'on' if self.auto_ack else 'off'}: aprs.conf says auto_ack = {self.auto_ack_word.strip()[:20] or 'nothing'}.")
        self.say(f"Ack to the bare call is {'on' if self.ack_bare_call else 'off'}: aprs.conf says ack_bare_call = "
                 f"{self.ack_bare_call_word.strip()[:20] or 'nothing'}.")
        self._freq_check()
        if self.outbox:
            self.say(f"{len(self.outbox)} messages waiting from before the start; none goes out in the first "
                     f"{START_HOLD} seconds.")
        await self._start_servers()
        asyncio.get_running_loop().create_task(self._timers())
        if self.igate:
            self.igate_start()
        if self.conf["aprsis_beacon"].lower() in ("watch", "fallback"):
            asyncio.get_running_loop().create_task(self._beacon_watcher())
        if self.digi != "off":
            self.say(self._digi_state())
        while True:
            try:
                s = serial.Serial()
                s.port, s.baudrate, s.timeout = self.conf["tnc"], 9600, 0
                # DTR and RTS as most serial programs set them. d750d has opened this radio's ports with
                # both raised for days without keying it; "low" holds them down instead.
                up = self.conf.get("tnc_lines", "raised") != "low"
                s.dtr, s.rts = up, up
                s.open()
            except Exception as e:
                missing = isinstance(e, FileNotFoundError) or "No such file" in str(e)
                why = "is not there yet" if missing else (
                    "is not yours to open; run sudo ./install-udev.sh from the d750ctrl folder" if "denied" in str(e) else f"cannot be opened: {e}")
                if missing and not self._port_lost_flag():
                    self._port_lost, self.port_lost_at = True, time.time()   # its return gets the check beacon
                if missing and not radio_on_usb():
                    self.radio_off_since = self.radio_off_since or time.time()
                    why = "is not there: the radio is off"
                if why != getattr(self, "_port_problem", None):
                    self.say(f"The TNC port {self.conf['tnc']} {why}. Waiting for it.")
                    self._port_problem = why
                await asyncio.sleep(30)
                continue
            self._port_problem = None
            try:
                s.write(kiss_params(self.conf))
                self.raw(f"KISS settings sent: TX delay {int(self.conf['kiss_txdelay']) * 10} ms, persistence "
                         f"{self.conf['kiss_persist']}, slot time {int(self.conf['kiss_slottime']) * 10} ms, half duplex")
            except Exception:
                pass
            self.serial = s
            if self._port_lost_flag():
                gap = time.time() - (self.port_lost_at or time.time())
                then = f"a TNC reset follows in {CHECK_AFTER // 60} minutes" + (
                    ", then a check beacon" if self.conf["restart_check"].lower() in ("on", "yes") else "")
                if gap < RESTART_GAP:
                    # Back within minutes: the radio restarted by itself, a brownout most likely.
                    self.say(f"Listening on {self.conf['tnc']} again after {int(gap)} seconds: the radio restarted; "
                             f"{then}.")
                    self._restart_seen()
                else:
                    self.say(f"The radio is back after {gap / 60:.0f} minutes off. Listening on {self.conf['tnc']}; "
                             f"{then}.")
                self._port_lost, self.radio_off_since = False, None
                self._after_return()
            else:
                self.say(f"Listening on {self.conf['tnc']}.")
            lost = asyncio.get_running_loop().create_future()
            loop = asyncio.get_running_loop()

            def readable():
                try:
                    data = s.read(4096)
                except Exception:
                    data = None
                if data:
                    self.bytes_in += len(data)
                if data is None:
                    loop.remove_reader(s.fileno())
                    if not lost.done():
                        lost.set_result(None)
                    return
                for frame in self.kiss.feed(data):
                    for w in list(self.clients):
                        self._client_write(w, kiss_encode(frame))
                    self.on_frame(frame)

            loop.add_reader(s.fileno(), readable)
            await lost
            self.serial = None
            try:
                s.close()
            except Exception:
                pass
            self._port_lost, self.port_lost_at = True, time.time()
            # No alert here: switching the radio off looks the same. Its return within minutes means a restart,
            # and that is when the alert goes out.
            self.say("Lost the TNC port: the radio was switched off, or restarted. Trying again in 10 seconds.")
            await asyncio.sleep(10)

    def _conf_check(self):
        """Said at every start: any line of aprs.conf that is not a known setting, then rf as read."""
        try:
            for note in conf_notes(CONF):
                self.say(note)
        except (OSError, UnicodeDecodeError) as e:
            self.say(f"aprs.conf could not be read for its notes: {type(e).__name__}.")
        if self.rf:
            self.say(f"RF is on: aprs.conf says rf = {no_controls(self.rf_word.strip())[:20] or 'nothing'}. "
                     f"The TNC port is used.")

    def _freq_check(self):
        """Say once, at the start, when beacon_freq is set but is not a frequency the beacon can carry."""
        word = self.conf.get("beacon_freq", "").strip()
        if word and not freq_text(word):
            self.say(f"beacon_freq is not a frequency from 100 to 999.999 MHz, so the beacon carries none: "
                     f"{no_controls(word)[:20]}.")

    async def _run_is_only(self):
        """rf = off: the control socket, the timers and the APRS-IS link, and nothing else. The TNC port is never
        opened, no KISS port is shared, no CAT line goes to d750d, and nothing goes on the air."""
        self.started, self.started_mono = time.time(), self.mono()
        self.say(f"d750-aprs for {self.call} starting. Transmitting is {'on' if self.transmit else 'off'}.")
        self._conf_check()
        self.say(f"RF is off: aprs.conf says rf = {no_controls(self.rf_word.strip())[:20] or 'nothing'}. APRS-IS only: "
                 f"the TNC port is never opened and nothing goes on the air.")
        self.say(f"Auto ack is {'on' if self.auto_ack else 'off'}: aprs.conf says auto_ack = {self.auto_ack_word.strip()[:20] or 'nothing'}.")
        self.say(f"Ack to the bare call is {'on' if self.ack_bare_call else 'off'}: aprs.conf says ack_bare_call = "
                 f"{self.ack_bare_call_word.strip()[:20] or 'nothing'}.")
        self._freq_check()
        if self.outbox:
            self.say(f"{len(self.outbox)} messages waiting from before the start; none goes out in the first "
                     f"{START_HOLD} seconds.")
        await self._start_servers()
        loop = asyncio.get_running_loop()
        loop.create_task(self._timers())
        self.igate_start()             # the APRS-IS link is the only path, whatever igate says
        await loop.create_future()     # runs until stopped

    async def _sleep(self, seconds):
        await asyncio.sleep(seconds)

    async def _timers(self):
        """Beacons, the status message, heartbeats and the waiting list, every 5 seconds. An error in one pass
        is caught, logged once and sent as one notice, and the loop goes on: it never ends in silence."""
        beat = [0.0]
        while True:
            ok = True
            for part in (lambda: self._beat_pass(beat), self._outbox_pass):     # each on its own, so one
                try:                                                            # failing stops neither
                    part()
                except Exception as e:
                    ok = False
                    self._timer_fault(e)
            if ok:
                self.timer_fault = None
            await self._sleep(5)

    def _timer_fault(self, e):
        what = f"{type(e).__name__}: {e}"[:120]
        if getattr(self, "timer_fault", None) is None:
            self.timer_fault = what
            self.say(f"The timer pass failed and goes on every 5 seconds: {what}")
            mono = self.mono()
            if mono - getattr(self, "timer_notice_mono", -HOUR - 1) > HOUR:      # at most one notice an hour
                self.timer_notice_mono = mono
                self.notify("alerts", "d750-aprs timer pass failed", f"{what}. Beacons and expiry go on trying.", 4)

    def _beat_pass(self, beat):
        """Heartbeats, the beacon and the status message, when due."""
        interval = max(10, int(self.conf["interval"])) * 60
        now = time.time()
        if now - beat[0] >= HEARTBEAT:
            beat[0] = now
            if not self.rf:
                for what in ("tnc", "heard"):
                    self.push(what, "rf off, APRS-IS only")
            elif self.serial:
                self.push("tnc", f"TNC connected, {self.heard} heard")
            elif self.radio_off():
                # Switched off, at night say: the radio's monitors stay up and say so, instead of alarming.
                off = f"radio off since {datetime.fromtimestamp(self.radio_off_since):%H:%M}"
                for what in ("tnc", "heard", "beacon"):
                    self.push(what, off)
            if self.is_writer:
                self.push("igate", f"server {self.is_server}, {self.gated} gated")
        if self.transmit and self.home and (self.serial if self.rf else self.is_writer):
            # Due by the kept time of the last beacon; 20 seconds after a start to let the TNC settle.
            # With rf off the beacon and the status message go by APRS-IS, once the link is up.
            if now - self.last_beacon >= interval and now - self.started > 20:
                self.beacon()
            every = max(30, int(self.conf["status_interval"] or 360)) * 60
            if self.conf["status"].strip() and now - self.state.get("last_status", 0) >= every and now - self.started > 40:
                self.announce()

    # -- the waiting list: expiry, radio tries, then APRS-IS
    def _end_group(self, group, state, why=None):
        """Take every waiting part of one message out of the list, with one state: expired or failed. With why,
        an expiry is logged with the reason and sends no notice (transmit was turned off on purpose)."""
        ids = sorted((k for k, m in self.outbox.items() if m["group"] == group), key=lambda k: self.outbox[k]["part"])
        if not ids:
            return
        gone = [self.outbox.pop(k) for k in ids]
        for k in ids:
            self.last_rf_mono.pop(k, None)
        try:
            self._save_outbox()
        except Exception as e:
            self.say(f"The outbox file could not be saved after a message ended: {type(e).__name__}")
        to, text = gone[0]["to"], " ".join(m["text"] for m in gone)
        for k, m in zip(ids, gone):
            self.msg_event(dir="out", call=m["to"], id=k, state=state)
        if state == "expired" and why:
            self.say(f"Message to {to} expired, not sent, {why}: {text}")
        elif state == "expired":
            self.say(f"Message to {to} expired, not sent: {text}")
            self.notify(self.conf["notify_topic"], f"APRS message to {to} expired, not sent", text, 3)
        else:
            rf, inet = max(m["tries"] for m in gone), max(m["is_tries"] for m in gone)
            self.say(f"Message to {to} was not acknowledged: {rf} radio and {inet} internet tries")
            self.notify(self.conf["notify_topic"], f"APRS message to {to} not acknowledged",
                        f"After {rf} radio and {inet} internet tries: {text}", 3)

    def _outbox_pass(self):
        """One pass over the waiting list, every few seconds. Expiry runs always, transmit on or off; tries
        only with transmit on, past the first minute after a start, and with a plausible clock."""
        now, mono = self.clock(), self.mono()
        if self.serial:
            self.tnc_down_since = None
        elif self.tnc_down_since is None:
            self.tnc_down_since = mono
        late = {m["group"] for m in self.outbox.values() if now - m["queued"] > EXPIRE or m["queued"] > now}
        for group in sorted(late):
            self._end_group(group, "expired")
        if not self.transmit:
            self.expire_all("transmit is off")       # nothing waits for transmit to come back on
            return
        if not self.outbox or mono - self.started_mono < START_HOLD or not self._clock_ok(now):
            return
        tnc_gone = self.serial is None and mono - self.tnc_down_since >= TNC_DOWN
        for msgid in sorted(self.outbox, key=lambda k: (self.outbox[k]["queued"], self.outbox[k]["part"])):
            m = self.outbox.get(msgid)
            if m is None or now < m["next"]:
                continue
            if m["path"] == "rf" and not self.rf:
                m["path"], m["next"] = "is", now          # from before rf was turned off: APRS-IS only now
                self._save_outbox()
                self.say(f"Message to {m['to']} goes by APRS-IS now: rf is off")
            if m["path"] == "rf":
                if m["tries"] >= RF_TRIES or tnc_gone:
                    m["path"], m["next"] = "is", now      # never back to the radio
                    self._save_outbox()
                    why = f"{RF_TRIES} radio tries spent" if m["tries"] >= RF_TRIES else "the TNC has been down a minute"
                    self.say(f"Message to {m['to']} goes by APRS-IS now: {why}")
                elif self.serial:
                    self._try_rf(msgid, m, now, mono)
                    continue
                else:
                    continue
            if m["is_tries"] >= IS_TRIES:
                self._end_group(m["group"], "failed")
                continue
            if now - m["last_rf"] < RF_TO_IS or mono - self.last_rf_mono.get(msgid, mono - RF_TO_IS) < RF_TO_IS:
                continue
            if self.is_writer:
                self._try_is(msgid, m, now)

    def expire_all(self, why):
        """Expire every waiting message of the station's own; how many messages there were."""
        groups = sorted({m["group"] for m in self.outbox.values()})
        for group in groups:
            self._end_group(group, "expired", why)
        return len(groups)

    def _try_rf(self, msgid, m, now, mono):
        # The try is counted and saved first, then the frame goes, so a crash never repeats a try.
        if not (self.transmit and self.rf):
            return
        m["tries"] += 1
        m["last_rf"], m["next"] = now, now + RF_WAITS[m["tries"] - 1]
        self.last_rf_mono[msgid] = mono
        self._save_outbox()
        if self.send_frame(message_info(m["to"], m["text"], msgid), why=f"the message to {m['to']}"):
            self.say(f"Message to {m['to']} sent, try {m['tries']} of {RF_TRIES}")
            self.msg_event(dir="out", call=m["to"], id=msgid, state="sent", tries=m["tries"], of=RF_TRIES, via="rf")
        else:
            m["tries"] -= 1
            m["next"] = now + 60
            self._save_outbox()

    def _try_is(self, msgid, m, now):
        if not self.transmit:              # its own check, beside the pass's: transmit off stops APRS-IS too
            return
        m["is_tries"] += 1
        m["next"] = now + IS_GAP
        self._save_outbox()
        if self._is_send(f"{self.call}>{self.conf['tocall']},TCPIP*:{message_info(m['to'], m['text'], msgid)}"):
            self.say(f"Message to {m['to']} sent by APRS-IS, try {m['is_tries']} of {IS_TRIES}")
            self.msg_event(dir="out", call=m["to"], id=msgid, state="sent", tries=m["is_tries"], of=IS_TRIES, via="is")
        else:
            m["is_tries"] -= 1
            self._save_outbox()

    def set_switch(self, key, on):
        """Turn transmit or auto_ack on or off, and save it in aprs.conf, so a restart keeps it. Off takes
        effect at once, saved or not; on only once it is saved."""
        word = "Transmitting" if key == "transmit" else "Auto ack"
        expired = ""
        if not on:
            setattr(self, key, False)           # at once, before the save, whether or not the save works
            if key == "transmit":
                n = self.expire_all("transmit was turned off")
                if n:
                    expired = f" {n} waiting message{'' if n == 1 else 's'} expired."
        try:
            set_conf(key, "on" if on else "off", CONF)
        except Exception:
            if on:
                self.say(f"{word} stays off: aprs.conf could not be saved.")
                return f"{word} stays off: aprs.conf could not be saved."
            self.say(f"{word} is now off, but aprs.conf could not be saved: a restart would read the old value.")
            return f"{word} is off, but aprs.conf could not be saved: a restart would read the old value.{expired}"
        setattr(self, key, on)
        if key == "auto_ack":
            self.auto_ack_word = "on" if on else "off"
        self.say(f"{word} is now {'on' if on else 'off'}.{expired}")
        return f"{word} is {'on' if on else 'off'}.{expired}"

    def state_words(self):
        """The read-only state for programs such as aprs-mail: changes nothing, sends nothing."""
        now, mono = self.clock(), self.mono()
        return {"capability": 1, "version": VERSION, "tnc": bool(self.serial), "rf": self.rf, "transmit": self.transmit,
                "auto_ack": self.auto_ack,
                "igate": "connected" if self.is_writer else ("waiting" if self.igate or not self.rf else "off"),
                "clock_ok": now > self.clock_floor, "starting": mono - self.started_mono < START_HOLD,
                "waiting": len(self.outbox),
                "sent_last_hour": max(sum(1 for t in self.cap_times if now - t < HOUR),
                                      sum(1 for t in self.cap_mono if mono - t < HOUR)),
                "cap": MSG_CAP}

    async def _start_servers(self):
        # With rf off there is no TNC to share: no KISS port is opened, so none is held from another program.
        for spec in (self.conf["kiss_listen"].split() if self.rf else []):
            host, _, port = spec.rpartition(":")
            try:
                await asyncio.start_server(self._kiss_client, host, int(port))
                self.say(f"Sharing the TNC with KISS programs on {host} port {port}.")
            except OSError as e:
                self.say(f"Cannot share KISS on {spec}: {e.strerror}.")
        try:
            os.unlink(SOCK)
        except FileNotFoundError:
            pass
        await asyncio.start_unix_server(self._control, SOCK)
        os.chmod(SOCK, 0o600)

    def _client_write(self, w, data):
        try:
            w.write(data)
        except Exception:
            self.clients.discard(w)

    async def _kiss_client(self, reader, writer):
        if not self.rf:                    # never reached, since no KISS port is opened with rf off; a second guard
            writer.close()
            return
        peer = writer.get_extra_info("peername")
        who = f"{peer[0]}" if peer else "a client"
        self.clients.add(writer)
        told = False
        k = KissReader()
        try:
            while True:
                try:
                    data = await asyncio.wait_for(reader.read(4096), 3 if not told else None)
                except asyncio.TimeoutError:
                    data = None
                if not told and (data or data is None):
                    # A port check (Uptime Kuma) connects and leaves at once; only a program that stays or sends is said.
                    self.say(f"KISS program connected from {who}.")
                    told = True
                if data is None:
                    continue
                if not data:
                    break
                for frame in k.feed(data):
                    d = ax25_decode(frame)
                    if not self.transmit:
                        self.say(f"Held back a frame from {who}: transmitting is off.")
                        continue
                    if self.serial:
                        self.serial.write(kiss_encode(frame))
                        if d:
                            self.raw("TX from " + who + " " + tnc2(d[0], d[1], d[2], d[3]))
        finally:
            self.clients.discard(writer)
            if told:
                self.say(f"KISS program from {who} disconnected.")

    async def _control(self, reader, writer):
        line = (await reader.readline()).decode("utf-8", "replace").strip()
        cmd, _, rest = line.partition(" ")
        reply = "Unknown command."
        if cmd == "status":
            up = int((time.time() - self.started) / 60)
            if not self.rf:
                reply = (f"{self.call}: TNC not used, rf is off, transmitting {'on' if self.transmit else 'off'}, "
                         f"up {up} minute{'' if up == 1 else 's'}, {len(self.outbox)} messages waiting. "
                         + (f"APRS-IS only, server {self.is_server}." if self.is_writer else
                            "APRS-IS only, not connected to APRS-IS."))
            else:
                reply = (f"{self.call}: TNC {'connected' if self.serial else 'not connected'}, transmitting "
                     f"{'on' if self.transmit else 'off'}, {self.heard} packet{'' if self.heard == 1 else 's'} heard in {up} minute{'' if up == 1 else 's'} from {self.bytes_in} bytes, "
                     f"{len(self.clients)} KISS programs, {len(self.outbox)} messages waiting. "
                     + (f"iGate on, server {self.is_server}, {self.gated} gated." if self.is_writer else
                        "iGate on, not connected to APRS-IS." if self.igate else "iGate off."))
            reply = (reply
                     + " " + self._digi_state()
                     + f" Auto ack {'on' if self.auto_ack else 'off'}.")
        elif cmd == "state":
            reply = json.dumps(self.state_words())
        elif cmd == "beacon":
            self.beacon("by hand")
            reply = "Done."
        elif cmd == "announce":
            reply = "Status sent." if self.announce("by hand") else "No status sent: set status in aprs.conf, and transmit must be on."
        elif cmd == "digi":
            if rest in DIGI_WORDS and self.rf:
                self.digi = rest
                for h in self.digi_pending.values():
                    h.cancel()
                self.digi_pending = {}
                self.say(self._digi_state())
            reply = self._digi_state()
        elif cmd == "igate" and not self.rf:
            self.igate = rest == "on"
            reply = ("RF is off, so nothing is heard and nothing is gated. The APRS-IS link stays up: "
                     "it carries the beacon and messages.")
        elif cmd == "igate":
            self.igate = rest == "on"
            if self.igate:
                self.igate_start()
            else:
                self.igate_stop()
                self.say("iGate off.")
            reply = f"iGate {'on' if self.igate else 'off'}."
        elif cmd == "transmit":
            reply = self.set_switch("transmit", rest == "on")
        elif cmd == "auto_ack":
            reply = self.set_switch("auto_ack", rest == "on")
        elif cmd == "send":
            to, _, text = rest.partition(" ")
            if to and text:
                ids = self.send_message(to, text)
                if isinstance(ids, str):
                    reply = ids
                else:
                    reply = (f"Queued as {ids[0]}." if len(ids) == 1 else
                             f"Queued in {len(ids)} parts, as {', '.join(ids)}.")
            else:
                reply = "Usage: send CALL TEXT"
        writer.write((reply + "\n").encode())
        await writer.drain()
        writer.close()


# ---------------------------------------------------------------- the command line

USAGE = """d750-aprs: APRS through the TM-D750's TNC in KISS mode.
  d750-aprs daemon             run the daemon (the user service does this)
  d750-aprs listen             follow packets as plain lines; Ctrl+C stops
  d750-aprs last [N] [TEXT]    the last N lines of today's log (20), only those with TEXT
  d750-aprs status             the daemon's state
  d750-aprs beacon             send the home beacon now
  d750-aprs announce           send the status message (status in aprs.conf) now; it also goes every 6 hours
  d750-aprs transmit on|off    allow or stop every transmission: beacons, messages, acks, KISS programs
  d750-aprs auto_ack on|off    acknowledge messages to this exact call (and, with ack_bare_call on in
                               aprs.conf, the bare call), or not
  d750-aprs igate on|off       gate what the radio hears to APRS-IS, and send this station's own
                               messages and acks there when needed (needs aprsis_pass)
  d750-aprs digi off|fillin|wide   repeat APRS packets: fillin for WIDE1-1 and our call, wide also WIDEn-N
  d750-aprs send CALL TEXT     send an APRS message, retried until acknowledged; refused with transmit off
  d750-aprs state              the daemon's state as one JSON line, for programs; changes nothing
With rf = off in aprs.conf it works over APRS-IS only and never opens the TNC port.
Settings: ~/.config/d750ctrl/aprs.conf. Logs: ~/.local/share/d750ctrl/log/aprs-DATE.txt."""


CONTROL_TIMEOUT = 15      # seconds the command line waits for the daemon's answer; it never hangs


def control(line):
    import socket
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(CONTROL_TIMEOUT)
    try:
        try:
            s.connect(SOCK)
        except OSError:
            print("\n".join(unreachable_lines(SOCK)))
            return 1
        try:
            s.sendall((line + "\n").encode())
            answer = s.makefile().readline().strip()
        except OSError:
            answer = ""
        if not answer:
            print(f"No answer from the d750-aprs daemon in {CONTROL_TIMEOUT} seconds. It may have acted: "
                  "check d750-aprs status before trying again.")
            return 1
        print(answer)
        return 0
    finally:
        s.close()


def switch(key, value):
    """transmit or auto_ack from the command line. Off tells the running daemon first, then saves, so a
    settings file that cannot be written never stops the daemon from stopping. On saves first, and stays
    off when the save fails."""
    word = "Transmit" if key == "transmit" else "Auto ack"
    if value == "off":
        told = control(f"{key} off")
        try:
            set_conf(key, "off", CONF)
        except Exception:
            print(f"{word} off was not saved: aprs.conf could not be written. A restart would read the old value.")
            return 1
        return told
    try:
        set_conf(key, "on", CONF)
    except Exception:
        print(f"{word} stays off: aprs.conf could not be written.")
        return 1
    return control(f"{key} on")


def today_log():
    return os.path.join(LOGDIR, f"aprs-{datetime.now():%Y-%m-%d}.txt")


def main(argv):
    cmd = argv[0] if argv else "help"
    if cmd == "daemon":
        d = Daemon(load_conf())
        if not d.take_lock():          # before any port or socket is opened
            d.say(LOCKED_WORDS)
            return 1
        asyncio.run(d.run())
    elif cmd == "listen":
        path = today_log()
        print(f"Following {path}. Ctrl+C stops.", flush=True)
        f = open(path, encoding="utf-8") if os.path.exists(path) else None
        if f:
            f.seek(0, 2)
        try:
            while True:
                if f is None and os.path.exists(path):
                    f = open(path, encoding="utf-8")
                line = f.readline() if f else ""
                if line:
                    print(line.rstrip("\n"), flush=True)
                else:
                    time.sleep(0.5)
                    if today_log() != path:
                        path, f = today_log(), None
        except KeyboardInterrupt:
            print("Stopped.")
    elif cmd == "last":
        n = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 20
        text = " ".join(a for a in argv[1:] if not a.isdigit()).lower()
        path = today_log()
        lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        if text:
            lines = [x for x in lines if text in x.lower()]
        print(f"{len(lines[-n:])} of {len(lines)} lines today{' with ' + repr(text) if text else ''}.")
        for x in lines[-n:]:
            print(x)
    elif cmd in ("transmit", "auto_ack") and len(argv) == 2 and argv[1] in ("on", "off"):
        return switch(cmd, argv[1])
    elif cmd == "digi" and len(argv) == 2 and argv[1] in DIGI_WORDS:
        set_conf("digi", argv[1])
        return control(f"digi {argv[1]}")
    elif cmd == "igate" and len(argv) == 2 and argv[1] in ("on", "off"):
        set_conf("igate", "rx" if argv[1] == "on" else "off")
        return control(f"igate {argv[1]}")
    elif cmd in ("status", "state", "beacon", "announce"):
        return control(cmd)
    elif cmd == "send" and len(argv) >= 3:
        return control("send " + argv[1] + " " + " ".join(argv[2:]))
    else:
        print(USAGE)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
