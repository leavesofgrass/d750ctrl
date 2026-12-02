# aprs-bridge: APRS messages for the roost's web page

## What it is for

`aprs-bridge` is the station computer's half of APRS messaging on the roost, the web dashboard. It is a
small web service with one client, the roost's page on the server: the page reads the station's messages
and stations heard through it, and sends a message through it. The page is the other half and lives on the
server.

The bridge shares the mailbox's code: it builds the same `Mailbox` that [aprs-mail](aprs-mail.md) uses, to
read the message history and the packet logs, to check a call sign and a text, and to read d750-aprs's
sending state. It talks to d750-aprs on its control socket, as the mailbox does.

## What it can and cannot do

It can:

- give the page the messages in and out, the stations heard in the last day, and d750-aprs's state;
- check a call sign and a text, and say exactly what would go;
- ask d750-aprs to send one checked message, once.

It cannot:

- turn transmit on or off, change any setting, or touch the radio or the KISS port. It has no route for
  any of these, and it opens no radio port;
- get around d750-aprs's own rules. The hour's cap, the expiry, the retries and transmit off are the
  engine's, and they apply to the bridge as to everything else;
- show the settings file, which holds the APRS-IS passcode, or a program error. It answers only the
  fields listed below.

It listens on one address and one port, set on its command line: `--listen`, the station computer's
home address, and `--port`, 8010 unless given. It never listens on every address or on the tailnet.
It takes requests only from the page's server's address, `--allow`, read from the connection itself.
`--listen` and `--allow` have no default: a start without either fails with a line that says which is
missing.

## How sending is kept safe

- **A signed request.** Every request but `/health` is signed with a shared key that never travels. A
  request with a bad signature, a time more than 60 seconds off, or a nonce already used gets 403 and
  nothing else.
- **Two steps.** `/check` cleans and checks the message and says exactly what would go. It sends nothing.
  It gives a one-time id, good for 5 minutes. `/send` takes only that id, and sends what it was made for,
  once. The same id again sends nothing and gives the first answer.
- **Checked again.** Just before it sends, the bridge checks the call sign, the text, the engine's
  state and its limits again.
- **No double sends.** The same call and text within 10 minutes is refused, with the earlier result,
  unless the request says `again`. One the engine refused, or that never reached it, does not count.
  The refusal says it is a repeat, so the page never mistakes it for this press's result.
- **A send never waits behind a read.** It takes no lock that a read holds. It is handed to d750-aprs
  within 3 seconds of the request, or it is refused as not sent.
- **Limits of its own.** At most 3 parts a send, 10 sends a minute and 60 parts an hour. It keeps that
  count in a file, so a restart does not reset it. A count file that cannot be read counts as a full hour.
  One send at a time: a second while one is in hand gets 429 at once, and never waits.
- **Honest answers.** When d750-aprs does not answer in 8 seconds, the answer says the message may be
  queued, never that it was not sent. When the socket cannot be reached, it says "cannot reach the
  engine", the socket it looked at, and "Check: systemctl --user status d750-aprs".

The mailbox's rule that sending needs a terminal does not apply to the bridge. The bridge is its own way
to send, for the web page, with its own two steps.

## Install it

On the station computer, as your own user, with no root. Update the repository first. You need two
addresses: the station computer's home address, for the bridge to listen on, and the page's server's
address, the one requests come from. The examples here use 192.0.2.11 and 192.0.2.12, which are nobody's;
put your own in their place. Run the setup script once to see what it would do. It changes nothing:

```sh
~/d750ctrl/aprs-bridge-setup --listen 192.0.2.11 --allow 192.0.2.12
```

Then run the same with the word `go` at the end. It makes the key file if there is none, places the
user unit with the two addresses in it, and starts the service:

```sh
~/d750ctrl/aprs-bridge-setup --listen 192.0.2.11 --allow 192.0.2.12 go
```

Without the two addresses, and with no unit in place yet, it says what to type and changes nothing.
Each address is checked with the bridge's own rule before anything is placed: one address, never every
address, never the tailnet's. Once the unit is in place, `aprs-bridge-setup go` needs neither address.

- The key file is `~/.config/d750ctrl/aprs-bridge.key`, mode 0400: 64 hex characters, made by Python's
  `secrets` module. The script never shows it.
- The unit is `~/.config/systemd/user/aprs-bridge.service`, made from
  `config/aprs-bridge.service.example`. It restarts the bridge whenever it stops, without a limit. While
  the home address is not up yet, the bridge tries every 10 seconds for 5 minutes, then stops, and the
  service starts it again.
- Running the script again is safe: it never replaces a key or a unit that is there. Given addresses
  that would make a different unit, it leaves the unit as it is, and nothing is started.

Starting the bridge lets the page ask d750-aprs to send. That is the station owner's step: run the
script yourself.

The server's copy of the key is placed by its own script, which never prints it. The page's
documentation covers that half.

## Make a new key

```sh
~/d750ctrl/aprs-bridge-setup newkey
~/d750ctrl/aprs-bridge-setup newkey go
```

The first only reports. The second keeps the old key file beside the new one, as
`aprs-bridge.key.old-DATE-TIME` (it never deletes it), makes a new key, mode 0400, never shown, and
restarts the bridge. Then place the server's copy again with its script. Sending from the page fails
between the two steps, and works again once the server has the new copy.

The user service keeps running after you log out only when lingering is on for your user, as it must
already be for d750-aprs.

## Stop it

```sh
systemctl --user stop aprs-bridge
```

To keep it from starting again at the next boot:

```sh
systemctl --user disable aprs-bridge
```

Stopping the bridge stops the page from sending and from reading the station's messages. Nothing else
changes; d750-aprs goes on.

## Its log

```sh
journalctl --user -u aprs-bridge
```

The bridge writes one line per send, with the time, the destination and the result, and one line per
refused request, with the source address. It never logs the key, a signature or a header. An error inside
the bridge is one line that names its kind; the page gets plain words.

## The interface, for the page

Every request but `/health` carries the header `X-Bridge-Auth: v1 TIME NONCE MAC`.

- `TIME` is seconds since 1970, as a whole number, within 60 seconds of the bridge's clock.
- `NONCE` is 16 random bytes as 32 lowercase hex characters. Each is taken once in 5 minutes.
- `MAC` is the lowercase hex HMAC-SHA256 of six lines joined by a line feed, with no line feed after
  the last: `v1`, the method in capitals, the path with its query exactly as sent, `TIME`, `NONCE`, and
  the lowercase hex SHA-256 of the body (of nothing for a GET).
- The key is the 32 bytes that the 64 hex characters of the key file stand for.

A POST carries `Content-Type: application/json` and a body of at most 2048 bytes. Anything else gets
a bare status: 403 for the address or the signature, 404 for another path, 411, 413 or 415 for the
body, 400 for a body that is not what the route takes. There is no OPTIONS and no CORS.

- `GET /health`: the text `ok`. No key needed, from the page's address only.
- `GET /mailbox`, or `GET /mailbox?since=T`: JSON with `read_at`; `engine` (`reachable`, `sending`,
  `reason`, `transmit`, `auto_ack`, `tnc`, `starting`, `clock_ok`, `igate`, `hour_used`, `hour_cap`);
  `messages`, the last 500 rows, oldest first, one a message (`dir`, `call`, `to`, `text`, `id`, `t`,
  `via`, `state`, `tries`, `of`); and `heard`, from the last day's files, nearest first (`call`,
  `miles`, `direction`, `t`, `how`). A field that cannot be read is `null`. Text from the air is cleaned
  of escape codes and of control, format and private-use characters. The engine's state is asked once.
  `engine.reason` says which thing is the matter: "Cannot reach the engine." with the socket and what to
  check, when the socket cannot be reached; "The engine does not answer." with what to check, when it
  took the connection and gave no answer in 3 seconds (then `reachable` is false); or the reason it
  would not take a send, such as "Not sent: transmit is off." The stations heard are kept between
  reads: a log file is read again only from where the last read stopped.
- `POST /check` with `{"to", "text"}`: `{"ok", "reason", "to", "text", "parts", "replaced", "id",
  "expires", "hour_left"}`. CR and LF become one space first. `text` and `parts` are exactly what would
  go; `replaced` lists the characters the message format replaces (`|` as `/`, `~` as `-`, `{` as `(`).
  `id` and `expires` are set only when `ok` is true. Nothing is sent.
- `POST /send` with `{"id"}`, and `"again": true` to repeat a message on purpose: `{"ok", "reply",
  "numbers", "may_be_queued", "reason"}`. `reply` is d750-aprs's own words, such as "Queued as 12.";
  `numbers` are its message numbers.
- A refused repeat: when the same call and text went, or may have gone, in the last 10 minutes and
  `again` is not true, nothing is sent, and the answer adds three fields: `"repeat": true`,
  `"first_at"`, the time the first one was handed to d750-aprs, in seconds since 1970, and
  `"first_ok"`, whether that first one was queued. `ok` is false. `reply`, `numbers` and
  `may_be_queued` are the first one's, not this press's. `reason` begins "Not sent now: the same
  message to CALL went N minutes ago." Only a repeat carries these three fields.
- A refused character is named in `reason`: "Not sent: the character X cannot be sent.", for the first
  one found. A control character is named in words, such as "tab" or "escape".

A nonce is remembered in memory only. A request replayed to a bridge that has just started, within its
60 seconds, can make a one-time id that nobody learns; nothing can be sent with it, since the id is
only in the answer to that request. This is recorded and left as it is.

## When something goes wrong

- **You see:** in the log, "Refused: a request without a good signature, from ADDRESS."
  - **Why:** the page's key differs from this one, or the two clocks are more than 60 seconds apart.
  - **What to do:** check both clocks, then copy the key to the server again with its script.

- **You see:** in the log, "Refused: an address that is not the page's, from ADDRESS."
  - **Why:** the request came from another address than the one on the unit's `--allow`.
  - **What to do:** if ADDRESS is the server's, put it on the unit's command line, then
    `systemctl --user daemon-reload` and `systemctl --user restart aprs-bridge`.

- **You see:** "Waiting: cannot listen on ADDRESS port 8010 yet."
  - **Why:** the home address is not up yet, or another program holds the port.
  - **What to do:** usually nothing; it tries again. If it goes on, check the address with `ip -4 addr`.

## See also

- [aprs-mail](aprs-mail.md)
- [d750-aprs](aprs.md)
- [Testing](testing.md)
