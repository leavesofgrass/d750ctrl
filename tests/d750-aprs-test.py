"""Offline tests for d750-aprs: KISS, AX.25, APRS parsing, the plain lines, and the guards on the station's
own messages and acknowledgements.

Run: python3 -I tests/d750-aprs-test.py. Nothing here opens a port or transmits: stand-ins take the place of
the serial port, the air and APRS-IS, and every state, settings and log path is in a throwaway folder.
"""

import importlib.util
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
TOP = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("aprs", os.path.join(TOP, "d750-aprs.py"))
aprs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aprs)

# Every path the program could write or read is moved into a throwaway folder first, before any daemon is
# made, so nothing here can reach the station's own settings, state, logs, socket or push files.
import tempfile
SAFE = tempfile.mkdtemp(prefix="d750-aprs-test-paths-")
aprs.CONF, aprs.STATE, aprs.LOGDIR = (os.path.join(SAFE, n) for n in ("aprs.conf", "aprs.json", "log"))
aprs.MESSAGES, aprs.SOCK = os.path.join(aprs.LOGDIR, "messages.jsonl"), os.path.join(SAFE, "d750-aprs.sock")
aprs.PUSH_FILES = {w: os.path.join(SAFE, f"push-{w}") for w in aprs.PUSH_FILES}

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"Fail: {name}\n  got:  {got!r}\n  want: {want!r}")


def near(a, b, tol=1e-4):
    return abs(a - b) < tol


# KISS: escaping both special bytes, and a frame split across reads.
data = bytes([0x01, 0xC0, 0x02, 0xDB, 0x03])
enc = aprs.kiss_encode(data)
check("kiss escapes", enc, bytes([0xC0, 0x00, 0x01, 0xDB, 0xDC, 0x02, 0xDB, 0xDD, 0x03, 0xC0]))
r = aprs.KissReader()
check("kiss split read, first half", r.feed(enc[:4]), [])
check("kiss split read, second half", r.feed(enc[4:]), [data])
check("kiss skips non-data frames", aprs.KissReader().feed(bytes([0xC0, 0x06, 0x01, 0xC0])), [])

# AX.25: a round trip with a path, and the repeated flag shown as *.
frame = aprs.ax25_encode("N0CALL-2", "APZ750", ["WIDE1-1", "WIDE2-1"], "=test")
src, dst, digis, info = aprs.ax25_decode(frame)
check("ax25 source", src, "N0CALL-2")
check("ax25 dest", dst, "APZ750")
check("ax25 path", [d for d, _ in digis], ["WIDE1-1", "WIDE2-1"])
check("ax25 info", info, "=test")
check("tnc2 text", aprs.tnc2(src, dst, [("W7DEN-3", True), ("WIDE2-1", False)], info), "N0CALL-2>APZ750,W7DEN-3*,WIDE2-1:=test")
check("ax25 rejects junk", aprs.ax25_decode(b"\x01\x02"), None)

# Uncompressed position, the APRS spec's own example.
p = aprs.parse("N0CALL", "APRS", "!4903.50N/07201.75W-Test 001234")
check("position type", p["type"], "position")
check("position lat", near(p["lat"], 49 + 3.50 / 60), True)
check("position lon", near(p["lon"], -(72 + 1.75 / 60)), True)
check("position symbol", p["symbol"], "/-")
check("position comment", p["comment"], "Test 001234")

# With a timestamp, course and speed, and altitude.
p = aprs.parse("N0CALL", "APRS", "@092345z4903.50N/07201.75W>088/036/A=001234 moving")
check("timestamped course", p["course"], 88)
check("timestamped speed", p["speed_kn"], 36)
check("altitude", p["alt_ft"], 1234)
check("altitude removed from comment", p["comment"], "moving")

# Compressed position, worked from the spec: 49.5 N, 72.75 W.
p = aprs.parse("N0CALL", "APRS", "=/5L!!<*e7> sT")
check("compressed lat", near(p["lat"], 49.5), True)
check("compressed lon", near(p["lon"], -72.75), True)
check("compressed symbol", p["symbol"], "/>")

# Mic-E: 41 43.25 N, 72 43.50 W, 20 knots, course 90, In Service.
p = aprs.parse("N0CALL-9", "T1TS2U", "`dGNn v>/hello")
check("mic-e type", p["type"], "position")
check("mic-e lat", near(p["lat"], 41 + 43.25 / 60), True)
check("mic-e lon", near(p["lon"], -(72 + 43.50 / 60)), True)
check("mic-e speed", p["speed_kn"], 20)
check("mic-e course", p["course"], 90)
check("mic-e symbol", p["symbol"], "/>")
check("mic-e status", p["status"], "In Service")
check("mic-e comment", p["comment"], "hello")

# Mic-E from a TH-D75: type code > and &, altitude after it, a carriage return at the end.
p = aprs.parse("N0CALL-7", "T1TS2U", "`dGNn v>/>\"3r}146.520MHz T100 +060 hello&\r")
check("mic-e kenwood comment", p["comment"], "146.520MHz T100 +060 hello")
check("mic-e kenwood altitude", p.get("alt_m"), 0)
line = aprs.describe(p, [], None, "mi", "N0CALL-2")
check("mic-e kenwood line", line, "N0CALL-7 car: 23 mph east, In Service, 146.520MHz T100 +060 hello, direct")
p = aprs.parse("N0CALL-7", "T1TS2U", "`dGNn v>/>440.475MHz T123 +500n0call@example.org&\r")
check("frequency field gets a space after it", aprs.describe(p, [], None, "mi", "X"),
      "N0CALL-7 car: 23 mph east, In Service, 440.475MHz T123 +500 n0call@example.org, direct")
p = aprs.parse("N0CALL-9", "T1TS2U", "`dGNn v>/`hi there_%")
check("mic-e yaesu comment", p["comment"], "hi there")
check("one line, whatever the comment", aprs.describe(aprs.parse("N0CALL", "APRS", ">two\rlines\n"), [], None, "mi", "X"),
      "N0CALL status: two lines, direct")

# Status, messages, acknowledgements, third party, objects, weather.
check("status", aprs.parse("N0CALL", "APRS", ">Net tonight 1900")["text"], "Net tonight 1900")
m = aprs.parse("W7XYZ", "APRS", ":N0CALL-2 :Hello there{12")
check("message", (m["type"], m["to"], m["text"], m["id"]), ("message", "N0CALL-2", "Hello there", "12"))
m = aprs.parse("W7XYZ", "APRS", ":N0CALL-2 :Reply ack style{AB}CD")
check("message with reply-ack id", (m["text"], m["id"]), ("Reply ack style", "AB"))
a = aprs.parse("W7XYZ", "APRS", ":N0CALL-2 :ack12")
check("ack", (a["type"], a["id"]), ("ack", "12"))
t = aprs.parse("N0IGATE", "APRS", "}W7XYZ>APRS,TCPIP,N0IGATE*:>via the internet")
check("third party", (t["type"], t["source"], t.get("third_party")), ("status", "W7XYZ", True))
o = aprs.parse("W7XYZ", "APRS", ";CERT-HQ  *111111z4903.50N/07201.75W-shelter open")
check("object", (o["type"], o["name"], o["alive"], o["comment"]), ("object", "CERT-HQ", True, "shelter open"))
w = aprs.parse("W7WX", "APRS", "!4903.50N/07201.75W_220/004g005t077r000p000h50b09900")
check("weather in a position", (w["weather"]["dir"], w["weather"]["wind"], w["weather"]["temp"]), (220, 4, 77))

# The beacon, and coordinate text.
check("lat text", aprs.lat_text(41.7147), "4142.88N")
check("lon text", aprs.lon_text(-72.7272), "07243.63W")
check("lon text, three digits", aprs.lon_text(-122.5), "12230.00W")
check("lat text rounds up a minute", aprs.lat_text(45.99999), "4600.00N")
conf = dict(aprs.DEFAULTS, lat="41.7147", lon="-72.7272", symbol="/-", comment="home")
check("beacon info", aprs.beacon_info(conf), "=4142.88N/07243.63W-home")
check("message info", aprs.message_info("w7xyz", "hi", "7"), ":W7XYZ    :hi{7")
p = aprs.parse("N0CALL-2", "APZ750", aprs.beacon_info(conf))
check("our beacon parses back", (near(p["lat"], 41.7147, 1e-3), near(p["lon"], -72.7272, 1e-3)), (True, True))

# Plain lines: call first, distance and direction, how it was heard.
home = (41.7, -72.7)
p = aprs.parse("K7ABC-9", "APRS", "!4144.00N/07242.00W>090/020 Monitoring")
line = aprs.describe(p, [("W7DEN-3", True)], home, "mi", "N0CALL-2")
check("line starts with the call", line.startswith("K7ABC-9 car: "), True)
check("line has distance and direction", "mi north" in line or "mi northeast" in line, True)
check("line has speed", "23 mph east" in line, True)
check("line says how it was heard", line.endswith("via W7DEN-3"), True)
check("direct when not repeated", aprs.heard_via([("WIDE1-1", False)]), "direct")
own = aprs.parse("N0CALL-2", "APZ750", "=4142.88N/07243.63W-home")
check("our beacon repeated", aprs.describe(own, [("W7DEN-3", True)], home, "mi", "N0CALL-2"), "Our beacon, repeated via W7DEN-3")
check("our beacon heard direct says nothing", aprs.describe(own, [], home, "mi", "N0CALL-2"), None)
check("directions", [aprs.dir_word(d) for d in (0, 44, 46, 180, 315)], ["north", "northeast", "northeast", "south", "northwest"])
km, brg = aprs.distance_bearing(45.0, -122.0, 46.0, -122.0)
check("one degree of latitude", (round(km), round(brg)), (111, 0))

# iGate: the passcode hash, and which packets go to APRS-IS and how.
check("passcode of N0CALL", aprs.aprsis_passcode("N0CALL-2"), 13023)
heard = [("W7DEN-3", True), ("WIDE2-1", False)]
check("igate line", aprs.igate_line("N0CALL-9", "APRS", heard, "!4903.50N/07201.75W-Test\r", "N0CALL-2"),
      "N0CALL-9>APRS,W7DEN-3*,WIDE2-1,qAR,N0CALL-2:!4903.50N/07201.75W-Test")
check("igate line, direct", aprs.igate_line("N0CALL-9", "APRS", [], ">hi", "N0CALL-2"), "N0CALL-9>APRS,qAR,N0CALL-2:>hi")
check("igate stars only the last digi used", aprs.igate_line("N0CALL-9", "APRS", [("W7DEN-3", True), ("WIDE2", True)], ">hi", "X"),
      "N0CALL-9>APRS,W7DEN-3,WIDE2*,qAR,X:>hi")
for word in ("NOGATE", "RFONLY", "TCPIP", "TCPXX"):
    check(f"igate skips {word}", aprs.igate_line("N0CALL", "APRS", [(word, False)], ">hi", "X"), None)
check("igate skips third party", aprs.igate_line("N0CALL", "APRS", [], "}W7XYZ>APRS,TCPIP,N0CALL*:>hi", "X"), None)
check("igate skips queries", aprs.igate_line("N0CALL", "APRS", [], "?APRS?", "X"), None)
check("igate skips empty", aprs.igate_line("N0CALL", "APRS", [], "\r", "X"), None)
mice = "`dGNn\x1cv>/>\"3r}&\r"
line = aprs.igate_line("N0CALL-7", "T1TS2U", [], mice, "X")
check("igate keeps Mic-E bytes as heard", line.encode("latin-1"), b"N0CALL-7>T1TS2U,qAR,X:`dGNn\x1cv>/>\"3r}&")

check("which igate, from the q construct", aprs.igate_of("N0CALL-2>APZ750,WIDE1-1,qAR,W7ABC-10:=hello"), ("qAR", "W7ABC-10"))
check("which igate, after a digi", aprs.igate_of("N0CALL-2>APZ750,W7DEN-3*,WIDE2-1,qAO,K7XYZ:=a:b"), ("qAO", "K7XYZ"))
check("no q construct", aprs.igate_of("N0CALL-2>APZ750,TCPIP*:=hello"), None)

# Digipeater: which packets to repeat, and the path they go out with. APRS only.
me = "N0CALL-2"
check("fill-in repeats WIDE1-1", aprs.next_hop([("WIDE1-1", False), ("WIDE2-1", False)], me, "fillin"),
      ([(me, True), ("WIDE2-1", False)], "fillin"))
check("fill-in leaves WIDE2-1 alone", aprs.next_hop([("W7DEN-3", True), ("WIDE2-1", False)], me, "fillin"), (None, None))
check("wide repeats WIDE2-1 and uses it up", aprs.next_hop([("W7DEN-3", True), ("WIDE2-1", False)], me, "wide"),
      ([("W7DEN-3", True), (me, True), ("WIDE2", True)], "wide"))
check("wide takes one off WIDE2-2", aprs.next_hop([("WIDE2-2", False)], me, "wide"), ([(me, True), ("WIDE2-1", False)], "wide"))
check("our call in the path", aprs.next_hop([("W7DEN-3", True), (me, False), ("WIDE2-1", False)], me, "fillin"),
      ([("W7DEN-3", True), (me, True), ("WIDE2-1", False)], "call"))
check("an alias becomes our call", aprs.next_hop([("CLUB", False)], me, "fillin", aliases=["club"]), ([(me, True)], "call"))
check("never twice", aprs.next_hop([(me, True), ("WIDE2-1", False)], me, "wide"), (None, None))
check("too many hops asked", aprs.next_hop([("WIDE3-3", False)], me, "wide", max_hops=2), (None, None))
check("N above n", aprs.next_hop([("WIDE2-3", False)], me, "wide"), (None, None))
check("path used up", aprs.next_hop([("W7DEN-3", True)], me, "wide"), (None, None))
check("off repeats nothing", aprs.next_hop([("WIDE1-1", False)], me, "off"), (None, None))
full = [(f"DIGI{n}", True) for n in range(7)] + [("WIDE2-2", False)]
check("eight hops: only N drops", aprs.next_hop(full, me, "wide"), (full[:7] + [("WIDE2-1", False)], "wide"))

heard = aprs.ax25_encode("K7ABC-9", "APRS", ["WIDE1-1", "WIDE2-1"], "!4903.50N/07201.75W-Test")
out, kind = aprs.digi_frame(heard, me, "fillin")
src, dst, digis, info = aprs.ax25_decode(out)
check("repeated frame keeps source and destination", (src, dst, kind), ("K7ABC-9", "APRS", "fillin"))
check("repeated frame path", digis, [(me, True), ("WIDE2-1", False)])
check("repeated frame keeps the packet byte for byte", out[-len(info) - 2:], heard[-len(info) - 2:])
check("same packet, same key, by any path", aprs.frame_key(out), aprs.frame_key(heard))
i_frame = bytearray(heard); i_frame[28] = 0x00
check("not APRS: a connected-mode frame is left alone", aprs.digi_frame(bytes(i_frame), me, "wide"), None)
other_pid = bytearray(heard); other_pid[29] = 0xCF
check("not APRS: another protocol is left alone", aprs.digi_frame(bytes(other_pid), me, "wide"), None)

# The daemon's part: duplicates, our own packets, transmitting off, the limit. A stand-in serial port.
import tempfile
class FakeSerial:
    def __init__(self): self.sent = []
    def write(self, b): self.sent.append(b)
with tempfile.TemporaryDirectory() as tmp:
    aprs.STATE = os.path.join(tmp, "state.json")
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me, transmit="on", digi="fillin"))
    d.say = d.raw = lambda *a: None
    d.serial = FakeSerial()
    check("daemon repeats a WIDE1-1 packet", d._digi_consider(heard), "repeated")
    check("daemon skips the same packet again", d._digi_consider(heard), None)
    check("daemon skips a copy by another digi", d._digi_consider(out), None)
    ours = aprs.ax25_encode(me, "APZ750", ["WIDE1-1"], ">ours")
    check("daemon never repeats its own", d._digi_consider(ours), None)
    check("daemon sent exactly one", len(d.serial.sent), 1)
    d.transmit = False
    check("daemon repeats nothing with transmitting off", d._digi_consider(aprs.ax25_encode("K7ABC-9", "APRS", ["WIDE1-1"], ">x")), None)
    d.transmit = True
    for n in range(aprs.DIGI_PER_MINUTE + 3):
        d._digi_consider(aprs.ax25_encode("K7ABC-9", "APRS", ["WIDE1-1"], f">n{n}"))
    check("daemon stops at its limit a minute", len(d.serial.sent), aprs.DIGI_PER_MINUTE)
    check("status says the digipeater", d._digi_state(), f"Fill-in digipeater on. {aprs.DIGI_PER_MINUTE} repeated.")

# Kuma pushes and ntfy notices: the URL each push makes, and notices only when asked for.
base = "http://127.0.0.1:3001/api/push/TOKEN?status=up&msg=OK&ping="
check("push URL, up", aprs.push_url(base, "heard K7ABC-9"), "http://127.0.0.1:3001/api/push/TOKEN?status=up&msg=heard+K7ABC-9&ping=")
check("push URL, down", aprs.push_url(base, "no TNC", up=False), "http://127.0.0.1:3001/api/push/TOKEN?status=down&msg=no+TNC&ping=")
calls = []
real, real_which = aprs._quietly, aprs.shutil.which
aprs._quietly = lambda *a: calls.append(a)
aprs.shutil.which = lambda name: sys.executable          # any program that exists stands in for notify
with tempfile.TemporaryDirectory() as tmp:
    aprs.STATE = os.path.join(tmp, "state.json")
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me, notify="off"))
    d.notify("aprs", "APRS from K7ABC", "hi", 4)
    check("no notice with notify off", calls, [])
    d.conf["notify"] = "on"
    d.notify("aprs", "APRS from K7ABC", "hi", 4)
    check("a notice with notify on", [c[1:] for c in calls], [("aprs", "APRS from K7ABC", "hi", "4")])
    aprs.PUSH_FILES = {"heard": os.path.join(tmp, "missing")}
    calls.clear()
    d.push("heard", "x")
    check("no push while the push file is missing", calls, [])
aprs._quietly, aprs.shutil.which = real, real_which

# Messages: long text in parts, APRS-IS lines, and the history aprschat reads.
check("short message, one part", aprs.message_parts("hello there"), ["hello there"])
long = "word " * 30
parts = aprs.message_parts(long)
check("long message in parts of at most 67", (len(parts), max(len(x) for x in parts)), (3, 64))
check("parts keep every word", " ".join(parts), long.strip())
check("APRS's own characters replaced", aprs.message_parts("a{b|c~d"), ["a(b/c-d"])
check("APRS-IS line", aprs.parse_tnc2("W7XYZ>APRS,TCPIP*,qAC,T2TEST::N0CALL-2 :hi{3"),
      ("W7XYZ", "APRS", [("TCPIP", True), ("qAC", False), ("T2TEST", False)], ":N0CALL-2 :hi{3"))
check("not an APRS-IS line", aprs.parse_tnc2("# aprsc 2.1"), None)
with tempfile.TemporaryDirectory() as tmp:
    aprs.STATE, aprs.MESSAGES = os.path.join(tmp, "state.json"), os.path.join(tmp, "messages.jsonl")
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me, transmit="on", notify="off"))
    d.say = d.raw = lambda *a: None
    d.started_mono -= aprs.START_HOLD + 1     # past the first minute after a start, when acks may go
    sent = []
    d.send_frame = lambda info, path=None, why="": sent.append(info) or True
    ids = d.send_message("w7xyz", "hello")
    d._for_us(aprs.parse("W7XYZ", "APRS", f":{me:<9}:ack{ids[0]}"))
    d._for_us(aprs.parse("W7XYZ", "APRS", f":{me:<9}:how are you{{7"))
    class FakeWriter:
        def __init__(self): self.lines = []
        def write(self, b): self.lines.append(b.decode("latin-1").strip())
    d.is_writer = FakeWriter()
    d._from_is(f"K7ABC>APRS,TCPIP*,qAC,T2TEST::{me:<9}:from the web{{9")
    check("ack through APRS-IS for a message from the internet", d.is_writer.lines, [f"{me}>APZ750,TCPIP*::K7ABC    :ack9"])
    d.is_writer = None
    events = [json.loads(x) for x in open(aprs.MESSAGES)]
    check("history: queued, acked, two in", [(e["dir"], e.get("state") or e.get("via"), e["call"]) for e in events],
          [("out", "queued", "W7XYZ"), ("out", "acked", "W7XYZ"), ("in", "rf", "W7XYZ"), ("in", "is", "K7ABC")])
    check("ack on the air for a message heard on the air", sent, [f":W7XYZ    :ack7"])
    check("the outbox is empty after the ack", d.outbox, {})
    d._for_us(aprs.parse("W7XYZ", "APRS", f":{me:<9}:how are you{{7"))
    check("a repeat of the same message is not a new one", len([x for x in open(aprs.MESSAGES)]), 4)

# The KISS settings sent on every connect: TX delay 300 ms, persistence 255, slot time 100 ms, half duplex.
check("KISS settings", aprs.kiss_params(aprs.DEFAULTS), bytes([0xC0, 1, 30, 0xC0, 0xC0, 2, 255, 0xC0, 0xC0, 3, 10, 0xC0, 0xC0, 5, 0, 0xC0]))
check("KISS settings kept in range", aprs.kiss_params(dict(aprs.DEFAULTS, kiss_txdelay="999"))[2], 255)

# After a restart: one notice with the day's count, a TNC reset before the check beacon, what is heard, and no
# claim about transmitting. Recorders stand in for ntfy, Kuma, CAT, the timer and the air; nothing is switched.
# Each group runs on its own, so a missing method fails that group instead of stopping the script.
from datetime import datetime


def group(fn):
    global failed
    try:
        fn()
    except Exception as e:
        failed += 1
        print(f"Fail: {fn.__name__} stopped: {type(e).__name__}: {e}")


T = datetime(2026, 11, 14, 11, 39).timestamp()      # 11:39 local time, whatever the time zone
ran = []
real = aprs._quietly
aprs._quietly = lambda *a: ran.append(a)
tmpdir = tempfile.TemporaryDirectory()
aprs.STATE, aprs.MESSAGES = os.path.join(tmpdir.name, "state.json"), os.path.join(tmpdir.name, "messages.jsonl")


states = []


def fresh(keep=False, **conf):
    """A daemon whose every way out is a recorder: notices, pushes, CAT, timers and frames on the air. Each has
    a state file of its own unless keep, which reads the one before, as a restarted daemon would."""
    if not keep:
        states.append(os.path.join(tmpdir.name, f"state-{len(states)}.json"))
        aprs.STATE = states[-1]
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me, transmit="on", lat="41.7", lon="-72.7", **conf))
    d.lines, d.told, d.later, d.seq, d.pushed = [], [], [], [], []
    d.say = d.lines.append
    d.raw = lambda *a: None
    d.push = lambda what, msg, up=True: d.pushed.append((what, msg))
    d.notify = lambda topic, title, msg, prio=3: d.told.append((topic, title, msg, prio))
    d._later = lambda delay, fn, *a: d.later.append((delay, fn.__name__, a))
    d._cat = lambda line: d.seq.append(("cat", line)) or ""        # d750d not answering: not confirmed
    d.send_frame = lambda info, path=None, why="": d.seq.append(("air", info)) or True
    d.serial = FakeSerial()
    d.watch_up = True
    d._keyed = lambda: False
    return d


def restart_count():
    check("time spans in words", [aprs.span_words(s) for s in (30, 13 * 60, 3 * 3600 + 4 * 60, 7200)],
          ["under a minute", "13 min", "3 h 4 min", "2 h"])
    d = fresh()
    check("a restart counts", d._restart_seen(now=T), True)
    check("one notice, priority 3", d.told, [("alerts", "TM-D750 restarted, 11:39", "Restart 1 today. TNC reset follows.", 3)])
    kept = json.load(open(aprs.STATE))
    check("count and time kept in the state file", (kept.get("restarts_today"), kept.get("last_restart")), (1, T))
    d = fresh(keep=True)                             # the daemon itself restarted: the count comes from the file
    d._restart_seen(now=T + 3 * 3600 + 4 * 60)
    check("the count survives a daemon restart, with the gap", d.told,
          [("alerts", "TM-D750 restarted, 14:43", "Restart 2 today. 3 h 4 min after the last one. TNC reset follows.", 3)])
    check("a second drop within 2 minutes is the same restart", d._restart_seen(now=T + 3 * 3600 + 4 * 60 + 30), False)
    check("and gives no second notice", (len(d.told), json.load(open(aprs.STATE))["restarts_today"]), (1, 2))
    d._restart_seen(now=T + 24 * 3600)
    check("a new day starts the count again", d.told[-1][2], "Restart 1 today. 20 h 56 min after the last one. TNC reset follows.")


def reset_first():
    d = fresh()
    d._after_return()
    check("the TNC reset waits CHECK_AFTER", [x[:2] for x in d.later], [(aprs.CHECK_AFTER, "_reset_after_return")])
    d._reset_after_return(*d.later[-1][2])
    check("reset sent, no beacon yet when not confirmed", d.seq, [("cat", "TN 0,1"), ("cat", "TN 2,1")])
    check("one more try a minute later", d.later[-1][:2], (60, "_reset_after_return"))
    d._reset_after_return(*d.later[-1][2])
    check("then a line that it was not confirmed", any("did not confirm" in x for x in d.lines), True)
    check("and the check beacon after the reset", [k for k, _ in d.seq], ["cat", "cat", "cat", "cat", "air"])
    check("no third try", [x[1] for x in d.later].count("_reset_after_return"), 2)
    d = fresh()
    d._cat = lambda line: d.seq.append(("cat", line)) or line          # the radio answers: confirmed
    d._after_return()
    d._reset_after_return(*d.later[-1][2])
    check("confirmed: reset, then the check beacon", d.seq,
          [("cat", "TN 0,1"), ("cat", "TN 2,1"), ("air", aprs.beacon_info(d.conf))])
    check("the KISS settings again with the reset", d.serial.sent, [aprs.kiss_params(d.conf)])
    check("a line that the radio confirmed it", any("confirmed it" in x and "not" not in x for x in d.lines), True)
    d = fresh()
    d._after_return()
    d._after_return()                                 # the double drop: the second return replaces the first
    for _, _, args in list(d.later):
        d._reset_after_return(*args)
    check("a double drop resets once", [x for x in d.seq if x[0] == "cat"].count(("cat", "TN 0,1")), 1)
    d = fresh(restart_check="off")
    d._cat = lambda line: d.seq.append(("cat", line)) or line
    d._after_return()
    d._reset_after_return(*d.later[-1][2])
    check("restart_check off: the reset, no check beacon", [k for k, _ in d.seq], ["cat", "cat"])


def hearing():
    d = fresh()
    d._restart_seen(now=T)
    calls = []
    d._heard_air = lambda now=None: calls.append(1)
    d.on_frame(aprs.ax25_encode("K7ABC-9", "APRS", [], ">x"))
    check("a frame from the TNC counts as heard", calls, [1])
    del d._heard_air
    d.told.clear()
    d._heard_air(now=T + 13 * 60)
    check("hearing again, priority 2", d.told, [("alerts", "TM-D750 hearing again, 11:52", "First packet 13 min after the 11:39 restart.", 2)])
    check("and one line", d.lines[-1], "First packet heard 13 min after the 11:39 restart.")
    d._heard_air(now=T + 14 * 60)
    check("only the first packet", len(d.told), 1)
    d._deaf_check(T, now=T + 90 * 60)
    check("no deaf notice once a packet came", len(d.told), 1)
    d = fresh()
    d._heard_air(now=T)
    check("no hearing notice without a restart", d.told, [])


def deaf():
    d = fresh()
    d._restart_seen(now=T)
    check("deaf timer set for 90 minutes", [x for x in d.later if x[1] == "_deaf_check"], [(5400, "_deaf_check", (T,))])
    d.told.clear()
    d._deaf_check(T, now=T + 5400)
    check("deaf notice, priority 4", d.told, [("alerts", "TM-D750 has heard nothing since 11:39", "90 min since it restarted. Check the radio.", 4)])
    d._deaf_check(T, now=T + 5400)
    check("deaf notice once a restart", len(d.told), 1)
    d._heard_air(now=T + 100 * 60)
    check("hearing again still goes out after it", d.told[-1], ("alerts", "TM-D750 hearing again, 13:19", "First packet 1 h 40 min after the 11:39 restart.", 2))
    d = fresh(deaf_minutes="0")
    d._restart_seen(now=T + 600)
    check("deaf_minutes 0 turns it off", [x for x in d.later if x[1] == "_deaf_check"], [])
    d = fresh()
    d._restart_seen(now=T + 1200)
    d._restart_seen(now=T + 9000)
    d.told.clear()
    d._deaf_check(T + 1200, now=T + 1200 + 5400)
    check("no deaf notice for an earlier restart", d.told, [])
    d.serial = None
    aprs.radio_on_usb, real_usb = (lambda vendor="2166": False), aprs.radio_on_usb
    d._deaf_check(T + 9000, now=T + 9000 + 5400)
    aprs.radio_on_usb = real_usb
    check("no deaf notice with the radio switched off", d.told, [])


def igate_miss():
    ran.clear()
    d = fresh(power_cycle_cmd="d750-power cycle 10")
    d._restart_seen(now=T)
    d._after_return()
    d._reset_after_return(*d.later[-1][2])
    d._reset_after_return(*d.later[-1][2])            # the reset not confirmed either: still no alarm
    d.told.clear()
    seq = len(d.seq)
    for _ in range(3):                               # the check beacon and two scheduled ones, none carried
        if d.beacon_watch is None:
            d.beacon("timer")
        d._beacon_check(d.beacon_watch)
    check("no iGate: no notice", d.told, [])
    check("no iGate: no power cycle", ran, [])
    check("no iGate: no TNC reset", [k for k, _ in d.seq[seq:]], ["air", "air"])
    check("no iGate: a line that says it is usual here", any("usual here" in x for x in d.lines), True)


def good_news():
    d = fresh()
    d._restart_seen(now=T)
    d.told.clear()
    d.beacon_watch = T
    d._own_seen(f"{me}>APZ750,WIDE1-1,qAR,K7BCX-10:=hello", now=T + 180)
    check("carried after a restart: one notice, priority 2", d.told,
          [("alerts", "TM-D750 beacon carried by K7BCX-10, 11:42", "First beacon carried since the 11:39 restart.", 2)])
    check("the Kuma beacon push stays", d.pushed[-1], ("beacon", "beacon carried by K7BCX-10"))
    d.beacon_watch = T
    d._own_seen(f"{me}>APZ750,WIDE1-1,qAR,K7BCX-10:=hello", now=T + 1800)
    check("once a restart", (len(d.told), len(d.pushed)), (1, 2))
    d = fresh()
    d.beacon_watch = T
    d._own_seen(f"{me}>APZ750,WIDE1-1,qAR,K7BCX-10:=hello", now=T)
    check("carried with no restart: the push, no notice", (d.told, len(d.pushed)), ([], 1))


def no_transmit_claim():
    src = open(os.path.join(TOP, "d750-aprs.py"), encoding="utf-8").read()
    for words in ("is not transmitting", "power cycled by the station computer", "Power cycle the radio", "Power cycle it by hand",
                  "sending again", "_not_sending"):
        check(f"gone from d750-aprs: {words}", words in src, False)
    check("nothing calls the power cycle yet", src.count("power_cycle_after_transmit_check("), 1)
    ran.clear()
    d = fresh()
    check("the kept power cycle needs a command", (d.power_cycle_after_transmit_check("a test"), ran), (False, []))
    d.conf["power_cycle_cmd"] = "d750-power cycle 10"
    check("it runs the command once", (d.power_cycle_after_transmit_check("a test"), ran), (True, [("d750-power", "cycle", "10")]))
    check("and keeps the time", json.load(open(aprs.STATE)).get("last_power_cycle", 0) > 0, True)
    check("not twice in 30 minutes", (d.power_cycle_after_transmit_check("a test"), len(ran)), (False, 1))
    d.last_cycle = 0
    d._keyed = lambda: True
    check("never while xara is keyed", (d.power_cycle_after_transmit_check("a test"), len(ran)), (False, 1))
    check("and it sends no notice itself", d.told, [])


def quiet_notices():
    # notify_restarts = unusual: a restart on the usual cycle is counted, not sent.
    d = fresh(notify_restarts="unusual", notify_good_news="off")
    d._restart_seen(now=T)
    check("first restart seen: no gap to judge, nothing sent", d.told, [])
    d._restart_seen(now=T + 184 * 60)
    check("on the 184-minute cycle: nothing sent", d.told, [])
    d._restart_seen(now=T + 184 * 60 + 120 * 60)
    check("off the cycle: one notice, priority 4", [(x[1], x[3]) for x in d.told], [("TM-D750 restarted, 16:43", 4)])
    check("and it says why", "Off the usual 184-minute cycle." in d.told[-1][2], True)
    d.told.clear()
    d._heard_air(now=T + 184 * 60 + 125 * 60)
    check("good news off: hearing again not sent", d.told, [])
    d.beacon_watch = T
    d._own_seen(f"{me}>APZ750,WIDE1-1,qAR,K7BCX-10:=hello", now=T + 184 * 60 + 126 * 60)
    check("good news off: beacon carried not sent", d.told, [])
    check("the Kuma push still goes", d.pushed[-1], ("beacon", "beacon carried by K7BCX-10"))
    tallies = d.state["tallies"]
    check("tallies kept", (tallies["restarts"], tallies["restarts_unusual"], tallies["heard"], tallies["carried"]), (3, 1, 1, 1))
    # More than restart_limit in a day is unusual even on the cycle.
    d = fresh(notify_restarts="unusual", restart_limit="2")
    d._restart_seen(now=T)
    d._restart_seen(now=T + 184 * 60)
    d._restart_seen(now=T + 2 * 184 * 60)
    check("past the daily limit: sent", [x[3] for x in d.told], [4])
    check("and says so", "More than 2 today." in d.told[-1][2], True)
    # notify_restarts = off sends none, and the deaf warning still goes.
    d = fresh(notify_restarts="off", deaf_minutes="180")
    d._restart_seen(now=T)
    d._restart_seen(now=T + 300 * 60)
    check("restarts off: none sent", d.told, [])
    check("deaf timer at 180 minutes", [x for x in d.later if x[1] == "_deaf_check"][-1][0], 10800)
    d._deaf_check(T + 300 * 60, now=T + 480 * 60)
    check("deaf warning still sent", [x[3] for x in d.told], [4])
    # The daily note.
    d = fresh(daily_note="07:00")
    check("daily note delay is within a day", 0 < d._daily_note_delay(now=T) <= 86400, True)
    check("no daily note when off", fresh()._daily_note_delay(now=T), None)
    check("a bad time is off", fresh(daily_note="25:99")._daily_note_delay(now=T), None)
    d._restart_seen(now=T)
    d._heard_air(now=T + 600)
    d.told.clear()
    d._daily_note(now=T + 3600)
    check("daily note: one notice, priority 2", (len(d.told), d.told[0][3]), (1, 2))
    check("daily note counts", "1 restarts, 0 off pattern." in d.told[0][2] and "Heard again after 1." in d.told[0][2], True)
    check("tallies start again", d.state["tallies"], {})
    check("and the next note is scheduled", d.later[-1][1], "_daily_note")


for g in (restart_count, reset_first, hearing, deaf, igate_miss, good_news, no_transmit_claim, quiet_notices):
    group(g)
tmpdir.cleanup()
aprs._quietly = real

# The status message: on the air and straight to APRS-IS, so aprs.fi shows it; nothing when none is set.
with tempfile.TemporaryDirectory() as tmp:
    aprs.STATE = os.path.join(tmp, "state.json")
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me, transmit="on", status="Fill-in digipeater and RX iGate"))
    d.say = d.raw = lambda *a: None
    air = []
    d.send_frame = lambda info, path=None, why="": air.append(info) or True
    class W:
        def __init__(self): self.lines = []
        def write(self, b): self.lines.append(b.decode().strip())
    d.is_writer = W()
    check("status goes out", d.announce(), True)
    check("status on the air", air, [">Fill-in digipeater and RX iGate"])
    check("status to APRS-IS", d.is_writer.lines, [f"{me}>APZ750,TCPIP*:>Fill-in digipeater and RX iGate"])
    check("status time kept", json.load(open(aprs.STATE)).get("last_status", 0) > 0, True)
    d.conf["status"] = ""
    check("no status set, nothing sent", d.announce(), False)

# The radio switched off: no TNC port and nothing on USB is a normal state, not a fault.
with tempfile.TemporaryDirectory() as tmp:
    aprs.STATE = os.path.join(tmp, "state.json")
    d = aprs.Daemon(dict(aprs.DEFAULTS, call=me))
    real_usb = aprs.radio_on_usb
    aprs.radio_on_usb = lambda vendor="2166": False
    check("radio off when it is gone from USB", (d.radio_off(), d.radio_off_since is not None), (True, True))
    aprs.radio_on_usb = lambda vendor="2166": True
    check("not off while it shows on USB", d.radio_off(), False)
    d.serial = object()
    aprs.radio_on_usb = lambda vendor="2166": False
    check("not off while the TNC port is open", d.radio_off(), False)
    aprs.radio_on_usb = real_usb
check("a restart is a quick return", aprs.RESTART_GAP, 180)

# The settings file holds the home position: set_conf keeps it owner only and keeps the other lines.
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "aprs.conf")
    open(path, "w").write("# note\ncall = N0CALL-2\ncomment = old\n")
    os.chmod(path, 0o644)
    aprs.set_conf("comment", "new text", path)
    check("set_conf keeps the file owner only", oct(os.stat(path).st_mode & 0o777), "0o600")
    check("set_conf changes one line", open(path).read(), "# note\ncall = N0CALL-2\ncomment = new text\n")

# ---------------------------------------------------------------- the station's own messages and acks
# Every guard below has a check that fails when the guard is taken out. Times come from a stand-in clock,
# never the wall clock, so nothing waits. Each daemon has a folder of its own for its state, outbox, lock,
# settings and logs; nothing opens a port, and a recorder stands in for the air and for APRS-IS.
import asyncio

ME ="W7TST-2"
BASE = "W7TST"
NOW = datetime(2026, 12, 1, 18, 0).timestamp()


class Clock:
    def __init__(self, wall=NOW):
        self.wall, self.m = wall, 5000.0

    def time(self):
        return self.wall

    def mono(self):
        return self.m

    def tick(self, s, wall=True):
        self.m += s
        if wall:
            self.wall += s


class ISWriter:
    def __init__(self):
        self.lines = []

    def write(self, b):
        self.lines.append(b.decode("latin-1").strip())


folders = []


def mk(folder=None, started_ago=120, state=None, **conf):
    """A daemon with recorders for the air, APRS-IS, notices and both logs, in a folder of its own."""
    if folder is None:
        folder = tempfile.mkdtemp(prefix="d750-aprs-test-")
        folders.append(folder)
    aprs.STATE = os.path.join(folder, "aprs.json")
    aprs.MESSAGES = os.path.join(folder, "messages.jsonl")
    aprs.CONF = os.path.join(folder, "aprs.conf")
    aprs.LOGDIR = folder
    for path in (aprs.STATE, aprs.MESSAGES, aprs.CONF, aprs.LOGDIR):
        assert os.path.realpath(path).startswith(os.path.realpath(folder)), path
    if state is not None:
        json.dump(state, open(aprs.STATE, "w"))
    c = Clock()
    d = aprs.Daemon(dict(aprs.DEFAULTS, **dict(dict(call=ME, transmit="on", notify="on"), **conf)))
    d.folder, d.c = folder, c
    d.clock, d.mono = c.time, c.mono
    d.started_mono = c.m - started_ago
    d.tnc_down_since = None
    d.lines, d.raws, d.told, d.air = [], [], [], []
    d.say = d.lines.append
    d.raw = d.raws.append
    d.notify = lambda topic, title, msg, prio=3: d.told.append((topic, title, msg, prio))
    d.send_frame = lambda info, path=None, why="": d.air.append(info) or True
    d.serial = FakeSerial()
    d.is_writer = None
    queue = d.send_message
    d.send_message = lambda to, text: (lambda r: Ids(r) if isinstance(r, list) else r)(queue(to, text))
    return d


class Ids(list):
    """Message numbers, as send_message gives them; startswith is False, so a refusal check fails cleanly."""

    def startswith(self, *a):
        return False


def msg(src, to, text, num=None):
    return aprs.parse(src, "APRS", f":{to:<9}:{text}" + (f"{{{num}" if num else ""))


def events(d):
    return [json.loads(x) for x in open(aprs.MESSAGES)] if os.path.exists(aprs.MESSAGES) else []


def exact_address_ack():
    d = mk()
    d._for_us(msg("W7XYZ", BASE, "to the bare call", 5))
    check("no ack for a message to the bare call", d.air, [])
    check("its line says it is not answered", d.lines[-1].endswith(f"to {BASE}, not answered by this station"), True)
    check("its event has to and noack", (events(d)[-1]["to"], events(d)[-1].get("noack")), (BASE, True))
    d._for_us(msg("W7XYZ", ME, "to this call", 6))
    check("an ack for a message to this exact call", d.air, [":W7XYZ    :ack6"])
    check("its event has to and no noack", (events(d)[-1]["to"], "noack" in events(d)[-1]), (ME, False))
    d.on_frame(aprs.ax25_encode("W7XYZ", "APRS", [], f":{BASE + '-7':<9}:to my other radio{{8"))
    check("another SSID heard: no ack", d.air, [":W7XYZ    :ack6"])
    check("another SSID heard: kept with noack", (events(d)[-1]["to"], events(d)[-1].get("noack"), events(d)[-1]["via"]),
          (BASE + "-7", True, "rf"))
    check("another SSID heard: no notice", [t for t in d.told if "to my other radio" in t[2]], [])


def valid_sender():
    d = mk()
    for src in ("N0CALL", ME, BASE, "W7XYZ-0", "NOTACALLSIGN", "BLN1AB"):
        d._for_us(msg(src, ME, f"from {src}", 7))
    check("no ack to a sender that is not a valid call, or is this station", d.air, [])
    check("each said in the raw log", len([r for r in d.raws if r.startswith("Not acknowledged, not a sender")]), 6)


def ack_caps():
    d = mk()
    for n in range(aprs.ACK_PER_SENDER + 3):
        d._for_us(msg("W7AAA", ME, f"note {n}", n + 1))
    check("at most 10 acks an hour to one sender", len(d.air), aprs.ACK_PER_SENDER)
    check("past the cap: a raw-log line each", len([r for r in d.raws if "hourly acknowledgement cap" in r]), 3)
    d.c.tick(aprs.HOUR + 1)
    d._for_us(msg("W7AAA", ME, "an hour later", 99))
    check("an hour later the sender gets one again", len(d.air), aprs.ACK_PER_SENDER + 1)
    d = mk()
    for s in range(15):
        for n in range(aprs.ACK_PER_SENDER):
            d._for_us(msg(f"W7A{s:02d}", ME, f"note {n}", n + 1))
    check("at most 120 acks an hour in all", len(d.air), aprs.ACK_ALL)


def internet_only_ack():
    d = mk()
    d._from_is(f"K7ABC>APRS,TCPIP*,qAC,T2TEST::{ME:<9}:from the web{{9")
    check("an internet message with the link down: no ack on the air", d.air, [])
    check("and the raw log says why", any("came by APRS-IS and the link is down" in r for r in d.raws), True)
    d.is_writer = ISWriter()
    d._from_is(f"K7ABC>APRS,TCPIP*,qAC,T2TEST::{ME:<9}:again{{10")
    check("with the link up: the ack by APRS-IS only", (d.air, d.is_writer.lines), ([], [f"{ME}>APZ750,TCPIP*::K7ABC    :ack10"]))
    d.transmit = False
    d._from_is(f"K7ABC>APRS,TCPIP*,qAC,T2TEST::{ME:<9}:once more{{11")
    check("transmit off stops internet acks too", len(d.is_writer.lines), 1)


def auto_ack_off():
    d = mk(auto_ack="off")
    d._for_us(msg("W7XYZ", ME, "hello", 12))
    check("auto_ack off: no ack", d.air, [])
    check("auto_ack off: said in the log", d.lines[-1], "Not acknowledged, auto_ack is off: 12 from W7XYZ")
    check("an unknown word means off", mk(auto_ack="onn").auto_ack, False)
    check("on is on", mk().auto_ack, True)


def ack_must_match():
    d = mk()
    ids = d.send_message("W7XYZ", "hello")
    d._for_us(msg("K7ABC", ME, f"ack{ids[0]}"))
    check("an ack from another station leaves the message waiting", ids[0] in d.outbox, True)
    check("and says so", d.raws[-1], f"ack from K7ABC for {ids[0]} does not match, ignored")
    d._for_us(msg("W7XYZ-9", ME, f"ack{ids[0]}"))
    check("an ack from another SSID of the station leaves it waiting", ids[0] in d.outbox, True)
    d._for_us(msg("W7XYZ", BASE, f"ack{ids[0]}"))
    check("an ack to the bare call leaves it waiting", ids[0] in d.outbox, True)
    d._for_us(msg("K7ABC", ME, f"rej{ids[0]}"))
    check("a rej from another station leaves it waiting", ids[0] in d.outbox, True)
    d._for_us(msg("W7XYZ", ME, f"ack{ids[0]}"))
    check("the matching ack closes it", d.outbox, {})
    check("and it is gone from the file", json.load(open(d.outbox_path))["entries"], {})


def transmit_off_refused():
    d = mk(transmit="off")
    check("send with transmit off is refused", d.send_message("W7XYZ", "hello"), "Not queued: transmit is off.")
    check("nothing queued for later", (d.outbox, events(d), d.state.get("msgno", 0)), ({}, [], 0))
    check("nothing goes out when it comes on", (setattr(d, "transmit", True), d._outbox_pass(), d.air)[2], [])


class Reader:
    def __init__(self, line):
        self.line = line

    async def readline(self):
        return self.line.encode()


class Writer:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b

    async def drain(self):
        pass

    def close(self):
        pass


def control(d, line):
    w = Writer()
    asyncio.run(d._control(Reader(line + "\n"), w))
    return w.out.decode().strip()


def switches_saved():
    d = mk()
    open(aprs.CONF, "w").write("call = W7TST-2\ntransmit = on\nauto_ack = on\n")
    check("the socket's transmit off answers", control(d, "transmit off"), "Transmitting is off.")
    check("and is saved in aprs.conf", (d.transmit, aprs.load_conf(aprs.CONF)["transmit"]), (False, "off"))
    check("the socket's auto_ack off answers", control(d, "auto_ack off"), "Auto ack is off.")
    check("and is saved", (d.auto_ack, aprs.load_conf(aprs.CONF)["auto_ack"]), (False, "off"))
    control(d, "transmit on")
    check("transmit on is saved too", aprs.load_conf(aprs.CONF)["transmit"], "on")
    status = control(d, "status")
    check("status still says transmitting on, for aprschat", "transmitting on" in status, True)
    check("status ends with the auto ack, after the digipeater", status.endswith("Digipeater off. Auto ack off."), True)


def first_minute():
    d = mk(started_ago=10)
    d.send_message("W7XYZ", "hello")
    d._outbox_pass()
    d._for_us(msg("K7ABC", ME, "hi", 3))
    check("nothing of its own in the first 60 seconds", d.air, [])
    d.c.tick(51)
    d._outbox_pass()
    check("after the first minute it goes", [a.startswith(":W7XYZ    :hello{") for a in d.air], [True])


def clock_plausible():
    d = mk(state={"msgno": 4, "last_beacon": NOW + 1000})
    d.send_message("W7XYZ", "hello")
    d._outbox_pass()
    d._outbox_pass()
    check("a clock earlier than the saved state: nothing goes", d.air, [])
    check("and it says why once", len([x for x in d.lines if "clock reads earlier" in x]), 1)
    d._for_us(msg("K7ABC", ME, "hi", 3))
    check("no ack either", d.air, [])
    d.c.tick(1001)
    d.outbox[next(iter(d.outbox))]["queued"] = d.c.wall      # still fresh, so expiry is not what stops it
    d._outbox_pass()
    check("once the clock is past it, it goes", len(d.air), 1)


def expiry():
    d = mk(transmit="on")
    d.send_message("W7XYZ", "hello")
    d.transmit = False
    d.c.tick(aprs.EXPIRE + 1)
    d._outbox_pass()
    check("expired after 30 minutes, transmit off or on", d.outbox, {})
    check("logged as expired", events(d)[-1]["state"], "expired")
    check("and a notice at priority 3", d.told[-1][1:], ("APRS message to W7XYZ expired, not sent", "hello", 3))
    d = mk()
    d.send_message("W7XYZ", "from the future")
    next(iter(d.outbox.values()))["queued"] = d.c.wall + 600
    d._outbox_pass()
    check("an entry queued in the future is expired", (d.outbox, d.air), ({}, []))


def parts_together():
    d = mk()
    ids = d.send_message("W7XYZ", "word " * 20)
    check("a long message is two parts of one group", (len(ids), {m["group"] for m in d.outbox.values()}), (2, {ids[0]}))
    d.outbox[ids[1]]["queued"] -= aprs.EXPIRE + 1
    d._outbox_pass()
    check("when one part expires, the other goes with it", d.outbox, {})
    check("one notice for the message", len([t for t in d.told if "expired" in t[1]]), 1)
    d = mk()
    ids = d.send_message("W7XYZ", "word " * 20)
    for k in ids:
        d.outbox[k].update(path="is", is_tries=aprs.IS_TRIES if k == ids[0] else 0, last_rf=0.0)
    d.is_writer = ISWriter()
    d._outbox_pass()
    check("when one part fails, the other fails with it", (d.outbox, d.is_writer.lines), ({}, []))
    check("both logged failed", [e["state"] for e in events(d)[-2:]], ["failed", "failed"])


def message_cap():
    d = mk()
    for n in range(aprs.MSG_CAP):
        d.send_message("W7XYZ", f"note {n}")
    held = d.send_message("W7XYZ", "one too many")
    check("the 61st in an hour is refused", held,
          f"Not queued: 60 messages in the last hour, the limit. The next can go at {datetime.fromtimestamp(NOW + aprs.HOUR):%H:%M}.")
    check("nothing of it queued", len(d.outbox), aprs.MSG_CAP)
    d.c.tick(2 * aprs.HOUR, wall=False)
    d.c.wall -= 7200                  # the wall clock steps back: its times are in the future, and still count
    check("a clock stepped back does not reopen the cap", d.send_message("W7XYZ", "x").startswith("Not queued: 60"), True)
    d = mk()
    for n in range(aprs.MSG_CAP):
        d.send_message("W7XYZ", f"note {n}")
    d.outbox.clear()
    d.c.wall += 2 * aprs.HOUR         # the wall clock steps forward; the running process knows better
    check("the monotonic count holds the cap", d.send_message("W7XYZ", "x").startswith("Not queued: 60"), True)
    d = mk()
    for n in range(aprs.MSG_CAP - 1):
        d.send_message("W7XYZ", f"note {n}")
    check("a two-part message with one place left is refused whole",
          (d.send_message("W7XYZ", "word " * 20).startswith("Not queued: 60"), len(d.outbox)), (True, aprs.MSG_CAP - 1))


def bad_outbox():
    folder = tempfile.mkdtemp(prefix="d750-aprs-test-")
    folders.append(folder)
    d = mk(folder)
    open(d.outbox_path, "w").write("{not json")
    d._load_outbox()
    bad = [f for f in os.listdir(folder) if f.endswith(".bad")]
    check("an outbox file that does not parse is kept as .bad", len(bad), 1)
    check("with what it held", open(os.path.join(folder, bad[0])).read(), "{not json")
    check("the list starts empty", d.outbox, {})
    check("the cap counts as full", d.send_message("W7XYZ", "hello").startswith("Not queued: 60"), True)
    check("one notice", len([t for t in d.told if "unreadable" in t[1]]), 1)
    d2 = mk(folder)
    d2._load_outbox()
    check("a restart keeps the cap full", d2.send_message("W7XYZ", "hello").startswith("Not queued: 60"), True)
    open(d2.outbox_path, "w").write('{"version": 2, "entries": {}, "cap": []}')
    d2._load_outbox()
    check("another version is kept aside too, never deleted", len([f for f in os.listdir(folder) if f.endswith(".bad")]), 2)
    d2.c.tick(aprs.HOUR + 1)
    check("an hour later it queues", isinstance(d2.send_message("W7XYZ", "hello"), list), True)


def second_daemon():
    folder = tempfile.mkdtemp(prefix="d750-aprs-test-")
    folders.append(folder)
    d1 = mk(folder)
    check("the first daemon takes the lock", d1.take_lock(), True)
    d2 = mk(folder)
    opened = []

    def past_the_lock():
        opened.append("outbox")
        raise RuntimeError("went past the lock")

    d2._load_outbox = past_the_lock            # the first step after the lock; nothing is opened before it
    try:
        asyncio.run(d2.run())
        stopped = None
    except SystemExit as e:
        stopped = e.code
    except RuntimeError as e:
        stopped = str(e)
    check("a second daemon stops with exit 1", stopped, 1)
    check("and says why", d2.lines, [aprs.LOCKED_WORDS])
    check("having read nothing and opened no socket or port", opened, [])
    os.close(d1.lock_fd)


def save_before_send():
    d = mk(state={"msgno": 500})
    seen = []

    def air(info, path=None, why=""):
        entry = json.load(open(d.outbox_path))["entries"]
        seen.append((json.load(open(aprs.STATE))["msgno"], {k: m["tries"] for k, m in entry.items()}))
        return True

    d.send_frame = air
    ids = d.send_message("W7XYZ", "hello")
    d._outbox_pass()
    check("the number and the try are saved before the frame goes", seen, [(int(ids[0]), {ids[0]: 1})])
    d.state["msgno"] = 0
    check("a new number is past every number waiting", d.send_message("W7XYZ", "next")[0], str(int(ids[0]) + 1))


def tnc_rule():
    d = mk()
    d.is_writer = ISWriter()
    d.serial = None
    d.send_message("W7XYZ", "hello")
    d._outbox_pass()
    d.c.tick(30)
    d._outbox_pass()
    check("the TNC down under a minute: the message waits for the radio",
          (next(iter(d.outbox.values()))["path"], d.is_writer.lines), ("rf", []))
    d.serial = FakeSerial()
    d._outbox_pass()
    check("a short drop does not move it", (next(iter(d.outbox.values()))["path"], len(d.air)), ("rf", 1))
    d = mk()
    d.is_writer = ISWriter()
    d.serial = None
    ids = d.send_message("W7XYZ", "hello")
    d._outbox_pass()
    d.c.tick(aprs.TNC_DOWN)
    d._outbox_pass()
    check("down a minute: it goes by APRS-IS", d.is_writer.lines, [f"{ME}>APZ750,TCPIP*::W7XYZ    :hello{{{ids[0]}"])
    check("the sent event says try 1 of 3 by internet",
          {k: events(d)[-1][k] for k in ("state", "tries", "of", "via")}, {"state": "sent", "tries": 1, "of": 3, "via": "is"})
    d.serial = FakeSerial()
    d.c.tick(aprs.IS_GAP)
    d._outbox_pass()
    check("never back to the radio", (d.air, len(d.is_writer.lines)), ([], 2))
    d.c.tick(aprs.IS_GAP)
    d._outbox_pass()
    d.c.tick(aprs.IS_GAP)
    d._outbox_pass()
    check("three internet tries, then it fails", (len(d.is_writer.lines), d.outbox, events(d)[-1]["state"]), (3, {}, "failed"))
    d = mk()
    d.is_writer = ISWriter()
    ids = d.send_message("W7XYZ", "hello")
    for wait in (0,) + aprs.RF_WAITS:
        d.c.tick(wait)
        d._outbox_pass()
    check("five radio tries at 0, 30, 90, 210 and 450 seconds, then APRS-IS", (len(d.air), len(d.is_writer.lines)), (5, 1))
    check("the radio's sent events say of 5", [(e["tries"], e["of"], e["via"]) for e in events(d) if e.get("state") == "sent"][:2],
          [(1, 5, "rf"), (2, 5, "rf")])


def rf_then_is_gap():
    d = mk()
    d.is_writer = ISWriter()
    ids = d.send_message("W7XYZ", "hello")
    d.outbox[ids[0]].update(path="is", last_rf=d.c.wall - 10)
    d._outbox_pass()
    check("no internet try within 30 seconds of a radio try", d.is_writer.lines, [])
    d.c.tick(21)
    d._outbox_pass()
    check("after 30 seconds it goes", len(d.is_writer.lines), 1)


def destinations():
    check("call signs", [aprs.valid_call(x) for x in ("w7xyz", "W7XYZ-15", "W7XYZ-", "W7XYZ-0", "W7XYZ-16", "W7XYZ-²",
                                                    "W7XÝZ", "N0CALL", "N0CALL-7", "BLN1", "NWS7AB", "ABC", "123",
                                                    "W7XYZ-07", "AB", "W7XYZAB", None, "w7xız")],
          ["W7XYZ", "W7XYZ-15", None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None])
    d = mk()
    for to in (ME, BASE, "w7tst-2", "BLN1", "W7XYZ-²", "not a call"):
        check(f"send to {to!r} refused", d.send_message(to, "hi"), "Not queued: that is not a call sign this station sends to.")
    check("another of this station's SSIDs is allowed", isinstance(d.send_message(BASE + "-7", "hi"), list), True)
    check("another station's bare call is allowed", isinstance(d.send_message("W7XYZ", "hi"), list), True)


def raw_log_clean():
    d = mk()
    d.raw = aprs.Daemon.raw.__get__(d)
    d.on_frame(aprs.ax25_encode("W7XYZ", "APRS", [], ">hi\n12:00:00 RX FAKE1>APRS:>forged\rx\x85y"))
    files = [f for f in os.listdir(d.folder) if f.endswith(".raw")]
    text = open(os.path.join(d.folder, files[0]), encoding="utf-8").read()
    check("a packet with line breaks is one line in the raw log", text.count("\n"), 1)
    check("its control characters are spaces", " 12:00:00 RX FAKE1" in text and "\r" not in text and "\x85" not in text, True)


def state_command():
    d = mk()
    d.send_message("W7XYZ", "hello")
    before = (dict(d.outbox), d.transmit, list(d.air))
    s = json.loads(control(d, "state"))
    check("state is one JSON line with capability 1",
          (s["capability"], s["transmit"], s["auto_ack"], s["waiting"], s["sent_last_hour"], s["cap"], s["starting"], s["clock_ok"]),
          (1, True, True, 1, 1, 60, False, True))
    check("state changes nothing and sends nothing", (dict(d.outbox), d.transmit, list(d.air)), before)


def pushes_and_seen():
    d = mk()
    for n in range(aprs.PUSH_CAP + 5):
        d._for_us(msg(f"W7B{n:02d}", BASE, f"flood {n}"))
    check("at most 20 message notices an hour", len(d.told), aprs.PUSH_CAP)
    d._for_us(msg("W7XYZ", BASE, "same"))
    d.c.tick(aprs.SEEN_KEEP + 1)
    d._for_us(msg("W7XYZ", BASE, "other"))
    check("old seen messages are dropped", (("W7XYZ", BASE, None, "same") in d.seen_msgs, len(d.seen_msgs)), (False, 1))


# ---------------------------------------------------------------- the rulings after the safety review
import contextlib
import io
import socket
import threading


def failing(*a, **k):
    raise PermissionError("aprs.conf is read-only in this test")


def cli_off_first():
    """Ruling 1: transmit off and auto_ack off tell the engine first, then save; a failed save is said."""
    real_control, real_set = aprs.control, aprs.set_conf
    for key in ("transmit", "auto_ack"):
        order = []
        aprs.control = lambda line: order.append(("told", line)) or 0
        aprs.set_conf = lambda *a, **k: (order.append(("saved", a[0])), failing())
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = aprs.main([key, "off"])
        except Exception as e:
            code = f"raised {type(e).__name__}"
        check(f"command line {key} off: the engine is told first", order, [("told", f"{key} off"), ("saved", key)])
        check(f"command line {key} off: a failed save exits 1 and says so", (code, "A restart would read the old value." in out.getvalue()),
              (1, True))
        order.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            code = aprs.main([key, "on"])
        check(f"command line {key} on: a failed save leaves the engine untold", (code, [o for o in order if o[0] == "told"]), (1, []))
    aprs.control, aprs.set_conf = real_control, real_set


def is_copies_held():
    """Ruling 2: transmit off holds back the status message's APRS-IS copy and the beacon's APRS-IS fallback."""
    d = mk(transmit="off", status="Fill-in digipeater", lat="45.5", lon="-122.7")
    d.send_frame = aprs.Daemon.send_frame.__get__(d)
    d.is_writer = ISWriter()
    check("announce with transmit off: nothing", (d.announce("by hand"), d.is_writer.lines), (False, []))
    check("the socket's announce says so", control(d, "announce"), "No status sent: set status in aprs.conf, and transmit must be on.")
    d.conf["aprsis_beacon"] = "fallback"
    d.beacon_watch = 7.0
    d._beacon_check(7.0)
    check("the beacon's APRS-IS fallback with transmit off: nothing", d.is_writer.lines, [])


def own_transmit_checks():
    """Ruling 3: the APRS-IS try, and the radio try, check transmit themselves."""
    d = mk()
    ids = d.send_message("W7XYZ", "hello")
    d.transmit = False                         # straight in memory: only the try's own check can stop it
    d.serial = None
    d.is_writer = ISWriter()
    m = d.outbox[ids[0]]
    m["path"] = "is"
    d._try_is(ids[0], m, d.c.wall)
    check("the APRS-IS try with transmit off sends nothing", (d.is_writer.lines, m["is_tries"]), ([], 0))
    m["path"] = "rf"
    d._try_rf(ids[0], m, d.c.wall, d.c.m)
    check("the radio try with transmit off sends nothing", (d.air, m["tries"]), ([], 0))
    d._outbox_pass()
    check("and the pass sends nothing either", (d.air, d.is_writer.lines), ([], []))


def save_fail_not_queued():
    """Ruling 4: a send whose save fails is not queued; the command line's send never hangs."""
    for which in ("_save_outbox", "_save_state"):
        d = mk()
        real = getattr(d, which)
        calls = []

        def once(*a, real=real, calls=calls):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("disk full in this test")
            return real(*a)

        setattr(d, which, once)
        reply = control(d, "send W7XYZ hello")
        word = "outbox" if which == "_save_outbox" else "state"
        check(f"a failed {word} save: the reply says not queued", reply, f"Not queued: the {word} file could not be saved.")
        check(f"a failed {word} save: nothing waits", (d.outbox, d.cap_times), ({}, []))
        d._outbox_pass()
        check(f"a failed {word} save: nothing goes on the next pass", d.air, [])
    folder = tempfile.mkdtemp(prefix="d750-aprs-test-")
    folders.append(folder)
    path = os.path.join(folder, "silent.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(1)
    threading.Thread(target=lambda: (srv.accept(), time.sleep(30)), daemon=True).start()
    real_sock, real_wait = aprs.SOCK, aprs.CONTROL_TIMEOUT
    aprs.SOCK, aprs.CONTROL_TIMEOUT = path, 0.5
    result, out = [], io.StringIO()

    def ask():
        with contextlib.redirect_stdout(out):
            result.append(aprs.control("send W7XYZ hello"))

    real_stdout = sys.stdout
    t = threading.Thread(target=ask, daemon=True)
    t.start()
    t.join(5)
    sys.stdout = real_stdout                   # put back even when the thread is still stuck in its redirect
    aprs.SOCK, aprs.CONTROL_TIMEOUT = real_sock, real_wait
    check("the command line's send gives up on a silent daemon", (result, "No answer from the d750-aprs daemon" in out.getvalue()),
          ([1], True))


def timers_go_on():
    """Ruling 5: an error in a pass is caught, logged once, one notice, and the loop goes on."""
    d = mk()
    beats, passes, sleeps = [], [], []
    d._beat_pass = lambda beat: beats.append(1)

    def broken():
        passes.append(1)
        raise RuntimeError("a pass that fails")

    d._outbox_pass = broken

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise asyncio.CancelledError()

    d._sleep = sleep
    try:
        asyncio.run(d._timers())
    except asyncio.CancelledError:
        pass
    check("the timer loop goes on after an error", (len(beats), len(passes)), (3, 3))
    check("logged once", len([x for x in d.lines if "timer pass failed" in x]), 1)
    check("one notice", len([t for t in d.told if "timer pass failed" in t[1]]), 1)


def transmit_off_expires():
    """Ruling 6: turning transmit off expires every waiting message; the reply says how many."""
    d = mk()
    d.send_message("W7XYZ", "one")
    d.send_message("K7ABC", "word " * 20)
    check("transmit off expires them, and says how many", control(d, "transmit off"), "Transmitting is off. 2 waiting messages expired.")
    check("nothing waits", d.outbox, {})
    check("each part logged expired", [e["state"] for e in events(d)].count("expired"), 3)
    control(d, "transmit on")
    d.c.tick(1200)
    d._outbox_pass()
    check("nothing goes when transmit comes back on", d.air, [])
    d = mk()
    d.send_message("W7XYZ", "one")
    d.transmit = False                         # however it went off, as when the daemon starts with it off
    d._outbox_pass()
    check("the pass expires everything while transmit is off", d.outbox, {})


def outbox_entries_checked():
    """Ruling 7: each entry in the outbox file is checked as a send is; one that fails never goes."""
    folder = tempfile.mkdtemp(prefix="d750-aprs-test-")
    folders.append(folder)
    d = mk(folder)

    def entry(to, text, num):
        return {"to": to, "text": text, "group": num, "part": 1, "parts": 1, "tries": 0, "path": "rf", "is_tries": 0,
                "next": NOW - 10, "queued": NOW - 10, "last_rf": 0.0}

    entries = {"1": entry("BLN1", "to a bulletin", "1"), "2": entry("W7XYZ", "two\nlines", "2"),
               "3": entry("W7XYZ", "a|b", "3"), "4": entry(ME, "to myself", "4"), "5": entry("W7XYZ", "fine", "5")}
    json.dump({"version": 1, "entries": entries, "cap": [], "cap_full_until": 0.0}, open(d.outbox_path, "w"))
    d._load_outbox()
    check("only the entry a send would make is kept", sorted(d.outbox), ["5"])
    check("the others are logged expired", sorted(e["id"] for e in events(d) if e["state"] == "expired"), ["1", "2", "3", "4"])
    check("and said", len([x for x in d.lines if "not a message this station sends" in x]), 4)
    d.is_writer = ISWriter()
    d._outbox_pass()
    check("only the good one goes", [a.split("{")[0] for a in d.air], [":W7XYZ    :fine"])


def socket_off_save_fails():
    """Ruling 8: transmit off through the socket is off at once, even when the save fails."""
    real_set = aprs.set_conf
    aprs.set_conf = failing
    for key, word in (("transmit", "Transmitting"), ("auto_ack", "Auto ack")):
        d = mk()
        reply = control(d, f"{key} off")
        check(f"socket {key} off with a failed save: off at once", getattr(d, key), False)
        check(f"and the reply says the save failed", reply,
              f"{word} is off, but aprs.conf could not be saved: a restart would read the old value.")
        d = mk(**{key: "off"})
        reply = control(d, f"{key} on")
        check(f"socket {key} on with a failed save stays off", (getattr(d, key), reply), (False, f"{word} stays off: aprs.conf could not be saved."))
    aprs.set_conf = real_set


def runtime_folder():
    """A one-command SSH session has no XDG_RUNTIME_DIR. The clients then look in /run/user/UID when it is the
    user's own folder, as the daemon under systemd does, and say where they looked when nothing answers. A
    made-up folder stands in for /run/user through D750_APRS_RUN_USER; the real /run is never touched."""
    import subprocess
    folder = tempfile.mkdtemp(prefix="d750-aprs-test-run-")
    folders.append(folder)
    run, empty = os.path.join(folder, "run"), os.path.join(folder, "empty")
    mine = os.path.join(run, str(os.getuid()))
    os.makedirs(mine)
    os.makedirs(empty)
    home = os.path.join(folder, "home")
    os.makedirs(home)
    check("XDG_RUNTIME_DIR wins when set", aprs.runtime_dir({"XDG_RUNTIME_DIR": "/x", "D750_APRS_RUN_USER": run}), "/x")
    check("without it: the user's own run folder", aprs.runtime_dir({"D750_APRS_RUN_USER": run}), mine)
    check("without that folder: the cache folder, as before", aprs.runtime_dir({"D750_APRS_RUN_USER": empty}),
          os.path.expanduser("~/.cache"))
    if os.getuid() == 0:
        other = os.path.join(folder, "other")
        os.makedirs(os.path.join(other, "0"))
        os.chown(os.path.join(other, "0"), 4242, -1)
        check("a run folder that belongs to someone else is not used", aprs.runtime_dir({"D750_APRS_RUN_USER": other}),
              os.path.expanduser("~/.cache"))
    path = os.path.join(mine, "d750-aprs.sock")
    got = []
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(4)

    def serve():
        while True:
            c, _ = srv.accept()
            with c:
                got.append(c.makefile().readline().strip())
                c.sendall(b"Found in the run folder.\n")

    threading.Thread(target=serve, daemon=True).start()
    bare = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}

    def client(args, run_user):
        try:
            r = subprocess.run([sys.executable, "-I", os.path.join(TOP, "d750-aprs.py")] + args, capture_output=True,
                               text=True, timeout=30, env=dict(bare, HOME=home, D750_APRS_RUN_USER=run_user))
            return r.returncode, r.stdout
        except subprocess.TimeoutExpired:
            check(f"d750-aprs {' '.join(args)} ended by itself", False, True)
            return None, ""

    check("status with no XDG_RUNTIME_DIR finds the engine in the run folder", client(["status"], run), (0, "Found in the run folder.\n"))
    code, out = client(["transmit", "off"], run)
    check("so does transmit off", "transmit off" in got, True)
    code, out = client(["status"], empty)
    cache = os.path.join(home, ".cache", "d750-aprs.sock")
    check("with no socket anywhere: where it looked and what to check, never that it is stopped", (code, out.splitlines()),
          (1, ["Cannot reach the engine.", f"Looked at the socket: {cache}.", "Check: systemctl --user status d750-aprs"]))
    srv.close()


for g in (exact_address_ack, valid_sender, ack_caps, internet_only_ack, auto_ack_off, ack_must_match, transmit_off_refused,
          switches_saved, first_minute, clock_plausible, expiry, parts_together, message_cap, bad_outbox, second_daemon,
          save_before_send, tnc_rule, rf_then_is_gap, destinations, raw_log_clean, state_command, pushes_and_seen,
          cli_off_first, is_copies_held, own_transmit_checks, save_fail_not_queued, timers_go_on, transmit_off_expires,
          outbox_entries_checked, socket_off_save_fails, runtime_folder):
    group(g)

# ---------------------------------------------------------------- ack_bare_call: acknowledging the bare call
# Made-up calls of a valid shape that no real station holds: no call-sign series begins with Q. The station is
# Q0TST-2, its bare call Q0TST, another of its SSIDs Q0TST-7. Every check that reads a source call uses the real
# send_frame with the stand-in serial port and decodes the bytes; nothing opens a port or reaches a network.
QME, QBASE, QOTHER = "Q0TST-2", "Q0TST", "Q0TST-7"


def mkq(**conf):
    """A daemon as mk makes it, for the station Q0TST-2 with ack_bare_call on, sending through the real send_frame."""
    d = mk(**dict(dict(call=QME, ack_bare_call="on"), **conf))
    d.send_frame = aprs.Daemon.send_frame.__get__(d)
    return d


def on_air(d):
    """Every frame on the stand-in serial port, decoded: (source, destination, path, info)."""
    out = []
    for frame in aprs.KissReader().feed(b"".join(d.serial.sent)):
        dec = aprs.ax25_decode(frame)
        out.append((dec[0], dec[1], [c for c, _ in dec[2]], dec[3]) if dec else None)
    return out


def sources(d):
    return [f[0] for f in on_air(d)]


def bare_acked_from_bare_call():
    """Tests 1 and 2: a numbered message to the bare call is acked, to the sender, with its number, from the bare
    call; the raw TX line shows that source."""
    d = mkq()
    d._for_us(msg("Q1ABC", QBASE, "to the bare call", 5))
    check("bare call on: one ack to the sender with its number", [(f[1], f[3]) for f in on_air(d)], [("APZ750", ":Q1ABC    :ack5")])
    check("bare call on: the ack's source is the bare call", sources(d), [QBASE])
    check("bare call on: the raw TX line shows the source used",
          [r for r in d.raws if r.startswith("TX ")], [f"TX {QBASE}>APZ750,WIDE1-1,WIDE2-1::Q1ABC    :ack5"])
    check("bare call on: the station's own call is unchanged", d.call, QME)
    d = mkq()
    d._for_us(msg("Q2XYZ-9", QBASE, "from a handheld", 6))
    d._for_us(msg(QOTHER, QBASE, "from another of the station's radios", 7))
    check("bare call on: senders with an SSID, the station's other SSID among them, are acked",
          [(f[0], f[3]) for f in on_air(d)], [(QBASE, ":Q2XYZ-9  :ack6"), (QBASE, f":{QOTHER:<9}:ack7")])


def bare_transmit_off():
    """Test 3: transmit off, no ack, by radio or by APRS-IS."""
    d = mkq(transmit="off")
    d.is_writer = ISWriter()
    d._for_us(msg("Q1ABC", QBASE, "heard", 5))
    d._from_is(f"Q2XYZ-9>APRS,TCPIP*,qAC,T2TEST::{QBASE:<9}:by the web{{6")
    check("bare call, transmit off: nothing on the air", d.serial.sent, [])
    check("bare call, transmit off: nothing to APRS-IS", d.is_writer.lines, [])


def bare_auto_ack_off():
    """Test 4: auto_ack off, no ack, and the text log says so."""
    d = mkq(auto_ack="off")
    d._for_us(msg("Q1ABC", QBASE, "hello", 12))
    check("bare call, auto_ack off: no ack", d.serial.sent, [])
    check("bare call, auto_ack off: said in the log", "Not acknowledged, auto_ack is off: 12 from Q1ABC" in d.lines, True)


def bare_start_and_clock():
    """Test 5: nothing in the first 60 seconds, and nothing with a clock earlier than the saved state."""
    d = mkq(started_ago=10)
    d._for_us(msg("Q1ABC", QBASE, "too soon", 3))
    check("bare call: no ack in the first 60 seconds", d.serial.sent, [])
    d = mkq(state={"msgno": 4, "last_beacon": NOW + 1000})
    d._for_us(msg("Q1ABC", QBASE, "clock behind", 3))
    check("bare call: no ack with an implausible clock", d.serial.sent, [])


def bare_caps_shared():
    """Test 6: the caps of 10 a sender and 120 in all count bare-call acks with acks to the station's own call."""
    d = mkq()
    for n in range(5):
        d._for_us(msg("Q1ABC", QME, f"to the station {n}", n + 1))
        d._for_us(msg("Q1ABC", QBASE, f"to the bare call {n}", n + 21))
    check("ten acks to one sender, both addresses", len(d.serial.sent), aprs.ACK_PER_SENDER)
    d._for_us(msg("Q1ABC", QBASE, "one too many", 40))
    d._for_us(msg("Q1ABC", QME, "one too many", 41))
    check("then the sender's cap holds for both addresses", len(d.serial.sent), aprs.ACK_PER_SENDER)
    d = mkq()
    for s in range(13):
        for n in range(aprs.ACK_PER_SENDER):
            d._for_us(msg(f"Q1A{s:02d}", QBASE if n % 2 else QME, f"note {n}", n + 1))
    check("at most 120 acks an hour in all, both addresses", len(d.serial.sent), aprs.ACK_ALL)


def bare_repeat():
    """Test 7: a repeat is acked again, and logged and pushed once."""
    d = mkq()
    d._for_us(msg("Q1ABC", QBASE, "say it twice", 8))
    d._for_us(msg("Q1ABC", QBASE, "say it twice", 8))
    check("bare call: every copy is acked", [f[3] for f in on_air(d)], [":Q1ABC    :ack8", ":Q1ABC    :ack8"])
    check("bare call: one event", len([e for e in events(d) if e["dir"] == "in"]), 1)
    check("bare call: one notice", len([t for t in d.told if t[1] == "APRS from Q1ABC"]), 1)
    check("bare call: one message line", len([x for x in d.lines if x.startswith("Message from Q1ABC")]), 1)


def bare_no_number():
    """Test 8: a message to the bare call with no number is logged and pushed, not acked, with the reason."""
    d = mkq()
    d._for_us(msg("Q1ABC", QBASE, "no number here"))
    check("bare call, no number: no ack", d.serial.sent, [])
    check("bare call, no number: the line says why", d.lines[-1],
          f"Message from Q1ABC: no number here. Sent to {QBASE}, not answered by this station: no message number")
    check("bare call, no number: kept with noack", (events(d)[-1]["to"], events(d)[-1].get("noack"), "acked_as" in events(d)[-1]),
          (QBASE, True, False))
    check("bare call, no number: noticed", [t[1] for t in d.told], ["APRS from Q1ABC"])


def bare_other_ssid():
    """Test 9: a message heard to another of the station's SSIDs is kept with noack, never pushed, never acked."""
    d = mkq()
    d.on_frame(aprs.ax25_encode("Q1ABC", "APRS", [], f":{QOTHER:<9}:to my other radio{{8"))
    check("other SSID, setting on: no ack", d.serial.sent, [])
    check("other SSID, setting on: kept with noack", (events(d)[-1]["to"], events(d)[-1].get("noack")), (QOTHER, True))
    check("other SSID, setting on: no notice", d.told, [])


def bare_by_internet():
    """Test 10: a message that came by APRS-IS is acked by APRS-IS only, and not at all with the link down."""
    d = mkq()
    d._from_is(f"Q2XYZ-9>APRS,TCPIP*,qAC,T2TEST::{QBASE:<9}:link down{{9")
    check("bare call by APRS-IS, link down: no ack anywhere", d.serial.sent, [])
    check("bare call by APRS-IS, link down: the line says why", d.lines[-1].endswith(
        f"Sent to {QBASE}, not answered by this station: it came by APRS-IS and the link is down"), True)
    d.is_writer = ISWriter()
    d._from_is(f"Q2XYZ-9>APRS,TCPIP*,qAC,T2TEST::{QBASE:<9}:link up{{10")
    check("bare call by APRS-IS: the ack by APRS-IS only, from the bare call",
          (d.serial.sent, d.is_writer.lines), ([], [f"{QBASE}>APZ750,TCPIP*::Q2XYZ-9  :ack10"]))


def bare_refused_senders():
    """Test 11: no ack to N0CALL, a bulletin name, the station's own calls, or SSID 0."""
    d = mkq()
    d.is_writer = ISWriter()
    for src in ("N0CALL", "BLN1AB", QBASE, QME, "Q1ABC-0"):
        d._for_us(msg(src, QBASE, f"from {src}", 7))
    check("bare call: no ack to a refused sender", (d.serial.sent, d.is_writer.lines), ([], []))
    check("bare call: each said as not answered, with the reason",
          len([x for x in d.lines if x.endswith("not answered by this station: not a sender this station answers")]), 5)


def bare_line_and_event():
    """Test 12: the line and the event say acknowledged and acked_as when the ack went; not answered, the reason and
    noack when it did not."""
    d = mkq()
    d._for_us(msg("Q1ABC", QBASE, "hello there", 5))
    e = events(d)[-1]
    check("acked: the line", d.lines[-1], f"Message from Q1ABC: hello there. Sent to {QBASE}, acknowledged by this station")
    check("acked: the event", (e["to"], e.get("acked_as"), "noack" in e, e["id"], e["via"]), (QBASE, QBASE, False, "5", "rf"))
    for name, conf, why in (("starting", dict(started_ago=10), "the daemon is starting or the clock is not plausible"),
                            ("transmit off", dict(transmit="off"), "transmitting is off")):
        d = mkq(**conf)
        d._for_us(msg("Q1ABC", QBASE, "hello there", 5))
        e = events(d)[-1]
        check(f"not acked, {name}: the line", d.lines[-1],
              f"Message from Q1ABC: hello there. Sent to {QBASE}, not answered by this station: {why}")
        check(f"not acked, {name}: the event", (e.get("noack"), "acked_as" in e), (True, False))
    d = mkq()
    for n in range(aprs.ACK_PER_SENDER):
        d._for_us(msg("Q1ABC", QME, f"fill {n}", n + 1))
    d._for_us(msg("Q1ABC", QBASE, "past the cap", 50))
    check("not acked, cap: the line", d.lines[-1],
          f"Message from Q1ABC: past the cap. Sent to {QBASE}, not answered by this station: past the hourly acknowledgement cap")
    check("not acked, cap: the event", (events(d)[-1].get("noack"), "acked_as" in events(d)[-1]), (True, False))


class FailingSerial(FakeSerial):
    def write(self, b):
        raise OSError("the stand-in port fails this write")


class StopReader(Reader):
    """The file's Reader, which stops the APRS-IS loop at its second read, once the login line is written."""

    def __init__(self, line):
        super().__init__(line)
        self.reads = 0

    async def readline(self):
        self.reads += 1
        if self.reads > 1:
            raise asyncio.CancelledError()
        return await super().readline()


def bare_no_leak():
    """Test 13: after a bare-call ack, every other frame and line carries the station's own call."""
    d = mkq(lat="45.5", lon="-122.7", status="Test status", digi="wide", aprsis_beacon="on",
            aprsis_pass="12345")
    d._for_us(msg("Q1ABC", QBASE, "first the bare call", 5))
    check("no leak: the bare-call ack first", sources(d), [QBASE])
    n = len(d.serial.sent)
    d.is_writer = ISWriter()
    d._for_us(msg("Q1ABC", QME, "then the station", 6))
    d.beacon("test")
    d.announce("test")
    ids = d.send_message("Q2XYZ-9", "a message try")
    d._outbox_pass()
    d.on_frame(aprs.ax25_encode("Q3DEF-7", "APRS", ["WIDE1-1"], ">digipeat me"))
    after = on_air(d)[n:]
    check("no leak: ack, beacon, status, message try and the repeat", [(f[0], f[3][:4]) for f in after],
          [(QME, ":Q1A"), (QME, "=453"), (QME, ">Tes"), (QME, ":Q2X"), ("Q3DEF-7", ">dig")])
    check("no leak: every raw TX line after it carries the station's call",
          [r.split(">")[0] for r in d.raws if r.startswith("TX ")][1:], ["TX " + QME] * 4)
    d.is_writer = ISWriter()
    d._from_is(f"Q2XYZ-9>APRS,TCPIP*,qAC,T2TEST::{QBASE:<9}:by the web{{9")
    check("no leak: the bare-call ack by APRS-IS", d.is_writer.lines, [f"{QBASE}>APZ750,TCPIP*::Q2XYZ-9  :ack9"])
    d.is_writer = ISWriter()
    d._from_is(f"Q2XYZ-9>APRS,TCPIP*,qAC,T2TEST::{QME:<9}:to the station{{10")
    d.beacon("test")
    d.conf["aprsis_beacon"] = "fallback"
    d.beacon_watch = 7.0
    d._beacon_check(7.0)
    d.announce("test")
    m = d.outbox[ids[0]]
    m.update(path="is", last_rf=0.0)
    d.last_rf_mono.pop(ids[0], None)
    d._try_is(ids[0], m, d.c.wall)
    d.on_frame(aprs.ax25_encode("Q3DEF-7", "APRS", [], ">gate me"))
    lines = d.is_writer.lines
    check("no leak: ack, direct beacon, fallback, status and message try by APRS-IS",
          [x.split(">")[0] for x in lines[:5]], [QME] * 5)
    check("no leak: the kinds of APRS-IS line", [x.split(":", 1)[1][:4] for x in lines[:5]],
          [":Q2X", "=453", "=453", ">Tes", ":Q2X"])
    check("no leak: the iGate line names the station's call", lines[5:], [f"Q3DEF-7>APRS,qAR,{QME}:>gate me"])
    logins = []
    real_open_connection = asyncio.open_connection

    async def stand_in(host, port):
        w = Writer()
        logins.append(w)
        return StopReader("# aprsc test\n"), w

    asyncio.open_connection = stand_in
    try:
        asyncio.run(d._aprsis())
    except asyncio.CancelledError:
        pass
    finally:
        asyncio.open_connection = real_open_connection
    check("no leak: the login line", [w.out.decode().split(" pass ")[0] for w in logins], [f"user {QME}"])
    d = mkq()
    d.serial = FailingSerial()
    try:
        d._for_us(msg("Q1ABC", QBASE, "the write fails", 5))
    except OSError:
        pass
    check("no leak: the station's call is unchanged after a write that raises", d.call, QME)
    d.serial = FakeSerial()
    d._for_us(msg("Q1ABC", QME, "after the failure", 6))
    check("no leak: and the next ack to the station comes from the station", sources(d), [QME])


def bare_socket_off():
    """Test 14: transmit turned off through the socket stops the next bare-call ack at once, with a save failure."""
    real_set = aprs.set_conf
    aprs.set_conf = failing
    try:
        d = mkq()
        control(d, "transmit off")
        d._for_us(msg("Q1ABC", QBASE, "right after", 5))
        check("bare call: transmit off by the socket, save failed, no ack", d.serial.sent, [])
    finally:
        aprs.set_conf = real_set


def bare_own_check():
    """Test 15: the code that sends an acknowledgement checks transmit itself, by radio and by APRS-IS."""
    d = mkq()
    d.is_writer = ISWriter()
    d.transmit = False                         # straight in memory: only the sender's own check can stop it
    for via in ("rf", "is"):
        d._send_ack("Q1ABC", ":Q1ABC    :ack5", via, source=QBASE)
    check("the ack sender with transmit off sends nothing", (d.serial.sent, d.is_writer.lines), ([], []))
    d.transmit = True
    check("send_frame refuses a source that is not the station's call or its bare call",
          (d.send_frame(":Q1ABC    :ack5", source="Q9ZZZ"), d.serial.sent), (False, []))
    check("the APRS-IS ack refuses a source that is not the station's call or its bare call",
          (d._send_ack("Q1ABC", ":Q1ABC    :ack5", "is", source="Q9ZZZ"), d.is_writer.lines),
          ((False, "not a source this station sends from"), []))


def bare_write_raises():
    """When the ack's write raises, the message to the bare call is still logged, kept and noticed, with the
    reason; the error still reaches the caller, as on the exact-call path."""
    d = mkq()
    d.serial = FailingSerial()
    raised = None
    try:
        d._for_us(msg("Q1ABC", QBASE, "the port fails", 5))
    except OSError as e:
        raised = type(e).__name__
    check("a write that raises still reaches the caller", raised, "OSError")
    check("the line says not answered and why", d.lines[-1] if d.lines else None,
          f"Message from Q1ABC: the port fails. Sent to {QBASE}, not answered by this station: "
          "the acknowledgement could not be sent: OSError")
    e = events(d)[-1] if events(d) else {}
    check("the event is kept with noack", (e.get("to"), e.get("noack"), "acked_as" in e), (QBASE, True, False))
    check("and noticed", [t[1] for t in d.told], ["APRS from Q1ABC"])


def bare_no_ssid():
    """Test 16: a station with no SSID: a message to its call is acked from its call as today; no second path."""
    d = mkq(call="Q4NOS")
    d._for_us(msg("Q1ABC", "Q4NOS", "to a call with no SSID", 5))
    check("no SSID: one ack, from the call", [(f[0], f[3]) for f in on_air(d)], [("Q4NOS", ":Q1ABC    :ack5")])
    check("no SSID: the exact-call event, no noack or acked_as", sorted(k for k in events(d)[-1] if k in ("noack", "acked_as")), [])
    check("no SSID: the exact-call line", d.lines[-1], "Message from Q1ABC: to a call with no SSID")


def bare_off_by_default():
    """Test 17: off, the default, a numbered message to the bare call gets no ack, and reads as today."""
    check("ack_bare_call is off by default", aprs.DEFAULTS.get("ack_bare_call"), "off")
    d = mk(call=QME)
    d.send_frame = aprs.Daemon.send_frame.__get__(d)
    d._for_us(msg("Q1ABC", QBASE, "to the bare call", 5))
    check("off: no ack", d.serial.sent, [])
    check("off: the line as today", d.lines[-1], f"Message from Q1ABC: to the bare call. Sent to {QBASE}, not answered by this station")
    e = dict(events(d)[-1])
    e.pop("t")
    check("off: the event as today", e, {"dir": "in", "call": "Q1ABC", "id": "5", "text": "to the bare call", "via": "rf",
                                         "to": QBASE, "noack": True})
    for word in ("onn", "yes", "", "ON "):
        check(f"ack_bare_call {word!r}: on only for on", mk(call=QME, ack_bare_call=word).ack_bare_call, word.strip().lower() == "on")


def heard_back(frame, via_call="Q5DIG"):
    """The same frame as heard through another digipeater: its call used, WIDE2-1 left."""
    out = bytearray(frame[:14])
    out[13] &= 0xFE                              # the source is no longer the last address
    out += aprs._addr_encode(via_call, repeated=True) + aprs._addr_encode("WIDE2-1", last=True)
    i = 14
    while not frame[i - 1] & 0x01:
        i += 7
    return bytes(out) + frame[i:]


def bare_never_digipeated():
    """Test 18: our own bare-call ack, heard back through another digipeater or echoed, is never repeated.
    Fill-in is tried with the echo only: heard through another digipeater the copy has WIDE2-1 left, which
    fill-in never takes, so that case would pass without the guard and prove nothing."""
    for mode, how in (("wide", "through another digipeater"), ("wide", "as an echo"), ("fillin", "as an echo")):
        d = mkq(digi=mode)
        d._for_us(msg("Q1ABC", QBASE, "to the bare call", 5))
        sent = aprs.KissReader().feed(d.serial.sent[0])[0]
        heard = heard_back(sent) if how != "as an echo" else sent
        check(f"digi {mode}, {how}: the copy is the same packet", aprs.frame_key(heard), aprs.frame_key(sent))
        d.on_frame(heard)
        check(f"digi {mode}, {how}: nothing more on the air", len(d.serial.sent), 1)
    d = mkq(digi="wide")
    d._for_us(msg("Q1ABC", QBASE, "to the bare call", 5))
    check("the memory holds the frame sent", len(d.own_sent), 1)
    d.c.tick(aprs.OWN_KEEP + 1)
    d._digi_consider(aprs.ax25_encode("Q3DEF-7", "APRS", [], ">another"))
    check("after 120 seconds the memory has let it go", d.own_sent, {})
    d = mkq(digi="wide")
    d.on_frame(heard_back(aprs.ax25_encode("Q3DEF-7", "APRS", ["WIDE1-1", "WIDE2-1"], ">not ours")))
    check("a frame from another station is still repeated", sources(d), ["Q3DEF-7"])


for g in (bare_acked_from_bare_call, bare_transmit_off, bare_auto_ack_off, bare_start_and_clock, bare_caps_shared, bare_repeat,
          bare_no_number, bare_other_ssid, bare_by_internet, bare_refused_senders, bare_line_and_event, bare_no_leak,
          bare_socket_off, bare_own_check, bare_no_ssid, bare_off_by_default, bare_never_digipeated, bare_write_raises):
    group(g)

# ---------------------------------------------------------------- rf = off: APRS-IS only
# The radio's TNC belongs to another program then. Stand-ins that fail the test when used: a serial module whose
# Serial records and refuses, a port that records every byte, a KISS server start that records, a CAT connection
# that records. A scripted stand-in takes the place of APRS-IS; nothing reaches a real server.
import io
import socket as socket_mod
import types


class Trap:
    """A port that should never be written with rf off: it records every byte, and the checks want none."""

    def __init__(self):
        self.sent = []

    def write(self, b):
        self.sent.append(b)


aprs.PUSH_FILES = {w: os.path.join(SAFE, f"push-{w}") for w in ("tnc", "igate", "heard", "beacon")}   # missing: no push
serial_made, kiss_started, cat_tried, is_connects = [], [], [], []
real_serial = sys.modules.get("serial")
real_start_server, real_open_connection = aprs.asyncio.start_server, aprs.asyncio.open_connection
real_create_connection = aprs.socket.create_connection


class NoSerial:
    def __init__(self, *a, **k):
        serial_made.append("Serial")
        raise AssertionError("the TNC port must not be opened with rf off")


async def recorded_start_server(handler, host, port, *a, **k):
    kiss_started.append((host, port))
    raise OSError(98, "recorded, not opened")


def recorded_cat(address, *a, **k):
    """A CAT connection with rf off is a fault: recorded, and an AssertionError, which _cat does not catch (it
    catches OSError only), so the group stops and fails."""
    cat_tried.append(address)
    raise AssertionError("a CAT connection was tried with rf off")


class ISReader:
    """APRS-IS as a script: the banner, the login answer, then lines given by the test, then nothing."""

    def __init__(self, d, lines):
        self.d, self.lines = d, list(lines)

    async def readline(self):
        if self.lines:
            line = self.lines.pop(0)
            if callable(line):
                line = line()
            return line.encode("latin-1")
        await asyncio.Event().wait()      # quiet until the test stops the daemon


class ISLink:
    def __init__(self):
        self.lines = []

    def write(self, b):
        self.lines.append(b.decode("latin-1").strip())

    async def drain(self):
        pass

    def close(self):
        pass


def mkr(**conf):
    """A daemon as mk makes it, with rf off and the real send_frame, and no port."""
    d = mk(**dict(dict(rf="off"), **conf))
    d.send_frame = aprs.Daemon.send_frame.__get__(d)
    d.serial = None
    return d


def stand_ins_on(script=None, d=None):
    sys.modules["serial"] = types.SimpleNamespace(Serial=NoSerial)
    aprs.asyncio.start_server = recorded_start_server
    aprs.socket.create_connection = recorded_cat
    link = ISLink()

    async def fake_open(host, port, *a, **k):
        is_connects.append((host, port))
        return ISReader(d, script or []), link
    aprs.asyncio.open_connection = fake_open
    return link


def stand_ins_off():
    if real_serial is None:
        sys.modules.pop("serial", None)
    else:
        sys.modules["serial"] = real_serial
    aprs.asyncio.start_server, aprs.asyncio.open_connection = real_start_server, real_open_connection
    aprs.socket.create_connection = real_create_connection


br = None


def clients():
    """aprs-bridge, and through it the mailbox and the chat, as they load themselves."""
    global br
    if br is None:
        s = importlib.util.spec_from_file_location("aprsbridge_rf", os.path.join(TOP, "aprs-bridge.py"))
        br = importlib.util.module_from_spec(s)
        s.loader.exec_module(br)
    return br


def rf_words():
    check("rf off reads as off", mkr().rf, False)
    check("rf on reads as on", mk(rf="on").rf, True)
    check("rf missing is on, today's behavior", mk().rf, True)
    check("a mistyped word is off: the radio is left alone", mk(rf="of").rf, False)
    check("rf off turns the digipeater off", mkr(digi="wide").digi, "off")
    check("099.5 is refused: no leading zero", aprs.freq_text("099.5"), None)


def rf_conf_forms():
    """The forms of the rf line that must not leave the TNC opened by mistake, and the notes said at the start."""
    d = mk()
    path = aprs.CONF

    def read(text, bom=False):
        with open(path, "w", encoding="utf-8-sig" if bom else "utf-8") as f:
            f.write(text)
        return aprs.load_conf(path), aprs.conf_notes(path)

    conf, notes = read("rf = off\n")
    check("rf = off", (conf["rf"], notes), ("off", []))
    conf, notes = read("call = Q0TST-2\nRF = off\n")
    check("RF in capitals is read as rf", conf["rf"], "off")
    check("and said", notes, ["aprs.conf line 2: read as rf = off. Write it as rf = value."])
    conf, notes = read("rf: off\n")
    check("rf with a colon is read", conf["rf"], "off")
    check("and said", notes, ["aprs.conf line 1: read as rf = off. Write it as rf = value."])
    conf, notes = read("Rf : off # the BBS has the TNC\n")
    check("Rf with spaces and a comment", conf["rf"], "off")
    conf, notes = read("rf = off\ncall = Q0TST-2\n", bom=True)
    check("a byte-order mark before rf", (conf["rf"], notes), ("off", []))
    conf, notes = read("call = Q0TST-2\n", bom=True)
    check("a byte-order mark before another key", (conf["call"], "﻿call" in conf, notes), ("Q0TST-2", False, []))
    conf, notes = read("rff = off\nnot a setting\ntransmit = on\n")
    check("an unknown key leaves rf on, and is said", (conf["rf"], notes),
          ("on", ["aprs.conf line 1: unknown setting rff, ignored.", "aprs.conf line 2 is not key = value, so it is ignored."]))
    read("RF = off\n")
    d = aprs.Daemon(aprs.load_conf(path))
    d.lines = []
    d.say = d.lines.append
    d._conf_check()
    check("the start says the note and nothing about rf on", d.lines,
          ["aprs.conf line 1: read as rf = off. Write it as rf = value."])
    read("rf = on\n")
    d = aprs.Daemon(aprs.load_conf(path))
    d.lines = []
    d.say = d.lines.append
    d._conf_check()
    check("rf on is always said at the start", d.lines, ["RF is on: aprs.conf says rf = on. The TNC port is used."])
    read("transmit = on\n", bom=True)
    aprs.set_conf("transmit", "off", path)
    check("set_conf keeps no mark inside the first key", open(path, encoding="utf-8").read(), "transmit = off\n")


def rf_run():
    """The daemon started with rf off: no port, no KISS, no CAT, no beacon watcher; one APRS-IS login, a message
    from the internet acked by APRS-IS; then the mailbox, the bridge and the chat against its real socket."""
    serial_made.clear(), kiss_started.clear(), cat_tried.clear(), is_connects.clear()
    d = mkr(aprsis_pass="12345")
    open(aprs.CONF, "w").write(f"call = {ME}\nrf = off\n")
    aprs.SOCK = os.path.join(d.folder, "s.sock")

    async def long(s):
        await asyncio.sleep(3600)
    d._sleep = long                       # the timer pass runs once, at the start; the test runs the rest

    def message():
        d.c.tick(aprs.START_HOLD + 1)     # past the first minute, so the ack may go
        return f"Q1ABC>APRS,TCPIP*,qAC,T2TEST::{ME:<9}:hello by the internet{{9\r\n"
    link = stand_ins_on(["# aprsc test\r\n", f"# logresp {ME} verified, server T2TEST\r\n", message], d)
    got = {}
    try:
        async def drive():
            task = asyncio.ensure_future(d.run())
            for _ in range(200):
                await asyncio.sleep(0.01)
                if any(":ack9" in x for x in link.lines):
                    break
            b = clients()
            loop = asyncio.get_running_loop()
            paths = {"sock": aprs.SOCK, "logdir": d.folder, "conf": aprs.CONF, "state": os.path.join(d.folder, "m.json")}
            out = io.StringIO()
            box = b.mail.Mailbox(paths, io.StringIO(""), out)
            await loop.run_in_executor(None, box.cmd_status)
            got["mail status"] = out.getvalue().splitlines()[:5]
            got["mail sending"] = await loop.run_in_executor(None, box.sending_state)
            bridge = b.Bridge(paths, b"k" * 32, "127.0.0.1", os.path.join(d.folder, "bridge.json"), log=[].append)
            got["bridge"] = await loop.run_in_executor(None, bridge.engine)
            b.mail.chat.SOCK = aprs.SOCK
            got["chat words"] = await loop.run_in_executor(None, b.mail.chat.daemon_words)
            got["chat send"] = await loop.run_in_executor(None, b.mail.chat.send, "Q1ABC", "from the chat")
            got["mail send"] = await loop.run_in_executor(None, b.mail.ask, aprs.SOCK, "send Q1ABC from the mailbox")
            d._outbox_pass()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        asyncio.run(drive())
    finally:
        stand_ins_off()
    check("rf off: the TNC port is never made or opened", serial_made, [])
    check("rf off: no KISS port is opened", kiss_started, [])
    check("rf off: no CAT line to d750d", cat_tried, [])
    check("rf off: one APRS-IS login and no beacon watcher", is_connects, [("noam.aprs2.net", 14580)])
    check("rf off: the login is the station's call", link.lines[0].startswith(f"user {ME} pass 12345 vers d750-aprs "), True)
    check("rf off: the start says so", any(x.startswith("RF is off: aprs.conf says rf = off.") for x in d.lines), True)
    check("rf off: a message from the internet is acked by APRS-IS", f"{ME}>APZ750,TCPIP*::Q1ABC    :ack9" in link.lines, True)
    check("rf off: and is in the history", [e.get("via") for e in events(d) if e.get("dir") == "in"], ["is"])
    check("mailbox status with rf off", got.get("mail status"),
          ["Engine running.", "Transmit on.", "Radio path: off, APRS-IS only.", "Internet path: connected.", "Outgoing waiting: 0."])
    check("mailbox may send with rf off", got.get("mail sending"), None)
    e = got.get("bridge") or {}
    check("bridge reads the engine with rf off", (e.get("reachable"), e.get("sending"), e.get("tnc"), e.get("igate")),
          (True, True, False, "connected"))
    check("chat reads transmit on", got.get("chat words"), "Transmit on")
    check("chat send is queued", (got.get("chat send") or "").startswith("Queued as "), True)
    check("mailbox send is queued", (got.get("mail send") or "").startswith("Queued as "), True)
    sent = [x for x in link.lines if "::Q1ABC    :from the" in x]
    check("both go by APRS-IS, first try", [x.split(":")[-1].split("{")[0] for x in sent], ["from the chat", "from the mailbox"])
    check("nothing went on the air: no port was ever set", d.serial, None)


def rf_on_control():
    """The same stand-ins with rf on: the TNC port is tried and a KISS port asked for. This shows the stand-ins
    above would see it, so their empty records mean something."""
    serial_made.clear(), kiss_started.clear()
    d = mk(aprsis_beacon="off")
    aprs.SOCK = os.path.join(d.folder, "s.sock")
    stand_ins_on([], d)
    try:
        async def drive():
            task = asyncio.ensure_future(d.run())
            for _ in range(50):
                await asyncio.sleep(0.01)
                if serial_made:
                    break
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        asyncio.run(drive())
    finally:
        stand_ins_off()
    check("rf on: the stand-in sees the port tried", serial_made[:1], ["Serial"])
    check("rf on: and the KISS port asked for", kiss_started, [("127.0.0.1", 8001)])


def rf_nothing_on_the_air():
    """Every way a frame could go, tried by hand with a port standing by: none writes a byte."""
    d = mkr(digi="wide", lat="41.7", lon="-72.7", status="A test status")
    d.is_writer = ISLink()
    d.serial = Trap()
    check("send_frame refuses", d.send_frame(">x", why="a test"), False)
    check("and says rf is off", d.lines[-1], "Not sent on the air, rf is off: a test")
    d.digi = "wide"                       # forced back on, past the start's rule: the other guards still hold
    heard = aprs.ax25_encode("Q3DEF-7", "APRS", ["WIDE1-1", "WIDE2-1"], ">repeat me")
    check("the digipeater repeats nothing", d._digi_consider(heard), None)
    check("its send refuses too", d._digi_send(None, heard), False)
    ids = d.send_message("Q1ABC", "hello")
    check("a message is queued for APRS-IS", d.outbox[ids[0]]["path"], "is")
    d._try_rf(ids[0], d.outbox[ids[0]], d.c.wall, d.c.m)
    check("a radio try does nothing", d.outbox[ids[0]]["tries"], 0)
    cat_tried.clear()
    aprs.socket.create_connection = recorded_cat
    try:
        check("no TNC reset", d._reset_tnc(), False)
        check("no CAT line", d._cat("TN 0,1"), "")
    finally:
        aprs.socket.create_connection = real_create_connection
    check("no CAT connection was tried", cat_tried, [])
    d.beacon("by hand")
    d.announce("by hand")
    d._outbox_pass()
    d._for_us(msg("Q1ABC", ME, "on the air somehow", 4))      # as if heard on the air: still no frame
    check("nothing on the port after all of it", d.serial.sent, [])
    check("the status message by APRS-IS only", f"{ME}>APZ750,TCPIP*:>A test status" in d.is_writer.lines, True)
    check("the message by APRS-IS", f"{ME}>APZ750,TCPIP*::Q1ABC    :hello{{{ids[0]}" in d.is_writer.lines, True)
    check("a KISS client would be closed", control_kiss(d), True)


def control_kiss(d):
    w = Writer()
    w.closed = False
    w.close = lambda: setattr(w, "closed", True)
    w.get_extra_info = lambda name: ("127.0.0.1", 5)
    asyncio.run(d._kiss_client(Reader("x"), w))
    return w.closed and d.clients == set()


def rf_beacon():
    d = mkr(lat="41.7", lon="-72.7", symbol="/B", beacon_freq="223.4", comment="Packet BBS")
    d.serial = Trap()
    d.is_writer = ISLink()
    d.beacon("by hand")
    want = f"{ME}>APZ750,TCPIP*:=4142.00N/07242.00WB223.400MHz Packet BBS"
    check("the beacon goes to APRS-IS with symbol and frequency", d.is_writer.lines, [want])
    check("the beacon line", d.lines[-1], f"Beacon sent to APRS-IS: {ME} at home.")
    check("its time is kept", d.state.get("last_beacon", 0) > 0, True)
    d.last_beacon = 0
    d.state["last_beacon"] = 0
    d.started = time.time() - 100
    d._beat_pass([time.time()])
    check("the timer sends it when due", d.is_writer.lines, [want, want])
    d.transmit = False
    d.beacon("by hand")
    check("transmit off holds the APRS-IS beacon", (len(d.is_writer.lines), d.lines[-1]),
          (2, "Held back, transmitting is off: the beacon to APRS-IS"))
    d.transmit = True
    d.is_writer = None
    d.beacon("by hand")
    check("with the link down it says so", d.lines[-1], "No beacon: rf is off and APRS-IS is not connected.")
    check("and nothing on the port", d.serial.sent, [])


def rf_transmit_off():
    """Transmit off stops every APRS-IS line of the station's own with rf off, as it does with rf on."""
    d = mkr(lat="41.7", lon="-72.7", status="A test status")
    d.is_writer = ISLink()
    ids = d.send_message("Q1ABC", "waiting")
    check("the socket's transmit off answers and expires the waiting one", control(d, "transmit off"),
          "Transmitting is off. 1 waiting message expired.")
    check("send refused", d.send_message("Q1ABC", "hi"), "Not queued: transmit is off.")
    d.beacon("by hand")
    d.announce("by hand")
    d._from_is(f"Q1ABC>APRS,TCPIP*,qAC,T2TEST::{ME:<9}:hello{{5")
    d._outbox_pass()
    check("no APRS-IS line at all", d.is_writer.lines, [])
    check("the message from the internet is still logged", [e.get("text") for e in events(d) if e.get("dir") == "in"],
          ["hello"])


def rf_old_outbox():
    """A message queued on the radio path before rf was turned off goes by APRS-IS at once."""
    d = mkr()
    d.is_writer = ISLink()
    d.rf = True
    ids = d.send_message("Q1ABC", "from before")
    d.rf = False
    check("queued on the radio path", d.outbox[ids[0]]["path"], "rf")
    d._outbox_pass()
    check("moved to APRS-IS", d.lines[-2:], [f"Message to Q1ABC goes by APRS-IS now: rf is off",
                                             f"Message to Q1ABC sent by APRS-IS, try 1 of {aprs.IS_TRIES}"])
    check("and sent there", d.is_writer.lines, [f"{ME}>APZ750,TCPIP*::Q1ABC    :from before{{{ids[0]}"])


def rf_socket_words():
    d = mkr()
    s = control(d, "status")
    check("status says the TNC is not used", s.startswith(f"{ME}: TNC not used, rf is off, transmitting on,"), True)
    check("status says APRS-IS only", "APRS-IS only, not connected to APRS-IS." in s, True)
    d.is_writer, d.is_server = ISLink(), "T2TEST"
    check("status with the link up", "APRS-IS only, server T2TEST." in control(d, "status"), True)
    st = json.loads(control(d, "state"))
    check("state says rf off, capability 1", (st["rf"], st["tnc"], st["capability"]), (False, False, 1))
    check("digi fillin changes nothing", (control(d, "digi fillin"), d.digi), ("Digipeater off: rf is off.", "off"))
    d.is_task = "a link"
    check("igate off keeps the link", control(d, "igate off"),
          "RF is off, so nothing is heard and nothing is gated. The APRS-IS link stays up: it carries the beacon and messages.")
    check("and it is still there", (d.is_task, d.is_writer is not None), ("a link", True))
    check("rf on: state says rf true", json.loads(control(mk(), "state"))["rf"], True)
    check("rf on: status unchanged", control(mk(), "status").startswith(f"{ME}: TNC connected, transmitting on,"), True)


def rf_freq():
    check("frequencies", [aprs.freq_text(x) for x in ("146.52", "223.4", "440", " 441.000 ", "50.1", "1000", "99.999",
                                                      "146.5205", "abc", "", None, "1e2", "146,520")],
          ["146.520MHz", "223.400MHz", "440.000MHz", "441.000MHz", None, None, None, None, None, None, None, None, None])
    conf = dict(aprs.DEFAULTS, lat="41.7", lon="-72.7", symbol="/B", beacon_freq="223.4")
    check("a frequency alone", aprs.beacon_info(conf), "=4142.00N/07242.00WB223.400MHz")
    check("a bad frequency is left out", aprs.beacon_info(dict(conf, beacon_freq="50.1", comment="x")), "=4142.00N/07242.00WBx")
    check("no frequency: as before", aprs.beacon_info(dict(conf, beacon_freq="", comment="home")), "=4142.00N/07242.00WBhome")
    d = mk(beacon_freq="50.1")
    d._freq_check()
    check("a bad frequency is said at the start", d.lines[-1],
          "beacon_freq is not a frequency from 100 to 999.999 MHz, so the beacon carries none: 50.1.")


for g in (rf_words, rf_conf_forms, rf_run, rf_on_control, rf_nothing_on_the_air, rf_beacon, rf_transmit_off, rf_old_outbox, rf_socket_words,
          rf_freq):
    group(g)
import shutil
for folder in folders:
    shutil.rmtree(folder, ignore_errors=True)

print(f"{passed} passed, {failed} failed.")
sys.exit(1 if failed else 0)
