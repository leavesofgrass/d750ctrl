# aprs-mail: the APRS mailbox, line by line

## What it is for

`aprs-mail` reads the APRS messages for your station one line at a time, like a BBS. It is built for
a screen reader and a Braille display, over SSH or at the console. Every line puts its key word
first, and its first clause ends within 40 cells. There is no color, no redraw and no cursor
movement.

It reads what d750-aprs has written: the message history, `messages.jsonl`, and the packet logs,
`aprs-DATE.raw`. It asks d750-aprs on its control socket for `status` and `state`. Its one write to
d750-aprs is the `send` command, and only after a preview and a typed `yes` at a terminal. It never
opens a radio port, and never prints the settings file, which holds your APRS-IS passcode.

## Before you start

- [d750-aprs](aprs.md) running as your user. Reading works without it; sending does not.
- Sending stays locked until d750-aprs answers `state` with a capability this mailbox knows. An
  older d750-aprs has no `state` command, so the mailbox reads only.
- The command linked into `~/.local/bin`. `install.sh` does this for a new install. On a station
  that is already running, link it by hand instead, since `install.sh` also restarts d750d:

```sh
ln -s ~/d750ctrl/aprs-mail ~/.local/bin/aprs-mail
```

- Over SSH, give the full path: a one-command SSH session does not have `~/.local/bin` on its path.
  For example, with the station's host name and your home folder:

```sh
ssh -t STATION /home/USER/.local/bin/aprs-mail
```

## Try it

Start it with no words. It says who the mail is for, how many messages are new, and whether it can
send, then waits at the prompt `Mail:`:

```text
Mail for N0CALL-2. 3 new. Reading only.
Mail:
```

Type `new` for the unread messages, oldest first. Each starts with its number and label, and its
text follows on the next lines, wrapped at 40 cells:

```text
1. New. W7XYZ, 06:41.
Meet at the carts.
End. 1 shown, oldest first.
```

Type the number alone, `1`, to read that message in full. Type `quit` to leave.

## What it can do

### Commands

- `new` or `n`: unread messages, oldest first. A message is marked read only after its lines were
  written and flushed, page by page, so a dropped link loses nothing.
- `list` or `l`: messages in and out, newest first. `list 50` shows the 50 newest; `list W7XYZ`
  shows one station's.
- `read N` or `r N`, or the number alone: one message in full: the time, the call, whether it came
  by radio or internet, and its message number. A message to your bare call, or to another of your
  SSIDs, says "Not answered by this station."
- `sent` or `s`: your messages, newest first, with what became of each: Waiting; Sent try 2 of 5;
  Sent by internet, try 1 of 3; Acknowledged; Refused; Not acknowledged; Expired. The number of
  tries comes from d750-aprs. An update is shown on a row only when it is later than the row and
  within 2 hours of it, since message numbers start again after 999.
- `heard` or `h`: stations heard on the air in the last hour, nearest first, then those with no
  position: "W7ABC-15. 12.3 miles northwest, 06:40." `heard 15m` and `heard 1d` change the window.
  Only lines marked RX with a valid call count; what came by the internet, what this station sent,
  and what it repeated do not.
- `status` or `st`: one item a line: whether the engine runs, transmit on or off, the radio path,
  the internet path, the outgoing messages waiting, and the time zone the times are in.
- `send CALL TEXT` and `reply N TEXT`: see Sending. `send` alone asks for the call and the text.
- `unread N`: makes one message unread again.
- `more` or `m`: the next 10 of a list. Lists show 10 at a time and say "10 of 37. Type more."
- `help` or `?`: the commands. `quit`, `q` or `bye`: leave.

Every list ends "End. N shown," and its order. An empty answer is said: "No new messages.", "No
messages.", "Nobody heard." Item numbers stay until the next list that shows something, so an empty
`new` keeps them. Words it does not know get "Unknown: WORD. Type help." and nothing else happens.

Text from the air is made plain: `@` becomes "at", `&` becomes "and", and other characters a line
cannot hold become a question mark. When anything was changed it says once, "Some characters were
changed."

### Sending

Sending needs a terminal on both input and output. Piped input, or a file, never sends. Before the
preview, it refuses with a plain line:

- "Not sent: the engine is not running." when the control socket cannot be reached;
- "Sending waits for the engine update. Reading works." when `state` is missing, cannot be read, or
  has a capability this mailbox does not know;
- "Not sent: transmit is off." Nothing is queued for later;
- a destination that is not a call sign, or is your exact call or bare call. Another of your SSIDs
  is allowed;
- text with a control character, a character outside plain ASCII, or a character a line cannot
  show, with the reason.

Then the preview shows exactly what will go: "To: W7XYZ.", "Parts: 2.", then each part. Anything
typed or pasted before the preview is dropped, and the question is asked fresh: "Type yes to send.
Anything else cancels." Only the exact word `yes` sends. An empty line, the end of input, or
anything else answers "Cancelled. Nothing sent."

It then sends one `send` line with the previewed text and says d750-aprs's reply, such as "Queued as
12." When d750-aprs was reached but did not answer, it says "No answer from the engine. It may be
queued. Type sent before sending again."

The lock covers this mailbox only. `aprschat` and `d750-aprs send` send without a preview.

### One-shot commands

For scripts, a command after `aprs-mail` prints and exits: `aprs-mail new`, `list N`, `read N`,
`sent`, `heard 15m`, `1h` or `1d`, and `status`. They show whole lists, with no paging. They mark
nothing read unless `--mark` comes first. `read N` counts as a whole `list` would, newest first.
The exit code is 0 when done, 1 when it failed, and 2 for words it does not know.

`aprs-mail --yes send CALL TEXT` sends. Options go before the call only; everything after the call
is text, so `see you --yes` is text. Without `--yes` it shows the preview and exits 2. With it,
every refusal still applies and a terminal is still needed.

## Settings

aprs-mail reads `call`, `lat`, `lon` and `units` from `~/.config/d750ctrl/aprs.conf`. It keeps the
messages you have read in `~/.local/state/d750ctrl/aprs-mail.json`, as a set of keys (time, call and
number), under a lock, so two sessions at once merge. The variables `APRSMAIL_SOCK`,
`APRSMAIL_LOGDIR`, `APRSMAIL_STATE`, `APRSMAIL_CONF` and `APRSMAIL_TEST` exist for the tests; see
[Settings](settings.md).

## When something goes wrong

- **You see:** "Mail for CALL. N new. Reading only." and sending is refused with "Sending waits for
  the engine update."
  - **Why:** d750-aprs is older than the mailbox and has no `state` command, or it did not answer.
  - **What to do:** update d750-aprs and restart its service.

- **You see:** "No answer from the engine. It may be queued."
  - **Why:** d750-aprs took the line but did not answer in 5 seconds.
  - **What to do:** type `sent` to see whether the message is waiting before you send it again.

- **You see:** "aprs-mail: not found" over SSH.
  - **Why:** a one-command SSH session does not have `~/.local/bin` on its path.
  - **What to do:** give the full path, as under Before you start.

## See also

- [d750-aprs](aprs.md)
- [aprschat](aprschat.md)
- [Screen readers and Braille](screen-readers.md)
- [Settings](settings.md)
