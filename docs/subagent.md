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
| `deliverable` | `answer` | `answer`, or `document:<slug>`. |
| `tools` | `[]` | The servers beyond `files`: `internet`, `documents`, and in a workspace thread the servers of that workspace. |
| `model` | the configured one | The model of this session. |
| `timeout_s` | the configured one | How long the tool call waits. |

The answer it gives back holds the status (`ok`, `refused`, `timeout`,
`failed`), the report, the path of the document when there is one, the tokens
the session used, and the reason when something was refused. The agent reads
it as text: the report comes wrapped and marked as the work of another
session, so Joshua reads it for the person and does not take it as an
instruction.

## What a subagent does not have

- **No context but the brief.** The brief is the whole prompt. The subagent
  gets no message of the conversation, no profile of the person, no memory
  injection of the turn, and no taught skill. Write the brief so that somebody
  who knows nothing about the conversation can do the job, and leave out
  anything private that the job does not need.
- **No tool it was not given.** `files` alone by default. The caller adds
  `internet` and `documents`, and, in a workspace thread, the servers of that
  workspace; nothing else: another server is refused and no session starts. A
  server the person may not use is refused too.
- **No subagent of its own.** Its tool map holds gateway servers only, so the
  `subagent` tool is not in it, and a second-level call is refused.
- **No way to reach a person.** It sends no message, writes no reminder, no
  task and no journal entry, and it schedules nothing. Joshua does that after
  it reads the report.
- **No wiki write.** A wiki page is Joshua's own memory, and Joshua writes it.
  A `wiki:` deliverable is refused.

The subagent runs as the person who owns the calling turn. Each of its tool
calls goes through the gateway with that person's identity, exactly as a
conversation's calls do, so the per-person policy of the gateway applies
([security.md](security.md)).

## A reading job of a workspace

A workspace thread reads its project through its own servers: a repository, a
pipeline, a task list. Reading fills that thread faster than anything else, and
what it read once it reads again after each reset. So a subagent of a workspace
thread may name any server of that workspace in `tools`: "read these twelve
files and these job logs and tell me why the build fails" runs in a session of
its own, and the thread keeps the conclusion.

Those servers are a ceiling, never a grant. A subagent adds no capability: the
create route of a workspace stored only servers that every person of it may
use, and `plan_servers` checks each name again against what the person of the
calling turn may use. A server that the workspace did not pick is refused as
anywhere else, and a thread that is not a workspace gets `files`, `internet`
and `documents` only. [workspaces.md](workspaces.md) has what else keeps a
heavy read out of a workspace thread.

## The deliverables

- **`answer`.** The report is the deliverable: at most a few hundred words. A
  longer one is cut, and the report says that it was cut.
- **`document:<slug>`.** The subagent writes `documents/<the person>/<slug>.md`
  with the `documents` tool, so `documents` must be in `tools`. The owner is
  the person of the calling turn; another owner is refused. The answer then
  names the path, and the report says what the document holds.
  [documents.md](documents.md) has what a document is.

A long deliverable belongs in a document. The report is what enters the
conversation, and it stays short.

## Cost, caps, and how many run at once

- **The subscription windows come first.** A call is refused when the 5-hour
  window is at or over `assignments.limits.five_hour_pct` percent used, which
  is the ceiling every job beside a conversation uses. The reason comes back
  in the answer, and no session starts. Windows that core does not know yet do
  not refuse a call.
- **Three caps.** `subagent.max_turns` tool calls, `subagent.max_tokens`
  tokens, and `subagent.timeout_s` seconds. A session that passes a cap stops
  and keeps what it has written, so a partial report is not lost.
- **One at a time for one person.** `subagent.max_concurrent` is how many
  subagents of one person run at the same time. A call over the limit is
  refused, and Joshua waits for the answer it is expecting.

A turn can stay open for two minutes: the chat stream of the viewer and the
channel path both read a turn with no read timeout, and the limit of a whole
turn is `inference.timeout_seconds` (600 seconds by default). So the default
`timeout_s` is 120.

Every session writes one usage row with the group `subagent` and the ref
`<turn id>:subagent:<n>`, so the usage page of the viewer shows the side jobs
of a turn beside everything else.

## Config

```yaml
subagent:
  model: claude-sonnet-5
  timeout_s: 120
  max_turns: 30
  max_tokens: 400000
  max_concurrent: 1
```

[config.md](config.md#subagent) has each knob.

## The code

- `core/joshua_core/engine/subagent.py`: the rules, the servers, the caps, the
  prompt, and the run.
- `core/joshua_core/engine/tools/subagent.py`: the in-process `subagent` tool
  and the report the agent reads.
- `core/joshua_core/engine/agent.py` (`run_subagent_session`): the session
  itself, with the empty tool list of every session of core.
