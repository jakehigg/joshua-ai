# Changelog

Each entry names what changed for the person who runs Joshua. The releases,
with the images and the packaged chart, are at
<https://github.com/jakehigg/joshua-ai/releases>.

## Unreleased

- **The new workspace form is a full page.** The form stood in a dialog over
  the chat, and the dialog scrolled inside itself. The template list put each
  radio button in the middle of the dialog and broke its name over two lines,
  and the line that says what a template is for did not show at all. A tick on
  a server moved the place of the form, because the box took the focus and the
  dialog brought the box that has the focus into the middle. "+ New workspace"
  now opens the page `/chat/new`, which has the app bar and the crumbs of every
  page of the viewer, with Cancel and Create in a footer that stays in sight.
  Each template is one row, the name with the line under it, and the picked row
  carries a highlight. The servers are a compact grid of boxes, each box on one
  line with its name. A tick moves nothing. Cancel goes back to the page you
  came from. The fields, the access rules and the create are what they were.
  See [workspaces.md](workspaces.md#the-viewer).
- **A workspace template holds the whole setup of a new workspace.** Each new
  workspace was set by hand: tick the servers, pick the agent, add each
  repository, write the first notes. One setting,
  `workspaces.default_servers`, gave one server list to everybody, and no
  setup existed for one kind of work. The owner now writes a template under
  Admin → Templates: a name, a line that says what it is for, the agent, the
  servers, the repositories, the start notes, the notify setting, and a default
  title. A person picks it on the new workspace page, under "Start from a
  template", and the page fills each field in; they change any of them before
  they create the workspace. A repository and the notes may hold `{person}`,
  which becomes the id of the person who makes the workspace, so
  `gitlab.example.net/{person}/games` is that person's own repository. A person
  sees a template only when they may use every server of it, and the server
  checks that again at the create: a server they may not use refuses the whole
  workspace and names it, rather than make a workspace with fewer servers. The
  workspace keeps a copy of the setup and the name of its template, and says
  "Made from &lt;template&gt;" under the title, so a change or a delete of the
  template leaves it as it is. The update adds the table
  `workspace_templates` and a `template` column on `workspaces`, and drops
  nothing. See [workspaces.md](workspaces.md#templates).
- **An artifact loads media from the origins you trust.** An HTML artifact in
  the viewer could load no file from another site: an image, a sound, a video
  and a font were all blocked, so every picture had to be in the file itself.
  Name the sites you trust in `viewer.artifact_trusted_origins`, a list of
  `https` origins such as `https://files.example.net`, and an artifact shows
  an `<img>`, plays an `<audio>` or a `<video>`, loads a font, and fetches
  data from them. An origin is a scheme, a host and an optional port: a path,
  a wildcard and `http://` are refused when the config loads. A trusted origin
  serves files and never code — it reaches neither `script-src` nor
  `frame-src`, and the sandbox of the frame does not change — and the rest of
  the viewer still loads from the viewer alone. The key is empty by default,
  and then an artifact reaches no network, as before. See
  [documents.md](documents.md#media-from-an-origin-you-trust).
- **A message you write when no turn runs goes at once.** In the chat a
  message sometimes stood as "Waiting to go as the next turn", with Remove,
  and never went. The screen holds a message while a turn of the thread runs,
  and it read work that is no turn of that thread as one: a turn Joshua had
  started on his own for a background event, a side job of his, and the
  running charm of a long job of a workspace, which says "still working" until
  the job ends. Nothing was then left to end and start the message. Core now
  decides: a message that arrives for a thread with no turn running starts its
  turn at once, whatever the screen believed, so your words never wait for a
  turn that will not come. The charm of a long job holds no message either.
- **Joshua runs on `claude-agent-sdk` 0.2.205.** The `core` and the
  `assignments` images build with the newest agent SDK, and it starts the
  Claude Code 2.1.358 it brings with it. The options of a session, the tool
  lists, the hooks and the MCP servers are the same as before. The token
  counts and the limit windows read the same too, so nothing you do with
  Joshua changes.
- **A tool result that is too big is kept, and Joshua reads the part it
  needs.** A result over 20000 characters went to a file of the runtime that
  Joshua has no tool for, so the content was lost and Joshua asked for a shell
  it does not have. Each conversation, each workspace thread and each chat
  thread, now has a scratch space of its own on the data volume. The gateway
  saves the whole result there as `tool-results/<server>-<tool>-<n>.txt`, a
  result a server sends as a file included, such as the file of a repository
  from github. The reply then holds the note that names the file and the first
  20000 characters of the text, which keeps it inside what the runtime of a
  session carries. Joshua reads a window of the file with `scratch_read`,
  finds a line in it with `scratch_search`, lists the space with
  `scratch_list`, and keeps a note of its own with `scratch_write`. A
  subagent of the conversation reads the same space, so a big read can go to a
  session of its own. One conversation never reads the space of another, no
  tool runs a file and no tool sends one to the wiki, the journal, memory or
  the network, and a file is deleted seven days after it was written. The
  caps — 50 MB for one file, 500 MB and 1000 files for one space, 16 KB for one
  answer — are yours in `scratch:`. See [scratch.md](scratch.md).
- **No scroll bar stands where nothing scrolls.** A desktop that always shows
  its scroll bars showed four grey tracks on a workspace page: the navigation
  at the left, the conversation, the items at the right, and the empty message
  box. The message box grows with your text, and it shows a scroll bar only
  past five lines, where it stops growing. Every other box shows a thin bar
  only when its content is taller than the box, and the bar shows its thumb
  while the pointer is over the box or the focus is in it. Each box still
  scrolls with the wheel, the trackpad and the keyboard, and a phone is
  unchanged.
- **The lock holds newer `filelock`, `certifi` and `urllib3`.** The images
  build with `filelock` 4.7.0, `certifi` 2026.11.20 and `urllib3` 2.8.1. Each
  of the three reaches Joshua through another package, so nothing you do with
  Joshua changes.
- **"Your last message didn't finish sending" only names a message that was
  not sent.** The chat kept the banner, with Retry and Discard, under the
  finished reply of a message that did reach Joshua, and Retry would have sent
  those words a second time. The browser keeps the words of a send until it
  sees that Joshua has the turn, and a stream that ends before that frame —
  a phone that sleeps, a proxy that drops the connection — left the words
  behind although core ran the turn to its end. The chat now reads the thread
  first: words that stand as your newest message, that wait in the queue of
  the thread, or that the turn in flight is running are a send that arrived,
  so their words go and no banner shows. A send that really did not arrive
  still offers Retry and Discard, and Retry sends it once. A turn whose reply
  is stored also never gives the words of the person back to the thread as a
  message that was not sent: once the reply is there, a step after it never
  fails the turn.
- **Joshua no longer watches the usage limits of a project run.** Joshua
  scheduled a usage guard for a running project about every 45 minutes, called
  `check_limits`, and paused the run itself. Those turns burned millions of
  tokens over a couple of days. A project run now guards its own limits: a
  window at its ceiling pauses the run, the task that runs goes on, no next
  task starts, and the run goes active again by itself after the window resets
  and drops under its resume level. The prompt page of the developer skill
  says so. Joshua schedules no limits check and no usage guard for a run,
  resumes no run that paused for its limits, and answers a pause line or a
  resume line with one short line to you. A pause that you asked for still
  waits for you. `check_limits` stays for your own question about the
  subscription. A limits stop of an assignment is unchanged and still needs
  the scheduled "continue". See
  [developer.md](developer.md#the-limits-of-a-project-run).
- **You choose whether Joshua edits a document while you comment.** Two
  minutes after each comment, the comments of a document went to Joshua, so
  Joshua wrote the document while you were still commenting. The head of a
  document page now has the checkbox `Joshua edits live`. It is on, and on is
  what Joshua does today. Turn it off to write every comment first: the timer
  sends nothing of yours on that document, your comments stay open and
  unsent, the page says how many are unsent, and the button reads
  `Send my comments to Joshua`. One click sends every unsent comment of yours
  as one event. Turn the box on again and the comments that no event holds go
  two minutes later. The box is yours on that one document: another person on
  the same document keeps their own. The state of the turn reads as it does
  now: `It is Joshua's turn`, `Joshua is reading`, `Joshua is done`. The page
  of a run of an assignment has the same two controls, for the comments on its
  plan and its report. The gateway keeps each box of a document in
  `documents/.viewer/live.json`, and the assignments container keeps each box
  of a run in the new table `assignments.comment_live`, which it makes at
  start. See [documents.md](documents.md#joshua-edits-live) and
  [assignments.md](assignments.md#comments-on-a-plan-or-a-report).
- **A comment stays on the line you picked.** A comment held the number of its
  line, so a write of Joshua that added or removed lines above it left it on
  another line, with a `line changed` mark. A comment now holds the text of
  its line. Each write of a document, with `write_document` or
  `edit_document`, moves every open comment onto the line that holds its text,
  in the commit of the write. A comment is stale only when no line holds its
  text any more. A resolved comment does not move. The same applies to the
  comments on a definition, a plan, or a report of an assignment, in the
  transaction of the write. You can also comment while Joshua writes: the
  viewer puts your comment on the line of the text you read, even when that
  line has another number now. When no line holds that text any more, the
  viewer refuses the comment, the page reads the document again, and your text
  stays in the box. The box of an open comment stays open with its text while
  the page reads the document again. See
  [documents.md](documents.md#comments) and
  [assignments.md](assignments.md#comments-on-a-definition).
- **The viewer copies the source of a document or an artifact.** The page of a
  document now has a "Copy source" button. It copies the whole file, the
  frontmatter included. The button of a Markdown document is in the head,
  beside the title. The button of an HTML artifact is in the bar of its frame,
  beside the ⓘ. That frame runs in a sandbox and has no clipboard of its own,
  so the button belongs to the page around it. The button says "Copied" for two
  seconds after a copy. A browser with no clipboard API shows the source in a
  text area, selected. A page with no TLS has no clipboard API, so a person
  there copies the source with the keyboard.
- **Joshua resolves a batch of comments in one call.** A turn that applied six
  comments made six tool calls, and each call read the whole context again.
  `resolve_document_comments(path, resolutions)` now resolves every comment of
  a document in one call and one commit, with one `{id, resolution}` for each,
  and the commit names how many it closed, such as
  `resolve_document_comments: alex/party.md (3)`. The call is all or nothing:
  an id that the document does not hold, and a comment that is resolved
  already, refuse the whole call, name each bad id, and change no file. The
  answer has the ids it resolved and how many comments are still open. A
  resolved comment is marked read, so the document page says whose turn it is.
  The assignments manager has the same batch tool for the comments on a
  definition, a plan, or a report: `resolve_comments(resolutions)`, with one
  `{comment_id, resolution, applied}` for each comment, in one transaction.
  `resolve_document_comment` and `resolve_comment` stay, each for one comment.
  See [documents.md](documents.md#the-tools-of-joshua) and
  [assignments.md](assignments.md#the-tools).
- **Every queued message of a chat runs with the tab closed.** A person who
  wrote several messages while a turn ran, and then left the page, found the
  last one waiting: it went as soon as the tab opened again, hours later,
  because the page itself sent each waiting message after the turn before it
  ended. Core now drains the hold of a thread: the end of each turn takes the
  oldest message that waits on that thread and runs it as the next turn, with
  the files of the message and as the person who wrote it. One turn of a
  thread runs at a time, the order of the queue holds, and a shared workspace
  keeps that order across its people. The start of core drains every hold that
  was waiting when core stopped. The chat screen sends no waiting message of
  its own, so a tab that comes back sends nothing twice and reads the replies
  of the queue from the thread. See
  [contracts.md](contracts.md#the-hold-of-a-chat-thread).
- **A click on a document in a chat shows its body.** The panel opened some
  documents as a card: the kind, a title, and the path as plain text, with no
  body. The kind of the item decided that, so an item of kind `plan` showed as
  a card, and only a `document` or an `artifact` opened. The chat now opens a
  document by its path alone, from each of the three ways a chat names one: an
  item of the workspace, a document link in the text of a reply, and the
  `artifact` block of a reply. The kind of the document, the block, and the
  words of the reply change nothing. The panel reads the document from the
  viewer, and shows the body and the stored title. A read that fails gives the
  reason and a Retry button in place of the document, so the panel never
  stands with a header and nothing under it. The path in the bar of the panel
  is the link to the page of the document. See
  [workspaces.md](workspaces.md#the-viewer).
- **A developer task reads a wiki page or a document of its person.** The
  default of `gateway.person_header_callers` now holds `developer` beside
  `core` and `assignments`, so the manager of the developer addon reaches the
  gateway MCP routes with its own token and `X-Joshua-Person` set to the person
  who owns the task. The manager serves one reference of the task to its worker
  with `GET /worker/reference?uri=<uri>`: a `wiki:` page it reads with
  `read_file`, a `document:` it reads with `read_document`, and no page of the
  open web, because the route has no scheme for one. The policy of that person
  still decides what the read returns, and a reference the task does not name
  is a `404`. An instance that trusts only `core` and `assignments` writes the
  list in `joshua.yaml`. See
  [contracts.md](contracts.md#developer).
- **A workspace chat stops showing a job that is over.** The working charm and
  the line that named a long job could stay on a workspace for days after the
  job ended. The `ref` of the job is now the key of its row: a start and an end
  that name the same `ref` act on one row, whatever kind either of them gives,
  so the end of a job always finds the row its start wrote. Core also closes
  the row itself when the job it names reports into the thread, however the
  event was addressed, so the end of a project run, of a single developer task,
  of an assignment, and of a subagent each take the charm off, and Joshua is no
  longer the only one who can. Behind all of that, a sweep ends a job that has
  been open for twelve hours: core runs it at its start and every fifteen
  minutes after that, so one lost end holds a charm for hours and not for days,
  and a deployment that holds rows from jobs that are long over loses those
  charms on its next start. An open chat screen sees the charm go over the
  socket it already has. See
  [workspaces.md](workspaces.md#the-running-charm).
- **A scheduled task fires while another one runs.** The scheduler runs each
  firing in its own task, so one slow turn no longer stops the loop. Before
  this, a turn that waited for the lock of its conversation, or ran to the
  inference time limit, held the whole loop: no tick claimed a due task, and
  every other task stayed active with its next run in the past and no run. A
  one-time task whose time has passed now fires on the next wake, once, on a
  workspace thread and on a chat channel alike. Every wake logs
  `scheduler wake` with the number of tasks it found due and the id of each one
  it fires, so a missing line says the loop itself stopped. See
  [operations.md](operations.md#the-scheduler-and-the-nightly-reflection).
- **Joshua changes a part of a wiki page.** `edit_file` replaces one match of
  a string, every match with `replace_all`, or a range of lines, so a one word
  change to a long page costs one short call instead of the whole page. It is
  `edit_document` with the rules of the files server: the same arguments, the
  same refusals, and the same messages. It reaches every line of the file, the
  frontmatter included, and a line number counts the whole file, as the header
  of `read_file` numbers it, so a line number of a read is the line number an
  edit takes. A match that is not unique is refused with the line of each
  match, and a match that is not found is refused with the closest line, so
  Joshua can correct the call without reading the page again. A refused edit
  writes nothing: the page keeps a frontmatter block that parses, a page that
  the frontmatter makes a plan or a draft is still a document, and
  `wiki/journal/`, `wiki/people/`, and `wiki/joshua-docs/` refuse an edit as
  they refuse a move. Each edit is one commit in the wiki repository, and its
  message says what it changed. `write_file` still writes a new page and
  rewrites one whole. See [config.md](config.md#the-files-mcp).
- **Joshua changes a part of a document.** `edit_document` replaces one match
  of a string, every match with `replace_all`, or a range of lines, so a one
  word change to a long plan costs one short call instead of the whole body.
  It reaches every line of the file, the frontmatter included, so the same
  call changes the title and a line of the body, and a field that is new
  tomorrow needs no new argument. A match that is not unique is refused with
  the line of each match, and a match that is not found is refused with the
  closest line, so Joshua can correct the call without reading the document
  again. A refused edit writes nothing, and names the reason and the line:
  the frontmatter stays a well formed block, the status is one of the four,
  `scripts: true` is on an HTML document only, and `author`, `created`, and
  `updated` stay the server's. `read_document` gives the whole file with a
  line number on each line, and the plain body with `plain: true`, so a line
  number of a read is the line number an edit takes. Each edit is one
  version, and its message says what it changed. `write_document` still makes
  a new document and replaces one whole, and a call with no `body` changes
  the title, the status, the tags, or the summary of a document that exists
  and keeps the body as it is.
  See [documents.md](documents.md#the-tools-of-joshua).
- **An HTML artifact answers a click.** `write_document` takes `scripts`, so
  Joshua marks an artifact whose inline script must run: a mockup that
  switches screen, a small calculator. The viewer already ran the script of a
  document with `scripts: true`, but no tool could set the field, so no
  artifact had it. The sandbox and the content policy of the frame do not
  change: the script is inline and from the file, the frame has an opaque
  origin, and the artifact reaches no network, opens no window, submits no
  form, and navigates no page above it. `scripts: true` is refused on a
  document that is not HTML, and an artifact that holds text from an outside
  source gets no scripts. The ⓘ over the frame now says whether the artifact
  runs code in the artifact panel of the chat as well as on the page of the
  document. See [documents.md](documents.md#an-artifact-that-answers-a-click).
- **A subagent session is on the record.** A side job ended with its short
  report and nothing else, so whatever it read, called and decided was gone
  with the session. Each session now writes itself into the transcript of the
  thread that sent it — the brief, each text with its tool calls, each tool
  result, and why the session stopped — so a person can ask afterwards what it
  actually did.
  The arguments of a tool call are masked, so a credential reaches no row.
  Only the agent of that conversation reads the record, with the `history`
  tools and the scope `sessions`; the thread a person scrolls, the unread
  counts and the daily reflection all leave the rows out, so nothing a person
  reads changes. A row keeps the retention of the transcript, and the text of
  a tool result is dropped after seven days with the row and the name of the
  tool kept. See [subagent.md](subagent.md#the-record-of-a-session).
- **Joshua reads a long attachment or a long PDF part by part.** `read_file`
  gives the stored text of an attachment and the extracted text of a PDF one
  window of lines at a time, as it already did for a page of the wiki: the
  header names the lines, the length of the text, and the `offset` of the next
  window, and `limit: 0` still gives the whole text. Such a read skipped the
  window before, so a PDF of a hundred thousand characters came back whole,
  which is more than one tool result holds: the read was lost and the question
  went unanswered. The
  description of the file, the note that the text is the first part only, and
  the page count of a PDF stay at the top of the result.
  See [config.md](config.md#the-files-mcp).
- The viewer runs on react-router 7. Every screen, link, breadcrumb and left
  nav entry reads and behaves as it did: version 7 makes the behavior the app
  already asked for the default, so the app no longer turns it on itself. The
  one package `react-router` replaces `react-router-dom`.

## 0.5.0 - 2026-12-04

A workspace runs an agent, and the agents are pages of the wiki, so a member
writes one in the viewer and the next session runs it. A workspace also names
the repositories of its work, and a coding task that names a retired one is
refused. A turn carries much less repeated text, and a heavy read goes to a
subagent, so a workspace session lasts about sixty turns before it starts
over. Joshua hands a side job to a subagent from any chat. An assignment
session reaches no git host, reads the open web through the internet agent
alone, and runs Python in the code execution container. A comment on a
document reaches Joshua by itself, a scheduled task belongs to the person who
made it and not to the channel, and a search of your history covers every
place you talk to Joshua. The viewer opens at the chat, draws itself before
the first answer, and shows a new message with no reload.

### Upgrading from 0.4.3

Your `joshua.yaml` from 0.4.3 loads as it is. Then:

1. Take a database backup first. `make backup` writes one. At start core adds
   the tables `workspace_jobs` and `held_message`, the columns
   `workspaces.agent`, `workspaces.archived_at`, `tasks.owner_id` and
   `tasks.delivery_channel_id`, and the `role` and the `state` of a workspace
   item. It fills them from what you have: a workspace that held the writing
   style `ste` or `coach` runs the agent of that name and one that held `none`
   runs no agent, a closed workspace is archived at the time of its last edit,
   and a scheduled task takes the person and the channel of the conversation
   that made it. The first start also copies the notes of each workspace into
   its document, at `documents/<owner or shared>/ws-<slug>-notes.md`. The
   column `workspaces.style` is dropped after the agent move; nothing else is.
2. On a compose host, take the new `docker-compose.yml` and run `make up`.
   With the `assignments` profile on, it adds the `assignments-git-proxy`
   service, the one container with a route to the git hosts, and the session
   container keeps none. A clone of an assignment goes through the proxy, so a
   compose file of 0.4.3 leaves every clone without a route. On Kubernetes the
   chart renders the same container as the `joshua-git-proxy` pod. See
   [assignments.md](assignments.md).
3. For an assignment that needs the open web, add an `internet` entry of
   `kind: builtin` under `mcp:` and name `internet` in the `tools` of the
   spec. For `run_python` in an assignment, give the person the
   `code-execution` entry as well, as
   [code-execution.md](code-execution.md) says.

- **A workspace names the repositories of its work, and a coding task is
  checked against that map.** A workspace holds a `repo` item for each
  repository: the address, the role it plays ("core", "cluster config"), and
  whether it is `live` or `retired`. The block lists them under "The
  repositories of this work", so every turn knows which repository is which.
  Before a `develop` or a `rework` call of a workspace leaves the gateway, the
  repository it names is compared with the map: a repository the map marks
  retired is refused, and the reason names it; a repository the map does not
  name runs, with one warning line in the reply; a live one runs clean. The
  check sits in the gateway, so it holds for any version of the developer
  addon. `workspaces.repo_check: false` turns it off. See
  [workspaces.md](workspaces.md#the-repository-check).

- **A turn carries much less repeated text, so a workspace session lasts
  longer before the context cap.** Each turn's added text stays in the
  session until it ends, and a busy workspace turn added about 8,000 tokens
  even when Joshua called no tool. Three changes cut that:
  - The workspace block goes out whole on the first turn of a session. A
    later turn gets only the parts that changed (one section of the notes,
    the items, the comments, a section such as "Next steps"), or one line
    when nothing changed. `workspaces.block_delta: false` keeps the old
    behavior. See [workspaces.md](workspaces.md#the-block-goes-out-once-per-session).
  - A workspace turn gets no RAG note (`memory.inject.workspaces`), and a
    scheduled task or an event gets only the snapshot lines
    (`memory.inject.unattended`, default `snapshots`).
  - A session gets the body of a taught skill once, then one line that names
    the page. A phrase that only appears in a longer turn gets one line
    (`memory.skills.mentioned_body`), and `memory.skills.max_chars` can cut a
    long body. See [memory.md](memory.md#taught-skills).

- **A turn that runs past its time limit says so, and keeps your message.**
  The thread now gets one line that names the reason — "That turn ran past its
  limit of 600 seconds and stopped." — instead of "Sorry, something went wrong
  on my end. Please try again.", which stays for a failure that has no reason
  of its own. In the web chat your words come back under that line as a row
  with "Send again" and "Discard", so a long turn that stopped costs you the
  work of the turn and not the message. The limit is
  `inference.timeout_seconds` (default 600 seconds), and the log line of the
  timeout carries the elapsed seconds, the limit, the conversation, and the
  input tokens the turn had reached. See [config.md](config.md#inference).

- **A snapshot gives each argument the type that the tool declares.** The
  config holds each value under `memory.snapshots[].args` as text, and the
  gateway gave that text to the tool. A tool that checks its input, such as a
  weather tool that needs a number for `latitude`, refused the call, and the
  snapshot failed at each run. Now the gateway reads the tool's `inputSchema`
  and gives each argument its `integer`, `number`, `boolean`, or `null` type,
  in lists and nested objects too. A `string` property and a value that does
  not convert stay text. No config change is necessary. See
  [memory.md](memory.md#the-config-is-the-allowlist).

- **An assignment runs Python in the code execution container.** A long job
  now reaches `run_python` through the gateway, as a chat session and a
  workspace session do: the same container with no network, and one kernel for
  the assignment. So a worker counts, joins, and charts data with pandas
  instead of doing it in its head, and its own shell still installs nothing
  and reaches no host. An assignment gets the servers of the person who
  started it, and that list is a ceiling and never a grant: a job whose
  `tools` names a server the caller does not hold is refused as
  `tool_not_held`, and the refusal names the server. Turn code execution on as
  [code-execution.md](code-execution.md) says, and give the person the
  `code-execution` entry under `mcp:`. See
  [assignments.md](assignments.md#code-execution).

- **The list of the threads holds your open workspaces, and the Profile page
  holds the closed ones.** The rail under Chat no longer carries an archived
  workspace, so the threads you work in are the list, and a person who closes
  a workspace every week keeps a short one. "Archived workspaces" on the
  Profile page names how many you have closed and lists each one with the day
  it was closed and a link to its thread. A closed workspace still opens at
  its own address, where you read the thread and the items and write no new
  turn, and "Unarchive" on the Profile page, or in the header of the
  workspace, opens it again. The schema adds `workspaces.archived_at`, which
  the first start after the update fills from the last edit of each closed
  workspace. See [workspaces.md](workspaces.md#the-viewer).

- **A workspace chat shows that Joshua is still working on a long job.** When
  Joshua starts work that takes a while in a workspace — a developer run, an
  assignment, a reading subagent — the chat says so in one line at the bottom
  of the thread, and the name of the workspace carries the same indicator in
  the rail and the header. The line says what you are waiting on, and it stays
  until the job ends: a reload of the page and a restart of Joshua both keep
  it, and there is no timeout. Several jobs at once are one indicator, never
  several.

  The end of the job takes the line away, and the count of the messages
  Joshua wrote takes its place. A job that failed leaves one line in the
  thread that says that it failed and why, so you never wait on something that
  has already stopped. The schema adds the table `workspace_jobs`, which the
  first start after the update creates. Nothing is dropped. See
  [workspaces.md](workspaces.md#the-running-charm).

- **A scheduled task belongs to you, not to the channel you made it on.** A
  task now carries an owner, the person of the turn that made it, and its own
  delivery channel, where the fired turn goes. So you set a reminder on
  Telegram, list it and cancel it from the viewer, and it still arrives on
  Telegram. `list_tasks` gives your tasks from every channel, and
  `update_task` moves the delivery with `delivery: here` or a channel id such
  as `telegram:12345`.

  You manage your own tasks and nobody else's, whether you are a member or a
  guest. A person with the `owner` role manages the tasks of everyone, and
  that listing names the owner of each task. A task of a thread that no one
  person owns, a group chat or a shared workspace, is managed in that thread
  and by an owner. A task that the voice of a room creates belongs to the
  speaker of that room, `house` by default, so anybody in the room manages it
  and no single human owns it.

  The first start after the update maps each task you already have to a
  person: the person of the conversation that made it, with that
  conversation's channel as the delivery channel. A task of a group thread
  gets no owner, and a task of the house voice stays with `house`. Core logs
  one line at start that counts the tasks no single person owns, so you can
  see them. See
  [operations.md](operations.md#the-scheduler-and-the-nightly-reflection) and
  [security.md](security.md#scheduled-tasks).
- **A search of your history covers your whole history.** `search_history`
  and `read_history` read every conversation you take part in, across the
  viewer, iMessage, Telegram, the voice of a room, and your workspaces, so a
  question you ask in one place finds what you said in another. Each line
  names the place it comes from and the time. `scope` narrows a read: `here`
  is this conversation, and a workspace slug is that workspace.

  A shared place reads itself alone. In a group chat or a shared workspace,
  the read returns the rows of that place only and never reaches your private
  history; in your own chat or a personal workspace, the read reaches your
  one-to-one channels and your personal workspaces, and no shared place. So a
  shared place never leaks a private conversation, and a private place never
  leaks a shared one. See
  [memory.md](memory.md#the-history-of-a-person) and
  [security.md](security.md#a-persons-history-and-a-shared-place).
- **The `owner` role manages the scheduled tasks of everyone.** The role you
  set with `people[].role` in your own `joshua.yaml` already kept the roster
  in the viewer; it now also lists, changes, and cancels any person's
  scheduled task. An instance with no owner keeps working with members only.
  See [auth.md](auth.md#the-owner).

- **A workspace runs an agent, and the agents are pages of the wiki.** An
  agent is `wiki/agents/<slug>.md`: the frontmatter holds a `name`, a
  `description`, a `kind`, and a `tools` list, and the body goes in the
  prompt. A member writes one in the viewer, as they write a skill, and the
  next session of the workspace runs it. The repo ships four: `chat`, the
  base every chat runs; `ste` and `coach`, the two writing styles as they
  were; and `product-manager`, which runs a release workspace with the
  developer, GitHub, tasks, documents, files, history and internet tools, and
  writes in Simplified Technical English. Each one is written once, so your
  edit stays and an agent you delete stays deleted.

  The `kind` names three: `chat` is the base, and every workspace agent is a
  layer on it; `workspace` is the layer a workspace picks; `voice` is the
  house voice on a call, which the library parses and stores, with no call
  routed to it yet.

  **The tools of an agent are a ceiling, never a grant.** `tools` narrows
  what the workspace may call, and it never widens what you may call: the
  per-person access of each MCP server still decides, and a shared workspace
  still reaches only the servers that every person of it may use. An agent
  with no `tools` leaves the servers of the workspace as they are.

  The Agent picker stands where the Style picker was, in the new workspace
  dialog and in the workspace settings, with "No agent" first. A workspace
  that held a style now runs the agent of that name, and one that held
  `none` runs no agent. See
  [workspaces.md](workspaces.md#the-agent).
- **A comment on a document reaches Joshua by itself.** The page of a
  document has one control, `Tell Joshua I am done`, beside the count of the
  comments. It is on while a comment of yours is unsent, and the click sends
  every unsent comment of that document as one event, with no message in
  chat. It then reads the state of the turn — `It is Joshua's turn`,
  `Joshua is reading`, `Joshua is done` — and the page reads itself again
  while the turn is Joshua's, so the resolutions arrive with no reload.
  Joshua applies each change, answers each question as an answer and not as
  an edit, resolves each comment with one line on what it did, and says
  where to look.

  A comment also goes without the control: two minutes after you write one,
  the comments of that document go as one event, so five comments in a row
  are one turn. A comment you delete inside those two minutes sends nothing,
  a click inside them sends once, and a comment is never sent twice. One
  event carries 20 comments and names how many more there are. The event
  goes to the workspace that holds the document as an item, else to your
  normal chat. See [documents.md](documents.md#tell-joshua-i-am-done).
- **A comment takes an edit, and a resolved comment takes a delete.** `Edit`
  on your own open comment opens it with the text you wrote: write it again
  and the comment keeps its place, its line and its id, and says `edited`, so
  Joshua reads the body as it is now. `Delete` now also removes your own
  resolved comment, and the resolution of Joshua goes with it, while the
  versions of the document still hold what happened. A comment of another
  person shows neither control, and the viewer refuses a request for one. The
  comments on a definition, a plan, or a report of an assignment take the same
  two controls. See [documents.md](documents.md#comments).
- **Joshua can hand a side job to a subagent.** A subagent is one
  short-lived session for one errand of a turn: research a product, summarise
  a long page, read a pile of files, write one document or one wiki page. It
  holds the brief Joshua writes and nothing else — no conversation, no
  profile, no memory — and only its report of a few hundred words comes back,
  so the sources and the drafts of the errand stay out of the conversation. A
  document and a wiki page come back as a path, so the text of a long
  deliverable never enters the chat. Joshua can also name a page of
  `wiki/skills/` as the procedure of the job, and a skill the person may not
  use is refused.

  It runs as the person of the turn with the servers of the thread it came
  from, narrowed per call to the one or two the job needs, it sends no message,
  and it cannot start a subagent of its own. For a job of minutes Joshua starts
  it in the background: the chat says what is running, and the result arrives
  as a turn of its own, a timeout included. Two run at a time in one chat and a
  third is refused, each stops at its turn cap, its token cap, or after two
  minutes, and the tokens show on the usage page under `subagent`. The
  `subagent:` section of `joshua.yaml` holds the knobs. See
  [subagent.md](subagent.md).
- **An assignment session reaches no git host.** The git proxy is a container
  of its own, `assignments-git-proxy` in compose and the `joshua-git-proxy`
  pod in the chart: it is the one container with a route to the git hosts, and
  the session container has none. A clone works as before, and the session
  still holds no git token. The two containers share the secret of a session
  through the new table `assignments.git_grant`, which holds a digest and
  never the secret. `docs/assignments.md` and `docs/security.md` have the
  shape.
- **An assignment session can read the open web.** `internet` is a builtin of
  the gateway with one tool, `use_internet`: one question, and an answer with
  its sources. The gateway sends the question to core, which runs the internet
  agent in a context of its own, so the session gets text and never a page
  with an egress beside it. Turn it on with an `internet` entry of
  `kind: builtin` in the `mcp:` section of `joshua.yaml`, and keep the name in
  the `tools` of a spec that needs research. See
  [mcp-servers.md](mcp-servers.md#the-builtin-servers).
- **The web chat shows an attached photo at once, and never a broken image.**
  The composer shows a photo from the bytes the browser already holds, with no
  call to the server, and a PDF or a text file shows a chip with its name and
  its size. The message keeps those bytes on screen until the stored file
  answers and then swaps to it, so the picture never blinks out and a message
  that waits for its photo shows a box of the right size instead of a broken
  image. The viewer serves every image the pipeline stores with its own
  content type, so a BMP renders in the chat instead of arriving as a
  download, and it builds the address of an attachment for each of the three
  paths a stored file can have.
- **The web chat takes a text file.** The composer attaches a `.txt`, `.csv`,
  `.tsv`, `.md`, `.markdown`, or `.json` export beside a photo and a PDF,
  through the paperclip, a paste, or a drop on the composer, and it reads the
  extension as well as the MIME type, because a browser often gives a CSV an
  odd one. Channels reads the text of the file as it always has, keeps the
  name the person gave it, and a file whose text was cut at the extract cap
  tells the agent that it holds the first part only. See
  [channels.md](channels.md#attachments).
- **The web chat shows a new message without a reload.** The chat screen holds
  a socket of its thread, and the viewer pushes each new row down it: in a
  shared workspace the message of the other person appears as they send it, and
  Joshua's answer arrives word by word on every screen of the thread. A socket
  reaches only a thread its reader may read: the person's own chat, their own
  workspace, or a workspace shared with them. A browser that cannot open the
  socket, and one behind a proxy that drops it, reads the chat on a timer as
  before and loses no message. See
  [contracts.md](contracts.md#the-chat-socket).
- **The viewer opens at the chat, and without waiting for Joshua.** `/` is the
  chat of the person who is signed in, in the browser and in the app on a home
  screen, which starts there too; the wiki is in the navigation, at `/wiki/`,
  where it always was, and a person whose instance has no chat for them still
  opens the wiki. The shell is drawn from the address alone: the navigation
  and the page are on the screen before the first JSON answer, each panel
  reads its own data and shows its own placeholder while it waits, and a call
  that fails leaves its error in that one panel. The tree of the wiki is on
  the wiki page now, not on the profile page, and it reads one folder at a
  time as a person opens it instead of the whole wiki at once, so the opening
  of the viewer no longer grows with the wiki. The tree carries an `ETag`, so
  a reload asks and gets 304 with no body, and the page of a folder reads that
  folder alone.
- **A workspace keeps the conclusions of a heavy read, not the sources.** A
  busy workspace thread used to fill its context with tool results — one page
  of a repository, the files of a pull request, a job log, a task that came
  back whole — and started over about every five turns. Three things change
  that. A subagent of a workspace thread may now hold the servers of that
  workspace, so "read these files and these logs and tell me why the build
  fails" runs in a session of its own and comes back in a few hundred words;
  the servers of the workspace are a ceiling on it and never a grant. The
  gateway cuts one tool result of a workspace turn to
  `workspaces.tool_result_max_chars` (20000) characters and says what to do
  instead. And one `read_file` of the files server gives
  `files.read_default_lines` (500) lines, with a header that says how to ask
  for the rest. A thread that sends its reading to a subagent now runs about
  sixty turns before it starts over. Every other chat is unchanged. See
  [workspaces.md](workspaces.md) and [subagent.md](subagent.md).
- **The README and the architecture diagram show the product as it is.** The
  picture names the three containers, the trust boundaries, the database and
  the volume, the optional parts (the viewer, assignments with its git proxy,
  and code execution), and the network rules that hold them apart: code
  execution has no egress, assignments is on the closed network, and the
  internet agent is the one path to the web. The source of the picture is
  `docs/images/architecture.dot`, beside the SVG, so the next change is an
  edit and not a redraw. The README names each optional part with its page,
  has a quickstart for compose and one for the chart, and links every page of
  `docs/`. `docs/architecture.md` carries the same picture.
- **One knob sets the upload limit of the web chat.**
  `channels.limits.max_attachment_bytes` (default 25 MiB) is the limit of the
  composer, of the viewer's chat route, and of the `proxy-body-size` the chart
  renders on the viewer ingress, which gets a small margin for the text and
  the multipart headers. The session tells the page the limit, so the composer
  names the size it refuses, and a larger body is refused by the application
  with a `413` and not by the proxy. An operator who sets the annotation
  themselves keeps their own value. See
  [config.md](config.md#limits).
- **The notes of a workspace are a document.** They live in
  `documents/<owner or shared>/ws-<slug>-notes.md`, the first item of the
  workspace, pinned at the top of the item panel. A click opens them as a
  document, where the `+` of a line leaves a comment; an open comment stands
  in the workspace block, so Joshua answers it on the next turn and resolves
  it when the notes are changed. The edit drawer of the workspace links to the
  document instead of holding a Notes field, and the first start after the
  upgrade copies the notes of each workspace into its document. The `## Rules`
  section is append-only for Joshua: his tools may add a rule, and a call that
  drops or changes one is refused and told to ask the person. The limit stays
  `workspaces.notes_max_chars`. See
  [workspaces.md](workspaces.md#the-notes).
- **An attached photo appears in the chat the moment it can be served.** A
  file is stored, described, and filed before Joshua answers, and the message
  holds a placeholder of the size of a thumbnail while that runs, so no
  message shows a broken image. The chat socket says when the file is ready
  and the placeholder becomes the picture, with no reload; a reload before
  that shows the placeholder again, because the transcript row and the turn in
  flight both carry the state of the file. A PDF and a text file show their
  chip, in the composer and in the message. See
  [channels.md](channels.md#attachments).
- **A message written while a turn runs is never lost.** The hold of a chat
  thread is a table of core's database, with the text, the time and the files
  of each waiting message, so a restart of Joshua keeps every one of them: the
  chat shows them again and the next turn sends them. A held message now waits
  as long as the turn of its thread runs, however long that turn takes, and
  `core.hold_max_age_s` is the age limit of a hold no running turn can take
  any more, one day by default. A message the limit does drop comes back with
  its full text: the chat shows the words as a row with a Send again action,
  and on another channel Joshua sends the text back under the line that says
  it waited too long. See
  [contracts.md](contracts.md#the-hold-of-a-chat-thread).

## 0.4.3 - 2026-11-27

A fix release. A restart of Joshua no longer answers the last iMessage a
second time, a Telegram message is never taken for a message of another chat,
and the log no longer holds the secret of the iMessage webhook.

### Upgrading from 0.4.2

Your `joshua.yaml` and your `.env` from 0.4.2 load as they are. Core adds the
table `turn_message_seen` at start, and drops nothing. Put
`JOSHUA_VERSION=0.4.3` in `.env`, then run `make pull && make up`. On
Kubernetes, install the chart at 0.4.3.

The logs of 0.4.2 and older hold the iMessage webhook secret on each webhook
line. If somebody you do not trust can read those logs, set a new
`IMESSAGE_WEBHOOK_SECRET`, and put the new webhook URL in BlueBubbles.

### Fixes

- **A restart no longer answers a message a second time.** After a restart,
  channels reads the iMessage messages of the last five minutes again, to
  catch one that arrived while it was down. Core forgot at the same restart
  which of them it had answered, so Joshua answered the last message again.
  Core now keeps the id of each message in the new table `turn_message_seen`
  for 15 minutes, so a restart of core keeps it.
- **A Telegram message is never taken for a message of another chat.** The
  key of the duplicate check holds the channel and the chat with the message
  id, because a Telegram message id is unique only in its chat.
- **The log holds no iMessage webhook secret.** The access log of channels
  printed the whole path of the webhook, and the path holds the secret. Every
  log line now shows `/webhook/imessage/[REDACTED]`. Rotate
  `IMESSAGE_WEBHOOK_SECRET` if somebody you do not trust can read your logs.

## 0.4.2 - 2026-11-27

A fix release for the first installation of the viewer. The import of the old
viewer passwords names each id it skips, a refused write of the viewer logs
why, the warning for an open viewer gives a fix that works, and the docs say
how to run a second checkout on one host and what a reverse proxy must send.

### Upgrading from 0.4.1

Your `joshua.yaml` and your `.env` from 0.4.1 load as they are. This release
has no schema change and no config change. Put `JOSHUA_VERSION=0.4.2` in
`.env`, then run `make pull && make up`. On Kubernetes, install the chart at
0.4.2.

Behind nginx, check that the `location` of the viewer sends the `Host` of the
browser (`proxy_set_header Host $host;`). Without it, every write of the
viewer is refused, the sign-in too. See "The viewer" in
[operations.md](operations.md#the-viewer).

### Fixes

- **The import of the old viewer passwords names each id it skips.** The
  import reads only the people that `viewer.users` names, as the old viewer
  did. An id that only `VIEWER_PASSWORDS` or `VIEWER_PW_<ID>` names now gets
  the log line `auth import skipped` with `why: not in viewer.users`, where it
  was skipped with no line before. `make validate`, `.env.example`, and
  `docs/auth.md` now say to keep `viewer.users` until the import has run.
- **A refused write of the viewer logs why.** When the `Origin` of a write
  does not match its `Host`, the viewer logs both values. A reverse proxy that
  sends its own address as `Host` refuses every write, the sign-in too, and
  the page says only "That sign-in did not work.". `docs/operations.md` now
  says that the proxy must send the `Host` of the browser, with the nginx line.
- **The startup warning for `viewer.anonymous: <person>` gives a fix that
  works.** With `viewer.auth.method: anonymous`, it now says to set a method
  that asks for a secret as well, because `viewer.anonymous: false` alone
  leaves a viewer that nobody can read.
- **The docs say how to run a second checkout on one host.** Set
  `COMPOSE_PROJECT_NAME` in its `.env`, or two directories with the same name
  share one database and one `/data`. The ports and the `:dev` images stay
  shared. See "Run a second checkout on the same host" in
  `docs/operations.md`.

## 0.4.1 - 2026-11-27

Joshua can run Python: the new `code-execution` builtin computes in a
container with no network, so a number comes from code and not from a read of
a file. An assignment session has no route to the open web any more, and the
compose stack has a closed network for it. Long work in a workspace survives a
session reset, with notes of 16000 characters, a handoff that names what is
open, and the last three turns carried word for word. The chat screen is one
list of threads with panels you can drag, a message you send while Joshua
works joins the next turn, a half-written message is kept, and a path Joshua
names becomes a link on every text channel. The Instance page says whether a
newer release exists, Joshua writes the text of a pull request of a developer
task, and a long list of first-run, sign-in, and viewer defects is fixed.

### Upgrading from 0.4.0

Your `joshua.yaml` from 0.4.0 loads as it is. Then:

1. Take a database backup first. This release adds the column
   `workspaces.last_activity_at`, and core upgrades the schema at start.
   `make backup` writes one. Nothing is dropped.
2. On a compose host, take the new `docker-compose.yml` and run `make up`. It
   gains a top-level `networks:` block: `default`, which has a route to the
   internet, and `closed`, with `internal: true`, which has none. The
   `assignments` service is on `closed` alone, so a shell in an assignment
   session reaches the other containers and no host on the open web, and
   postgres, gateway, core, channels, and the viewer are on both networks. A
   compose file of 0.4.0 has neither network and leaves the assignments
   container with raw web egress. With a git host on the open web, add
   `- default` to the `networks` list of the `assignments` service and allow
   the addresses of that host alone in a firewall around the host. See
   [assignments.md](assignments.md#what-the-session-can-reach).
3. An instance that turned the code sandbox on renames it to code execution,
   all at the same time as the upgrade: the config section `sandbox:` becomes
   `code_execution:`, the `mcp:` entry `sandbox` becomes `code-execution`, the
   environment variable `SANDBOX_TOKEN` becomes `CODE_EXECUTION_TOKEN`, the
   chart values `sandbox.*` become `codeExecution.*` and `secrets.sandbox`
   becomes `secrets.codeExecution`, and the Secret `joshua-sandbox-secrets`
   becomes `joshua-code-execution-secrets`. An old `sandbox:` section fails
   validation. See [code-execution.md](code-execution.md).

### Code execution

- **Joshua can run Python.** The new `code-execution` builtin runs code in a
  container of its own: the stock Jupyter scipy image, with no network and no
  credential of the instance. Joshua uses it to count, filter, compare, and
  chart data from a file, so a number comes from code and not from a read of
  the file. Each conversation keeps its own kernel, so a table loaded once is
  there for the next question. Code execution is off by default: set
  `code_execution.enabled: true`, add `code-execution` under `mcp:`, and run
  `make up`, or set `codeExecution.enabled` in the chart. Every kernel shares one container, and
  `docs/security.md` records that as a known limitation. `docs/code-execution.md` has
  the steps.

### Chat

- **The item sheet is wider on a desktop.** It takes most of the window
  (80 percent, from 40rem to 100rem) in place of the width of the document
  panel. A drag of its edge is kept apart from the document panel, and may
  take up to 96 percent of the window.
- **An artifact fills the item sheet again.** On a desktop, an HTML document
  in the sheet of a workspace item showed in a narrow column on the left of
  the sheet. It now takes the full width of the sheet.

- **A person reaches only their own chat.** The chat routes of the viewer
  acted for the person named in the address, so any person who had signed in
  could read the main thread of another, send a turn as them, and read or
  write their hold and their draft by changing the name in the address. Each
  route now answers 403 unless the address names the person who signed in.

- **A path Joshua names becomes a link.** When a reply names a document, a
  wiki page, an attachment, or a shared file, the path is a link to the page
  that opens it: a Markdown link in the web chat, a link entity on Telegram,
  and the path with the address under it on iMessage. The rule reads nothing,
  so a path inside a code block, a code span, a link that is already there,
  or a URL is left alone, and a path nobody wrote still gets a link, which
  opens the not-found page. A spoken reply is never touched.
  `workspaces.viewer_url` makes the address absolute, which Telegram and
  iMessage need, and `core.path_links: false` turns the whole filter off.

- **A message you send while Joshua works joins the next turn.** Before, a
  second message started a second turn of its own, which ran after the first
  one and answered the two lines apart. Now anything that arrives while a
  turn of that conversation runs is folded into the next turn, in order, one
  message per line, on iMessage, on Telegram, and on every other channel. So
  an answer and the correction of that answer reach Joshua together.
  `channels.imessage.coalesce_window_s` still merges a burst that arrives
  before a turn starts.
- A message that waits for the running turn is dropped when it has waited
  longer than `core.hold_max_age_s`, 900 seconds by default, and the person
  is told. So a page or an app that was away all night never sends a queued
  message as if it had just been written. `0` turns the limit off. In the web
  chat the hold routes report what the limit dropped, each message once.
- **A message that waits for the running turn can carry a photo or a PDF.**
  In the web chat the paperclip and the paste stay live while Joshua works:
  attach a file, send, and the message waits in the thread with its file
  named on it. The file is stored as a turn's file is, the next turn carries
  it, and a waiting message can still be taken back before it goes.
- **The composer keeps what you did not send.** Half a message typed in the
  web chat is kept for that thread and for you alone, in core and not in the
  page, so it is there when you come back to the workspace, after a reload,
  and on another device. The composer saves a moment after you stop typing
  and puts the caret after the text when it loads it. A send clears the
  draft, as emptying the box does, and a draft untouched for
  `core.draft_max_age_s`, seven days by default, is dropped. In a shared
  workspace each person sees their own draft and nobody else's.
- **The Model select of a workspace lists each model of the instance.** It
  showed "Default" alone on an instance that does not set
  `workspaces.models`. The options route now answers the models of the
  instance: `workspaces.models` when it is set, and the models of
  `assignments.models` with no list. Each one carries the name a person reads
  beside the id the workspace holds, so the picker shows "sonnet", not
  `claude-sonnet-5`. "Default" is still the empty value, and a workspace with
  no model runs on the model of the chat job.
- **The chat screen is one list of threads, with panels you can drag.** The
  chat rail is gone. The threads stand under "Chat" in the sidebar: the normal
  chat, then the workspaces with the newest activity, then "Show all", then
  "New workspace". Each row keeps the shared mark, the work charm, and the
  unread count, and an archived workspace shows after "Show all" with its own
  mark. An item opens over the dimmed workspace: the focus stays inside it,
  Escape and a click outside close it, there is a full-screen toggle and a
  control that opens the item on its own page, and the conversation stays
  behind it, so a close gives back the scroll position of the thread and the
  text in the composer. The Items panel has a filter that matches the title
  and the address, and a section header that folds. The divider beside each
  panel is a drag handle, with the arrow keys and a double-click that resets
  the width, and the width is kept per person, per panel, and per screen size.
  A hardware keyboard sends on Enter, while a touch keyboard keeps the return
  key for a new line. The thread stays at the bottom while an answer streams
  in.

### Workspaces

- **Long work in a workspace stays on track.** A workspace can run for days,
  and its session resets many times. These changes keep the work going over
  those resets:
  - The notes hold 16000 characters (`workspaces.notes_max_chars`), and
    Joshua changes one `## ` section at a time with the new tool
    `update_workspace_notes_section`. `workspace.md` asks for three
    sections: the rules of the person in their words, the repositories and
    environments (and the retired ones), and what Joshua checked that he may
    do. The Notes field of the workspace settings is tall enough to read and
    to edit.
  - The notes stand first in the Items panel, under "Workspace notes". A
    click opens them in the item sheet, as a document opens: a `+` on each
    line sends Joshua a comment on that line, "Ask Joshua" sends a change for
    the whole notes, and "Edit notes" edits the whole text in a field the
    size of the sheet.
  - The handoff names the messages of the person that are not answered, the
    corrections, the repositories and environments, and what Joshua may do.
    Core clears an old handoff before it writes a new one.
  - When the notes say to keep working, an event or a scheduled turn of a
    workspace goes on with the next piece after its report, and a turn that
    used all of its tool calls can start one more turn on its own, up to
    `workspaces.auto_continue_max` (3) in a row.
  - A turn that waited behind a reset starts on the new session, and a failed
    turn whose input was over the cap ends its session too.
- **A workspace that resets keeps the recent conversation word for word.**
  The session of a workspace thread resets at `workspaces.context_cap`, and
  the fresh session now holds the last three turns of the thread whole: each
  message of a person and the reply to it, under their own heading, the newest
  turn last. So a reply such as "do that one" still names a message the
  session can read. A single message past 4000 characters is cut, and the text
  says so. The rows before those turns stay short lines, and the handoff and
  the pointer to `search_history` and `read_history` are unchanged.
  The heading of those turns says that they are answered already and that
  the new message comes after the block, so a fresh session answers the new
  message and not the last one again.
- **The Items panel also holds a wiki page, a promoted document, and a saved
  file.** A page written with `write_file`, the page a document becomes with
  `promote_document`, and a file copied into the wiki with `save_attachment`
  were made in a workspace thread and showed nowhere. Each one is now an item
  of that workspace, with a link that opens it. `docs/workspaces.md` lists
  every way a thing is made in a workspace turn and what records it.
- **A new workspace starts with the servers the owner chose.** The owner sets
  one default set for the instance under Admin → Instance, as "Default servers
  for a new workspace", and the new workspace dialog opens with those servers
  ticked. A tick or an untick in the dialog wins, a server the person may not
  use is never ticked, and a shared workspace keeps the ticks to the servers
  every person of it may use. An empty setting ticks nothing, which is what
  every instance does today, and a workspace that exists already does not
  change.
- **The list of the threads orders by the activity of each thread.** It
  ordered by the last edit of the workspace, so a workspace somebody wrote in
  every day could sit below one that nobody had touched since its last
  settings change. Core now stamps the activity of a thread on every row it
  records there — a message of a person, a reply of Joshua, a line that normal
  chat sent in — and the list of the sidebar orders by that stamp. So a
  message moves its workspace to the top, and it changes nothing else of the
  workspace.

### Assignments

- **A draft no longer holds a workspace in "waiting".** The charm beside the
  name of a workspace said "waiting" for an unstarted draft, which asks the
  person nothing, so nothing could clear it. Waiting is now a question of an
  assignment alone, and a workspace whose only open item is a draft carries no
  charm. A workspace with a job in flight shows the working charm, whatever
  else waits.
- **A draft made in a workspace starts.** `start_assignment(id=...)` refused
  it as `invalid_spec`, because the stamp of the workspace in the stored spec
  is no field of a spec. The start takes the stamp off before the check and
  puts it back after it, so the run reports to the workspace the draft was
  asked for. A start from another workspace moves the run to that one.
- **An assignment session has no route to the open web.** A session holds
  private data — the wiki, the documents of the person, each repository it
  cloned — and it had raw web egress beside it, so a run could fetch a page
  with its shell and read the text in the same place. Research now goes to the
  `internet` server with `use_internet`, and the session prompt says that
  `curl`, `wget`, `git`, and a fetch in Python or in Node have no route. A
  session without that server asks Joshua for the page. The network enforces
  it: with compose the container is on the new `closed` network, which has no
  route off the host, and the chart allows egress to gateway, channels, core,
  the database, DNS, and the address ranges of
  `assignments.networkPolicy.gitHosts.cidrs` alone, now on port 443 and no
  longer on 22. Those ranges belong to the git proxy of the manager, which
  fetches from the git host itself.

  **Upgrading with compose, with a git host on the open web.** The clone goes
  through the proxy in the container, and the `closed` network cannot reach
  that host. Add `- default` to the `networks` list of the `assignments`
  service in `docker-compose.yml`, and allow the addresses of that host alone
  in a firewall around the host. See
  [assignments.md](assignments.md#what-the-session-can-reach).

### Developer tasks

- **A developer job lights the charm of its workspace.** The charm beside the
  name of a workspace read the turn of the thread and the assignments manager,
  so a workspace whose developer job was coding showed nothing. A job that has
  not ended now shows the working charm on the workspace that dispatched it,
  and a job that asked a question shows the waiting charm with the question as
  the line you read on hover or tap. The viewer reads the jobs from the addon
  with `DEVELOPER_URL` and `DEVELOPER_TOKEN`; with either one unset it asks the
  addon nothing and the charm is what its other sources say, and an addon that
  is slow or silent leaves the charm as it is. The chart gives the viewer
  `DEVELOPER_URL` from the new `viewer.developerUrl` value, and
  `DEVELOPER_TOKEN` is a key of `secrets.viewer`, with no other template
  change. See
  [workspaces.md](workspaces.md#the-charm-beside-the-name) and
  [operations.md](operations.md#the-developer-addon-as-a-source-of-the-charm).
- **Joshua writes the text of a pull request by a page of core.** A session
  that holds the `developer` server gets a new skill page,
  `prompts/builtin/skills/developer.md`, as a session with `assignments` or
  `documents` gets theirs, and a guest gets none. The page says how the title
  and the body of a pull request or a merge request are written: a one-line
  imperative title under 72 characters, a body in the present tense that says
  what the change does and why, no person named, no identifier of a private
  system, an issue reference only for an issue of the same repository,
  nothing of the private deployment side in a public repository, and the test
  result with what a reviewer should look at.
- **Joshua opens the pull request of a developer task.** A task that finished
  leaves a pushed branch and no pull request. Joshua reads the diff and the
  report, composes the title and the body by the page above, shows the text to
  the owner, and opens the pull request with `create_pull_request` on the
  `github` server or `create_merge_request` on the `gitlab` server. Both tools
  are there already, so an instance needs no new server. The approval is the
  setting `developer.pr_skip_approval`, under Admin → Instance as "Open a pull
  request without asking": every instance asks until the owner turns it on.
  See [developer.md](developer.md).

### Admin

- **The Instance page says whether a newer release exists.** The Releases
  section shows one line: "Running v0.4.0, latest v0.4.1", with a link to the
  release, or "Up to date" when the two match. The running release comes from
  the image, and an image built with no release tag says `dev`. Core reads the
  latest release of `admin.update_repo` (`jakehigg/joshua-ai` with no setting)
  from GitHub, unauthenticated, and keeps the answer for six hours, so a load
  of the page makes no call to GitHub. A check that did not reach GitHub shows
  one line with the time of the last good check, and nothing retries. The page
  reports a newer release; it offers no upgrade, and the update is still
  `make pull && make up`. The new routes are core's `GET /admin/update` and
  the viewer's `GET /api/v1/admin/update`, both the owner's. See
  [settings.md](settings.md) and
  [operations.md](operations.md#the-version-you-run).

- **An admin address says whose pages these are.** `/admin/users` and
  `/admin/instance` drew an empty window for a member and for a guest. They
  now show one line, "Only the owner may read the admin pages.", in the shape
  every page a person may not read uses, and a browser with no session goes to
  the sign-in page as it does at every other address.

- **The add-person dialog states the rule for an id.** A rejected id showed
  the pattern the roster checks. The dialog now says that an id holds
  lower-case letters, digits and hyphens, starts with a letter or a digit, and
  is at most 32 characters long, and it checks the field before it writes.
  Escape closes the dialog, as it closes the other dialogs of the viewer.

- **A member can be made a guest again.** The row of the Users table offered
  `Promote` alone for a member, so stepping somebody back down needed the
  `people role` command. `Demote` now stands beside `Promote`, a role moves
  one tier either way, and a change that would leave no owner shows what core
  answered. See [auth.md](auth.md#the-users-section).

### Viewer

- **The menu offers no screen that cannot work.** Chat was in the navigation
  of an open viewer (`viewer.anonymous: true`), where a turn came back as
  "Joshua does not know this person", and Assignments was listed with the
  assignments container off. A section is in the menu only when the setup can
  serve it: Chat needs a person the roster knows, and Assignments needs
  `assignments.enabled` and the address of the container.

- **A wrong current PIN on the Profile page says so.** Every failure of the
  form said "That change did not work." A current PIN, or password, that core
  refused now says that it did not match. Every other failure keeps the one
  sentence, so the page still never says which of the others it was.

### Notifications

- **A notification leaves its text in the chat it came from.** The line on the
  lock screen is short and goes away on a tap, so the whole text is now a
  message in the conversation the notification comes from: the thread of the
  workspace for `notify_user`, the person's normal chat for `notify_person`.
  The tap opens that conversation unless the call names a page to read, so the
  text is where it lands. A push the service refuses writes the message too.
  See [notifications.md](notifications.md#what-push-is).

### Sign-in and setup

- **An empty sign-in secret is refused.** `people auth-reset --id X --secret
  ''` used to report success, replace the real secret with an empty one, and
  lock the person out, because an empty secret matches no input. The command
  now prints `an auth secret cannot be empty`, exits non-zero, and writes
  nothing, and the routes that set a secret answer 400 with the same sentence.
  A secret of spaces alone is empty too. See [auth.md](auth.md#reset-a-secret).

- **A person id is never taken twice.** `POST /admin/people` with an id that
  the roster already holds answered 201 and replaced that person. It now
  answers 409 and changes nothing: the person who holds the id keeps their
  name, their role, their handles, and their secret. The id of a person who
  was removed is free again.

- **The one-time password import checks the format of a hash.** A value of
  `VIEWER_PASSWORDS` that looks like a bcrypt hash and is not one — a hash cut
  short, for example — was stored as a hash, which nobody could sign in with,
  and the import then marked itself done. Such a value is now counted
  `unreadable`, the log names the person and never the value, and an import
  that wrote no row leaves the marker unset, so it runs again once the values
  are corrected. Write the value in single quotes, as
  `VIEWER_PASSWORDS='sam=$2b$12$...'`: Compose expands `$` in `.env`, so a
  hash without the quotes is cut short before core reads it.

- **An edit of `joshua.yaml` no longer needs a restart of the stack.** Compose
  mounted the single file, so an editor that writes a new file — `sed -i` does,
  and so do most editors — left the containers reading a file that was gone,
  and every turn answered `config file not found` until a restart. Compose now
  mounts the folder that holds `joshua.yaml`, in every service, at the same
  path inside the container. An edit still takes effect at the next restart;
  it no longer breaks the running stack.

- **A viewer nobody can read says what to set.** `viewer.enabled: true` with
  `auth.method: anonymous` and no `viewer.anonymous` — the default of a fresh
  install — refused every page and offered no sign-in form, and nothing said
  why. `make validate` now warns and names the two settings, and the viewer
  logs the same line at startup. The file is still valid and the rest of the
  instance runs. See [auth.md](auth.md#anonymous).

- **A missing `JOSHUA_VIEWER_SESSION_SECRET` is a warning at startup.**
  Without it the viewer mints a key of its own, so every restart signed
  everybody out with nothing in the log. The warning names the variable and
  says that no sign-in survives a restart without it.

- **A core that refuses the viewer names the setting to change.** With
  `viewer` missing from core's `AUTH_CALLERS`, the sign-in page said only
  "Sign-in is not available." The page keeps that sentence, and the viewer now
  logs `AUTH_CALLERS`, the caller to add, and the route core refused.

- **An open viewer that names a person warns at startup.** `viewer.anonymous:
  <person id>` serves every request as that person, with their role, so a page
  anybody can open holds the owner's Admin. The viewer logs the setting and
  the person it grants.

- **A correct PIN works on the first try after `make up`.** The viewer started
  beside core, so a sign-in in the first minute reached a core that was not up
  and the page said that the PIN did not match. The viewer now waits for a
  healthy core, and a sign-in that core could not check says "Joshua is still
  starting. Try again in a moment." instead of blaming the PIN.

### Documentation

- **The quickstart holds every step of a fresh install.** A walkthrough of a
  clean clone found ten places where a reader had to guess. `VIEWER_PASSWORDS`
  needs single quotes, because Compose expands `$` in `.env`
  (`.env.example`, [auth.md](auth.md)). `joshua.example.yaml` says that the
  file is checked with `make validate`, which needs no Python on the host, and
  that core serves the roster to the viewer through `AUTH_CALLERS`, not
  `ADMIN_CALLERS`. The quickstart names `JOSHUA_SETTINGS_KEY`, which
  `make init-env` does not write, with the command that makes it; says to
  delete the example `groups` block, which otherwise keeps the handles of the
  example people; says that a later change of the `viewer` section needs
  `docker compose restart viewer`; reads `.env` before the `curl` that asks
  core what it found; prints the validate output as `ok:
  /etc/joshua/joshua.yaml`; and says that asking Joshua a question needs a
  real model token. The sign-in page gives the whole `auth-reset` command,
  with `docker compose exec core` in front of it, and
  [contracts.md](contracts.md#viewer) lists the session routes and the Users
  routes of the viewer.

## 0.4.0 - 2026-11-19

A workspace can now hold several people, who write in one thread and read the
same goal, notes, and items. Joshua reaches a person on their phone with a web
push notification, through `notify_user` in a shared workspace and
`notify_person` from any chat. The instance has settings in the database,
under Admin → Instance, and a secret setting is encrypted at rest. A workspace
counts the rows you have not read, and the chat marks the thread read. The
chat and the viewer take a long list of fixes. The usage page shows the rows
of kind `developer`, which the developer addon writes.

### Upgrading from 0.3.0

Your `joshua.yaml` from 0.3.0 loads as it is. Then:

1. Take a database backup first. This release adds tables, and core upgrades
   the schema at start. `make backup` writes one.
2. Set `JOSHUA_SETTINGS_KEY` in core's environment, a base64 32-byte key.
   Generate one with `openssl rand -base64 32`, and keep it for the life of
   the instance. The `settings` table encrypts a secret setting with that
   key, and the VAPID private key of push is such a setting. In docker
   compose, put the line in `.env`. In the chart, add it to the `joshua-core`
   secret. See [settings.md](settings.md).
3. At start, core adds the tables `settings`, `push_subscriptions`,
   `notify_prefs`, and `conversation_reads`. Nothing is dropped.
4. To turn push on, set `push.enabled`, `push.vapid_subject`,
   `push.vapid_public_key`, and `push.vapid_private_key` under
   Admin → Instance → Notifications. The subject is a `mailto:` or an
   `https://` address, the public key is the base64url of 65 bytes, and the
   private key the base64url of 32 bytes. While push is off, every push route
   answers `503`. See [notifications.md](notifications.md), which has the
   command that generates the pair.
5. Each person turns notifications on once on each of their devices, from the
   card "Notifications on this device" on the Profile page.
6. For the output of an assignment to land as an item of its workspace,
   `assignments` must be in `workspaces.allowed_callers`. This matters only
   when `joshua.yaml` sets that key explicitly; the default holds
   `assignments`.

### Chat

- **A workspace picks a writing style.** The style changes how Joshua writes
  in that thread, and in the documents he writes from it. `none` is the
  default, and writes as Joshua writes everywhere else. `ste` writes
  Simplified Technical English: one idea in each sentence, the active voice,
  no hedges, and a name beside each number. `coach` asks what you want to
  change, finds the obstacle, and gives one next step, with the facts kept
  exact. You pick the style when you make a workspace, and change it in the
  settings; the picker shows "Regular" for `none`. A change applies on the
  next turn, as a change of the model does. The style adds one prompt file
  and changes no tool, no model, and no permission. The schema adds the
  column `workspaces.style`.
- A workspace can hold several people. The person who makes it picks the
  others from the roster, and all of them write in one thread, read every
  row, and see the same goal, notes, and items. Each message names the person
  who wrote it, and a document Joshua writes there goes to
  `documents/shared/`. `send_to_normal_chat` still reaches one person: the one
  who wrote the turn, or the owner on a scheduled or event turn. The people of
  a workspace are set when it is made and never change. A shared workspace
  opens at `/chat/w/shared/<slug>`, and a personal one at
  `/chat/w/<owner>/<slug>`, so no person may hold the id `shared`. The slug of
  a shared workspace is unique over all people, and a taken one is refused
  with the slug. The schema adds the columns `workspaces.shared` and
  `workspaces.members`.
- In a shared workspace, the person who writes a turn now acts as
  themselves on a server with a bearer for each person, such as assignments
  and the developer addon. Before, such a server refused every call there. A
  turn with no person acts as the owner.
- A run of assignments that starts in a shared workspace can be read by all
  the people of that workspace: its status, the list, and the viewer page.
  Only the person who started it changes it.
- The chat screen of a shared workspace shows the messages of the other
  people with no reload. It loads the newest rows every 4 seconds while the
  tab shows.
- The thread of a shared workspace now reads like a group messaging app. Your
  own messages stand at the right, everybody else's and Joshua's at the left,
  each writer keeps a bubble colour of their own, and a bubble at the left
  says who wrote it: the person's name, or Joshua. Before, every message sat
  in one column with no author, and a thread with two people in it was hard
  to follow. The colour comes from the name on the row, so every device
  agrees on it and nothing new is stored; two people with the same display
  name share a colour, and a renamed person takes a new one. A personal
  workspace and the normal chat keep the layout they have.
- A shared workspace now carries a small two-person icon beside its name, in
  the rail and in the header of the workspace. Before, the rail wrote the
  word "Shared" after the title, which took the room the title needed.
- **A workspace name says whether Joshua is working or waiting for you.** One
  charm beside the name, in the same place and the same style as the
  two-person icon of a shared workspace, in the rail and in the chat header. A
  spinner means Joshua has something in flight for that workspace: a turn of
  the thread, or an assignment that is running. A question mark means
  something there needs you: an assignment that stopped with a question or a
  request, or a draft that waits for a start. A workspace with nothing running
  and nothing waiting carries no charm. Hover or tap gives the one line of
  what it is, such as "assignment 31 has a question", and a screen reader
  reads the same line. The charm does nothing when you press it: it only says
  what is happening. The developer addon is not a source yet, so a developer
  task of a workspace shows no charm.
- A workspace whose thread holds rows you have not read now shows how many,
  next to its name in the rail. The count is yours alone: in a shared
  workspace each person has a count of their own, and reading the thread
  clears only that person's. The chat marks the thread read while its newest
  row is on screen, so a row that arrives behind another tab stays unread.
  The schema adds the table `conversation_reads`, one row for each person and
  conversation.
- **The count skips the messages you wrote yourself.** It counts what somebody
  else said, Joshua or another person of a shared workspace, so sending a
  message and leaving the workspace at once leaves the count at zero, and
  Joshua's answer raises it to one. Before, your own message counted, and the
  rail read as if Joshua had already replied. In a shared workspace a message
  raises the count of the other people and never of the person who wrote it.
  The read mark is unchanged, and reading the thread still clears the count.
- When a new workspace or a change to one is refused, the dialog now shows
  why. For a server that a person cannot use, it names the person and the
  server, for example "Alex cannot use tasks", and says that a shared
  workspace can use only the servers that all its people can use.
- In the web chat, a message written while Joshua is still working is taken
  and waits, instead of being refused until the turn ends. Each waiting
  message shows under the conversation, and can be taken back before it
  goes. When no turn of the thread runs any more, every waiting message goes
  as one turn, in order, one per line. The messages wait on the server, so a
  reload or a closed tab keeps them. The iMessage and Telegram paths do not
  change.
- Leaving a chat screen while Joshua works no longer spoils the turn. The
  turn runs on, and the screen shows its real answer when it opens again.
  Before, the thread could show "Sorry, something went wrong on my end"
  instead of the answer: the stream that the page dropped could fail the turn
  it was reading. Core now drops what it cannot hand to a client that has
  gone, and keeps the turn.
- A turn that uses all of its agent turns now gets a reply. Before, the
  person got "Sorry, something went wrong on my end" and lost the work of
  the turn. Now core asks the same session for a reply with no tool call:
  what it found, what is still open, and what it would do next.
- A workspace turn gets at least 50 agent turns, set by the new
  `workspaces.max_turns`. Other conversations keep `core.max_turns`.
- Before the context cap ends a session, the session writes a handoff: the
  open questions, what waits on the person and on Joshua, the decisions, the
  running work, and the last request. The fresh session starts from it, so a
  short answer to an open question still makes sense. The schema adds the
  column `conversations.handoff`.
- After a reset, the rows of the person are shown whole up to 2000
  characters, and the session is told to use `search_history` and
  `read_history` for the exact words of an earlier message.
- The workspace prompt asks for direct replies. Joshua writes for a person
  who did not watch the work, explains a name the person may not know, says
  whose each step is, and checks with a tool before it asks the person.
- Work that Joshua started always leaves a line in the thread. When a task or
  an assignment of Joshua's ends, or a worker of its asks a question that
  Joshua answers, the thread gets one short line: what happened, the result —
  the commit, the pull request, the error — and what you must do, if
  anything. A result that needs a change in your own setup, a gitops
  repository for example, says so first. Before, Joshua read the end of its
  own task as quiet work and said nothing, so a finished commit or an answer
  it gave a worker stayed hidden. An event you did not start, and that needs
  nothing from you, is still silent.
- The Items list of a workspace shows one row for each thing the items point
  at. The same document was recorded twice when a tool and a hand added it, or
  when one run called it a plan and another a document, and the list then held
  two rows for it: one with the title, one labelled with the bare path. Now
  the list keeps the row that has a title and opens the document, and a row
  with no title of its own asks the viewer for the title of its document, so
  no row is labelled with a path. Nothing is removed: both rows are still
  recorded.
- An assignment that starts in a workspace adds each output it records to
  that workspace, at the moment it records it. A document output becomes a
  titled row that opens the document in the chat. Before, the run named the
  document in its report only, and somebody had to add it to the list by
  hand. The item is added as the person the run belongs to, so a run of a
  person who is not one of the people of that workspace adds nothing, and the
  same output recorded twice stays one row.
- A photo you just sent no longer flashes the browser's broken-image icon. It
  shows from the bytes on your device while it goes out, the stored photo
  stands in its own shape until it answers, and a photo that does not answer
  is asked for again a few times before it ends as a chip that says it did not
  load.
- Closing a workspace frees its name. Create "test", close it, and create
  "test" again: the second create was refused before, or took a number,
  because the closed one still held the slug. A name is now taken by the
  workspaces that are open only, so the new one gets the plain address
  (`/chat/w/<owner>/test`). The closed workspace is renamed by nothing: it
  keeps the slug it was made with, and the address of a workspace that is
  always its own is its id, `/chat/w/<id>`, which is where the chat screen
  links to it. A slug that only closed workspaces hold opens the one closed
  last. The chat screen now names a workspace by that id in every call it
  makes: its thread, its history, its items, its read mark, its notify mode,
  and a change to it. Before, it sent the name `<owner>/test`, so opening a
  closed workspace read and wrote the new one that had taken the name. The
  `<owner>/<slug>` form is the one a person reads and types, and such an
  address still opens the workspace and goes to its id.
- A tap on another workspace in the rail now opens it. Before, the page
  flashed and the chat stayed in the workspace you were already in, on every
  switch from one workspace to another: the screen still held the workspace of
  the address before, and sent the browser back to it. The screen now says it
  is loading until the workspace of the new address is in. Going to Chat first,
  and a reload, worked before and still do, and a slug address still opens the
  workspace and goes to its id.
- A wiki item of a workspace whose ref starts with `wiki/` opens the page.
  The link held the root two times and gave "not found".
- Cmd/Ctrl+V with a screenshot on the clipboard attaches it to the message.
  The paste takes the same files as the paperclip, a photo or a PDF up to
  10 MB, shows the same thumbnail with its remove button, and replaces the
  file that was attached, because a message carries one file. A pasted
  screenshot has no name of its own, so it gets one,
  `pasted-20261116-134500.png`. A paste of text stays a paste of text, and a
  paste attaches nothing while Joshua works on a turn, as the paperclip is
  off then.
- **Joshua reads its own tail after the nightly rollover.** The rollover
  closes the session each night, so the first message of a new day used to
  reach a Joshua that remembered nothing of yesterday and asked again for what
  it already held. The first turn of a new day now carries one rule: when the
  message picks up work in progress, read the last rows of this conversation
  with `read_history` before answering, and carry on from there. A later turn
  of the same day does not carry the rule, and a message that stands on its
  own needs no read.

### Assignments

- **An assignment can read the chat history.** The worker holds the two
  read-only tools `search_history` and `read_history`, so a run that needs what
  was said works from the messages themselves instead of a worse source. Before,
  an assignment that asked for the history had no way to read it. What a run may
  read is decided by who started it, and core, not the prompt, applies it: an
  assignment a person started reads that person's conversations, and one a
  shared workspace started reads the thread of that workspace alone, never a
  person's other conversations. A report may quote a message as it stands. A
  spec whose `tools` leave `history` out has neither tool.
- An assignment can no longer end with a stale plan. `finish` refuses while a
  step of the plan is open, and names each open step: the worker ticks what it
  did with `write_plan`, or marks a step it did not do as
  `[-] <the step> — skipped: <the reason>`, then calls `finish` again. Before,
  a worker could write its report and finish with the last steps unticked, so
  the page of a done assignment showed "5 of 7 steps" and a next step that was
  already done. A step whose text is only `finish` does not count: the call is
  the proof of it. A skipped step shows in the plan and on the generated
  report with its reason, and an assignment that ended with open steps says
  "ended, N steps open" in place of the bar.

### Viewer

- The menu has a "Reload" item, at the foot of the navigation on every
  screen. The installed app has no address bar and no reload button, so a
  screen that was stuck could only be cleared by killing the app and opening
  it again. On a phone the drawer holds the item, and in the chat the drawer
  of the workspaces does. A file that is going out holds the reload: the item
  says that it waits, and the page loads again when the send is done.
- A PDF in the chat now opens in the browser's own viewer instead of starting
  a download, in the browser and in the installed app. The route that serves a
  file gives an image and a PDF its own type and `Content-Disposition: inline`.
  Any other file still downloads under its name. Every file of the viewer is
  now served `nosniff` and sandboxed, so a file that is secretly HTML runs
  nothing with your sign-in.
- The page of an HTML document has a "Full screen" button over its frame. It
  gives the document the whole screen: no menu, no app bar, no head card, and
  no reading width. Before, the frame kept the width of the content column,
  760 pixels, so a document that is drawn to be read at its own size was
  scaled down on a tablet. The same button and Escape leave the state. Only
  the safe area of the screen, such as the rounded corners of a tablet, is
  kept out.
- **A page that loads now shows one larger spinner, in the middle of the
  page.** Before, the mark sat at the top left of the content area and was
  small enough to miss at arm's length on a phone. Every full-page loading
  state of the viewer uses the one spinner, so each of them is centred both
  ways and the same size, on the phone and on the desktop. A spinner inside a
  button or a row keeps the size it had.
- **The Profile page sets the text size of the viewer**: Small, Normal,
  Large, or Larger. The size is the device's and not the account's, so a
  phone stays at the normal size while a tablet is larger, and it is kept in
  that browser alone: it goes to no server and no other device. The whole
  viewer follows it at once, the chat and a rendered document among them, and
  a reload opens at the chosen size. A text field never goes under 16 pixels,
  so iOS still does not zoom in on focus.

### Usage

- **The usage page shows what the developer addon used.** `POST /v1/usage`
  now takes rows of kind `developer` beside `assignment`, and the page shows
  `developer` as its own group, with zero counts until the first row. The
  addon reports the tokens of its own model calls with its fleet token, and
  each task shows as a worker of the group. `usage.writers` now defaults to
  `assignments` and `developer`, so an instance needs no change in
  `joshua.yaml`. A row of a kind that core writes itself, such as `chat`,
  still gets `400`. See
  [operations.md](operations.md#the-usage-page) and
  [contracts.md](contracts.md#the-usage-write-route).

### Settings

- **The instance has settings in the database, and the owner writes them under
  Admin → Instance.** A setting is a row of the new `settings` table, named by
  a dotted prefix such as `push.vapid_public_key`, so it survives a restart
  and needs no edit of `joshua.yaml` and no new environment variable. The
  Instance section of the Admin area shows a section for each group of
  settings, each field with its own save. Before, the section was a
  placeholder marked "soon". The first group is the VAPID pair of push
  notifications.
- A setting marked secret is encrypted at rest with AES-GCM, so its value is
  unreadable in the database, and no route ever answers it: a field says only
  whether a secret is set, and the owner replaces one by writing a new value.
  The key comes from `JOSHUA_SETTINGS_KEY` in the environment, a base64
  32-byte key. Generate one with `openssl rand -base64 32`, keep it for the
  life of the instance, and put it in `.env` (or in the `joshua-core` secret
  of the chart). With the variable unset, every plain setting still reads and
  writes, and a write or a read of a secret fails with one error that names
  the variable. Nothing falls back to plaintext, and no key is minted at
  startup. See [settings.md](settings.md).
- The new routes are `GET /api/v1/admin/settings` and
  `POST /api/v1/admin/settings` in the viewer, over core's
  `GET /admin/settings` and `POST /admin/settings`. Each one is the owner's
  alone: a member and a guest are refused. The schema adds the table
  `settings`.
- **A field says its kind, and the page draws the control that fits.** A kind
  is `text`, `bool` or `secret`, and a `bool` is a checkbox that writes `true`
  or `false`: nobody types the word "true" any more. Each group of the
  Instance page now carries its numbered steps and a link to the docs, the
  push group says in one line which keys are set and whether push is on, and a
  secret with nothing stored is the primary button that names what it sets
  ("Set the private key") instead of a grey "Set" under a hint. The answer of
  the read route adds `kind` beside `is_secret`. See
  [settings.md](settings.md#what-a-field-holds).
- **A value the feature cannot use is refused where it is written.** The VAPID
  subject must start with `mailto:` or `https://`, the public key must be the
  base64url of 65 bytes that start with `0x04`, and the private key the
  base64url of 32 bytes. A refusal is a `400` whose line says what the field
  takes, and it never carries the value. Before, a wrong subject was written
  and `py_vapid` raised `VapidException` in the middle of the first send. See
  [contracts.md](contracts.md#the-settings-routes).

### Notifications

- **Joshua can send a web push notification to a browser, once the owner turns
  push on.** Push is off in every deployment, compose and Kubernetes alike,
  and no environment variable turns it on: the owner writes four settings
  under Admin → Instance → Notifications, `push.enabled` and the VAPID public
  key, private key and subject. The private key is a secret setting, so it is
  encrypted at rest with `JOSHUA_SETTINGS_KEY` and no route ever answers it.
  See [notifications.md](notifications.md), which has the command that
  generates the pair.
- A browser subscribes over four new viewer routes, each the signed-in
  person's alone: `GET /api/v1/push/key`, `POST /api/v1/push/subscribe`,
  `DELETE /api/v1/push/subscribe`, and `POST /api/v1/push/test`, which sends
  that person a test notification. They proxy core's `/v1/push/*`. While push
  is off, a key is missing, or `JOSHUA_SETTINGS_KEY` is unset, every route
  answers `503` with the sentence that says what the owner has to do, and the
  sender does nothing. See [contracts.md](contracts.md#the-push-routes).
- The sender runs in core, because the private key never leaves it: it signs
  each request with VAPID (RFC 8292) and encrypts the payload to the keys of
  the browser (RFC 8291), so a push service carries a notification it cannot
  read. The payload holds `title`, `body`, `url` and `tag`, and the tag is the
  workspace slug, so several notifications of one workspace collapse into the
  newest. On Kubernetes the `joshua-core` pod is the one that needs egress to
  the push services.
- **A device can now turn notifications on itself**, under "Notifications on
  this device" on your Profile page: one tap asks the browser for the
  permission, subscribes with the public VAPID key of the instance, and stores
  the subscription. "Send a test" then sends this device a notification, and
  "Turn off" drops the subscription in the browser and on the server. The
  control says what the state is, including a device that blocks
  notifications, which only the settings of that device can undo, and it shows
  the sentence of the viewer while the owner has not turned push on. A
  subscription is one person's and one device's, so the control is on the page
  of the person and not on a page of a workspace; the Edit drawer of a
  workspace keeps "Messages to your phone" and "When Joshua may reach you
  here", which are of the workspace, and points at the Profile page.
- The service worker of the installed app now shows what arrives and opens
  what a tap asks for: the notification carries the `title`, the `body` and
  the `tag` of the payload, and a tap brings the window to the address the
  payload names, such as `/chat/w/shared/kitchen`. A window that already
  shows it takes the focus, an open window goes there, and with no window
  open it opens one. An address of another site is never followed. A payload
  the worker cannot read still shows a line, because iOS shows every push.
- **On an iPhone or an iPad, notifications need Joshua on the home screen.**
  iOS gives web push to an installed app only, on iOS 16.4 or later, so the
  control asks for the install in Safari and says why. See
  [notifications.md](notifications.md), which has the steps a person takes.
- A dead browser cleans itself up: a `404` or a `410` from a push service
  deletes the subscription, a `429` leaves that endpoint alone until its
  `Retry-After` has passed, and five other failures in a row drop the row. A
  send never raises into the turn that caused it. The schema adds the table
  `push_subscriptions`, one row per browser a person subscribed with, and core
  gains the dependency `pywebpush`.
- **In a shared workspace, Joshua can reach one person who is not reading the
  thread.** The new `notify_user` tool sends one person a notification on
  their devices, or a line in their normal chat when they have no device. It
  is in a shared workspace only, and it refuses a person who is not in that
  workspace. Joshua notifies a person when a question in the thread is for
  them, a decision waits on them, it wrote a document they need, it added an
  item they asked for, or somebody asked it to tell them. More conversation
  on a subject they already know about notifies nobody. See
  [workspaces.md](workspaces.md#notifying-one-person).
- The tool keeps three rules of its own, so a chatty turn cannot flood a
  phone: it never notifies the person who wrote the turn, it never notifies a
  person who has the thread open and read to its newest row, and it sends one
  person one notification of one workspace in ten minutes. A line inside that
  time folds into the notification they already have, which carries the tag of
  the workspace and opens the thread, so nothing is lost and nothing is sent
  twice.
- **Each person of a workspace says when Joshua may reach them there**, under
  Edit → "When Joshua may reach you here": never, when the thread needs me, or
  every message of another person. A person who sets nothing is asked for in a
  shared workspace and never in a personal one, where nobody else writes. The
  setting is that person's alone: nobody changes another person's. The schema
  adds the table `notify_prefs`, and the viewer gains
  `GET` and `POST /api/v1/workspaces/{slug}/notify`. See
  [notifications.md](notifications.md#when-joshua-may-reach-you-in-a-workspace).
- **Joshua can tell one person something from any chat.** The new
  `notify_person` tool takes a person of the roster, one short line, and an
  optional path inside Joshua, and reaches that person on their phones, or in
  their normal chat when they have no device. It is for the two cases that are
  not a workspace's: Joshua decides somebody needs to know, or a person asks
  him to tell somebody ("tell Lauren to look at the recipe"). It is in a
  normal chat, a personal workspace and a shared one, for a member only, and
  it sends one person one notification in ten minutes. A name that two people
  share is refused with both named, and a `url` that is not a path inside
  Joshua is refused. `notify_user` is unchanged and stays the tool of a shared
  workspace, because its notification opens that thread. See
  [notifications.md](notifications.md#telling-one-person-from-any-chat).
- **A test send that cannot be signed now says why, and costs no device.** The
  VAPID header is built once, before the subscriptions, so a subject
  `py_vapid` refuses or a private key that does not read sends nothing and
  touches no row: `POST /api/v1/push/test` answers `400` and the `error` is the
  real message, such as `VapidException: Missing 'sub' from claims.`, which
  the card on the Profile page shows. Before, the page showed the class name
  alone, and each attempt counted as a failure of the browser, so five tests
  in a row deleted a good subscription. A browser that refuses the push it was
  sent still counts against that one subscription, as before.
- **A notification of a workspace can now open the thing to read.**
  `notify_user` takes a `url` beside the person and the line: the path the tap
  opens, such as the document Joshua wrote or the wiki page that waits on
  them. A call that names no path still opens the thread of the workspace, as
  before. The path is a path inside Joshua and nothing else, the one rule
  `notify_person` already had, so a notification never sends a person to
  another site. Joshua now notifies a person when somebody asks it to check
  something with them ("see if this works for Mia"), and once when a plan or
  a document of a shared workspace is settled and waits on them, with the url
  of the thing to read. See
  [workspaces.md](workspaces.md#notifying-one-person).
- Each `notify_user` call writes one line in core's log: the person, the
  workspace, whether a notification went, and the guard that stopped it (the
  writer of the turn, the read state, the ten-minute fold, `mode: off`, or a
  send that reached neither a browser nor a normal chat). A notification that
  did not arrive now has a reason you can read.
- **A tap on a notification now opens the page it names, in the app installed
  to the home screen.** Before, on an iPhone the tap brought Joshua to the
  front on the page it already showed, and the wiki page or the thread of the
  notification was never opened. Safari in an installed app cannot be sent to
  an address from the outside, so the worker now focuses the open window and
  asks the app to route there, and it opens a window of its own only when no
  window is open. An address of another site is still never followed.

## 0.3.0 - 2026-11-13

Joshua now has workspaces: a chat thread for one large piece of work, with
its goal, notes, and items. The chat is a screen of the viewer, for the
normal chat and for each workspace. The viewer is one React app, and a phone
installs it as an app. The viewer has a sign-in page, and core keeps the
secrets. An owner keeps the roster under Admin → Users.

### Upgrading from 0.2.1

Your `joshua.yaml` from 0.2.1 loads as it is. At start, the schema adds the
tables `auth_secret`, `auth_import_marker`, `workspaces`, and
`workspace_items`. Then:

1. Give one person `role: owner` in `joshua.yaml`. `make validate` warns
   while no person is the owner.
2. If people signed in to the viewer with a password, set
   `viewer.auth.method` to `pin` or `password`. The default, `anonymous`,
   shows no sign-in form. An open viewer (`viewer.anonymous`) needs no
   change. See [auth.md](auth.md).
3. Make sure that no person has the id `w`. The chat reserves it.
4. If `joshua.yaml` lists `channels.webhooks.allowed_callers`, add `viewer`.
   The default is now `laptop`, `ci`, and `viewer`.
5. Add the session key. In docker compose, run `make init-env` again. It
   adds `JOSHUA_VIEWER_SESSION_SECRET` to `.env` and changes nothing else.
   In the chart, add `JOSHUA_VIEWER_SESSION_SECRET` to the viewer Secret.
   Without the key, the viewer makes a new key at each start. Then a restart
   signs everybody out.
6. Give the chat its token. The viewer calls channels at `CHANNELS_URL` with
   `JOSHUA_TOKEN_VIEWER`, and the channels container must hold the same
   token. Docker compose and the chart set `CHANNELS_URL`, and compose gives
   the token from `.env`. In the chart, add `JOSHUA_TOKEN_VIEWER` to the
   channels Secret, with the value of the viewer Secret. Without the URL and
   the token, the chat routes answer `503`, and `/readyz` shows
   `"chat": false`.
7. Keep the old viewer passwords for the first start. Core then imports
   them one time. It reads `viewer.users` in `joshua.yaml`, then
   `VIEWER_PASSWORDS` and `VIEWER_PW_<ID>` in its environment. Docker
   compose gives core `VIEWER_PASSWORDS` from `.env`. In the chart, put
   `VIEWER_PASSWORDS` in the core Secret for that one start. The import
   writes a hash for each person who has no secret yet. It overwrites
   nothing. The `auth_import_marker` table records the import, so it never
   runs again.
8. Upgrade and start the instance.
9. Delete `viewer.users` and `VIEWER_PASSWORDS`. Nothing reads them again,
   and `make validate` warns while either one is there.
10. Give the first secret if necessary. A person with no secret is on the
    roster and cannot sign in. On a `pin` instance with no secret, the
    sign-in page shows the command. Run it in the core container:
    `python -m joshua_core people auth-reset --id <id> --secret '<secret>'`.
    Then the owner sets the other secrets under Admin → Users.
11. Retire the separate chat app. The viewer serves `/chat` now. A
    deployment that routes `/chat` to the old app keeps that app until you
    remove the route.
12. Install the app on each phone again. An installed app (PWA) needs one
    reinstall after the upgrade to this version.

### Sign-in and people

- **The viewer has a sign-in page (#149).** `viewer.auth.method` sets one
  method for the instance. `anonymous` is the default. It asks for nothing,
  and `viewer.anonymous` decides who a request is. `pin` shows the people who
  have a secret and asks for a PIN. `password` asks for a person id and a
  password. A PIN and a password are the same thing: one secret that can be
  any string. "Remember this device" keeps the session cookie for 30 days.
  Without it, the browser drops the cookie when it closes. The files of the
  app load with no cookie, because the sign-in form is a page of the app.
  Every JSON route needs the sign-in. HTTP basic, `viewer.users`, and
  `VIEWER_PASSWORDS` no longer sign a person in. See [auth.md](auth.md).
- **Core keeps the secrets (#149).** Core stores one salted hash for each
  person in the table `auth_secret`. The viewer holds no password. It calls
  six routes of core: `POST /auth/verify`, `POST /auth/secret`,
  `POST /auth/secret/admin`, `DELETE /auth/secret/<id>`, `GET /auth/people`,
  and `GET /auth/people/<id>`. No answer carries `WWW-Authenticate`. A
  change of a secret, a reset, and a removal sign out every other browser of
  that person within a minute.
- **The owner keeps the roster (#149).** `owner` is a new role. An owner is
  a member everywhere, also on each MCP server behind the gateway. The
  owner also gets "Admin" in the navigation. Under Admin → Users, the owner
  adds a person with a secret, sets a secret, promotes or demotes a person,
  and removes a person. Core serves three roster routes:
  `POST /admin/people`, `POST /admin/people/<id>/role`, and
  `POST /admin/people/<id>/remove`.
- **The roster always keeps an owner (#149).** Core refuses with `409` a
  change that demotes or removes the only owner. The Users page disables
  `Demote` and `Remove` on that row. Only three things make a person the
  owner: `role: owner` in `joshua.yaml`, another owner, or an operator with
  `python -m joshua_core people role --id <id> --role owner`.
- **The viewer reaches the roster routes as an auth caller (#149).** Core
  admits the callers of `AUTH_CALLERS` (default `viewer`) on its four roster
  routes. The viewer gets no other admin route, and it serves the roster to
  the owner only. The viewer does not need a place in `ADMIN_CALLERS`.
- **A person needs no handle (#149).** `Add a person`, `POST /admin/people`,
  and `people add` take the handle as optional. So you can add a person who
  uses only the viewer and the terminal.
- **Profile (#149).** "Profile" at `/me` shows your name, your settings, the
  link to the journal, your recent attachments, and the wiki tree. There a
  person changes their own PIN or password, their instructions to Joshua,
  and their journal consent. A person cannot change their own name, role, or
  handles. Core serves `GET` and `POST /people/<id>/profile`, and the viewer
  serves `GET` and `POST /api/v1/profile`. Core writes the instructions to
  `/data/people/<id>/prompt.md` and puts the path of that file in the
  `prompt` of the person.
- **The people file overlays fields (#149).** An entry of
  `/data/people.yaml` changes only its own keys on the same person in
  `joshua.yaml`. The handles of the two are the union. Before, the entry
  replaced the whole person, so one role change hid every later change of
  that person in `joshua.yaml`. A `role: removed` entry still removes the
  person.
- **A change of a person applies on the next turn (#149).** Core reads the
  `prompt` and the `journal` of a person from the current config on each
  turn. Before, core read them one time, at start.

### Workspaces

- **Workspaces (#148).** A workspace is a chat thread for one large piece of
  work, such as a trip, a house project, or a piece of code. It has a title,
  a goal, a model, the MCP servers that the person picked, notes, and a list
  of items. An item is a document, an artifact, a wiki page, a pull request,
  an assignment, a developer task, a tasks project, a link, or a file. A
  workspace belongs to the member who made it. Core runs each workspace
  thread as the full Joshua and adds a workspace block to each message. The
  block holds the goal, the notes, the items, the jobs that the workspace
  started, and the next steps of a linked tasks project. A reply stays in the
  thread and does not go to the phone. The agent sends one message to the
  normal chat with `send_to_normal_chat`. `workspaces.allowed_callers`
  defaults to `viewer` and `gateway`. See [workspaces.md](workspaces.md).
- **Joshua adds the items for you (#148).** A workspace session sends
  `X-Joshua-Workspace` to the gateway. The gateway puts
  `_meta["joshua/workspace"]` on each tool call. After a successful call, it
  adds items from a map of known tools and from each MCP `resource_link` in
  the result. It posts them to `POST /v1/workspaces/by-id/<id>/items`. A file
  that the person sends in a workspace thread is also an item.
- **Events and assignments reach a workspace (#148).** `POST /v1/events` of
  channels takes `workspace`, so an event runs in that thread. With
  `verbatim`, channels only records the event there. The assignments
  container keeps the workspace of a start and reports to that thread.
- **The normal chat knows the workspaces (#148).** The direct chat of a
  member lists the active workspaces, at most 10. A message that matches a
  workspace above `workspaces.hint_sim` (default 0.70) gets the line "May
  relate to workspace X". The tools `send_to_workspace`, `tell_workspace`,
  `list_workspaces`, and `workspace_status` move work between the normal
  chat and a workspace.

### Chat

- **The chat is a screen of the viewer (#148).** `/chat/<person>` shows the
  normal chat, and `/chat/w/<slug>` shows a workspace. The navigation has a
  Chat item. The screen has a rail with the workspaces, a dialog for a new
  workspace, a header with an edit drawer, and an items panel. A document, a
  page, or a photo opens in a panel next to the chat. A turn streams as it
  arrives. A message can carry one photo or one PDF, and the composer shows
  the upload progress. A photo shows as a thumbnail and a PDF as a chip, in
  a new message and in the history. Events show as short lines that open to
  the full text. A silent reply (`[IGNORE]`) never shows. Voice is not part
  of this screen.
- **The chat works on a phone (#148).** The rail and the panels open as
  sheets, one at a time. A tap outside or Escape closes them. The app menu
  is a left drawer. The composer is one line when empty and grows to five
  lines. With a mouse or a trackpad, Enter sends and Shift+Enter adds a new
  line. On a touch screen, Enter adds a new line and the button sends. The
  composer stays above the on-screen keyboard. On iOS it keeps at least
  44px free, and `?kbpad=<n>` sets another value. `?debug=vv` shows the
  viewport numbers on the screen.
- **Focus mode on a desktop (#148).** Each side panel collapses, and focus
  mode collapses all of them. Ctrl+\ or Cmd+\ toggles focus mode. The
  browser keeps the choice.
- **The normal chat is one thread (#148).** A turn from the viewer or the
  terminal runs in the main conversation of the person. That is the most
  recent direct conversation that is not a workspace, `cli`, or voice
  thread. Reminders and event replies still go to the phone. With no such
  conversation, core uses the `cli:` conversation. Old `cli:` history
  stays in the database. A turn on a shared thread names its channel, so
  guidance for one channel does not apply to another. `TurnEvent` has a new
  optional field, `thread`.
- **A turn survives the client that sent it (#148).** Core runs a streamed
  turn in a task of its own. Channels and the viewer read the stream in
  their own tasks. A closed tab, a locked phone, or a lost signal does not
  stop the turn, and the reply goes into the transcript. The stream sends
  `accepted`, `status`, `delta`, `done`, and `error` events.
- **Every device sees a turn in progress (#148).** `GET /v1/transcript`
  gives `pending`, with the state (`queued` or `running`), the turn id, the
  start time, and the text. The viewer shows "Joshua is working" and reloads
  the history until the answer arrives. A page that wakes after a sleep finds
  the turn again. The browser keeps an unsent message and its file,
  and the next visit offers to send them again.
- **A chat client can read a conversation back (#142).** Core has the route
  `GET /v1/transcript`, for `channels` and `laptop`. It returns the messages
  of one conversation, oldest first, a page at a time. Channels has
  `GET /v1/cli/transcript?person=<id>` for the terminal conversation. Each
  message carries only safe `meta` keys, such as the turn id, the tools of
  the turn, and its files in `meta.attachments`. An unknown conversation
  returns no messages.
- **A terminal turn can carry a file (#142).** `POST /v1/cli/turns/stream`
  also takes `multipart/form-data`, with `person`, `text`, and one `file`
  part for each file. Channels runs the same attachment pipeline as every
  other channel. It reads the type from the bytes and stores an image, a
  PDF, or a text file under `people/<id>/attachments/YYYY/MM/`. It skips any
  other type. The turn carries the stored paths. A JSON body works as
  before, so `make chat` does not change. See
  [channels.md](channels.md#the-terminal).
- **A long chat starts a new session at a size limit (#148).** A turn whose
  input is over `core.context_cap` (default 150000 tokens) ends the SDK
  session. The next turn starts a new session and gets the last 10 rows of
  the thread. `0` disables the limit. A workspace uses
  `workspaces.context_cap` (default 150000).

### Viewer

- **The viewer is one React app (#142, #148).** The gateway renders no page
  in Python. It serves the app from `gateway/frontend` and a JSON API under
  `/api/v1/`. Each JSON address needs the sign-in of a page. `/style.css`
  and `/ui/<file>` are removed. An image with no build of the app serves the
  JSON API only. The content policy of the viewer
  allows a script from the viewer itself (`script-src 'self'`). No inline
  script runs. See [security.md](security.md#the-headers-of-the-viewer).
- **The viewer installs as an app (#148).** Add to Home Screen opens the
  viewer with no browser chrome. The service worker keeps the shell for a
  slow network. It never handles a request under `/api/v1/`. Each build
  stamps its id into the service worker, so a deploy replaces the old cache.
  The app checks for a new build when it opens, on focus, when the network
  returns, and every 30 minutes. A hidden app reloads. A visible app shows
  "Joshua was updated" with a Reload button.
- **The wiki (#142).** A page, a folder, the front page at `/wiki/`, a file
  under `/shared/`, and your own attachments are pages of the app. A page
  shows the crumbs, the frontmatter, the Markdown, and the other pages of
  its folder. `GET /api/v1/wiki?path=<path>` answers a page, a folder, or a
  file. `GET /api/v1/files/<root>/<path>` gives the bytes of a file. An
  image shows inline, and any other file downloads with its name. Every
  wiki address in a bookmark opens the same thing as before, and a page you
  wrote does not change.
- **The writes on the wiki (#142).** The page editor, the journal entry
  editor, the new page, and the trash are pages of the app. A save commits
  your change and shows the page again. "new page in …" starts a page in a
  folder. The trash asks first and moves the page under `wiki/.trash/`. The
  app writes through `GET /api/v1/edit?path=`, `GET /api/v1/new?folder=`,
  `POST /api/v1/save`, and `POST /api/v1/delete`. Each write keeps its
  checks: a member only, a token of the person and the page, an origin of
  the host, the 256 KB cap, and one commit of the wiki. A guest reads.
- **The journal (#142).** `/journal` shows the feed of one month, and
  `/journal/<year>/<month>/<day>` shows one day. The feed opens the newest
  month that holds an entry, newest day first. The month picker and the
  person filter write the address (`?month=2026-11`, `?person=alex`), so a
  bookmark opens the same feed. A day page links the previous and the next
  day that hold an entry. A member edits an entry from the entry and
  returns to the day at that entry. The app reads
  `GET /api/v1/journal?month=&person=` and
  `GET /api/v1/journal/<year>/<month>/<day>`.
- **Search is its own page (#142, #148).** The app bar has no search field.
  `/search?q=<query>` shows the hits, so a bookmark of a search opens the
  same hits. The page searches by meaning through core first, then by words
  over the Markdown you can read, at most 50 hits. With `CORE_URL` or
  `JOSHUA_TOKEN_VIEWER` unset, or with no answer from core, the page shows
  the word hits only. The app reads `GET /api/v1/search?q=<query>`.
- **The usage (#142).** `/usage` shows the two subscription meters, a
  stacked bar chart of the tokens of each day, and four tables. The day
  range writes the address (`?days=90`), so a bookmark opens the same
  window. With `CORE_URL` or `JOSHUA_TOKEN_VIEWER` unset, or with no answer
  from core, the page says which half is missing and shows the other half.
  The app reads `GET /api/v1/usage?days=<n>`, which makes both calls to core
  at the same time and calculates each number of a meter.
- **The links (#142).** `/links` is a page of the app, and the "Links" group
  of the sidebar shows on every page. Under "Edit links", a member adds,
  changes, moves, and removes a link. A save writes the whole list in one
  commit on `wiki/.viewer/links.yaml`. A guest sees the list and no editor.
  `GET /api/v1/links` and `POST /api/v1/links` are the one source of the
  list.
- **The documents (#142).** `/documents` lists the documents, and
  `/documents/<owner>/<slug>` shows one. The status tabs and the kind chips
  write the address (`?status=draft&kind=plan`), so a bookmark opens the
  same rows. A Markdown document shows in blocks, and each block takes a
  comment on its first line. The `Source` fold takes a comment on one exact
  line. The `Versions` fold opens an older version at `?rev=<sha>`, which is
  read-only. In a frame, the app draws no sidebar, no app bar, and no tabs.
  So the artifact panel of the chat shows the document only. The app reads
  and writes `GET /api/v1/documents`, `GET /api/v1/documents/<owner>/<slug>`,
  `POST /api/v1/documents/<owner>/<slug>/comments`, and
  `POST /api/v1/documents/<owner>/<slug>/comments/<id>/delete`.
- **An HTML document shows with its own styles and fits the screen (#123,
  #148).** The viewer serves the body of an HTML document from
  `/documents/<owner>/<slug>/artifact`, and the frame of the document page
  loads it. That address has its own content policy. The styles of the
  document render, and an image comes from the viewer only. The document
  reaches no network, submits no form, and opens no frame. A script runs
  only with `scripts: true` in the frontmatter. A document with scripts has
  an opaque origin, so it cannot reach the viewer or your sign-in. A
  document without scripts has `sandbox allow-same-origin` with no
  `allow-scripts`, so the page can read its size. The frame is as tall as
  its content, and a wide document scales to the width of the panel.
  "Actual size" and "Fit width" change the view, and the browser keeps the
  choice for each document. The address has the sign-in and the owner rule
  of the page. See [documents.md](documents.md#artifacts) and
  [security.md](security.md#the-headers-of-the-viewer).
- **A small JSON address for the head of a document (#142).**
  `GET /documents/<owner>/<slug>.json` gives the title, the kind, the
  status, and the time of the last change of one document. It gives no part
  of the body. The chat shows the title of an artifact card from it. It
  reads the address again while the panel is open, to see a change that no
  turn made. It has the sign-in and the owner rule of the document page, and
  the answer is never cached. A document slug never ends in `.json`. See
  [documents.md](documents.md#the-documents-section-of-the-viewer).
- **A page of the viewer can frame a document page (#142).** The content
  policy of the viewer has `frame-ancestors 'self'`, and the viewer sends
  `X-Frame-Options: SAMEORIGIN`. So the chat shows the document page of the
  viewer in an artifact panel. Only the same origin can frame the viewer.
- **The assignments (#142, #148).** `/assignments` lists the assignments,
  and `/assignments/<id>` shows one. The saved assignments at
  `/assignments/saved` and the report showcase are pages of the app too. The
  state pills write the address (`?state=draft`), so a bookmark opens the
  same rows. A definition shows as a document. Each field of the
  specification is a property, and the goal is blocks. Each part takes a
  comment on its first line, and the `Source` fold takes a comment on one
  exact line. The plan shows its task boxes as a checklist, with the steps
  that are done and the next step. An assignment in progress reads itself
  again every 20 seconds and stops when it finishes. The app reads and
  writes `GET /api/v1/assignments`, `GET /api/v1/assignments/<id>`,
  `POST /api/v1/assignments/<id>/comments`, and
  `POST /api/v1/assignments/<id>/comments/<id>/delete`. With
  `ASSIGNMENTS_URL` or `JOSHUA_TOKEN_VIEWER` unset, both pages say that the
  assignments manager is not configured.
- **A text field shows one focus ring (#149).** The wrapper of a field draws
  the ring, and the control inside it draws none.
- **`GET /readyz` of the viewer reports `auth` (#149).** The field holds the
  sign-in method. The `users` count of `viewer.users` is gone.

### Setup

- **`make up` starts the viewer and the assignments container (#149)** when
  `joshua.yaml` sets `viewer.enabled: true` or `assignments.enabled: true`.
  `make down` stops them. You do not name a compose profile.
- **`make init-env` writes `JOSHUA_VIEWER_SESSION_SECRET` (#149).** So a
  restart of the viewer keeps everybody signed in.
- **`make validate` names only the channels that start (#149).** It runs a
  new one-shot `validate` service with the channel credentials and no
  network. So a channel with an empty credential does not show as enabled.
  `make validate-dev` runs the same check on your own build.
- **`make restart` restarts every container that runs (#149).** It keeps
  each image, so it works for a release and for your own build.

### Prompts

- **The worker and Joshua write in Simplified Technical English (#141).**
  The worker prompt and the documents skill page have the same section,
  "How you write". It asks for one idea in each sentence, the present tense
  and the active voice, names instead of adjectives, and no hedges. It asks
  for "Not verified:" before a fact that nobody checked. The report shape
  and the plan shape do not change. See [documents.md](documents.md#versions).
- **A document states what is true now (#137).** The documents skill page,
  the assignments skill page, and the worker prompt tell Joshua and a worker
  to write a plan, a spec, or a definition in the present tense, as fact.
  There is no "decision made" or "previously" section. The versions and the
  comment resolutions hold what changed. See
  [documents.md](documents.md#versions).

## 0.2.1 - 2026-11-09

Joshua now keeps documents for each member: plans, reports, specs, artifacts,
and notes, in a git repository of their own beside the wiki. Assignments write
their deliverables as documents, start as drafts instead of in a queue, can
be saved and started again by name, and take comments that Joshua applies.
The viewer has an Assignments section and a Documents section.

### Upgrading from 0.2.0

**Nothing needs a change.** Your `joshua.yaml` from 0.2.0 loads as it is. The
assignments store adds its new columns at start, and each `queued`
assignment becomes a `draft`. Then:

1. On Kubernetes, when the viewer and assignments are both on, add
   `JOSHUA_TOKEN_VIEWER` to the assignments Secret, with the value of the
   viewer Secret. Compose gives it to the container from `.env`.
2. A caller that filters assignments by state uses `draft` in place of
   `queued`, in `list_assignments` and in the read API.
3. To use documents, add `mcp.documents: {kind: builtin, allow: all}`. See
   [documents.md](documents.md).
4. `write_file` now refuses a wiki page whose frontmatter has `kind` `plan`,
   `report`, `spec`, `artifact`, or `draft`, or `status: draft`. Write such
   a page as a document.

### Assignments

- **The plan and the report of an assignment are in the store, not the
  wiki (#96, #98).** The worker writes its plan with `write_plan`, records
  each output with `record_output`, and writes a report with `write_report`
  before it calls `finish`. The runner adds the cost to the report. When an
  assignment stops in another status than `done` with no report, the
  runner writes one. `assignment_status` gives the title, the state, the
  plan, the report, and the outputs, and `list_assignments` filters by
  state. A spec can give a `title`. A session no longer gets the `files`
  server when `tools` leaves it out. The skill page tells Joshua to read the
  plan, the report, and the outputs with `assignment_status`. The plan pages
  that earlier assignments wrote in `wiki/assignments/` stay where they are.
  See [assignments.md](assignments.md#the-plan-the-outputs-and-the-report).
- **Saved assignments (#102).** Joshua can save the spec of a job that
  recurs under a short name with `save_assignment`, and start it again with
  `start_assignment(saved="<name>")`. A `spec` beside `saved` changes the
  fields that it gives for that run. `list_saved_assignments` gives the runs
  and the last run, and `delete_saved_assignment` deletes one.
  `assignment_status` and `list_assignments` give `saved`. A schedule is a
  scheduled task that starts the saved assignment. See
  [assignments.md](assignments.md#saved-assignments).
- **The assignments container has a read API for the viewer (#105).**
  `GET /v1/assignments`, `GET /v1/assignments/{id}`, `GET /v1/saved`, and
  `GET /v1/saved/{id}` give a person's assignments and saved assignments as
  JSON. They take the fleet token of a caller in the new key
  `assignments.read_callers` (default `viewer`). Compose gives the container
  `JOSHUA_TOKEN_VIEWER`. On Kubernetes, add `JOSHUA_TOKEN_VIEWER` to the
  assignments Secret, with the value of the viewer Secret; the chart lets
  the viewer pod reach the container. See
  [assignments.md](assignments.md#the-read-api).
- **A report that the runner writes at a stop puts each heading of the plan
  two levels down (#105).** A heading of the plan no longer looks like a
  section of the report.
- **Comments on a definition (#108).** In the viewer, click the `+` beside a
  line of the definition of a saved assignment or a run, and write what to
  change. Joshua reads the comments with the new tool
  `assignment_comments`, changes the spec, and resolves each one with
  `resolve_comment`. The definition shows the open comments under their
  lines, a `line changed` mark when a line changed, and the resolved
  comments in a group. The assignments container stores the comments in the
  new table `assignments.comment`, and the read API gets the comment routes.
  See [assignments.md](assignments.md#comments-on-a-definition).
- **Drafts instead of a queue (#110).** The assignments container holds no
  queue now. `start_assignment` starts an assignment at once, or it is
  refused with the reason `busy` and the id of your running assignment;
  nothing waits for a slot. `assignments.max_concurrent` stays the ceiling.
  The new tool `draft_assignment` stores an assignment as a `draft` that
  does not run. `update_assignment` changes the spec of a draft,
  `delete_assignment` removes a draft, and `start_assignment(id=...)` starts
  one. A draft takes comments on its lines in the viewer. The status
  `queued` is gone: at start, each `queued` row becomes a `draft`. The state
  filter of `list_assignments` and of the read API takes `draft` in place of
  `queued`, and `/readyz` counts `draft` in place of `queued`. See
  [assignments.md](assignments.md#drafts).
- **A worker can request a repository or a file (#115).** The worker tool
  `request_resource(kind, ref, reason)` stops an assignment as `waiting` with
  a request: `repo`, `file`, or `info` (the same as `ask`). Joshua gets an
  event that says "requests a repository" or "requests a file". The new tool
  `grant_repo(id, repo)` adds a repository that matches `assignments.repos`,
  and the git proxy admits it from then on. The new tool
  `provide_file(id, name, content)` writes a text file to `inbox/` in the
  scratch directory (2 MiB for one file, 20 MiB and 50 files for one
  assignment). `answer_assignment` can refuse a request. The store gets the
  columns `open_request`, `granted_repos`, and `inbox`, and the read API
  gives them. In the viewer, the notice band of an in-progress assignment
  shows the kind, the ref, and the reason of a request. See
  [assignments.md](assignments.md#requests-for-a-repository-or-a-file).
- **Assignments write deliverables as documents (#125).** The session of an
  assignment now always holds the `documents` server when the person may
  reach it, also when the spec narrows `tools`. The first message tells the
  worker to write each deliverable with `write_document` under
  `documents/<person>/` and to record it as an output of kind `document`,
  with the path as ref. The system prompt says that a long text with no
  named place is a document, and that a plan, a draft, or a report never
  goes into the wiki. The gateway sets `author: assignment:<id>` and
  `assignment: <id>` on a document that an assignment makes. The report that
  the runner generates names the viewer page `/documents/<owner>/<slug>` of
  each document. The skill page names a document as the default place for a
  plan, a spec, or a report that the person will read and refine. The plan
  and the report of the run stay in the assignments store. See
  [assignments.md](assignments.md#deliverables-are-documents).
- **Joshua starts exactly the work you mean (#127).** A refusal of
  `start_assignment` now has a `hint`, one sentence that Joshua tells you,
  and where it applies `retry_after_s`, `running` (the id and the title;
  another person's run has no id), and `drafts`. `busy` says "assignment N
  is still running; start this one when it ends, do not create another". A
  new spec is refused as `drafts_open` while you have drafts, unless the
  call passes `new: true`, so Joshua starts the draft by its id. A started
  draft keeps its id. `cancel_assignment` returns only when the slot is
  free, so a start right after it is not refused as `busy`.
  `delete_assignment` now only removes a draft from view: the store column
  `deleted_at` is set, the row and its comments stay, and the new tool
  `restore_assignment` brings it back. A deleted draft is in no list, not in
  the read API, and not in the viewer. The skill page has a section "Which
  assignment the person means". The page and the row of a draft in the
  viewer say "Tell Joshua: start assignment N". See
  [assignments.md](assignments.md#refusals-of-a-start).
- **Answer a decision on the report page, and Joshua hears it (#129).** The
  page of a completed assignment opens with a lead band: "N decisions wait
  for you", with a link to them, and the outputs as cards, the documents
  first, each with an `Open` link. The outputs section lower on the page is
  gone. Each decision card has a text box and `Send to Joshua` in place of
  the `Copy` button. The answer is a comment on the report, and the card
  shows it with `Sent to Joshua` and the time, then the resolution of
  Joshua. The plan and the report take a comment on each block with the
  `+`, as a definition does. The comment routes take `target`
  (`definition`, `plan`, or `report`), and `assignment_comments` takes
  `target` and gives the target of each comment. A comment on the plan or
  the report of a completed assignment goes to your conversation as one
  event, for the comments of two minutes, with a header that says that the
  text is from you. The store column `comment.sent_at` is new. The
  assignment pages of the viewer have no script now. See
  [assignments.md](assignments.md#comments-on-a-plan-or-a-report).
- **An answer changes the document, and a re-run keeps its lineage
  (#134).** The event for a comment on a report or a plan now tells Joshua
  to apply it to the document or the tasks, not to start an assignment for
  it, and to resolve it only after the change. `resolve_comment` takes
  `applied`: the document paths, tasks, or issue URLs that changed. A
  resolution with none is refused as `nothing_applied`. The viewer shows
  them under the resolution. `start_assignment(rerun=N, note)` starts a new
  run with the spec of the ended assignment N and the note of the person at
  the start of the goal. `assignment_status` and the read API give
  `parent_id` and `rerun_of`, and the viewer shows "run k of assignment N"
  and a fold with each run. The store columns `assignment.parent_id` and
  `comment.applied` are new. The manager and the gateway log each refused
  tool call with its reason, and never an argument. See
  [assignments.md](assignments.md#re-runs).

### Documents

- **Documents: a fourth memory surface (#121).** The new builtin `documents`
  MCP keeps what Joshua works on or makes for a member (a plan, a report, a
  spec, an artifact, a note) at `/data/documents/<person id>/` and
  `/data/documents/shared/`, out of the wiki. Turn it on with
  `mcp.documents: {kind: builtin, allow: all}`; there is nothing else to
  set. The folder is its own git repository, made on the first write, with
  one commit per write. Each document has YAML frontmatter; the server sets
  `author`, `created`, and `updated`. The tools are `list_documents`,
  `read_document`, `write_document`, `set_document_status`,
  `search_documents`, `promote_document`, `trash_document`,
  `document_comments`, and `resolve_document_comment`. Comments are in
  `<slug>.comments.jsonl` beside the document. A comment names a line of
  the body, from 1, so a change of the frontmatter never moves it; line 0 is
  the document as a whole. The viewer numbers the lines of a document the
  same way. Members only: a member never reaches the folder of another
  member, and a guest gets no tools. `write_file` now refuses a wiki page
  whose frontmatter has `kind` `plan`, `report`, `spec`, `artifact`, or
  `draft`, or `status: draft`. A member session that holds the server gets
  the skill page `prompts/builtin/skills/documents.md`. See
  [config.md](config.md#the-documents-mcp).

### Viewer

- **An Assignments section (#97).** The viewer has a fifth section,
  **Assignments**, at `/assignments`. A person reads their own assignments
  there: the state, the plan, the report and its outputs, the progress, and
  the definition. The saved assignments are at `/assignments/saved`. The
  viewer needs `ASSIGNMENTS_URL`: compose sets it, and the chart sets it
  when `assignments.enabled` is true.
- **The report of a completed assignment is the page (#103).** The page has
  a head with the first sentence and the numbers, the highlights and the
  decisions as cards, and the cost. An assignment in progress shows a bar
  from the check boxes of its plan, the next step, and the outputs so far.
  A list row shows the first sentence of the report or the next step.
- **An open viewer can belong to a member (#107).** `viewer.anonymous` now
  also takes a person id. A request with no password is then served as that
  member, as if they signed in: their profile, attachments, assignments,
  and saved assignments. The id must name a member in `people`; a guest or
  an unknown id stops the config load. `true` keeps the synthetic
  `anonymous` identity. See [config.md](config.md#viewer).
- **A definition reads as a document (#114).** The definition of a saved
  assignment, a draft, or a run shows its fields as a short list of
  properties and its goal as Markdown, as a wiki page shows it. Each field
  and each block of the goal (a paragraph, a heading, a list item, a quote,
  a code block, or a table) has its own `+` for a comment, and a comment
  shows under the block that holds its line. The `Source` fold under it
  gives each line of the YAML with its number and its `+`. A comment still
  names one line, so Joshua reads it as before. See
  [operations.md](operations.md#comments-on-a-definition).
- **A Documents section (#122).** `/documents` lists your documents and the
  shared ones by status (`Active`, `Drafts`, `Final`, `Archived`) and by
  kind. A Markdown document shows in blocks, and one with the headings of a
  report shows as the report of an assignment does. Each block and card has
  a `+` for a comment, which the viewer writes to the comments file of the
  document and commits. The `Versions` fold lists the commits of the file,
  and `?rev=<sha>` shows an old version, read-only. An HTML document shows
  in a sandboxed frame, with scripts only for `scripts: true`. An output of
  kind `document` on an assignment page links to its document. A guest has
  no Documents section. See
  [operations.md](operations.md#the-documents-section).

### Core and memory

- **The memory finds documents by title and summary (#120).** A new index
  source, `documents`, writes one row for each document in
  `documents/<owner>/`: the title, the kind, the status, and the `summary`
  (or the first paragraph), never the body. It skips an archived document
  and an `html` document, and it reads the volume again on
  `memory.index_interval_s`. Recall shows a document as
  `document: <title> (<path>, <kind>, <status>)`, and Joshua opens it with
  `read_document`. Only a conversation of the member who owns a document
  finds it, and every member finds the shared documents. A group chat and a
  guest find none. `POST /v1/memory/search` accepts `source: documents` with
  a `person`, and the search page of the viewer links a document to
  `/documents/<owner>/<slug>`. `memory.documents.enabled` (default `true`)
  turns it off. With no `documents/` folder the source does nothing. See
  [memory.md](memory.md#documents-in-the-index).

### Docs

- **A guide for assignments, and one for documents (#133).**
  [assignments.md](assignments.md) now opens with a guide for the person:
  what an assignment is, what to say to Joshua at each step, the flow from
  draft to completed, what the worker can and cannot do, and where each
  part is in the viewer. The reference follows. The new
  [documents.md](documents.md) is the guide for documents and artifacts.
  The README, the quickstart, memory.md, and operations.md link to both.

## 0.2.0 - 2026-11-08

Joshua can now run long jobs for a member in the background: the new
`assignments` container runs one Claude session for each assignment, stops
at the subscription limits that you set, asks when it is stuck, and reports
when it is done. Joshua also knows how much of the subscription limits is
left, and the usage page shows it. The viewer has the shared Joshua look, a
menu of links, and opens on the wiki.

### Upgrading from 0.1.1

**Nothing needs a change.** Your `joshua.yaml` from 0.1.1 loads as it is, and
the assignments container is off by default. Then:

1. Run `make init-env`. It keeps every value in your `.env` and mints only the
   new `JOSHUA_TOKEN_ASSIGNMENTS`. On Kubernetes, add it to the Secrets of
   core, channels, and the gateway before you turn assignments on.
2. The viewer address `/` now opens the wiki. The page that `/` showed
   before is at `/me`.
3. `memory.exclude_folders` defaults to `assignments`. If you keep your own
   pages in a top-level wiki folder `assignments/`, rename the folder or set
   `memory.exclude_folders`, or the index no longer holds those pages.
4. To use assignments, read [assignments.md](assignments.md): set
   `assignments.enabled: true`, add `assignments` to
   `channels.webhooks.allowed_callers`, and start the container with
   `docker compose --profile assignments up -d` or the chart value.

### Security

- **A session cannot read the assignments container.** A shell in an
  assignment session could read the environment of the container process
  in `/proc`, with the database URL and the bearers of its callers. The
  process now makes itself non-dumpable at start, so Linux refuses its
  environment and its memory to the session. The code in `/app` now belongs
  to root, so a session cannot change it. No setting is needed in compose or
  on Kubernetes. See
  [assignments.md](assignments.md#what-a-session-can-see).

### Added

- **Links in the viewer menu.** The viewer menu has a "Links" group with
  links to the tools that people use beside Joshua. Each link opens in a new
  tab. A member adds, changes, and removes the links at `/links`: a title, an
  http or https URL, and a built-in icon. The viewer keeps them in
  `wiki/.viewer/links.yaml`. See
  [operations.md](operations.md#links-in-the-menu).
- **`/` opens the wiki.** The viewer address now opens the wiki. The page
  that `/` showed before, with the profile link and the recent attachments,
  is now "Your page" at `/me`.
- **A stalled assignment stops and asks.** The system prompt of an
  assignment now tells the session to stop retrying when one action fails
  three times in a row with the same error, to write the error on the plan
  page, and to call `ask` with the error and what it tried. The message
  after a slice with no new checkpoint says "You made no progress last
  slice; if you are stuck, ask." After `assignments.stall_slices` slices in
  a row with no new checkpoint (default 3), the runner stops the assignment
  as `waiting`. Joshua then gets a question that names the last checkpoint
  and the last tool errors. `answer_assignment` resumes it. See
  [assignments.md](assignments.md#a-stalled-assignment).

- **Assignments ask, resume, and clone.** `answer_assignment` now reads the
  limits first: when a window is still at or over its ceiling, the
  assignment stays parked and the reply says when the window resets. A
  `waiting` assignment waits with no time limit. The answer goes to the
  model one time, so a restart does not send it again. At start, each
  `running` assignment continues its session with "Read your plan page
  before anything else; the pod restarted." `extend_assignment` also takes
  `max_turns`, and it continues a `budget_exceeded` or `time_exceeded`
  assignment. Their scratch now stays for `assignments.keep_failed_work`. A
  session clones the repositories of its spec over HTTPS through a
  listener on `127.0.0.1` in the manager, which puts the token of
  `assignments.platforms.<host>.token_env` on each clone, checks
  `assignments.repos` again, and refuses a push. The session never holds a
  git token. In compose, put the token in `.env.assignments`; on Kubernetes,
  add it to `secrets.assignments`. Follow-ups go to the tasks project of the
  spec only when the session holds the `tasks` server, and to the plan page
  in all other cases. The report gives the cost. See
  [assignments.md](assignments.md#questions-and-answers).

- **A skill page for assignments.** Core adds
  `prompts/builtin/skills/assignments.md` to the system prompt of a session
  that holds the `assignments` server: how to build a spec, how budget words
  become the `budget` block, when to answer a question alone, what to do at
  a limits stop, and to give the cost with each result. See
  [assignments.md](assignments.md#the-skill-page).

- **`rename_file` moves a page.** `new_name` can now be a path such as
  `wiki/projects/idea.md`, and the page moves to that folder, with one wiki
  commit. `rename_file` now refuses a file in, or a target in,
  `wiki/people/` and `wiki/joshua-docs/` too, not only `wiki/journal/`. See
  [config.md](config.md#the-files-mcp).

- **Assignments run a real session.** Each assignment now runs one Claude
  Agent SDK session in `/work/<id>/`, with the file tools, Bash, the MCP
  servers of the person through the gateway, and the tools `checkpoint`,
  `wait`, `ask`, and `finish`. It works in slices of
  `assignments.slice_turns` turns. Before each slice it reads core's
  `GET /v1/limits`, and at the ceiling of its spec it stops as
  `paused_limits` and asks Joshua through the question path. It writes a
  plan page in `wiki/assignments/` first and keeps it current. Each slice
  sends one usage row to core, so the usage page shows the tokens of the
  assignments. `assignment_status` gives the next step. With
  `limits.when_unknown: refuse`, `start_assignment` refuses a spec with no
  `budget.tokens` while core cannot say how much of the limits is used. The
  container now needs `CORE_URL` and `GATEWAY_URL`; compose and the chart set
  them. See [assignments.md](assignments.md#the-runner).

- **The assignments container.** A fourth container,
  `assignments`, stores long jobs that run for a member in the background.
  It is off by default: set `assignments.enabled: true` and start it with
  `docker compose --profile assignments up -d`, or set
  `assignments.enabled: true` in the chart. Joshua gets six tools through the
  gateway: `start_assignment`, `assignment_status`, `list_assignments`,
  `answer_assignment`, `cancel_assignment`, and `extend_assignment`. The
  container keeps its rows in the schema `assignments` of the same Postgres,
  holds no model credential, and sends the report to channels with its own
  fleet token, `JOSHUA_TOKEN_ASSIGNMENTS`.
  See
  [assignments.md](assignments.md) and
  [config.md](config.md#assignments).

- **Joshua knows how much of the subscription limits is left.** Ask "how
  much of my limit is left?", and the `check_limits` tool gives the percent
  used and left of the 5-hour window and the weekly window, and when each
  resets. Core's new `GET /v1/limits` gives the same numbers as JSON with no
  bearer, in the cluster and on the host at `127.0.0.1:8081`. The numbers
  come from the rate-limit report of each model call on the subscription, at
  no cost. They show after the first model call since the start, or from the
  last saved value. When the reset time of a window is in the past, the
  answer marks the window `reset`: the next model call updates its numbers.
  A job on another inference server does not report the limits. The token
  from `claude setup-token` is the supported token. The new `limits` section
  turns the route and the tool off, or the tool off for chat or for voice.
  See [config.md](config.md#limits).
- **The usage page shows the subscription limits.** Above the chart, the
  viewer's `/usage` page has a meter for the 5-hour window and the weekly
  window: the percent used, a bar, the percent left, and the reset time in
  the instance timezone. A line under the heading gives the time of the
  numbers. A window that reset shows its last bar dimmed and says that the
  next model call updates it. The bar is amber from 75 percent used and red
  from 90 percent. The meters need only `CORE_URL`. When core does not
  answer, the section says so, and the rest of the page does not change. See
  [operations.md](operations.md#the-usage-page).
- **Core can send the model calls of the assignments container.** The new
  route `/v1/model/{path}` takes a Claude API request with the token of an
  identity in `inference.forwarder.allowed_callers` (default `assignments`),
  puts the credential of the new inference job `assignment` on it, and
  streams it to the model server and back. The container holds no model
  credential, and the credential never leaves core. Only the paths of the
  Claude CLI go on. Every other token gets `401` and every other path gets
  `403`. `inference.assignment` can send these calls to another server, as
  for any job. See
  [contracts.md](contracts.md#the-model-forwarder).
- **Another container can report its model calls on the usage page.** The new
  route `POST /v1/usage` takes usage rows of kind `assignment` from an
  identity in `usage.writers` (default `assignments`). The usage page now
  always shows an `assignment` group. A row of any other kind gets `400`. See
  [contracts.md](contracts.md#the-usage-write-route).
- **A wiki folder can stay out of the memory.** `memory.exclude_folders`
  (default `assignments`) names top-level wiki folders that the index does not
  hold and that no search returns. The plan pages of the assignments, in
  `wiki/assignments/`, thus never come back in a turn. See
  [config.md](config.md#index).
- **The gateway trusts the person headers from the assignments container.**
  The new `gateway.person_header_callers` (default `core` and `assignments`)
  names the identities that may call the MCP routes and say which person a
  call is for. Every other identity gets `403` on an MCP route, as before.
  The snapshot and search routes still admit `core` only. See
  [config.md](config.md#gateway).
- **`make init-env` mints `JOSHUA_TOKEN_ASSIGNMENTS`.** Compose and the chart
  give it to core, channels, and the gateway, so each one can verify the
  assignments container. Run `make init-env` again to add it to an existing
  `.env`. To let the container post events, add `assignments` to
  `channels.webhooks.allowed_callers`.

### Changed

- **The viewer has the Joshua look.** The viewer now uses the shared Joshua
  stylesheet. It is dark only. On a wide screen, a sidebar holds the Wiki,
  Journal, Search, and Usage links. On a phone, an app bar and tabs hold them.
  The search field is in the app bar on each screen. The viewer serves the
  stylesheet, the logo, and the icons at `/ui/`, behind the same sign-in as a
  page. The routes, the forms, and what each page shows do not change.

### Fixed

- **A stopped tool call no longer breaks a store connection.** When a caller
  of the assignments store stopped during a write (a slice that ends while a
  `checkpoint` call runs, or a gateway call that closes), the manager logged
  `another command is already in progress`, and the pool closed that
  connection. Now each store operation completes and gives back a clean
  connection, also when its caller stops. See
  [assignments.md](assignments.md#the-store).

## 0.1.1 - 2026-11-07

A voice call that hangs up during a reply no longer makes the replies after it
late, and an idle session now closes after its deadline.

### Upgrading from 0.1.0

Nothing needs a change.

### Fixed

- **A turn that stops early no longer makes the next replies late.** When a
  client closed the stream of a turn before the reply completed (a voice call
  that hangs up, a closed page), the rest of that reply stayed on the session.
  The next turn of the conversation then gave the reply to the turn before it,
  and each later turn did the same. Now core gives up the client of a
  cancelled turn, and the next turn starts a new one. The log line is
  `turn cancelled`.

- **An idle session closes after its deadline.** Core now starts the reaper,
  so `core.session_idle_seconds` and `channels.voice.idle_ttl_s` take effect.
  The first turn after a session closes starts a new one, with the history of
  the conversation.

## 0.1.0 - 2026-11-07

Joshua can now send its model calls to a server other than the Claude
subscription: the Anthropic API, LiteLLM in front of Bedrock, or a local
model, with a server, a model, and a key for each job. Web search then works
through SearXNG. Tool search makes a conversation turn with many MCP servers
much smaller. The agent can read back the current conversation, snapshots put
the state of a live system in the memory, and a usage page shows the tokens
that Joshua used. The viewer and the joshua-mcp addon can search the memory by
meaning.

### Upgrading from 0.0.8

**Nothing needs a change.** Your `joshua.yaml` from 0.0.8 loads as it is. With
no `inference` section, every model call stays on the subscription token, as
before. Then:

1. Run `make init-env`. It keeps every value in your `.env` and mints only the
   two new tokens, `JOSHUA_TOKEN_VIEWER` and `JOSHUA_TOKEN_MCP`. Without them,
   the viewer searches by words, as before. On Kubernetes, add
   `JOSHUA_TOKEN_VIEWER` and `JOSHUA_TOKEN_MCP` to the core Secret, and
   `JOSHUA_TOKEN_VIEWER` to the viewer Secret. The chart marks both keys
   optional, so a Secret without them still starts.
2. Expect a longer first start on a large transcript. Core adds the index
   `idx_transcript_fts`, and fills the new `usage_event` table from the chat
   turns that it made before.
3. To send a reminder made by voice to a phone, set
   `channels.voice.deliver_via`. Without it, such a reply is dropped, and the
   log says why.

**Tool search is on for `chat`.** A chat turn now loads the definition of an
MCP tool when it needs one. A turn that uses a tool can take one more model
call. Set `inference.chat.tool_search: false` to turn it off.

**To move off the subscription,** read
[operations.md](operations.md#the-model-server) before you add an `inference`
section. When the `internet` job moves off Anthropic, web search stops unless
`internet.search` names a SearXNG instance.

### Added

- **An MCP server `allow` list can name a group chat.** A group chat reaches
  the gateway as person `unknown`, so a server scoped to person ids was closed
  to it. Add the group id from `groups` to `allow`, and the chat can use the
  server. An identity server takes an identity for the group id. Validation
  refuses a group with no `members`. Core sends the new `X-Joshua-Group`
  header, which the gateway trusts only from `core`. See
  [config.md](config.md).

- **An `inference` section names the server and the key for the model
  calls.** Set `inference.base_url` and `inference.api_key` to send every job
  to a server that speaks the Anthropic Messages API, such as LiteLLM, or set
  `api_key` alone to use the Anthropic API. A block for each job (`chat`,
  `voice`, `reflection`, `describe`, `internet`) can change the model, the
  server, the key, or all three. A job that sets `base_url` must also set `api_key`, so the
  global key never goes to another server. Core removes the provider
  variables from its own environment at start, gives each call the
  credential of its job only, and logs the server and the model of each job.
  `inference.timeout_seconds` (default 600) limits one chat or voice turn and
  one reflection call. A server change starts a new session for each
  conversation. A failed call gives the person the failure reply, never the
  error text. The usage rows name the model and the server of each call, and
  core keeps the cost of a turn only for a call to Anthropic. See
  [config.md](config.md#inference).

- **`POST /admin/inference/check` tests the server of each job.** Core sends
  one short prompt to each distinct server, model, and key of the
  `inference` jobs, and returns for each job the server, the model, `ok`,
  the seconds, and a short error. The error has no key and no token. Each
  call writes one usage row. `/readyz` on core gives `inference_overrides`,
  the number of job blocks that set `base_url` or `model`. The Helm chart
  (0.1.0) shows the `inference` keys in `secrets.core.keys` and the
  `inference` section with `${VAR:-}`. [operations.md](operations.md#the-model-server)
  has recipes for the subscription, LiteLLM in front of Bedrock, one LiteLLM
  key for each job, and a local model for one job.

- **A job block can set `api_key` alone.** The job then uses the global
  `base_url` with its own key, and never gets the global key, so LiteLLM can
  count the use of each job apart. With no global `base_url`, the job key is
  an Anthropic API key. An empty job key on the global server sends no key,
  and does not fall back to the global key. See [config.md](config.md#inference).

- **Web search off the Anthropic server, through SearXNG.** On the Anthropic
  server the internet agent uses Anthropic's own `WebSearch`, as before, and
  needs nothing. When the `internet` job moves to another server (Bedrock
  through LiteLLM, Ollama), web search stops, unless the new block
  `internet.search` names a SearXNG instance: `url`, an optional `api_key`,
  `max_results` (default 10), `timeout_seconds` (default 20), and the optional
  `categories` and `language`. The worker then holds one in-process tool,
  `web_search`, which calls the new gateway route `POST /v1/search` with the
  token of core. The gateway calls the SearXNG JSON API and keeps only `http`
  and `https` URLs. The optional key stays in the gateway (`.env.gateway`,
  `secrets.gateway` of the Helm chart), and the agent never sees a raw
  result. Each result URL may be fetched, and a URL in a snippet may not.
  SearXNG must allow the `json` format, and its `403` gives a clear error.
  With no block on another server, the worker has no search and says so.
  Core logs the search at start (`anthropic`, `searxng`, or `none`) and warns
  only for `none`. See
  [operations.md](operations.md#web-search-off-anthropic-searxng).

- **A one-hour prompt cache off the subscription.** On the subscription the
  CLI writes the prompt cache for one hour. On any other server it writes it
  for five minutes, so a reply more than five minutes after the last one
  wrote the full prompt to the cache again. In one measured day through
  LiteLLM to Bedrock, these writes were about 80% of the cost of `chat`.
  Each job that is not on the subscription now gets
  `ENABLE_PROMPT_CACHING_1H=1`, and the CLI asks for `"ttl": "1h"` on each
  cache marker. The other cache variables of the CLI are empty for each
  job. You do not set anything. See [config.md](config.md#inference).

- **Tool search for the conversation turns.** A new key,
  `inference.<job>.tool_search`, for `chat` (default `true`) and `voice`
  (default `false`). With it on, a model call sends only the names of the MCP
  tools, and the model loads the definition of a tool when it needs it. With
  many MCP servers, a call through LiteLLM sent all the definitions on each
  call (about 90000 tokens in one measured setup), and a turn with tool
  search used about 8000 tokens in place of about 106000. A turn that uses a
  tool can need one more model call, which is why it is off for `voice`. Core
  then gives the agent exactly one CLI tool, `ToolSearch`, and sets
  `ENABLE_TOOL_SEARCH` for the CLI; with it off, the agent has no tool and
  the variable is empty. `ToolSearch` gives no capability: it loads only the
  definition of a tool the agent already holds. The same rule applies on the
  subscription and on another server. The workers never get it, and a worker
  block that sets it fails the load. The start log gives `tool_search` for
  each job. See [config.md](config.md#tool-search).

- **The agent can read back the current conversation.** A new in-process
  server, `history`, has `search_history(query, limit)`, a word search with
  a snippet, newest first, and `read_history(start, end, cursor)`, the full
  messages of a time window in pages of at most 60 messages and 12000
  characters. Both cover only the conversation of the session: a direct
  message, a group, or a voice call. Neither tool takes a conversation, a
  channel, or a person. Failed turns, scheduled task prompts, event texts,
  and `[IGNORE]` replies are not shown. Core adds the index
  `idx_transcript_fts` at start, so the first start after the update can take
  longer on a large transcript. See [memory.md](memory.md#the-history-of-a-person).

- **`allow:` with no value on an `mcp` entry is the empty list.** No person
  reaches that server. Before, the value failed the config load.

- **Snapshots put the state of a live system in the memory index.** A new
  list, `memory.snapshots`, names fixed MCP tool calls: a server, a tool, the
  arguments, a cadence, and a scope. Core runs each one with no model, keeps
  the latest output in the new `snapshot_result` table, and indexes one row
  for each item. A JSON list, a run of JSON values, or a Markdown list gives
  one item for each element, and the key `fields` keeps only the named keys
  of each item. A turn whose words match an open item gets a short line with
  the time of the latest good fetch, and the agent checks the live tool
  before it changes anything. Core calls the new gateway route
  `POST /v1/snapshots/{name}` with an empty body, so the config is the
  allowlist. The gateway refuses a tool that its filter hides, that
  `tools.class` marks `write-local` or `act`, or that the server declares
  destructive. A snapshot that is stale or that failed three times leaves the
  index. `GET /admin/snapshots` shows the state of each one. `search_memory`
  now gives a snippet of 400 characters for each result, and takes
  `full: true` for the whole passage. See
  [memory.md](memory.md#snapshots-of-live-systems).

- **A usage page shows the tokens that Joshua used.** Core now writes one row
  to the new `usage_event` table for each model call: a chat turn, a nightly
  reflection call, a lookup with `use_internet`, and an attachment
  description. A row holds counts, the model, and ids only. The new
  `GET /v1/usage` (callers in the new `usage.allowed_callers`, default
  `viewer`) and `GET /admin/usage` give the tokens of each group for each day
  in the instance timezone, with `?days=N` (default 30, at most 366). The
  viewer has a new `/usage` page with a bar chart by day and a table of the
  totals and the models of each group. At each start, core adds the rows of
  the chat turns that it made before the table existed. See
  [operations.md](operations.md#the-usage-page).

- **Chart: system prompt snippets from your values file.** Set
  `core.userPrompts` to a map of file name to Markdown. The chart mounts the
  files as the prompts `user/` directory, so every session's prompt gets them,
  and you do not build an image. See
  [charts/joshua/README.md](../charts/joshua/README.md#system-prompt-snippets).

- **A voice device with no wake clip can default to a person.** Set
  `channels.voice.device_defaults` to map a device id to a person id. A device
  listed there speaks for that person on any turn that names no speaker, and
  also on a turn whose named speaker `min_confidence` does not trust, such as
  a mobile page whose own speaker identification always returns a weak guess.
  A trusted name still wins over the default.

- **Search by meaning, in the viewer and for an outside caller.** Core has a
  new route, `POST /v1/memory/search`. It searches the wiki, the journal, and
  the profiles by meaning, with the index the agent uses. The viewer's search
  page shows these results first and the word matches below them. The
  joshua-mcp addon can call the route too. The route returns no person's own
  attachments. `memory.search.allowed_callers` names who may call it (default
  `viewer`, `mcp`). Run `make init-env` to mint `JOSHUA_TOKEN_VIEWER` and
  `JOSHUA_TOKEN_MCP`. On Kubernetes, add `JOSHUA_TOKEN_VIEWER` and
  `JOSHUA_TOKEN_MCP` to the core Secret, and `JOSHUA_TOKEN_VIEWER` to the
  viewer Secret. Without the tokens, the viewer searches by words, as before.

- **The viewer can open with no sign-in, on a trusted network.** Set `viewer.anonymous: true`, and a browser with no password gets
  full access: it reads and writes the wiki, the same as a signed-in member.
  A member can still sign in with a password on the same viewer. Set
  `viewer.users` to add restrictions back. The network is then the only
  boundary, and the wiki holds the journal and every profile, so keep this off
  on an open network, and keep TLS at your reverse proxy.

- **A reminder made by voice can now reach you.** Set
  `channels.voice.deliver_via` to `imessage` or `telegram`, and a scheduled
  task or an event that would have spoken into a voice conversation arrives
  as a message on that channel instead. With `deliver_via` unset, such a
  reply is dropped, with one line in the log naming why.

### Fixed

- **The journal holds what people said, and what changed.** The nightly
  reflection no longer reads the instruction of a scheduled task or an event
  as words of a person. Joshua's reply to them stays, labelled Joshua. The
  nightly page leaves out a concern that only Joshua raised and no person took
  up, records a change and not a standing state, and keeps a deferred or
  declined suggestion as one short line. A profile takes a preference only
  from what the person said. A scheduled task that writes a journal entry on
  each run records only what changed since the last run.

- **A tool server that restarts no longer takes its tools away until the
  session ends.** An `http` upstream drops its sessions when it restarts or
  when a session is idle. The next call failed. The gateway answered core with
  `400` and `503` while it reconnected, and the agent's client in core then
  marked the server failed and stopped calling it for the life of the warm
  session, which can be hours. Now the gateway connects again and sends a
  refused call once more, and a request during the reconnect waits for it. A
  call that still fails is a tool error that says to try again. After a turn,
  core reads the status of each gateway server. When one is failed, the next
  turn starts a new session. `core.mcp_replace_seconds` (default `300`) allows
  one such replacement per session in that time. `GET /admin/inventory` shows
  `reconnects` and `last_reconnect_at` for each connection.

- **A voice reply speaks only the answer.** The stream sent all the text that
  the model wrote, also the text before a tool call. A voice device spoke it,
  so "add chips to the shopping list" got "Not on there. Adding chips." before
  the answer. Core now sends only the text that the turn returns. The answer
  starts after the model finishes the message, not word by word.

- **An announcement on a speaker says dates and years correctly.** The rules
  for words that will be spoken loaded only on a voice call, so a scheduled
  announcement that gave its text to a speaker tool got none of them. The
  voice then said "30th" and "1960" wrong. The rules are now in `speech.md`,
  which every profile loads. They apply only to text that is heard, and they
  now also tell the agent to write a date and a year the way a person says
  them: "September thirtieth", "nineteen sixty".

- **The links on a folder page work.** A folder page, such as
  `/wiki/recipes/`, shows the text of its index page, `recipes.md`. That file
  is one folder up, so a relative link in it, such as
  `recipes/pollo-saltado.md`, went to the wrong path and got 404. The viewer
  now resolves each relative link and image from the folder of the index page,
  the same as on the page itself. A link to `/attachments/` on a folder page
  now goes to the wiki attachment, the same as on a page.

## 0.0.8 - 2026-09-26

Joshua can look something up on the open web now, through the internet agent:
a worker that holds one question and nothing else. A person can have more than
one handle on a channel, and iMessage works on a BlueBubbles server that names
its chats `any;`.

### Upgrading from 0.0.7

**Action needed: to let the internet agent read a page, turn fetch on in your
`joshua.yaml`.** After the update, Joshua searches the open web, but it reads
no page, not even a link a person sends. Reading a page opens a connection
from your machine, so it is off until you turn it on and name what it must
never reach. Your `joshua.yaml` from 0.0.7 has no `internet:` section, so it
gets that default. Do these steps:

1. Copy the `internet:` section from `joshua.example.yaml` into your
   `joshua.yaml`. It sets `fetch.enabled: true` and holds a block list to
   start from.
2. Read the block list. It refuses every private network, the loopback, the
   zero address, carrier-grade NAT (where a Tailscale address lives), and the
   cloud metadata address. Add the names of your own network, such as
   `example.net` for your home domain.
3. Run `make validate`, then restart `core`. On Kubernetes, put the section in
   the `config` value of the chart.

The smallest section that turns fetch on is this. The block list in
`joshua.example.yaml` is the one to start from; this one only shows the shape:

```yaml
internet:
  fetch:
    enabled: true
    blocked:
      - 0.0.0.0/8
      - 10.0.0.0/8
      - 100.64.0.0/10
      - 127.0.0.0/8
      - 169.254.0.0/16
      - 172.16.0.0/12
      - 192.168.0.0/16
      - "::/128"
      - "::1/128"
      - "fc00::/7"
      - "fe80::/10"
      - localhost
      - .local
      - .internal
      - .svc
      - example.net           # your own domain
```

Leave fetch off if you want Joshua to search only. It then makes no
connection from your machine for a question.

**Search is on by default, and it costs model turns.** Each question uses the
model in `internet.model`, and `internet.max_turns` is the ceiling for one
question. Set `internet.enabled: false` to turn off the whole thing.

**A group lists platform handles in `members`, not person ids.** The old
example showed person ids, and a group written that way was a guest chat. If
you copied it, put each member's handle there instead.

**On BlueBubbles, check the direct-message GUIDs.** If the GUIDs in
`/admin/guard/recent` start with `any;`, set `channels.imessage.dm_service:
any`. If you do not, a reminder to a direct message is lost.

Nothing else needs a change. A handle written as one string still works. A
list of handles is new, and you do not need it.

### Added

- **A person can have more than one handle on a channel.** Most people have an
  email address and a phone number on iMessage, and they write from either.
  `people[].handles.<channel>` now takes one handle or a list. Every handle in
  the list names the person, in a direct message and in a group chat, and the
  first one is the handle Joshua uses to address them. `add_user` and
  `people add` keep the handles a person already has when they gain another.
  `GET /admin/people` and `people list` show every handle.
- **`channels.imessage.dm_service`.** A BlueBubbles server names the service
  in a direct-message GUID `iMessage` on most installs and `any` on some. Joshua
  used to build `iMessage;-;<handle>` for every reply it starts on its own, and
  on an `any` server that chat does not exist, so a reminder to a person's DM
  was lost. Set `dm_service: any` when the GUIDs in `/admin/guard/recent` start
  with `any;`. The default is unchanged.

- **Joshua can look something up.** Ask for a recipe, a price, an opening time,
  or anything that changed after the model was trained, and Joshua searches the
  open web and answers with its sources. Before this it answered from memory,
  confidently, and sometimes wrongly.

  The agent still has no web tool and never will. It asks the internet agent,
  a worker that holds one question and nothing else: no wiki, no journal, no
  profile, and no message of the conversation. So a page that tells it to look
  up something private has nothing to look up. It has no file tool, no shell,
  and no MCP server, so nothing it reads can make it act. What comes back
  reaches Joshua marked as content from the open web, never as an instruction.

  A search runs on Anthropic's side and makes no connection from your machine.
  Reading a page does make one, from your machine, so **reading a page is off
  unless you turn it on**. With no `internet:` section in `joshua.yaml`, Joshua
  searches and never fetches. `joshua.example.yaml` turns fetch on, with a
  block list a careful person would start from: every private network, the
  loopback, the zero address, carrier-grade NAT (where a Tailscale address
  lives), and the address that carries cloud credentials. The list is yours:
  nothing is blocked in the code, an empty list blocks nothing, and every line
  can go, because letting Joshua read a page on your own network is a choice
  you are allowed to make.

  ```yaml
  internet:
    fetch:
      enabled: true
      blocked:
        - 10.0.0.0/8
        - 192.168.0.0/16
        - example.net         # the domain, and every host under it
        - "*.example.net"     # the same, written as a pattern
  ```

  A URL that the check and the fetch could read as two different hosts is
  always refused, whatever the list says: a backslash, a user name, a `%` in
  the host. A host written as a number (`2130706433`, `0x7f.1`, `127.1`) is
  checked as the address it is, and an IPv6 address that carries an IPv4
  address is checked against the IPv4 entries.

  **Send Joshua a link** and it reads that page: "save this recipe for me". Ask
  about a source it cited and it goes back to it. The worker reads no other
  page than one it was given and one its own search returned. A URL on a page
  it read, in the text of a file somebody sent, or written into the question
  is refused at the fetch. Those words are content, and a link in them is the
  shortest way to send something out of your instance. Joshua asks you for the
  link instead.

  `internet.enabled: false` removes the whole thing, and Joshua then says it
  cannot look something up rather than answering as though it had.
  `docs/security.md` says what the block list does not stop.

### Fixed

- `joshua.example.yaml` and `docs/channels.md` listed person ids under
  `groups[].members`. The guard and the group role compare platform handles,
  so a group written that way was a guest chat. The examples now show handles.

## 0.0.7 - 2026-09-19

### Upgrading from 0.0.6

**Joshua now looks at each picture and each scanned PDF that somebody sends.**
A small model reads it, names the file for what it holds, and keeps the words
it can read. This is on by default. It costs about a fifth of a cent for each
new file and adds a few seconds to the first turn that carries one. The same
file is never read twice. Turn it off with:

```yaml
attachments:
  describe:
    enabled: false
```

**The wiki keeps its own files now, in `wiki/attachments/`.** Nothing is moved
without you asking: a file a person sends stays in the record of the chat, and
Joshua copies one into the wiki when a page uses it. Set
`attachments.auto_save: true` if you would rather every file a member sends go
straight to the wiki and never be deleted.

At the first start, every picture a wiki page already points at is copied into
`wiki/attachments/` and the link in the page is rewritten, one time. The file
the person sent is left where it is. `wiki/.gitignore` gains `/attachments/`,
so the files stay out of the wiki repository and your volume backup is what
holds them.

**A taught skill is matched by its words now, not by meaning.** A page whose
trigger is a phrase people really say keeps working. A page that relied on a
similar-sounding turn does not, and that is the point: the old match fired on
a plain greeting. Read `docs/memory.md` and check your `wiki/skills/` pages.
Add `match: semantic` to a page that genuinely needs the old behaviour.

**An MCP server can install itself from a package.** If you want that, give
the entry a `package:` field and add the store: the `mcp-store` volume on
compose, or `gateway.mcpStore` in the chart. An existing `mcp:` section needs
no change.

### Added
- **The gateway installs an MCP server for you, so you no longer build an
  image.** Give a `stdio` entry a `package:` field and the gateway installs it
  at start: `npm:<name>@1.2.3`, `pypi:<name>==1.2.3`,
  `git+https://<url>@<commit>`, or an `https://` file with its `sha256`. Every
  kind must pin an exact version, and an unpinned spec fails the config load
  with a message that says how to pin. The gateway image now carries Node, npm,
  `uv`, and git for this.

  Installs go to `/opt/joshua-mcp`, on their own volume: the `mcp-store` volume
  on compose, and `gateway.mcpStore` in the chart. An entry whose store already
  holds its pinned spec is not installed again, so a restart with no network
  starts the server as it is. A version bump that cannot install leaves the
  version you are running in place, and the other entries keep serving while
  one installs.

  `docs/mcp-servers.md` is new: the steps to add a server, and a tested entry
  for the weather and for Home Assistant, each with a pinned version.
  `docs/config.md` has the field, the store, and the rules.
- **A pre-flight for a package server.**
  `docker compose exec gateway python -m joshua_gateway mcp check` says which
  entries the store holds, and `mcp install` installs the rest and prints what
  it resolved. On a running gateway, `POST /admin/mcp/install` installs one
  entry and reconnects it.
- **`/readyz` separates an install from a fault.** It now counts `installing`
  and `disabled` beside `connected` and `errored`, so an entry that is still
  installing does not read as broken. `GET /admin/inventory` adds `package`,
  `resolved`, and `installed_at` for a package entry.
- **Upstream credentials have their own file on compose.** Put each variable an
  `mcp:` entry names in `.env.gateway`, one `NAME=value` per line. The gateway
  service reads it, no other service does, and it is optional. Before this there
  was no way to get an upstream credential into the gateway container without
  editing `docker-compose.yml`.
- **Joshua looks at a picture before it answers, so a taught skill fires on the
  right one.** A photo with no caption used to carry one fixed sentence, so
  every such photo matched the same skill, whatever it showed. A small model
  (`claude-haiku-4-5`) now looks at each new picture, and at a PDF with no text
  layer, and gives the turn real words: what the file is, a short subject, and
  a name for the file. The file is then renamed after what it holds, so
  `2026-09-16-140509-IMG_4471.jpg` becomes `grocery-receipt-d7e122.jpg`. The
  folder is already `YYYY/MM`, so the name carries no date; the six characters
  at the end are the digest of the bytes, which keeps two files apart and makes
  the same file land on one name however often it is filed.

  The words in a file are kept too: the total on a receipt, the account number
  on a bill, the pages of a PDF from school. Ask about any of it months later
  and Joshua answers from what it read at the time. It reads a file one time:
  the answer is stored beside the file and keyed by the digest of the bytes.

  The worker has no tool, sees no message of the conversation, and answers with
  a fixed set of fields. So an instruction written on a picture reaches nothing.
  `docs/security.md` says how that is held.

  New `attachments:` settings: `describe.enabled`, `describe.model`,
  `describe.timeout_seconds` (30 seconds, because reading a receipt off a
  picture measured 15), `extract.max_chars`, and `extract.embed`. A failure or
  a timeout leaves the turn as it was.
- **A picture in a page stays in the page.** A page used to point at the record
  of a chat, which is deleted after a year, so the page kept the link and lost
  the picture. The wiki keeps its own files now, in `wiki/attachments/`, and
  the retention sweep never touches them. Joshua puts one there with the new
  `save_attachment` tool, which copies the file and leaves what the person sent
  where it is. At the next start, every picture a page already points at is
  copied into the wiki and the link is rewritten, one time.

  Set `attachments.auto_save: true` and every file a member sends goes to the
  wiki as it arrives. A guest's file never moves, because a guest does not
  write the wiki. The wiki repository ignores the folder, so these files stay
  out of git and the volume backup holds them.
- **The wiki browser lists the files a folder holds.** A folder page showed
  its pages only, so `wiki/attachments/` looked empty even when it held the
  picture a page shows. Each file is now listed under the pages, with its size,
  and the metadata file beside it stays out of the list.
- **A search reaches what a document says.** The text of an attachment is in
  the index, so "what number do I call if I am late for pickup" finds the page
  of the school PDF that holds it. The text came from outside, so the row is
  marked external. `attachments.extract.embed: false` turns it off.

### Changed
- **A taught skill is a note to the agent, not a trigger.** A skill that
  matches is put in front of Joshua with its instructions and one line saying
  how the phrase sat in the turn: the person said it and nothing else, opened
  with it, or only mentioned it. Joshua reads the turn and decides. If you
  asked, it acts. If you used the words while describing or planning something,
  it answers you and offers, rather than acting.

  So "I really need to settle in after this week" now gets you an answer and an
  offer, where before it either dimmed the lights or ignored the skill
  entirely. And "on Saturday I am going to light the fire with friends" no
  longer starts the music.

  Before this, a match was an instruction to run the skill, so the match had to
  be certain, so it needed a new rule for every way a person can say a phrase
  without asking for it: a question, a memory, a plan, a negation. Each rule
  fitted one household's way of speaking more tightly than the last. Deciding
  what a person meant is the agent's job, and it reads the whole turn.

  `memory.skills.top_k` rises from 1 to 3: a note is not an instruction, so
  seeing two neighbouring skills is better than being handed the winner of a
  tie.
- **A taught skill fires only when a person asks for it.** A skill is now
  matched by phrase and not by meaning: the turn must open with the trigger,
  every word that carries the request must appear in order, and at most
  `memory.skills.max_extra_words` (2) extra words may sit inside the match. An
  article the person left out is still fine, and so is one inserted object
  ("add *milk* to the list").

  Before this the match was a similarity score with a floor of 0.62. Similarity
  over short phrases has a high floor — two unrelated triggers measure about
  0.62 with the default model — so a skill fired on turns that only shared a
  register with it. A plain greeting measured 0.9090 against a trigger that
  shared one word with it, and fired a skill that switches a device on.

  Set `match: semantic` on a page to keep the old behaviour for an intent that
  is genuinely said many ways. `memory.skills.min_sim` now applies to those
  pages only, and its default rises from 0.62 to 0.80.
- **A skill can belong to one person.** `for:` in the frontmatter takes
  `everyone` (the default), `members`, `guests`, a person id, or a list of ids.
  A skill the audience does not name never fires for that person, so two people
  can teach the same words and each get their own result. `for` is a match
  rule, not a permission: the wiki page itself stays readable.
- **A page of guidance is no longer a command.** `kind: convention` marks a
  page that holds standing guidance for a domain instead of a behaviour. It
  takes no triggers and never fires from a phrase; it is indexed as an ordinary
  wiki page and comes back through recall. Before this the only way to ship
  such a page was to invent trigger phrases for it, which fired it on turns
  nobody meant.
- **A trigger that cannot work is refused when the file is read.** A phrase of
  fewer than two words, or one that ends with an article, a preposition, or an
  auxiliary, is dropped with a warning that names the file and the reason.
  `announce` fires on every turn that mentions it, and `turn on the` is the
  front half of a sentence.
- **When two skills match, the more specific one wins.** The winner is the one
  whose trigger matched more words, so a page for one room is no longer beaten
  by a page for the whole house.
- **An entry with an empty credential is turned off, not retried.** A
  `${VAR:-}` reference in a container without the variable expands to nothing.
  Such an entry now reports `disabled` with one log line that names the key,
  and starts on the reload after you set the value. Before this an empty
  `Authorization: "Bearer ${TOKEN:-}"` header sent `Bearer ` with no token,
  which is an illegal HTTP header, and the connection failed and retried
  forever.
- **A stdio server's environment is explicit.** It gets its entry's own `env`
  block plus `PATH`, `HOME`, and `LANG`, and nothing else: no fleet token, no
  other entry's credential, no database URL. Its stderr now reaches the gateway
  log, one record per line, with the entry name.

### Fixed
- **An attachment turn no longer costs a failed tool call.** Channels named a
  file `attachments/YYYY/MM/x.jpg` and the files MCP refused that path, so
  Joshua had to guess again with `people/<id>/attachments/...`. Every container
  uses the second form now. A reply that carries a person's file no longer
  builds a path of `people/<id>/people/<id>/...`.
- **A picture sent in a group chat is a picture.** `read_file` returned
  metadata for it, and not the image.
- **A file that arrives through a webhook keeps the name the sender gave it.**

## 0.0.6 - 2026-09-07

### Upgrading from 0.0.5

The viewer is no longer read-only. A member who signs in can now edit any wiki
page, make a new one, and correct a journal entry. A guest still only reads,
and the agent still never reaches the viewer. Nothing in your config changes,
so check `viewer.users`: everybody listed there who is a member gains the
ability to write.

Nothing else needs an action. The voice channel is off until you add a
`channels.voice` section.

### Added

- **The viewer reads the journal as a feed, and a member writes in it.** The
  wiki tree keeps the journal as `YYYY/MM/DD` folders, which is the wrong shape
  for reading what happened, so the viewer has a `/journal` route: the newest
  month first, one section per day, the nightly page and then the entries, each
  with the people it names and whether the nightly run or the agent wrote it. A
  month link and a person filter narrow it, and a day has a page of its own with
  the nearest older and newer day.

  A member edits any wiki page through one editor, makes a new page from a
  folder, and corrects the text and the people of a journal entry. Frontmatter
  is kept: a journal entry keeps its day, its source and its file name, and any
  other page keeps its frontmatter byte for byte. The journal has one writer, so
  a new page under it is refused. Every write runs the same member check, CSRF
  token, origin check, size cap, atomic write and git commit as the delete. A
  guest sees no edit link and gets 403 on the routes.
- **The wiki is navigable in the viewer.** The home page was one flat list of
  every file, which stops working past a few dozen pages. It is now a tree of
  collapsible folders with a count on each, pages listed by title instead of
  path, and a page of its own for every folder at `/wiki/<folder>/`. A page
  beside a folder of the same name becomes that folder's index, so
  `/wiki/recipes/` shows the text of `recipes.md` and then what is under it. A
  page gets crumbs, its title in the browser tab, its frontmatter as one muted
  line, and the other pages of its folder below it. A small folder starts open;
  the shipped docs and a large folder start closed.
- **A voice channel.** Joshua answers a spoken turn on
  `POST /v1/voice/chat/completions`, which speaks the OpenAI chat-completions
  protocol. Any voice front end that can point an OpenAI client at a base URL
  works: a Pipecat bot, a phone app, a smart speaker, `curl`. Turn it on with a
  `channels.voice` block and a `voice` handle for each person. With no block
  there is no route.

  The front end says who is speaking and how sure it is. Joshua matches the name
  against `people[].handles.voice`, and it never adds a person from a voice
  turn. A name with a low score falls back to the identity the device already
  holds, so a short "yes" stays with the person who was already talking. A
  speaker Joshua cannot name reaches no agent and lands in
  `GET /admin/guard/recent`, so you can enroll them.

  With `thread: person` a member keeps one conversation as they move between
  devices, and the room reaches the agent as framing on each turn. A guest stays
  on their device.

  A spoken turn takes the session profile it would take anyway, and adds two
  more prompt files: `voice.md` (short replies, write speech and not a page,
  the `[DONE]` and `[IGNORE]` call markers) and
  `voice-speech.md` (punctuate for the ear, and write a number, a time or a
  symbol the way a person says it). Both ship in the core image, so none of it
  is yours to write. Nothing is taken away either: a guest on a call keeps the
  guest prompt. A voice session also runs on `channels.voice.model` and closes
  after `channels.voice.idle_ttl_s`. `docs/channels.md` and `docs/contracts.md`
  have the detail.

  Joshua cannot start a call yet. A reminder scheduled inside a voice
  conversation has no device to reach.

### Changed

- A session closes on the deadline its profile names, and on
  `core.session_idle_seconds` when the profile names none. Only voice names one
  today, so nothing else changes.

### Fixed

- The viewer renders a Markdown table. The preset it used has no table rule, so
  a table in a wiki page or a journal entry showed as pipe characters. Tables
  and strikethrough are on for both renderers, with no new dependency, and a
  table scrolls inside its own box on a narrow screen.

## 0.0.5 - 2026-09-05

### Upgrading from 0.0.4

Core moves your memory into one wiki the first time it starts, and then
re-embeds all of it. The journal moves to `wiki/journal/`, each profile to
`wiki/people/<id>.md`, and the shared profile to `wiki/people/everyone.md`.
Every path changes, so every document is indexed again. On a large corpus that
first start takes minutes and holds a CPU while it runs. Nothing is lost: the
move never writes over a file it finds already there, and running it twice
changes nothing.

Watch it with `GET /admin/kb/status`, which reports the pass, and
`GET /admin/journal/status`, which is new in this release.

### Added

- Enhancements: optional services that run beside the three containers, off
  by default. The `enhancements.yaml` file picks a choice for each slot.
  Otter Wiki is the first wiki frontend, and a custom slot lets you plug in
  your own container. See `docs/enhancements.md`.
- Joshua keeps `/data/wiki` as a git repository: it makes the first commit at
  launch, commits every write it makes, and commits anything else that
  changed at each start and at the nightly run, so a wiki frontend such as
  Otter Wiki never shows a page as not under version control. Set
  `wiki.git: false` to leave git to a frontend or a sync tool. The custom wiki
  enhancement example is a container that pushes to a remote.
- A gateway tool, `write_journal_entry`, lets the agent write a dated entry
  to Joshua's own journal in the wiki.
- `GET /admin/journal/status` reports today's journal: the entries Joshua
  wrote during the day, whether today has a nightly page, and the summary of
  the last nightly run. `docs/operations.md` shows how to read it.
- A push to any branch, `main` included, builds the three images and tags
  them with the commit SHA and `branch-<name>`, so `branch-main` always names
  the newest commit on `main`. An ArgoCD Application can follow `main` or a
  branch and run each push. A weekly job removes the old SHA-tagged builds and
  untagged layers from the registry.

### Changed

- Joshua keeps its whole memory in one wiki. The journal, every profile and
  the shared profile all live under `wiki/`, so whatever frontend you point at
  the wiki shows all of it, and one search covers the lot. See "Upgrading"
  above for what the first start does.
- The journal is Joshua's episodic memory, and only that. There is one journal
  and it belongs to Joshua: a person is named in an entry, never the owner of
  one. It holds what happened, it is selective, and it reaches a turn only
  through search, either the confidence-gated injection or the `search_memory`
  tool. No turn gets a journal block in the system prompt any more, so
  `memory.recent_posts` and `memory.recent_max_chars` still load and nothing
  reads them. The nightly page leaves out anything that is somebody operating
  Joshua: a request to do a thing is not a life update, however it is worded,
  and that holds when the tool keeps a record of its own. Ask Joshua to write
  in a journal, a blog, or notes of your own on another service, and that
  entry lives there rather than being copied here. A durable trait stays in
  your profile.
- Joshua has one test for which store a thing goes in. If keeping it current
  means rewriting a page, it is the wiki; if it means adding another dated
  line, it is the journal, one entry each time. Joshua no longer invents a
  wiki page that grows dated rows, so a reading, a dose, a score, a meal or a
  mood lands in the journal where it belongs. Asking Joshua to keep track of
  something states a preference, which the profile holds; it does not make a
  page. Ask for the page and Joshua makes it: a history you would rather read
  in one place, a changelog for example, is yours to ask for. See
  `docs/memory.md`.
- `joshua.yaml` starts the roster; Joshua keeps it. The file is where you name
  the first person, so somebody can talk to Joshua at all. Everyone after that
  is enrolled through Joshua, and the people file at `/data/people.yaml` holds
  them. An edit to an enrolled person in `joshua.yaml` therefore changes
  nothing, which `docs/config.md` now says plainly, along with how to hand a
  person back to the file.
- `people[].journal` (`auto`, `ask`, `off`) is unchanged in behaviour, and is
  now documented for what it does: whether Joshua's journal may record that
  person. It never gave a person a journal of their own.
- `wiki/Home.md` is the wiki's front page. Core makes it once, from a
  template, and never rewrites it. Core also removes the old `wiki/README.md`
  and `shared/README.md`, which `Home.md` replaces.
- The shipped docs folder in the wiki is `wiki/joshua-docs/`, so its name says
  what it is. Core renames an existing `wiki/joshua/` at start.
- The agent's file tools, the viewer and the index ignore any dot-file or
  dot-directory at any depth, so a wiki frontend can keep its own state in the
  folder.
- The prompts Joshua ships describe only what this repository builds, and
  assume nothing about what any person keeps. Identity no longer offers voice
  as a way to know who is speaking, because there is no voice channel; the
  guest prompt describes what a guest reaches in terms of the tool list rather
  than naming systems that are not here; and the rule that decides where a
  thing is stored names the shape of the thing, not its subject.

### Fixed

- A turn slower than 15 seconds no longer dies part way through. One timeout
  covered both an ordinary request and a streamed turn, and a streamed turn
  holds its body open for as long as the turn runs, so the number was a cap on
  how long the agent could think. `make chat` failed on a cold first turn,
  which is the first thing anybody runs after `make up`. A request keeps its
  deadline; a stream reads without one and keeps the connect timeout, so an
  unreachable container still fails in seconds.
- The chart README told you to install from an OCI registry that holds no
  chart, so the command answered 403. The chart ships as a package attached to
  each release; the README now takes it from there, or from a checkout.
- The journal has one writer. `write_file` and `rename_file` refuse a path
  under `wiki/journal/`, so an entry cannot land outside its day folder
  without the frontmatter the index reads, and the nightly page cannot be
  overwritten or renamed by the agent. Use `write_journal_entry`.
- A turn that wrote a journal entry reported writing nothing. The turn log
  names the files a turn wrote, and it built that list from each call's `path`
  argument, which `write_journal_entry` does not have: the tool takes a slug
  and the gateway places the file. The entry landed correctly, and only the
  record of it was missing.
- `docs/architecture.md`, `docs/quickstart.md` and `docs/config.md` described
  the layout from before the journal moved into the wiki. They now describe
  the wiki.

## 0.0.4 - 2026-09-01

### Fixed

- A journal post goes to the person the turn belongs to. The agent was told
  to write `people/<id>/blog/`, and the only name it held was the display
  name, so on every installation where the two differ it made a second
  directory beside the real one and the journal split in two. The files MCP
  now refuses a person segment that names nobody, and the prompt carries the
  person id.
- A turn with no person, such as a group chat, writes no journal post. Such a
  turn reached a person's directory before. It still reads and writes the
  wiki.
- One document that the index cannot hold no longer fails on every pass. A
  directory below `/data/people/` that names no person made the same failure
  every 60 seconds, about 2,880 times a day, and the search index never
  settled. The indexer now walks only the people on the roster, and holds a
  document that fails for a fault of its own until its content changes.
  `GET /admin/kb/status` reports such a document by path, under
  `unindexable`.
- `/readyz` no longer reports a data volume as not writable when it is. The
  check read the mode bits, and on an NFS export the server decides, so the
  bits lie. It now writes a probe file and removes it.
- A document that the index cannot hold anything for is no longer re-processed
  every 60 seconds. A zero-byte journal post produced no chunk, so no row, and
  the diff reads a missing row as a changed document: the pass reported
  `indexed: 1, failed: 0` forever and wrote nothing. Such a document is now
  held until its content changes, and `GET /admin/kb/status` names it under
  `empty`.
- One Telegram poll error no longer makes `/readyz` report the channel as down
  until somebody sends a message. The recovery flag was set from a delivered
  update alone, so an idle bot stayed false after a transient fault. A poll
  error now stands for 90 seconds and a continuing fault keeps renewing it, so
  the report follows the fault.
- `core` answers `/readyz` with `503` when it is not ready, and `200` when it
  is. Every answer was a `200` before, so a Kubernetes readiness probe could
  never fail and a core with no database still took traffic. `channels` and
  `gateway` keep the `200`: their `ok` reports an upstream, not whether the
  container can serve, and a failing poller or a failed MCP connection must
  not take the pod out of its Service.
- `make restore` works on a fresh checkout. It stopped with `invalid container
  name or ID: value is empty`, because it read the volume name from a
  container that no image could make. It now pulls the image, finds the volume
  before it changes anything, and says what to do when it cannot.
- `make restore` refuses to restore into a second stack while `.env` holds a
  live `TELEGRAM_BOT_TOKEN`. Two stacks poll one bot, Telegram gives each
  message to whichever poller asks first, and the rehearsal stack takes the
  real messages. `KEEP_TOKEN=1` says you mean it. `operations.md` has the two
  rules for a safe rehearsal.
- `docker compose --profile viewer up` starts. The viewer and `core` both
  published host port 8081, so the viewer could not bind. The viewer now
  listens on `127.0.0.1:8082`, on the loopback address like `core`, and no
  longer on every interface.

### Added

- The Helm chart can run the viewer. It is off by default; `viewer.enabled`
  puts the pod in the cluster, and `viewer.enabled` inside your `config` lets
  the process start. It gets its own Service, its own optional ingress, and
  one Secret that holds `VIEWER_PASSWORDS`. It holds no fleet token and no
  upstream credential.
- The viewer is named in `README.md` and in `docs/quickstart.md`. It shipped
  with neither, so nobody knew it was there.

### Changed

- The viewer takes every password from one variable, `VIEWER_PASSWORDS` in
  `.env`, as a comma-separated list of `<person-id>=<value>` pairs. The
  compose file passed `VIEWER_PW_ALEX`, which names the person in the example
  config, so a real installation had to edit a tracked file to sign in. Put
  your passwords in `VIEWER_PASSWORDS`, and leave the values in
  `viewer.users` empty. A `viewer.users` entry that carries a reference still
  works.

## 0.0.3 - 2026-08-30

### Added

- An image for arm64, next to the one for amd64. A `docker pull` on an Apple
  Silicon Mac, a Raspberry Pi, or an ARM server failed before this, so Joshua
  did not install on such a machine at all.
- `make init-env` writes `JOSHUA_VERSION` into `.env`, so an installation
  stays on one release. A `git pull` does not move it. To update, put the
  version you want in `.env`, then `make pull && make up`.
- `make up-dev` builds the three images from your checkout and starts those,
  for a person who changes the code. A build is tagged
  `joshua-ai-<component>:dev`, so it never replaces a release on your machine.
- `POST /admin/kb/reindex` takes `{"background": true}`. It answers 202 at
  once and runs the pass after.
- `make restore FROM=… NO_EMBED=1` restores without a rebuild of the search
  index. The indexer takes the restored files on its next pass, and the
  nightly run covers the rest.

### Changed

- `make up` starts the released images from the GitHub container registry.
  Nothing is built, so a first start takes minutes and not tens of minutes.
- A restore no longer waits for the search index. It starts the rebuild and
  returns. The pass makes an embedding for every document and holds a CPU
  until it ends, and the restore says so.

### Fixed

- The restore sent the fleet token to `curl` as an argument, where every user
  on the machine reads it in `ps`. It goes on stdin now.
- A build from a checkout was tagged with the release reference, so it
  replaced the release on your machine and `make up` then ran the build.

## 0.0.1 - 2026-08-30

The first release.

### Added

- `GET /admin/chats/unconfigured` on `channels` lists the group chats that
  `joshua.yaml` does not hold, so you can read a group's chat id without
  stopping Joshua. It holds no message text and no sender handle.
- A Helm chart at `charts/joshua`, to run the three containers on Kubernetes.
  One values file holds the images, the whole `joshua.yaml`, the names of the
  Secrets each container reads, the storage, and the optional Ingress. The
  chart makes no Secret.
- The chart can bind storage you made yourself, for a site that keeps volumes
  outside the deployment tool. `persistence.existingClaim` binds the `/data`
  claim and `postgres.storage.existingClaim` binds the database claim.
- A release workflow. A `v*` tag builds the three images to the GitHub
  container registry, packages the chart, and attaches both to a release.
- Three containers, `channels`, `core`, and `gateway`, from one repository and
  one `docker-compose.yml`. `make up` starts them.
- Channels: Telegram, iMessage through BlueBubbles, a webhook route for
  external events, and the terminal (`make chat`).
- An inbound guard: only the people and groups in `joshua.yaml` get a reply. A
  stranger gets nothing.
- Attachments: files arrive with a timestamped name.
- Memory: notes and a journal per person on one volume, a shared profile, a
  retrieval index, and a nightly reflection that writes the day's post and
  updates each profile.
- On-demand journal posts during a conversation, with a per-person `journal`
  setting (`auto`, `ask`, `off`).
- Taught skills: a member teaches a "when I say X, do Y" behavior by writing
  `wiki/skills/<slug>.md` with trigger phrases. A matching message fires the
  instructions. Tune it under `memory.skills`.
- An optional read-only Memos source for the index.
- Reminders and scheduled tasks.
- A gateway that holds every upstream credential and applies a per-person tool
  policy. The `files` MCP runs inside it.
- `joshua chat`: the terminal is a channel, with an outbox for replies that
  arrive while the person is away.
- The documentation ships into `wiki/joshua/` at each start, so a person
  can ask Joshua how to use it.
- A read-only web viewer for the wiki and a person's own files. A person signs
  in with a password and reads the wiki, their profile, their journal, their
  attachments, and the shared profile. A member can delete a wiki page, which
  moves it to `wiki/.trash/`. Off by default; turn it on under `viewer` and
  start it with `docker compose --profile viewer up`. See
  [operations.md](operations.md#the-viewer).

### Changed

- **The corpus is shared.** The wiki, every journal, and every attachment are
  one body of knowledge that backs Joshua's memory. A member reads and writes
  it; a guest reads it. A person's journal is no longer private to them, and
  `people/<id>/` is now provenance, not a boundary. Something that must stay
  private lives outside Joshua, behind an MCP server.
- A group chat can write the wiki. It writes when every handle in the group's
  `members` names a member; one guest in the chat holds it to read-only for
  everybody. Core logs a `group role` line at start so you can see why.
- **Breaking, for a taught skill.** The file paths changed: `blog/x.md` is now
  `people/<id>/blog/x.md`, `profile.md` is `people/<id>/profile.md`, and
  `attachments/…` is `people/<id>/attachments/…`. A skill in `wiki/skills/`
  that names an old path must be edited. The old names return an error that
  says the new one.
- Only the container that owns a secret gets it. `joshua.yaml` references the
  channel credentials as `${VAR:-}`, so Compose no longer passes them to
  `core` and `gateway`. `make init-env` sets `.env` to mode 600.

- `make validate` runs in the core image. The host needs Docker and nothing
  else, which matches the quickstart.

- One wiki. `/data/wiki/` is the wiki for everyone who uses Joshua. A member
  writes it, a guest reads it. The per-person `people/<id>/wiki/` is gone; at
  the next start, core moves its pages to `wiki/<id>/`. The documentation
  ships to `wiki/joshua/` instead of `shared/repo-docs/`. `shared/` is
  read-only through the files tool, and the `shared_write` option is gone.

- `joshua.yaml` has no `household` section. `name`, `timezone`, `people`, and
  `groups` are top-level keys.
- The shared profile is `shared/profile.md`.
- The Kubernetes manifests left this repository. The public deployment path is
  Docker Compose.

### Fixed

- The `written` field of a `turn done` log line now names the files a turn
  actually wrote. A write the gateway refused was reported as a write, so a
  chat that saved nothing could log three file names. The line also carries
  `write_failed` when a write did not land.
- One turn now fires one taught skill. A second skill with a similar trigger no
  longer rides in beside the skill you asked for. Set `memory.skills.top_k` in
  `joshua.yaml` to fire more than one.
- Memory: a model cache directory that core cannot write no longer stops every
  embedding. Core logs a warning that names the directory and uses a temporary
  one, so the memory and the taught skills keep working while you correct the
  mount.
- `GET /readyz` and `GET /admin/kb/status` now report the embedding model as
  `embed`. A lost model does not hold `readyz` down, because core still answers.
  It is now visible instead of silent.
- A lost embedding model writes one log line for each index pass, and not one
  for each document.
- Channels writes a `<file>.meta.json` metadata file next to a stored
  attachment. It holds the sender's filename, so the files tool reports the
  original name. Channels logs one line for each write, so the logs show
  whether the file landed. A stored attachment with no metadata file still
  appears in the files list, without the original name. The retention sweep
  removes the metadata file
  with its file and counts attachments only.

- `/readyz` clears the Telegram channel after a transient poll error. A
  Conflict or a network blip that recovers no longer holds `ok: false` until
  the pod restarts. The next good poll reports `ok: true`, and the error count
  stays for the operator.
