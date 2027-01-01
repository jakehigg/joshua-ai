# The subagent

A subagent is one short-lived session that Joshua starts for one side job of a
turn. It takes seconds to minutes, it holds a brief and nothing else, and only
its short report comes back into the conversation.

It is there because a conversation that runs a project carries that project in
its context. A side errand in the same turn — research a kettle, summarise a
long page, refine a document on another subject — would otherwise pull its
sources, its tool output and its drafts into that context, and the rest of the
conversation would have to live beside them. A subagent keeps that work in a
session of its own and reports in a few hundred words.

Joshua has three sizes of work beside a conversation:

| | A subagent | An assignment | A developer task |
|---|---|---|---|
| How long | seconds to minutes | hours to days | minutes to hours |
| Where it runs | in `core`, in the turn | the assignments container | the assignments container |
| What it has | a brief, a few tools | a plan, checkpoints, a repository | a repository and a branch |
| What comes back | one short report | a document and a message | a pushed branch |

[assignments.md](assignments.md) and [developer.md](developer.md) have the
other two.

## The tool

The agent calls one tool, `subagent`:

| Argument | Default | What it is |
|---|---|---|
| `brief` | — | Everything the subagent gets. |
| `deliverable` | `answer` | `answer`, `document:<slug>`, or `wiki:<folder>/<page>`. |
| `skill` | `""` | A page of `wiki/skills/` as the procedure of the job. |
| `tools` | `[]` | Narrows the servers of this session for this one call. Empty inherits all of them. |
| `model` | the configured one | The model of this session. |
| `timeout_s` | the configured one | How long the tool call waits. |
| `await` | `true` | `false` answers with a handle and reports later as its own turn. |

The answer it gives back holds the status (`ok`, `refused`, `timeout`,
`failed`, `started`), the report, the path of the document or the wiki page
when there is one, the handle of a call that did not wait, the tokens the
session used, and the reason when something was refused. The agent reads it as
text: the report comes wrapped and marked as the work of another session, so
Joshua reads it for the person and does not take it as an instruction.

## What a subagent does not have

- **No context but the brief.** The brief is the whole prompt. The subagent
  gets no message of the conversation, no profile of the person, and no memory
  injection of the turn. Write the brief so that somebody who knows nothing
  about the conversation can do the job, and leave out anything private that
  the job does not need. A named `skill` is the one other thing in the prompt.
- **No tool beyond the ones of the session that called it.** A subagent
  inherits the gateway servers of that session, and `tools` narrows them.
  Nothing widens them: a server the session does not hold is refused and no
  session starts.
- **No subagent of its own.** Its tool map holds the gateway servers and the
  `scratch` space of the calling conversation, so the `subagent` tool is not in
  it, and a second-level call is refused.
- **The scratch space of the conversation that sent it.** A brief can send a
  subagent to read a tool result that was too big for the calling turn: the
  session holds the same folder and reads it with `scratch_read` or
  `scratch_search`. See [scratch.md](scratch.md).
- **No way to reach a person.** It sends no message, writes no reminder, no
  task and no journal entry, and it schedules nothing. Joshua does that after
  it reads the report.

## The tools of a subagent, and why `tools` matters

A subagent runs as the person who owns the calling turn. Each of its tool calls
goes through the gateway with that person's identity, exactly as a
conversation's calls do, so the per-person policy of the gateway applies
([security.md](security.md)). What it holds is what that session holds: the
servers the person may use, and in a workspace thread the servers that
workspace picked among them.

Inheritance is wide, and the narrowing is the control. **A brief reaches every
server its subagent holds**, the cluster and the chat channels included, so a
brief that goes wrong goes wrong with all of them. Name the one or two servers
the job needs:

```
subagent(brief: "…", tools: ["internet"])                      research
subagent(brief: "…", deliverable: "document:kettles",
         tools: ["documents"])                                 a document
subagent(brief: "…", deliverable: "wiki:notes/kettles",
         tools: ["files"])                                     a wiki page
subagent(brief: "…", tools: ["gitlab"])                        a reading job
```

Two refusals keep the two mistakes apart: a server the person may not use at
all says so, and a server the person may use but this session does not hold
says which servers the session holds. The deliverable needs its own server in
the set: `documents` for a document, `files` for a wiki page.

## A reading job of a workspace

A workspace thread reads its project through its own servers: a repository, a
pipeline, a task list. Reading fills that thread faster than anything else, and
what it read once it reads again after each reset. So a subagent of a workspace
thread holds the servers of that workspace: "read these twelve files and these
job logs and tell me why the build fails" runs in a session of its own, and the
thread keeps the conclusion.

Those servers are a ceiling, never a grant. A subagent adds no capability: the
create route of a workspace stored only servers that every person of it may
use, and each name is checked again against what the person of the calling turn
may use. [workspaces.md](workspaces.md) has what else keeps a heavy read out of
a workspace thread.

## The deliverables

- **`answer`.** The report is the deliverable: at most a few hundred words. A
  longer one is cut, and the report says that it was cut.
- **`document:<slug>`.** The subagent writes `documents/<the person>/<slug>.md`
  with the `documents` tool, so `documents` must be in `tools`. The owner is
  the person of the calling turn; another owner is refused.
  [documents.md](documents.md) has what a document is.
- **`wiki:<folder>/<page>`.** The subagent writes `wiki/<folder>/<page>.md`
  with the `files` tool, so `files` must be in `tools`. A member only: the wiki
  is read-only for a guest. `wiki/journal/`, `wiki/people/` and
  `wiki/joshua-docs/` have a writer of their own and are refused before a
  session starts. So Joshua can send a subagent to bring a page up to date
  while a person talks about something else, and the page never enters the
  conversation.

The answer names the path of a document or a page, and the report says what it
holds. The text itself stays where it was written: that is the point of a long
deliverable. The report is what enters the conversation, and it stays short.

## A skill as the procedure

`skill` names one page of `wiki/skills/`, and its body goes into the prompt of
the subagent as the procedure of the job. **The brief carries the data of the
day; the skill carries the procedure.** Where the two disagree, the brief wins.

- The `triggers` of the page do not apply. A skill fires by phrase in a
  conversation; a subagent gets one because Joshua named it.
- The `for:` field still holds. A skill the person of the calling turn may not
  use is refused, and no session starts.
- A skill widens no tool set. `tools` is the only list that decides the servers
  of a subagent.
- A skill carries no flag about subagents, and any session can use any skill.
  Joshua decides per call, from the job, whether the work goes to a subagent.

The name may be written `kettle-research`, `kettle-research.md` or
`wiki/skills/kettle-research.md`. Anything that is not one page at that exact
depth names no skill, and the call is refused. [memory.md](memory.md#taught-skills)
has how a person teaches a skill.

## A call that does not wait

`await: false` answers at once with a handle, and the session runs in the
background. One event turn then arrives in the thread with the result: the
handle, the deliverable, the brief, and the same report the agent would have
read in the turn. A timeout and a failure arrive the same way, with the reason,
so a thread always hears the end of a subagent it was told about.

Use it for a job of minutes the person is not sitting and waiting for. Joshua
tells the person what is running, goes on with the conversation, and comes back
with the result when it lands. A call that waits is the default, because a
person who asked a question is waiting for the answer.

## In the chat while it runs

A subagent that starts is called out in its thread: the handle, the
deliverable, and one line of the brief, as a row of the transcript that no turn
runs for. A person reads which side job Joshua sent and what for. The
deliverable never comes through that row.

While it works, the thread shows the one running indicator the chat already
has. A turn in flight wins; with no turn in flight the running subagent of the
thread is the state the chat reads. There is no second indicator.

## The record of a session

A session nobody watched is written down, as rows of the transcript of the
thread that sent it. So a person can ask afterwards what a side job actually
did, and Joshua can answer from the record instead of from the few hundred
words of the report.

Each session writes four kinds of row, in the order they happen:

| Row | What it holds |
|---|---|
| `brief` | The deliverable and the whole brief, as the session got it. |
| `assistant` | One text the subagent wrote, and the tool calls it made with it: the name of each tool and its arguments. |
| `tool` | The result of one tool call, with the tool it came from and whether the call failed. |
| `outcome` | Why the session stopped — it reported, its time cap, its turn cap, its token cap, or a failure — with the path it wrote and the tokens it used. |

Every row carries the handle of the session, the person it ran for, and the
turn that sent it. A row is written as it arrives, so a session that fails
keeps what it wrote before the failure, and a store that refuses a row never
breaks a session.

**The arguments of a tool call are masked.** A value whose name is a
credential — a token, a password, a key, an authorization header, a cookie, a
signature — is written as `[masked]`, whatever it holds and however deeply it
sits in the arguments. A long argument and a long result are cut: the record
says what the subagent did, not everything it read.

**Only the agent of that conversation reads it.** Joshua reads the record with
the `history` tools and the scope `sessions`, which is this conversation and
nothing else: another chat of the same person and a group chat find no row of
it ([memory.md](memory.md#the-history-of-a-person)). No person-facing read
returns one either — the thread a person scrolls, the transcript route, and
the unread counts all leave the rows out — so a person asks Joshua for the
record and Joshua reads it out.

**How long it stays.** A row stays as long as the transcript of the
conversation does: nothing deletes a transcript, and removing a person keeps
it. The text of a `tool` row is the exception. Seven days after the session,
the end of the next session drops it and leaves the row with a note in its
place, so the record still says which tool ran and what it was asked long
after the page it read is of no use to anybody.

## Cost, caps, and how many run at once

- **The subscription windows come first.** A call is refused when the 5-hour
  window is at or over `assignments.limits.five_hour_pct` percent used, which
  is the ceiling every job beside a conversation uses. The reason comes back
  in the answer, and no session starts. Windows that core does not know yet do
  not refuse a call.
- **Three caps.** `subagent.max_turns` tool calls, `subagent.max_tokens`
  tokens, and `subagent.timeout_s` seconds. A session that passes a cap stops
  and keeps what it has written, so a partial report is not lost.
- **Two at a time in one thread.** `subagent.max_concurrent` is how many
  subagents of one conversation run at the same time. The quota belongs to the
  thread, the workspace thread included, and not to the person who wrote the
  turn: two people of one group chat share it, and one person with two threads
  has two of each. A third call is refused with the reason, and Joshua waits
  for the answer it is expecting.

A turn can stay open for two minutes: the chat stream of the viewer and the
channel path both read a turn with no read timeout, and the limit of a whole
turn is `inference.timeout_seconds` (600 seconds by default). So the default
`timeout_s` is 120.

Every session writes one usage row with the group `subagent` and the ref
`<turn id>:subagent:<n>`, so the usage page of the viewer shows the side jobs
of a turn beside everything else. A call that did not wait writes the row of
the turn that sent it, whenever it ends.

## The model

`subagent.model` is the model of a session, and a call may name another. Joshua
picks per call: the configured one for a job of reading and reporting, and a
stronger one, `opus`, for a job of judgement, such as reviewing a pull request.

## When Joshua sends one

The core prompt says it: a side errand whose sources the conversation never
needs again — research, summarising a long page, reading a pile of files,
refining a document or a wiki page on another subject. Work the conversation
needs the material of, and a job that is one quick tool call, Joshua does
itself.

A person can also ask for one outright — "send a subagent to read this page and
tell me the three numbers" — and then Joshua sends it. The checks are the same
ones: the windows, the caps, and how many already run.

## Config

```yaml
subagent:
  model: claude-sonnet-5
  timeout_s: 120
  max_turns: 30
  max_tokens: 400000
  max_concurrent: 2
```

[config.md](config.md#subagent) has each knob.

## The code

- `core/joshua_core/engine/subagent.py`: the rules, the servers, the skill, the
  caps, the prompt, the run, and the recorder of the session.
- `core/joshua_core/store/transcript.py`: the rows of the record, the masking,
  and how long a tool result stays.
- `core/joshua_core/engine/tools/subagent.py`: the in-process `subagent` tool
  and the report the agent reads.
- `core/joshua_core/engine/agent.py` (`run_subagent_session`): the session
  itself, with the empty tool list of every session of core.
- `core/joshua_core/events.py` (`subagent_event`): the event turn of a call
  that did not wait.
