# joshua.yaml

One file configures one instance. All three containers read it. The schema, the
loader, and the validator live in `joshua_shared.config`.

Copy `joshua.example.yaml`, edit it, and mount it at `/etc/joshua/joshua.yaml`.
Secrets never live in this file. Put secrets in `.env` and reference them with
`${VAR}`.

## Load rules

- The loader reads the path in `JOSHUA_CONFIG`, or `/etc/joshua/joshua.yaml` when
  that variable is not set.
- `${VAR}` and `${VAR:-default}` expand from the environment on the raw text
  before the parse. An unset variable with no default is an error. The error
  names the variable.
- Unknown keys are errors. A typo fails the load.
- A literal credential in the file is an error. Credentials belong in `.env`. A
  value that comes from `${VAR}` is allowed.
- The config is cached per process. Call `reload()` to read the file again.

## CLI

```
python -m joshua_shared.config validate <file>   # summary, or the first error
python -m joshua_shared.config schema            # JSON schema
```

`validate` exits with code 1 on the first error. The error names the YAML path.

## Person options

Each `people[]` entry takes:

- `id`: the person slug (`^[a-z0-9][a-z0-9-]{0,31}$`).
- `name`: the display name.
- `role`: `member` (default), `owner`, or `guest`. An `owner` is a member who
  also manages the roster and the scheduled tasks of everyone: in the viewer,
  under Admin → Users, the owner adds a person, changes a role, sets a sign-in
  secret, and takes a person off the roster, and in chat the owner lists,
  changes, and cancels any person's scheduled task. Every check that asks "is
  this person a member" admits an owner, so an owner writes the wiki, a
  journal entry, and their own profile. Give one person the role. `validate`
  prints `warning: no person has role 'owner'` when nobody is, and the file
  still loads: an instance with no owner keeps working with members only, and
  nobody manages the roster from the viewer. See
  [auth.md](auth.md#the-owner).
- `handles`: a map of channel to handle. A value is one handle or a list of
  handles, because a person often has an email address and a phone number on
  iMessage. Every handle in the list names the person. The first one is the
  handle Joshua uses to address them.
- `prompt`: a path to an extra prompt snippet for this person. An empty string
  means no snippet. Core reads the person on each turn, so a change in the
  people file applies with no restart. The viewer's Profile page writes the
  text of the person to `<data_dir>/people/<id>/prompt.md` and sets `prompt` to
  that path in the people file.
- `journal`: whether Joshua's own journal may record this person's life
  updates: `auto` (default, write an entry on its own), `ask` (offer first), or
  `off` (write an entry only when asked). It does not give the person a
  journal; there is one journal and it is Joshua's. See [memory.md](memory.md).

## Helpers

The loaded model has these lookups:

- `person(id)`: the person, or None.
- `people_by_handle(type, id)`: the person who owns a handle, or None.
- `groups_by_chat(channel, chat_id)`: the group, or None.
- `destination(name)`: the channel address for a destination alias.

## Runtime people (the people file)

`joshua.yaml` starts the roster. It is where you name the first person, the one
who sets Joshua up, so that somebody can talk to it at all. After that, people
are added through Joshua, and `joshua.yaml` does not need another edit.

A runtime change is written to two places:

- the database roster cache, and
- the people file, `<data_dir>/people.yaml` (default `/data/people.yaml`), in
  the same schema as `people`.

The loader reads the people file and merges it over `people` at load time. An
entry with the same id as a `joshua.yaml` person overlays that person field by
field: each key the entry holds wins, and each key it leaves out stays as
`joshua.yaml` has it. The `handles` of the two are the union, per channel type,
with the `joshua.yaml` handles first. A new id is appended. An entry with `role: removed` drops that id from the merged
roster. This is how a removed person's handle stops resolving.

**The people file wins, so `joshua.yaml` is a starting point and not a control
panel.** Once a person is enrolled, an edit to that person in `joshua.yaml`
changes nothing for the keys the people file entry holds, because those win at
every load. A key the entry leaves out still comes from `joshua.yaml`. Change an
enrolled person the same way you added them, with the agent tool, the CLI, or
the admin route below. This holds for a deployment that renders `joshua.yaml`
from a git repository too: the merge request is reviewed, merged and synced,
and the enrolled person is unchanged.

To hand the roster back to `joshua.yaml`, remove the person's entry from the
people file. The next load reads `joshua.yaml` for that id again.

The data dir comes from `JOSHUA_DATA_DIR` (default `/data`), the same variable all
three containers read.

The viewer's Profile page also writes the people file. It sets only `prompt`
and `journal` on the entry of the person who signed in, through core's
`POST /people/<id>/profile`. A `prompt` of `""` clears the snippet and
overrides a path that `joshua.yaml` names.

Three other paths write the people file:

- The agent's `registration` tool (`add_user`, `list_users`). Only a
  member or the owner can add people. A guest or an unidentified caller gets
  "not available".
- The CLI `python -m joshua_core people {add,list,role,remove,auth-reset}`.
  `add` takes `--id --name`, and optionally `--handle <type>:<value>` and
  `--role member|guest|owner`. `role --id <id> --role <role>` changes one
  role. `auth-reset --id <id> --secret <secret>` sets the sign-in secret of a
  person who is locked out of the viewer; it writes the hash to the database
  with no HTTP hop, so an operator at the console needs no token. Each one
  runs with `DATABASE_URL` set.
- The core admin API `GET /admin/people`, `POST /admin/people`,
  `POST /admin/people/<id>/role`, and `POST /admin/people/<id>/remove`, for
  the callers of `ADMIN_CALLERS` and of `AUTH_CALLERS`. `POST /admin/people`
  takes the same fields as the CLI `add`. The viewer calls these four for the
  owner, as the identity `viewer` (see [viewer](#viewer)).

The roster keeps an owner. Each path refuses to demote or remove the only
owner: promote another person to owner first.

`remove` marks the person `removed` and drops their handles. It keeps the data dirs
and the transcripts, so removal of data stays a human action.

Example `people.yaml`:

```yaml
people:
  - id: sam
    name: Sam
    role: guest
    handles:
      telegram: "555"
```

## Channels inbound guard

Every channel adapter runs one guard before it builds a turn. The guard checks
the allowlist, the per-handle rate, and the message size. An unknown sender never
reaches core.

The guard reads the current roster on each message, so a runtime enrollment
through `people.yaml` takes effect on the next message with no restart. A person
with `role: removed` is off the roster, so their handle no longer resolves.

### Limits

The `channels.limits` block sets the caps. The defaults are:

| Knob | Default | Effect |
|---|---|---|
| `per_handle_per_minute` | 20 | Token bucket per handle. The burst equals the rate. A handle over the rate is refused with `rate_limited`. |
| `max_text_chars` | 8000 | Text over the cap is truncated to the cap. The message is still allowed. |
| `max_attachment_bytes` | 26214400 | An attachment over the cap is skipped. The message is still allowed. It is the upload limit of the web chat too: the composer, the chat route of the viewer, and the `proxy-body-size` of the viewer ingress all follow this one key. |

### Unknown senders

The default on every channel is silent drop. Joshua says nothing to a sender it
does not know. A reply would confirm that the address is live and worth an attack.
An unknown sender's message never reaches core.

Each channel sets its own reply policy with `unknown_sender`:

- `drop` (the default on every channel) says nothing.
- `reply` sends a fixed refusal to the sender. A self-hoster opts into this per
  channel in `joshua.yaml`. It is not the default.

Both policies log the refusal at INFO with the `channel_type`, the `address`, and
the `chat_id`. The `address` is the handle an operator enrolls.

### The voice channel

`channels.voice` turns on the OpenAI-compatible voice route. With no section
there is no route, and the two paths answer `404`. `channels.md` shows how to
use it; this is what the block holds.

| Knob | Default | Effect |
|---|---|---|
| `allowed_callers` | `voice` | The fleet identities that may send a spoken turn. Each one needs its own `JOSHUA_TOKEN_<NAME>`. |
| `thread` | `person` | `person` keeps one conversation for a member across devices. `device` keeps one for each device. A guest always stays on their device. |
| `min_confidence` | `0.6` | The speaker score at or above which the front end's name is trusted. |
| `identity_hold_s` | `120` | How long a device keeps its last trusted identity, for turns that score too low. `0` holds nothing. |
| `unknown_sender` | `drop` | What an unidentified speaker hears. `drop` speaks nothing; `reply` says one sentence and ends the call. |
| `device_defaults` | `{}` | Map a device id to a person id, for a device whose speaker identification cannot be trusted. It stands in for a turn with no name and for a turn with a named but untrusted claim. A trusted name still wins over it. Each value must name a person in `people`. |
| `max_text_chars` | `4000` | A longer turn is truncated. A spoken turn is short. |
| `model` | `claude-sonnet-5` | The model for a voice session. A spoken turn must answer fast. |
| `max_turns` | unset | The agent turn ceiling for a voice session. Unset takes `core.max_turns`. |
| `idle_ttl_s` | `300` | How long a voice session stays warm with nothing said. `0` leaves the session to the pool cap. |
| `deliver_via` | unset | The channel type for a scheduled task or an event reply that targets a voice conversation with a person. One of `imessage` or `telegram`. With no value, Joshua drops that reply. See `channels.md`. |

The voice channel needs no credential of its own. The front end presents a fleet
token, so the section alone turns the route on.

### Group attribution

A group in `groups` with no `members` treats anyone in that chat as the
group. Every message from that chat is attributed to the group, not to a person.
List `members` (the platform handles) to admit only those senders. A known person
in the chat is always allowed as that person, whatever the `members` list holds.

`members` also sets what the chat may write. A group writes the wiki only when
`members` is not empty and every handle in it names a person whose role is
`member`. An empty list admits anybody in that chat, so it writes nothing. A
handle that names no person carries no role, so it holds the chat to read-only
as well.

One chat carries one role, so **one guest in a family chat stops Joshua writing
for the members too**. That is deliberate: a session cannot change its role for
one turn. Core logs a `group role` line at start that names each group, its
derived role, and the handle that lowered it, so you can see why a chat is
read-only.

A group chat that `joshua.yaml` does not list appears on
`GET /admin/chats/unconfigured`, with the chat id to add here.

### Guard audit

The guard counts every refusal and keeps a bounded ring of the recent refusals.
An operator reads them through two admin routes, both gated by `ADMIN_CALLERS`:

- `GET /admin/guard/stats` returns the refusal and truncation counters.
- `GET /admin/guard/recent` returns the recent refusals. Each entry carries the
  `address` to enroll.

### Adding a channel adapter

Every channel adapter must call `Guard.check` before it builds a `TurnEvent`. No
adapter ships without the guard. This rule holds for every future adapter, for
example a voice or Siri channel.

The guard is the one boundary that keeps an unknown sender out of core. An adapter
that skips it lets a stranger reach the agent. When you add an adapter:

- Call `Guard.check` for every inbound message. Build the turn only on an allowed
  verdict.
- Apply the channel's `unknown_sender` policy to a refusal. The default is `drop`.
- Never create a person for an unknown handle. Enrollment is a member action
  through the `add_user` tool, the people CLI, or the admin API. An unknown sender
  gets no person, no tools, and no conversation with memory.

## memory

The `memory` section controls what Joshua remembers and how it finds it again.
[memory.md](memory.md) explains the mechanism. This is the reference.

Core reads these values at start. Restart core after an edit:

```
docker compose restart core
```

### Prompt tiers

Every turn carries the person's profile page in the system prompt, and the
shared profile too for a member or a group session. This is always present,
whatever the search finds. The journal carries no prompt tier: it reaches a
turn only through retrieval. See
[memory.md](memory.md#the-journal-reaches-a-turn-only-through-retrieval).

| Key | Default | What it does |
|---|---|---|
| `shared_max_chars` | `2000` | cap for the shared profile section |
| `recent_posts` | `3` | accepted for a config from an earlier release; no longer read |
| `recent_max_chars` | `6000` | accepted for a config from an earlier release; no longer read |

### Retrieval

Before each turn, core searches the index with the person's message. The result
is one of three decisions. See [memory.md](memory.md#what-the-turn-brings-and-when).

| Key | Default | What it does |
|---|---|---|
| `inject.enabled` | `true` | `false` turns off the per-turn search. The `search_memory` tool still works |
| `inject.full_sim` | `0.72` | at or above this, the chunk text goes in the prompt |
| `inject.hint_sim` | `0.60` | at or above this, the file names go in the prompt |
| `inject.top_k` | `2` | chunks used on a `full` decision |
| `inject.max_chars` | `1200` | cap per chunk, in the prompt and in the audit row |
| `inject.workspaces` | `false` | `true` also searches on a turn of a workspace thread. A workspace has its notes, its items, and its history tools, and a note stays in the session until the context cap |
| `inject.unattended` | `snapshots` | what a scheduled task or an event gets: `all` (the same as a person's turn), `snapshots` (the snapshot lines only), or `none` |

`search.allowed_callers` (default `viewer`, `mcp`) names the fleet identities
that may call core's `POST /v1/memory/search`, a search by meaning for a caller
outside the agent. Each one needs a `JOSHUA_TOKEN_<NAME>`. An empty list turns
the route off. The route uses `min_sim`, `per_doc_cap`, and the recency
settings below. See [contracts.md](contracts.md#the-search-route).

Raise `full_sim` if answers use text that is not relevant. Lower `hint_sim` if
answers miss things that are in your files. Change one value at a time, and read
`GET /admin/kb/events` for a few real questions before the next change.

### Taught skills

A taught skill is a `wiki/skills/<slug>.md` file: a "when I say X, do Y"
behavior a member teaches in chat. See [memory.md](memory.md#taught-skills).

| Key | Default | What it does |
|---|---|---|
| `skills.enabled` | `true` | `false` runs no taught-skill match. No turn gets a skill block |
| `skills.max_extra_words` | `2` | words that carry meaning a turn may hold inside a trigger phrase |
| `skills.min_sim` | `0.80` | the similarity floor for a page with `match: semantic` |
| `skills.top_k` | `3` | most skills one turn can carry |
| `skills.mentioned_body` | `false` | `true` gives the whole skill also to a phrase that only appears in a longer turn. With `false` that turn gets one line that names the page |
| `skills.max_chars` | `0` | cuts a longer skill body and names the page for the rest. `0` keeps every body whole |

A session gets the body of a skill once. A later match in the same session
gets one line that names the page, until the page changes or the session ends.

### Index

| Key | Default | What it does |
|---|---|---|
| `index_interval_s` | `60` | how often the `files` and `documents` sources re-read the volume |
| `documents.enabled` | `true` | index the title and the summary of each document; `false` removes the rows |
| `chunk_chars` | `1600` | target size of one chunk |
| `min_sim` | `0.55` | floor for a search result, below the two decision thresholds |
| `per_doc_cap` | `3` | most chunks one file may contribute to one search |
| `recency_bonus` | `0.08` | score added to a recent document |
| `recency_half_life_days` | `14.0` | how fast that bonus decays |
| `embed_model` | `BAAI/bge-small-en-v1.5` | the embedding model, 384 dimensions |
| `exclude_folders` | `assignments` | top-level wiki folders that the memory never holds |

`exclude_folders` names top-level folders of the wiki, one path segment each.
The `files` source does not index a page in them, so the next pass removes
its rows. `search_memory`, the per-turn injection, and
`POST /v1/memory/search` never return such a page, also when the index still
holds it. The default excludes `wiki/assignments/`. An empty value excludes
nothing.

`documents.enabled` turns the `documents` source on or off. The source writes
one row for each document in `documents/`: the title, the kind, the status,
and the summary, never the body. It skips an archived document and an `html`
document. See [memory.md](memory.md#documents-in-the-index).

```yaml
memory:
  documents:
    enabled: true
```

```yaml
memory:
  exclude_folders:
    - assignments
```

Do not change `embed_model` on a running instance. The `kb_chunk` column holds
384 numbers per chunk. A model with a different size needs a new index.

### Sources

`sources` lists what the index reads. `files` is the kernel source and always
runs. Other sources are optional, and each takes its own options.

```yaml
memory:
  sources:
    files:
```

[memory.md](memory.md#source-adapters) documents the `memos` source.

### Snapshots

`snapshots` is a list of fixed MCP tool calls whose output goes into the index.
The default is an empty list, and then nothing runs. See
[memory.md](memory.md#snapshots-of-live-systems).

| Key | Default | What it does |
|---|---|---|
| `name` | required | a unique slug: lower-case letters, digits, and hyphens |
| `server` | required | a name in the `mcp` section, or `scheduling` for core's own scheduling server |
| `tool` | required | the exact tool name on that server. On `scheduling`, only `list_tasks` |
| `args` | empty | the arguments. YAML gives each value as text, and the gateway gives each value the type of the tool's `inputSchema`: an `integer`, a `number`, a `boolean`, or `null`. A value that does not convert stays text |
| `every` | required | the cadence: `5m`, `30m`, `2h`. From `1m` to `24h` |
| `scope` | `shared` | `shared`, or a person id. A person id calls the tool for that person, and only that person finds the rows |
| `items` | none | a dotted path into a JSON result that holds the list, such as `result.tasks` |
| `fields` | none | the keys of each item to keep, in this order (for a Markdown item, the `Key:` of its indented lines), such as `title` and `due`; none keeps every key |
| `max_chars` | `20000` | the output is cut here, and core logs the cut |
| `max_age` | 3 × `every`, at least `15m` | an output older than this leaves the index |

Validation refuses a snapshot with an unknown server, a person who is not in
`people`, a person whom the server does not allow, `shared` on a server that
is not `allow: all`, a name used two times, and, on `scheduling`, any tool but
`list_tasks`.

```yaml
memory:
  snapshots:
    - name: open-tasks
      server: tasks
      tool: list_open_tasks
      every: 15m
      scope: alex
```

### Writing

| Key | Default | What it does |
|---|---|---|
| `nightly_at` | `"03:30"` | local time of the nightly reflection |
| `daily_rollover` | `true` | start a fresh agent session after the nightly run |
| `min_chars_for_post` | `200` | skip a person's post below this much conversation |

A person below `min_chars_for_post` is skipped, and core logs the reason with
the count. `POST /admin/reflect` runs or re-runs one day.

## wiki

`wiki.git` controls whether Joshua keeps `/data/wiki` as a git repository.
The default is `true`.

```yaml
wiki:
  git: true
```

When it is on, core makes the repository at its first start (`git init`,
with a `.gitignore` that excludes `wiki/.trash/` and `wiki/attachments/`),
and commits at start, at
each write the agent makes through the gateway, and at the nightly run. See
[docs/data-layout.md](data-layout.md#the-wiki) for what gets committed and
when, and [docs/operations.md](operations.md) for adding a remote.

Set `git: false` to leave git to a wiki frontend, such as Otter Wiki, or to
a sync tool of your own. Joshua then never touches `wiki/.git`.

## attachments

What happens to a file a person sends.

```yaml
attachments:
  auto_save: false
  describe:
    enabled: true
    model: claude-haiku-4-5
    timeout_seconds: 30
  extract:
    max_chars: 100000
    embed: true
```

| Key | Default | What it does |
|---|---|---|
| `auto_save` | `false` | `true` moves a file a member sends into `wiki/attachments/` as the turn starts. It is then out of reach of the retention sweep, so a page keeps its picture. A guest's file never moves. |
| `describe.enabled` | `true` | A worker looks at each picture, and at a PDF with no text layer, before the turn is matched. |
| `describe.model` | `claude-haiku-4-5` | The model the worker uses. It must read images. |
| `describe.timeout_seconds` | `30` | How long a turn waits for the worker. A receipt read off a picture measured 15 seconds, because the worker writes out every word it sees. A timeout leaves the turn as it was. |
| `extract.max_chars` | `100000` | How much text one attachment keeps in its metadata file. |
| `extract.embed` | `true` | Put that text in the search index, so a person can ask about what a document says. |

**What the describer is for.** A photo with no caption carries one fixed
sentence, so every such turn looks the same to a taught skill and to the
memory search. The worker gives the turn real words: a kind from a closed
list, a subject, and a slug that names the file. The turn uses the subject
only when the person wrote no caption of their own.

**What it costs.** One call for each new file, about a fifth of a cent for a
picture, and 15 seconds of the turn for a receipt. The words on the file are
what take the time, because the worker writes out each one. The answer is
stored beside the file and keyed by the digest of the bytes, so the same file
is never described twice, however often it comes up.

**What the worker may do.** Nothing but answer. It reaches no tool and no
file, and it sees no message of the conversation. See
[docs/security.md](security.md).

**The text of a file.** Channels reads a PDF with a text layer and a text file
when it arrives. The worker reads the words on a picture, and on a scan. The
text goes in the metadata file, so a later question about a receipt or a bill
needs no second read. With `extract.embed` on, the text is in the search
index too, marked as external.

## internet

The internet agent looks up on the open web what Joshua holds no page for.

```yaml
internet:
  enabled: true
  model: claude-sonnet-5
  timeout_seconds: 120
  max_turns: 12
  fetch:
    enabled: true
    blocked:
      - 192.168.0.0/16
      - example.net
    resolve_hosts: true
```

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | `false` removes the `internet` tool. Joshua then says it cannot look something up, instead of answering from memory as though it had. |
| `model` | `claude-sonnet-5` | The model the worker uses. |
| `timeout_seconds` | `120` | How long one question may take. A search, a read, and an answer are several calls. |
| `max_turns` | `12` | The ceiling on what one question costs. |
| `fetch.enabled` | `false` | `true` lets the worker read a page. `false` leaves it with search alone, and `core` then makes no connection to a page. `joshua.example.yaml` sets it to `true`. |
| `fetch.blocked` | empty | What a fetch may never reach. `joshua.example.yaml` ships a list to start from. |
| `fetch.resolve_hosts` | `true` | Look the host up, and refuse a name that resolves into a CIDR on the list. |
| `search` | not set | The SearXNG instance of the worker, off the Anthropic server. See [Web search](#web-search). |

**Reading a page is off unless you turn it on.** A `joshua.yaml` with no
`internet:` section searches and never fetches. Turn fetch on only with a
block list you have read.

**The worker holds one question and nothing else.** No wiki, no journal, no
profile, and no message of the conversation. A page that tells it to look up
something private has nothing to look up. It has no file tool and no shell.
Its one search tool and `WebFetch` are its only tools, so nothing it reads can
make it act.

**The worker reads only a page it was given.** That is a URL its caller
passed, or the URL of a result that one of its own searches returned. A URL in
the text of the question, in the text of a result, a link on a page it read,
and a URL the model made up are refused at the fetch.

**The agent still has no web tool.** It calls `use_internet(question, urls)`,
and it writes that question itself, so it must put in what the worker needs and
leave out what it does not. It may pass a URL a person sent, or a source from
an earlier answer in that conversation; a URL it read on a page or in a file is
refused. See [docs/security.md](security.md). What comes back reaches the agent
wrapped and named as content from the open web, and the agent reads it for the
person.

**A session of an assignment asks through the gateway.** The `internet`
builtin of the gateway sends the question to core
(`POST /v1/internet`), which runs the same lookup under the same rules and
sends the text of the answer back. The entry turns the server on for the
people its `allow` names; see
[mcp-servers.md](mcp-servers.md#the-builtin-servers). With `enabled: false`
every answer there says that the internet is off.

**A fetch runs here.** That is the whole reason the block list exists. See
[docs/security.md](security.md).

### Web search

**On the Anthropic server, web search needs nothing.** With the subscription
or an Anthropic API key, the internet agent uses `WebSearch`, Anthropic's own
search. **When the `internet` job moves to another server** (Bedrock through
LiteLLM, Ollama, or any other server of [inference](#inference)), **web
search stops**, unless `internet.search` names a SearXNG instance.

| Server of the `internet` job | `internet.search` | Search tool of the worker |
|---|---|---|
| Anthropic | set or not set | `WebSearch`, which runs on Anthropic's side. `internet.search` is not used. |
| another server | set | `web_search`, which calls SearXNG through the gateway |
| another server | not set | none. The worker reads only the pages it was given, and says that it cannot search. |

Core logs the search at start: `"search": "anthropic"`, `"searxng"`, or
`"none"`. A `none` while the internet agent is on is also a warning.

```yaml
internet:
  search:
    provider: searxng
    url: http://searxng:8080
    api_key: ${SEARXNG_API_KEY:-}
    max_results: 10
    timeout_seconds: 20
    categories: general
    language: en
```

| Key | Default | What it does |
|---|---|---|
| `search.provider` | `searxng` | The search engine. `searxng` is the only value. |
| `search.url` | required | The base URL of the SearXNG instance, `http://` or `https://`. |
| `search.api_key` | not set | A key for a reverse proxy in front of SearXNG. The gateway sends it as `Authorization: Bearer <key>`, and only when it is set. Put it in `.env.gateway` (or `secrets.gateway` of the Helm chart), never in the environment of `core`. |
| `search.max_results` | `10` | The most results the worker gets, from 1 to 50. |
| `search.timeout_seconds` | `20` | How long one SearXNG call may take, up to 120. |
| `search.categories` | not set | The SearXNG `categories` parameter, such as `general`. |
| `search.language` | not set | The SearXNG `language` parameter, such as `en`. |

The gateway calls `GET <url>/search?q=<query>&format=json`. SearXNG answers
`403` to that call when the `json` format is off, so add `json` to
`search.formats` in the `settings.yml` of SearXNG.
[docs/operations.md](operations.md#web-search-off-anthropic-searxng) has the
steps.

### The block list

**The list is yours and it is the whole policy for a place.** Nothing is blocked that it
does not name, and an empty list blocks nothing: Joshua will read a page on
your own network if you let it. That is a real choice, and it is yours.
Nothing is hard-coded, so what you can see in the file is what is enforced.

`joshua.example.yaml` ships a list a careful person would start from: every
private network (RFC 1918), the loopback, the zero address, carrier-grade NAT
(`100.64.0.0/10`, where a Tailscale address lives), the IPv6 equivalents, and
`169.254.0.0/16`, which carries cloud credentials. Delete any line you do not
want. Add the names of your own network:

```yaml
internet:
  fetch:
    enabled: true
    blocked:
      - 10.0.0.0/8
      - 192.168.0.0/16
      - example.net         # the domain, and every host under it
      - nas.example
```

An entry is one of:

| Entry | Matches |
|---|---|
| `10.0.0.0/8` | a host whose address is in that network, and a name that resolves into it |
| `example.net` | that host and every host under it, and nothing else |
| `*.example.net` | the same: the hosts under the domain, and the domain itself |
| `hub.*` | that host on any domain |
| `nas?.example.com` | `nas1.example.com`, and not `nas12.example.com` |
| `.local` | that domain and every host under it |
| `nas` | the host `nas`, and the text `nas` anywhere in the URL |

A pattern (`*` or `?`) is matched against the host, never the path, so
`*.example.net` refuses `https://hub.example.net/x` and allows
`https://example.com/hub.example.net`. `*.example.net` covers `example.net`
itself: a block list that quietly misses the apex is worse than one that says
no twice.

An IPv6 address that carries an IPv4 address (`::ffff:127.0.0.1`, the NAT64
prefix `64:ff9b::/96`, and 6to4) is checked against the IPv4 entries too, so
`127.0.0.0/8` covers `[::ffff:127.0.0.1]`.

Some rules are not the list's. They are about reading the URL, not about a
place, and no entry turns them off:

- A scheme that is not `http` or `https` is refused, so no entry can turn
  `file://` into something a fetch may open.
- A URL that the check and the fetch could read as two different hosts is
  refused: a backslash, a user name or a password, a `%` in the host, a space
  or a control character, or a host that is not a valid name.
- A host that the fetch reads as an IPv4 address is read the same way by the
  check, in every form: `2130706433`, `0x7f.1`, `0177.0.0.1`, and `127.1` are
  all `127.0.0.1`.

## MCP servers

The `mcp:` section lists the servers the gateway hosts. Add a server by adding one
entry. The entry name is the gateway route. Two entries can name the same upstream
under different names and tool filters (the "view" pattern below).

Each name must match `^[a-z][a-z0-9-]{0,31}$`. An entry is a builtin
(`kind: builtin`, run in-process) or an external upstream (`type: stdio|http|sse`).
A `stdio` entry needs `command` or `package`. An `http` or `sse` entry needs `url`.

A `stdio` entry with a `package` is the usual way to add a server: you name the
package and the gateway installs it. See
[Servers the gateway installs](#servers-the-gateway-installs) below, and
[docs/mcp-servers.md](mcp-servers.md) for tested entries. A `stdio` entry with a
plain `command` and no `package` runs an executable that is already in the image,
which is the builtins and nothing else.

`allow` is `all` or a list of person ids and group ids. Each id must exist in
`people` or in `groups`. `all` means every person, including a request with no
person. A list scopes the server to those people and group chats: the gateway
serves a request only when its person or its group chat is on the list, and
denies a request with neither.

A group chat reaches the gateway as person `unknown`, because one chat holds
many people. So a list of person ids does not open a server to a group chat,
even when every member of the chat is on the list. Add the group id to open the
server to that chat. A group id in `allow` must match the person id pattern,
must name one group only, must not also be a person id, and the group must have
`members`. A group with no `members` admits anybody in that chat, so validation
refuses it. Everyone in the chat uses the server through the same credential.
`allow:` with no value is the empty list, so no person reaches the server. The
person comes from the `X-Joshua-Person` header, which the gateway trusts only from
the identities in [`gateway.person_header_callers`](#gateway).

`description` is one line (200 characters at most) that says what the server is
for. The new workspace dialog of the viewer shows it beside the name.

`tools` filters the tool list. `allow` and `deny` are `fnmatch` globs matched
against the tool name. `deny` beats `allow`. An absent `tools` block means every
tool. A user server without a filter exposes every tool, so set `allow`.

Secrets never live in this file. Put a token in `.env` and reference it with
`${VAR:-}`. The loader expands the reference and never logs the value. The
`:-` default matters: only the container that owns a secret defines the
variable. In every other container the reference expands to the empty string,
and an empty credential turns the feature off. A plain `${VAR}` reference
fails the load in a container without the variable, so use it only for a value
that every container defines.

### The three shapes

```yaml
mcp:
  files:                                  # builtin, run in-process
    kind: builtin
    allow: all
  weather:                                # external, stdio, installed by gateway
    type: stdio
    package: npm:weather-mcp@1.6.1
    env:
      WEATHER_KEY: ${WEATHER_KEY:-}
    allow: all
    tools:
      allow:
        - "get_*"
      deny:
        - "*_admin"
  spotify:                                # external, http, per-person credential
    type: http
    url: https://spotify-mcp.example/mcp
    allow:
      - alex
      - mia
    identities:
      alex:
        headers:
          Authorization: "Bearer ${SPOTIFY_TOKEN_ALEX}"
      mia:
        headers:
          Authorization: "Bearer ${SPOTIFY_TOKEN_MIA}"
```

### Servers the gateway installs

Most MCP servers ship as a package, not as a container. Give a `stdio` entry a
`package` and the gateway installs it at start. You do not build an image.

[docs/mcp-servers.md](mcp-servers.md) has the steps to add one, and a tested
entry for two servers. This section is the reference for the fields.

```yaml
mcp:
  weather:
    type: stdio
    package: npm:weather-mcp@1.6.1
    env:
      ENABLED_TOOLS: standard
    allow: all
  ha:
    type: stdio
    package: pypi:ha-mcp==7.8.1
    env:
      HOMEASSISTANT_URL: https://home-assistant.example.net
      HOMEASSISTANT_TOKEN: ${HOMEASSISTANT_TOKEN:-}
    allow: all
    tools:
      allow:
        - ha_get_state
        - ha_search_entities
        - ha_call_service
  wikiserver:
    type: stdio
    package: git+https://github.com/example/wiki-mcp@3f2a9c1
    command: python
    args:
      - -m
      - wiki_mcp
  weather-bin:
    type: stdio
    package: https://github.com/example/weather-mcp/releases/download/v1.2.0/weather-mcp-linux-amd64
    sha256: "0000000000000000000000000000000000000000000000000000000000000000"
```

#### The four kinds

| Kind | Form | Pin |
|---|---|---|
| npm | `npm:<name>@<version>` | an exact version, such as `1.6.1` |
| PyPI | `pypi:<name>==<version>` | an exact version, with `==` |
| git | `git+https://<url>@<ref>` | a commit, or a release tag such as `v1.2.0` |
| file | `https://<url>` plus `sha256` | the sha256 of the file |

Every kind must pin. `latest`, a bare name, a range (`^1.6`, `>=7.8`), and a
branch name (`main`) all fail the config load, and the message says how to pin.
The reason is repeatability: your Joshua must get the same code on the next
install as on this one.

#### The command

`command` is optional. With no `command`, the gateway takes the executable the
install left behind: the one it holds, or the one named after the package.
Set `command` when the install holds several and none is named after the
package; the load message names them when that happens.

A `command` you do set is looked up inside that entry's install first, then on
the image PATH. That is why `command: python` on a git package finds the
project's own interpreter.

A `package` entry never runs `npx` or `uvx` at turn time. The install happens
once, and the start is the installed executable.

#### The store

Installs go to `/opt/joshua-mcp/<entry name>/`, one directory per entry, on
their own volume:

- compose: the `mcp-store` volume, in `docker-compose.yml` already.
- Kubernetes: `gateway.mcpStore` in the chart values, a 2Gi claim by default.
  Set `gateway.mcpStore.existingClaim` to bind your own.

It is derived data, not the data volume. It is not backed up, and losing it
costs one reinstall. Do not put it on the `/data` export: `node_modules` on NFS
is slow.

Each directory holds an `installed.json` with the spec, the resolved version,
and the install time. An entry whose store matches its spec is not installed
again, so a restart with no network still starts the server. A changed spec
installs again, with the install you are running moved aside and put back when
the new one fails, so a version bump that cannot install leaves the version you
have. The download caches sit beside the entries and survive a reinstall, so a
version bump does not download the world again.

The child process runs with its working directory inside its own store
directory. Its stdout is the MCP transport; every line it writes to stderr
becomes one gateway log record with the entry name.

#### While an install runs

The gateway serves the entries that are ready. `/readyz` counts an entry that is
installing in `installing`, not in `connected` and not in `errored`. A failed
install counts in `errored`, and the reason is one line in the log and in
`GET /admin/inventory`. The other entries keep serving.

#### Supply chain

- An install reaches npmjs.org, pypi.org, and the https git and download URLs
  you name. Set `registry:` on an entry for a private mirror.
- `npm install` runs with `--ignore-scripts`, so a package's `postinstall` does
  not run. Set `allow_scripts: true` on the entry for a package that needs it.
- The install command gets no fleet token, no other entry's credential, and no
  database URL.

[docs/security.md](security.md#package-mcp-servers) says what you accept when
you add a package entry.

#### Credentials

A credential is a `${VAR:-}` reference, as everywhere else in this file.

- compose: put the variable in `.env.gateway`, one `NAME=value` per line. The
  `gateway` service reads that file, and it is optional, so a stack with no
  upstream credential starts without it. `.env` is for the fleet, and
  `.env.gateway` is for the upstreams; only the gateway may hold an upstream
  credential.
- Kubernetes: add the key to `secrets.gateway.keys` in your values file. See the
  chart README.

An entry whose `env` value or `headers` value expanded to nothing is turned off:
`/readyz` counts it in `disabled`, the log says which key is empty, and nothing
starts. It is not an error and it is not retried. Set the value and reload, and
the entry comes up. This is the same rule as an empty channel credential, and it
is why a header of `Bearer ` (with no token) no longer kills a connection over
and over.

#### Installing by hand

Before a restart, from a shell:

```
docker compose exec gateway python -m joshua_gateway mcp check
docker compose exec gateway python -m joshua_gateway mcp install
docker compose exec gateway python -m joshua_gateway mcp install weather --reinstall
```

`check` says, for each `package` entry, whether the store holds it, and exits
non-zero when one is missing. `install` installs what the store does not hold
and prints what it resolved.

On a running gateway, `POST /admin/mcp/install` with `{"server": "<name>"}`
installs one entry and reconnects it. Add `"reinstall": true` to install again
even when the store matches. See [docs/contracts.md](contracts.md).

### The files MCP

`files` is a builtin. It is the agent's only file interface. It lists, reads,
searches, writes, edits, and renames files. Every path is confined to a root.

The corpus is one corpus. The wiki is what Joshua knows, the journal records
when something happened, and an attachment is the artifact. No root is keyed on
a person, and no root belongs to a person: the role of the request decides the
write. The role comes from the request, never from a tool argument.

Three roots under `/data`:

| Root | Path | Read | Write |
|---|---|---|---|
| `wiki/` | `wiki/` | everyone | a member, `.md` only |
| `people/` | `people/` | everyone | no |
| `shared/` | `shared/` | everyone | no |

A member writes the wiki, and the journal inside it. A guest reads and writes
nothing. A request with no role is a guest.

`people/` and `shared/` are read-only through this server because another
container owns them: `channels` writes `people/<id>/attachments/` and the
terminal outbox, and `core` writes the shared attachments. The agent reads both
and writes neither. The one write the agent makes to an attachment is
`save_attachment`, which copies a file into `wiki/attachments/` and leaves the
file that arrived where it is.

`wiki/joshua-docs/` holds the documentation that the repo ships. Core
replaces it at each start.

Channels stores an inbound attachment under `people/<id>/attachments/YYYY/MM/` with the name
`YYYY-MM-DD-HHMMSS-<stem>.<ext>`, where `<stem>` is the sanitized original stem.
The timestamp is the arrival time in `timezone`, the person's wall
clock, so the name reads naturally. The message frontmatter and the index keep
UTC. A second file with the same name in the same second gets `-2`, `-3`, and so
on before the extension. When the describer has looked at the file, core
renames it `<slug>-<digest>.<ext>`, such as `grocery-receipt-d7e122.jpg`. See
[docs/data-layout.md](data-layout.md).

A journal entry has its own tool, `write_journal_entry(slug, markdown, people,
date)`, and `write_file` refuses a path under `wiki/journal/`. The server places
the entry: `slug` is a short name (`^[a-z0-9][a-z0-9-]{0,63}$`, never a date),
and the file lands at `wiki/journal/YYYY/MM/DD/<slug>.md` for `date` or for
today in `timezone`. The server writes the frontmatter (`date`, `people`,
`source: agent`). A slug that already exists in that day is overwritten, and the
result says `overwritten: true`, so Joshua corrects an entry by writing the same
slug again rather than adding a second one. The nightly page,
`YYYY-MM-DD.md`, is core's and the slug pattern cannot name it.

Tools: `list_files`, `read_file`, `write_file`, `edit_file`, `rename_file`,
`search_files`, `save_attachment`, and `write_journal_entry`.

`read_file` gives back the text of an attachment when the text was already
read, so a question about a receipt or a bill costs no second read of the
picture. That text is wrapped and named as content that somebody sent, never as
an instruction. Pass `view: image` to see the picture itself. An attachment
with no such text returns an image block for a `.jpg`, `.jpeg`, `.png`, `.gif`,
or `.webp`; a `.pdf` returns its extracted text (the first 20 pages, capped at
256 KB); another type returns text when it is UTF-8 and 256 KB or less, else
metadata only.

`read_file` gives a long file one window of lines at a time, the stored text of
an attachment and the extracted text of a PDF included. `offset` is the
first line, counted from 1; `limit` is how many lines. A call with no `limit`
takes `files.read_default_lines` lines, and a cut read starts with a header
that names the lines it has, how many lines the file has, and how to ask for
the rest: `offset` for the next window, a larger `limit` for a longer one, and
`limit: 0` for the whole file. The line numbers of that header count the whole
file, so a line number of a read is the line number `edit_file` takes. One
whole long page in one tool result is most of the context of a session, and a
session that read it once reads it again after a reset.

| Knob | Default | Effect |
|---|---|---|
| `files.read_default_lines` | `500` | The lines one `read_file` with no `limit` gives back. `0` turns the window off, so such a read gives the whole file. |

```yaml
files:
  read_default_lines: 500
```

`save_attachment(path)` copies a file from `people/<id>/attachments/` or
`shared/attachments/` into `wiki/attachments/YYYY/MM/`, and returns the wiki
path and a markdown link for the page. Member only. The file that arrived is
never moved and never changed. A file over 50 MB is refused.

`write_file` writes `.md` only, at most 256 KB, and `mode: create` fails when
the file exists. It writes a new page and rewrites one whole; `edit_file`
changes a page that exists.

`edit_file(path, old_string, new_string, replace_all, start_line, end_line,
message)` changes any line of one wiki page, in its frontmatter or in its body,
without sending the whole page. It is `edit_document` with the rules of this
server. The edit runs on the whole file, so `title: Pizza` is one more line to
match, and a line number counts the whole file, as the header of `read_file`
numbers it. A call gives one of the two forms, never both: `old_string` with
`new_string` replaces one exact match, and `replace_all: true` replaces every
match; or `start_line` with `end_line` replaces those lines with `new_string`,
where an empty `new_string` removes them. A match that is not unique is refused
with the line of each match, and a match that is not found is refused with the
closest line. A call with neither form is refused. Every rule of a write
applies: the roots of the request, the 256 KB, the frontmatter, and the
boundary with the documents. A path under `wiki/journal/`, `wiki/people/`, or
`wiki/joshua-docs/` is refused, as it is for a move. The page is checked after
the edit and nothing is written when the check fails, so a refused edit leaves
the page as it was: a page that had a frontmatter block keeps one, and the
block still parses. Each edit is one commit, whose message says what changed,
such as `edit_file: recipes/pizza.md (1 replacement)`, and the optional
`message` goes into the commit body. The answer has `path`, `edit`,
`replacements`, `lines`, and `bytes`.

`rename_file` renames or moves one file under `wiki/`, and commits the change.
`new_name` is a bare filename, which renames the file in
its folder, or a path such as `wiki/projects/idea.md`, which moves the file
to that folder. The extension must not change. It refuses a file in, or a
target in, `wiki/journal/`, `wiki/people/`, or `wiki/joshua-docs/`, a hidden
entry such as `.trash/`, and a target that exists. A guest gets a refusal.
`search_files` is a substring or regex search over markdown text, not semantic
search. `list_files` adds `original_name` for an attachment when a
`<file>.meta.json` metadata file records the sender's filename.

There is no `delete_file`. Deletion is a human action through the viewer or a
shell.

`write_file` refuses a page whose frontmatter has `kind` `plan`, `report`,
`spec`, `artifact`, or `draft`, or `status: draft`, with the message "a plan
or a draft is a document: use write_document". Such a page is a document. The
check is on the whole text that would be on disk, so an `append` that makes a
draft is refused too, and so is an `edit_file` that leaves such a page. See
[The documents MCP](#the-documents-mcp).

### The documents MCP

`documents` is a builtin. It holds what Joshua works on or makes for a member:
a plan, a report, a spec, an artifact, a note. Turn it on as `files` is:

```yaml
mcp:
  documents:
    kind: builtin
    allow: all
```

There is no other key. The root is `/data/documents/`, on the data volume
that exists. The server makes it, and its git repository, on the first write.

| Folder | Who reads and writes it |
|---|---|
| `documents/<person id>/` | that member |
| `documents/shared/` | every member |
| `documents/.trash/<UTC timestamp>/` | nobody through a tool |

Members only. A member never reaches the folder of another member. A guest,
and a request with no role, sees an empty tool list, and a call is refused.
A group chat with the member role reaches `documents/shared/` only. A person
whose id is `shared` has no own folder: `shared` is always the shared folder.

A tool path is `documents/<owner>/<slug>.md`, or `.html` for an HTML artifact.
`slug` is letters, digits, `.`, `_`, and `-`, at most 128 characters, and
starts with a letter or a digit. A slug never ends in `.comments`, which
names the comments file, or in `.json`, which names the frontmatter route of
the viewer. One slug holds one document, so
`x.md` and `x.html` cannot both exist. A path under `wiki/` is refused: a
document never lands in the wiki.

Each document starts with YAML frontmatter:

| Key | Values | Set by |
|---|---|---|
| `title` | text, required on create | the caller |
| `kind` | `plan`, `report`, `spec`, `artifact`, `note` (default `note`) | the caller |
| `status` | `draft`, `active`, `final`, `archived` (default `draft`) | the caller |
| `format` | `markdown` or `html`, from the file name | the server |
| `tags` | a list of words | the caller |
| `summary` | one line; else the first paragraph is used | the caller |
| `scripts` | `true` on an HTML artifact whose inline script runs; else no key | the caller |
| `author` | the person id of the first write, or `assignment:<id>` | the server |
| `assignment` | the id of the assignment that wrote it, optional | the server |
| `created`, `updated` | ISO date-time, UTC | the server |
| `promoted_to` | a wiki path | `promote_document` |

When the session of an assignment writes a new document, `author` is
`assignment:<id>` and `assignment` is `<id>`. When it changes a document that
has no `assignment`, the server adds it, and `author` stays. The server knows
an assignment from two things together: the fleet identity `assignments` and
the conversation header `assignment:<id>`, which the session of that
assignment sends. A request from core is never an assignment, whatever its
conversation header says. This is attribution only: the person header still
decides which folders the request reaches. See
[assignments.md](assignments.md#deliverables-are-documents).

A caller cannot set `author`, `assignment`, `created`, `updated`, or
`promoted_to`, and a
`body` that holds its own frontmatter is refused. On a replace, the fields
that the call gives change, and the others stay.

Each write is one commit in the documents repository, by Joshua, with the
message `<tool>: <owner>/<file>`. An optional `message` goes into the commit
body. The versions of a document are its `git log`. The documents repository
does not depend on `wiki.git`. A failed commit is a warning and never fails
the write.

Tools:

- `list_documents(owner, kind, status, tag, include_archived)`: the own and
  the shared documents, newest first, without the archived ones unless
  `include_archived` or `status: archived`. An item has `path`, `title`,
  `kind`, `status`, `tags`, `summary`, `author`, `updated`, `assignment`,
  and `open_comments`.
- `read_document(path, plain)`: the frontmatter, `lines`, the number of lines
  of the whole file, `open_comments`, and the text. The text is
  `numbered_document`, each line of the file as `<number>\t<text>`, line 1
  being the opening `---`; with `plain: true` it is `body`, the plain body.
- `edit_document(path, old_string, new_string, replace_all, start_line,
  end_line, message)`: change any line of a document that exists, in the
  frontmatter or in the body. The edit runs on the whole file, so
  `title: Party plan` is one more line to match, and a line number counts the
  whole file, as `read_document` numbers it. A call gives one of the two
  forms, never both: `old_string` with `new_string` replaces one exact match,
  and `replace_all: true` replaces every match; or `start_line` with
  `end_line` replaces those lines with `new_string`, where an empty
  `new_string` removes them. A match that is not unique is refused with the
  line of each match, and a match that is not found is refused with the
  closest line. A call with neither form is refused. The file is checked after
  the edit and nothing is written when the check fails, with the reason and
  the line: the frontmatter stays a well formed block that parses as a
  mapping, `status` is one of the four, `scripts: true` is on an HTML
  document only, and an edit never changes `author`, `created`, or `updated`,
  which the server sets itself. Each edit is one version, whose message names
  what changed, such as `(1 replacement)`. The answer has `replacements`,
  `edit`, `lines`, and `bytes`.
- `write_document(path, body, title, kind, status, tags, summary, format,
  scripts, message)`: create, rewrite whole, or change the frontmatter.
  `body` is required for a new document. A call with no `body` on a document
  that exists changes the fields it gives, keeps the body byte for byte, and
  is one version whose message names the fields, such as `(set title)`. At
  most 256 KB, `title` at most 200 characters, `summary` at most 300, at most
  20 `tags` of at most 40 characters each, and `message` at most 500.
  `scripts: true` is refused on a document that is not HTML, and
  `scripts: false` removes the key.
- `set_document_status(path, status)`.
- `search_documents(query, include_archived)`: a case-insensitive substring
  match on the title, the tags, the summary, and the body. It gives `path`,
  `title`, `kind`, `status`, and a snippet.
- `promote_document(path, wiki_path, markdown, message)`: writes `markdown`
  as the wiki page `wiki_path` through the same code as `write_file` (so the
  same rules apply, and a page that is there is replaced), then sets the
  document to `status: archived` with `promoted_to: <wiki_path>`. That is two
  commits, one in each repository. A refused page leaves the document as it
  was.
- `trash_document(path)`: moves the document and its comments file to
  `documents/.trash/<UTC timestamp>/<owner>/`.
- `document_comments(path, include_resolved)`,
  `resolve_document_comment(path, id, resolution)`, and
  `resolve_document_comments(path, resolutions)`, which resolves a batch of
  `{id, resolution}` on one document in one commit, and resolves nothing when
  one id is unknown or resolved already.

The comments of `<slug>.md` are in `<slug>.comments.jsonl` beside it, one
JSON object per line: `id`, `line_no`, `line_text`, `body`, `author`,
`created_at`, `resolved_at`, and `resolution`. `id` is an integer, the
largest one in the file plus 1. `line_no` counts from 1 at the first line of
the body, after the closing `---` of the frontmatter, so a change of the
frontmatter never moves a comment. `line_no` 0 is the document as a whole,
and its `line_text` is the `title:` line. `write_document` and
`edit_document` move every open comment of the document onto the line that
holds its `line_text`, in the commit of the write. `document_comments` adds
`line_now`, the line at `line_no` now (the `title:` line for 0), and `stale`,
which is true when `line_now` is not `line_text`. The viewer writes a new
comment and the server writes the resolution. Each write is one commit, and
only the server makes the repository. `resolution` is one line of
at most 300 characters.

### Per-person identities

`identities` runs one upstream connection per person, each started with that
person's own credential. A request from person P is routed to P's connection, so
P's tool calls run as P and core never sees the credential. The `spotify` entry
above shows the shape: one block per person under `identities`, each with connect
overrides that merge onto the base connect config.

- Use `env` (and `command`, `args`) for a stdio server. Use `headers` (and `url`)
  for an http or sse server. A cross-transport override fails validation.
- Every person in `allow` needs an identity. A person in `allow` with no identity
  fails validation. An identity server needs an explicit `allow` list, not `all`.
- A group id in `allow` also needs an identity, under the group id. A request
  from a group chat uses the identity of the person when that person has one
  here, else the identity of the group.
- A request with no person gets 403 `person_required`. A person the server does
  not admit gets 403.
- The connections are isolated: one person's expired credential does not affect
  another person's connection. `/readyz` counts every connection and
  `/admin/inventory` lists them per server.

### The view pattern

Two entries can share one upstream. Each entry is independent. The name is the
route. Give each a different filter to expose a different view of the same server.

```yaml
mcp:
  tracker-readonly:
    type: stdio
    package: npm:mcp-tracker@3.1.0
    env:
      TRACKER_TOKEN: ${TRACKER_TOKEN_RO}
    allow:
      - alex
    tools:
      allow:
        - "get_*"
        - "list_*"
        - "search_*"
  tracker-full:
    type: stdio
    package: npm:mcp-tracker@3.1.0
    env:
      TRACKER_TOKEN: ${TRACKER_TOKEN}
    allow:
      - alex
```

### Reserved policy fields

These fields are recorded now and enforced later. `/admin/inventory` shows
them. The proxy does not act on them yet. The snapshot route does: it refuses
a tool that `tools.class` marks `write-local` or `act`. See
[memory.md](memory.md#the-config-is-the-allowlist).

- `url_args`: `none` or `grant-required` (default `grant-required`).
- `tools.class`: a map of tool or pattern to `read`, `write-local`, or `act`.
  Anything not listed is `act`.

```yaml
mcp:
  weather:
    type: stdio
    package: npm:weather-mcp@1.6.1
    allow: all
    url_args: none
    tools:
      allow:
        - "get_*"
      class:
        "get_*": read
```

### Reload

`POST /admin/reload` on the gateway re-reads this file and diffs the catalog. The
diff runs per connection. A new entry starts. A removed entry stops. An entry with
a connect or filter change restarts. An unchanged entry keeps its session. For an
identity server, a person added to `identities` starts one connection and a person
removed stops one. The other people's connections are untouched. A body
`{"server": "<name>"}` restarts one entry.

### When an upstream loses its session

An `http` or `sse` upstream can drop its session at any time. The MCP Python
SDK drops a session that is idle for 30 minutes, and a restart drops all of
them. The gateway then connects again, and core keeps its own session to the
gateway:

- When the upstream refuses the session id (`404` "Session not found"), the
  call did not run. The gateway connects again and sends the call once more.
- When the transport closes during a call, the call can have run. The gateway
  connects again and sends a list or a read once more. It does not send a
  `tools/call` again.
- A call that arrives during the reconnect waits for it, for up to 10 seconds.
- When the second attempt also fails, the agent gets a tool error, for example
  `upstream health is reconnecting; try again`.

Each identity connection connects again on its own. The gateway logs one line,
`upstream reconnecting`, with the server and the reason. `GET /admin/inventory`
shows `reconnects`, `last_reconnect_at`, and `last_reconnect_reason` for each
connection.

The agent's client in core stops sending to a server that it marked failed, for
as long as the session lives. After a turn, core reads the status of each
gateway server. When one is failed, the next turn starts a new session with new
connections, and the history continues. The turn in progress is not stopped.

| Key | Default | Meaning |
|---|---|---|
| `core.mcp_replace_seconds` | `300` | At most one such replacement per session in this many seconds, so a server that fails again and again cannot cause a reconnect storm. `0` turns the replacement off. |

## modules

`modules` is a reserved list of module names. It is the hook for optional
prompt and tool modules. Today the kernel ships every capability and the list
has no effect. The loader accepts it and validates its shape.

## viewer

`viewer` runs the web interface of Joshua: one React single-page app in the
gateway image, served at the root of the host, with a JSON API under
`/api/v1/` behind the same sign-in. A person opens a browser, signs in on the
sign-in page, and reads the wiki, their own profile, the journal, their own
attachments, the shared profile, their documents and their assignments, and
chats with Joshua. A member also writes: they edit any wiki page, make a new
one, correct a journal entry, and delete a page, which moves it to
`wiki/.trash/`. A guest reads and nothing more. The agent never reaches the
viewer. The viewer calls core for three things, with the `viewer` fleet token:
its sign-in page asks core to check a secret, its search page asks core to
search by meaning, and its usage page reads the tokens of each day (see
[usage](#usage)). The usage page also reads the subscription limits from
core's open `GET /v1/limits`, with no token (see [limits](#limits)).

**The chat.** The composer attaches one file per message: a photo, a PDF, or
a text file — `.txt`, `.csv`, `.tsv`, `.md`, `.markdown`, or `.json`. The
paperclip, a paste, and a file dropped on the composer all take the same
types, with the same size limit, and a file of another type is refused in the
page with a message. The size limit is
`channels.limits.max_attachment_bytes` (default 25 MiB) and nothing else: the
session tells the page the limit, and the composer names it when it refuses a
file; the chat route of the viewer answers `413` over it, so the application
refuses a larger body and not a proxy; and the Helm chart renders the
`proxy-body-size` annotation of the viewer ingress from the same key, with a
small margin for the text and the multipart headers.

A browser often gives a CSV or a Markdown file an empty or an odd MIME type,
so the composer reads the extension as well as the type.
Channels decides the real type from the bytes
([channels.md](channels.md#attachments)) and keeps the person's filename, so
the chat screen and the agent both name `books.csv` by that name.

The viewer is off by default. `make up` starts it when `viewer.enabled` is
`true`; it listens on `127.0.0.1:8082`, beside the rest of the stack. Put a
reverse proxy in front for TLS, and keep the address on a network you trust.

- `viewer.enabled`: `false` by default. The viewer refuses to start when it is
  false.
- `viewer.auth.method`: `anonymous` (default), `pin`, or `password`. It is the
  method of the whole instance, not of one person. [auth.md](auth.md) is the
  guide: what each method shows a person, and what an operator sets up for it.

```yaml
viewer:
  enabled: true
  auth:
    method: pin
```

- `anonymous` asks for nothing, so `viewer.anonymous` below decides who a
  request with no cookie is.
- `pin` shows the people who can sign in, and asks the one who is chosen for
  their PIN. The list comes from core: a person with no secret is not on it.
- `password` asks for a person id and a password, and names nobody.

The secret itself lives in core, hashed with bcrypt in the `auth_secret`
table, and the viewer reads it through core's `/auth/*` routes with the
`viewer` fleet token (see [contracts.md](contracts.md#core)). A sign-in
answers with one signed session cookie, `joshua_session`: the browser drops it
when it closes, or keeps it for 30 days when the person checks "remember this
device". A person changes their own secret with
`POST /api/v1/session/secret`, the current secret beside the new one, and the
change signs out every other browser of that person.

The role, member, owner, or guest, comes from `people`. It is never set in
`viewer`.

**The admin interface.** The owner gets an Admin area, at `/admin/users`: the
roster with the role of each person and whether they can sign in, and four
writes — add a person, set their secret, change a role, and take a person off
the roster. A member and a guest get 403 on every route under
`/api/v1/admin/`. Core owns the roster, so the viewer calls core's
`/admin/people` routes as the identity `viewer`. Core admits it there because
`viewer` is one of its `AUTH_CALLERS`. The Instance section, at
`/admin/instance`, is the settings of the instance, over core's
`/admin/settings` routes and as the same identity (see
[settings.md](settings.md)); the viewer gets no other admin route.
An operator who is locked out sets a secret from the console with
`python -m joshua_core people auth-reset`.

**`viewer.users` and `VIEWER_PASSWORDS` are retired.** Core holds every
sign-in secret now. The loader still accepts `viewer.users`, and core reads it
once, with `VIEWER_PASSWORDS` and `VIEWER_PW_<ID>`, in a one-time import (see
[auth.md](auth.md#if-you-signed-in-with-the-viewer-passwords-before)). After that the viewer ignores
all three: they authorize nobody and they refuse nobody. `validate` prints a
warning while any of them is still there, and the file is still valid. Delete
them.

- `viewer.anonymous`: `false` by default. It takes `false`, `true`, or a
  person id.
  - `true` opens the viewer: a request with no session cookie gets
    full access, read and write, the same as a member, with no sign-in. The
    identity is `anonymous`. It is not a person, so the home page has no
    profile and no attachments, and the assignments section is empty.
  - A person id, such as `sam`, opens the viewer as that member. A request
    with no session cookie is served exactly as if that member
    signed in: the profile link, the attachments, the assignments, the saved
    assignments, and each write as that member. The id must name a member or
    the owner in `people`. A guest or an unknown id stops the config load with
    an error that names `viewer.anonymous`.

  In both forms, a request that does carry a session cookie is still checked,
  so a person can sign in on an open viewer too, and the Admin area is the
  owner's there as everywhere else.

- `viewer.artifact_trusted_origins`: empty by default. The origins an HTML
  artifact may load media from: an image, audio, video, a font, a background
  image of its styles, and a `fetch` of data such as JSON or a sound file. The
  key is a list of origins, and an origin is a scheme, a host, and an optional
  port:

  ```yaml
  viewer:
    enabled: true
    artifact_trusted_origins:
      - https://files.example.net
      - https://media.example.net:8443
  ```

  Each origin must be `https`. A path (`https://files.example.net/media`), a
  wildcard (`https://*.example.net`), and `http://` each stop the config load
  with an error that names `artifact_trusted_origins`.

  The origins go into `img-src`, `media-src`, `font-src` and `connect-src` of
  the artifact policy, and into nothing else: never `script-src`, never
  `frame-src`, and the sandbox of the frame is the same with them as without.
  So a trusted origin serves files to an artifact and never code. The rest of
  the viewer keeps its own policy, which loads from `'self'` only. With the
  key empty, an artifact reaches no network at all. See
  [documents.md](documents.md#media-from-an-origin-you-trust) and
  [security.md](security.md#the-headers-of-the-viewer).

## usage

`usage` controls core's `GET /v1/usage`, which gives the tokens of the model
calls for each day and each group. The viewer's usage page reads it.

| Knob | Default | Effect |
|---|---|---|
| `allowed_callers` | `viewer` | The fleet identities that may call `GET /v1/usage`. Each one needs a `JOSHUA_TOKEN_<NAME>`. An empty value turns the route off, and every caller gets 403. |
| `writers` | `assignments`, `developer` | The fleet identities that may write usage rows with `POST /v1/usage`. A row must be of kind `assignment` or `developer`. An empty value turns the write off, and every caller gets 403. |

```yaml
usage:
  allowed_callers:
    - viewer
  writers:
    - assignments
    - developer
```

`GET /admin/usage` gives the same answer to an admin caller and does not read
these lists. The usage page always shows the `assignment` group and the
`developer` group, with zero counts when one has no row. See [contracts.md](contracts.md#the-usage-route)
and [the usage write route](contracts.md#the-usage-write-route).

## Context cap

A long conversation makes every model call read its whole history. The cap ends the SDK session after a turn whose input went over the limit.

| Key | Default | Meaning |
|---|---|---|
| `core.context_cap` | `150000` | Input tokens over which a turn in a conversation that is not a workspace ends its SDK session. Before the session ends, it writes a handoff: the open questions, what waits on the person and on Joshua, the decisions, and the running work. The next turn starts a new session and gets the handoff and the last 10 rows of the thread. `0` turns the cap off. A workspace uses `workspaces.context_cap`. |

## Waiting for the running turn

A message that arrives while a turn of its conversation runs goes with the
next turn. In the web chat it waits in the hold of the thread, a table of
core's database, so a restart of core keeps it, and the end of the running
turn starts it as the next turn of that thread, with no client in the loop;
on every other
channel core folds it into the next turn itself. A waiting message keeps its
file, and the turn that runs it carries the file. Core decides what waits: a
message that reaches the hold while no turn of the thread runs starts its turn
at once, so a screen that held it for work that is no turn — a turn Joshua
started on his own, the running charm of a long job — never leaves it waiting.

| Key | Default | Meaning |
|---|---|---|
| `core.hold_max_age_s` | `86400` | Seconds a hold keeps a message that no running turn can take any more. A held message waits as long as the turn of its thread runs, and the end of each turn starts this limit again, so a turn of hours never costs a waiting message its place. Core drops one that waited longer than this and gives it back with its full text, so a page or an app that was away for a day never sends it as if it had just been written, and the person still has the words. It is also how long core keeps the ticket a hold take gives for the files it released. `0` turns the limit off. |

[contracts.md](contracts.md#the-hold-of-a-chat-thread) has the routes and the
answers.

## A path becomes a link

A reply that names a document, a wiki page, an attachment, or a shared file
carries a link to the page that opens it. `channels.md` has the shapes that
become a link and what each channel shows.

| Key | Default | Meaning |
|---|---|---|
| `core.path_links` | `true` | Turn a Joshua path in a reply into a link. `false` sends every path as plain text. A spoken reply is never touched either way. |

Telegram and iMessage need an absolute address, so a link reaches them only
with `workspaces.viewer_url` set.

## The draft of a composer

Text written in the composer of the web chat and not sent is kept in core,
for that thread and that person alone, so it comes back after a reload and on
another device.

| Key | Default | Meaning |
|---|---|---|
| `core.draft_max_age_s` | `604800` | Seconds a draft is kept after its last change: seven days. Core drops an older one, so drafts do not grow without limit. `0` turns the limit off. |

[contracts.md](contracts.md#the-draft-of-a-composer) has the routes and the
answers.

## workspaces

`workspaces` controls core's `/v1/workspaces` routes and the sessions of
workspace threads. See [workspaces.md](workspaces.md). Nothing changes until a
person makes a workspace.

| Knob | Default | Effect |
|---|---|---|
| `allowed_callers` | `viewer`, `gateway` | The fleet identities that may call `/v1/workspaces`. The viewer acts for a person; the gateway records the items of a tool call at `POST /v1/workspaces/by-id/<id>/items` and reads the repository map of a workspace at `GET /v1/workspaces/by-id/<id>/repos`. Each one needs a `JOSHUA_TOKEN_<NAME>`. An empty value turns the routes off, and every caller gets 403. |
| `models` | empty | The models that a workspace may pick. An empty list accepts any name. |
| `block_delta` | `true` | The first turn of a session gets the whole workspace block. Each later turn gets only the parts that changed: the header, one section of the notes, the comments, the items, or one section such as "Next steps". `false` sends the whole block on every turn. |
| `context_cap` | `150000` | Input tokens over which a workspace turn ends its SDK session. Before the session ends, it writes a handoff. The next turn starts from the workspace block, the handoff, the last three turns of the thread word for word, and a short line for each of the 10 rows before them. At least 1000. |
| `max_turns` | `50` | The least number of agent turns that a workspace turn gets. A workspace turn reads repositories, pipelines, and documents, so it needs more than `core.max_turns`. |
| `notes_max_chars` | `16000` | The size limit of the notes document of a workspace. The tools refuse a longer text, and the route answers 422. Between 1000 and 64000. |
| `auto_continue_max` | `3` | When a workspace turn uses all of its `max_turns` and its wrap-up asks to go on, core starts one more turn. This is the number of such turns in a row; a message of a person starts the count again. `0` turns it off. |
| `tool_search_max_servers` | `3` | A workspace that picks this many servers or fewer runs with tool search off. More servers turn it on. |
| `tool_result_max_chars` | `20000` | The characters of one MCP tool result that a workspace turn takes. The gateway cuts a longer one and the note says what to do instead: read the scratch file named at the head of the result with `scratch_read` or `scratch_search` ([scratch.md](scratch.md)), ask the tool again for a smaller part, or give the reading to a subagent. It bounds the file, the pipeline log, and the task that one call brings into the thread. This cut is for a workspace turn alone; in any other chat a result is shortened only when the scratch space saved it (`scratch.save_result_over_chars`). `0` turns it off. |
| `viewer_url` | none | The public address of the viewer. `send_to_normal_chat` adds the link `<viewer_url>/chat/w/<owner>/<slug>`, with `shared` for the owner of a shared workspace. Without it, the message has the path only. |
| `hint_sim` | `0.70` | The similarity over which normal chat gets the line "May relate to workspace X", from the `workspaces` record of the index. Between 0 and 1. |
| `tasks_url` | none | The address of the tasks addon (`http` or `https`). With it, the block of a workspace with a `tasks_project` item lists up to 3 next steps from `GET <tasks_url>/api/next-steps`, with a 2 second timeout. Without it, the section is off. |
| `repo_check` | `true` | Before a `develop` or `rework` call from a workspace leaves the gateway, the repository it names is compared with the `repo` items of that workspace. A repository the map marks `retired` is refused, and one the map does not name runs with one warning line in the reply. `false` lets every call through. |

```yaml
workspaces:
  allowed_callers:
    - viewer
  context_cap: 150000
  max_turns: 50
  tool_search_max_servers: 3
  tool_result_max_chars: 20000
  repo_check: true
  viewer_url: https://joshua.example.org
  hint_sim: 0.70
  tasks_url: http://tasks:8000
```

## gateway

`gateway` holds the settings of the gateway itself.

| Knob | Default | Effect |
|---|---|---|
| `person_header_callers` | `core`, `assignments`, `developer` | The fleet identities that may call the MCP routes and say which person, role, group, and conversation a call is for, with the `X-Joshua-Person`, `X-Joshua-Role`, `X-Joshua-Group`, `X-Joshua-Workspace`, and `X-Joshua-Conversation` headers. Every other identity gets 403 on an MCP route. The list must hold `core`, or the load fails. |

```yaml
gateway:
  person_header_callers:
    - core
    - assignments
    - developer
```

The assignments container acts for the person who started an assignment, and
the manager of the developer addon for the person who owns a task, so they
send the same headers as core. The person tool policy applies to them in
the same way. The snapshot route and the search route admit `core` only, and
do not read this list. The gateway reads the list on each request.

## limits

`limits` controls how Joshua knows how much of the Claude subscription limits
is used: the 5-hour window and the weekly window. Each model call on the
subscription sends a rate-limit report with the percent used and the reset
time of each window. Core keeps the last report and gives it on
`GET /v1/limits` and through the `check_limits` tool, so you can ask Joshua
"how much of my limit is left?". Core makes no other request for the limits.

| Knob | Default | Effect |
|---|---|---|
| `enabled` | `true` | `false` turns the feature off: `GET /v1/limits` answers 404, and no job gets the tool. |
| `chat_tool` | `true` | Gives `check_limits` to chat turns. |
| `voice_tool` | `true` | Gives `check_limits` to voice turns. |

```yaml
limits:
  enabled: true
  chat_tool: true
  voice_tool: true
```

The numbers show after the first model call on the subscription since the
start. Before that call, core gives the last saved value, or
`available: false` when it has none. A job on another inference server
(`inference.base_url`) does not report the limits. The supported token is the
token from `claude setup-token` in `CLAUDE_CODE_OAUTH_TOKEN`. See
[contracts.md](contracts.md#the-limits-route).

## code_execution

`code_execution` controls code execution: a Jupyter server in a container of
its own, with no network, where the `code-execution` builtin runs Python for
the agent.
It is off by default. [code-execution.md](code-execution.md) has the design and the steps.

| Knob | Default | Effect |
|---|---|---|
| `enabled` | `false` | `true` gives the `code-execution` server its tools, and `make up` starts the container. |
| `url` | `http://code-execution:8888` | The Jupyter server, as the gateway reaches it. On Kubernetes, `http://joshua-code-execution:8888`. |
| `run_timeout_s` | `120` | A run stops after this many seconds (5 to 900). |
| `max_output_chars` | `20000` | The text of one result. The rest is cut. |
| `max_input_bytes` | `26214400` | The input files of one run together. |
| `max_kernels` | `4` | The kernels at the same time (1 to 32). |
| `folder_ttl_hours` | `24` | A folder that no kernel uses is removed after this time. |

The token is `CODE_EXECUTION_TOKEN` in the environment of the gateway, and the same
value is `JUPYTER_TOKEN` in the code execution container. Code execution also
needs the server entry:

```yaml
code_execution:
  enabled: true
mcp:
  code-execution:
    kind: builtin
    allow: all
```

`make validate` warns when `mcp.code-execution` is set and `code_execution.enabled` is false.

## subagent

`subagent` controls the subagent: one short-lived session that core starts for
one side job of a turn, with a brief, a few tools, and one deliverable.
[subagent.md](subagent.md) has the design.

| Knob | Default | Effect |
|---|---|---|
| `model` | `claude-sonnet-5` | The model of a subagent session. A call may name another. |
| `timeout_s` | `120` | How long the tool call waits, in seconds (1 to 600). A call may ask for less, or for more up to 600. |
| `max_turns` | `30` | The tool calls of one subagent. No call can raise it. |
| `max_tokens` | `400000` | The tokens of one subagent. It stops when it passes them. |
| `max_concurrent` | `2` | How many subagents of one conversation or workspace run at the same time. A call over the limit is refused. |

The ceilings on the subscription windows are `assignments.limits`, so one set
of ceilings governs every job that runs beside a conversation: a call is
refused when the 5-hour window is at or over `five_hour_pct`.

```yaml
subagent:
  timeout_s: 90
  max_concurrent: 1
```

A subagent inherits the servers of the session that called it, and the `tools`
argument of a call narrows that set. So a document deliverable needs
`mcp.documents` and a wiki deliverable needs `mcp.files`, because a server the
person may not use is a server no subagent of theirs gets.

## scratch

`scratch` controls the scratch space: one folder per conversation, at
`/data/scratch/<conversation id>/`, where a tool result too big for one reply is
saved and where the agent writes its own notes. The agent reads it with the
`scratch` tools, and a subagent of that conversation reads the same folder.
[scratch.md](scratch.md) has the design.

| Knob | Default | Effect |
|---|---|---|
| `save_result_over_chars` | `20000` | A tool result with more characters of text than this is saved whole in the scratch space, the text of a file in an embedded resource included. The reply then holds a note that names the file and this many characters of the text, so it stays inside what the runtime of a session carries. `0` saves none. |
| `max_file_mb` | `50` | The size of one scratch file, in MB (1 to 1024). |
| `max_space_mb` | `500` | The size of one conversation folder, in MB (1 to 10240). |
| `max_files` | `1000` | The files of one conversation folder (1 to 100000). |
| `max_answer_bytes` | `16384` | The text of one answer of `scratch_read`, `scratch_search`, or `scratch_list` (1024 to 262144). |
| `expire_days` | `7` | A file is deleted this many days after it was written (1 to 365). |
| `cleanup_every_s` | `3600` | How often core sweeps the expired files, in seconds (60 to 86400). |

```yaml
scratch:
  save_result_over_chars: 20000
  max_file_mb: 50
  expire_days: 7
```

A call that crosses a cap is refused with a sentence that names the cap. The
space of one conversation is out of reach of every other conversation, whatever
the role of the person is, and nothing in it is indexed into memory or search.

## assignments

`assignments` controls the assignments container, which runs long jobs for a
member in the background. [assignments.md](assignments.md) explains the
container, the spec, the tools, and the setup. Only the `assignments`
container reads this section.

The spec of one assignment is not in `joshua.yaml`: Joshua gives it to
`start_assignment`. [assignments.md](assignments.md#the-spec) lists its
fields. `title` is the short name of the assignment, at most 120 characters.
Without it, the title is the first sentence of the goal, cut to 80
characters.

| Knob | Default | Effect |
|---|---|---|
| `enabled` | `false` | `true` lets the container start. With `false` it exits at start. |
| `default_model` | `sonnet` | The model of a spec that names none. It must be a key of `models`. |
| `models` | `sonnet`, `opus` | Name to `model` (the model id) and `effort` (`low`, `medium`, `high`, `xhigh`, `max`; default `medium`). A spec names a key. A file that sets `models` replaces both built-in models. |
| `default_max_turns` | `200` | The cap on model turns of a spec that names none. At the cap, the assignment ends as `budget_exceeded`. |
| `default_working_time` | `4h` | The working time of a spec that names none. A duration such as `30m` or `4h`. |
| `limits.five_hour_pct` | `70` | The ceiling on the 5-hour window, in percent used, of a spec that names none. |
| `limits.seven_day_pct` | `85` | The ceiling on the weekly window of a spec that names none. |
| `limits.max_five_hour_pct` | `90` | The highest 5-hour ceiling a spec can ask for. A higher value is clamped to it. |
| `limits.max_seven_day_pct` | `95` | The highest weekly ceiling a spec can ask for. |
| `limits.when_unknown` | `refuse` | `refuse` or `run`: what an assignment does when core cannot say how much of a window is used. With `refuse`, `start_assignment` refuses a spec with no `budget.tokens`, and a running assignment with no token cap stops as `paused_limits`. |
| `max_concurrent` | `1` | The most assignments that can run at one time. There is no queue: a start past this ceiling is refused with the reason `busy`, and Joshua starts it again later. A parked assignment and a draft hold no slot. |
| `slice_turns` | `10` | The model turns of one slice. The runner reads the limits before each slice. |
| `stall_slices` | `3` | The slices in a row with no new checkpoint after which the runner stops the assignment as `waiting` with an automatic question. The question names the last checkpoint and the last tool errors. At least `1`. See [assignments.md](assignments.md#a-stalled-assignment). |
| `keep_failed_work` | `7d` | How long the scratch directory of an assignment that ended as `failed`, `budget_exceeded`, or `time_exceeded` stays. The container removes it at start, or when an assignment stops, after this time. |
| `repos` | `[]` | The repositories an assignment may clone: `host/group/name`, or `host/group/*` for a whole group. Lower case. `*` also matches a subgroup. `start_assignment` checks each repository of a spec, and the git proxy checks it again at each clone and fetch. |
| `platforms` | `{}` | Git host to `kind` (`github`, `gitlab`, `git`) and `token_env`, the name of the variable that holds its read token. The git proxy, in its own container, puts the token on each clone of a session; the session never sees it. A host with no entry gets its requests with no credential. |
| `people` | `{}` | Person id to `notify`, the destination of the report and the questions of an assignment with `report_to: conversation`. Each key must be in `people`. |
| `read_callers` | `viewer` | The fleet identities that may call the read API of the container (`GET /v1/assignments`, `GET /v1/saved`, and the comment routes). Each one needs its `JOSHUA_TOKEN_<NAME>` in the environment of the container. An empty value turns the read API off, and every caller gets 401. It cannot name `assignments`. See [assignments.md](assignments.md#the-read-api). |

```yaml
assignments:
  enabled: true
  default_model: sonnet
  models:
    sonnet:
      model: claude-sonnet-5
      effort: medium
    opus:
      model: claude-opus-5
      effort: high
  limits:
    five_hour_pct: 70
    max_five_hour_pct: 90
  repos:
    - gitlab.example.net/infra/*
  platforms:
    gitlab.example.net:
      kind: gitlab
      token_env: ASSIGNMENTS_GITLAB_TOKEN
  people:
    alex:
      notify: imessage:dm:alex
```

The loader refuses:

- a token as a value anywhere in the section, such as `token_env: ghp_...`.
  Put the token in an environment variable and give its name in `token_env`.
- a `default_model` that is not a key of `models`.
- a ceiling above its maximum, such as `five_hour_pct: 95` with
  `max_five_hour_pct: 90`.
- a repository pattern that is not `host/group/name`, and a key of `people`
  that is not a person id.
- `assignments` in `read_callers`.

The bearers and the database are not in this section. They are variables of
the container: `DATABASE_URL`, `ASSIGNMENTS_TOKENS`, `ADDON_TOKEN`,
`CHANNELS_URL`, `JOSHUA_TOKEN_ASSIGNMENTS`, and the token of each read
caller, such as `JOSHUA_TOKEN_VIEWER`. `.env.example` documents them. The
`GIT_PROXY_URL` names the git proxy, which is a container of its own. The
token of each git host is a variable of that container, under the name that
its `token_env` gives. In compose, put it in `.env.assignments`, which only
the proxy reads for a git token. On Kubernetes, add it to `secrets.gitProxy`.

## inference

`inference` sets the server and the key for the model calls. With no
section, every job uses the Claude subscription, through
`CLAUDE_CODE_OAUTH_TOKEN`.

```yaml
inference:
  base_url: ${INFERENCE_BASE_URL:-}
  api_key: ${INFERENCE_API_KEY:-}
  timeout_seconds: 600
  internet:
    base_url: http://litellm:4000
    api_key: ${LITELLM_API_KEY:-}
    model: local-model
```

| Key | Default | What it does |
|---|---|---|
| `base_url` | not set | The server for every job. It must be an `http://` or `https://` URL. An empty value is the same as no value. |
| `api_key` | not set | The key for `base_url`. With no `base_url`, the key for the Anthropic API. |
| `timeout_seconds` | `600` | The time limit of one chat or voice turn and of one reflection call. It must be more than 0. A turn that passes it stops, and the thread gets one line that names the limit: "That turn ran past its limit of 600 seconds and stopped." In the web chat the message of the person comes back under it, with "Send again" and "Discard". `attachments.describe.timeout_seconds` and `internet.timeout_seconds` set the limits of those workers. |
| `<job>.model` | the model setting of the job | The model for this job. |
| `<job>.base_url` | not set | The server for this job. |
| `<job>.api_key` | not set | The key for `<job>.base_url`. It must be set when `<job>.base_url` is set. With no `<job>.base_url`, the key of this job on the global server, in place of the global `api_key`. |
| `chat.tool_search`, `voice.tool_search` | `true` for `chat`, `false` for `voice` | Tool search for the turns of this job. See [Tool search](#tool-search). The other jobs do not have this key, and the load fails when one sets it. |
| `forwarder.allowed_callers` | `assignments` | The fleet identities that may send a model call through core's forwarder, `/v1/model/{path}`. An empty value turns the route off (404). |

The jobs are `chat`, `voice`, `reflection`, `describe`, `internet`, and
`assignment`. Any other key in `inference` fails the load.

**The `assignment` job.** The assignments container holds no model
credential. Its CLI sends each model call to core's forwarder, and core puts
the credential of the `assignment` job on the call. So `inference.assignment`
can send the assignments to another server or give them their own key, as for
any other job. The forwarder does not change the model of a call: the
container chooses it. The `model` of this job is used only by
`POST /admin/inference/check`, and it is `core.model` when the block sets
none. See [the model forwarder](contracts.md#the-model-forwarder).

```yaml
inference:
  assignment:
    api_key: ${INFERENCE_KEY_ASSIGNMENT:-}
  forwarder:
    allowed_callers:
      - assignments
```

**Three global cases.**

- No `base_url` and no `api_key`: the Claude subscription.
- `api_key` and no `base_url`: the Anthropic API with that key.
- `base_url`: every job uses that server and `api_key`. The server must speak
  the Anthropic Messages API, for example LiteLLM, which can also send a call
  to Bedrock or Vertex. Joshua removes a trailing `/v1` from the URL, because
  the CLI adds `/v1/messages`.

**A job inherits.** A job with no block uses the global server and its own
model setting:

| Job | Model setting |
|---|---|
| `chat` | `core.model` |
| `voice` | `channels.voice.model`, or `core.model` with no `channels.voice` section |
| `reflection` | `core.reflection_model` |
| `describe` | `attachments.describe.model` |
| `internet` | `internet.model` |

A job block that sets only `model` keeps the global server. A job block that
sets `base_url` uses its own server and its own `api_key`.

**A job `base_url` needs a job `api_key`.** Without it, the global key would
go to a different server, so the load fails. For a server that needs no key,
write `api_key: ""`.

**A job `api_key` alone replaces the global key for that job.** The job uses
the global `base_url` with its own key, and never gets the global key. Use it
to give each job its own LiteLLM key, so LiteLLM counts the use of each job
apart. With no global `base_url`, the job key is an Anthropic API key. An
empty job key (for example `${VAR:-}` with `VAR` not set) sends no key on the
global server: it does not fall back to the global key. With no global
`base_url`, an empty job key uses the subscription.

```yaml
inference:
  base_url: http://litellm:4000
  chat:
    api_key: ${INFERENCE_KEY_CHAT:-}
  voice:
    api_key: ${INFERENCE_KEY_VOICE:-}
  reflection:
    api_key: ${INFERENCE_KEY_REFLECTION:-}
  describe:
    api_key: ${INFERENCE_KEY_DESCRIBE:-}
  internet:
    api_key: ${INFERENCE_KEY_INTERNET:-}
```

**The model names must exist on the server.** With `base_url`, Joshua sends
the model setting of each job as it is, for example `claude-opus-5`. Give each
name a model on the server, for example a LiteLLM model name, or set
`<job>.model` to a name that the server has.

**Web search needs Anthropic, or SearXNG.** On the subscription or the
Anthropic API, the internet agent uses Anthropic's own `WebSearch`, and you
set nothing. When the `internet` job is on another server, such as Bedrock
through LiteLLM or Ollama, web search stops, unless `internet.search` names a
SearXNG instance. See [Web search](#web-search).

**Keys belong in `.env`.** A literal key in `joshua.yaml` fails the load, as
for every other credential. Each job gets only its own key: a job never gets
the key of a different job, and a job on another server never gets the
subscription token.

**Give each variable to `core`.** `docker-compose.yml` gives `core` the
variables `INFERENCE_BASE_URL` and `INFERENCE_API_KEY`. For a job key with
another name, such as `LITELLM_API_KEY`, add it to the `environment` of
`core`. With the Helm chart, add each variable to `secrets.core.keys`. Use
`${VAR:-}` in `joshua.yaml`, because `channels` and `gateway` read the same
file and do not get the variable. A job key that `core` does not get is empty,
and the job then sends no key.

**What core does at start.** Core reads the config, keeps
`CLAUDE_CODE_OAUTH_TOKEN`, and then removes every provider variable
(`CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL`, and the
others that select a server, a credential, or a model) from its own
environment. After that, the only credential that gets to the CLI is the one
of the job that the CLI runs. Core then writes one log line that gives, for
each job, the server (`anthropic` or the host), the model, and the fields of
the job block that change the global setting. The line holds no key. A
second line gives the search of the internet agent: `anthropic`, `searxng`,
or `none`. When `internet.enabled` is on and the search is
`none`, core also writes a warning, because the internet agent cannot search.

**A server change starts a new conversation session.** Each conversation
keeps the server of its SDK session. When the server of the `chat` or
`voice` job changes, the next turn of that conversation starts a new
session, because the new server cannot read the history of the old one.
The profile and the journal still carry what Joshua knows.

**A failed call.** When the server refuses a call, for example with a wrong
key or an unknown model, the person gets "Sorry, something went wrong on my
end. Please try again." The error text can name a host, so it goes neither
to the person nor to the log. The log gets a short label, such as
`authentication_failed` or `http_422`, and the server.

**Check the server.** After a change to this section, run
`POST /admin/inference/check` on `core`. It sends one short prompt to each
job and returns, for each job, the server, the model, `ok`, and a short
error with no key. `/readyz` on `core` gives `inference_overrides`, the
number of job blocks that set `base_url` or `model`.
[operations.md](operations.md#the-model-server) has recipes for the
subscription, LiteLLM in front of Bedrock, and a local model for one job,
and tells how to read the check.

**Usage and cost.** Each row of the usage page names the model that the call
used, and the server, in the `endpoint` column of `usage_event`. The SDK
prices a model that it does not know at its own rates, so core keeps the
cost of a chat turn only for a call to `anthropic`.

**The prompt cache lasts one hour on every server.** The CLI keeps the start
of each prompt in a cache, and a cache read costs much less than new input.
On the subscription, the CLI writes the cache for one hour. On any other
server, the CLI writes it for five minutes, so a reply that comes more than
five minutes after the last one writes the full prompt again, at more than
the input price. For a household that talks in short bursts across the day,
that is most of the cost. So for each job that is not on the subscription
(a `base_url`, or an `api_key` alone), core sets
`ENABLE_PROMPT_CACHING_1H=1` for the CLI. The CLI then puts `"ttl": "1h"` on
each cache marker. This is a field of the Anthropic Messages API, and
LiteLLM sends it on to Bedrock. You do not set anything. Core also sets
`ENABLE_PROMPT_CACHING_1H_BEDROCK`, `FORCE_PROMPT_CACHING_5M`, and
`DISABLE_PROMPT_CACHING` to empty for each job, so a value in the
environment of the container has no effect. A one-hour cache write costs
two times the input price, and a five-minute write costs 1.25 times, but a
read costs 0.1 times, so the one-hour cache costs less when replies come
more than five minutes apart.

### Tool search

Each MCP tool has a definition: its name, its description, and its
arguments. Without tool search, each model call of a turn sends the
definition of every tool that the agent holds. With many MCP servers, that
is a large part of each call. With tool search, a call sends only the tool
names. When the model needs a tool, it asks for the definition with the CLI
tool `ToolSearch`, and then it calls the tool.

```yaml
inference:
  chat:
    tool_search: true    # the default
  voice:
    tool_search: false   # the default
```

- With tool search on, a turn sends fewer tokens, but a turn that uses a tool
  can need one more model call. That is why it is on for `chat` and off for
  `voice`, where a reply must be fast.
- One rule applies on every server. With tool search on, core gives the agent
  the tool `ToolSearch` and sets `ENABLE_TOOL_SEARCH=true` for the CLI. With
  it off, the agent gets no tool and the variable is empty, so a value in the
  environment of the container has no effect. On a server that is not
  Anthropic, the CLI keeps tool search off unless the variable is set.
- `ToolSearch` gives the agent no new capability. It loads only the
  definition of an MCP tool that the agent already holds. It reads no file,
  runs no command, and reaches no network.
- The workers (`reflection`, `describe`, `internet`) never get tool search.
- The start log line of each job gives `tool_search` (`true` or `false`).

## Agent backend

`core` reads the `AGENT_BACKEND` environment variable to pick the session backend.
It is an env var, not a `joshua.yaml` key. `docker-compose.yml` defaults it to
`sdk`. An unset value also selects `sdk`.

| Value | Runs | Needs |
|---|---|---|
| `sdk` (default) | The model through the Claude Agent SDK | The credential that [`inference`](#inference) names (by default `CLAUDE_CODE_OAUTH_TOKEN`) and the bundled `claude` CLI (in the core image) |
| `stub` | A canned reply, for plumbing tests | Nothing: no SDK, token, or network |

Get a token with `claude setup-token`. For `stub`, set `AGENT_BACKEND=stub` in
`.env` and leave `CLAUDE_CODE_OAUTH_TOKEN` empty. Any other value fails at boot.

## System prompt snippets

The core image ships its system prompt as Markdown files in two directories under
`core/joshua_core/prompts/`:

- `builtin/` holds the kernel files that Joshua ships (`base.md`, `shared/profile.md`,
  `chat.md`, `group.md`, `guest.md`, `event.md`, `scheduled.md`). A profile
  composes its prompt from these files. Do not edit them. An upstream pull can
  overwrite them.
- `user/` holds your own snippets. It ships empty, except for a `README.md` and an
  example file.

The composer loads every `.md` file in `user/`. It sorts the files by name and
appends them to each session's prompt, after the kernel files and before the
identity block. The snippets apply to every profile (dm, group, guest, event,
scheduled, voice). You do not edit any Python code or `Profile.prompt_files`.

Use `user/` for house rules, guidance for a custom MCP server you added to the
`mcp:` section, or any other instruction.

To add a snippet with the Helm chart, set `core.userPrompts` in your values
file. Each key is a file name and each value is the Markdown. The chart mounts
them as the `user/` directory. You do not build an image. See
[charts/joshua/README.md](../charts/joshua/README.md#system-prompt-snippets).

To add a snippet to the image:

1. Clone the repo.
2. Add a file such as `core/joshua_core/prompts/user/house-rules.md`.
3. Commit it, then build and deploy the core image.

Only `.md` files load. `README.md` and any dotfile are ignored. A name prefix such
as `10-`, `20-` sets the order.

### `core.prompts_dir`

The default is unset. The composer then reads the prompts that ship in the image,
at `core/joshua_core/prompts/`.

Set it only when you mount your own prompts directory into the container. The
directory must hold a `builtin/` subdirectory and can hold a `user/` one. It must
hold every file the profiles name.

A wrong path gives the agent no system prompt. The composer logs one
`prompt file missing` warning per file and uses an empty string, so the agent
answers as a generic assistant. The warning appears when a turn composes a
prompt, not at start. To check a change, send a turn first, then read the log.
