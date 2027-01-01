# Joshua

> **Pre-release.** The interfaces, the config, and the data layout can change
> between commits. Read `docs/CHANGELOG.md` before you update.

Joshua is a personal AI agent for one person or a small group of people who
share it: a family, friends, a team. One repository ships it. One
`docker-compose.yml` runs it on a Docker host, and one Helm chart runs the
same images on Kubernetes. One instance serves one group of people, and there
is no multi-tenant mode.

The design keeps the agent's power low. The agent has no file tools, no shell,
and no web tools. It reaches the world in three ways only: a reply through
`channels`, a tool call through `gateway`, and a question to the internet
agent, which searches the open web and holds nothing else. The model calls go
to a Claude subscription, to the Claude API, or to another server that speaks
the Anthropic Messages API, such as LiteLLM in front of Bedrock. See
[docs/operations.md](docs/operations.md#the-model-server).

## Architecture

![The containers of Joshua, the trust boundaries, and the routes between them](docs/images/architecture.svg)

The source of the picture is
[docs/images/architecture.dot](docs/images/architecture.dot). Edit that file
and render it again with `dot -Tsvg`.

Three containers and one database always run:

- **`channels`** is the inbound trust boundary. It takes a message from
  Telegram, iMessage, the terminal, a voice front end, or a webhook. It checks
  the sender, applies the rate limit, stores any attachment, and posts one
  turn to `core`. It holds the platform credentials.
- **`core`** is the agent, the memory, and the scheduler. It owns the Postgres
  database and the `/data` volume, and it holds the model credential. Its own
  MCP servers run in process: `recall`, `history`, `internet`, `scheduling`,
  `registration`, `limits`, `subagent`, and `workspace`.
- **`gateway`** is the outbound trust boundary. It is one MCP endpoint for
  `core`, it applies the tool policy of each person, and it holds every
  upstream credential. The builtins `files`, `documents`, `code-execution`,
  and `internet` run inside it.

A shared package, `joshua_shared`, holds the code the containers use together.
[docs/architecture.md](docs/architecture.md) and
[docs/security.md](docs/security.md) say why each boundary is where it is.

## The optional parts

Each part below is off until you turn it on.

- **The viewer**: the web app of Joshua, a second entry point of the gateway
  image, with the chat, the wiki, the journal, the documents, the workspaces,
  the assignments, the usage, and the admin screens.
  [docs/operations.md](docs/operations.md#the-viewer)
- **Workspaces**: a place for one large piece of work, with its own chat
  thread, its own servers, and its own notes.
  [docs/workspaces.md](docs/workspaces.md)
- **Documents**: the plans, reports, and artifacts that Joshua writes and that
  you read and comment on. [docs/documents.md](docs/documents.md)
- **Assignments**: a long job that runs in the background in a fourth
  container, on a network with no route off the host.
  [docs/assignments.md](docs/assignments.md)
- **Code execution**: Python that the agent writes, run in a stock Jupyter
  container with no network, no `/data`, and no secret of the instance.
  [docs/code-execution.md](docs/code-execution.md)
- **The internet agent**: an ephemeral worker in `core` that gets one question
  and holds the web tools and nothing else. It is the one path to the web.
  [docs/config.md](docs/config.md#internet)
- **The addons**: a capability that runs in its own container outside this
  repository, such as the tasks addon or the developer addon. The gateway
  reaches it as an MCP server, and the viewer links to it.
  [docs/mcp-servers.md](docs/mcp-servers.md)

## Quickstart with compose

You need Docker with the Compose plugin, and a Claude subscription.

```
git clone https://github.com/jakehigg/joshua-ai.git
cd joshua-ai
make init-env                        # write .env, mint the tokens, pin the release
cp joshua.example.yaml joshua.yaml   # set the name, the timezone, the people
make validate                        # check joshua.yaml
make up                              # start postgres, gateway, core, channels
make chat AS=<your id>               # talk to Joshua in the terminal
```

Put your Claude token on the `CLAUDE_CODE_OAUTH_TOKEN` line of `.env` before
`make up`. The `claude setup-token` command prints one. With
`AGENT_BACKEND=stub` in `.env` instead, Joshua answers with fixed text and
everything else still works.

[docs/quickstart.md](docs/quickstart.md) walks through each step, and through
the viewer, in about fifteen minutes.

## Quickstart with the chart

The chart installs the same images on Kubernetes. It ships as a package on
each release.

```
VERSION=<the newest release, without the v>
curl -LO https://github.com/jakehigg/joshua-ai/releases/download/v$VERSION/joshua-$VERSION.tgz
helm install joshua ./joshua-$VERSION.tgz \
  --namespace joshua --create-namespace \
  --values my-values.yaml
```

Two things go in your own values file. `config` is the whole `joshua.yaml`, as
a string. `secrets` names the Secrets that you made first: the chart makes
none, because a credential in a values file reaches every copy of that file.
[charts/joshua/README.md](charts/joshua/README.md) has the values, the volume,
and the network policies.

## Run a release, or run your own build

There are two ways to run Joshua, and they do not interfere. Use the first one
unless you change the code.

**Run a release.** `make up` starts the images that the release workflow
publishes to the GitHub container registry. Nothing is built.

```
make up          # start
make down        # stop
make logs        # follow the logs
make pull        # get newer images
```

`make init-env` writes `JOSHUA_VERSION` into your `.env`, so your installation
stays on one release. A `git pull` does not move it. To update, put the
version you want in `.env`, then `make pull && make up`. The releases are at
<https://github.com/jakehigg/joshua-ai/releases>. To run the newest `main`
instead of a release, see "Run the newest main" in
[docs/operations.md](docs/operations.md).

**Run your own build.** `make up-dev` builds the images from your checkout and
starts those instead.

```
make up-dev      # build, then start
```

A build is tagged `joshua-ai-<component>:dev`, so it never replaces a release
on your machine. Both ways use the same containers and the same volumes, so
your data stays when you change from one to the other. A second checkout on
the same host needs a project name of its own: see "Run a second checkout on
the same host" in [docs/operations.md](docs/operations.md).

## Documentation

- [docs/quickstart.md](docs/quickstart.md): from nothing to a conversation.
- [docs/channels.md](docs/channels.md): the terminal, Telegram, iMessage,
  voice, webhooks.
- [docs/config.md](docs/config.md): every setting in `joshua.yaml`.
- [docs/mcp-servers.md](docs/mcp-servers.md): how to add an MCP server, and
  what the builtins do.
- [docs/memory.md](docs/memory.md): the wiki, the journal, the profiles, and
  retrieval.
- [docs/workspaces.md](docs/workspaces.md): one large piece of work, with its
  own thread.
- [docs/documents.md](docs/documents.md): plans, reports, and artifacts that
  you read and comment on.
- [docs/code-execution.md](docs/code-execution.md): Python in a container with
  no network.
- [docs/assignments.md](docs/assignments.md): long jobs that Joshua runs in
  the background. The guide is at the top.
- [docs/subagent.md](docs/subagent.md): the short-lived session Joshua starts
  for a side job of a turn.
- [docs/scratch.md](docs/scratch.md): the working files of one conversation,
  where a tool result too big for one reply is kept.
- [docs/developer.md](docs/developer.md): developer tasks, and the pull
  request Joshua opens for a branch one pushed.
- [docs/auth.md](docs/auth.md): how a person signs in to the viewer, and how
  the owner keeps the people.
- [docs/settings.md](docs/settings.md): the settings the owner writes under
  Admin → Instance, and the key that encrypts a secret one.
- [docs/notifications.md](docs/notifications.md): push notifications, and the
  VAPID keys the owner enters to turn them on.
- [docs/operations.md](docs/operations.md): health, logs, updates, backup, the
  viewer.
- [docs/architecture.md](docs/architecture.md): the containers and the
  boundaries.
- [docs/security.md](docs/security.md): what the agent can and cannot reach.
- [docs/contracts.md](docs/contracts.md): every HTTP route.
- [docs/data-layout.md](docs/data-layout.md): the tree under `/data`, and who
  writes each part.
- [docs/events.md](docs/events.md): how another system triggers Joshua through
  a webhook.
- [docs/enhancements.md](docs/enhancements.md): put your own frontend on the
  wiki, or run Otter Wiki.
- [charts/joshua/README.md](charts/joshua/README.md): the Helm chart.
- [docs/CHANGELOG.md](docs/CHANGELOG.md).

## Layout

- `shared/`: package `joshua_shared`
- `channels/`: package `joshua_channels`
- `core/`: package `joshua_core`
- `gateway/`: package `joshua_gateway`, and `gateway/frontend/` for the viewer
- `assignments/`: package `joshua_assignments`
- `charts/joshua/`: the Helm chart

Each member ships an image, built from its own `Dockerfile` by the release
workflow. Each member has its own `pyproject.toml` and its own `tests/`. The
repository is a `uv` workspace. It uses Python 3.13, `ruff`, and `pytest`.

## Develop

```
make sync    # install the workspace with uv
make lint    # ruff check + format --check, and the repository checks
make fmt     # ruff format + check --fix
make test    # pytest for the root and each member
```

## Enhancements

The wiki is a folder of Markdown files, so any tool that reads such a folder
can be its frontend. Otter Wiki ships as one choice: a browser editor with
search and page history. `enhancements.yaml` turns it on. See
[docs/enhancements.md](docs/enhancements.md).

## Contribute

[CONTRIBUTING.md](CONTRIBUTING.md) explains the fork and upstream setup and
the checks to run. [CLAUDE.md](CLAUDE.md) holds the conventions for people and
agents who change the code.

The documentation standard is Simplified Technical English (ASD-STE100): one
idea in each sentence, the active voice, the short common word, and no
marketing adjective. The rules and a linter are in
`.claude/skills/ste-writing/`. Score a page before you send it:

```
python3 .claude/skills/ste-writing/scripts/ste-lint.py docs/quickstart.md
```

## License

Joshua is free software under the GNU Affero General Public License, version 3
or later. See [LICENSE](LICENSE). You may run, change, and share it. If you
change it and let other people use it over a network, you must offer them the
source of your version.
