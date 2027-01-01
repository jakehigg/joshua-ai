# Documents

A document is what Joshua works on or makes for a person: a plan, a draft, a
report, a spec, a meal plan, a party plan, a list in progress, an artifact.
It belongs to a member, it changes many times, and each change is a version.
You read it and comment on it in the viewer, and Joshua changes it when you
ask.

This page is the guide. [config.md](config.md#the-documents-mcp) has the
reference for the tools and the files, and
[memory.md](memory.md#documents-in-the-index) has how the index holds them.

## Four places for text

Joshua keeps four kinds of text, and each one has its own place:

| Place | What it holds | Example |
|---|---|---|
| wiki | what Joshua knows: reference that is still true next month | a recipe, a runbook, how the network is set up |
| journal | what happened | "Alex and Joshua planned the party on Saturday." |
| knowledge | what a person gave Joshua to read | a manual, a book, a folder of notes, through an MCP server that the operator adds |
| documents | what Joshua works on or has made | the party plan, this week's meal plan, the findings of an audit |

The rule: a text that you will change again, or that has a status, is a
document. A text that stays true as reference goes to the wiki. When in
doubt, it is a document.

The wiki refuses a plan or a draft. When Joshua tries to write a page with
`kind: plan`, `report`, `spec`, `artifact`, or `draft`, or with
`status: draft`, into the wiki, the write fails with "a plan or a draft is a
document: use write_document".

Joshua does not get the body of a document in each turn. The index holds
the title and the summary only, so a long plan does not come back each time
you talk about its subject. Joshua reads the document when it needs it.

## What a document is

A document is one file on the data volume, with YAML frontmatter at the top:

```
documents/<owner>/<slug>.md       a Markdown document
documents/<owner>/<slug>.html     an HTML document, an artifact
```

`<owner>` is the id of a member, or `shared` for a document of every member.
A member reads and writes their own folder and `shared/`, and never the
folder of another member. A guest has no documents. A group chat reaches
`shared/` only.

### Kinds

| Kind | Use it for |
|---|---|
| `plan` | the steps of something to do: a party, a migration, a clean-up |
| `report` | what was found or done: the findings of an audit |
| `spec` | what something must be: a feature, a purchase, an assignment |
| `artifact` | a thing to look at: a page, a table, a mock-up |
| `note` | anything else (the default) |

### Statuses

| Status | Means |
|---|---|
| `draft` | it still changes (the default) |
| `active` | it is in use: the meal plan of this week |
| `final` | it is done |
| `archived` | it is kept, but not in use. The index drops it. |

Joshua keeps the status true as the document changes.

### Formats

A document is Markdown (`.md`) or HTML (`.html`). The name of the file gives
the format. One slug holds one document, so `party.md` and `party.html`
cannot both exist. A slug never ends in `.comments` or in `.json`: the
comments file and the frontmatter route of the viewer own those names.

### The frontmatter

```yaml
title: Party plan            # required
kind: plan
status: active
format: markdown             # from the file name
tags: [party, june]
summary: The garden party on 14 June, for 30 people.
scripts: true                # an HTML artifact whose inline script runs
author: alex                 # set by the server
assignment: 12               # set by the server, when an assignment wrote it
created: 2026-06-01T09:12:00+00:00   # set by the server
updated: 2026-06-03T18:40:00+00:00   # set by the server
promoted_to: wiki/recipes/lemon-cake.md   # set when part of it went to the wiki
```

Joshua gives the title, the kind, the status, the tags, the summary, and
`scripts` for an HTML artifact. The server sets `author`, `assignment`,
`created`, `updated`, and `promoted_to`, and nobody can write them by hand.
Without a `summary`, the first paragraph of the body is the summary.

### How Joshua changes one

Two calls write a document, and each one sends only what changes:

- `edit_document` changes any line of a document that exists, in the
  frontmatter or in the body. It replaces one match of a string, every match,
  or a range of lines, anywhere in the file, so `title: Party plan` is one
  more line to match. A line number counts the whole file, as the read of a
  document numbers it: line 1 is the opening `---`.
- `write_document` makes a new document or replaces one whole. With no `body`
  it changes the frontmatter of a document that exists, and it also takes the
  kind. A new document needs a body.

So a change of the title of a long plan sends the title line, and a change of
one line of the body sends that line.

Joshua gets each refusal with the reason and the line, and a refused edit
writes nothing. An edit keeps the frontmatter a well formed block of fields,
the status one of the four, and `scripts: true` on an HTML document alone.
`author`, `created`, and `updated` are the server's: an edit that changes one
of them is refused, and the server sets `updated` itself on each write.

## Artifacts

An artifact is a document of kind `artifact`: a thing to look at more than
to read. It is Markdown or HTML.

- A Markdown artifact shows in the viewer as a Markdown document does.
- An HTML artifact shows in a frame, apart from the viewer. The frame cannot
  reach the viewer, your sign-in, or a form of the viewer. Scripts do not
  run unless the frontmatter has `scripts: true`.

The frame loads the artifact from an address of its own,
`/documents/<owner>/<slug>/artifact`, which has a content policy of its own.
So a `<style>` element and a `style` attribute of the artifact render, and an
image comes from the viewer. The artifact loads no stylesheet and no script
from a file, it submits no form, and it opens no frame. It reaches no other
site either: write the styles in the file, or name the origins of the media in
[`viewer.artifact_trusted_origins`](#media-from-an-origin-you-trust).

The frame is as tall as the artifact, and an artifact wider than the page is
scaled down to the width; `Actual size` and `Fit width` change that. On the
page of the artifact, `Full screen` gives it the whole screen, with no menu
and no reading width, which is what an artifact drawn at its own size needs
on a tablet. The same button and `Escape` leave full screen.

### Media from an origin you trust

By default an artifact loads no file from another site, because the policy of
the frame allows none. The operator opens one or more origins for media in
`joshua.yaml`:

```yaml
viewer:
  enabled: true
  artifact_trusted_origins:
    - https://files.example.net
```

An artifact then loads from those origins:

- an image, in `<img src>` or as a background image of its styles;
- audio and video, in `<audio src>` and `<video src>`;
- a font, in `@font-face`;
- data, with `fetch()`, such as JSON or a sound file, in an artifact with
  `scripts: true`. The frame has an opaque origin, so such a request carries
  `Origin: null` and the other site has to allow it; a site that sends no
  CORS header serves the image and the video but not the `fetch`.

An origin is a scheme, a host, and an optional port, `https` only:
`https://files.example.net` or `https://media.example.net:8443`. A path, a
wildcard host, and `http://` are refused, and the instance does not start with
one in the file.

A trusted origin serves files to an artifact, never code: it is not in
`script-src` and not in `frame-src`, so no script and no frame comes from it,
and the sandbox of the frame is the same with the setting as without. The
setting is the artifact policy alone; every other page of the viewer still
loads from the viewer itself. With no setting, which is the default, an
artifact reaches no network at all.

Name only a site you trust with what the artifact shows: the address of every
file an artifact loads from it, and the time of each load, is known to that
site.

### An artifact that answers a click

An HTML artifact runs its own inline script when its frontmatter says
`scripts: true`. So a mockup with four screens switches screen on a click, and
a small calculator answers. Ask Joshua for it: "make the screens of the mockup
clickable". Joshua sets the field with `edit_document`.

The sandbox and the policy of the frame do not change for such an artifact:

- The script is inline, from the file itself. The policy is
  `script-src 'unsafe-inline'`, and nothing else: no script from an address,
  not even from a
  [trusted origin](#media-from-an-origin-you-trust). The script calls no
  address either, unless the operator named one of those origins.
- The frame has an opaque origin (`sandbox allow-scripts`, never with
  `allow-same-origin`). So the script reaches neither the viewer nor your
  sign-in, and it opens no window, submits no form, and navigates no page
  above it. The `sandbox` is in the answer of the address too, so the artifact
  is sandboxed also when a browser opens the address alone.
- The ⓘ over the frame says whether the artifact runs code, on the page of the
  document and in the artifact panel of the chat.

[security.md](security.md#the-headers-of-the-viewer) has every directive. The
rules Joshua follows:

- `scripts: true` is for an artifact that must answer a click. A static page
  has no scripts.
- The script is inline, small, and self-contained.
- An artifact that holds text from an outside source, such as a web page, an
  email, an issue, or the report of a worker, never gets `scripts: true`.
  Outside text never goes inside a `<script>` element.
- No secret, no token, and no personal data that the artifact does not need
  goes into an artifact with scripts.

Ask Joshua to turn the scripts off again ("make it a static page") and the
next write leaves the field out, so no script runs.

## Comments

You comment on a document in the viewer, part by part:

1. Open the document.
2. Click the `+` beside a paragraph, a heading, or a list item.
   The `+` at the head of the page is a comment on the whole document. The `Source` fold has a `+` on each line,
   for one exact line.
3. Write what to change, such as "make this two days" or "remove the
   oysters", and click `Comment`. A comment can also be a question, such as
   "how many does this feed?".
4. Click `Tell Joshua I am done`, at the head of the page.

Joshua reads the open comments, changes the document, answers each question,
and resolves the whole batch in one call, with one line for each comment that
says what it did. The resolved comment moves to the `resolved` fold of the
page, with that line. A comment that holds a question comes back as an
answer, in the resolution and in the reply, and not as an edit. Joshua also
tells you where to look.

### Tell Joshua I am done

The control at the head of the page sends your comments on that document at
once, and you say nothing in chat. It is on while a comment of yours is
unsent, and off otherwise. It then reads the state of the turn: `It is
Joshua's turn`, `Joshua is reading`, and `Joshua is done`, so you see when
the turn comes back. The page reads itself again while the turn is Joshua's,
so the resolutions arrive with no reload.

A comment reaches Joshua without the control too: two minutes after you
write one, the comments of that document go as one event. So five comments
in a row are one turn and not five, and a comment you delete inside those
two minutes sends nothing. The control sends the same comments as the
timer, so a click inside the two minutes sends once, and a comment is never
sent twice.

### Joshua edits live

The checkbox `Joshua edits live`, at the head of the page, is on. Joshua
then writes the document while you comment, as above.

Turn the box off to write every comment first. The timer sends nothing of
yours on that document, your comments stay open and unsent, and the head of
the page says how many are unsent. The button then reads
`Send my comments to Joshua`. One click sends every unsent comment of yours
as one event, the same event as the timer, and the state of the turn comes
back as it does now. Turn the box on again and the comments that no event
holds go two minutes later.

The box is yours on that one document. Another person on the same document
keeps their own box, and their comments go as their box says. The gateway
keeps each box in `documents/.viewer/live.json`, because the timer is on the
server.

One event carries 20 comments and names how many more there are; Joshua
reads the rest on the document itself.

The event goes to the workspace that holds the document as an item, so the
work stays in the thread of that workspace. With no workspace for the
document, it goes to your normal chat.

A comment names the line where you put it, and keeps the text of that line.
The text of the line holds the comment, and not the number of the line. Each
write of Joshua moves every open comment onto the line that holds its text,
in the same commit as the document, so a comment stays on the line you
picked. A resolved comment does not move. When no line of the document holds
the text any more, the comment stays where the write put it, and it shows a
`line changed` mark and the line as it was. Joshua compares the two first.

You comment while Joshua writes, so the line you read may have another number
now. The viewer puts your comment on the line that holds the text you
commented on. When no line holds that text any more, the viewer refuses the
comment, the page reads the document again, and your text stays in the box.
Put the comment again on the line you read there.

`Edit` on your own open comment opens it with the text you wrote. Write it
again and click `Save`: the comment keeps its id and the text of its line, it
goes on the line that holds that text, and it says `edited`, so Joshua knows
the text changed after it was written. `Delete` removes your own comment,
open or resolved, and a resolved
comment goes with the resolution of Joshua. The comment of another person
shows no `Edit` and no `Delete`, and the viewer refuses a request for one.

The comments on a definition, a plan, or a report of an assignment take the
same two controls, with the same rules.

The comments of `<slug>.md` are in `<slug>.comments.jsonl` beside it, in the
same history as the document. A comment that an event holds carries
`sent_at` there, and `read_at` once Joshua read it.

## Versions

Each write of a document is one version, and so is each edit of a part of
it. `/data/documents` is a git repository of its own, and each write is one
commit by Joshua. The message of an edit says what it changed, such as
`edit_document: alex/party.md (2 replacements)`, and the message of
a write of the frontmatter alone names the fields, such as
`write_document: alex/party.md (set title)`. A comment is a commit too, and
a batch of resolutions is one commit that names how many comments it closed,
such as `resolve_document_comments: alex/party.md (3)`.

In the viewer, the `Versions` fold of a document lists its versions, the
newest first. Click one to read the document as it was. An old version is
read-only and takes no comment.

So a document states what is true now, as fact, and does not tell how it
got there: its versions and the resolutions of its comments hold what
changed.

Joshua writes a document in Simplified Technical English: one idea in each
sentence, the present tense, names and numbers instead of adjectives, and a
line that starts with "Not verified:" for what it did not check.

## Promote to the wiki

A finished document can hold something that stays true: a recipe in a meal
plan, a runbook in a clean-up plan. Say "promote the recipe part to the
wiki". Joshua writes that part as a reference page of the wiki, then
archives the document and records the page in `promoted_to`. The wiki page
follows the rules of the wiki, so it holds the reference and not the plan.
Joshua also notes in its journal that it happened.

## The Documents section of the viewer

The `Documents` link in the menu of the viewer opens `/documents`. A member
sees their own documents and the shared ones. A guest has no `Documents`
link.

- The pills select a status: `Active` (the default), `Drafts`, `Final`, and
  `Archived`. The chips under them select a kind.
- Each row has the title, the summary, the kind, the owner (`yours` or
  `shared`), the time of the last change, the count of open comments, and
  the status.
- A document opens at `/documents/<owner>/<slug>`. A Markdown document shows
  in blocks: one block for each paragraph, heading, list item, quote, code
  block, and table. An HTML document shows in its frame (see
  [artifacts](#artifacts)).
- `Source` gives the frontmatter and each line of the body. `Versions` gives
  the history.
- `/documents/<owner>/<slug>.json` gives the title, the kind, the status, and
  the time of the last change, as JSON, and no part of the body. The chat
  shows the title of a document card from it, and the open panel reads it
  again to see a change that no turn made, and to say why a document does not
  load. It needs the same sign-in
  as the page, a document of another member is 404, and the answer is never
  cached. A slug never ends in `.json`, so this address always names the
  frontmatter of `<slug>`.

The viewer writes only your comments. Joshua makes every other change.
[operations.md](operations.md#the-documents-section) has the details, and
how to turn on the viewer.

## Documents from an assignment

An [assignment](assignments.md) writes its deliverables as documents of the
person who asked for it: a plan for you, a spec, findings, a draft. The
server sets `author: assignment:<id>` and `assignment: <id>` on each one, so
you can see which assignment wrote it. The worker records each one as an
output of kind `document`.

On the page of the assignment, the output card of a document has an `Open`
link to its page. There you read it, comment on it, and click
`Tell Joshua I am done`. When the goal of the assignment tells the worker to read that
document first, a re-run of the assignment works from the document as you
changed it. See [use an assignment](assignments.md#use-an-assignment).

The plan and the report of the assignment itself are not documents. They
stay in the assignments store and show on the page of the assignment.

## The tools of Joshua

The `documents` server gives Joshua these tools, for a member only:

| Tool | What it does |
|---|---|
| `list_documents` | lists your documents and the shared ones, with a filter on the owner, the kind, the status, or a tag |
| `read_document` | gives the frontmatter, the whole file with a line number on each line, and the count of open comments |
| `edit_document` | changes any line of a document that exists, in the frontmatter or in the body, by one match of a string, every match, or a range of lines. Each edit is one version. |
| `write_document` | makes a document, replaces one whole, or, with no `body`, changes the frontmatter alone. Each write is one version. |
| `set_document_status` | sets `draft`, `active`, `final`, or `archived` |
| `search_documents` | finds the documents that hold some words |
| `promote_document` | writes a wiki page from a document, and archives the document |
| `trash_document` | moves a document and its comments to `documents/.trash/` |
| `document_comments` | gives the comments on a document |
| `resolve_document_comment` | resolves one comment, with one line on what was done |
| `resolve_document_comments` | resolves a batch of comments on one document in one call and one version, with one line for each. It resolves all of them or none: a bad id refuses the call and the message names it. |

There is no tool to read a trashed document. To get one back, the operator
moves it back from `documents/.trash/` with a shell.

## Say it to Joshua

| You say | Joshua does |
|---|---|
| "Make that a document." | writes it as a document with a title and a kind, and tells you its path |
| "Plan the party as a document for all of us." | writes it in `documents/shared/` |
| "What plans do I have?" | lists your documents of kind `plan` |
| "Find the document about the garden." | searches the titles, the tags, the summaries, and the bodies |
| "I left comments on my plan." | reads the comments, changes the document, and resolves each one |
| "The meal plan is final." "Archive the party plan." | sets the status |
| "Promote the recipe part to the wiki." | writes that part as a wiki page, and archives the document |
| "Make me a page that shows the schedule." | writes an artifact |
| "Throw away the old draft." | moves it to the trash |

## Turn it on

The operator adds the builtin server to `joshua.yaml`:

```yaml
mcp:
  documents:
    kind: builtin
    allow: all
```

The server makes `/data/documents/` and its git repository on the first
write. To read the documents in a browser, turn on the viewer: see
[operations.md](operations.md#the-viewer).
