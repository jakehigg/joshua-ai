# Workspaces

A workspace is a place for one large piece of work: code, a meal plan, a trip,
a house project. It has its own chat thread. It holds the MCP servers that the
person picked, a model, a goal, some notes, and links to what was built or
collected for it. Normal chat stays small, because project talk goes into the
workspaces.

A workspace chat is the full Joshua. It has the same prompt, the same builtin
tools, the same memory, and the same RAG from everything outside the
workspace. Only these things differ: the thread, the model, the servers, the
prompt file `workspace.md` (and `workspace_shared.md` in a shared workspace),
and a small workspace block in each message.

Nothing changes until a workspace exists. The tables are empty and no turn
reads them.

## What a workspace holds

| Field | Meaning |
|---|---|
| `slug`, `title` | The slug comes from the title. It is unique for each owner among the workspaces that are not closed, and the slug of a shared workspace is unique over everybody. A closed workspace keeps its slug and frees the name; its `id` is the permanent name of the row. |
| `owner` | The person who made it. |
| `shared`, `members` | `shared` is true for a workspace that several people write in, and `members` names the other people. A person who is neither the owner nor a member sees the workspace as not found. |
| `goal` | A short paragraph. |
| `notes` | Standing facts and rules, in `## ` sections: the rules of the person in their words, the repositories and environments, and what Joshua checked that he may do. They live in a document, `documents/<owner or shared>/ws-<slug>-notes.md`, which is the first item of the workspace. The agent keeps them with `update_workspace_notes_section`, one section at a time, and may only add to the `## Rules` section. At most `workspaces.notes_max_chars` (16000). See [The notes](#the-notes). |
| `servers` | The MCP servers that the workspace uses. Only servers that every person of it may use. |
| `model` | The model of the workspace. Empty keeps the model of the chat job. |
| `notify` | `none` (default), `questions`, or `questions+finishes`. |
| `agent` | The agent of the workspace: the slug of an agent of the library, or `""` (default) for none. It sets how Joshua writes here and the servers the thread may call. See [The agent](#the-agent). |
| `status` | `active`, `paused`, or `archived`. `archived` means closed: it frees the name for a new workspace, and the closed row keeps its own slug. `archived_at` is the stamp of the close, and null for every other status. |
| `template` | The name of the template the workspace was made from, or `""` for one made by hand. The workspace holds a copy of that setup, so a change or a delete of the template leaves it as it is. See [Templates](#templates). |

An item is a link: a `kind` (`document`, `artifact`, `plan`, `wiki`,
`tasks_project`, `task`, `assignment`, `developer_task`, `pr`, `link`, `file`,
or `repo`), a `ref`, a `title`, and an optional `url`. It also has `added_by`,
`pinned`, `seen`, `role`, and `state`. Adding an item with the same kind and ref
again updates the row. `role` says what the item is to the workspace when it is
not just a link: `notes` marks the notes document, and every other item has
none.

### The repositories of the work

A `repo` item names one repository of the work: the `ref` is the address, the
`title` is the role it plays ("core", "cluster config"), and the `state` is
`live` (the default) or `retired`. Together they are the repository map of the
workspace. The address is stored in one spelling, `host/owner/name` in lower
case, so a URL and the short form are one repository.

```
POST /v1/workspaces/<slug>/items?person=alex
{"kind": "repo", "ref": "https://github.com/owner/core", "title": "core"}

PATCH /v1/workspaces/<slug>/items/<id>?person=alex
{"state": "retired"}
```

The gateway checks a developer tool call against the map. See
[The repository check](#the-repository-check).

## The notes

The notes of a workspace are one document on the data volume,
`documents/<owner>/ws-<slug>-notes.md`, where `<owner>` is the owner of the
workspace or `shared` for a shared one. The create writes it and adds it as an
item of the workspace: kind `document`, pinned, `role` `notes`, so it stands
first in the item panel and opens as a document. The file is the truth: core
reads it into the workspace block on every turn, and an edit from either side
is the notes of the next turn.

- **The agent** writes it with `update_workspace_notes` and
  `update_workspace_notes_section`, reads it with `read_document`, and
  resolves a comment on it with `resolve_document_comment`.
- **A person** writes it in the document viewer, or with the `notes` field of
  `PATCH /v1/workspaces/{slug}`, and comments on a line of it with the `+` of
  the document panel. An open comment stands in the next workspace block.
- **`## Rules` is append-only for the agent.** The section holds the rules of
  the person in their words, so a tool call may add a line to it and nothing
  else. A call that drops or changes a line is refused and told to ask the
  person for the change. A rule may carry its source, a transcript row id or a
  date in brackets at the end of the line (`- no calls before nine (row
  1420)`); the match ignores it, the bullet, the case, and extra spaces, so
  adding a source to a rule is not a change. A person is not held to this:
  they edit Rules as they like in the viewer, and through a comment.

Each start of core writes the document of a workspace that has none, from the
`notes` column of its row, and pins the item. A workspace whose document is
there keeps it, so the copy runs once for each workspace and is safe to run
again. It never stops the start.

## The thread

A new workspace gets the channel `workspace:<id>` (type `workspace`) and one
conversation. The conversation belongs to the owner, and to nobody for a
shared workspace, where it is the one thread of everybody. A turn on this
channel runs only when the workspace exists and the person of the turn reaches
it: the owner, or a member of a shared one. Core never creates a `workspace:`
channel from a turn.

Replies stay in the thread. Core writes each reply to the transcript, and the
viewer reads it there. Core delivers nothing to a phone for a workspace: not a
reply, not the result of a scheduled task, and not the reply to an event. The
agent sends one message to the normal chat with `send_to_normal_chat`. It does
so when the person asked ("text me when done") or when `notify` allows it.

A scheduled task made in a workspace runs in that workspace and delivers
nothing outside it: the workspace is the delivery target of the task. The task
still belongs to the person who made it, so they list it, change it, and
cancel it from any channel.

A scheduled or event turn in a workspace starts with this line: "This is a
scheduled task in a workspace. Nothing you write here reaches the person. If
the person should see it, call send_to_normal_chat." The description of
`schedule_task` says the same inside a workspace.

## A shared workspace

A workspace can hold several people. The person who makes it picks the others
from the roster, and they are the `members`. The people of a workspace are set
at the create and never change: no route and no tool adds or removes one. For
other people, make another workspace.

A shared workspace is one thread. The owner and every member write in it, read
every row, and see the same goal, notes, and items. Everything written there is
read by everybody in it.

**The address.** A link to a workspace has two segments: `<owner>/<slug>` for a
personal one and `shared/<slug>` for a shared one. The viewer address is
`/chat/w/<owner>/<slug>` or `/chat/w/shared/<slug>`, so everybody in a shared
workspace opens the same address. `shared` is the namespace of a shared
workspace, so no person may hold the id `shared`. A create that names one
answers 422.

**The slug.** The slug of a personal workspace is unique for its owner, and a
taken one gets a number (`solar-install-2`). The slug of a shared workspace is
unique over all people, because its address names no owner. A title whose
shared slug is taken answers 409 and gives the slug, and the person picks
another title. A personal workspace of any person may hold the same slug.

Closing a workspace (`status` `archived`) frees its name at once: a new
workspace of the same title takes the plain slug (`test`), personal or shared.
The uniqueness of a slug holds among the workspaces that are not archived, in
the database (two partial unique indexes with `status <> 'archived'`), so
nothing renames a row: the closed workspace keeps the slug it was created
with, for ever. A bare slug names the live workspace that holds it, so
`/chat/w/<owner>/test` is the new one; a slug reaches a closed workspace only
when no live one holds it, and then the one made last. The permanent address
of a workspace, closed or not, is its id: `/chat/w/<id>`. That is the address
the chat screen links to.

**The ref.** A route, a tool, and a turn name a workspace with a ref. It has
three forms:

- `shared/<slug>`: the shared workspace of that slug;
- `<owner>/<slug>`: the workspace of that person with that slug;
- `<slug>` or `<id>`: one segment. Core takes the person's own workspace of
  that slug first, then the workspace of that id.

The person must be one of the people of the workspace. Any other ref is not
found. The one-segment form keeps every older link working: the owner of a
shared workspace still reaches it by its slug, and a member by its id. A ref
with a slash reaches a route in the path
(`/v1/workspaces/shared/thanksgiving`) and URL-encoded
(`shared%2Fthanksgiving`) alike.

The ref is the human-readable form of the name, for an address a person types
and a name a person says to Joshua. The viewer never sends one once it has the
workspace: the screen resolves the address it was opened at once, and after
that names the workspace by its id, in every workspace route and as the
`workspace` of a turn, of the thread, of the history and of the hold
(`gateway/frontend/src/api/workspaces.ts`). A ref may move to another
workspace, because a closed one frees its name; an id names one row for ever,
so the closed workspace stays the one that is read and written.

**The turn.** A turn of a shared workspace runs as a group turn. The message
carries the name of the person who wrote it ("Mia: who brings the pie?"), and
the transcript row keeps that name in `meta.speaker`, so the viewer shows it on
the row. Core runs the turns of the one conversation one at a time. A message
written while a turn of the thread runs waits in the hold of the person who
wrote it, and goes as their own turn after. Core starts that turn itself at
the end of the running one, so the queue of a chat runs to the end with the
tab closed, in the order the people wrote it
(`contracts.md`, "The hold of a chat thread").

**Who acts.** The person who wrote the turn acts. The session names that
person to the gateway, so a server with a bearer for each person (the
assignments container, the developer addon) acts as that person. When the
next turn is from another person, core builds the session again before the
turn runs, and the thread carries on. A turn with no person, a job event or a
scheduled task, acts as the owner.

**The screen.** The chat screen of a shared workspace holds a socket of the
thread (`contracts.md`, "The chat socket"), so the message of another person
and Joshua's answer arrive as they are written, with no reload and no call of
the screen's own. A browser that cannot open the socket loads the newest rows
every 4 seconds while the tab shows, and every 30 seconds while it is hidden.
The thread reads like a
group messaging app: the messages of the person who is signed in stand at the
right, every other person's and Joshua's at the left, and each writer keeps
one bubble colour. A bubble at the left is named, once for a run of messages
from the same writer: the person's name, or Joshua. The colour comes from the
name `meta.speaker` holds, so every device agrees on it and nothing is
stored; two people with the same display name share a colour, and a renamed
person takes a new one. The screen of a personal workspace is unchanged.

**What it writes.** A document that Joshua writes in a shared workspace goes to
`documents/shared/<slug>.md`, where every member reads it. RAG skips the
documents of the workspace under that path, as it does for a personal one.

**What it reads of a history.** `search_history` and `read_history` in a shared
workspace return the rows of that thread alone. They never reach the private
history of the person who talks, and a `scope` that asks for more is refused.
In a personal workspace the same tools read every private conversation of the
owner, and no shared thread. [security.md](security.md#a-persons-history-and-a-shared-place)
has the rule.

**One message, one person.** `send_to_normal_chat` sends to the main chat of
the person who wrote the turn, and never to everybody. On a turn with no
person, a job event or a scheduled task, it sends to the owner. To tell
everybody something, the agent writes in the thread.

## What a session gets

- **Model.** The model of the workspace replaces the model of the chat job.
  The server and the key of the job stay.
- **Servers.** The servers that the workspace picked, among the servers that
  the person may use. A shared workspace keeps the servers of its create,
  which are the servers that every person of it may use. An agent that names
  `tools` replaces the picked servers with them, inside the servers each
  person of the workspace may use. The builtin tools stay as in a normal chat,
  with the `workspace` tools added.
- **Prompt.** The `dm` profile and `workspace.md`. A shared workspace takes
  the `group` profile, `workspace.md`, and `workspace_shared.md`, which tells
  the agent that several people read the thread, that each message names its
  writer, that `send_to_normal_chat` reaches one person, and when to use
  `notify_user`. The body of the chat agent, then the body of the agent of the
  workspace, follow the prompt files, and the workspace block comes last.
- **Role.** A workspace thread carries the role of its people, as a group chat
  does: `member` only when every person of it is a member.
- **Tool search.** Off when the workspace picks `workspaces.tool_search_max_servers`
  servers or fewer (default 3). On when it picks more. Core does not know how
  many tools a server has, so the rule counts servers.
- **Changes.** A change of `servers`, `model`, or `agent` applies on the next
  turn. Core builds a new session and resumes the same conversation.

## The agent

A workspace runs one agent, and never more than one. The agent sets how Joshua
writes in that thread, and in the documents he writes from it, and it sets the
servers the thread may call. It does not set the model: the model is a setting
of its own.

**An agent is a page of the wiki.** The library is `wiki/agents/<slug>.md`, so
a member writes an agent in the viewer and edits it there. The repo ships
`chat`, `ste`, `coach`, and `product-manager`, each written once, so an edit
stays and a deleted one stays deleted. `wiki/agents/` follows the member rule
of `wiki/skills/`: a member writes it, a guest reads it. The slug is
`^[a-z0-9][a-z0-9-]{0,63}$`.

```
---
name: Product manager
description: Runs a release workspace, and writes in Simplified Technical English.
kind: workspace
tools: [developer-addon, github, tasks, documents, files, history, internet]
---

The body goes in the prompt.
```

| Field | Meaning |
| --- | --- |
| `name` | What a person reads in the picker. The slug is the fallback. |
| `description` | The one line under the name. |
| `kind` | `chat`, `voice`, or `workspace`. |
| `tools` | The servers of the session. An empty list names none. |

**Three kinds.** `chat` is the base: every chat session runs its body, and a
workspace agent is a layer on it. There is one. `voice` is the house voice on
a call, the short spoken style and a narrow tool set. There is one; the
library parses and stores it, and no call is routed to it yet. `workspace` is
the layer a workspace picks. The session composes the body of the chat agent,
then the body of the workspace agent, then the goal, the notes, and the items
of the workspace. A workspace agent adds to the chat agent and never replaces
it, so where the two disagree the workspace agent wins.

**A picker, not a list.** A person picks the agent when they create a
workspace, and changes it in the workspace settings. The picker holds "No
agent" and each agent of kind `workspace` that the library holds, from
`GET /v1/workspaces/options`. No agent means Joshua writes as he does
everywhere else, and the workspace keeps the servers it picked. The agent is
part of the session signature, with the model and the servers, so a change
rebuilds the session on the next turn.

**The tools of an agent are a ceiling, never a grant.** `tools` narrows what
the workspace may call. It never widens what a person may call: the
per-person access of each MCP server still decides, so a server that allows
two named people stays closed to anyone else, whatever the agent says. A
shared workspace reaches only the servers that every person of it may use. An
agent with no `tools` changes no server, and the workspace keeps the ones it
picked. A name that is not a gateway server (`history`, a builtin of core) is
in every session already and narrows nothing.

`core/joshua_core/agents.py` reads the library,
`engine/workspace.py::session_servers` applies the ceiling, and
`engine/prompts.py` puts the bodies in the prompt.

## The workspace block

Each turn of a workspace starts with the workspace block. It holds:

- the title, the goal, the `notify` setting, and the notes, read from the
  notes document on every turn;
- "Comments on the notes", when the notes document carries comments that
  nobody has resolved: one line for each, with its id, the line it sits on,
  and who wrote it. The section tells Joshua to change the notes as each
  comment says and to resolve it with `resolve_document_comment`, so a
  comment reaches the next turn with no prompt from the person. At most 20
  comments, the oldest first;
- the "People:" line of a shared workspace, under the goal: the owner, marked
  `(owner)`, then the members. A personal workspace has no such line;
- the "Notify each person:" line of a shared workspace, under `Notify`: the
  notify mode of each person, as `alex decide, mia all`. It is what
  `notify_user` may do for them, and a personal workspace has no such line;
- "The repositories of this work", when the workspace has `repo` items: one
  line for each, the address, the role, and the state;
- the other items as kind and title, with the ref in brackets: pinned items
  first, then the newest, at most 30;
- the items that came from normal chat and that this workspace has not seen.
  Core marks them seen after the turn;
- the messages that normal chat sent with `send_to_workspace`, under "From
  normal chat, since your last turn". Core marks them seen after the turn, so
  each shows once;
- "Next steps", when the workspace has a `tasks_project` item and
  `workspaces.tasks_url` is set: up to 3 steps (number and title) for each of the
  first 3 projects, from `GET <tasks_url>/api/next-steps?project=<ref>&limit=3`.
  The call waits 2 seconds. Any error skips the section;
- "Jobs started from this workspace": the `developer_task` and `assignment`
  items, newest first, at most 10, each with the date it was added. The block
  makes no network call, and the thread does not tie a status line to an item,
  so the block shows no job status. A job reports in the thread as an event, and
  the last rows of the thread show it;
- when the session has no history of its own (the first turn, a start after
  the context cap, a reset, or a restart that could not resume), the last 10
  rows of the thread, cut short. Each row of a shared workspace names the
  person who wrote it.

Because the block is always in context, a reset loses no project state.
`GET /v1/workspaces/<slug>/block` returns the block as text.

### The block goes out once per session

Each block stays in the session history until the session ends, so a block
sent whole on every turn fills the context with copies of itself. The first
turn of a session gets the whole block. Each later turn gets the title line
and only the parts that changed since the session last got them:

- the header (the goal, the people, the notify lines);
- one `## ` section of the notes, whole, under "Changed, notes section ...";
- the comments on the notes;
- the item list;
- one section such as "Next steps" or "Jobs".

A part that is gone gets one "Removed" line. The items and the rows sent from
normal chat show once, as before. When nothing changed, the block is one line
that says the earlier copy is current and names the notes document, which
`read_document` reads. Core keeps what each session holds in memory, so a
restart of core, a reset, or the context cap sends the whole block again on
the next turn. A failed turn records nothing, so the next turn sends again what
it sent. `workspaces.block_delta: false` sends the whole block on every turn.

A workspace turn gets no RAG note: the notes, the items, and the history
tools hold what it needs, and a note would stay in the session until the
context cap. `memory.inject.workspaces: true` turns it back on. RAG then skips
the documents and the wiki pages that are items of the workspace, because the
block holds them already.

## The context cap

When the input of a workspace turn is over `workspaces.context_cap` (default
150000 tokens), core forgets the SDK session after the turn. The input is the
size of the last model call of the turn.

Before the old session ends, core asks it for a handoff, after the reply has
reached the person. The handoff names the messages of the person that are not
answered yet, word for word, the open questions in the words Joshua used, the
corrections and rules the person gave, the repositories and environments of
the work (and the retired ones), what Joshua checked that he may do, what
waits on the person, what waits on Joshua, the decisions with their reasons,
the running work, and the last request. Core keeps it on the conversation.
The handoff is not a row of the thread. Core clears the handoff of the session
before, so a failed handoff never hands an old one to the next session.

A turn that waited behind the turn that passed the cap was built for the old
session. It starts again on the new session, after the handoff, at most
twice. A failed turn whose input was over the cap ends its session as well,
so a session that is too large does not fail turn after turn.

The next turn waits for the handoff, then starts new, from the block, the
handoff, and the recent conversation: the last three turns, word for word.

A turn is one message of a person and the reply to it, and both sides come
over whole, so the session knows the message that the person is answering. A
single message past 4000 characters is cut, and the text says it is cut,
because three turns with large tool results are long. The rows before those
turns are one short line each, up to 10 of them: a row of a person whole up to
2000 characters, a row of Joshua cut at 300. A line tells the session to use
`search_history` or `read_history` for the exact words of an earlier message.
When the handoff fails, the session starts from the block and the rows.

The carried turns are answered already. Core builds the block before it
writes the new message, so the heading of the carried turns says that the
message to answer comes after the block.

## What a heavy read costs

What a workspace thread reads is what fills it, and what it read once it reads
again after each reset: one `read_file` of a long page, the files of a pull
request, the log of a job, a task that comes back whole. Three things keep the
sources out of the thread and the conclusions in it.

**A reading job goes to a subagent.** A subagent of a workspace thread holds
the servers of that workspace, so "read these twelve files and these job logs
and tell me why the build fails" runs in a session of its own and comes back as
a report of a few hundred words ([subagent.md](subagent.md)). The servers of
the workspace are a ceiling on such a subagent and never a grant: the create
route stored only servers that every person of the workspace may use, and each
name is checked again against what the person of the turn may use, while
`tools` narrows the set to what the job needs. `workspace.md` tells Joshua to
send a reading job there and to keep the conclusion, not the source.

**One tool result has a size.** The gateway cuts a result of a workspace turn
to `workspaces.tool_result_max_chars` (20000) characters, counted over the text
of one result together, the text of a file in an embedded resource included,
and adds a note. A result over `scratch.save_result_over_chars` (20000) is
first saved whole in the scratch space of the thread, and the note at the head
of the result names the file, so the agent reads the part it needs with
`scratch_read` or `scratch_search` ([scratch.md](scratch.md)). It can also call
the tool again for a smaller part, or give the whole reading to a subagent,
which holds the same scratch space. The cut is the
last step of the call, so the call log, the refusal check, and the items of the
workspace all read the whole result; a shortened result keeps no structured
copy of itself, because that copy is the same text again, so a session whose
results may be shortened is listed with no output schema either. A turn of any
other chat gets the whole result, unless the scratch space saved it.

**`read_file` reads a window.** One `read_file` of the files server gives
`files.read_default_lines` (500) lines, with a header that names the lines, the
length of the file, and how to ask for the rest: `offset` for the next window,
a larger `limit`, or `limit: 0` for the whole file
([config.md](config.md#the-files-mcp)). A line number of that header is the
line number `edit_file` takes, so a change to a page sends the change and not
the page.

`meta.context_tokens` of each `out` row of the transcript is the size of the
context after that turn. `scripts/measure_workspace_context.py` reads an export
of those rows and reports the median number of turns between two resets, and
the share of the context that each tool brought in.

## Long work

A workspace can hold work that runs for days. When its notes tell Joshua to
keep working, the work goes on without the person:

- A scheduled or event turn in a workspace gets a line after the framing of
  the event: report what the event needs, then start the next piece that
  needs nothing from the person, as the notes allow. The framing of an event
  in normal chat says to report and stop; in a workspace that is not the end
  of the work.
- A workspace turn that uses all of its `max_turns` asks for a wrap-up that
  may end with the line `[[continue]]`. Core takes the line out of the reply
  and starts one more turn, as an event turn, that goes on with the next
  step. In a shared workspace the person of the turn that asked acts in it.
  At most `workspaces.auto_continue_max` (3) such turns run in a row; a turn
  that ends without asking, or a message of a person, starts the count again.
  Without the line, the wrap-up asks the person, as in normal chat.
- `workspace.md` tells Joshua to check the next steps and the running work
  before a turn ends, to ask only what the notes do not answer, and to search
  the thread before he says that he did not do something.

Every other conversation has the same cap in `core.context_cap`. See
[config.md](config.md#context-cap). A workspace keeps its own setting, so each can
change on its own.

The nightly rollover skips workspace conversations. The nightly reflection
still reads them.

## The running charm

A long job of a workspace — a developer run, an assignment, a reading
subagent, anything a job kind registers — lights one charm in the chat of that
workspace while it runs. The charm says only that Joshua is still thinking: it
carries no kind of job and no elapsed time, and several jobs at once are one
charm, never several. It sits in two places: at the bottom of the thread,
where it says what the person waits on, and beside the name of the workspace
in the rail and the header. While it is there the name carries the charm and
no unread count.

The charm is a row of `workspace_jobs`, so a restart of core and a reload of
the page both keep it. The `ref` of the job is the key of that row: a start and
an end that name the same `ref` act on one row, whatever kind either of them
gives. The end of the job is what takes the charm away, and four things end a
job:

- the end call of the job kind, `POST /v1/workspaces/by-id/{id}/jobs/end`;
- the event a worker posts into the thread, when it names the `ref` of a job
  that runs. Core reads every event of a workspace thread for a `ref`, however
  the event was addressed, so the end of a project run, of a single developer
  task, of an assignment, and of a subagent each take the charm off;
- Joshua, with the `job_ended` tool, for a job that reports no ref;
- the sweep, which ends a job that has been open for twelve hours. It is the
  backstop of an end that never arrived: core runs it at its start and every
  fifteen minutes after that, so one lost event holds a charm for hours and not
  for days. A job that still runs lights its charm again with its next
  `job_started`.

An end with `failed` writes one line into the thread that says that the job
failed and why, so a failure always gives the person feedback. Once the charm
has gone, a message Joshua writes brings the unread count back in its place.

Joshua lights the charm himself for the work he starts: `workspace.md` tells
him to call `job_started` with one line saying what the person waits on, and
to give the id of the job in `ref` so its own event ends it, or to end it with
`job_ended`.

A turn of the thread and a subagent that runs in the background have their own
indicator already, and the chat draws one element for both: there is no second
charm for either. The charm is no turn, so a message a person writes while it
stands starts a turn of its own and waits for no job to end.

The thread carries the charm as it stands (`GET /v1/transcript` answers
`running`), and the chat socket of an open screen keeps it current with a
`status` event ([contracts.md](contracts.md)). Core owns the charm and calls no
screen: the socket reads it from core.

## Tools

The `workspace` builtin server has these tools.

| Tool | Where | Use |
|---|---|---|
| `add_to_workspace(kind, ref, title, url?, workspace?)` | every chat | Add an item. In a workspace, `workspace` defaults to this one. In a normal chat it is required: a slug or a title of a workspace the person reaches. An item added from another chat shows as new in the block. |
| `update_workspace_notes(notes)` | workspace | Replace all of the notes document, at most `workspaces.notes_max_chars` (16000) characters. A call that drops or changes a line of `## Rules` is refused. |
| `update_workspace_notes_section(heading, text)` | workspace | Replace one `## <heading>` section of the notes document and keep the rest. A section that is not there is added at the end, and an empty text removes it. With the heading `Rules` the call may only add lines; anything else is refused. |
| `send_to_normal_chat(text)` | workspace | Send `text` and a link to the workspace to the main chat of the person who wrote the turn. A turn with no person, a job event or a scheduled task, sends to the owner. One recipient, never the whole workspace. |
| `job_started(label, kind?, ref?)` | workspace | Say that a long job of this workspace has started: the chat shows `label` until the job ends (see [The running charm](#the-running-charm)). `ref` is the id the job has in its own service, which lets its own event end it. |
| `job_ended(outcome, detail?, kind?, ref?)` | workspace | Say that a long job is over, which takes the charm off. `outcome` is `done` or `failed`, and a failed job leaves one line in the thread that says what failed. A `ref` names one job and ends it whatever kind it carries. No `kind` and no `ref` ends every job of the workspace. |
| `notify_user(person, text, url?)` | shared workspace | Reach one person of this workspace: a notification on their devices, or a line and a link in their normal chat when they have none. `url` is the path the tap opens, this thread by default. A person who is not in the workspace is refused. See [Notifying one person](#notifying-one-person). |

A normal chat (a direct chat that is not a workspace) has four more tools.
`workspace` takes a slug or a title, matched with no regard to case among the
workspaces the person reaches, their own and the shared ones they are in. A
name that matches none gets the slugs of the active
workspaces in the answer, and a title that two workspaces share is refused with
their slugs.

| Tool | Use |
|---|---|
| `send_to_workspace(workspace, text, items?)` | Write `text` into the thread as a row from normal chat, and add the items (`kind`, `ref`, `title`, `url`) as new. No turn runs. The block shows both on the next turn of the workspace, once. Refused for an archived workspace. |
| `tell_workspace(workspace, text)` | Run one turn in the thread with `text`, as an event turn that starts "[From normal chat]". The tool returns at once. The reply stays in the thread, and core delivers nothing. Refused unless the workspace is active. |
| `list_workspaces()` | The title, slug, status, and goal of each workspace. |
| `workspace_status(workspace)` | The workspace block as text. It never shows the thread, and it marks nothing seen. |

A group chat gets no `workspace` tools, because other people read it. In a
direct chat, a name that matches no workspace gets the slugs of the person's
active workspaces in the error.

An item `url` must be an `http` or `https` address, or a path that starts with a
single `/`. The routes answer 422 and the tool refuses any other value.

The main chat is the most recently active direct conversation that is not a
workspace, a terminal or a voice thread. Core sends to its last channel. The link is
`<workspaces.viewer_url>/chat/w/<owner>/<slug>`, and `shared` stands for the
owner of a shared workspace. With no `viewer_url`, the message has the path
`/chat/w/<owner>/<slug>`.

## Notifying one person

In a shared workspace, `notify_user(person, text, url?)` reaches one person who
is not reading the thread. It goes to the push subscriptions of that person
(see [notifications.md](notifications.md)), with the title of the workspace,
`text` as one line of at most 160 characters, the address `url` names, and
the slug of the workspace as the tag, so the notifications of one workspace
collapse into the newest one. A person with no subscription gets a line and a
link in their normal chat instead. A personal workspace does not get the tool:
nobody else writes there.

The notification also writes its whole text in the thread of the workspace, as
a message from Joshua, because the line on the lock screen is short and goes
away on a tap. A push the service refuses writes that message too.

**The url is where the tap lands**, so a notification opens the thing to read:
a document (`/documents/<owner>/<slug>`), a wiki page (`/wiki/...`), or the
thread of the workspace, which is what a call with no `url` opens. It is a path
inside Joshua and nothing else: an address of another site is refused, as the
service worker refuses one on a tap.

**When Joshua notifies.** The prompt (`workspace_shared.md`) says to notify a
person when a question in the thread is addressed to them, a decision waits on
them, Joshua wrote a document they need, it added an item they asked for,
somebody asked it to tell them, somebody asks it to check something with them
("see if this works for Mia"), or a plan or a document of the workspace is
settled and waits on them. The last two carry the `url` of the thing to read.
More conversation on a subject they already know about notifies nobody.

**Three rules are the tool's own**, so no prompt has to hold them:

- it never notifies the person who wrote the turn;
- it never notifies a person whose read mark is the newest row of the thread,
  because the thread is in front of them;
- one person gets one notification of one workspace in ten minutes. A line
  inside that time folds into the notification they already have, which opens
  where that one pointed, so nothing is sent twice and nothing is lost.

The mode of the person comes first: `off` sends nothing, `decide` leaves the
rules above, and `all` asks for a notification on every turn another person
writes. Each person sets their own mode on the workspace page, and the block
shows every mode on its "Notify each person:" line. See
[notifications.md](notifications.md#when-joshua-may-reach-you-in-a-workspace).

Each call writes one decision line in core's log: the person, the workspace,
whether a notification went, and the guard that stopped it (`writer`,
`reading`, `fold`, `mode:off`, or `unreached` for a person a send reached
neither way). A notification that did not arrive has a reason, and that is
where it is read.

## Normal chat knows its workspaces

A direct chat of a member that is not a workspace gets two things on each turn.
A person with no active workspace gets neither. A guest, a group chat, and a
workspace thread get neither.

- **The list.** "Your workspaces:" and one line for each active workspace the
  person reaches, their own and the shared ones they are in, at
  most 10: the title (60 characters) and the goal (90). A last line says to
  record what belongs to a workspace with `send_to_workspace` and to say so in
  one line.
- **The hint.** Core indexes one record for each active workspace in the
  knowledge index, as the source `workspaces`. The record holds the title, the
  goal, the notes, and the item titles. The indexing cycle writes it again when
  it changes (`memory.index_interval_s`). There is one record for each person
  of the workspace, under the uri `workspaces/<id>/<person>`, so each of them
  finds it. A record is never shown as text: recall and the RAG note never
  return it. When the
  message matches a record with a similarity of `workspaces.hint_sim` or more
  (default 0.70, just under `memory.inject.full_sim`), the turn gets one line:
  "May relate to workspace *<title>*."

The rows that `send_to_workspace` writes are rows of the thread of the
workspace with `direction` `inject` and `meta` `{"source": "normal_chat",
"seen": false}`. Core sets `seen` to true after the workspace turn that showed
them. There is no schema change.

## Templates

A template holds the whole setup of a new workspace. A person picks one on the
new workspace page, and the workspace starts with that setup: they tick no
server, pick no agent, and add no repository by hand.

| Field | Meaning |
|---|---|
| `name` | A short name, unique over the instance. The page shows it, and the workspace records it. Letters, digits, spaces, dots, dashes and underscores, 60 characters at most. |
| `description` | One or two sentences, shown under the name. |
| `agent` | The agent of the workspace, or `""` for none. |
| `servers` | The MCP servers the workspace gets, ticked at the create. |
| `repositories` | The repositories of the workspace, as addresses. The create writes each one as a `repo` item. |
| `notes` | The start text of the notes of the workspace, in `## ` sections. |
| `notify` | The notify setting of the workspace. Empty keeps the default of the instance. |
| `title` | The default title of the workspace. The person changes it in the dialog. |

A repository and the notes may hold the placeholder `{person}`, which becomes
the id of the person who makes the workspace. With it,
`gitlab.example.net/{person}/games` becomes `gitlab.example.net/alex/games` for
`alex`.

### Who sees a template

**An admin writes a template.** An admin is a person with the `owner` role: the
role that opens Admin in the viewer. The Templates page under Admin makes,
changes and deletes one. A member and a guest get 403 from every admin route.

**A person sees a template only when they may use every server of it.** The
check is the allow list of each server, the same one the gateway applies, with
the identities of that person. A template they may not use is not in their
list: the dialog does not show it as disabled.

### What the create does

The dialog fills its fields from the template the person picks: the title, the
agent, the servers and the notify setting. Nothing is locked, so the person
changes a filled field before they make the workspace. "No template" is the
first entry of the list, and it gives the dialog of today.

The server applies the template itself, and trusts no field the client filled
in from it:

1. It checks the servers of the template against the allow lists again,
   because an allow list can change between the open of the dialog and the
   create. A server the person may not use refuses the whole workspace, with a
   line that names the server (422). It never makes a workspace with fewer
   servers.
2. It fills `{person}` in each repository and in the notes.
3. It checks each repository the way it checks a repository a person adds by
   hand. One that fails refuses the whole workspace and names it (422).
4. It writes the notes document with the notes of the template, and each
   repository as a `repo` item.
5. It records the name of the template on the workspace, so the viewer says
   "Made from &lt;template&gt;" under the title.

**The workspace gets a copy of the setup.** A later change of the template, and
a delete of it, leave every workspace made from it as it is.

### The Templates page

The page lists each template with its name, its servers, and how many
workspaces were made from it. The editor shows each MCP server of the instance
as a checkbox. A server that no person outside the admins may use gets a
warning, because a member would not see the template at all; the save goes
through all the same.

## Routes

The viewer calls `/v1/workspaces` on core. The caller names the person with the
`person` query parameter, and core trusts it, as for a search of documents.
Every route works on the workspaces that person reaches, their own and the
shared ones they are in. Any other workspace answers 404. The callers are
`workspaces.allowed_callers` (default `viewer`, `gateway` and `assignments`).
An empty list turns the routes off (403).

Every `{slug}` below is a ref: a slug, an id, or two segments
(`shared/<slug>`, `<owner>/<slug>`), in the path or URL-encoded.

| Route | Use |
|---|---|
| `GET /v1/workspaces?status=` | List the workspaces the person reaches, the newest activity in the thread first. |
| `POST /v1/workspaces` | Create one: `title`, `goal`, `model`, `servers`, `notify`, `agent`, `members`, `template`. `members` makes it shared. A taken shared slug answers 409 with the slug. The create also writes the notes document and pins it as the first item. `template` is the name of a template, and the server applies it (see Templates). |
| `GET /v1/workspaces/templates` | The templates this person may use: the ones whose servers they may all use. |
| `GET`, `PATCH /v1/workspaces/{slug}` | Read or change: `title`, `goal`, `notes`, `servers`, `model`, `notify`, `agent`, `status`. `notes` is the body of the notes document, which the answer also names as `notes_url`: a read gives the body, a write replaces it with every section, so the person changes a rule here. Notes longer than `workspaces.notes_max_chars` are 422. A `status` of `archived` closes it, which frees its name for a new workspace and keeps its own slug. No route changes the people, and no route changes a slug. |
| `GET`, `POST /v1/workspaces/{slug}/items` | List or add items. The assignments container adds the outputs of a run that started in a workspace here, as the person of the run. |
| `PATCH`, `DELETE /v1/workspaces/{slug}/items/{id}` | Change `pinned` or `seen`, or remove an item. |
| `GET /v1/workspaces/{slug}/block` | The workspace block as text. |
| `POST /v1/workspaces/{slug}/read` | Mark the thread read up to `turn_id`, for that person alone. |
| `GET`, `POST /v1/workspaces/{slug}/notify` | Read or write the notify mode of that person in that workspace: `off`, `decide`, or `all`. |
| `POST /v1/workspaces/by-id/{id}/items` | Add an item for a tool call. The gateway calls it (see Items from tools). It takes no `person`. |
| `GET /v1/workspaces/by-id/{id}/repos` | The repository map of the workspace: `address`, `role`, and `state` for each `repo` item. The gateway calls it before a developer tool runs (see The repository check). It takes no `person`. |
| `POST /v1/workspaces/by-id/{id}/jobs` | Register one long job of the workspace, which lights the running charm: `kind`, and the optional `ref` and `label` (see The running charm). It takes no `person`. |
| `POST /v1/workspaces/by-id/{id}/jobs/end` | End the jobs of the workspace that match: `kind`, `ref`, `outcome` (`done` or `failed`) and `detail`. A `ref` names one job, and the `kind` then does not narrow it. Neither a `kind` nor a `ref` ends every job of it. It takes no `person`. |

`GET /v1/workspaces` gives each workspace an `unread` count: the rows of its
thread after the `last_read_turn_id` of that person that somebody else wrote,
Joshua or another person of the thread, and every such row when they have read
nothing of it. A row of their own never counts, so sending a message and
leaving the workspace at once leaves the count at zero.
Each workspace carries `last_activity_at`: when something last happened in its
thread. Every row of the thread stamps it, whoever wrote the row — a person,
Joshua, a row that normal chat injected, the text of a notification — and the
list orders by it, newest first, so a workspace a message arrives in stands at
the top. `updated_at` is the last edit of the workspace row, and a message
leaves it where it was. A closed workspace also carries `archived_at`: when it
was closed. The change of the status to `archived` stamps it, a second close
keeps the first stamp, and a change away from `archived` clears it, so an open
workspace carries null. The Profile page of the viewer shows the day of it
beside each closed workspace.

`GET /v1/workspaces` and `GET /v1/workspaces/{slug}` also give
`turn_in_flight`: a turn of that thread has not finished. It comes from the
manager's memory, so it costs no query and a restart of core clears it. The
viewer uses it for the charm beside the name of a workspace (below).

They also give `running`: the running charm of the workspace, `{"label",
"since"}` while a long job of it has not ended and null otherwise (see The
running charm). The viewer uses it for the same charm beside the name.

`POST /v1/workspaces/{slug}/read` takes
`{"turn_id"}`, the id of a transcript row (0 or more), and answers
`{"conversation", "last_read_turn_id", "last_read_at", "unread"}`. The mark is
one row of `conversation_reads`, for that person and that conversation, and it
never moves back. In a shared workspace every person holds a mark of their own,
so one of them reading the thread leaves the counts of the others whole.

`GET /v1/workspaces/{slug}/notify` answers `{"mode", "default"}`: the mode of
that person and the default of the workspace, which a person with no row of
their own has. `POST` takes `{"mode"}`, one of `off`, `decide` and `all` (422
otherwise), writes the row, and answers the same two keys. The mode is that
person's alone: no route sets the mode of another person.

`servers` must be servers that every person of the workspace may use (422
otherwise). Every name in `members` must be a member of the roster, and never
the reserved id `shared` (422 otherwise). `model` must be in
`workspaces.models` when that list is not empty, and can be any text when it
is empty. `agent` must be the slug of an agent of the library of kind
`workspace`, or `""` for none (422 otherwise).

`GET /v1/workspaces/options` gives the servers, the models, the people, and
`agents`: one `{slug, name, description}` for each agent of kind `workspace`
of the library, by slug. The picker of the viewer shows that list, under "No
agent".

The models are the models of the instance, each one an `{id, name}`: the `id`
is what a workspace holds and what the model call names, and the `name` is
what a person reads in the picker. The list is `workspaces.models` when it is
set. With no list, the models are the ones of `assignments.models`, where the
key is the name and `model` is the id, so a picker offers the models of the
instance and not a name of its own. The Model select keeps "Default" as the
empty value, and a workspace with no model runs on the model of the chat job.

A chat turn in a workspace goes through the channels terminal routes.
`POST /v1/cli/turns/stream` and `GET /v1/cli/transcript` take an optional
`workspace` (a ref). Core looks the workspace up for the person. The viewer
sends the id there, as it does everywhere else; the ref form stays for the
terminal and anything else that names a workspace the way a person does.

`GET /v1/usage?group=conversation&person=<id>` gives the totals of each conversation, with
the slug and the title of the workspace when the conversation belongs to one.
It shows what a workspace costs.

## Items from tools

Joshua adds items without being asked, from the tool calls of a workspace
thread. The gateway does this. It adds no container.

### What records an item

Every way a thing is made or found in a workspace turn, with the code that
records it. A row that records nothing says why: the recorder never runs for
it, it runs and has no rule for that kind, or the thing needs a choice that is
not made yet.

| What is made or found | Where it is made | Item |
|---|---|---|
| an output of an assignment run: a `document`, an `artifact`, a plan | `assignments/.../sdk_runner.py`, `Run.record_output` and `Run._record_item`, with `workspace_items.item_of` | `document`, `artifact` or `plan`, when the spec holds a workspace |
| an output of a kind core does not know | the same | a `link` item, with the url when the ref is an address |
| the report of a run | `assignments/.../sdk_runner.py`, `Run.write_report` | none, and none is wanted: the report is on the page of the assignment, which the `assignment` item opens |
| the run itself | `gateway/.../workspace_items.py`, `_assignment` | `assignment`, with the page of the run |
| a document by `write_document`, and an `.html` artifact | `gateway/.../workspace_items.py`, `_document` | `document`, or `artifact` for an `.html` file |
| a wiki page by `write_file` | `gateway/.../files_mcp/server.py`, `write_wiki_page` | `wiki`, from `_wiki_file` |
| a page promoted by `promote_document` | `gateway/.../documents_mcp/server.py`, `_promote_document` | `wiki` for the new page, from `_promoted` |
| a wiki page by the `joshua` or `wiki` addon | the addon's `write_page` | `wiki`, from `_wiki` |
| a file saved by `save_attachment` | `gateway/.../files_mcp/server.py`, `_save_attachment` | `file`, from `_attachment` |
| an entry by `write_journal_entry` | `gateway/.../files_mcp/server.py`, `_write_journal_entry` | none: the journal is Joshua's own memory, not a thing the workspace collects |
| a tasks project by `create_project` | the `tasks` addon | `tasks_project`, from `_project` |
| a task by `create_task` | the `tasks` addon | **none.** The map has no rule for the tool: the addon is outside this repository, and the keys of its reply are not known here. |
| a developer task by `develop` or `rework` | the `developer` addon | `developer_task`, from `_developer` |
| the pull request of a developer task | Joshua, with `create_pull_request` on the `github` server or `create_merge_request` on the `gitlab` server ([developer.md](developer.md)) | **none.** The map has no rule for either tool. |
| a file a person sends in the thread | `channels`, which stores it under `people/<id>/attachments/` | **none.** The recorder never runs: a person's message is no tool call. |
| a `resource_link` of any MCP server | `gateway/.../workspace_items.py`, `link_items` | `link`, one per block, up to 20 |
| anything Joshua collects itself | `core/.../engine/tools/workspace.py`, `do_add_to_workspace` | the kind the call names |

The three rows with no item wait on a choice. A task of the addon needs the
keys of its reply, a pull request needs a rule for the tool of the forge in
the map, and a file a person sends needs a rule for which attachment of a turn
is worth an item.

A session of a workspace sends `X-Joshua-Workspace: <workspace id>` to the
gateway on every MCP server, and the gateway trusts the header only from
`gateway.person_header_callers`, as it does the conversation header. The header
is fixed for the session. A session of a shared workspace also sends
`X-Joshua-Workspace-People`: the owner and the members, comma separated. The
gateway refuses an id that is not in `people` (400), and sends the list
upstream as `_meta["joshua/workspace_people"]`.

After a tool call from a workspace succeeds, the gateway records items. It does
this in the background and never fails the call: a failed post is a log line.

- **The per-tool map.** The map is in code
  (`gateway/joshua_gateway/workspace_items.py`). The key is the server name and
  the tool name, as the gateway sees them.

  | Server | Tool | Item |
  |---|---|---|
  | `documents` | `write_document` | `document`, or `artifact` for an `.html` file. `ref` is the path, and `url` is `/documents/<owner>/<slug>`. |
  | `documents` | `promote_document` | `wiki` for the page the document became. `ref` and `url` are the `wiki_path`. |
  | `files` | `write_file` | `wiki`. `ref` and `url` are the path, which names the root (`wiki/<path>.md`). |
  | `files` | `save_attachment` | `file` for the copy in the wiki. `ref` and `url` are the path, and `title` is the name of the file. |
  | `joshua` or `wiki` | `write_page` | `wiki`. `ref` is the path, and `url` is `/wiki/<path>`. |
  | `tasks` | `create_project` | `tasks_project`. `ref` is the slug. |
  | `developer` | `develop`, `rework` | `developer_task`. `ref` is the `task_id`. |
  | `assignments` | `start_assignment` | `assignment`. `ref` is the id, and `url` is `/assignments/<id>`. |

  A refusal (`status: rejected`), an error, and a tool that is not in the map
  add nothing from the map.
- **Links.** Every MCP `resource_link` block in the result of any tool becomes a
  `link` item: `ref` and `url` are the `uri`, and `title` is the `name`. The
  `url` is kept only when it is `http(s)` or a path that starts with `/`. A link
  that an item of the map already covers is not added again.

The gateway posts to core at `POST /v1/workspaces/by-id/<id>/items`, with its own
fleet token. The route takes the id of the workspace and no person. The caller is
trusted: it is in `workspaces.allowed_callers`.
The body is `kind`, `ref`, `title`, `url`, and `added_by` (`tool:<server>`). An
item with the same kind and ref updates the row, and an empty `title` keeps the
title that the item has.

**Items from an assignment.** A run of assignments that started in a workspace
thread keeps the id of that workspace in its spec, and each output it records
with `record_output` becomes an item of that workspace at that moment
(`assignments/joshua_assignments/workspace_items.py`). An output that names a
document is a `document` item, an `.html` one an `artifact`, and `url` is the
page of the document, so the item opens in the chat. An output whose ref is an
`http(s)` address keeps it as the `url`, and an output of a kind core does not
know is a `link`. The container posts to
`POST /v1/workspaces/<workspace>/items` with `person`, the person the run
belongs to, so a run of a person who is not one of the people of that
workspace adds nothing (404). An item with the same kind and ref updates the
one row it has. A refused or failed post is a log line and never fails the
tool call. `assignments` must be in `workspaces.allowed_callers`.

The gateway needs `JOSHUA_TOKEN_GATEWAY`, which it holds already, and the
address of core. `CORE_URL` names it. Without it, the address is
`http://joshua-core:8000` on Kubernetes and `http://core:8000` on docker
compose. Without the token, the gateway records nothing and says so once.

## The stamp and the return

Each tool call from a workspace thread reaches the upstream server with
`params._meta["joshua/workspace"] = "<workspace id>"`. A call from any other chat
has no such key. The gateway sets it, and nothing else can: the header that
carries the id is trusted only from `core` and `assignments`.

A job that a workspace started goes back to the workspace. The addon that runs
the job keeps the id with the job, and when the job ends or asks a question, it
sends the event with the id:

```
POST /v1/events
{"workspace": "<id>", "text": "...", "verbatim": false}
```

- `workspace` is the id from the stamp. Without it, the event goes to normal chat
  as it did before.
- Channels accepts `workspace` with `text` and no `destination`. A `destination`
  that comes with it is not used. An id that is not a UUID gets 400
  `invalid_workspace`.
- Core runs the text as a turn in the thread of the workspace, with the owner as
  the person. An unknown id gets 404 `unknown_workspace`. The turn starts with the
  line for a scheduled task in a workspace, and the reply stays in the transcript.
  The agent uses `send_to_normal_chat` when `notify` allows it or the person
  asked.
- With `"verbatim": true`, core records the text in the thread and runs no model.
  Channels delivers nothing to an adapter.

## The repository check

A workspace names the repositories of its work as `repo` items, and the
developer tools `develop` and `rework` each name a repository by argument. The
gateway compares the two before the call leaves it:

- the map names it and the state is `retired`: the call is refused. The reply
  is a refusal in the house style, with the reason `repo_retired` and a message
  that names the repository and the state. The addon never sees the call;
- the map does not name it: the call runs, and the reply carries one more line,
  `Warning: <address> is not in the repository map of this workspace.` The map
  is a map of the work, not a permission;
- the map names it and the state is `live`: nothing is added.

The check runs for a call from a workspace thread, because only such a thread
has a map. It reads the map from core,
`GET /v1/workspaces/by-id/<id>/repos`, with the fleet token of the gateway. A
map that cannot be read lets the call run with no warning: a check never fails
a tool call. `workspaces.repo_check: false` turns the check off.

The check lives in the gateway (`gateway/joshua_gateway/repo_check.py`), where
the tool call crosses the trust boundary and the workspace of the session is
already known. The developer addon is another repository and another release, so
a check inside it would hold only for the version that knows about it; here it
holds for every addon that serves `develop` and `rework`.

## For addon authors

1. **Read the stamp.** In a FastMCP tool, `ctx.request_context.meta` holds
   `_meta`. The workspace id is `meta.get("joshua/workspace")`. The value is
   `None` outside a workspace, and `ctx.request_context.meta` itself can be
   `None`.

   ```python
   def origin_of(ctx) -> str | None:
       meta = ctx.request_context.meta
       value = meta.get("joshua/workspace") if meta else None
       return value if isinstance(value, str) and value else None
   ```

2. **Keep it with a long job.** Store the id with the job. A job that was not
   started from a workspace has none.
3. **Send it back.** Add `"workspace": <id>` to every completion, failure, and
   question event that you post to channels `/v1/events`, when the job has one.
4. **Return links.** Add an MCP `resource_link` block to the result of a tool for
   anything a person may want to open (a pull request, a report, a cart):
   `{"type": "resource_link", "uri": ..., "name": ..., "description"?, "mimeType"?}`.
   Use an `http(s)` address, or a path that starts with `/` for a page of the
   viewer. The gateway makes a `link` item of it for a call from a workspace.
   You can add the block to every result: it costs nothing outside a workspace.

The gateway test `gateway/tests/test_workspace_stamp.py` runs a real FastMCP
server behind the gateway and reads the stamp the way step 1 does.

## The viewer

The chat screen of the viewer is the workspace UI. It works the same on docker
compose and on Kubernetes, and it adds no container.

- The notes stand first in the item panel, as the pinned document "Workspace
  notes". A click opens them in the item sheet, as any document opens, with
  its full-screen toggle and the `+` of each line that puts a comment on that
  line. An open comment stands in the next workspace block, and Joshua
  resolves it after he changes the notes.
- `/chat/<person>` is the normal chat. `/chat/w/<owner>/<slug>` is a
  workspace, and `shared` stands for the owner of a shared one, so everyone in
  it opens the same address. Every link the screen builds — the list of the
  threads, the header, a new workspace — is `/chat/w/<id>`, the permanent
  address: a closed
  workspace frees its name, so a later workspace may hold its slug, and the id
  never moves. A link of one segment that is not an id still works: it finds
  the workspace and sends the browser to `/chat/w/<id>`. `/chat/new` is the
  page that makes a workspace. The ids `w` and `new` are reserved, so no
  person can have one of them.
- The one list of the threads is in the app sidebar, under Chat: the normal
  chat, the workspaces, "Show all", and "+ New workspace". From 760px the
  sidebar is a column, and below it the drawer of the phone. The list holds the
  open workspaces, active and paused together, and no closed one: the collapsed
  list shows the five with the newest activity, and the open workspace on
  screen whatever its activity. "Show all" is kept on the
  device, so the open list survives a reload. The closed workspaces are on the
  Profile page, "archived workspaces", with how many there are and the day each
  one was closed; that list is the one route to a closed workspace, and
  "Unarchive" there opens one again. A closed workspace still opens at its own
  address, where a person reads the thread and the items and writes no turn. A shared workspace carries a
  small two-person icon beside its name, in the list and in the header of the
  workspace; the icon is the only mark, and no row says "Shared". A workspace
  whose thread holds rows the person has not read shows the count after the
  title. Beside the two-person icon, in the same place and the same style, a
  workspace Joshua is working for, or one that waits for a person, carries the
  charm of that (below). The chat marks the thread read while its newest row
  is on screen, and not while the tab is hidden, and the list asks for the
  counts again after each mark.
- The new workspace page is at `/chat/new`, a full page of the viewer with the
  app bar of every page, the crumbs "Chat / New workspace", and Cancel and
  Create in a footer that stays in sight. Cancel goes back to the page the
  person came from. The page asks for a title, a goal (optional), a model, and
  the servers. The servers are a compact grid of boxes, each box on one line
  with the name of its server. They start at the default set of the instance
  (below), and a tick or an untick on the page wins. Above the fields stands
  "Start from a template", the templates this person may use, with "No
  template" first. Each template is one row: the name, and the line that says
  what it is for under it. The whole row is the click target, and the picked
  row carries a highlight. A pick fills in the title, the agent, the servers
  and the notify setting, and the person changes any of them before they
  create the workspace (see [Templates](#templates)). The list is there only
  when the person may use at least one template. "Shared" offers the other
  people of the roster as checkboxes and shows the address the workspace will
  take. Create waits until at least one person is picked. A title whose shared
  slug is taken says so. The page creates the workspace and opens it.
- A workspace view has the chat in the centre, an item panel at the right, and
  a header with the title and the goal. The edit drawer changes the goal, the
  servers, the model, `notify`, and the status (pause, resume, archive), and
  links to the notes document, which is edited as a document.
  In a shared workspace it also holds "When Joshua may reach you
  here", the notify mode of the person who is signed in, which saves as it
  changes. The item panel groups items by kind, with one row for each thing
  the items point at: the same document recorded twice, as two kinds or by two
  writers, keeps the row that has a title and opens it, and a row with no
  title of its own asks the viewer for the title of its document, so no row is
  labelled with a bare path. The rows stand pinned first, then the newest
  added first. A group folds with its header, and the folded groups of each
  workspace are kept on the device. A filter field finds a row of a long list
  by a part of its title or its address. Each item can be pinned or removed,
  and a form adds a link. The panel loads again after each finished turn and
  when the tab gets focus.
- An item opens over the workspace, in a panel that never navigates the chat
  tab: an item that points at a document, whatever kind the item carries, in
  the frame of its document page, where the sandbox of an artifact lives; a
  wiki page, a PDF, and any other page of the
  viewer in a frame of its own; a photo full size; and an item of another site,
  or one with no address at all, as a card with its address. The bar of the
  panel holds the title, a control that opens the item on its own page, the
  full-screen toggle, and the X; it stays on screen in full screen. The bar of
  a document holds its path, which is the link to the document page, and a
  document the viewer cannot read shows the reason and a Retry in place of the
  frame. The
  conversation stays behind the panel, so the close gives back the thread where
  it stood and the text in the composer. An address that is neither http(s) nor
  a path that starts with `/` opens nothing, and the row shows it as text.
- The divider between the conversation and a panel drags to another width. A
  panel holds between 14rem and 60 percent of the window, and the width is kept
  on the device for that person, that panel, and that breakpoint.

### The charm beside the name

One charm shows beside the name of a workspace, wherever the name shows: the
rail, and the header of the workspace chat, next to the two-person icon of a
shared one. It has two states, and a workspace with nothing running and nothing
waiting carries no charm at all.

- **Working.** Joshua has something in flight for this workspace: a long job
  that has not ended (see [The running charm](#the-running-charm)), a turn of
  the thread, an assignment that is running, or a developer job that has not
  ended. While a long job runs, the charm stands in the place of the unread
  count, and the count comes back when the job ends.
- **Waiting.** Something of it asks the person: an assignment that stopped with
  a question or a request, or a developer job that asked a question. A draft is
  no charm: it asks nothing, so a workspace whose only open item is a draft
  carries none.

Working wins over waiting: Joshua is on it, so the person has nothing to do
yet. Hover or tap gives one line of what it is, such as `assignment 31 has a
question`, and that line is the accessible name of the icon too, because the
charm stands for no text on screen. It is read-only: nothing on it acts.

The viewer composes the state in `gateway/joshua_gateway/viewer_workspaces.py`,
and `GET /api/v1/workspaces` and `GET /api/v1/workspaces/{slug}` carry it as
`charm`: `{"state": "working" | "waiting", "reason": "..."}` or null. The
sources are core's `running` and `turn_in_flight`, the assignments manager, which gives the
runs and the drafts of the signed-in person with the workspace of each, and the
developer addon, which gives its jobs with the channel each one reports to. A
source that is not configured, or that does not answer, is left out, so the
charm is what the other sources say and never an error. An assignment paused at
the subscription limits carries no charm: it waits for a window to reset, which
needs no person, and nothing of it is running. A draft carries no charm either:
it waits for a person to start it, which is not a question to answer.

**The developer addon as a source.** The viewer reads `GET /v1/jobs` on the
addon with a bearer token, and takes the jobs that have not ended: a status of
`dispatched` or `running` (an older service says `in_progress`). The job
carries `notify_channel`, the channel it reports to, which is
`workspace:<id>` for a job a workspace dispatched, and that is how a job finds
its workspace: a job of another channel, or of none, lights no charm. A job
with no question is the working charm, and a job that carries a `question` is
the waiting charm, with the question itself as the line of why, cut at 200
characters. The two settings are `DEVELOPER_URL` and `DEVELOPER_TOKEN` on the
viewer ([operations.md](operations.md#the-developer-addon-as-a-source-of-the-charm)):
the chart gives them from `viewer.developerUrl` and a `DEVELOPER_TOKEN` key of
`secrets.viewer`. With either one missing the source is off and the viewer
makes no call. The request has a two-second timeout, so a slow addon cannot
hold the workspace list, and a call that fails or answers anything but 200 is
one log line.

### Viewer routes

Every route is under `/api/v1/workspaces`, behind the sign-in. Each one proxies
the route of the same name on core, with `CORE_URL` and `JOSHUA_TOKEN_VIEWER`,
and names the signed-in person. A guest gets 403. Every write checks the
`Origin` header. Core's status and body come back as they are. The list and the
read of one workspace carry one field that core does not give: `charm` (above).

| Route | Core route |
|---|---|
| `GET`, `POST /api/v1/workspaces` | `GET`, `POST /v1/workspaces` |
| `GET /api/v1/workspaces/options` | `GET /v1/workspaces/options` |
| `GET /api/v1/workspaces/templates` | `GET /v1/workspaces/templates` |
| `GET`, `PATCH /api/v1/workspaces/{slug}` | `GET`, `PATCH /v1/workspaces/{slug}` |
| `GET`, `POST /api/v1/workspaces/{slug}/items` | `GET`, `POST /v1/workspaces/{slug}/items` |
| `PATCH`, `DELETE /api/v1/workspaces/{slug}/items/{id}` | the same on core |
| `POST /api/v1/workspaces/{slug}/read` | `POST /v1/workspaces/{slug}/read` |
| `GET`, `POST /api/v1/workspaces/{slug}/notify` | `GET`, `POST /v1/workspaces/{slug}/notify` |

`GET /v1/workspaces/options` returns `servers` (the servers that the person may
use, each with a `name` and a one-line `description`), `models` (the models of
the instance, each with the `id` the workspace holds and the `name` a person
reads), `people` (every
member of the roster but the caller, each with an `id`, a `name`, and the
`servers` they may use, to share a workspace with), and `default_servers` (the
servers a new workspace starts with). The `servers` of a person are kept to
the servers of `servers`, so a server this instance hides from the caller is
named in no entry of `people`. The description is the optional
`description` of the server in `mcp:`. Without it, the name is used. The slugs
`options` and `templates` are reserved.

The Templates page of the admin area reads and writes the templates under
`/api/v1/admin/templates`: `GET` lists them, `POST` makes one,
`POST /api/v1/admin/templates/{name}` changes one, and
`POST /api/v1/admin/templates/{name}/remove` deletes one. Each one proxies
core's `/admin/workspace-templates` routes. They are the owner's alone: a
member and a guest get 403.

The chat routes take `workspace` (a ref, two segments for a workspace on
screen): `POST
/api/v1/chat/<person>/turns` in the JSON body or the form, and `GET
/api/v1/chat/<person>/history` in the query. The documents list takes
`tag`: `GET /api/v1/documents?tag=ws:<slug>` keeps the documents with that tag.

## The main thread

Normal chat is one thread. A viewer turn, or a turn from the terminal, with no
`workspace` runs in the main conversation of the person: the most recently
active conversation of the person that is a direct chat and is not a
`workspace`, `cli` or `voice` channel. The fallback is the `cli:<person>`
conversation. Channels sends `thread: "main"` in the turn, and the transcript
route reads the same conversation.

The viewer only pulls. A viewer turn does not change `last_channel_id` of the
main conversation, so a reminder or the reply to an event still goes to the
phone. Core runs the turns of one conversation one at a time, whatever the
channel. Old `cli:<person>` history stays in the database and is not shown.

A session is built for the channel of its first turn. When a turn arrives from
another channel, it starts with a line that names its channel, so the guidance
for that channel applies (Markdown in the viewer, plain text on iMessage). The
line is added when the channel changes, and on each turn off the channel of the
session.

## Configuration

| Key | Default | Meaning |
|---|---|---|
| `workspaces.allowed_callers` | `viewer`, `gateway`, `assignments` | Fleet identities that may call `/v1/workspaces`. |
| `workspaces.models` | empty | The models a workspace may pick. Empty accepts any text, and the picker then offers the models of `assignments.models`. |
| `workspaces.context_cap` | `150000` | Input tokens over which a workspace turn ends its session. |
| `workspaces.max_turns` | `50` | The least number of agent turns that a workspace turn gets. |
| `workspaces.notes_max_chars` | `16000` | The size limit of the notes of a workspace, for the tools and the routes. Between 1000 and 64000. |
| `workspaces.auto_continue_max` | `3` | The turns in a row that core starts after a wrap-up that asked to go on. `0` turns it off. |
| `workspaces.tool_search_max_servers` | `3` | Servers up to which a workspace runs with tool search off. |
| `workspaces.tool_result_max_chars` | `20000` | The characters of one MCP tool result that a workspace turn takes. The gateway cuts a longer one and the note says what to do instead. `0` turns the cut off. |
| `scratch.save_result_over_chars` | `20000` | The characters over which the gateway saves a whole tool result in the scratch space of the thread and keeps this much of the text in the reply. `0` saves none. |
| `workspaces.repo_check` | `true` | Check a `develop` or `rework` call from a workspace against the `repo` items of that workspace. `false` lets every call through. |
| `files.read_default_lines` | `500` | The lines one `read_file` with no `limit` gives back, in a workspace and everywhere else. `0` turns the window off. |
| `workspaces.viewer_url` | none | The public address of the viewer, for the link in `send_to_normal_chat`. |
| `workspaces.hint_sim` | `0.70` | The similarity over which normal chat gets the line "May relate to workspace X". |
| `workspaces.tasks_url` | none | The address of the tasks addon, for "Next steps" in the block. Without it, the section is off. Kubernetes: `http://tasks:8000`. The docker compose file has no tasks service, so it sets nothing. |

Each `mcp:` server can have a `description`, one line (200 characters at most)
that the new workspace page shows beside the name.

### The default servers of a new workspace

The owner sets one default set for the instance, in the viewer under
Admin → Instance, as the setting `workspaces.default_servers`: the server
names, separated by a comma. There is no per-person default, and the owner is
the only role that writes it ([settings.md](settings.md)).

The new workspace page starts with those servers ticked, and whatever the
person leaves ticked is what the create sends: a change on the page wins.
The options route drops from the pre-pick a name that this instance does not
declare and a server the person may not use, so the page never shows a
server ticked that the create would refuse (422). For a shared workspace the
page keeps the pre-pick to the servers that every person of the roster of
the workspace may use, which is the rule the create applies, and unticks the
rest as people are added.

An empty setting ticks nothing. A workspace that exists already does not
change: the set applies at the create alone.

A template ticks its own servers: the person who picks one gets the servers of
the template in place of the default set (see [Templates](#templates)).

See [config.md](config.md#workspaces).
