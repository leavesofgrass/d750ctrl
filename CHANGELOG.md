# Changelog

## Unreleased

- New in `d750 fixup`: `CHANNEL_B=NNN` in `fixup.conf` keeps band B on a memory channel, such as a
  packet BBS's. Fixup recalls the channel when band B is elsewhere, and warns without changing
  anything when the channel is not programmed. A refused recall no longer ends fixup's other
  checks. New units `config/d750-fixup.service.in` and `config/d750-fixup.timer` run fixup every 3
  minutes, so a restart of the radio is put right within minutes.
- New in d750-aprs: the setting `rf`, `on` by default; on, nothing changes. `rf = off` is APRS-IS
  only, for when another program owns the radio's TNC, such as a packet BBS on a simplex frequency.
  The TNC port is never opened, no KISS port is shared, no TNC reset goes through d750d, the
  digipeater stays off and nothing goes on the air; each sending path refuses on its own. Over
  APRS-IS the station keeps its beacon, its status message, messages in and out, acknowledgements,
  the message log and the ntfy notices. The APRS-IS login stays up whatever `igate` says. Transmit
  off still stops every APRS-IS line of the station's own. Any word but `on` is off. `status` says
  "TNC not used, rf is off"; `state` gains `"rf"`, capability still 1; aprs-mail's status says
  "Radio path: off, APRS-IS only."
- New in d750-aprs: the setting `beacon_freq`, empty by default. A frequency from 100 to 999.999
  MHz goes first in the beacon's comment as `FFF.FFFMHz` and a space, the APRS 1.2 format
  (chapter 19 of draft c, November 2024). With `symbol = /B`, "BBS or PBBS", the beacon can say
  where to find a BBS. Works with rf on too.
- d750-aprs reads `aprs.conf` with a byte-order mark allowed, reads `rf` however it is written (`RF`,
  or with `:`), and at every start says "RF is on" or "RF is off" with the word read, and a line for
  each line of the file that is not a known setting. `beacon_freq` refuses a leading zero.
- Tests: the public-name check holds no private name. It reads them from a local file that git
  ignores, `tests/private-names.txt`, and looks for each in every checked file, ignoring case, as
  written and again with `. - , :` and spaces taken out. A failure names only the file and the line.
  Without the file, as on GitHub, it says "Skipped: no private-names list here."

- New in d750-aprs: the setting `ack_bare_call`, off by default and off in
  `config/aprs.conf.example`. Off, nothing changes. On, every copy of a numbered message to the bare
  call (the station's call without its SSID) is acknowledged from the bare call, the address the
  sender used, under the same guards as other acknowledgements (`auto_ack`, transmit, a valid sender,
  the first minute and the clock, radio for radio and APRS-IS only for APRS-IS) and within the same
  caps of 10 a sender and 120 an hour. The source is worked out from the settings, never from the
  packet, and every other frame and line keeps the station's own call. The message's line and event
  are written after the acknowledgement is tried: "acknowledged by this station" with `acked_as`, or
  "not answered by this station" with the reason and `noack`. aprs-mail reads "Acknowledged by this
  station." for such a message, and aprschat's history keeps `acked_as`.
- New in d750-aprs: the engine remembers each frame it sends for 120 seconds, and the digipeater
  never repeats one of them heard back through another digipeater or echoed, whatever its source.
  The raw TX line shows the source actually used.

- New: `aprs-bridge`, the station's half of APRS messages on the roost's web page. A small web
  service, standard library only, on the station computer's home address and one port, for the
  page's server's address only; both addresses are given with `--listen` and `--allow`, with no default.
  Every request but `/health` is signed with HMAC-SHA256 over the method, path, time, a one-time
  nonce and the body, so the key never travels. `/mailbox` gives the messages, the stations heard and
  d750-aprs's state, cleaned and with listed fields only; `/check` says exactly what would go and gives
  a one-time id; `/send` sends what that id was made for, once. At most 3 parts a send, 10 sends a
  minute and 60 parts an hour, counted in a file; the same message within 10 minutes only with
  `again`; one send at a time, 429 at once. It cannot touch transmit, the settings, the radio or the
  KISS port. `aprs-bridge-setup --listen ADDRESS --allow ADDRESS` makes its key (mode 0400, never
  shown), places the user unit `config/aprs-bridge.service.example` with the two addresses and starts
  it, reporting only until `go`. New test
  `tests/aprs-bridge-test.py`, run by the workflow. The bridge builds the mailbox's `Mailbox`.
- Changed in aprs-bridge, after the safety review: a refused repeat says `repeat`, `first_at` and
  `first_ok`; `/mailbox` asks the engine's state once and says "The engine does not answer." apart from
  "Cannot reach the engine."; a send takes no read lock and is handed to the engine within 3 seconds or
  not sent; the stations heard are kept between reads; `aprs-bridge-setup newkey go` makes a new key and
  keeps the old file; a refused character is named. In aprs-mail.py, the reading of one packet-log line
  moved into `rx_station()`, shared with the bridge; the mailbox does the same as before.

- Fixed: d750-aprs's clients said the engine was not running when it was. In a one-command SSH
  session there is no `XDG_RUNTIME_DIR`, so aprs-mail, aprschat and the d750-aprs client commands
  looked for the socket in `~/.cache`. One function now works out the runtime folder for every
  program: `XDG_RUNTIME_DIR` when set, else `/run/user/UID` when it exists and is yours, else
  `~/.cache`. A client that cannot connect no longer says the engine is stopped: it says "Cannot
  reach the engine.", the socket it looked at, and "Check: systemctl --user status d750-aprs". The
  mailbox's opening, its status and its refusal to send say the same.

- Changed in d750-aprs: an acknowledgement goes out only for a message to this exact call, SSID
  included, to a sender with a valid call, with the new `auto_ack` on, at most 10 an hour to one
  sender and 120 in all. A message that came by APRS-IS is acknowledged by APRS-IS only; with the
  link down, not at all (it used to fall back to the radio). A message to the bare call is logged and
  noticed, never acknowledged (with `ack_bare_call` off, the default; see above); one heard for another of your SSIDs is written to the history, never
  acknowledged or noticed.
- Changed in d750-aprs: `send` with transmit off is refused, "Not queued: transmit is off.", and
  nothing is queued for later (it used to wait). Also refused: a destination that is not a call sign
  or is this station's exact or bare call, and past 60 messages an hour, counted by the wall clock
  and by the running process both.
- New in d750-aprs: the waiting messages are kept in `aprs-outbox.json`, written whole and synced,
  under a lock that lets only one daemon run. A file that cannot be read is kept aside as `.bad`,
  and new messages are refused for an hour. Nothing of the station's own goes out in the first 60
  seconds after a start, or while the clock reads earlier than the saved state. No try starts later
  than 30 minutes after a message was queued; the parts of a long message expire and fail together.
  When the radio tries are spent, or the TNC has been down 60 seconds, a message goes by APRS-IS,
  3 tries, and never back to the radio. An acknowledgement must match the sender and the number.
- New in d750-aprs: `auto_ack` (`d750-aprs auto_ack on|off`), the read-only `state` command, and
  " Auto ack on." at the end of the status sentence. The socket's `transmit` and `auto_ack` save
  to `aprs.conf`. Control characters from the air are written as spaces in the logs. Message
  notices are at most 20 an hour. Each `sent` event says `of` and `via`, and aprschat reads them.
- Changed in d750-aprs, after the safety review: `transmit off` and `auto_ack off` on the command
  line tell the daemon first and then save, and say plainly when the save fails. Transmit off also
  holds back the status message's APRS-IS copy and the beacon's APRS-IS fallback, and expires every
  waiting message, with the count in the reply. A send whose save fails is not queued. Every
  subcommand waits at most 15 seconds for the daemon. An error in the timer loop is logged once and
  sent as one notice, and beacons, expiry and heartbeats go on. Outbox entries are checked on load
  as a send is; one that fails is expired and never sent.
- Changed: one `valid_call` for d750-aprs, aprschat and aprs-mail: ASCII only, SSID 1 to 15 with no
  leading zero, N0CALL and bulletin names refused.
- New: `aprs-mail`, the APRS mailbox, line by line like a BBS, for a screen reader and a Braille
  display over SSH. Reading needs nothing new; sending stays locked until d750-aprs answers
  `state`, and needs a terminal, a preview and a typed `yes`. New test `tests/aprs-mail-test.py`,
  run by the workflow.
- New in aprs-mail: a numbered menu (1 to 9, and 0 to quit), the prompt "Mail, choice:", and an
  opening that names the station, counts the messages ("No messages yet." when there are none) and
  says "Sending is on." or "Reading only." with the reason. After every command one line says what
  to do next; right after a list, a number reads that message. Choices 3, 5 and 6 ask for what they
  need, one question a line; Enter alone or `q` cancels. The help is in the program, ten lines a
  page. Sending is unchanged: the guided send refuses before it asks anything when it could not go,
  and then shows the same preview, flushes the same way and needs the same `yes`. The page
  `docs/aprs-mail.md` is now a how-to, with a first session shown as it reads.
- Changed in aprs-mail, after its review: the opening ends "Type a number, then Enter." before the
  menu, and the prompt is "Mail, choice: " with a space for the answer. A page of a list ends with
  one line, "Type a message number, more, or m." Every cancel reads "Cancelled. Nothing was sent."
  (plain "Cancelled." where nothing was being sent), and `m` or `menu` at any question cancels and
  prints the menu, never taken as a call sign or a text. Numbers are read in ASCII digits only; a
  character such as a superscript two gets a plain line instead of ending the session. The test now
  proves a guided reply needs the typed `yes`, and every wait on a program it starts has a time
  limit, stops the program and fails.

- Changed: d750d's command port refuses a whole line that holds anything but letters, digits, the
  space and `, . - / +` (a carriage return inside a line, a semicolon and every control character
  among them), a line that starts with a digit, and a line over 512 characters, each with its own ERR
  words. It judges a command by its first two characters, whatever follows, so `TX0` is refused as
  `TX` is. Its own words act only alone and in small letters. The refusal of keying now reads
  `ERR TX is not allowed on this port`. The rigctl port refuses a line with a control character or
  over 512 characters, takes the PTT values 0 to 3 only, and refuses a frequency or a level that is
  not a finite number.
- Changed: while PTT is locked, d750d also refuses turning VOX on, putting the TNC into APRS or KISS
  mode, and any change to the beacon method. So while locked, d750-aprs cannot put the TNC back in
  KISS mode after the radio restarts, and `d750 tnc kiss` and `d750 fixup` are refused too. The lock
  does not stop KISS frames sent through a TNC already in KISS mode.
- Changed: `lock` always sends the unkey and checks the answer. When the radio does not confirm, it
  answers "OK locked; the radio did not say it is receiving", the lock still holds, and the rig screen
  says "Locked. The radio did not confirm RX." An unkey counts only when the radio confirms it, so
  the watchdog tries again.
- Fixed: `d750 -n lock`, `-n unlock`, `-n ptt off` and `-n raw` sent their command. They now send
  nothing. `d750 lock` and `d750 unlock` exit 1 on an ERR answer.
- Fixed in the rig screen: keys typed just before Ctrl+C or Ctrl+backslash are kept and acted on,
  so an unkey typed just ahead of Ctrl+C still unkeys. Ctrl+backslash puts the terminal back. Unkey
  and lock act at any window size. The message row says "PTT is no longer locked." when the lock goes
  away without this screen's unlock. A second paste whose start mark the link cuts, right after a
  paste, is no longer keys. A daemon word typed at the raw line goes in small letters.
- New test: `tests/d750d-test.py`, the daemon's line rules through its own ports against the
  simulator, run by the workflow. The simulator can record every line it receives (`--record`), and
  `tests/tests.sh` uses that to check refused lines reach it not at all.

- The rig screen has three views: the face (both bands, wide at 80 columns or more, stacked under that), a
  list with one control on each row, built for speech and Braille, and a compact view of three rows. Start
  in one with `--view NAME` or `view = NAME`; capital V goes to the next. Leaving the list asks first. A
  window too small for a view says so in one row.
- New settings: `view`, `theme` (dark, blue or mono), `digits` (big or plain), `live_meters` (here it sets
  how often the busy lamps are read, by view) and `announce` (message or cursor). New options `--view`,
  `--theme` and `--digits`. The environment variable `D750_XARA_PORT` names the port the CQ frame goes to,
  8300 by default.
- Keys can be changed in a `[keys]` section of d750ctrl.conf, with up to 4 keys for an action. Ctrl+C,
  Ctrl+L, Escape, the digits and the period never change, and y and n are never given to an action.
  `unkey` and `lock` always keep a key.
- `d750ctrl --check` prints the settings in force, what it skipped, and every key, as plain lines, and
  exits. It needs no daemon and no terminal.
- Changed: the CQ or beacon frame takes two questions. `c` shows "Frame: c CQ, b beacon, n no", the second
  key chooses, and only `y` sends. Pressing `c` twice used to send; now it sends nothing.
- Changed: an SSTV or RTTY send asks "y or n" last, after the values. The last Enter used to send. Both
  the frame and the sends are refused while PTT is locked, and the frame while `mycall` is empty or N0CALL.
- Changed: capital L asks "Unlock PTT? y or n" before it unlocks. A raw command can no longer lock or
  unlock, or send the daemon's own words quit and reconnect, and refuses more words that key or move the
  radio. The first two letters decide.
- Changed: a question takes no answer in its first half second. A key that comes too soon is dropped, the
  question stays, and the message row says "Too fast. Answer again." A stream of keys, such as a paste,
  never answers a question, and keys typed ahead of a question, or right after Enter ends a typing line, are
  thrown away, except the keys of unkey and lock.
- New: bracketed paste. The screen asks the terminal to mark pastes: on at start, off on every way out and
  while a tool has the terminal. A marked paste is never keys. In a typing line it is text (line ends become
  spaces, Enter still applies, and the message row says "Pasted 14 characters. Enter applies."); anywhere
  else it is dropped ("A paste was dropped."). It never answers a question, presses Enter or changes the
  radio. A key that comes inside or right after a paste can only unkey, or lock when PTT is not locked;
  Escape ends a paste that hangs, and while one is open the message row says "A paste is open. Escape
  ends it." After a paste no key acts for half a second (two seconds after an Escape, never more than
  five): a key in that time is dropped and the message row says "A key after a paste was dropped." What
  is left: a marked paste can only add text to a typing line, unkey, or lock; beyond that it takes a
  link that stalls inside a paste for more than a second or two. A terminal that sends no marks pastes
  as keys, and then the half second and the dropping of keys typed ahead still stand.
- Changed: the keys of unkey and lock act in help, in the memory list and at every question. Each goes on a
  connection of its own and never waits behind a read, and a lock that fails is tried once more. A frame or
  a send is refused while the lock state is not known ("PTT state not read. Nothing sent."). Every way out
  of the screen waits up to two seconds for an unkey or a lock that is still out, and says "Warn: unkey not
  confirmed." or "Warn: lock not confirmed." when it was not answered.
- Changed: a raw command may not turn VOX on or change the TNC. A `D750_XARA_PORT` that is not a number
  refuses the frame and never falls back to 8300.
- The stacked face and the compact view say "Active." on the active band. Help rows and `--check` say
  "capital Q" and the like, so that Q and q do not sound alike, and `--help` lists the steps.
- Changed: messages no longer start with the time, and the daemon's state line no longer shows on the
  message row. The first row says the status in words. The terminal's cursor is shown, and moves only when
  the focus moves. The command log keeps the memory reads out.
- Changed: `--plain` is now named `--no-tmux`, and the old name still works. `--ascii` now means
  `--digits plain`: no large digits. The escape delay is 100 milliseconds, and a broken key sequence is
  dropped and said.
- The rig screen's code moved into the folder `d750ui/`, and `d750ctrl` is a launcher of a few lines. Three
  tests with no terminal were added or reshaped: `tests/keymap-test.py`, `tests/screen-model-test.py` and
  `tests/d750ctrl-test.py`, with `tests/fakedaemon.py` and `tests/showframe.py` beside them. The workflow runs
  them. No view has been tried with speech or Braille yet.
- New pages: choosing a view, the list, the face, the compact view and the keys.

- The README has an honorable mention of the kenwood project, Rust libraries for Kenwood radios with one for
  the TM-D750.
- A tidier top folder. The tests and the pretend radio are in tests/, and the settings examples, the service
  templates and the udev rule are in config/. No program moved, so nothing installed changes: links and
  services keep working after a pull, with no need to run the installer again.
- The rig screen, the RTTY modem and radiogram still said MIT in their own headers and help text. They now say
  GPL-2.0-or-later, as the project does. The README's License section no longer mentions the old license.
- The README and the docs say plainly that VARA is proprietary and not free software, that none of it is
  included, and that this project neither endorses VARA, VarAC or Kenwood nor is endorsed by them.
- The README is much shorter. What left it is in the docs: the first five minutes are on the quick start
  page, and the license, the names and the thanks are on a page of their own.

## 0.2.0-alpha.1, Tuesday, November 17, 2026

- License: GNU General Public License, version 2 or later, from this change on. Version 0.1.0 and everything
  published before it stays available under the MIT license.
- Documentation: a short README with a quick start, and a docs folder with a page for each tool, a settings
  reference, radio setup, a glossary, recipes, troubleshooting, a page on what has and has not been tested, and a
  reference to the radio as a computer sees it. "Try it without a radio" runs the tools against the pretend radio.
- Fixed: `d750-sstv tx` and `d750-rtty tx` keyed the radio and unkeyed it a few milliseconds later. The keyer
  closed its connection after keying, and d750d unkeys when a keying client disconnects. The keyer now holds one
  connection for the whole transmission. Checked against the pretend radio; both modes were also sent
  and decoded in a closed loop over a virtual sound device. Not yet confirmed on the air.
- Fixed: `d750 raw`, `d750 tnc off` and `d750 tnc aprs` exited 1 on success, and `d750 vara status` did with no
  log yet. `d750 ptt off` now exits 1 when the radio does not confirm the unkey, and `d750 level` when it
  recorded nothing.
- `d750 help` is one verb per line, each line 80 characters or fewer, for speech and Braille. `d750 vox on` and
  `d750 vox off` answer `VOX: on` and `VOX: off`. `d750 doctor` shows the radio's firmware and type. The note
  after `d750 tnc kiss` names the TNC's USB port and no longer says Bluetooth.
- A new test, output-rules-test.py, holds what the verbs print to written rules: plain text, line length, exit
  codes, failures that say so, the answer first, on and off, and dry runs that change nothing.
- install.sh links d750-power, writes the d750-aprs service without starting it, and writes aprs.conf, owner only,
  when it is missing.
- Station tools, in station/, with an installer of their own: `station` (raise and lower services, from a
  settings file), `notify` (ntfy notices, token in a settings file), `radiogram`, `d750d-kuma`, `xara-wait-audio`,
  `xara-radio-pair` and `mode-listen`. Two new tests cover `station` and `notify`.
- extras/d750-ptt.py: the first keying program, kept for reference. Never run it beside d750d.
- The tests run on Ubuntu, Debian, Fedora and Arch on GitHub.
- The comment in the udev rule file named the two sockets the wrong way round; the rules were right.
- `d750 probe` no longer sends BE, and d750d refuses it on the command port. Another project reports that BE sends
  an APRS beacon when the TNC is in APRS mode with the manual beacon method, so a read-only probe must not send it.
- Restart notices say only what is known. The "not transmitting" alert went out after nearly every restart,
  true or not, because an iGate here carries the beacon only now and then. Now each restart gives one
  notice with the day's count and the time since the last one, kept in aprs.json; two drops within 2
  minutes are one restart. The TNC reset runs after every return, before the check beacon, and once more a
  minute later if the radio does not confirm it. The first packet heard after a restart is said, and so is
  nothing heard for deaf_minutes (90). A beacon an iGate carries after a restart is good news on ntfy; none
  carrying it is a log line, never an alarm, a reset or a power cycle. The "not transmitting", "power
  cycled by the station computer" and "sending again" notices are gone; nothing runs power_cycle_cmd until a real
  transmit check exists. 53 new checks, 8 old ones replaced; 182 in all.
- The radio switched off is no longer an alarm: with the radio gone from USB, d750-aprs reports its Kuma
  monitors up as "radio off", and the USB alert goes out only when the radio comes back within 3 minutes, a
  restart. The check beacon still follows every return. 4 new checks; 137 in all.
- KISS settings (TX delay 300 ms, persistence 255, slot time 100 ms, half duplex) sent to the TNC on every connect,
  and a TNC reset before any power cycle: after a brownout restart the TNC took commands but sent nothing until
  they were set again, which a power cycle had not fixed. 3 new checks; 133 in all.
- A status message: status in aprs.conf every 6 hours, on the air and to APRS-IS; `d750-aprs announce` sends
  it now. It replaced a test status that had stayed on aprs.fi. 5 new checks; 130 in all.
- Unattended recovery: after the TNC port returns, a check beacon watched on APRS-IS; when the radio is not
  sending, power_cycle_cmd once in 30 minutes, never while keyed, with ntfy alerts at each step. d750-power and
  relay/d750-relay.ino: a fail-safe relay on the Leonardo, normally closed, never off for more than 60 s.
  7 new checks; 125 in all.
- aprschat: APRS messages from the terminal, a curses screen in xarachat's manner and a line mode, through
  d750-aprs. d750-aprs now keeps a message history (messages.jsonl), sends long messages in parts, takes
  messages for this station from APRS-IS with a g/ filter on the iGate login, and acknowledges each the
  way it came. install.sh links d750-aprs and aprschat into ~/.local/bin. 11 new checks in d750-aprs-test.py
  (118), 18 in aprschat-test.py.
- d750-aprs reports to Uptime Kuma through push URLs in ~/.config/kuma-push-url-aprs-*: the TNC and the iGate
  every 5 minutes, a packet heard, and a beacon an iGate carried. With notify = on, ntfy notices for APRS
  messages to this station (topic aprs), messages that failed, and the TNC port dropping (alerts). Kuma's
  quick port checks on 8001 are no longer logged as KISS programs. 5 new checks; 107 in all.
- d750-aprs is an APRS digipeater when asked: `d750-aprs digi fillin` for WIDE1-1, our call and aliases,
  `d750-aprs digi wide` also for WIDEn-N up to digi_max_hops, with our call traced into the path. Duplicate
  check, never its own or twice, at most 20 a minute, an optional viscous delay for fill-in, and only with
  transmitting on. Off by default. 26 new checks; 102 in all.
- d750-aprs: APRS through the TM-D750's TNC in KISS mode, as a user service. Every packet as one plain line
  with distance and direction from home and how it was heard; the home beacon on a timer; APRS messages sent
  with retries and acknowledged when received; the TNC shared on KISS TCP port 8001. Nothing transmits until
  `d750-aprs transmit on`. 53 offline checks in d750-aprs-test.py.
- The TNC's USB layout, found by listening: menu 983 on USB (Main Unit) puts KISS on the base unit's port,
  menu 984 on USB (Panel) puts the APRS mode's packet text on the control head's port beside CAT. d750-aprs
  raises DTR and RTS (tnc_lines = low holds them low) and counts the bytes from the TNC in its status line.
- d750-aprs is a receive-only iGate when asked: `d750-aprs igate on` passes what the radio hears to APRS-IS
  (noam.aprs2.net by default) by the usual rules, with the passcode in aprsis_pass. It reconnects by itself,
  says problems once, and shows the server and the count gated in its status line. 12 new checks.
- After each beacon, d750-aprs watches APRS-IS for 60 seconds and says which iGate carried it; with
  aprsis_beacon = fallback, the default, it sends the beacon to APRS-IS directly when no iGate did.
  The watch has its own read-only login, because APRS-IS never sends a client the packets of its own login
  call; with the filter on the iGate login every beacon looked missed and was sent a second time.
- d750-aprs says when the TNC port drops and returns that a radio restarted by itself may need a power
  cycle before it transmits again, and says so too after two beacons in a row that reach no iGate.
- d750-aprs keeps the time of its last beacon, so a restart no longer sends an extra one, and its settings
  writer keeps aprs.conf owner only (mode 600): the file holds the exact home position.
- udev: the control head's port (2166:9030) is /dev/d750-cat and the base unit's (2166:9032) /dev/d750-tnc. The
  rules file had them the other way round; the working system rule was already this way.
- VarAC as an option: o opens xarachat with VarAC's framing on, in the varac window, or openslot when the
  settings say varac = openslot; x and o share one xarachat and jump to each other's window. c offers a
  VarAC CQ frame or a beacon frame; d750 vara cq and d750 vara beacon do the same from the command line,
  with the call from the settings instead of a fixed one.
- d750d speaks enough of hamlib's NET rigctl protocol for WSJT-X, fldigi, GridTracker, OpenSlot and hamlib's own
  rigctl: the chk_vfo and dump_state handshake, f F m M v V t T s S l L, get_vfo_info, get_powerstat,
  get_lock_mode, the long command names and the extended reply form. Before, only T (PTT) was answered and
  hamlib's client gave up at chk_vfo. VFOA is band A, VFOB band B, the current VFO the transmit band; modes FM,
  FMN, AM, DSTAR; levels STRENGTH, RAWSTR, RFPOWER, SQL. 15 new checks in tests.sh use hamlib's client.
- d750ctrl: o opens openslot --tui, the VarAC-compatible chat client, in a window named varac, next to x for
  xarachat; F9 comes back to the rig screen and Ctrl-Q in openslot closes its window. openslot reads
  ~/.config/openslot/config.toml, with the xara modem on 8300 and rig_backend = "none" until d750d speaks the
  full rigctld handshake.
- d750d's log is small again: 44 to 516 MB a day becomes 76 to 215 kB. Reads on 4533 that the radio answers
  are no longer logged; sets, refusals, errors, keying, the port opening and closing, and bytes sent unasked
  still are. The same error again, as on every poll while /dev/d750-cat was missing, is logged once and then
  counted, one line a minute. Each APRS packet line on the CAT port is one log line. D750_LOG_ALL=1 logs every
  exchange. 15 new checks in tests.sh.
- d750ctrl reads everything every 2 seconds, the busy flags of both bands every second, and the radio again at
  once after a change from the screen: about 10 CAT commands a second instead of about 29. Settings
  status_seconds and busy_seconds. 4 new checks in d750ctrl-test.py.

## 0.1.0, Sunday, November 8, 2026

First release.

- d750d, the port daemon: the only process that opens the radio's serial port. The rigctld protocol on 4532 for
  xara and hamlib-aware programs, one Kenwood command per line on 4533, raw TX and RX keying in about 30 ms, a
  30 second watchdog, unkey on client loss, a log of every exchange.
- d750, the verbs: status, freq, band, mode, squelch, power, busy, watch, tnc, vara, fixup, mem, gps, vox, clock,
  level, record, ptt off, doctor, probe, log, lock, unlock, raw; -n shows what would be sent.
- d750ctrl, the screen: both bands, big digits, tuning, squelch, power, mode, VFO or memory, a memory browser, TNC,
  GPS output, PTT lock, CQ frame, clock, raw CAT, a CAT log. Inside tmux each tool gets a window of its own: x
  xarachat, r radiogram, S SSTV, R RTTY; F9 back to the rig screen, F12 next window.
- d750-sstv and d750-rtty: pictures and Baudot text through the radio's sound card, keyed through d750d, with
  rttymodem.py written here.
- probe.py asks the radio which commands it answers; udev rule and install scripts; d750ctrl.conf for the
  station's own details, nothing of them in the repository.
- A simulator and tests: 46 verb checks, 18 screen checks, RTTY and SSTV round trips over a virtual sink.
- Mode codes as the TM-D750 accepts them, confirmed on the radio: 0 FM, 1 NFM, 2 AM, 3 DV.
