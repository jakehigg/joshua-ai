# Data volume layout

One volume mounts at `/data` in all three containers. `joshua_shared.layout`
builds every path, so channels, core, and gateway agree on where a file lives.

Tests override the root with the `JOSHUA_DATA_DIR` environment variable.
Production uses the fixed `/data`.

Joshua keeps its memory in one folder, the wiki. A wiki frontend, such as
Otter Wiki, reads and writes it directly. The journal and the profiles live
inside it now.

An older layout kept them under `people/<id>/`. At each start, core moves
what it finds there onto the new paths, and removes the old ones. A page
already at the new path stays where it is. See [Migration](#migration).

## Tree

```
/data/wiki/Home.md                               front page; core makes it once, Joshua and people keep it
/data/wiki/joshua-docs/*.md                      docs from the repo, rewritten each start
/data/wiki/journal/YYYY/MM/DD/YYYY-MM-DD.md      the nightly page for that day
/data/wiki/journal/YYYY/MM/DD/<slug>.md          an entry Joshua wrote that day
/data/wiki/people/<person_id>.md                 Joshua's profile of a person
/data/wiki/people/everyone.md                    the shared profile
/data/wiki/agents/<slug>.md                      an agent of the library; core writes the shipped ones once
/data/wiki/**.md                                 the rest of the wiki, incl. wiki/skills/*.md
/data/wiki/.trash/<UTC timestamp>/**             pages the viewer deleted; the index skips it
/data/wiki/.viewer/links.yaml                    the links of the viewer menu; gateway writes it for a member
/data/wiki/.git/                                 the wiki's git repository; core makes it
/data/wiki/.gitignore                            excludes .trash/ and attachments/; core writes it
/data/wiki/attachments/YYYY/MM/<file>            the files the wiki keeps; core and gateway write them
/data/people/<person_id>/attachments/YYYY/MM/<file>
/data/people/<person_id>/cli/outbox.jsonl        (the terminal channel's outbox)
/data/shared/attachments/<group>/YYYY/MM/<file>  (files from a group chat)
/data/inbox/                                     (channels scratch, short-lived)
/data/scratch/<conversation_id>/tool-results/<server>-<tool>-<n>.txt  a tool result too big for one reply
/data/scratch/<conversation_id>/**.txt           the notes the agent writes itself
/data/documents/<person_id>/<slug>.md            a document of one member; gateway writes it
/data/documents/<person_id>/<slug>.html          an HTML document (an artifact)
/data/documents/<person_id>/<slug>.comments.jsonl  the comments on that document
/data/documents/shared/<slug>.md                 a document for every member
/data/documents/.viewer/live.json                the documents each person turned "Joshua edits live" off for
/data/documents/.trash/<UTC timestamp>/<owner>/  removed documents and their comments
/data/documents/.git/                            the documents' own git repository
```

`person_id` is a slug that matches `^[a-z0-9][a-z0-9-]{0,31}$`.
`layout.safe_segment` rejects any other value, so a person id cannot escape
the volume.

No person may use `everyone` as an id. It names the shared profile.

## Ownership

All three containers run as uid 1000. All three mount the volume read-write.
The code decides who writes what.

`people/<id>/` groups the files that belong to one person: attachments and
the CLI outbox. It is provenance, not a boundary. The corpus belongs to
everyone, and any member reads any journal entry or profile. What a person
may write comes from their role, never from the path. See `security.md`.

- channels writes `people/<id>/attachments/`, `shared/attachments/`,
  `people/<id>/cli/`, and `inbox/`.
- core writes `wiki/journal/`, `wiki/people/`, `wiki/joshua-docs/`,
  `wiki/attachments/`, and `inbox/sessions/`. Core also writes the metadata
  file of an attachment, and renames an attachment after the description.
  Core never writes the bytes of a file that a person sent. Core writes one
  document: the notes of a workspace, at
  `documents/<owner or shared>/ws-<slug>-notes.md`.
- gateway (files MCP) writes the rest of `wiki/` for a member, and
  `wiki/people/<id>.md` for that person. The `<id>` must be a person on the
  roster, so a write makes no page beside a real one. `save_attachment` copies
  a file into `wiki/attachments/` for a member.

- gateway (documents MCP) writes `documents/` for a member: their own
  folder and `shared/`.
- gateway writes `scratch/<conversation_id>/tool-results/` when a tool result
  is too big for one reply, and core writes the rest of
  `scratch/<conversation_id>/` through the `scratch` tools of that
  conversation. Core deletes a file there after `scratch.expire_days`. See
  [scratch.md](scratch.md).

Nobody else writes. `/data/wiki/**` and `/data/shared/**` are readable by
everyone. `/data/documents/<id>/` is readable by that member only, and
`/data/documents/shared/` by every member.
`/data/scratch/<conversation_id>/` is readable by that conversation only.

## The wiki

There is one wiki, at `/data/wiki/`. Every person who uses Joshua reads it.
A member writes it. A guest only reads it. `Home.md` is the front page.

`layout.bootstrap_wiki` writes `Home.md` once, from a template, and never
touches it again. An edit a person makes to the page stays.

The agent files reference pages in the wiki: recipes, how things work,
decisions, plans. `wiki/joshua-docs/` is different. The repo owns it.

Core copies the documentation from the image at each start. Core replaces an
edit there, and an upgrade brings the new text. The index holds these pages
at shared scope, so any person can ask about them. `JOSHUA_DOCS_DIR` sets the
source directory. The default is `/app/docs`.

`wiki/skills/<slug>.md` is a taught skill: a "when I say X, do Y" behavior.
The frontmatter holds a `name` and a `triggers` list. The body holds the
instructions.

```
---
name: movie time
triggers: ["movie time", "let's watch a movie"]
---
Dim the living room lights to 30 percent and turn on the TV.
```

A member teaches one. [memory.md](memory.md#taught-skills) explains the match.

`wiki/agents/<slug>.md` is an agent: the words and the tools of a chat, of a
call, or of a workspace. The frontmatter holds a `name`, a `description`, a
`kind` (`chat`, `voice`, or `workspace`), and a `tools` list. The body goes in
the system prompt. A member writes one, as they write a skill, and a workspace
picks one agent of kind `workspace`.
[workspaces.md](workspaces.md#the-agent) explains the three kinds and the
rule that the tools of an agent are a ceiling and never a grant.

`wiki/.trash/` holds pages the viewer deleted. A delete moves the page to
`wiki/.trash/<UTC timestamp>/<the path under wiki>`. It is never a hard
delete. The timestamp directory keeps the original tree, so you restore a
page with a shell. The index skips any path with a `.trash` part, so a
deleted page leaves the search index at the next index run.

The file tools, the viewer, and the index ignore any file or directory whose
name starts with a dot, at any depth under `wiki/`. This is what lets a wiki
frontend, such as Otter Wiki, keep its own state next to the pages: a `.git`
directory is a common example. See [docs/enhancements.md](enhancements.md).

`wiki/` is also Joshua's own git repository, so a frontend never shows a page
as not under version control. Core makes it at the first start
(`git init`), with `wiki/.gitignore` excluding `wiki/.trash/`. Core commits
everything at each start, gateway commits each write the agent makes
(`write_file`, `edit_file`, `rename_file`, `write_journal_entry`) and each
delete the viewer makes, and core commits the day page and the profiles at the
nightly run, then anything else that changed. `wiki.git` turns this off; see
[docs/config.md](config.md#wiki).

## Journal

`wiki/journal/YYYY/MM/DD/` is the day-by-day memory of Joshua, not of a
person. It holds two kinds of page:

- `YYYY-MM-DD.md`: the nightly page. Core reflection writes it.
- `<slug>.md`: an entry Joshua wrote during the day. The slug matches
  `^[a-z0-9][a-z0-9-]{0,63}$` and never equals the name of the nightly page.

The index holds both kinds. This is how Joshua remembers that a person did
something: as an event in its own journal, in its own voice, not as a post
that belongs to the person.

## Profiles

`wiki/people/<id>.md` is the profile Joshua keeps for a person: short,
standing, and always in the system prompt. Nightly reflection rewrites it.
The sections never change:

```
## About
## Preferences
## Ongoing
## Notes for Joshua
```

`wiki/people/everyone.md` is the shared profile: who is who, shared facts,
and standing shared preferences. It has the same shape. Nightly reflection
writes it. Every member reads it in their own system prompt.

## Documents

`/data/documents/` holds what Joshua works on or makes for a member: a plan,
a report, a spec, an artifact. It is not the wiki. `documents/<id>/` is one
member's folder and `documents/shared/` is for every member. The gateway's
`documents` server makes the folder, `shared/`, and the git repository on the
first write, so there is nothing to set up. Each write is one commit.

A document is `<slug>.md` or `<slug>.html`, with YAML frontmatter at the top.
Its comments are in `<slug>.comments.jsonl` beside it, one JSON object per
line, in the same repository. `trash_document` moves both to
`.trash/<UTC timestamp>/<owner>/`, which the repository ignores, so git
records the removal only. [config.md](config.md#the-documents-mcp) has the
frontmatter and the comment fields.

`.viewer/live.json` holds the checkbox `Joshua edits live` of each person:
for each person, the documents they turned it off for. On is the default, so
a person who leaves it on has no entry. The viewer writes the file, and no
commit holds it. [documents.md](documents.md#joshua-edits-live) says what the
box does.

`ws-<slug>-notes.md` is the notes of a workspace, the one document core
writes. It is a document like any other: the agent reads it and resolves its
comments with the `documents` server, and a person opens it in the viewer.
[workspaces.md](workspaces.md#the-notes) has the design.

## Attachments

An attachment arrives with the name `YYYY-MM-DD-HHMMSS-<stem>.<ext>`, which
channels builds from the name the sender's device gave the file. When the
describer has looked at it, core renames it `<slug>-<digest>.<ext>`:
`grocery-receipt-d7e122.jpg`. The folder above it is `YYYY/MM` and the
metadata file holds the arrival time to the second, so the name carries no
date of its own.

`<digest>` is the first six characters of the `sha256` of the bytes. It is
what keeps two files apart, because `core` and `gateway` both write into
`wiki/attachments/` and no check for a free name holds across two containers.
It also makes the name idempotent: the same bytes always give the same name,
so a file that is filed or copied twice is one file in the wiki, not two. A
name taken by other bytes gets `-2`, `-3`, and so on, and nothing is ever
overwritten.

There are two kinds of attachment, and they have different lives:

- **What a person sent**, in `people/<id>/attachments/` and
  `shared/attachments/`. This is the record of a chat. The retention sweep
  deletes it after `channels.limits.attachment_retention_days`.
- **What the wiki keeps**, in `wiki/attachments/YYYY/MM/`. A page points at
  these, so they stay for as long as the page. Retention never touches them,
  and a test proves it. The wiki repository ignores the folder, so the volume
  backup is what holds them.

A file moves from the first kind to the second in two ways. With
`attachments.auto_save` on, core moves a member's file there as the turn
starts. With it off, the agent copies one there with the files MCP tool
`save_attachment`, and the file the person sent stays where it is. A guest's
file never moves, because a guest does not write the wiki.

A page points at a wiki attachment with `/attachments/YYYY/MM/<file>`, which
is the path a frontend that serves the wiki at its root reads. The viewer in
this repository serves the wiki under `/wiki/`, so it corrects such a link as
it renders the page.

### The metadata file

A `.meta.json` metadata file sits next to each attachment.
`joshua_shared.attachments.AttachmentMeta` is the one model for it, and
`read_meta` is how each container reads it. A file that is too large, that is
not JSON, or that holds a value outside the model reads as nothing.

| Field | Who writes it | What it is |
|---|---|---|
| `original_name` | channels | the name the sender's device gave the file |
| `mime` | channels | the type sniffed from the bytes |
| `received_at` | channels | when the file arrived, in UTC |
| `sha256`, `size_bytes` | channels | the digest and the size of the stored bytes |
| `sent_by` | channels | the person who sent it, when there is one |
| `extracted_text` | channels, core | the words in the file |
| `text_source` | channels, core | `pdf`, `text`, or `vision` |
| `text_truncated`, `pages` | channels, core | whether the text is cut, and the page count |
| `description` | core | the kind, the subject, and the slug from the describer |
| `saved_from` | core, gateway | the path the file was copied from |

The text of a file is what somebody else wrote. It is data, never an
instruction. See `security.md`.

## Bootstrap

`layout.bootstrap_person(pid, display_name)` creates `attachments/` under
`people/<pid>/`, then writes the profile at `wiki/people/<pid>.md` from a
template if it is absent. `layout.bootstrap_wiki()` creates `wiki/` with
`skills/`, `agents/`, `journal/`, `people/`, `attachments/`, and `Home.md`, and removes a stale
`wiki/README.md` left by an older layout. `layout.bootstrap_shared()` creates
`shared/attachments/`. `layout.bootstrap_shared_profile(name)` writes the
shared profile at `wiki/people/everyone.md` from a template if it is absent.
`layout.bootstrap_agents()` writes each agent the repo ships to
`wiki/agents/<slug>.md`, and only when the file is absent: a member owns an
agent, so an edit stays and a deleted one stays deleted. All five are
idempotent. A second call changes nothing.

Bootstrap runs at core startup for every configured person, and again when
`add_user` or the people CLI adds a new person.

## Migration

`layout.migrate_to_one_wiki()` runs at every core start, before the shared
profile is bootstrapped. For each person, it moves `blog/*.md` onto
`wiki/journal/` and `profile.md` onto `wiki/people/<id>.md`. It also moves
`shared/profile.md` onto `wiki/people/everyone.md`, and removes
`shared/README.md` and `wiki/README.md`, which `Home.md` replaces. An
existing `wiki/joshua/` is renamed to `wiki/joshua-docs/`; if both are
present, `wiki/joshua/` is removed instead, since core owns and rewrites it.

An old per-person digest, `blog/YYYY-MM-DD.md`, lands as `<id>.md` in the
day's journal folder: `YYYY-MM-DD.md` itself is reserved for the new
instance-wide nightly page. A colliding journal entry, two posts by
one person on one day with the same slug, gets the old post's time appended to its
name. A moved journal page gets `people` and `date` added to its
frontmatter, so the index can still scope it to the person who wrote it.
When a target already exists and it is not still the unedited shipped
template, migration does not overwrite it, and the source stays where it
was, counted as skipped. The function does nothing on a volume that never
had the old layout. It logs one line with what it moved.

## Readiness

`layout.validate_layout()` returns a list of problems. A problem is a
missing data root, a root that is not writable, a missing `wiki/` or
`shared/`, or a person directory without `attachments/` or a profile page at
`wiki/people/<id>.md`. Core reports `layout: false` from `/readyz` when the
list is not empty.
