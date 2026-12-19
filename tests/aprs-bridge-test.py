"""Offline tests for aprs-bridge: every route, every refusal, the signature and address checks, the limits, the
timeout wording, the key file and the setup script.

Run: python3 -I tests/aprs-bridge-test.py. The bridge listens on 127.0.0.1 only, on a port the system picks,
with an injected clock. A stand-in for d750-aprs answers on a throwaway Unix socket and records every line it
gets; saved files stand in for the message log and the packet logs. A stand-in systemctl takes the place of
the real one for the setup script. Nothing opens a radio port, reaches the network or transmits.
"""

import builtins
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))
TOP = os.path.dirname(HERE)
tmp = tempfile.mkdtemp(prefix="aprs-bridge-test-")
os.environ.update(HOME=tmp, XDG_RUNTIME_DIR=tmp)     # so even the defaults land in the test folder
SOCK, LOGDIR, CONF, STATE = (os.path.join(tmp, n) for n in ("ctl.sock", "log", "aprs.conf", "bridge.json"))

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"Fail: {name}\n  got:  {got!r}\n  want: {want!r}")


# No device path is opened, and no network socket reaches past this machine's loopback, from here on. A bind
# to another address fails as an address that is not up would, without touching the network.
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
    def connect(self, address):
        if self.family != socket.AF_UNIX and address[0] not in ("127.0.0.1", "localhost"):
            reached.append(("connect", address))
            raise PermissionError("no network in tests")
        return super().connect(address)

    def bind(self, address):
        if self.family != socket.AF_UNIX and address[0] != "127.0.0.1":
            raise OSError(99, "Cannot assign requested address")
        return super().bind(address)


builtins.open, os.open, socket.socket = guarded_open, guarded_os_open, GuardedSocket

spec = importlib.util.spec_from_file_location("aprsbridge", os.path.join(TOP, "aprs-bridge.py"))
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)
mail = br.mail

# ---------------------------------------------------------------- the stand-in engine


def state(**kw):
    s = {"capability": 1, "version": "test", "tnc": True, "transmit": True, "auto_ack": True, "igate": "connected",
         "clock_ok": True, "starting": False, "waiting": 0, "sent_last_hour": 3, "cap": 60}
    s.update(kw)
    return json.dumps(s)


eng = {"status": "W7TST-2: TNC connected, transmitting on.", "state": state(), "send": "Queued as 12.", "silent": set(),
       "delay": {}}
every = []
arrivals = []                 # (time.monotonic(), line) for every line, as it came


def serve_engine(c):
    with c:
        line = c.makefile().readline().strip()
        every.append(line)
        arrivals.append((time.monotonic(), line))
        word = line.split(" ")[0]
        if word in eng["silent"]:
            time.sleep(1.5)
            return
        if word in eng["delay"]:
            time.sleep(eng["delay"][word])
        try:
            c.sendall(((eng.get(word) or "Unknown command.") + "\n").encode())
        except OSError:
            pass                                     # the bridge stopped waiting, as it should



def engine():
    srv = real_socket(socket.AF_UNIX)
    srv.bind(SOCK)
    srv.listen(8)
    while True:
        c, _ = srv.accept()
        threading.Thread(target=serve_engine, args=(c,), daemon=True).start()


threading.Thread(target=engine, daemon=True).start()
time.sleep(0.2)


def sends():
    return [x for x in every if x.startswith("send ")]


# ---------------------------------------------------------------- saved files
NOW = datetime(2026, 12, 2, 18, 0).timestamp()
clock = [NOW]
os.makedirs(LOGDIR)
with real_open(CONF, "w") as f:
    f.write("call = W7TST-2\nlat = 45.5\nlon = -122.7\nunits = mi\naprsis_pass = 12345\n")
MSG = os.path.join(LOGDIR, "messages.jsonl")


def ev(dt, **e):
    with real_open(MSG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": NOW + dt, **e}) + "\n")


ev(-3600, dir="in", call="W7XYZ", id="1", text="Meet at the carts.", via="rf", to="W7TST-2")
ev(-3000, dir="in", call="K7ABC", id="2", text="red \x1b[31mtext\x1b[0m and " + chr(0x202E) + "evil and zero" + chr(0x200B) + "width\x85end\tx",
   via="is", to="W7TST-2")
ev(-1200, dir="out", call="W7XYZ", id="5", text="out five", state="queued")
ev(-1100, dir="out", call="W7XYZ", id="5", state="sent", tries=2, of=5, via="rf")
ev(-1000, dir="out", call="W7XYZ", id="5", state="acked")
today = datetime.fromtimestamp(NOW).date()
with real_open(os.path.join(LOGDIR, f"aprs-{today:%Y-%m-%d}.raw"), "w") as f:
    f.write("17:50:00 RX W7ABC-15>APRS,WIDE1-1:!4545.00N/12240.00W-home\n"
            "17:55:00 RX K7NEAR>APRS:!4531.00N/12241.00W-near\n"
            "17:58:00 RX W7NOPO>APRS:>status only\n"
            "17:59:00 IS W7FAKE>APRS,TCPIP*:>by the internet\n")
with real_open(os.path.join(LOGDIR, f"aprs-{today - timedelta(days=2):%Y-%m-%d}.raw"), "w") as f:
    f.write("10:00:00 RX K7OLD>APRS:>two days ago\n")

KEY_HEX = secrets.token_hex(32)
KEY = bytes.fromhex(KEY_HEX)
KEYFILE = os.path.join(tmp, "bridge.key")
with real_open(KEYFILE, "w") as f:
    f.write(KEY_HEX + "\n")
os.chmod(KEYFILE, 0o400)

PATHS = {"sock": SOCK, "logdir": LOGDIR, "conf": CONF, "state": os.path.join(tmp, "marks.json")}
logs = []


def bridge_at(allow="127.0.0.1", paths=None, state_path=STATE, ask_timeout=0.5):
    b = br.Bridge(paths or PATHS, KEY, allow, state_path, clock=lambda: clock[0], log=logs.append,
                  ask_timeout=ask_timeout, send_timeout=1.0)
    server = br.make_server(b, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return b, server.server_address[1]


bridge, PORT = bridge_at()
bodies = []                   # every body the bridge gave, for the checks at the end


def request(method, path, body=None, sign=True, key=KEY, stamp=None, nonce=None, ctype="application/json",
            raw=None, port=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    h = dict(headers or {})
    if method == "POST" and ctype:
        h["Content-Type"] = ctype
    if sign:
        st = str(int(clock[0] if stamp is None else stamp))
        n = nonce or secrets.token_hex(16)
        h["X-Bridge-Auth"] = f"v1 {st} {n} {br.mac(key, method, path, st, n, data)}"
    conn = http.client.HTTPConnection("127.0.0.1", port or PORT, timeout=10)
    conn.request(method, path, body=data if (method == "POST" or data) else None, headers=h)
    r = conn.getresponse()
    got = r.read()
    conn.close()
    bodies.append(got)
    return r.status, dict(r.getheaders()), got


def js(r):
    return json.loads(r[2])


# ---------------------------------------------------------------- the signature: the format, by hand
stamp, nonce = str(int(NOW)), "0123456789abcdef0123456789abcdef"
by_hand = hmac.new(KEY, ("v1\nGET\n/mailbox?since=0\n" + stamp + "\n" + nonce + "\n" + hashlib.sha256(b"").hexdigest()).encode(),
                   hashlib.sha256).hexdigest()
check("the MAC is HMAC-SHA256 over the six lines, joined by LF", br.mac(KEY, "GET", "/mailbox?since=0", stamp, nonce, b""), by_hand)
r = request("GET", "/mailbox?since=0", sign=False, headers={"X-Bridge-Auth": f"v1 {stamp} {nonce} {by_hand}"})
check("a request signed by hand is taken", r[0], 200)

# ---------------------------------------------------------------- /health
r = request("GET", "/health", sign=False)
check("/health says ok, with no key", (r[0], r[2]), (200, b"ok"))
check("as plain text", r[1].get("Content-Type"), "text/plain")
r = request("GET", "/health?x=1", sign=False)
check("/health with a question needs the key", r[0], 403)

# ---------------------------------------------------------------- the signature's refusals
n_logs = len(logs)
for name, kw in (("no header", {"sign": False}),
                 ("a wrong key", {"key": bytes(32)}),
                 ("a time 61 seconds old", {"stamp": NOW - 61}),
                 ("a time 61 seconds ahead", {"stamp": NOW + 61}),
                 ("a nonce in capitals", {"nonce": "0123456789ABCDEF0123456789ABCDEF"}),
                 ("a short nonce", {"nonce": "0123"})):
    r = request("GET", "/mailbox", **kw)
    check(f"refused, 403 with no detail: {name}", (r[0], r[2]), (403, b""))
check("a time 60 seconds old is taken", request("GET", "/mailbox", stamp=NOW - 60)[0], 200)
used = secrets.token_hex(16)
check("a nonce once is taken", request("GET", "/mailbox", nonce=used)[0], 200)
check("the same nonce again is refused", request("GET", "/mailbox", nonce=used)[0], 403)
clock[0] += 400
check("even after it is forgotten, its time is too old", request("GET", "/mailbox", nonce=used, stamp=NOW)[0], 403)
clock[0] = NOW
h = {"X-Bridge-Auth": "v1 " + str(int(NOW)) + " " + secrets.token_hex(16) + " " + br.mac(KEY, "GET", "/mailbox?since=1", str(int(NOW)), "a" * 32, b"")}
check("a MAC made for another path is refused", request("GET", "/mailbox", sign=False, headers=h)[0], 403)
st_, n_ = str(int(NOW)), secrets.token_hex(16)
good = br.mac(KEY, "POST", "/check", st_, n_, json.dumps({"to": "W7XYZ", "text": "hi"}).encode())
r = request("POST", "/check", sign=False, raw=json.dumps({"to": "W7XYZ", "text": "bye"}).encode(),
            headers={"X-Bridge-Auth": f"v1 {st_} {n_} {good}"})
check("a body changed after signing is refused", r[0], 403)
refused_logs = logs[n_logs:]
check("each refusal is one log line with the source address", all("127.0.0.1" in x and x.split(" ")[2] == "Refused:"
                                                                   for x in refused_logs), True)
check("and never the header or the key", any(KEY_HEX in x or good in x or "v1 " in x for x in refused_logs), False)

# ---------------------------------------------------------------- the address, a second lock
other, other_port = bridge_at(allow="127.0.0.2")
check("from an address that is not the page's: /health refused", request("GET", "/health", sign=False, port=other_port)[0], 403)
check("and a signed /mailbox too", request("GET", "/mailbox", port=other_port)[0], 403)
check("the peer is read from the socket, never a header",
      request("GET", "/mailbox", port=other_port, headers={"X-Forwarded-For": "127.0.0.2", "Host": "127.0.0.2"})[0], 403)

# ---------------------------------------------------------------- routes and methods
for method in ("PUT", "DELETE", "OPTIONS", "PATCH"):
    check(f"{method} is refused", request(method, "/mailbox")[0], 403)
check("HEAD is refused", request("HEAD", "/health", sign=False)[0], 403)
check("an unknown path, signed, is 404", request("GET", "/settings")[0], 404)
check("GET on /send is 404", request("GET", "/send")[0], 404)
check("POST on /mailbox is 404", request("POST", "/mailbox", body={})[0], 404)
r = request("GET", "/mailbox", headers={"Origin": "http://evil.example"})
check("no CORS header, ever", [k for k in r[1] if k.lower().startswith("access-control")], [])

# ---------------------------------------------------------------- /mailbox
r = request("GET", "/mailbox")
m = js(r)
check("/mailbox: only its four fields", sorted(m), ["engine", "heard", "messages", "read_at"])
check("read_at is the bridge's clock", m["read_at"], NOW)
check("engine: only its fields", sorted(m["engine"]), sorted(br.ENGINE_FIELDS))
check("engine: as the stand-in says", {k: m["engine"][k] for k in ("reachable", "sending", "reason", "transmit", "tnc",
                                                                    "starting", "clock_ok", "igate", "hour_used", "hour_cap")},
      {"reachable": True, "sending": True, "reason": None, "transmit": True, "tnc": True, "starting": False,
       "clock_ok": True, "igate": "connected", "hour_used": 3, "hour_cap": 60})
check("messages: only their fields", all(sorted(x) == sorted(br.MESSAGE_FIELDS) for x in m["messages"]), True)
check("messages folded to one row a message", [(x["dir"], x["call"], x["id"], x["state"]) for x in m["messages"]],
      [("in", "W7XYZ", "1", None), ("in", "K7ABC", "2", None), ("out", "W7XYZ", "5", "acked")])
check("a sent row keeps its tries and of", (m["messages"][2]["tries"], m["messages"][2]["of"]), (2, 5))
check("text from the air is cleaned of escapes, controls, overrides and zero-width characters", m["messages"][1]["text"],
      "red text and evil and zerowidth end x")
check("heard: only its fields", all(sorted(x) == sorted(br.HEARD_FIELDS) for x in m["heard"]), True)
check("heard: nearest first, the last day only, radio only", [(x["call"], x["direction"], x["how"]) for x in m["heard"]],
      [("K7NEAR", "northeast", "radio"), ("W7ABC-15", "north", "radio"), ("W7NOPO", None, "radio")])
check("heard: miles", m["heard"][0]["miles"], 1.4)
r = request("GET", f"/mailbox?since={NOW - 2000}")
check("since: only the rows from then", [x["id"] for x in js(r)["messages"]], ["5"])
check("an unknown question is refused", request("GET", "/mailbox?all=1")[0], 400)
check("a since that is not a number is refused", request("GET", "/mailbox?since=soon")[0], 400)
for n in range(600):
    ev(-500 + n * 0.1, dir="in", call="K7MANY", id=str(n), text=f"many {n}", via="rf", to="W7TST-2")
r = request("GET", "/mailbox")
check("at most the last 500 rows", (len(js(r)["messages"]), js(r)["messages"][-1]["text"]), (500, "many 599"))

# The engine's state is asked once a /mailbox, and an engine that takes the connection and does not answer
# is said as such: not reachable, in its own words.
n = len(every)
request("GET", "/mailbox")
check("/mailbox asks the engine's state once", [x for x in every[n:]], ["state"])
eng["silent"].add("state")
started = time.time()
e = js(request("GET", "/mailbox"))["engine"]
took = time.time() - started
eng["silent"] = set()
check("an engine that does not answer: its own words, never reachable", (e["reachable"], e["sending"], e["reason"]),
      (False, False, "The engine does not answer. Check: systemctl --user status d750-aprs"))
check("and the wait is one ask, not two", took < 0.9, True)
time.sleep(1.2)

# The stations list is kept between reads: only what was added to a file is read again.
TODAY_LOG = os.path.join(LOGDIR, f"aprs-{today:%Y-%m-%d}.raw")
counted = []
real_rx = mail.rx_station


def counting_rx(raw, day, mycall):
    counted.append(raw)
    return real_rx(raw, day, mycall)


mail.rx_station = counting_rx
request("GET", "/mailbox")
check("a poll with no change to the files reads no line again", counted, [])
with real_open(TODAY_LOG, "a") as f:
    f.write("17:59:30 RX K7NEW>APRS:!4530.00N/12242.00W-new\n17:59:40 RX K7HALF>APRS:>not yet ended")
h = js(request("GET", "/mailbox"))["heard"]
check("after a line is added, only that line is read", len(counted), 1)
check("and the new station is in the list", any(x["call"] == "K7NEW" for x in h), True)
check("a line still being written waits", any(x["call"] == "K7HALF" for x in h), False)
with real_open(TODAY_LOG, "a") as f:
    f.write("\n")
counted.clear()
h = js(request("GET", "/mailbox"))["heard"]
check("once it ends, it is read, and only it", (len(counted), any(x["call"] == "K7HALF" for x in h)), (1, True))
mail.rx_station = real_rx
for window in (900, 3600, 86400):
    check(f"the kept list equals the mailbox's own reading, window {window}", bridge.stations(window), bridge.box.stations(window))
saved_log = real_open(TODAY_LOG).read()
with real_open(TODAY_LOG + ".new", "w") as f:
    f.write("17:58:30 RX K7ONLY>APRS:>a new file\n")
os.replace(TODAY_LOG + ".new", TODAY_LOG)
h = js(request("GET", "/mailbox"))["heard"]
check("a file replaced by a new one is read whole again", [x["call"] for x in h], ["K7ONLY"])
with real_open(TODAY_LOG + ".new", "w") as f:
    f.write(saved_log)
os.replace(TODAY_LOG + ".new", TODAY_LOG)

# ---------------------------------------------------------------- /check
r = request("POST", "/check", body={"to": "w7xyz", "text": "Meet at\r\nthe carts | gate"})
c = js(r)
check("/check: only its fields", sorted(c), sorted(br.CHECK_FIELDS))
check("/check: ok, the call in capitals, CR and LF as one space, | listed as replaced",
      (c["ok"], c["reason"], c["to"], c["text"], c["parts"], c["replaced"]),
      (True, None, "W7XYZ", "Meet at the carts / gate", ["Meet at the carts / gate"], ["|"]))
check("/check: an id of 32 hex, good for 5 minutes, and the hour left", (len(c["id"]), c["expires"], c["hour_left"]),
      (32, NOW + 300, 57))
check("/check sends nothing", sends(), [])
LONG3 = " ".join(["word"] * 30)
check("three parts are allowed", (js(request("POST", "/check", body={"to": "W7XYZ", "text": LONG3}))["ok"],
                                  len(mail.aprs.message_parts(LONG3))), (True, 3))
LONG4 = " ".join(["word"] * 60)
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": LONG4}))
check("four parts or more are refused, in words", (c["ok"], c["id"], c["reason"]),
      (False, None, f"Not sent: the text makes {len(mail.aprs.message_parts(LONG4))} parts; at most 3 go at once."))
for text, words in (("caf" + chr(0xE9) + " ok", "Not sent: the character " + chr(0xE9) + " cannot be sent."),
                    ("a\tb", "Not sent: the character tab cannot be sent."),
                    ("a" + chr(1) + "b", "Not sent: the character control character number 1 cannot be sent."),
                    ("a" + chr(0x1B) + "b", "Not sent: the character escape cannot be sent."),
                    ("see #5 | and @ too", "Not sent: the character # cannot be sent."),
                    ("wait... here", "Not sent: the text has three or more of the same mark in a row."),
                    ("", "Not sent: there is no text.")):
    c = js(request("POST", "/check", body={"to": "W7XYZ", "text": text}))
    check(f"refused in words: {text!r}", (c["ok"], c["id"], c["reason"]), (False, None, words))
for to in ("W7TST-2", "W7TST", "N0CALL", "BLN1", "hello", "W7XYZ-16"):
    c = js(request("POST", "/check", body={"to": to, "text": "hi"}))
    check(f"refused call: {to}", (c["ok"], c["id"], c["reason"]), (False, None, "Not sent: not a call sign this station sends to."))
check("another SSID of this station is allowed", js(request("POST", "/check", body={"to": "W7TST-7", "text": "hi"}))["ok"], True)
for setup, words in ((lambda: eng.__setitem__("state", state(transmit=False)), "Not sent: transmit is off."),
                     (lambda: eng.__setitem__("state", state(capability=9)), "Sending waits for the engine update. Reading works."),
                     (lambda: eng["silent"].add("state"),
                      "Not sent: the engine does not answer. Check: systemctl --user status d750-aprs")):
    setup()
    c = js(request("POST", "/check", body={"to": "W7XYZ", "text": "hi"}))
    check(f"refused by the engine's state: {words}", (c["ok"], c["id"], c["reason"]), (False, None, words))
    eng["state"], eng["silent"] = state(), set()
eng["state"] = state(sent_last_hour=58)
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": LONG3}))
check("the engine's hour: 2 left, 3 parts refused", (c["ok"], c["hour_left"], c["reason"]),
      (False, 2, "Not sent: the hour's limit; 2 parts left this hour."))
eng["state"] = state()
for body in ({"to": "W7XYZ"}, {"to": "W7XYZ", "text": "hi", "again": True}, {"to": 5, "text": "hi"}, ["W7XYZ", "hi"]):
    check(f"a body not of to and text is refused: {body!r}", request("POST", "/check", body=body)[0], 400)
check("not JSON is refused", request("POST", "/check", raw=b"to=W7XYZ")[0], 400)
check("a type other than JSON is refused", request("POST", "/check", body={"to": "W7XYZ", "text": "hi"}, ctype="text/plain")[0], 415)
check("no type is refused", request("POST", "/check", body={"to": "W7XYZ", "text": "hi"}, ctype=None)[0], 415)
check("a body over 2 KB is refused", request("POST", "/check", raw=b"{" + b" " * 2048 + b"}")[0], 413)
check("a body of 2 KB is read", request("POST", "/check", raw=json.dumps({"to": "W7XYZ", "text": "x" * 2020}).encode())[0], 200)
check("still nothing sent", sends(), [])

# ---------------------------------------------------------------- /send


def checked(to="W7XYZ", text="hello there"):
    return js(request("POST", "/check", body={"to": to, "text": text}))["id"]


the_id = checked(text="hello there")
r = request("POST", "/send", body={"id": the_id})
a = js(r)
check("/send: only its fields", sorted(a), sorted(br.SEND_FIELDS))
check("/send: the engine's own words, the numbers", (a["ok"], a["reply"], a["numbers"], a["may_be_queued"], a["reason"]),
      (True, "Queued as 12.", ["12"], False, None))
check("exactly the checked text went, once", sends(), ["send W7XYZ hello there"])
check("one log line for the send: time, destination, result", logs[-1], "2026-12-02 18:00:00 Send to W7XYZ: Queued as 12.")
check("the same id again sends nothing and gives the first answer", (js(request("POST", "/send", body={"id": the_id})), len(sends())),
      (a, 1))
bridge.results.clear()                          # even with the first answer forgotten, the id is used up
a = js(request("POST", "/send", body={"id": the_id, "again": True}))
check("an id is used once: without its kept answer, a second use is refused", (a["ok"], len(sends())), (False, 1))
the_id = checked(text="hello there")
a = js(request("POST", "/send", body={"id": the_id}))
check("the same to and text within 10 minutes: refused, with the earlier result", (a["ok"], a["reply"], a["numbers"], len(sends())),
      (False, "Queued as 12.", ["12"], 1))
check("and it says why", a["reason"], "Not sent now: the same message to W7XYZ went 0 minutes ago. Send again only on purpose.")
check("a repeat says so apart from a timeout: repeat, first_at and the first result",
      (sorted(a), a["repeat"], a["first_at"], a["first_ok"], a["may_be_queued"]),
      (sorted(br.SEND_FIELDS + ("repeat", "first_at", "first_ok")), True, NOW, True, False))
check("an answer that is not a repeat carries no repeat field", "repeat" in js(request("POST", "/send", body={"id": "f" * 32})), False)
a = js(request("POST", "/send", body={"id": the_id, "again": True}))
check("with again, it goes", (a["ok"], len(sends())), (True, 2))
clock[0] = NOW + 601
the_id = checked(text="hello there")
check("after 10 minutes, no again is needed", (js(request("POST", "/send", body={"id": the_id}))["ok"], len(sends())), (True, 3))
eng["send"] = "Queued in 2 parts, as 13, 14."
a = js(request("POST", "/send", body={"id": checked(text=LONG3[:100])}))
check("the numbers of a long message", a["numbers"], ["13", "14"])
eng["send"] = "Queued as 12."

the_id = checked(text="stale")
clock[0] += 301
a = js(request("POST", "/send", body={"id": the_id}))
check("an id more than 5 minutes old sends nothing", (a["ok"], a["reason"], sends()[-1].endswith("stale")),
      (False, "Not sent: that check is unknown or more than 5 minutes old. Check again.", False))
a = js(request("POST", "/send", body={"id": "0" * 32}))
check("an unknown id sends nothing", a["reason"], "Not sent: that check is unknown or more than 5 minutes old. Check again.")
for body in ({"id": checked(text="x1"), "text": "other"}, {"id": checked(text="x2"), "again": "yes"}, {"again": True},
             {"id": "not hex"}, {"id": checked(text="x3"), "to": "K7ABC"}):
    check(f"a /send body with more or other than id and again is refused: {sorted(body)}", request("POST", "/send", body=body)[0], 400)
check("and none of them sent", [s for s in sends() if s.endswith(("x1", "x2", "x3", "other"))], [])

# The engine refuses after the check: transmit turned off in between.
the_id = checked(text="between")
eng["state"] = state(transmit=False)
a = js(request("POST", "/send", body={"id": the_id}))
check("checked again just before it goes: transmit off sends nothing", (a["ok"], a["reason"], sends()[-1].endswith("between")),
      (False, "Not sent: transmit is off.", False))
eng["state"] = state()
check("the id was not used up by that refusal", js(request("POST", "/send", body={"id": the_id}))["ok"], True)
eng["send"] = "Not queued: transmit is off."
a = js(request("POST", "/send", body={"id": checked(text="engine says no")}))
check("the engine's own refusal is passed on", (a["ok"], a["reply"], a["reason"]),
      (False, "Not queued: transmit is off.", "Not queued: transmit is off."))
eng["send"] = "Queued as 12."
a = js(request("POST", "/send", body={"id": checked(text="engine says no")}))
check("one the engine refused is not a repeat", a["ok"], True)

# No answer after connecting: it may be queued, and a second send is a repeat.
eng["silent"].add("send")
a = js(request("POST", "/send", body={"id": checked(text="silent one")}))
check("no answer: may be queued, never not sent", (a["ok"], a["may_be_queued"], a["reason"]),
      (False, True, "No answer from the engine. It may be queued. Look at the sent messages before sending again."))
eng["silent"] = set()
time.sleep(1.6)
n = len(sends())
a = js(request("POST", "/send", body={"id": checked(text="silent one")}))
check("so the same text again is refused unless again is true", (a["ok"], a["may_be_queued"], len(sends())), (False, True, n))
check("and that refusal says it is a repeat of one that may be queued, not a new timeout",
      (a["repeat"], a["first_ok"], a["reason"].startswith("Not sent now: the same message")), (True, False, True))

# A send never waits behind a read: with the read lock held, as by a slow /mailbox, it still goes at once.
the_id = checked(text="behind a read")
bridge.read_lock.acquire()
started = time.time()
a = js(request("POST", "/send", body={"id": the_id}))
took = time.time() - started
bridge.read_lock.release()
check("a send while a read holds its lock goes at once", (a["ok"], took < 1.0, sends()[-1]), (True, True, "send W7XYZ behind a read"))

# Handed to the engine within 3 seconds of the request, or not at all: with a bridge that waits 3 seconds for
# the engine's state, as the real one does.
slow, slow_port = bridge_at(state_path=os.path.join(tmp, "slow.json"), ask_timeout=3)
the_id = js(request("POST", "/check", body={"to": "W7XYZ", "text": "slow state"}, port=slow_port))["id"]
eng["delay"] = {"state": 2.0}
start = time.monotonic()
a = js(request("POST", "/send", body={"id": the_id}, port=slow_port))
handed = [t for t, line in arrivals if line == "send W7XYZ slow state"]
check("a state that answers in 2 seconds: handed over within 3 seconds of the request",
      (a["ok"], len(handed) == 1 and handed[0] - start <= 3.0), (True, True))
the_id = js(request("POST", "/check", body={"to": "W7XYZ", "text": "slower state"}, port=slow_port))
eng["delay"] = {"state": 4.0}
start = time.monotonic()
a = js(request("POST", "/send", body={"id": the_id["id"]}, port=slow_port))
took = time.monotonic() - start
eng["delay"] = {}
check("a state slower than that: not sent, and said within about 3 seconds",
      (a["ok"], a["may_be_queued"], a["reason"], took < 3.6, any(line.endswith("slower state") for _, line in arrivals)),
      (False, False, "Not sent: the engine does not answer. Check: systemctl --user status d750-aprs", True, False))
time.sleep(1.2)
# When the first checks were slow, the wait for the state is cut to what is left of the 3 seconds.
the_id = js(request("POST", "/check", body={"to": "W7XYZ", "text": "slow first checks"}, port=slow_port))["id"]
real_prepare = slow.prepare


def slow_prepare(to, text):
    time.sleep(1.5)
    return real_prepare(to, text)


slow.prepare = slow_prepare
eng["delay"] = {"state": 2.5}
start = time.monotonic()
a = js(request("POST", "/send", body={"id": the_id}, port=slow_port))
took = time.monotonic() - start
slow.prepare, eng["delay"] = real_prepare, {}
check("slow first checks: the state's wait is cut, so the answer still comes within about 3 seconds",
      (a["ok"], took < 3.6, any(line.endswith("slow first checks") for _, line in arrivals)), (False, True, False))
time.sleep(1.2)
real_state = slow.engine_state


def late_state(timeout=None):
    time.sleep(3.2)                              # checks that run past the 3 seconds, however they do
    return True, None, json.loads(state())


the_id = js(request("POST", "/check", body={"to": "W7XYZ", "text": "too late"}, port=slow_port))["id"]
slow.engine_state = late_state
a = js(request("POST", "/send", body={"id": the_id}, port=slow_port))
slow.engine_state = real_state
check("checks that ran past 3 seconds: not sent", (a["ok"], a["reason"], any(line.endswith("too late") for _, line in arrivals)),
      (False, "Not sent: the checks took longer than 3 seconds. Nothing went; try again.", False))

# The socket cannot be reached at the moment of sending.
real_ask = mail.ask


def refused_at_send(path, line, timeout=5):
    if line.startswith("send "):
        raise mail.NoConnect()
    return real_ask(path, line, timeout)


mail.ask = refused_at_send
a = js(request("POST", "/send", body={"id": checked(text="no socket")}))
mail.ask = real_ask
check("the socket refused at the send: the honest words, not queued", (a["ok"], a["may_be_queued"], a["reason"]),
      (False, False, f"Not sent: cannot reach the engine. Looked at the socket: {mail.lines.clean(SOCK, 200)}. "
                     "Check: systemctl --user status d750-aprs"))

# One send at a time: a second answers 429 at once and never waits.
the_id = checked(text="while busy")
bridge.send_lock.acquire()
started = time.time()
r = request("POST", "/send", body={"id": the_id})
took = time.time() - started
bridge.send_lock.release()
check("a send while one is in hand: 429 at once", (r[0], js(r)["ok"], took < 0.5), (429, False, True))
check("and nothing went", sends()[-1].endswith("while busy"), False)

# The engine down for everything.
down, down_port = bridge_at(paths=dict(PATHS, sock=os.path.join(tmp, "none.sock")), state_path=os.path.join(tmp, "down.json"))
e = js(request("GET", "/mailbox", port=down_port))["engine"]
none_sock = mail.lines.clean(os.path.join(tmp, "none.sock"), 200)
check("engine out of reach: /mailbox says so, honestly", (e["reachable"], e["sending"], e["reason"], e["transmit"]),
      (False, False, f"Cannot reach the engine. Looked at the socket: {none_sock}. Check: systemctl --user status d750-aprs", None))
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": "hi"}, port=down_port))
check("and /check refuses with the same words", (c["ok"], c["id"], c["reason"]),
      (False, None, f"Not sent: cannot reach the engine. Looked at the socket: {none_sock}. Check: systemctl --user status d750-aprs"))

# ---------------------------------------------------------------- limits kept in a file across a restart
clock[0] = NOW + 7200
fresh = os.path.join(tmp, "minute.json")
with real_open(fresh, "w") as f:
    json.dump({"version": 1, "sends": [{"t": clock[0] - 30, "parts": 1, "to": "W7XYZ", "text": f"m{i}"} for i in range(10)]}, f)
b2, p2 = bridge_at(state_path=fresh)
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": "eleventh"}, port=p2))
check("ten sends in the last minute, read from the file after a restart: the eleventh refused", (c["ok"], c["reason"]),
      (False, "Not sent: 10 sends in the last minute, the bridge's limit. Try again in a minute."))
hourly = os.path.join(tmp, "hour.json")
with real_open(hourly, "w") as f:
    json.dump({"version": 1, "sends": [{"t": clock[0] - 600 - i * 30, "parts": 3, "to": "W7XYZ", "text": f"h{i}"} for i in range(20)]}, f)
b3, p3 = bridge_at(state_path=hourly)
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": "more"}, port=p3))
check("60 parts in the hour, read from the file: refused", (c["ok"], c["hour_left"]), (False, 0))
bad = os.path.join(tmp, "bad.json")
with real_open(bad, "w") as f:
    f.write("{not json")
b4, p4 = bridge_at(state_path=bad)
c = js(request("POST", "/check", body={"to": "W7XYZ", "text": "more"}, port=p4))
check("a count file that cannot be read counts as a full hour", (c["ok"], c["hour_left"]), (False, 0))
the_id = checked(text="counted")
request("POST", "/send", body={"id": the_id})
saved = json.load(real_open(STATE))["sends"]
check("each send is counted in the file", (saved[-1]["to"], saved[-1]["text"], saved[-1]["parts"]), ("W7XYZ", "counted", 1))
check("the file is the bridge's own, mode 0600", stat.S_IMODE(os.stat(STATE).st_mode), 0o600)

# A count that cannot be saved sends nothing.
real_save = br.Count.save


def no_save(self, sends_):
    raise OSError("full disk")


br.Count.save = no_save
n = len(sends())
a = js(request("POST", "/send", body={"id": checked(text="unsaved")}))
br.Count.save = real_save
check("a count that cannot be saved: nothing sent", (a["ok"], a["reason"], len(sends())),
      (False, "Not sent: the bridge could not save its count of the hour.", n))

# ---------------------------------------------------------------- never a traceback
real_poll = bridge.box.poll
bridge.box.poll = lambda: (_ for _ in ()).throw(RuntimeError("inner secret detail"))
r = request("GET", "/mailbox")
bridge.box.poll = real_poll
check("an error is 500 with plain words, never a traceback", (r[0], b"Traceback" in r[2], b"inner secret" in r[2]), (500, False, False))
check("and its log says the kind only", logs[-1].endswith("Error: RuntimeError in GET."), True)

# ---------------------------------------------------------------- listening, the key, the bind retry
for address, words in (("0.0.0.0", "Refused: the bridge never listens on every address."),
                       ("::", "Refused: the bridge never listens on every address."),
                       ("", "Refused: an empty address is not one address."),
                       ("100.101.1.2", "Refused: the bridge listens on the home address only, never the tailnet's."),
                       ("station", "Refused: station is not one address.")):
    check(f"never listens on {address or 'nothing'}", br.listen_refusal(address), words)
# Example addresses that are nobody's (TEST-NET-1): the station computer's and the page's server's.
LISTEN, ALLOW = "192.0.2.11", "192.0.2.12"
check("an example home address is allowed", br.listen_refusal(LISTEN), None)
MAIN = ["--key", KEYFILE, "--state", os.path.join(tmp, "main.json")]
said = []
check("main refuses every address before anything",
      br.main(["--listen", "0.0.0.0", "--allow", ALLOW] + MAIN, log=said.append, sleep=lambda s: None), 2)
check("in words", said, ["Refused: the bridge never listens on every address."])
said = []
check("a start without --listen fails", br.main(["--allow", ALLOW] + MAIN, log=said.append, sleep=lambda s: None), 2)
check("and says which is missing", said, ["Refused: give --listen ADDRESS, the station computer's address to listen on."])
said = []
check("a start without --allow fails", br.main(["--listen", LISTEN] + MAIN, log=said.append, sleep=lambda s: None), 2)
check("and says which is missing", said,
      ["Refused: give --allow ADDRESS, the page's server's address, the one requests may come from."])
said = []
check("a start with neither fails on --listen first", (br.main(MAIN, log=said.append, sleep=lambda s: None), said[:1]),
      (2, ["Refused: give --listen ADDRESS, the station computer's address to listen on."]))
check("no default address in the bridge, and the port's is 8010",
      (hasattr(br, "DEFAULT_LISTEN"), hasattr(br, "DEFAULT_ALLOW"), br.DEFAULT_PORT), (False, False, 8010))
check("the key is read from its file", br.read_key(KEYFILE), (KEY, None))
loose = os.path.join(tmp, "loose.key")
with real_open(loose, "w") as f:
    f.write(KEY_HEX + "\n")
os.chmod(loose, 0o640)
check("a key others can read is refused", br.read_key(loose)[1], f"Refused: the key file {loose} can be read by others. It must be mode 0400.")
check("a missing key is refused", br.read_key(os.path.join(tmp, "none.key"))[1],
      f"Refused: no key file at {os.path.join(tmp, 'none.key')}. Run aprs-bridge-setup.")
short = os.path.join(tmp, "short.key")
with real_open(short, "w") as f:
    f.write("abc\n")
os.chmod(short, 0o400)
check("a key that is not 64 hex is refused", br.read_key(short)[1], f"Refused: the key file {short} does not hold 64 hex characters.")
said, slept = [], []
nb = br.Bridge(PATHS, KEY, "127.0.0.1", os.path.join(tmp, "retry.json"), clock=lambda: clock[0], log=said.append)
check("an address not up yet: it retries, then exits 1 for the service to start it again",
      br.serve(nb, LISTEN, 8010, tries=3, wait=10, sleep=slept.append), 1)
check("it waited three times", slept, [10, 10, 10])
check("and said so twice, plainly", [x.split(" ", 2)[2].split(" (")[0] for x in said],
      [f"Waiting: cannot listen on {LISTEN} port 8010 yet", f"Fail: could not listen on {LISTEN} port 8010. The service will start it again."])

# ---------------------------------------------------------------- the setup script, with a stand-in systemctl
stub = os.path.join(tmp, "stub")
os.makedirs(stub)
with real_open(os.path.join(stub, "systemctl"), "w") as f:
    f.write('#!/bin/sh\necho "$*" >> "$HOME/calls"\n[ "$2" = is-active ] && echo active\nexit 0\n')
os.chmod(os.path.join(stub, "systemctl"), 0o755)
home = os.path.join(tmp, "home")
os.makedirs(home)
root = os.getuid() == 0
if root:
    os.chmod(tmp, 0o755)
    os.chmod(stub, 0o755)
    os.chown(home, 65534, 65534)


def as_user():
    if root:
        os.setgid(65534)
        os.setuid(65534)


def setup(*words, user=True):
    try:
        r = subprocess.run(["sh", os.path.join(TOP, "aprs-bridge-setup"), *words], capture_output=True, text=True, timeout=30,
                           env={"HOME": home, "PATH": stub + ":" + os.environ.get("PATH", "/usr/bin:/bin")},
                           preexec_fn=as_user if user else None)
        return r.returncode, r.stdout.splitlines()
    except subprocess.TimeoutExpired:
        check(f"aprs-bridge-setup {' '.join(words)} ended by itself", False, True)
        return None, []


def calls():
    try:
        return real_open(os.path.join(home, "calls")).read().splitlines()
    except OSError:
        return []


unit_text = real_open(os.path.join(TOP, "config", "aprs-bridge.service.example")).read()
unit_lines = [x for x in unit_text.splitlines() if x and not x.startswith("#")]
check("the unit restarts by itself, always, with no limit",
      ("Restart=always" in unit_lines, "StartLimitIntervalSec=0" in unit_lines), (True, True))
check("the unit's addresses are filled in by the setup, never written in it",
      [x for x in unit_lines if x.startswith("ExecStart=")],
      ["ExecStart=/usr/bin/python3 -I @HERE@/aprs-bridge.py --listen @LISTEN@ --port 8010 --allow @ALLOW@"])
hkey = os.path.join(home, ".config", "d750ctrl", "aprs-bridge.key")
hunit = os.path.join(home, ".config", "systemd", "user", "aprs-bridge.service")
ADDR = ("--listen", LISTEN, "--allow", ALLOW)
code, out = setup()
check("setup with no addresses and no unit: says what to type, changes nothing", (code, out), (2, [
    "Missing: --listen ADDRESS, the station computer's home address to listen on.",
    "Missing: --allow ADDRESS, the page's server's address, the one requests may come from.",
    "Type: aprs-bridge-setup --listen ADDRESS --allow ADDRESS",
    "Then the same with go at the end. Nothing changed."]))
code, out = setup("--listen", LISTEN, "go")
check("with only one address: names the other, changes nothing", (code, out[0], os.path.exists(hkey), calls()),
      (2, "Missing: --allow ADDRESS, the page's server's address, the one requests may come from.", False, []))
for word, bad, words in (("--listen", "0.0.0.0", "Refused: the bridge never listens on every address."),
                         ("--allow", "100.101.1.2", "Refused: the bridge listens on the home address only, never the tailnet's.")):
    args = ["--listen", LISTEN, "--allow", ALLOW, "go"]
    args[args.index(word) + 1] = bad
    code, out = setup(*args)
    check(f"setup checks {word} with the bridge's own rule before placing anything", (code, out, os.path.exists(hkey), calls()),
          (2, [f"{words} Given: {word} {bad}. Nothing changed."], False, []))
code, out = setup(*ADDR)
check("setup with the two addresses, without go: reports only", (code, out), (0, [
    f"Key: none yet; go makes one at {hkey}, mode 0400, and never shows it.",
    f"Unit: none yet; go places {hunit}, listening on {LISTEN}, for {ALLOW} only.",
    "Service: active.",
    "Nothing changed. To set up and start the bridge, run the same with go at the end."]))
check("and made nothing, and started nothing", (os.path.exists(hkey), os.path.exists(hunit), calls()),
      (False, False, ["--user is-active aprs-bridge.service"]))
code, out = setup(*ADDR, "go")
key_text = real_open(hkey).read() if os.path.exists(hkey) else ""
check("setup go: the key, mode 0400, 64 hex and a line end", (code, stat.S_IMODE(os.stat(hkey).st_mode) if key_text else None,
                                                           len(key_text), key_text[:64].strip("0123456789abcdef")), (0, 0o400, 65, ""))
check("never printed", any(key_text.strip() in x for x in out) if key_text else True, False)
want_unit = (real_open(os.path.join(TOP, "config", "aprs-bridge.service.example")).read()
             .replace("@HERE@", TOP).replace("@LISTEN@", LISTEN).replace("@ALLOW@", ALLOW))
check("the unit placed, with the folder and both addresses filled in", real_open(hunit).read() if os.path.exists(hunit) else None,
      want_unit)
check("the service started with systemctl --user", calls()[1:],
      ["--user daemon-reload", "--user enable --now aprs-bridge.service", "--user is-active aprs-bridge.service"])
check("its last line says active and where the log is", out[-1], "Service: active. Its log: journalctl --user -u aprs-bridge")
code, out = setup(*ADDR, "go")
check("run twice: the key and unit kept as they are", (code, out[:2], real_open(hkey).read() == key_text),
      (0, ["Key: in place, mode 0400. Not changed.", "Unit: in place, the same as these addresses make. Not changed."], True))
code, out = setup()
check("with a unit in place, the report needs no address", (code, out), (0, [
    "Key: in place, mode 0400. Not changed.", "Unit: in place. Not changed.", "Service: active.",
    "Nothing changed. To start the bridge, run: aprs-bridge-setup go"]))
code, out = setup("go")
check("and go needs none either, and never replaces the unit", (code, out[1], real_open(hunit).read() == want_unit),
      (0, "Unit: in place. Not changed.", True))
before_calls = len(calls())
code, out = setup("--listen", LISTEN, "--allow", "192.0.2.13", "go")
check("other addresses than the unit's: the unit is left as it is, and nothing is started",
      (code, out[1].startswith("Unit: "), "differs" in out[1], len(calls()) - before_calls, real_open(hunit).read() == want_unit),
      (1, True, True, 0, True))
check("a word other than go is refused", setup("now")[0], 2)
check("an address word without its address is refused", setup("--listen")[0], 2)
check("newkey with an address is refused", setup("newkey", "--listen", LISTEN)[0], 2)

# A new key: newkey reports only; newkey go keeps the old file beside it, makes a new one and restarts.
key_dir = os.path.dirname(hkey)
before_key = real_open(hkey).read()
code, out = setup("newkey")
check("newkey without go: reports only, and says what sending loses", (code, out[-1], sorted(os.listdir(key_dir)),
                                                                     "fails until the page's copy is placed again" in out[1]),
      (0, "Nothing changed.", ["aprs-bridge.key"], True))
n_calls = len(calls())
code, out = setup("newkey", "go")
kept = sorted(x for x in os.listdir(key_dir) if x.startswith("aprs-bridge.key.old-"))
new_key = real_open(hkey).read()
check("newkey go: the old key kept beside it, unchanged, under a new name",
      (code, len(kept), real_open(os.path.join(key_dir, kept[0])).read() if kept else None), (0, 1, before_key))
check("a new key, different, 64 hex, mode 0400, never shown",
      (new_key != before_key, len(new_key), stat.S_IMODE(os.stat(hkey).st_mode), any(new_key.strip() in x for x in out)),
      (True, 65, 0o400, False))
check("the old one keeps mode 0400", stat.S_IMODE(os.stat(os.path.join(key_dir, kept[0])).st_mode) if kept else None, 0o400)
check("the bridge restarted", calls()[n_calls:], ["--user restart aprs-bridge.service"])
check("and it says the page's copy must be placed again", out[-1],
      "Now place the page's copy again, with the server's script. Until then sending from the page fails.")
empty_home = os.path.join(tmp, "home2")
os.makedirs(empty_home)
if root:
    os.chown(empty_home, 65534, 65534)
real_home, home = home, empty_home
check("newkey go with no key yet changes nothing", setup("newkey", "go"), (1, ["Key: none yet, so there is nothing to replace. "
                                                                           "Run aprs-bridge-setup with go first."]))
home = real_home
if root:
    check("as root it refuses", setup("go", user=False), (1, ["Fail: run this as the station's own user, not as root."]))

# ---------------------------------------------------------------- no machine name and no home address
# This repository is public, and it holds no private name in any form. The names live in a local file that git
# ignores, tests/private-names.txt, one a line. Each is looked for in every file below, ignoring case, as written
# and again with . - , : and spaces taken out of both, so a name written another way is found too. A failure
# names only the file and the line. Without the file, as on GitHub, the check is skipped and says so.
PRIVATE_LIST = os.path.join(TOP, "tests", "private-names.txt")
SEPARATORS = str.maketrans("", "", ".-,: ")


def squeeze(text):
    return text.lower().translate(SEPARATORS)


MINE = ["aprs-bridge.py", "aprs-bridge", "aprs-bridge-setup", "config/aprs-bridge.service.example",
        "docs/aprs-bridge.md", "tests/aprs-bridge-test.py", "aprs-mail.py", "CHANGELOG.md", "docs/README.md",
        "docs/aprs-mail.md", "docs/repository-map.md", "docs/testing.md", ".github/workflows/tests.yml",
        # and every file of the bare-call acknowledgement in d750-aprs
        "d750-aprs.py", "aprschat.py", "config/aprs.conf.example", "docs/aprs.md", "docs/settings.md",
        "tests/d750-aprs-test.py", "tests/aprs-mail-test.py", "tests/aprschat-test.py"]
found = []
if os.path.exists(PRIVATE_LIST):
    terms = [t.strip().lower() for t in real_open(PRIVATE_LIST, encoding="utf-8-sig").read().splitlines() if t.strip()]
    squeezed = [squeeze(t) for t in terms if squeeze(t)]
    for name in MINE:
        for number, line in enumerate(real_open(os.path.join(TOP, name), encoding="utf-8").read().lower().splitlines(), 1):
            if any(t in line for t in terms) or any(t in squeeze(line) for t in squeezed):
                found.append(f"{name}: line {number}")
    check("no private name in any file of the bridge's", found, [])
else:
    print("Skipped: no private-names list here.")

# ---------------------------------------------------------------- what holds for everything above
check("the stand-in got only state, status and send", sorted({x.split(" ")[0] for x in every} - {"state", "status", "send"}), [])
check("no device path opened and no network reached", reached, [])
check("the passcode never left the bridge", any(b"12345" in x for x in bodies), False)
check("nor the settings' words", any(b"aprsis_pass" in x for x in bodies), False)
check("the key is never in a body or a log line", (any(KEY_HEX.encode() in x for x in bodies), any(KEY_HEX in x for x in logs)),
      (False, False))
check("no body is a traceback", any(b"Traceback" in x for x in bodies), False)

builtins.open, os.open, socket.socket = real_open, real_os_open, real_socket
import shutil
shutil.rmtree(tmp, ignore_errors=True)
print(f"{passed} passed, {failed} failed.")
sys.exit(1 if failed else 0)
