# Channels

A channel is a way to talk to Joshua. `channels` is the container that owns
every channel. It receives a message, checks the sender, stores any file, and
posts one turn to `core`. It also sends every reply.

Five channels exist: the terminal, Telegram, iMessage, voice, and webhooks. The
terminal is always on. Telegram and iMessage are on when their credential is
set. Voice is on when `channels.voice` is in the config. A channel with an empty
credential is off, and the stack starts without it.

## Who gets a reply

Every channel runs the same guard before a message reaches `core`:

1. The guard looks up the sender's handle in `people`. A known handle gives the
   person. Every handle a person lists counts, so a person who writes from
   their second phone number is still that person.
2. The guard admits an unknown sender in a group chat when the chat is in
   `groups` and the group either lists no `members` or lists this handle. The turn then
   runs as the group, with no person.
3. The guard refuses any other unknown sender with the reason `unknown_sender`. A
   direct message never falls back to a group.
4. Each handle gets `channels.limits.per_handle_per_minute` messages per
   minute. Over that, the guard refuses with `rate_limited`.

A refused message gets no reply by default. Set `unknown_sender: reply` on
Telegram or iMessage to answer a stranger once with "Sorry, I do not know you,
so I cannot help here." A rate-limited sender never gets a reply.

`GET /admin/guard/stats` and `GET /admin/guard/recent` show the refusals. See
`operations.md`.

## A path becomes a link

A reply that names a path of Joshua's own files carries a link to the page
that opens it. One filter in `core` finds the path and writes the link, and
each channel writes that link in the markup it has:

- the web chat shows a Markdown link, and the path is the visible text;
- Telegram sends a link entity, and the path is the visible text;
- iMessage has no link markup, so the path stays as it is and the address
  follows it on its own line;
- a spoken reply is never touched, because an address read out loud is noise.

Only these shapes become a link:

| Shape | Opens |
|---|---|
| `documents/<owner>/<slug>.md`, `documents/<owner>/<slug>.html` | the document page |
| `wiki/<path>.md` | the wiki page |
| `wiki/attachments/<path>` with an image or PDF extension | the file |
| `people/<person-id>/attachments/<path>` | the file, at `/attachments/<path>`, the viewer's route for your own attachments |
| `shared/<path>` | the file |

The rule is deterministic: it reads no file and no row, so a path Joshua names
but never wrote is a link too, and that link opens the normal not-found page.
A path inside a fenced code block, an inline code span, a link that is already
there, an HTML anchor, or a URL is left alone, and so is anything that is not
one of the shapes above: a Windows path, a relative path such as
`./src/index.css`, and a word with a dot such as `index.css:66`.

Telegram and iMessage open an address, not a path, so a link reaches them only
with `workspaces.viewer_url` set to the public address of the viewer. Without
it the path stays plain text on those two channels. `core.path_links: false`
turns the filter off everywhere.

## The terminal

The terminal needs no credential. A person who can run a command on the host
is already trusted, so `people[].handles` needs no `cli` entry. The person id
is the handle.

```
make chat AS=<id>              open a session
make chat AS=<id> MSG="hello"  send one message and stop
```

`make chat` runs `python -m joshua_core chat` inside the `core` container. The
client posts each line to `channels` at `POST /v1/cli/turns/stream` with the
`laptop` token. The guard runs on it like on any other channel. The guard refuses an id
that is not in `people`.

A reply that arrives while nobody is in a session, for example a reminder,
goes to `people/<id>/cli/outbox.jsonl`. The next session shows each line first,
as `[joshua earlier, <time>] <text>`, and marks it read.

A client can read the conversation back, a page at a time, with
`GET /v1/cli/transcript?person=<id>`. `contracts.md` has the reply.

A client can also send a file. It posts `multipart/form-data` with `person`,
`text`, and one `file` part for each file. Channels runs the same attachment
pipeline every other channel runs, so it stores the file under
`people/<id>/attachments/YYYY/MM/` and the turn carries the path. See
"Attachments" below for what the pipeline accepts. `make chat` sends JSON and
no file.

A client that closes its connection does not stop the turn. Channels reads the
stream from core in a task of its own, so core never sees a closed stream, and
the reply is in the transcript when the client comes back. `GET
/v1/cli/transcript` says which turn is still `pending`.

## Telegram

### Make a bot

1. In Telegram, open `@BotFather`.
2. Send `/newbot`. Give the bot a name and a username.
3. Copy the token that BotFather shows.
4. Put the token in `.env` on the `TELEGRAM_BOT_TOKEN` line.
5. Run `make up` again.

The `telegram` block in `joshua.yaml` reads the token with
`${TELEGRAM_BOT_TOKEN}`. Keep the block. Change nothing else in it to start.

### Add your handle

Joshua answers only the people in `joshua.yaml`. Telegram identifies a person by
a numeric user id, not by a username.

1. Send any message to the bot.
2. Run `curl -s -H "Authorization: Bearer $JOSHUA_TOKEN_LAPTOP"
   localhost:8080/admin/guard/recent`. The refusal shows your id in `address`.
3. Put the id in `joshua.yaml`:

```yaml
people:
  - id: sam
    name: Sam
    role: member
    handles:
      telegram: "123456789"
```

4. Run `docker compose restart core channels`.

### Adding someone from chat

You do not need the terminal, and you do not need their handle. When Joshua
turns someone away, a member can enroll them by name:

```
you>    Mia just messaged you. Add her as a member.
joshua> One handle was turned away recently: telegram 123456789.
        Confirm that is Mia and I will add her.
you>    Go ahead and add her.
joshua> Mia is added as a member on telegram 123456789.
```

Mia reaches Joshua on her next message. Nothing restarts.

Joshua never reads a refused message. The message stops at the guard. Joshua
reads only the handle, the channel, and the reason. It asks you to confirm the
handle before it writes anything.

Only a member can do this. Joshua tells a guest that the tool is not available
to them.

If you already know the handle, name it and skip the question: "add my friend
Ana, her Telegram id is 987654321".

### What each person sees

| | What they see |
|---|---|
| The unknown sender | Nothing. `unknown_sender: drop` sends no reply. |
| A member in chat | Ask Joshua who was turned away, and it names the handle. |
| An operator | One `inbound refused` line in the log, with the channel, the reason, and the handle. |

### When a restart is needed

| Change | Takes effect |
|---|---|
| Joshua adds a person with `add_user` | The next message. Nothing restarts. |
| `people remove --id <id>` | The next message. Nothing restarts. |
| You edit `people` in `joshua.yaml` | After `docker compose restart core channels`. |

A change through chat writes `/data/people.yaml`, and every container re-reads
that file when it changes. `joshua.yaml` is read once at start, so an edit there
needs the restart above.

### Group chats

To let Joshua take part in a group chat, add the group to `joshua.yaml`:

```yaml
groups:
  - id: everyone
    channel: telegram
    chat_id: "-1001234567890"
    members:
      - "998877"
      - "112233"
```

`chat_id` is the numeric id of the group. Add the bot to the group, send a
message, and read the id from `/admin/guard/recent` in the same way as above.
`members` holds platform handles, the Telegram ids here, never person ids. A
person who is in the list by one handle is admitted by every handle they have.
A group with no `members` list admits every sender in that chat.

In a group, Joshua answers as the group. It reads the shared profile and the
shared files, and it does not read anyone's private notes.

### Privacy mode

By default, a Telegram bot receives only the group messages that mention it by
name, reply to it, or start with a command. Every other group message never
reaches the bot. Telegram controls this with the bot's **privacy mode**.

If you want Joshua to see every message in a group:

1. In Telegram, open `@BotFather`.
2. Send `/setprivacy`.
3. Select the bot.
4. Select **Disable**.
5. Remove the bot from the group, then add it again. Telegram applies the
   setting to a group only when the bot joins it.

Privacy mode is a Telegram account setting. It is not a value in `joshua.yaml`,
and Joshua cannot change it.

Privacy mode changes what the bot *receives*. It does not change what Joshua
*acts on*. The guard still refuses every group that is not in `groups`, and
every sender that the group does not admit. The two controls are independent.
A stranger who adds the bot to their own group gets nothing, with privacy mode
on or off.

### Link previews

Joshua sends every Telegram message with link previews off. A preview makes
Telegram's servers fetch the URL. Joshua never triggers that fetch.

### Files

A photo or a document from Telegram goes through the attachment pipeline. See
"Attachments" below.

## iMessage

iMessage needs a Mac that runs [BlueBubbles](https://bluebubbles.app). Joshua
talks to the BlueBubbles server over HTTP. BlueBubbles calls Joshua back on a
webhook.

### Set up

1. Install the BlueBubbles server on the Mac and note its URL and password.
2. Put the password in `.env` on the `BLUEBUBBLES_PASSWORD` line.
3. Make a long random string and put it in `.env` on the
   `IMESSAGE_WEBHOOK_SECRET` line. For example: `openssl rand -hex 32`.
4. In `joshua.yaml`, set `channels.imessage.bluebubbles_url` to the server URL.
5. Run `make up` again.
6. In BlueBubbles, add a webhook that points at
   `http://<joshua-host>:8080/webhook/imessage/<the secret>` for the event
   `new-message`.

The webhook has no bearer token, because BlueBubbles cannot send one. The
secret in the path is the credential. A request with a wrong secret gets a 404,
not a 401, so a prober cannot confirm that the route exists.

### Handles and groups

An iMessage handle is a phone number in E.164 form (`+15551234567`) or a
lower-case email address. A group chat id is the BlueBubbles chat GUID, for
example `iMessage;+;chat100000000000000001`. Read both from
`/admin/guard/recent` after a first message, in the same way as for Telegram.

```yaml
people:
  - id: sam
    name: Sam
    handles:
      imessage:                    # one handle, or a list: both name Sam
        - "+15551234567"
        - "sam@example.com"
groups:
  - id: everyone
    channel: imessage
    chat_id: "iMessage;+;chat100000000000000001"
    members:
      - "+15551234567"             # platform handles, never person ids
```

A direct-message chat GUID is `<service>;-;<handle>`. On most servers the
service is `iMessage`. Some servers name it `any`, and then every GUID in
`/admin/guard/recent` starts with `any;`. Set `dm_service: any` in that case,
so a reply Joshua starts on its own, such as a reminder to `imessage:dm:sam`,
goes to the chat that exists. A group GUID is copied from `chat_id` as it is.

### Knobs

| Setting | Default | What it does |
|---|---|---|
| `coalesce_window_s` | `2.0` | Merges a burst of messages from one sender, before a turn starts, into one turn. `0` sends each message alone. A message that arrives while a turn runs joins the next turn whatever this is. |
| `stale_max_age_s` | `900.0` | Drops a webhook older than this. It stops a replay. `0` accepts any age. |
| `reconcile_interval_s` | `60` | Polls BlueBubbles this often for a message the webhook missed. `0` turns the poll off. |
| `reconcile_lookback_s` | `300` | How far back the first poll looks at start. A message of that window that already started a turn before the restart does not start a second one: core keeps the id of each message for 15 minutes. |
| `send_chunk_chars` | `4000` | Splits a long reply into messages of this size. |
| `dm_service` | `iMessage` | The service in a direct-message GUID Joshua builds, `<dm_service>;-;<handle>`. Set `any` when your server's GUIDs start with `any;`. |
| `unknown_sender` | `drop` | `reply` answers a stranger once. |

`/readyz` reports whether BlueBubbles answers a ping. A Mac that sleeps makes
that `false` for a while. Joshua does not stop for it, and the poll picks up
the messages when the Mac wakes.

## Voice

Joshua answers a spoken turn on an OpenAI-compatible route, so the voice front
end is yours to choose. Anything that can point an OpenAI client at a base URL
works: a Pipecat bot, a phone app, a smart speaker, `curl`. Joshua does the
listening and the speaking on no device of its own; it is the model behind
whatever does.

```yaml
channels:
  voice:
    allowed_callers:             # the fleet identities that may send a turn
      - voice
    thread: person               # person | device
    min_confidence: 0.6          # below this, do not trust the speaker name
    identity_hold_s: 120         # how long a device keeps its last identity
    unknown_sender: drop         # drop | reply
    max_text_chars: 4000
    model: claude-sonnet-5       # a spoken turn must answer fast
    idle_ttl_s: 300              # a voice session closes sooner than a chat
```

Give each person a voice handle. The value is whatever name your front end
sends for that person, such as the name of a speaker profile:

```yaml
people:
  - id: alex
    name: Alex
    handles:
      voice: alex
```

Each caller in `allowed_callers` needs its own `JOSHUA_TOKEN_<NAME>` in the
channels environment: the default `voice` caller reads `JOSHUA_TOKEN_VOICE`.
Then point the front end at `<channels>/v1/voice`, with that token as the API
key. `docs/contracts.md` has every field of the request and the reply.

```
curl -N http://localhost:8080/v1/voice/chat/completions \
  -H "Authorization: Bearer $JOSHUA_TOKEN_VOICE" \
  -H "Content-Type: application/json" \
  -d '{"model": "joshua", "stream": true, "user": "voice:office",
       "speaker": "person:alex", "speaker_confidence": 0.9,
       "messages": [{"role": "user", "content": "what is the weather"}]}'
```

### Who is speaking

One microphone in a room hears everybody, so the front end says who it thinks
is speaking and how sure it is. Joshua matches the name against
`people[].handles.voice`.

- A name with a score at or above `min_confidence` is that person. Joshua also
  remembers them as that device's identity for `identity_hold_s` seconds.
- A name with a lower score is not trusted. The device then keeps the identity
  it holds, so a short "yes" in the middle of a conversation stays with the
  person who was already talking.
- With no name and nothing held, `unknown_sender` applies: `drop` speaks
  nothing, `reply` says one sentence and ends the call. Nothing reaches the
  agent, and the refusal is in `GET /admin/guard/recent` with the name the front
  end sent, so you can add that person to `people`.

Joshua never adds a person from a voice turn. A name that the config does not
know stays a stranger.

Some front ends can never name a speaker with confidence. A mobile page has no
wake clip to score, so its own speaker identification always returns a weak
guess, on every turn. Set `channels.voice.device_defaults` to give such a
device a person outright:

```yaml
channels:
  voice:
    device_defaults:
      mobile: alex   # the mobile page always speaks for Alex
```

A device listed there is that person whenever the turn sends no name, and
also whenever it sends a name that `min_confidence` does not trust, exactly as
if it had named them with full confidence, and the identity hold refreshes the
same way. The owner declared who speaks on that device, so a weak guess never
overrides it. A trusted name still wins: a member the front end recognizes
with confidence on that device is still themselves, not the default.

### One conversation, or one for each room

With `thread: person` a member keeps one conversation wherever they speak: ask a
question in the office, walk to the kitchen, and carry on. The room still
reaches the agent, as framing on each turn, so "set a timer" sets it where you
are standing.

With `thread: device` each device holds its own conversation.

A guest always stays on their device, whichever setting you use: a guest device
is a place, not a person.

### How a spoken reply differs

A spoken turn takes the session profile it would take anyway, and adds one more
kernel prompt file to it. Nothing is taken away: a guest on a call still gets
the guest prompt, and a group still gets the group prompt.

The file ships in the core image, so a deployment that turns the voice channel
on writes no prompt of its own:

- `voice.md`: answer in one or two sentences, write speech and not a page, and
  use the two call markers.

It loads after the ordinary prompt, so where the two disagree about formatting,
the spoken rule is the one that stands. On any other channel it is not loaded.

Every profile, on a call or not, also loads `speech.md`: punctuate for the ear,
and write a number, a date, a year, a time, a temperature, a symbol or an
abbreviation the way a person says it, because the voice reads what you wrote.
It applies only to text that is heard: a reply on a call, or the text that the
agent gives to a tool that says it out loud, such as an announcement on a
speaker. A reply that is read on a screen stays as it is.

A voice session also runs on `channels.voice.model`, and it closes after
`idle_ttl_s` instead of `core.session_idle_seconds`.

### A reminder made by voice

A voice channel has no outbound send: it only answers the live call, so a
scheduled task's reply, or an event's reply, has nowhere to speak when it
targets a voice conversation. Set `channels.voice.deliver_via` to a message
channel type, and such a reply arrives there instead, addressed to the person
who set it:

```yaml
channels:
  voice:
    deliver_via: imessage   # or telegram
```

A member's roaming conversation carries a person, so "remind me at six to take
the chicken out" reaches `imessage:dm:<person id>` (or the `telegram`
equivalent) at six. A device conversation, such as a guest's, carries no
person, so a reminder set there is still dropped, with one log line naming
why. With `deliver_via` unset, every such reply is dropped, the same as
before this setting existed.

### What voice does not do yet

Joshua cannot start a call, so it cannot speak a reminder aloud on any device.
Give the agent an MCP server that speaks on your devices, and it can announce
through that instead.

## Webhooks

An external system can send Joshua an event. `channels` accepts it at
`POST /v1/events` from the identities in `channels.webhooks.allowed_callers`
(default `laptop`, `ci` and `viewer`; the viewer calls the `/v1/cli/` routes for its chat). Each caller needs its own `JOSHUA_TOKEN_<NAME>`.

The assignments container sends its reports, its questions, and the comments
of a person on the plan or the report of a completed assignment as events. To
let it, add `assignments` to the list:

```yaml
channels:
  webhooks:
    allowed_callers:
      - laptop
      - ci
      - assignments
```

Two shapes exist:

- A **named event** carries `event_type` and an optional `payload`. Core runs
  the skill file `skills/<event_type>.md`. See `events.md`.
- A **workspace message** carries `workspace` (a workspace id) and `text`. Core
  runs the text as a turn in the thread of that workspace, and nothing goes to
  an adapter. With `verbatim: true`, core only records the text there. A
  `destination` beside it is not used. See `workspaces.md`.
- A **message** carries `destination` and `text`. Core runs the text as one
  turn and delivers the reply to the destination. With `verbatim: true`,
  channels sends the text as it is and no model runs.

`destination` is a logical name from `channels.destinations`, such as
`everyone`, or a direct reference such as `telegram:dm:sam`. `image_urls` may
list `http` or `https` images. Channels downloads them into the attachment
pipeline. Channels refuses the `file:` and `data:` schemes.

Example:

```
curl -X POST localhost:8080/v1/events \
  -H "Authorization: Bearer $JOSHUA_TOKEN_LAPTOP" \
  -H "Content-Type: application/json" \
  -d '{"destination": "everyone", "text": "The garage door is open.", "verbatim": true}'
```

## Destinations

`channels.destinations` maps a logical name to a channel reference:

```yaml
channels:
  destinations:
    everyone: imessage:group:everyone
    sam: telegram:dm:sam
```

A reference is `<channel>:group:<group id>`, `<channel>:dm:<person id>`, or
`<channel>:<platform chat id>`. Skills, events, and scheduled tasks use the
logical name, so a move from one platform to another changes one line.

## Attachments

Every file that arrives goes through one pipeline:

1. Channels reads the file type from the bytes. It does not trust the file
   name or the platform.
2. It accepts images, PDF, and plain text. It skips any other type. A zip, an
   archive, and an executable are skipped on every channel.
3. A file over `channels.limits.max_attachment_bytes` (default 25 MiB) is
   skipped. The message still goes through.
4. It converts an image to JPEG when needed and scales it to at most 1568 px
   on the long edge and about 600 KB.
5. It refuses an image with more pixels than it can safely decode, so a small
   file cannot exhaust the memory of the container.
6. It stores the file as `YYYY-MM-DD-HHMMSS-<name>.<ext>` in the configured
   timezone. A file from a direct message goes to
   `people/<id>/attachments/YYYY/MM/`. A file from a group goes to
   `shared/attachments/<group>/YYYY/MM/`.
7. It reads the text of a PDF that has a text layer, and of a text file, and
   writes it to the metadata file beside the attachment. A PDF is untrusted,
   so the parse runs in a process of its own with a memory limit, a CPU limit,
   and a timeout. A PDF that holds no text layer gives nothing here: the
   describer in core reads that one. Text past
   `attachments.extract.max_chars` is cut, and the metadata file says
   `text_truncated`: the turn note and `read_file` then tell the agent that it
   holds the first part of the file only.

The web chat of the viewer attaches one photo, one PDF, or one text file per
message, and it takes a text file as `.txt`, `.csv`, `.tsv`, `.md`,
`.markdown`, or `.json`, whatever MIME type the browser gives it. A text file
is stored with a `.txt` extension; the name the person gave it is in the
metadata file as `original_name`, which is the name the turn, the chat screen,
and `list_files` show.

Core then describes the file and names it after what it holds. See
`attachments` in [docs/config.md](config.md) and
[docs/data-layout.md](data-layout.md).

A file is served only once core has filed it under its final name, so the
message of the web chat shows a placeholder of the size of a thumbnail until
then, and never a broken image. The chat socket says when the file is ready,
and the placeholder becomes the picture with no reload
([contracts.md](contracts.md#the-chat-socket)). A reload before that shows the
placeholder again, because the state of the file is on the server. A PDF and a
text file show a chip with the name of the file, in the composer and in the
message.

The agent reads a stored file with the `files` tool. A file whose text was
already read gives that text back, so the picture is read one time. The agent
cites a file in a journal post by its full path.

`channels.limits.attachment_retention_days` (default `365`) deletes stored
files older than that. `0` keeps every file. `keep_originals: true` also
stores the untouched original next to the stored file. Retention never reaches
`wiki/attachments/`, so a picture a page uses is kept for as long as the page.

## Limits

| Setting | Default | What it does |
|---|---|---|
| `max_text_chars` | `8000` | A longer message is cut to this length. |
| `max_attachment_bytes` | `26214400` | A larger file is skipped. It is also the upload limit of the web chat, in the page, in the viewer's chat route, and in the ingress the chart renders. |
| `per_handle_per_minute` | `20` | Messages one handle may send per minute. |
| `attachment_retention_days` | `365` | Age at which a stored file is deleted. |
| `keep_originals` | `false` | Also keep the original bytes of an image. |
