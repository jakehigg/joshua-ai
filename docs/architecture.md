# Architecture

Joshua is three containers and one database. The three containers ship from one
repository and one `docker-compose.yml`. Four more containers are optional and
off by default: the viewer, `assignments` with its git proxy, and code
execution. The same code runs on one Docker host and on Kubernetes.

![The containers of Joshua, the trust boundaries, and the routes between them](images/architecture.svg)

```
            inbound trust boundary                  outbound trust boundary

Telegram ─┐   ┌──────────┐  POST /v1/turns   ┌──────┐       ┌─────────┐
iMessage ─┤   │          │ ────────────────► │      │  MCP  │         │ ──► the MCP upstreams
terminal ─┼──►│ channels │                   │ core │ ────► │ gateway │     and the addons
voice    ─┤   │          │ ◄──────────────── │      │       │         │ ──► code execution
webhooks ─┘   └──────────┘  POST /v1/deliver └──┬───┘       └────┬────┘     (optional, no egress)
                                                │                │
                  Postgres + the /data volume ──┘                └──► assignments (optional, the
                                                                      closed network, with the
                                                                      git proxy)

the builtins run in the gateway: files, documents, code-execution, internet
the internet agent runs in core, and it is the one path to the open web
```

The viewer is optional too. It is the gateway image with a second entry point:
the chat, the wiki, the journal, the documents, the workspaces, the
assignments, the usage, and the settings. It calls core, channels, and the
assignments container, and it holds one fleet token and no upstream
credential.

## The three goals

Every design choice serves these goals, in this order:

1. **Security through reduced agency.** The agent has no file tools, no shell,
   and no direct web access. It reaches the world in three ways only: a reply
   through `channels`, an MCP tool call through `gateway`, and a question to the
   internet agent, which searches the open web and holds nothing else.
2. **Each task in the right container.** `channels` is the inbound trust
   boundary. `core` is the agent, the memory, and the scheduler. `gateway` is
   the outbound trust boundary and holds every upstream credential.
3. **Usable by one person, by a group, and by self-hosters.** One
   `joshua.yaml`, one compose file, `make up`.

## channels

`channels` talks to the messaging platforms. It receives a message from
Telegram, iMessage, the terminal, voice, or a webhook. It checks the sender against the
`people` and `groups` lists, applies the rate limit, and stores any attachment.
Then it posts one normalized turn to `core`. A reply comes back the same way:
`core` calls `channels`, and `channels` sends the text to the platform.

`channels` holds the platform credentials: the Telegram bot token and the
BlueBubbles password. It holds no upstream tool credential.

## core

`core` runs the agent. It keeps one session per conversation, composes the
system prompt, and calls the Claude Agent SDK. The SDK gets an empty tool list,
or only `ToolSearch` with [tool search](config.md#tool-search) on.
Every capability the agent has is an MCP server. Some run inside `core`
(memory search, reminders, adding a person, the subscription limits, looking
something up on the open web). The rest sit behind `gateway`.

The `internet` tool asks the internet agent, an ephemeral worker in `core`. The
worker gets one question and none of the conversation, and it holds the web
tools and nothing else. The `subagent` tool starts a session of the same kind
for a larger errand: it gets a brief, the MCP servers of the session that
called it narrowed to what the job needs, and nothing of the conversation, and
only its short report comes back ([subagent.md](subagent.md)). It can write a
document or a wiki page instead, and then the report names the path and the
text never enters the conversation. In a workspace thread it holds the servers
of that workspace, so a heavy read runs in that session and the thread keeps
the conclusion and not the sources. On the Anthropic server, a search
runs on Anthropic's side as `WebSearch`. On another server, a search goes
through the gateway
route `POST /v1/search` to the SearXNG instance of `internet.search`, and with
no `internet.search` the worker has no search. Reading a page runs in `core`, only when
`internet.fetch.enabled` is on, and only for a page the worker was given.
[security.md](security.md) has the whole design.

`core` owns the database and the data volume. It indexes the volume for
retrieval, writes the nightly reflection, and runs the scheduler.

`core` holds the model credentials and the database password. For each model
call, it picks the server and the credential of that job from the
[`inference`](config.md#inference) section: by default the Claude
subscription. At start it removes the provider variables from its own
environment, so the CLI of a job gets the credential of that job and no other.
It reaches the model server, and, when fetch is on, the pages the internet
agent reads.

## gateway

`gateway` is one MCP endpoint for `core`. It maps each request to the speaker,
applies the speaker's tool policy, and proxies the call to
the upstream MCP server. It holds every upstream credential, so a compromised
session in `core` cannot read one.

Four builtin MCP servers run inside `gateway` and need no package. `files` is
the only path that writes the wiki and a person's journal, and it confines
every path to its root. There is one wiki. Everyone reads it, a member writes
it, a guest reads it only. `documents` holds the plans, the reports, and the
other documents of the members ([documents.md](documents.md)).
`code-execution` runs the Python that the agent writes, in the code execution
container: a stock Jupyter server with no network, no `/data`, and no secret
of the instance ([code-execution.md](code-execution.md)). `internet` takes one
question to the internet agent in `core`, for a caller that holds no web tool.
[mcp-servers.md](mcp-servers.md#the-builtin-servers) has the entries that turn
each one on.

The gateway bounds what one read brings into a workspace thread. It cuts one
tool result of a workspace turn to `workspaces.tool_result_max_chars`
characters, and the note tells the agent to ask the tool again for a smaller
part or to give the reading to a subagent; a turn of any other chat gets the
whole result. One `read_file` of `files` gives `files.read_default_lines`
lines, in a workspace and everywhere else, with a header that says how to ask
for the rest ([workspaces.md](workspaces.md)).

The viewer runs from the same image, as its own service. It is one React
single-page app (`gateway/frontend`), built by the node stage of
`gateway/Dockerfile` and served at the root of the host behind its own
sign-in page and one signed session cookie, or behind `viewer.anonymous`,
which serves a request with no cookie. Core checks each secret over its
`/auth/*` routes, so the viewer holds no password. It serves plain HTTP on a
network you trust, with a reverse proxy in front for TLS.
Everything it shows comes from a JSON API under
`/api/v1/`, which carries the wiki pages, the journal, the search, the usage,
the links, the documents, the assignments, the chat and the workspaces. The
chat reaches the `channels` container through `viewer_channels.py` and
`viewer_multipart.py`; the workspaces proxy core's `/v1/workspaces` through
`viewer_api/workspaces.py` and `workspace_items.py`. The viewer holds one
fleet token, its own, and no upstream credential.
[operations.md](operations.md#the-viewer) says how to turn it on.

## assignments

`assignments` is a fourth container, optional and off by default. It runs long
jobs for a member in the background: an assignment. Joshua starts one with the
`start_assignment` tool, through the gateway, and continues the conversation.
When the assignment ends or must stop, the container sends an event to
channels `POST /v1/events`, and core runs it as a turn in the person's
conversation.

A long job needs a checkout, a shell, and file tools. Core must not hold
them, because core holds every fleet token and the model credential. So the
work runs in its own container, which holds no model credential and no
MCP credential. It holds one fleet token of its own, the bearers of its
callers, and the database URL. A clone goes to the git proxy, a read-only git
server in a container of its own, which puts the token of the host on the
fetch and refuses a push, so a session never holds a git token. The container
keeps its rows in the schema `assignments`
of the shared Postgres. It mounts `/data` read-only. A session has no route to
the open web and none to a git host: its research goes to the `internet`
server with `use_internet`, and its clone to the proxy.
On Kubernetes, a network policy lets only the gateway and the viewer reach it,
and lets it reach only gateway, channels, core, the database, DNS, and the git
proxy; with compose it is on the `closed`
network, which has no route off the host. The proxy holds the read token of
each git host you name, and it is the one container with a route to those
hosts.

Each assignment runs one Claude Agent SDK session in a scratch directory, in
slices. Before each slice, the container reads core's `GET /v1/limits`, and
the assignment stops at the ceiling that its spec sets on the subscription
windows. The session sends its model calls through core's forwarder, so the
model credential stays in core, and core gets one usage row for each slice.
[assignments.md](assignments.md) has the whole design.

## Who may call what

Every container loads the fleet tokens (`JOSHUA_TOKEN_<NAME>`). A caller sends
its own token as a bearer. The callee matches it and gets the caller's identity.
A missing or wrong token gets 401. An identity that is not on the route's list
gets 403.

| Route | Allowed callers |
|---|---|
| core `POST /v1/turns`, `POST /v1/turns/stream` | `channels` (and `laptop` for a `cli` handle) |
| core `GET /v1/transcript` | `channels`, `laptop` |
| core `POST /v1/memory/search` | `memory.search.allowed_callers` (default `viewer`, `mcp`) |
| core `GET /v1/usage` | `usage.allowed_callers` (default `viewer`) |
| core `POST /v1/usage` | `usage.writers` (default `assignments`, `developer`), rows of kind `assignment` or `developer` only |
| core `/v1/workspaces` (list, create, read, change, items, block) | `workspaces.allowed_callers` (default `viewer`, `gateway`, `assignments`); the caller names the person, and every route is scoped to that person. `POST /v1/workspaces/by-id/{id}/items` and `GET /v1/workspaces/by-id/{id}/repos` are for the gateway and take no person |
| core `POST /v1/history/search`, `POST /v1/history/read` | `assignments` only; read-only, and core turns the person and the workspace of the run into the conversations it may read |
| core `ANY /v1/model/{path}` | `inference.forwarder.allowed_callers` (default `assignments`), and any other token gets 401 |
| channels `POST /v1/deliver`, `GET /v1/channels/resolve` | `core` |
| channels `POST /v1/events` | `channels.webhooks.allowed_callers` (default `laptop`, `ci`, `viewer`) |
| channels `POST /v1/cli/turns/stream`, `GET /v1/cli/outbox`, `GET /v1/cli/transcript` | `channels.webhooks.allowed_callers` |
| channels `POST /webhook/imessage/{secret}` | no bearer; the path secret is the credential |
| gateway MCP routes | `gateway.person_header_callers` (default `core`, `assignments`, `developer`) |
| gateway `POST /v1/snapshots/{name}` | `core` only |
| `/admin/*` on every container | `ADMIN_CALLERS` (default `laptop`, `ci`) |
| core `/admin/people` and below (the roster) | `ADMIN_CALLERS`, and `AUTH_CALLERS` (default `viewer`) |
| `/healthz`, `/readyz` on every container | open, no secrets in the answer |
| core `GET /v1/limits` | open; percentages and reset times only |
| assignments `/mcp` | a bearer in `ASSIGNMENTS_TOKENS` (a person) or `ADDON_TOKEN` (read only); the gateway sends it |

`contracts.md` has the request and response shapes.

## The data volume

One volume mounts at `/data` in all three containers. Each container writes its
own part of it:

| Path | Writer |
|---|---|
| `people/<id>/attachments/`, `inbox/` | channels |
| `wiki/journal/YYYY/MM/DD/YYYY-MM-DD.md`, `wiki/people/<id>.md`, `wiki/people/everyone.md` | core, at the nightly run |
| `wiki/` | gateway, for a member |
| `wiki/journal/YYYY/MM/DD/<slug>.md` | gateway, for a member |
| `wiki/joshua-docs/` | core, at each start |
| `documents/<owner>/<slug>.md` and the comments beside it | gateway, for a member |

`data-layout.md` describes the tree. `memory.md` describes what `core` does with
it.

## One instance, one group of people

One instance serves one group of people. There is no multi-tenant mode. A
second group gets a second instance: the same three containers, a second
database, a second volume, and its own `joshua.yaml`. The two instances share
nothing.

Inside one instance, a person is an `owner`, a `member`, or a `guest`, and
`people[].role` in your own `joshua.yaml` says which. The role is a trust
tier. A guest has their own notes and journal, but does not see the shared
profile in the prompt and cannot add people. An owner is a member who also
keeps the roster in the viewer and manages the scheduled tasks of everyone; an
instance with no owner keeps working with members only. `security.md` states
what each role can reach.
