# Quickstart

This page takes you from nothing to a conversation with Joshua in a terminal.
It takes about fifteen minutes.

After the last step, ask Joshua what to do next. Joshua holds its own
documentation and can search it. It can tell you how to connect Telegram, how to
add a person, and how it remembers.

## What you need

- Docker, with the Compose plugin.
- A Claude subscription, for the agent.
- Network access to `huggingface.co` on the first start. Core downloads its
  embedding model one time. The model is about 65 MB.

You do not need Python. Every command below runs in Docker.

You do not need a Telegram bot. The terminal is a channel of its own.

## 1. Get the code

```
git clone https://github.com/jakehigg/joshua-ai.git
cd joshua-ai
```

## 2. Make the secrets file

```
make init-env
```

This command copies `.env.example` to `.env`. It writes a database password,
one token for each container, the key that signs a sign-in to the viewer, and
the newest release of Joshua. Keep this file. Do not commit it.

Your installation stays on that release until you change `JOSHUA_VERSION` in
`.env`. A later `git pull` does not move it.
[operations.md](operations.md#update-joshua) explains an update.

One key the command does not write is `JOSHUA_SETTINGS_KEY`, which encrypts
the secret settings the owner saves under Admin → Instance. Make it yourself:

```
openssl rand -base64 32
```

Put the value in `.env`, on a line of its own:

```
JOSHUA_SETTINGS_KEY=<the value openssl printed>
```

Keep the same value for the life of the instance: a key that changes makes
every stored secret unreadable. Every step of this page works without it, and
a write or a read of a secret setting then fails with an error that names the
variable. [settings.md](settings.md) has the details.

## 3. Add your Claude token

On a machine that has the `claude` command and your subscription, run:

```
claude setup-token
```

Copy the token. Open `.env` and put it on the `CLAUDE_CODE_OAUTH_TOKEN` line:

```
CLAUDE_CODE_OAUTH_TOKEN=sk-ant-...
```

If you want to try the stack with no token, put `AGENT_BACKEND=stub` in `.env`
instead. Joshua then answers with fixed text. Everything else works.

## 4. Describe yourself

```
cp joshua.example.yaml joshua.yaml
```

Open `joshua.yaml`. Set the name, the timezone, and the people. One person is
enough:

```yaml
name: Home
timezone: America/New_York
people:
  - id: sam
    name: Sam
    role: owner
```

`id` is the name you use when you talk to Joshua. Use lower-case letters,
numbers, and hyphens only. `role` is `owner`, `member`, or `guest`. A member
writes the wiki and can add people. A guest reads the wiki and cannot write
it. Give one person `role: owner`: the owner writes everything a member
writes, manages the roster in the viewer, where they add a person, change a
role, set a sign-in secret, and remove a person, and manages the scheduled
tasks of everyone. `make validate` warns when no one is the owner, the file is
still valid, and the instance keeps working with members only.

Delete the `groups` block of the example. It names the handles of the example
people, which are not yours, and a group that stays keeps them on your
roster. Add your own group later, when a group chat writes to Joshua;
[channels.md](channels.md#group-chats) has the form.

Leave the `channels` section as it is. A channel with no credential is off.
Telegram and iMessage stay off until you add their tokens.

Check the file:

```
make validate
```

The command prints `ok: /etc/joshua/joshua.yaml`, which is where the
containers mount your file, and the number of people it found. The first run
pulls the core image, so it takes a few minutes. `make up` in the next step
uses the same image. If you skip this step, `make up` runs the same check and
stops on the same error.

## 5. Start Joshua

```
make up
```

Compose starts four containers: `postgres`, `gateway`, `core`, and `channels`.
The images come from the GitHub container registry, so nothing is built. The
first start takes a few minutes, because it pulls the images and downloads the
embedding model.

Make sure that everything runs:

```
make ps
curl localhost:8080/healthz
```

`curl` prints `{"ok": true}` when Joshua is ready.

## 6. Talk to Joshua

```
make chat AS=sam
```

Use your own `id` from `joshua.yaml`. Type a message and press Enter. Type
`/exit` to stop.

To send one message and stop:

```
make chat AS=sam MSG="hello"
```

The terminal is a real channel. Your message passes the same checks that a
Telegram message passes. Joshua refuses an id that is not in `joshua.yaml`.

When Joshua sent you something while you were away, for example a reminder, the
session shows it first. Each line starts with `[joshua earlier, <time>]`.

## 7. Add the other people

Joshua answers only the people it knows. Anyone else is turned away in silence.

You do not need to edit a file. Ask the person to message your bot once, then
tell Joshua:

```
Mia just messaged you. Add her as a member.
```

Joshua names the handle it turned away and asks you to confirm. After that, her
next message reaches Joshua, and nothing restarts.

`member` sees everything and can add people. `guest` sees less. See
[channels.md](channels.md#adding-someone-from-chat).

The owner also keeps the people in the viewer, under Admin → Users. The next
step turns the viewer on.

## 8. Open the viewer

The viewer is the web app of Joshua: the wiki, the journal, your profile,
your attachments, your documents, and a chat with Joshua. It is off until you
turn it on, and it listens on the loopback address only.

Open `joshua.yaml`, find the `viewer` section, and set two lines:

```yaml
viewer:
  enabled: true
  auth:
    method: pin
```

`pin` asks each person for a PIN. `password` asks for an id and a password.
[auth.md](auth.md) explains each method.

Start it:

```
make validate
make up
```

`make up` starts the viewer because `viewer.enabled` is `true`. The containers
that did not change keep running.

That first `make up` is the only one that reads the new `viewer` section. The
viewer reads `joshua.yaml` at start, so a later change there — another
`auth.method`, or `viewer.anonymous` — takes effect after:

```
make validate
docker compose restart viewer
```

Nobody can sign in until they have a secret. Give yourself the first one:

```
docker compose exec core python -m joshua_core people auth-reset \
  --id sam --secret '<your PIN>'
```

Open <http://127.0.0.1:8082/>, choose your name, and type your PIN. As the
owner, you have Admin → Users, under Profile at the bottom of the navigation.
There you add a person, set their secret, change a role, and take a person
off the roster.

## 9. Give Joshua a new capability

Joshua starts with your notes, your files, and the open web. It can search
for a recipe or an opening time, and read a link you send it, because
`joshua.example.yaml` turns on `internet.fetch`. Read the block list in that
section before you start: it names the networks Joshua must never read a page
from, and you can add your own. [config.md](config.md#internet) explains it.

An MCP server adds more: the
weather, your house, your issue tracker. Name a package under `mcp:` in
`joshua.yaml`, and the gateway installs it at the next start. You do not build
an image.

```yaml
mcp:
  weather:                        # no account and no key
    type: stdio
    package: npm:@dangahagan/weather-mcp@1.6.1
    env:
      ENABLED_TOOLS: standard
    allow: all
```

Then run `make validate` and `docker compose restart gateway`. The first start
is slow, because the gateway installs the package. Ask Joshua for the weather
to see that it works.

You choose the servers. Joshua cannot add one.
[mcp-servers.md](mcp-servers.md) has the steps, and a tested entry for Home
Assistant.

## 10. Ask Joshua what to do next

Joshua holds its own documentation and can search it. Ask it:

```
make chat AS=sam
you> how do I connect Telegram?
you> how do I add another person?
you> how do I add a tool?
you> where do you keep my notes?
you> how do you decide what to remember?
you> how do I update you?
```

An answer to a question like these needs a real model token, the one you put
on `CLAUDE_CODE_OAUTH_TOKEN` in step 3. With `AGENT_BACKEND=stub` Joshua
answers with fixed text and reads no page, so this step tells you nothing.
Put the token in `.env`, take the `AGENT_BACKEND=stub` line out again, and
run `docker compose restart core`.

This is the fastest way to learn the rest. Joshua reads the same pages that you
find under `docs/`:

- [channels.md](channels.md): Telegram, iMessage, the terminal, voice, and webhooks.
- [config.md](config.md): every setting in `joshua.yaml`, and how to add a
  person or a tool.
- [mcp-servers.md](mcp-servers.md): how to add a tool, and a tested entry for
  the weather and for Home Assistant.
- [memory.md](memory.md): notes, journal, profiles, and retrieval.
- [assignments.md](assignments.md): long jobs that Joshua runs in the
  background, and what to say to Joshua for each step.
- [documents.md](documents.md): plans, reports, and artifacts that Joshua
  makes for you, and how you comment on them.
- [auth.md](auth.md): how you sign in to the viewer, what the owner does, and
  what to set up for it.
- [operations.md](operations.md): logs, health, updates, backup, and the
  viewer, which is the web app for your notes.
- [architecture.md](architecture.md) and [security.md](security.md): how the
  three containers divide the work, and what the agent cannot do.

## Day-to-day commands

```
make chat AS=<id>   talk to Joshua
make logs           follow the logs
make ps             show the container state
make down           stop, and keep the data
make nuke           stop, and delete the data (it asks first)
```

`make down` keeps your database and your files. `make nuke` deletes them.

To read your notes in a browser instead of the terminal, use the viewer
(step 8). A member can edit a page or write a new one.
[operations.md](operations.md#the-viewer) has the rest.

## If something is wrong

| What you see | What to do |
|---|---|
| `make up` stops on a config error | The error names the line. Fix `joshua.yaml`, then run `make validate`. |
| `Joshua does not know "<id>"` | The id is not in `joshua.yaml`. Add the person, then run `docker compose restart core`. |
| `channels refused the message (rate_limited)` | Wait one minute. The limit is `channels.limits.per_handle_per_minute`. |
| A container restarts again and again | `make logs` prints the reason on the first line. |
| Joshua does not have a tool you added | Run `docker compose logs gateway`. [mcp-servers.md](mcp-servers.md#if-a-server-does-not-start) has a table of causes. |
| An answer is wrong or out of date | Read what Joshua found: `set -a; . ./.env; set +a; curl -s -H "Authorization: Bearer $JOSHUA_TOKEN_LAPTOP" 127.0.0.1:8081/admin/kb/events`. The first part reads the token out of `.env`; without it the request has no token and core answers `401`. |

## Where your data lives

Everything Joshua writes is Markdown on one volume:

```
/data/wiki/                       the wiki: reference pages for everyone
/data/wiki/journal/               Joshua's journal: what happened, one folder per day
/data/wiki/people/<id>.md         Joshua's profile of you
/data/wiki/joshua-docs/           Joshua's own documentation
/data/people/<id>/attachments/    the files you sent Joshua
/data/shared/attachments/         the files a group chat sent Joshua
```

Read them with `docker compose exec core ls /data/wiki`.
[data-layout.md](data-layout.md) describes the whole tree.
