# aprs-mail: the APRS mailbox, line by line

## The menu, in short

Type the number or the word, then Enter.

- 1, `new`: new messages.
- 2, `list`: all messages, in and out.
- 3, `read`: read a message.
- 4, `sent`: sent messages and what became of them.
- 5, `send`: send a message.
- 6, `reply`: reply to a message.
- 7, `heard`: stations heard.
- 8, `status`: station status.
- 9, `help` or `?`: help.
- 0, `quit`: quit.

`m`, `menu` or Enter alone prints the menu again.

## What it is

`aprs-mail` is a mailbox for the APRS messages sent to your station, read one line at a time.
It reads what d750-aprs has logged and never opens a radio port.
It sends only after a preview and a typed `yes`, at a terminal.

Every line puts its key word first, and its first clause ends within 40 cells, for a screen reader
and a 40-cell Braille display. There is no color, no redraw and no cursor movement.

## Start it

On the station, type `aprs-mail`. From another computer, over SSH, give the full path and `-t`, so
the mailbox gets a terminal (sending needs one) and SSH finds the command:

```sh
ssh -t STATION /home/USER/.local/bin/aprs-mail
```

Put the station's host name for STATION and your user name for USER.

## A first session

This is a whole session, as it reads. The mailbox's lines are shown with what you type after each
prompt. One message is waiting.

```text
APRS mail for N0CALL-2.
1 new message. 3 in all.
Sending is on.
Type a number, then Enter.
1. New messages.
2. All messages.
3. Read a message.
4. Sent messages.
5. Send a message.
6. Reply to a message.
7. Stations heard.
8. Station status.
9. Help.
0. Quit.
Mail, choice: 1
1. New. W7XYZ, 06:41.
Meet at the carts.
End. 1 shown, oldest first.
Type a message number to read it, or m.
Mail, choice: 1
1. From W7XYZ, 06:41.
By radio, number 4.
Meet at the carts.
Type a message number to read it, or m.
Mail, choice: 6
Which message number?
1
Your message?
On my way.
To: W7XYZ.
Parts: 1.
Part 1:
On my way.
Type yes to send. Anything else cancels.
yes
Queued as 12.
Type a message number to read it, or m.
Mail, choice: 0
Bye.
```

What happened, line by line:

- The opening names your station, counts the messages, says whether sending is on, and says how
  to choose. Then the menu, and the prompt "Mail, choice:" with a space after it for your answer.
- `1` listed the new message. A list is followed by "Type a message number to read it, or m."
- Right after a list, a number reads that message, so the second `1` read message 1 in full: when
  it came, from whom, by radio or internet, and its message number.
- `6` asked which message to answer, then the text, then showed the preview: exactly what will go.
  Only the word `yes` sent it. The engine answered "Queued as 12."
- The numbers of that list still read messages until another command, such as `8` or `m`, ends
  it. `0` is not on the list, so it is the menu's choice, and it left.

When no message has come yet, the opening says so, and the menu still works:

```text
APRS mail for N0CALL-2.
No messages yet.
Mail sent to N0CALL-2 shows up here.
```

## Every menu choice

- **1, New messages** (`new` or `n`): messages not read yet, oldest first. A message counts as
  read once its lines were shown, page by page, so a dropped link loses nothing.
- **2, All messages** (`list` or `l`): messages in and out, newest first. In one line: `list 50`
  for the 50 newest, `list W7XYZ` for one station's.
- **3, Read a message** (`read` or `r`): asks "Which message number?" and shows that one in full.
  The numbers are those of the last list. Before any list, they count as `2` would, newest first.
  In one line: `read 3`. Right after a list, the number alone does the same.
- **4, Sent messages** (`sent` or `s`): your messages, newest first, each with its state.
- **5, Send a message** (`send`): asks "To which call sign?", then "Your message?", then shows
  the preview and asks for `yes`. In one line: `send W7XYZ See you at noon.`
- **6, Reply to a message** (`reply`): asks "Which message number?", then "Your message?". The
  preview shows the call it takes from that message. In one line: `reply 3 Thanks.`
- **7, Stations heard** (`heard` or `h`): stations heard on the air in the last hour, nearest
  first, then those with no position: "W7ABC-15. 12.3 miles northwest, 06:40." `heard 15m` and
  `heard 1d` change the window. Only stations heard on the radio count; what came by the internet,
  what this station sent and what it repeated do not.
- **8, Station status** (`status` or `st`): one item a line: whether the engine runs, transmit on
  or off, the radio path, the internet path, the outgoing messages waiting, and the time zone the
  times are in.
- **9, Help** (`help` or `?`): the help, ten lines at a time. Type `more` for the next ten, or `m`
  for the menu.
- **0, Quit** (`quit`, `q` or `bye`).

Also:

- Right after a list, a number on that list reads the message, even 1 to 9. To pick from the menu
  then, type the word (`send`, `status`) or `m` first.
- `more`: the next 10 of a list. Lists show 10 at a time; a page ends "10 of 37." and then "Type a
  message number, more, or m."
- `unread 3`: message 3 counts as new again.
- At any question, Enter alone or `q` goes back: "Cancelled. Nothing was sent." for sending,
  "Cancelled." for reading. `m` or `menu` goes back the same way and then prints the menu; it is
  never taken as a call sign or a message.
- Numbers are typed in plain digits, 0 to 9. Anything else gets a plain line, such as "No such
  message number. Type 2 to list them."

After every command one line says what to do next: "Type m for the menu.", or after a list, "Type
a message number to read it, or m." Words it does not know get "Unknown: WORD. Type help." and
nothing else happens.

## What the words mean

In a list:

- **New** or **Read**: a message to you, not read yet or read.
- **From**: a message to you, read in full.
- **To**: a message you sent.
- **End. 4 shown, oldest first.**: the end of a list, with its order.
- **Some characters were changed.**: text from the air was made plain. `@` reads "at", `&` reads
  "and", and other characters a line cannot hold read as a question mark.
- **Not answered by this station.**: the message was sent to your bare call or another of your
  SSIDs, so d750-aprs did not acknowledge it.
- **Acknowledged by this station.**: the message was sent to your bare call and d750-aprs
  acknowledged it, which it does only with `ack_bare_call = on` in aprs.conf.

The states of a message you sent:

- **Waiting**: queued, not tried yet.
- **Sent try 2 of 5**: tried twice by radio, of 5 tries.
- **Sent by internet, try 1 of 3**: tried by APRS-IS.
- **Acknowledged**: the other station said it got it.
- **Refused**: the other station refused it.
- **Not acknowledged**: every try went without an answer.
- **Expired**: it waited too long and was dropped.

Any other state is said as its own word.

## When it says "Reading only"

The opening says "Reading only." and, on the next line, why. Reading, listing, `heard` and
`status` work in every case; only sending is off.

- **Sending needs a terminal.** The mailbox was started without one, for example over SSH without
  `-t`. Start it again with `ssh -t`, as under Start it.
- **Cannot reach the engine.** Nothing answered on d750-aprs's control socket. The next lines say
  which socket it looked at, and "Check: systemctl --user status d750-aprs". See When something
  goes wrong.
- **Transmit is off.** d750-aprs is running with transmit off. Turn it on with
  `d750-aprs transmit on` when you mean the station to transmit.
- **The engine needs an update.** d750-aprs is older than the mailbox and has no `state` command,
  or it did not answer it. Update d750-aprs and restart its service.

## How sending is kept safe

Whichever way you send (5, 6, or the one-line `send` and `reply`), the same checks run:

- Sending needs a terminal on both input and output. Piped input, or a file, never sends.
- Before any question is asked, and again before the preview, it refuses with a plain line:
  - "Not sent: sending needs a terminal.";
  - "Not sent: cannot reach the engine." when the control socket cannot be reached, then the
    socket it looked at and what to check;
  - "Sending waits for the engine update. Reading works." when `state` is missing, cannot be read,
    or has a capability this mailbox does not know;
  - "Not sent: transmit is off." Nothing is queued for later.
- A destination that is not a call sign, or is your exact call or bare call, is refused. Another
  of your SSIDs is allowed.
- Text with a control character, a character outside plain ASCII, or a character a line cannot
  show is refused before the preview, with the reason.
- The preview shows exactly what will go: "To: W7XYZ.", "Parts: 2.", then each part.
- Anything typed or pasted before the preview is dropped, and the question is asked fresh: "Type
  yes to send. Anything else cancels." Only the exact word `yes` sends. An empty line, the end of
  input, or anything else answers "Cancelled. Nothing was sent." (`m` or `menu` then prints the menu
  too).
- A menu number alone never sends.

It then sends one `send` line with the previewed text and says d750-aprs's reply, such as "Queued
as 12." When d750-aprs was reached but did not answer, it says "No answer from the engine. It may
be queued. Type sent before sending again."

The lock covers this mailbox only. `aprschat` and `d750-aprs send` send without a preview. The rule
that sending needs a terminal is the mailbox's own: [aprs-bridge](aprs-bridge.md), the way the roost's
web page sends, has no terminal and its own two steps instead, a check and a one-time id.

## One-shot commands, for scripts

A command after `aprs-mail` prints and exits: `aprs-mail new`, `list N`, `read N`, `sent`,
`heard 15m`, `1h` or `1d`, and `status`. They show whole lists, with no paging and no menu. They
mark nothing read unless `--mark` comes first. `read N` counts as a whole `list` would, newest
first. The exit code is 0 when done, 1 when it failed, and 2 for words it does not know.

`aprs-mail --yes send CALL TEXT` sends. Options go before the call only; everything after the call
is text, so `see you --yes` is text. Without `--yes` it shows the preview and exits 2. With it,
every refusal still applies and a terminal is still needed.

## Install

The command is linked into `~/.local/bin`. `install.sh` does this for a new install. On a station
that is already running, link it by hand instead, since `install.sh` also restarts d750d:

```sh
ln -s ~/d750ctrl/aprs-mail ~/.local/bin/aprs-mail
```

## Settings

aprs-mail reads `call`, `lat`, `lon` and `units` from `~/.config/d750ctrl/aprs.conf`, and never
prints that file, which holds your APRS-IS passcode. It keeps the messages you have read in
`~/.local/state/d750ctrl/aprs-mail.json`, as a set of keys (time, call and number), under a lock,
so two sessions at once merge. The variables `APRSMAIL_SOCK`, `APRSMAIL_LOGDIR`, `APRSMAIL_STATE`,
`APRSMAIL_CONF` and `APRSMAIL_TEST` exist for the tests; see [Settings](settings.md).

## When something goes wrong

- **You see:** "Reading only." then "The engine needs an update."
  - **Why:** d750-aprs is older than the mailbox and has no `state` command, or it did not answer.
  - **What to do:** update d750-aprs and restart its service.

- **You see:** "Cannot reach the engine." with "Looked at the socket: PATH."
  - **Why:** nothing answered there: d750-aprs is stopped, or it listens in another runtime folder.
  - **What to do:** check two things: that `systemctl --user status d750-aprs` says active, and that
    PATH is its socket, normally `/run/user/UID/d750-aprs.sock`.

- **You see:** "No answer from the engine. It may be queued."
  - **Why:** d750-aprs took the line but did not answer in 5 seconds.
  - **What to do:** type `4` or `sent` to see whether the message is waiting before you send it
    again.

- **You see:** "aprs-mail: not found" over SSH.
  - **Why:** a one-command SSH session does not have `~/.local/bin` on its path.
  - **What to do:** give the full path, as under Start it.

## See also

- [d750-aprs](aprs.md)
- [aprschat](aprschat.md)
- [Screen readers and Braille](screen-readers.md)
- [Settings](settings.md)
