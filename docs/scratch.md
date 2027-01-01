# The scratch space

Every conversation of Joshua has one folder of working files: a chat thread, a
group thread, and a workspace thread alike. A tool result that is too big for
one reply goes there whole, and the agent reads the part it needs with the
`scratch` tools. The agent also writes its own notes there, which is how it
hands a long text to a subagent.

The folder is `/data/scratch/<conversation id>/`. It is on the data volume, not
in the wiki, so nothing in it is indexed, published, or committed.

## Why it is there

One MCP tool result can be hundreds of kilobytes: a file of a repository, a
pipeline log, a lock file. No reply carries that, and the agent has no shell
and no file tool to read it from disk. Before, such a result was lost: the
runtime kept it beside the session and told the model to read it with a
command, which the agent cannot run. The result now lands in the scratch space
of the conversation that asked for it, and the note at the head of the result
names the file.

## What happens with a big result

1. The agent calls a tool through the gateway.
2. The upstream answers with more than `scratch.save_result_over_chars`
   characters of text. Every part of the result that carries text counts, the
   file in an embedded resource included: that is how a server answers with a
   file, and github's `get_file_contents` is one such server.
3. The gateway writes the whole text to
   `scratch/<conversation id>/tool-results/<server>-<tool>-<n>.txt` and puts one
   note in front of the result. The note names the file, the size, how much of
   the text is in the reply, and the two tools that read the rest.
4. The reply carries the note, the first `scratch.save_result_over_chars`
   characters of the text, and every part of the result that carries no text,
   such as an image. The runtime of a session replaces a result that is too big
   for it, note and all, with a message about a file of its own that the agent
   cannot read, so the reply stays this size. A saved result carries no
   structured copy of itself either, because that copy is the same text again,
   and a session whose results may be shortened is listed with no output
   schema.
5. A workspace turn then cuts the result to `workspaces.tool_result_max_chars`.
   The note survives the cut, because it is the first block.
6. The agent reads the file with `scratch_read` or `scratch_search`, or sends a
   subagent of that conversation to read it.

## The tools

The `scratch` server runs inside core. The workspace agent, the chat agent, and
every subagent hold it. Each path is relative to the folder of the
conversation.

| Tool | Arguments | What it answers |
|---|---|---|
| `scratch_list` | `prefix` | Each file: the path, the size, when it was written, and when it expires. |
| `scratch_read` | `path`, `offset`, `limit`, `unit` | One window of a file, by `lines` (the default) or by `bytes`, with the length of the whole and the offset of the next window. |
| `scratch_search` | `path`, `pattern`, `literal`, `context`, `max_matches` | The lines that match, with their line numbers and the lines around them. |
| `scratch_write` | `path`, `text`, `mode` | Writes UTF-8 text: `create` (the default), `overwrite`, or `append`. |

A search takes a literal string unless the call sets `literal` to false. A
regular expression runs under four guards: at most 200 characters of pattern, no
repeat inside a repeat, the first 2000 characters of each line, and a stop after
two seconds. Each guard answers with a sentence that says what to do instead, so
a bad pattern cannot hang the server.

Every answer has a cap of `scratch.max_answer_bytes`. An answer that reaches it
says so and gives the offset to read on from.

## What the space refuses

A path comes from the agent, so every path is checked before a file is opened:

- an absolute path, a `~` path, `..`, `.`, a NUL byte, or a backslash;
- a name that is not plain (letters, digits, `.`, `-`, `_`), a hidden name, a
  name over 120 characters, or a path deeper than eight folders;
- a symlink at any step of the path, whether it points at a file or at a
  folder;
- anything that is not a regular file, so a device, a FIFO, a socket, and a
  folder are all refused;
- anything that is not under the folder of the conversation once the whole path
  is resolved.

A file is opened with `O_NOFOLLOW`, so a link that appears between the check and
the open is refused by the kernel as well. A refusal is one sentence, which the
agent reads and reports.

## One conversation, one space

The key of a folder is the id of the conversation, and the server derives it
from the identity of the session: the gateway from `X-Joshua-Conversation`,
which only a caller of `gateway.person_header_callers` may send, and core from
the conversation of the turn. **No argument of a tool names a conversation.**

- A session reaches its own space and no other one.
- A guest reaches the space of their own conversation, as a member does. The
  role changes no path.
- The owner of the instance has no cross-conversation reach through these tools
  either.
- A subagent runs with the id of the conversation that sent it, so it reads the
  file that turn saved.

Nothing in the space goes anywhere by itself. No tool sends a file to the
network, the wiki, the journal, or memory, and the index walks `wiki/` and
`shared/` only. A member who wants the text of a scratch file in the wiki copies
it with the `files` tools, on purpose.

## Caps

| Cap | Key | Default |
|---|---|---|
| One file | `scratch.max_file_mb` | 50 MB |
| One conversation folder | `scratch.max_space_mb` | 500 MB |
| The files of one folder | `scratch.max_files` | 1000 |
| One answer | `scratch.max_answer_bytes` | 16 KB |

A call that crosses a cap is refused with a sentence that names the cap, and the
agent reports it. A result the gateway cannot save leaves the turn as it is: one
log line, and the reply goes on without the note.

## Expiry

Core deletes every scratch file older than `scratch.expire_days` and removes the
folder that holds no file any more. The sweep runs at start and every
`scratch.cleanup_every_s` seconds. Closing a workspace deletes the scratch space
of its thread at once.

## Configuration

```yaml
scratch:
  save_result_over_chars: 20000
  max_file_mb: 50
  max_space_mb: 500
  max_files: 1000
  max_answer_bytes: 16384
  expire_days: 7
  cleanup_every_s: 3600
```

[config.md](config.md#scratch) has each key.
`save_result_over_chars: 0` saves no result; the tools stay, so the agent can
still keep notes.

## Where the code is

- `shared/joshua_shared/scratch.py`: every path check, every cap, and the four
  operations.
- `shared/joshua_shared/layout.py`: `scratch_root`, `scratch_key`, and
  `scratch_dir`.
- `gateway/joshua_gateway/tool_result_file.py`: the save of a big result and the
  note in front of it.
- `core/joshua_core/engine/tools/scratch.py`: the `scratch` MCP server.
- `core/joshua_core/scratch_cleanup.py`: the sweep that deletes an old file.
