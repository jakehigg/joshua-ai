# Memory

Joshua remembers each person through Markdown files on the data volume. The
in-core RAG indexes those files and injects the relevant parts into each turn.
This page covers how long-term memory is written, and how Joshua finds it again.

## Documents

Joshua keeps four kinds of text, and each one has its own place.
[documents.md](documents.md) is the guide for the person: what goes where,
comments, versions, and what to say to Joshua.

| Surface | What it holds | Where |
|---|---|---|
| wiki | what Joshua knows: reference that will still be true next month | `wiki/` |
| journal | what happened | `wiki/journal/` |
| knowledge | what a person gave Joshua to read | an MCP server of its own, when you add one |
| documents | what Joshua works on or has made: a plan, a report, a spec, a meal plan, an artifact | `documents/` |

A document belongs to a member (or to `documents/shared/`), changes many
times, and has a status: `draft`, `active`, `final`, or `archived`. Each
write is one version in the git repository of `documents/`. The index holds
the title and the summary of a document, never its body, so a long plan does
not come back in every turn that touches its subject. Joshua reads a
document with `read_document` when it needs it. See
[Documents in the index](#documents-in-the-index).

The wiki does not take a document. `write_file`, and `edit_file` after its
edit, refuse a page whose frontmatter says `kind: plan`, `report`, `spec`,
`artifact`, or `draft`, or `status: draft`. When a finished document holds
something durable, such as a recipe out of a meal plan, Joshua writes that
part to the wiki with `promote_document`, and the document is archived. The
skill page `prompts/builtin/skills/documents.md` tells Joshua when to use
which, and goes only to a member session that holds the `documents` server.

An assignment writes its deliverables as documents of the person, with
`author: assignment:<id>`. Its own plan and report stay in the assignments
store, out of the wiki and out of the documents. See
[assignments.md](assignments.md#deliverables-are-documents).
[config.md](config.md#the-documents-mcp) has the tools, the access rules,
and the frontmatter.

### Documents in the index

A document lives in `documents/<owner>/<slug>.md`, where `<owner>` is a
member id or `shared`. The `documents` source does not index the body. It
writes one row for each document, with:

- the `title` of the frontmatter;
- the `kind` (`plan`, `report`, `spec`, `artifact`, or `note`, default
  `note`) and the `status` (`draft`, `active`, or `final`, default `draft`);
- the `summary` of the frontmatter or, when there is none, the first
  paragraph of the body, cut to 500 characters;
- the path.

The source does not index a document with `status: archived`, a document
with `format: html`, or an `.html` file. When a document changes to
`archived`, the next pass removes its row. A folder that is not a member id
and is not `shared` is ignored, and so is a dot entry such as `.trash/`. When
`documents/` does not exist, the source finds nothing and does nothing.

Recall never shows the body of a document. `search_memory` and the note of a
turn show a document as one line:

```
document: Party plan (documents/alex/party-plan.md, plan, active)
```

The agent reads the document with `read_document` when it needs the body.

Only a conversation of one member finds a document: that member's own
documents and the shared ones. A group chat and a guest find no document,
and a member never finds the documents of another member.
`memory.documents.enabled: false` turns the source off, and the next pass
removes its rows.

## How Joshua finds what it wrote

Joshua does not read every file on each turn. It searches them.

Core keeps an index of the Markdown on the data volume. Each file is cut into
chunks. Each chunk gets a vector from the embedding model. When a person sends a
message, core turns that message into a vector too, and finds the chunks that
are closest to it.

### What is in the index

| Path | Who can find it |
|---|---|
| `wiki/**.md`, including `wiki/journal/` and `wiki/people/` | everyone |
| `shared/**.md` | everyone |
| `documents/<id>/**.md`, the title and the summary only | that member |
| `documents/shared/**.md`, the title and the summary only | every member |

Joshua keeps its memory in one folder, the wiki. `wiki/journal/` is Joshua's
own journal: what happened, in Joshua's voice, third person, names attached.
`wiki/people/<id>.md` and `wiki/people/everyone.md` are the profiles. Every
page in the wiki is shared scope, so a search reaches the whole corpus for
every person. A question about last Tuesday reaches the journal entry that
names the person it happened to, whoever asks.

A group chat searches the same corpus as a direct message. A guest searches it
too: reading is not what separates a guest from a member. Writing is.

`.trash/` directories are not indexed, and a `*.meta.json` file is never a
document of its own.

A top-level wiki folder in `memory.exclude_folders` is not indexed either. The
default is `assignments`. No search returns a page in an excluded folder: not
`search_memory`, not the note that a turn gets, and not
`POST /v1/memory/search`. A person can still open the page with the `files`
tools.

The index also holds the text of an attachment. A PDF with a text layer and a
text file are read when they arrive; the words on a picture and on a scan come
from the describer. That text lives in the metadata file beside the
attachment, and the indexer reads it from there and never opens the file
itself. So a person can ask what a document says months later:

> what number do I call if I am late for pickup?

reaches the page of the school handbook that holds it. The row carries the
description as its title, and the words came from outside, so its provenance
is `external`. `attachments.extract.embed: false` turns this off. A file with
no text in it is not indexed at all.

The indexer re-reads the volume every `memory.index_interval_s` seconds (60 by
default). It compares each file against the index by content, so a file that did
not change is not embedded again. A new note is findable within one interval.

### Two ways a chunk reaches the agent

**The turn brings it.** Before each turn, core searches with the person's
message and puts what it finds in front of the agent. The agent does not ask for
this and does not spend a tool call on it.

**The agent asks for it.** The agent also has a `search_memory` tool. It uses
this when it wants something the turn did not bring, for example a second search
with different words.

### What the turn brings, and when

Core compares the best match against two thresholds:

| Decision | When | What the agent gets |
|---|---|---|
| `full` | best match ≥ `inject.full_sim` (0.72) | the text of the top `inject.top_k` chunks |
| `hint` | best match ≥ `inject.hint_sim` (0.60) | the names of up to three files to open |
| `none` | below `inject.hint_sim` | nothing |

A snapshot chunk is always one short line, whatever the decision. See
[How a snapshot reaches a turn](#how-a-snapshot-reaches-a-turn).

Two kinds of turn get less, because a note stays in the session until the
context cap and these turns rarely need one:

- A turn of a workspace thread gets no note. Its notes, its items, and the
  history tools hold what it needs. `inject.workspaces: true` turns the search
  back on there.
- A scheduled task or an event gets the snapshot lines only, and no page text
  or hint. `inject.unattended` sets this: `all`, `snapshots`, or `none`.

A higher number means a closer match. `full` is the fast path: the agent has the
text already and answers with no tool call. `hint` names the files, and the agent
opens the ones it wants.

### Seeing what happened

Each turn writes one audit row. Read the recent rows with:

```
curl -s -H "Authorization: Bearer $JOSHUA_TOKEN_LAPTOP" \
  127.0.0.1:8081/admin/kb/events
```

A row holds the question, the decision, and the best match. It also holds each
chunk core considered, with its file, its score, and whether the turn used it.
Read this when an answer is wrong. It says what Joshua read before it answered.

The viewer and the joshua-mcp addon search the same index by meaning through
`POST /v1/memory/search`. That route reads the wiki, the journal, and the
profiles. With `source: documents` and a `person`, it reads the documents of
that member and the shared ones in place of the wiki, and the viewer links
each one to `/documents/<owner>/<slug>`. See [contracts.md](contracts.md#the-search-route).

`GET /admin/kb/status` reports the state of each source and the chunk count.
`POST /admin/kb/reindex` re-indexes on demand.

Each source also reports `empty`: the documents that hold nothing to index,
such as a zero-byte file. They are not a fault, and they are named so that a
pass which reports no work is explainable.

Each source also reports `unindexable`: the documents the index cannot hold,
with their paths. A document gets there when the fault is its own, such as a
`memos` entry tagged for a person who is not on the roster. It is passed over
until its content changes, a full reindex asks for it, or core restarts, so
one bad document does not make the same failure on every pass. When the count
is not zero, look at the paths and fix the source, or add the person.

### Tuning it

The knobs are the `memory` section of `joshua.yaml`. See
[config.md](config.md#memory) for each one.

Two rules of thumb:

- Answers miss things that are in your files: lower `inject.hint_sim`, or raise
  `inject.top_k`.
- Answers pull in text that is not relevant: raise `inject.full_sim`.

Change one value at a time, then read `/admin/kb/events` for a few real
questions before you change another. Core reads these values at start, so
restart core after an edit:

```
docker compose restart core
```

## Taught skills

A person can teach Joshua a skill: "when I say X, do Y". A taught skill is one
Markdown file at `wiki/skills/<slug>.md`. The frontmatter says what the page
is, who it is for, and how it is matched; the body is the instructions.

```
---
name: movie time
kind: command
for: everyone
match: phrase
triggers: ["movie time", "start movie night"]
---
Dim the living room lights to 30 percent and turn on the TV.
```

| key | value | default |
| --- | --- | --- |
| `name` | the display name | the slug |
| `kind` | `command` or `convention` | `command` |
| `for` | `everyone`, `members`, `guests`, a person id, or a list | `everyone` |
| `match` | `phrase` or `semantic` | `phrase` |
| `triggers` | the phrases that fire it | none |

### Two kinds of page

A **command** page is a behaviour a person asks for by name. It holds triggers
and it fires when one matches.

A **convention** page is standing guidance for a domain: how to choose a device
entity, how the task lists are laid out. It holds no triggers and it never
fires from a phrase. It is indexed as an ordinary wiki page, so a turn reaches
it through recall when the subject comes up. Give a page of guidance
`kind: convention`: a trigger invented for it fires it on turns nobody meant.

### A match is a hint, not a trigger

A skill that matches is put in front of the agent as a note, with the page's
instructions and one line saying how the phrase sat in the turn. The agent
reads the turn and decides what to do:

- The person is asking for it: do it.
- The person used the words while describing, remembering or planning
  something: do not run it, and offer only when the offer helps.
- It is not clear: ask first.

This split is deliberate. No pattern can tell "light the fire" from "on
Saturday I am going to light the fire with my friends", and the agent reads
the whole turn anyway. A matcher that had to make that call needed a new rule
for each way a person can mention a phrase without asking for it, and each rule
fitted one person's way of speaking a little more tightly.

So "I really need to settle in after this week" now reaches the agent with the
`settle in` page attached and the note that the words were only mentioned. The
agent can answer the person and offer to dim the lights, instead of dimming
them.

### How a phrase is found

Two rules decide whether a skill is relevant:

1. **Order.** Every word of the trigger that carries the request must appear,
   in order. An article the person left out does not break it, so the trigger
   "turn on the reading lights" still matches "turn on reading lights".
2. **Budget.** Between the first and the last matched word the turn may hold at
   most `memory.skills.max_extra_words` words that carry meaning. Articles and
   pronouns are free. Two is enough for one inserted object ("add *milk* to the
   list") and few enough that a turn holding the words far apart is not a
   match.

Each match carries a `closeness`, which is a description and never a filter:

| closeness | what it means |
| --- | --- |
| `exact` | the turn is the trigger and nothing else |
| `opening` | the turn opens with it, then says more |
| `mentioned` | the words are somewhere in a longer turn |

Set `match: semantic` for an intent that is genuinely said many ways, and the
page is found by meaning instead, above `memory.skills.min_sim`. Similarity
over short phrases has a high floor — two unrelated triggers measure about 0.62
with the default model — so `min_sim` is 0.80 and a lower value means very
little.

A session gets the body of a skill once. When the same skill matches again in
that session, the turn gets one line that names the page and says that its
text is earlier in the session, so a session does not carry the same body many
times. A changed page goes out whole again, and a new session starts over. A
phrase that only appears somewhere in a longer turn (`mentioned`) gets one line
that names the page, and the agent reads the page when the person asked for
it; `memory.skills.mentioned_body: true` sends the body there too.
`memory.skills.max_chars` cuts a long body and names the page for the rest.

`memory.skills.top_k` caps how many skills one turn carries. It is 3: a note is
not an instruction, so the agent is better off seeing two neighbouring skills
than being handed the winner of a tie it never sees. When two match, the closer
reading sorts first, then the one whose trigger matched more words.

### What makes a usable trigger

A trigger is refused, with a warning that names the file and the reason, when
it holds fewer than two words, or when it ends with an article, a preposition,
or an auxiliary. `announce` fires on every turn that mentions it, and
`turn on the` is the front half of a sentence. Write the phrase the way a
person says it, and keep the verb.

### Who can teach, who a skill reaches

A member writes `wiki/skills/<slug>.md` through the files MCP. The wiki is
read-only for a guest, so a guest cannot teach a skill or change one.

`for` says who a skill reaches. It is the one hard rule in the match: a skill
the audience does not name is never put in front of that person, so it is not
the agent's to weigh. It is still not a permission, because a guest can read
any page of the wiki. Use it when a skill holds one person's own
choices, so that two people can teach the same words and each get their own
result.

A skill is usually taught by talking to Joshua, so `for` is read the way it is
written: `for: ada, bo`, `for: [ada, bo]` and `for: ada and bo` all mean the
same two people, and `all`, `anyone` and `everybody` all mean `everyone`. A
value that still names nobody logs a warning with the file, because the skill
then never fires. A name that is a well-formed id but belongs to no person on
the roster logs a warning of its own: that is a typo, and nothing else would
report it.

A trigger row is an instruction, not a note. It never appears in the per-turn
injection note and never comes back from `search_memory`.

### The index delay

A skill starts to work after the next index pass
(`memory.index_interval_s`, 60 seconds by default). A skill never fires on the
turn that taught it. To stop a skill, a member sets `triggers: []` or deletes
the file. A deleted file stops firing on the next pass.

### A skill in a subagent

Joshua can hand a skill to a subagent by name, as the procedure of a side job:
`subagent(brief: "…", skill: "kettle-research")`. The triggers do not apply
there, because the subagent gets the page named and not matched, and `for:`
still holds: a skill the person of the turn may not use is refused. A page
carries no flag about subagents, and any session can use any skill.
[subagent.md](subagent.md#a-skill-as-the-procedure) has the rules.

## The history of a person

The agent can read back the messages of a person's history, with the
in-process `history` server. Every session has it: a direct message, a group,
a voice call, a guest, an event, and a scheduled task.

- `search_history(query, limit, scope)` finds messages by words. It gives the
  time, the place it was said in, who wrote it, and a short snippet, newest
  first. `limit` is 10 by default, and 50 at most. The words use web search
  syntax: `"a phrase"`, `or`, and `-word`. The search uses the English word
  stems of PostgreSQL full text search, so "paints" finds "paint".
- `read_history(start, end, cursor, scope)` gives the full messages from
  `start` to `end` (default: now), oldest first, each with its place. A time
  with no offset is in `timezone`. One result holds at most 60 messages and
  12000 characters. When more remain, the result says so and gives a cursor
  for the next page. A message that alone is longer than the limit is cut and
  marked.

**The scope is the whole history of the person who talks.** A person's
conversation is spread over the viewer, iMessage, Telegram, the voice of a
room, and many workspaces, so a read of one channel answers the wrong
question. By default both tools read every conversation of that person, across
channels and workspaces, and each line names the place it comes from: the
channel, or `workspace <title>`.

**A shared place reads itself alone.** One rule limits the scope, and it is
the rule of the place the turn runs in:

- a group channel and a shared workspace hold other people's words. A read
  there returns the rows of that place alone, and never reaches the person's
  private history. A `scope` that asks for more is refused with one sentence;
- a one-to-one channel and a personal workspace reach every one-to-one channel
  and personal workspace of that person, and no shared place. A `scope` that
  names a shared workspace is refused there.

So a shared place never leaks a private conversation, and a private place
never leaks a shared one. A turn with no verified person, a group thread for
one, reads its own conversation.

`scope` narrows a read: `all` is the default, `here` is the current
conversation, and a workspace slug or id is that one personal workspace.
Neither tool takes a conversation, a channel, or a person: a model that names
another person's conversation in the arguments still reads the history of the
person who talks.

**Only the messages are visible.** A reader sees the message of a person
(`in`) and the reply (`out`). It does not see a failed turn (status
`failed`), the prompt of a scheduled task (`task`), the text of an event
(`inject`), or a reply of `[IGNORE]`, which sent nothing.

**`sessions` reads the record of the subagents of this conversation.** A
subagent writes its session into the transcript of the thread that sent it:
the brief, each text with its tool calls, each tool result, and why the
session stopped ([subagent.md](subagent.md#the-record-of-a-session)). The
scope `sessions` is the one read that returns those rows, and it is this
conversation alone, because a side job belongs to the thread that sent it: in
another chat of the same person and in a group chat it finds nothing. Each
line names the session and the role of the row instead of a speaker, as in
`sub-1a2b3c4d brief`. Every other scope reads the messages only, and no person
reads these rows at all. So Joshua can say afterwards what a side job did, and
the daily reflection, which reads `in` and `out` rows, sees none of it.

The queries are in the store (`Repo.search_transcript` and
`Repo.read_transcript`), and each takes a list of the conversations that the
caller may read. `engine/tools/history_scope.py` holds the rule that turns a
turn and a `scope` into that list, and `Repo.conversation_sources` names each
place. A later external MCP server can use the same functions with the
conversations of its caller. There is no HTTP route for them.

## The journal is Joshua's, not a person's

`wiki/journal/YYYY/MM/DD/` is Joshua's own journal: what happened, in
Joshua's voice, third person, names attached. It is episodic memory. There is
one journal and it belongs to Joshua; a person is named in a page, never the
owner of one. Two kinds of page live in one day folder:

- `YYYY-MM-DD.md`: the nightly page. Nightly reflection writes it.
- `<slug>.md`: an entry Joshua wrote during the day.

Every page carries front matter: `date`, `people` (the ids it names), and
`source` (`nightly` or `agent`). The journal is selective. It holds what would
matter in a month: a fact about someone's life, a decision, a plan, a visit, a
change. It never holds a tool call, a routine automation, the weather, or
small talk. A day with nothing worth keeping gets no page.

The page records what changed, not a standing state. A concern, a warning,
or an open item that only Joshua raised, and that no person took up, is not
news. When a person defers or declines a suggestion, the page holds one short
line with the decision.

A profile takes what a person cares about from what
that person said, never from what Joshua said. A clear statement that a
person is not concerned about something is a preference, and the profile
keeps it with the reason.

The journal also leaves out somebody operating Joshua. A request to do a thing
is not a life update, whatever words it uses. This holds when the tool keeps a
record of its own.

A person who asks Joshua to add an entry to a journal, a blog, or notes on
another service gets that entry there, and the journal here does not copy it.
What a person says in the conversation itself is still journal material.

The split with the profile runs both ways. A durable trait belongs in the
profile: what a person is reliably like, what they prefer, what they avoid.
Transient state belongs in the journal: a timer, a plan for the day, a
one-off reminder. Each prompt carries the rule that points to the other.

### The test for the wiki against the journal

One test decides which store a thing goes in, and Joshua applies it rather
than working from a list of subjects:

- If keeping it current means **rewriting the page**, it is the wiki. How
  something works, a decision, a reference, what is set up where.
- If it means **adding another dated line**, it is the journal, one entry each
  time. Anything that carries a time is episodic, whatever its subject: a
  measurement, an observation, one occurrence of a thing that recurs.

So Joshua does not invent a wiki page that grows dated rows. A person who asks
Joshua to keep track of something has stated a preference about how Joshua
works, which the profile holds; each occurrence is its own journal entry.

A person can still ask for the page. Some histories are easier to read in one
place than to search for, a changelog for example. Ask for that page and
Joshua makes it and keeps it current. The request decides, and Joshua goes on
writing an entry for anything that matters on its own.

### The journal reaches a turn only through retrieval

Nobody gets a journal block in the system prompt. The only way a journal entry
reaches a turn is the same as any other wiki page: the confidence-gated
per-turn injection, or the agent's own `search_memory` call. The old knobs
`memory.recent_posts` and `memory.recent_max_chars` still load and validate,
but nothing reads them.

For example, Alex tells Joshua "Sam is coming for dinner tonight." Joshua
writes a journal entry that names Sam. On Wednesday, Sam, a guest,
messages Joshua. Retrieval surfaces Tuesday's dinner entry, and Joshua can ask
how it went.

### Entries written during the day

A person can ask Joshua to keep something ("note that I had oatmeal for
breakfast"), and Joshua also decides on its own when an update is worth an
entry. The agent writes an entry with the gateway tool
`write_journal_entry(slug, markdown, people)`.

`people[].journal` (`auto`, `ask`, `off`) says whether Joshua's journal may
record a person's own life updates. It does not give the person a journal:

- `auto` (default). Joshua writes the entry on its own.
- `ask`: Joshua offers first and writes only after the person agrees.
- `off`: Joshua never writes an entry on its own. It writes one only when
  asked.

A member telling Joshua about a guest is enough for an entry that names the
guest. The setting governs what a person shares about themselves, not what a
member may tell Joshua about someone else.

The journal has one writer: `write_journal_entry`. `write_file`, `edit_file`,
and `rename_file` refuse a path under `wiki/journal/`, so every entry lands in
the right day folder with the front matter the index reads, and the nightly
page cannot be overwritten by a free write.

The indexer picks up a new or changed journal page like any other wiki page,
and chunks it into `kb_chunk` at shared scope. A later turn that asks about the
same topic gets the entry back through per-turn injection or `search_memory`.

Every write in this section also lands in the wiki's own git history: the
gateway commits an entry when the agent writes it, and the nightly reflection
commits the day page and each profile it wrote, then anything else that
changed. See `wiki.git` in [docs/config.md](config.md#wiki).

## Source adapters

The indexer reads through source adapters, not files directly. `files` is the
kernel adapter and always runs. Other adapters are optional. Each is one entry
under `memory.sources`. A source that fails to list is isolated. It never
blocks `files`, and its last error shows at `GET /admin/kb/status`. Remove a
source from `memory.sources` and its rows are purged on the next run.

The `files` adapter walks `wiki/` and `shared/`. Every document it finds is
shared scope, so it needs no roster to walk the wiki.

### `memos`

The `memos` adapter scrapes a [Memos](https://usememos.com) server into the
index, read-only. Joshua never writes to Memos. The token needs read access
only. Give the Memos user no more visibility than you want indexed.

```yaml
memory:
  sources:
    memos:
      url: https://memos.example.net
      token: ${MEMOS_TOKEN}          # from .env, never inline
      schedule: nightly              # nightly | "every 6h" | seconds
      scope: shared                  # shared | person:<id>
      visibility:                    # PRIVATE memos are never indexed
        - PROTECTED
        - PUBLIC
      person_tag_prefix: "person/"   # a memo tagged person/alex lands under alex
```

- **Visibility**: only memos with a visibility in the list are indexed.
  `PRIVATE` is never indexed unless you list it.
- **Scope**: a memo lands under `scope`. `shared` puts it in the shared
  scope, which every person sees (a member, a guest, and a group session all
  read shared rows). For memos private to one member, use `scope: person:<id>`
  or a person tag. A memo tagged `person/<id>` (the `person_tag_prefix`) lands
  under that person and overrides `scope`.
- **State and tags**: an archived memo (state not `NORMAL`) and a memo tagged
  `deprecated` are skipped. A `deprecated` memo already in the index is purged.
- **Change tracking**: the memo `updateTime` is the change marker, so a re-run
  re-embeds only memos that changed.
- **Schedule**: `nightly` (the default) re-indexes once a day. `every 6h` or a
  plain number of seconds sets a different cadence.

## Snapshots of live systems

Joshua knows the state of an outside system, such as a list of open tasks,
only when it calls a tool. A person can say "I changed the filter" while a
task for it is open, and Joshua does not know that the task is there. A
**snapshot** gives Joshua that hint. It is one MCP tool call with fixed
arguments, a cadence, and a scope, written in `memory.snapshots`:

```yaml
memory:
  snapshots:
    - name: open-tasks
      server: tasks            # a name in the mcp section, or scheduling
      tool: list_open_tasks    # the exact tool name on that server
      args:
        list: home
      every: 15m
      scope: alex              # shared, or a person id
      items: result.tasks      # optional: where the list is in a JSON result
```

Core runs each snapshot on its `every`, with no model. The output goes into
the index and replaces the last output. Retrieval then finds an item that
matches what a person says, and the turn shows it as a short hint. The agent
calls the live tool to check the item before it changes anything, and it
never acts on a snapshot alone. [config.md](config.md#snapshots) lists every
key.

### The config is the allowlist

Core calls `POST /v1/snapshots/{name}` on the gateway, with an empty body. The
gateway reads the server, the tool, and the arguments from its own copy of
`joshua.yaml`. So no caller can ask for a tool or arguments that are not in a
configured snapshot. Before the call, the gateway gives each argument the
type that the tool's `inputSchema` declares, so `latitude: 40.25` reaches the
tool as a number and `code: '007'` on a `string` property stays text. The
gateway refuses a snapshot when the tool filter hides
the tool, when the `class` map marks it `write-local` or `act`, or when the
server declares it destructive and not read-only. See
[mcp-servers.md](mcp-servers.md#a-server-for-a-snapshot).

`server: scheduling` runs a listing tool of core's own scheduling server in
core, with no gateway. Only `list_tasks` is allowed. Any other tool fails
validation. The output is a JSON list with one task in each item: the active
and paused tasks the person of the scope owns, and for `scope: shared` the
tasks that no person owns.

### Scope

`scope: shared` makes rows that every turn can find. A person id makes rows
that only a turn of that person finds, and the gateway calls the tool for that
person, so a server with one identity for each person answers with that
person's data. A server that is not `allow: all` refuses a call with no
person, so validation refuses `shared` on such a server.

### Items

Core reads the output as JSON. An MCP server can give a list as one text part
for each element, and the gateway joins the parts with a new line, so core
also reads a run of JSON values one after the other. With `items`, the list is
at that dotted path. A JSON list is the list of items. Text that is not JSON
but is a Markdown list gives one item for each top-level bullet, with the
indented lines under it; an indented `- Key: value` line is a field of the
item. Anything else is one item, the whole text. An object item becomes short `key: value` lines, with no
empty value. With `fields`, an object item or a Markdown item keeps only those keys,
in that order. Each
item is one document, and its first line is `<name>:`. The document holds no
time, so an item that is the same in the next output keeps its rows and is not
embedded again. An item that is gone loses its rows.

The text of one output is cut at `max_chars` (default 20000), and core logs
the cut. When the cut falls inside the last JSON value, that value is left
out and the values before it stay items.

### Staleness

A snapshot whose last good output is older than `max_age` lists no item, and
its rows leave the index. The default `max_age` is three times `every`, and at
least 15 minutes. A failed call keeps the last good output and counts one
failure. After three failures in a row, the snapshot lists no item until a
call succeeds. The index never holds state that is out of date.

### How a snapshot reaches a turn

The per-turn search finds snapshot rows as it finds any row. A snapshot chunk
takes one of the `inject.top_k` slots, and it is always one short line:
`<name> as of <time>: <item>`, at most 200 characters of the item. The time
is the latest good fetch of the snapshot, in the instance timezone, read from
`snapshot_result` when the line is shown. So an item that stays the same for a
week shows the time of the last fetch, not of the first. A snapshot chunk with
no good fetch is not shown. The lines
go under a header that says they are snapshots of live systems and to check
the live tool before a change. The wiki chunks of the same turn get the same
decision as on a turn with no snapshot.

A `search_memory` result of a snapshot has no file. In place of the path, it
says `snapshot <name> as of <time>; for live data call <server> <tool>`.
`POST /v1/memory/search` never returns a snapshot row.

`GET /admin/snapshots` shows each snapshot: the server, the tool, the scope,
`every`, the fetch time, `ok`, the failures, the last error, and the item
count. It never shows the text.

## The embedding model

The index embeds text with `fastembed` and `BAAI/bge-small-en-v1.5` (384
dimensions). The model is about 65 MB. It is not in the image. Core downloads it
from `huggingface.co` on the first start.

`MEMORY_EMBED_CACHE_DIR` sets where the model is kept. The default is
`/home/app/.cache/fastembed`. Compose mounts the `model-cache` volume there, and
the k8s overlay mounts the `model-cache` subdirectory of the data volume. So core
downloads the model one time.

`GET /readyz` reports the model as `checks.embed`, and `GET /admin/kb/status`
reports it as `embed`. A lost model does not make core unready, because core
still answers a turn. Use the field to see the loss, because the container stays
healthy with no memory.

The directory must be writable for the user that core runs as, uid 1000. A
bind mount, an NFS export, a k8s subPath, or a rootless host can give a
directory that root owns. Core tests the directory at the first embedding. When
it cannot write, it logs `embed cache dir not writable, using a temporary
directory` with both paths and keeps the memory. The model is then downloaded
again on each start, so correct the mount:

```
chown 1000:1000 <the cache directory>
```

Do not put the cache under `/data/inbox`. Channels deletes each item there that
is more than one hour old.
