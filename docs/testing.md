# Testing: for people who change the code

## What it is for

The project's tests prove the tools work without a radio. They run against a simulator, a pretend
TM-D750 that answers Kenwood commands on a pseudo terminal, so nothing here needs your radio, and
**no test ever keys a radio**. This page is for people who change the code. If you only want to try
the tools without a radio, see [Try it without a radio](try-without-a-radio.md).

## Before you start

- A Linux computer with `python3`, `bash`, and the project cloned.
- `pyserial` for Python (the test daemon uses it), `nc` (netcat), and Hamlib's `rigctl`. On Debian
  or Ubuntu the packages are `python3-serial`, `netcat-openbsd` and `libhamlib-utils`. The packages
  for Fedora and Arch are listed in [Install](install.md), under "Other distributions".
- The `d750` command on your PATH for `tests/tests.sh`. The GitHub workflow does this by adding the
  project folder to PATH.
- For the two sound tests only: a PulseAudio or PipeWire sound server with `pactl`, and the `.venv`
  that `install.sh` makes.

## Try it

Start the test bed in one terminal. It runs the simulator and a second d750d on ports 4542 (Hamlib)
and 4543 (commands), and writes its logs under `~/.local/share/d750ctrl/log/test`:

```sh
tests/test-env.sh
```

It prints the simulator's device path and the daemon's process number, and keeps running until you
stop it. In another terminal, run the verbs' test:

```sh
tests/tests.sh
```

Each check prints "Pass:" or "Fail:" and the last line is the total. Each test prints its own
count. To stop the test bed, end the
two processes whose numbers are in `~/.local/share/d750ctrl/log/test/pids`.

You can also use the test bed by hand, for example:

```sh
D750_CMD_PORT=4543 D750_PTT_PORT=4542 d750 status
```

## What it can do

### The tests

- `tests/tests.sh`: the `d750` verbs and d750d, against the test bed. It runs every verb and
  checks the answers, the dry runs, the refusals, the lock and keying through the Hamlib port, the
  rigctl commands (a handshake, frequency, mode, VFO, levels and an extended reply), lines the
  command port refuses whole, such as a carriage return inside a line, checked to reach the
  simulator not at all, the dry runs of `lock`, `unlock`, `ptt off` and `raw`, what d750d logs
  and what it leaves out, the firmware line of `d750 doctor`, the keying that `d750-sstv tx` and
  `d750-rtty tx` use (the radio stays keyed for the whole block and is unkeyed after it), and a
  daemon started with no radio. It needs the test bed running, `d750`
  on the PATH, `nc` and `rigctl`. It uses a settings folder of its own, so your `fixup.conf` and
  your call sign stay out of it.
- `python3 -I tests/d750d-test.py`: d750d's rules for what a line may hold, through its own two
  ports. The simulator runs inside the test, and d750d runs against it on two ports the test picks,
  never the station's ports; the test checks both before the daemon starts. It holds:
  - lines the command port refuses, locked and unlocked, each checked to reach the simulator not at
    all: control characters, a carriage return or a semicolon inside a line, a line that starts with
    a digit, a line over 512 characters, the refused commands with anything after them, and daemon
    words in capitals or with more after them; and the words of each refusal;
  - `VX`, `TN` and `PT` changes, refused while locked only, and their reads, which pass;
  - lines the rigctl port refuses: `T` values other than 0 to 3, frequencies and levels that are
    not finite numbers, control characters and long lines;
  - keying: `T` keys only with 1 to 3 and only unlocked, `lock` sends the unkey whether or not the
    radio is keyed, a lock the radio does not confirm still holds and says so, and an unkey the radio
    does not confirm leaves the radio counted as keyed;
  - what the programs here send in ordinary use still passes: the daemon's words, the rig screen's
    sets, d750-aprs's TNC reset, the probe, the Hamlib handshake, a memory import with carriage
    returns at the line ends, and the verbs;
  - that `tests/fakedaemon.py` refuses the same lines as the real daemon;
  - that `d750 -n lock`, `-n unlock`, `-n ptt off` and `-n raw` connect to nothing, and that
    `d750 lock` and `unlock` exit 1 on an `ERR` answer.

  It needs `pyserial` and `bash`. It needs no test bed, and can run beside one, since its ports
  differ. Nothing transmits; the radio is pretend.
- `python3 tests/d750ctrl-test.py`: the rig screen, under a pseudo terminal. It presses the
  keys, and checks what the simulated radio ended up with and what the screen showed: each view at
  two window sizes, the cursor, the questions, `--check`, a `[keys]` section, a window that is too
  small, with unkey and lock in help and the memory list there, and every way out, Ctrl+backslash
  among them, with an unkey typed in the same write as Ctrl+C or Ctrl+backslash. It also checks
  a second paste whose start mark is cut in the wait after a paste, and the message when the lock
  goes away by another program's unlock or a daemon restart. It also counts how often the screen
  reads the radio. It starts its own
  test bed, so stop the one you started for `tests/tests.sh` first, as the GitHub workflow does. It
  sets `D750_XARA_PORT` to a port of its own and puts stubs for the chat, SSTV and RTTY programs first
  on the path. It never answers a send question with `y`.
- `python3 tests/d750ctrl-tmux-test.py`: the rig screen's tmux workspace, in a real tmux. It starts
  the screen without `--no-tmux` and checks the session and its `rig` window, a tool window with and
  without a pause, going back to a window that is open, the keys from `rig_key` and `next_key`, the
  list of open windows, both answers to the question when you quit with windows open, and that typed
  text reaches a tool whole and is never read by a shell. It uses only the tmux socket named `d750`,
  with the same stubs and the same test bed. When tmux is not installed it prints a note and passes.
  It also sends a paste through tmux's own paste command, which marks it for a program that asked.
- Pastes are covered in `tests/d750ctrl-test.py`, with and without the terminal's marks, on the pretend
  terminal, and in `tests/d750ctrl-tmux-test.py`, in real tmux. Not tried: a paste from a real terminal
  program over a real link.
- `python3 -I tests/keymap-test.py`: which action each key means, in both families of keys, the
  `[keys]` rules and what is skipped. It needs no terminal, no daemon and no test bed.
- `python3 -I tests/screen-model-test.py`: the rig screen's decisions, with no terminal: the frames
  of each view at many window sizes, the 40-cell line rule, the reading rates, every question, and the
  safety rules, with a walk of random keys. It needs no terminal, no daemon and no test bed.
- `python3 -I tests/showframe.py VIEW WIDTHxHEIGHT [KEY ...]`: not a test. It prints one frame of a
  view as plain lines, from the pretend daemon in `tests/fakedaemon.py`, for the docs and for a look
  with no terminal.
- `tests/modes-test.sh`: RTTY and SSTV round trips over a virtual sound device. It makes a throwaway
  test picture, loads a null sound sink with `pactl`, sends RTTY text and an SSTV picture into it
  with `--no-key`, receives them back, and checks the text and the picture's mode. It takes more
  than a minute, because it listens in real time. It needs the sound server and the `.venv`.
- `.venv/bin/python rttymodem.py selftest`: the RTTY modem encodes some text, adds noise, decodes it
  and compares. It needs the `.venv` (it uses numpy).
- `python3 -I tests/d750-aprs-test.py`: KISS framing, AX.25, APRS positions, Mic-E, messages, the
  plain lines and the restart notices, and every guard on the station's own messages and
  acknowledgements: the exact address, valid senders, the hourly acknowledgement caps, acknowledging
  a message from APRS-IS by APRS-IS only, `auto_ack`, an acknowledgement that must match its sender
  and number, `send` refused with transmit off, transmit and `auto_ack` saved by the socket, the
  first minute after a start, a clock earlier than the saved state, expiry after 30 minutes, the
  parts of a message expiring and failing together, the cap of 60 messages an hour and its monotonic
  count, an unreadable outbox file kept aside as `.bad`, a second daemon refused by the lock, the try
  saved before the frame goes, the 60 seconds before APRS-IS takes over, never going back to the
  radio, the 30 seconds after a radio try, the destination rules, and control characters kept out of
  the raw log. With `ack_bare_call` it checks that the setting is off by default and changes nothing
  then; that, on, an acknowledgement to the bare call goes from the bare call, read back from the
  bytes on the stand-in port, under every guard and within the shared caps; that every other frame,
  APRS-IS line and the login keep the station's own call; and that the digipeater never repeats
  this station's own frame heard back or echoed. With `rf = off` it starts the daemon against
  stand-ins that fail the test when used (a serial module, a KISS server start, a CAT connection,
  a port that records every byte) and a scripted APRS-IS, and checks that no port is made or
  written, no KISS port or CAT line, one APRS-IS login and no beacon watcher; that the beacon, the
  status message, messages and acknowledgements go by APRS-IS byte for byte; that transmit off holds
  all of them; and that aprs-mail, aprs-bridge and aprschat work against its real socket. The same
  stand-ins with rf on show the port tried, so they have teeth. Its checks use made-up calls beginning with Q, a
  series no station holds. There is no TNC simulator: `tests/d750-sim.py` answers CAT only, so stand-ins inside
  the test take the place of the serial port, the air and APRS-IS, and a clock that the test moves
  takes the place of the wall clock, so nothing waits. Every settings, state, log and socket path is
  moved into a throwaway folder before anything runs. It opens no port and transmits nothing.
- `python3 -I tests/aprschat-test.py`: the chat, in line mode and on its screen. A stand-in for
  d750-aprs answers on a throwaway socket, and one check drives the screen in a pseudo terminal.
- `python3 -I tests/aprs-mail-test.py`: the mailbox. A stand-in for d750-aprs answers on a throwaway
  socket and records every line it gets; saved files stand in for the message log and two days of
  packet logs. It checks the read marks, paging, the order of `heard` and its windows, that only `RX`
  lines with a valid call count, that every line the mailbox prints passes the line rules, and that
  the engine's logs stay unchanged byte for byte. For sending it checks that only `status`, `state`
  and `send` reach the engine, that only the exact word `yes` sends, that piped input sends nothing
  and input typed before the preview is flushed (in a real pseudo terminal too), that `--yes` after
  the call is text, the refusals when the engine is down, transmit is off or `state` is unknown, that
  "could not connect" and "no answer" give different lines, that the text sent is the text
  previewed, and that no device path is opened and no network socket made. For the menu it checks
  the opening and its reason for "Reading only", that each number and its word do the same, the
  line after every command that says what next, that a number right after a list reads a message,
  the guided questions and their cancels, the help's pages, and, at a terminal and in a real pseudo
  terminal, that `5`, a call sign, a text and `yes` pasted in one block send nothing; a number alone
  never sends, and without a terminal the guided send refuses before it asks. A guided reply
  answered `no` sends nothing, `m` at any question cancels and prints the menu, and numbers in
  anything but ASCII digits get a plain line. Every wait on a program the test starts has a time
  limit; past it the program is stopped and the check fails. With `APRSMAIL_TEST`
  set, the mailbox refuses paths outside the test folder, and the test checks that first.
- `python3 -I tests/aprs-bridge-test.py`: the bridge for the roost's web page. It listens on
  127.0.0.1 only, on a port the system picks, with a clock the test sets; a stand-in for d750-aprs
  answers on a throwaway socket and records every line it gets. It checks every route and its exact
  fields, the signature (format, key, time window, nonce once, body and path covered), the address
  lock, the refusals of `/check` in words, the one-time id (once, 5 minutes, the first answer on a
  repeat), the 10-minute repeat rule and `again`, the 3-part, minute and hour limits with the count
  read back from its file after a restart, 429 at once while a send is in hand, the "may be queued"
  and "cannot reach the engine" wordings, the cleaning of text from the air, that the passcode, the
  key and a traceback never leave it, the listening address refusals and the bind retry, and the
  setup script against a stand-in systemctl. Nothing reaches past loopback. Its public-name check
  reads names from `tests/private-names.txt`, a local file git ignores, one a line, and looks for
  each in the project's APRS files, ignoring case, as written and with `. - , :` and spaces taken
  out. Without the file it says "Skipped: no private-names list here." and passes.
- `python3 -I tests/output-rules-test.py`: every line the `d750` verbs print, checked against the
  project's written output rules. It runs a fixed list of verbs, with the test bed from
  `tests/test-env.sh` running first, and uses the `d750` in the project's top folder, never the one
  on your PATH. It checks that each line is plain printable ASCII with no trailing spaces, that no
  line is longer than 80 characters (a short list of known long lines is reported as notes), that
  the exit code is 0, 1 or 2 as it should be, that a failure says why, that a working verb prints
  its answer first, that VOX and GPS states are said as on or off, and that a dry run says "would
  send" and changes nothing. It puts back every value it changes on the pretend radio, and it never
  keys: the only PTT word it sends is `ptt off`, and VarAC frames only as dry runs. It prints a Pass
  or Fail line for each verb run, then its own count.
- `python3 -I station/station-test.py` and `python3 -I station/notify-test.py` are the tests for the
  station tools: `station`, with fake services, and `notify`, with a fake `curl`. See
  [Station tools](station-tools.md).

### The simulator

`tests/d750-sim.py` is a pretend TM-D750 on a pseudo terminal. It prints the device path to use as
`D750_PORT`, and answers the Kenwood commands the way the real radio did when its answers were
captured, and the way the community's TH-D74 command list says for the rest. Commands it does not
know get `?`. It starts with band A on 147.040 MHz, band B on 144.390 MHz, KISS on band B, and two
memory channels. The option `--busy-flicker` makes the busy flags change now and then. The option
`--record FILE` writes every line it receives to FILE, one line each, so a test can see what reached
the radio; `tests/test-env.sh` uses it, with the file `sim-lines.txt` in its log folder. The `d750`
verbs, the rig screen and the Hamlib port work against it, which is also how the sample output in
these docs was captured. See [Try it without a radio](try-without-a-radio.md).

### What runs on GitHub, and what stays local

The workflow `.github/workflows/tests.yml` runs on every push and every pull request, on four
distributions: Ubuntu, Debian, Fedora and Arch. Each job installs that distribution's packages for
pyserial, netcat, Hamlib and procps (listed in [Install](install.md)) and tmux, starts the test bed, and
runs:

- `tests/tests.sh`, then it stops the test bed;
- `tests/output-rules-test.py`, on a fresh test bed that it also stops afterwards;
- `tests/d750d-test.py`;
- `tests/keymap-test.py` and `tests/screen-model-test.py`;
- `tests/d750ctrl-test.py`;
- `tests/d750ctrl-tmux-test.py`, with tmux installed for it;
- `tests/d750-aprs-test.py`;
- `tests/aprschat-test.py`;
- `tests/aprs-mail-test.py`;
- `tests/aprs-bridge-test.py`;
- `station/station-test.py`;
- `station/notify-test.py`.

These need no radio and no sound device, so they run there against the simulator only.

`tests/modes-test.sh` and the `rttymodem.py` self test stay local, because they need a sound server
and the `.venv`.

### Tests never key a radio

- The tests use the simulator, never your radio's port.
- The SSTV and RTTY tests use `--no-key` and a virtual sound device.
- The APRS tests open no port and transmit nothing.
- The test daemon listens on ports 4542 and 4543, so it does not touch a real d750d on 4532 and
  4533. `tests/d750d-test.py` picks two other free ports, and checks before its daemon starts that
  neither is one of those, and that its serial device is the simulator's.

## Settings

The tests use these environment variables, and you can use them too: `D750_PORT`, `D750_PTT_PORT`,
`D750_CMD_PORT`, `D750_XARA_PORT`, `D750_LOG_DIR`, `D750_CONF_DIR`, `APRSCHAT_MESSAGES`, `APRSCHAT_SOCK`,
`APRSCHAT_STATE`, `APRSMAIL_SOCK`, `APRSMAIL_LOGDIR`, `APRSMAIL_STATE`, `APRSMAIL_CONF` and `APRSMAIL_TEST`.
They are described on the [settings page](settings.md).

## When something goes wrong

- **You see:** many checks in `tests/tests.sh` fail, with "ERR d750d is not answering" in the
  output.
  - **Why:** the test bed is not running.
  - **What to do:** start `tests/test-env.sh` first. `tests/tests.sh` sets the test ports itself.

- **You see:** "simulator gave no device path" from `tests/test-env.sh`.
  - **Why:** the simulator did not start in about ten seconds.
  - **What to do:** run `python3 -I tests/d750-sim.py` by hand to see its error.

- **You see:** checks fail with `rigctl` or `nc` not found.
  - **Why:** those programs are not installed.
  - **What to do:** install them (see "Before you start").

## See also

- [Try it without a radio](try-without-a-radio.md)
- [Station tools](station-tools.md)
- [Settings reference](settings.md)
- [d750d: the daemon](d750d.md)
- [Glossary](glossary.md)
