# The Joshua chart

Joshua runs as three containers that share one volume. This chart installs
them, plus an optional Postgres with pgvector.

The chart names no deployment. Your host names, your storage, and your images
go in one values file of your own. Your credentials do not: make the Secrets
first, and name them in that file.

## Install

The chart ships as a package on each release. Take it from the release page,
then install it:

```
VERSION=<the newest release, without the v>
curl -LO https://github.com/jakehigg/joshua-ai/releases/download/v$VERSION/joshua-$VERSION.tgz
helm install joshua ./joshua-$VERSION.tgz \
  --namespace joshua --create-namespace \
  --values my-values.yaml
```

Or install the chart straight from a checkout, which is what a deployment that
renders from git does:

```
helm install joshua ./charts/joshua \
  --namespace joshua --create-namespace \
  --values my-values.yaml
```

The chart is not in an OCI registry yet, so there is no `helm install
oci://...` for it. The images are, and the chart pulls them from there.

## What you must set

**`config`** is the whole `joshua.yaml`, as a string. Every option is in
[docs/config.md](../../docs/config.md). The chart writes it to a ConfigMap and
mounts it read-only in all three containers. Set `existingConfigMap` instead to
use a ConfigMap you made yourself, under the key `joshua.yaml`.

**The Secrets.** Make them before you install. The chart makes no Secret,
because a secret in a values file is a secret in each repository and each
backup that file reaches. Make them with Sealed Secrets, External Secrets,
SOPS, or by hand, and name them under `secrets`. Every credential comes through
a `secretKeyRef`; the chart holds no other path to one.

Each block gives a default Secret in `name` and the variables in `keys`:

| Block | Default keys |
|---|---|
| `secrets.core` | `DATABASE_URL`, `CLAUDE_CODE_OAUTH_TOKEN`, and every `JOSHUA_TOKEN_*` |
| `secrets.channels` | `TELEGRAM_BOT_TOKEN`, `BLUEBUBBLES_PASSWORD`, `IMESSAGE_WEBHOOK_SECRET`, and every `JOSHUA_TOKEN_*` |
| `secrets.gateway` | Every `JOSHUA_TOKEN_*`, and one key for each upstream credential an MCP server reads |
| `secrets.postgres` | `POSTGRES_PASSWORD`, when the chart runs Postgres |
| `secrets.assignments` | `DATABASE_URL`, `JOSHUA_TOKEN_ASSIGNMENTS`, `ASSIGNMENTS_TOKENS`, `ADDON_TOKEN`, when the assignments container runs |
| `secrets.gitProxy` | `DATABASE_URL`, and the `token_env` of each git host, when the git proxy runs |

An empty value takes the variable from `name`, under a key of the same
spelling. Give `name` or `key` to take one variable from somewhere else:

```yaml
secrets:
  core:
    name: joshua-core-secrets
    keys:
      DATABASE_URL: {}
      CLAUDE_CODE_OAUTH_TOKEN: {name: anthropic-oauth, key: token}
```

Set a key to `null` to stop passing that variable, because Helm merges a map
and does not replace it. Add a key to pass another variable, such as an
upstream credential an MCP server reads as `${VAR}`. Every variable is optional
unless the key says `{optional: false}`, so a container starts without a
credential it does not use.

**A model server other than the subscription.** The keys of the `inference`
section go in `secrets.core`, and only core gets them. Add one key for each
variable that your `joshua.yaml` refers to:

```yaml
secrets:
  core:
    keys:
      INFERENCE_API_KEY: {}
      LOCAL_INFERENCE_API_KEY: {name: local-model-server, key: api-key}

config: |
  ...
  inference:
    base_url: http://litellm:4000
    api_key: ${INFERENCE_API_KEY:-}
    internet:
      base_url: http://ollama:11434
      api_key: ${LOCAL_INFERENCE_API_KEY:-}
      model: llama3.1
```

For one LiteLLM key for each job, add `INFERENCE_KEY_CHAT: {}` and a key for
each other job to `secrets.core.keys`, and set only `api_key` in each job
block. Each job then uses `inference.base_url` with its own key.

Write each key as `${VAR:-}`, with the `:-` default. Channels and gateway read
the same file and do not get the key, and a `${VAR}` with no value and no
default stops them at start. `docs/operations.md` has the recipes and the check
route.

`make init-env` in the repository mints the `JOSHUA_TOKEN_*` values. To make
the Secrets by hand:

```
kubectl create secret generic joshua-core-secrets -n joshua \
  --from-literal=DATABASE_URL=postgresql://joshua:YOUR_PASSWORD@joshua-postgres:5432/joshua \
  --from-literal=CLAUDE_CODE_OAUTH_TOKEN=... \
  --from-literal=POSTGRES_PASSWORD=YOUR_PASSWORD \
  --from-literal=JOSHUA_TOKEN_CORE=...
```

A private registry needs its own Secret in the same way, named in
`imagePullSecrets`:

```
kubectl create secret docker-registry joshua-registry -n joshua \
  --docker-server=registry.example.net --docker-username=... --docker-password=...
```

## The volume

All three containers mount `/data` at once, so `persistence.accessMode` is
`ReadWriteMany` and the storage class must support it. By default the chart
makes a claim and the cluster provisions the storage.

For storage that the cluster's provisioner does not make, you have two ways:

- **Bind storage you made yourself.** Set `persistence.existingClaim` to your
  claim, or `persistence.volumeName` to your PersistentVolume with
  `persistence.storageClass: ""`, because an empty string stops dynamic
  provisioning.
- **Let the chart make the PersistentVolume.** Set
  `persistence.volume.enabled` and put the volume source in
  `persistence.volume.source`, which the chart copies into the
  PersistentVolume as it is. The claim then binds to it by name.

```yaml
persistence:
  storageClass: ""
  volume:
    enabled: true
    name: joshua-data-nfs
    capacity: 200Gi
    reclaimPolicy: Retain
    mountOptions: [nfsvers=4.1]
    source:
      nfs:
        server: 10.0.0.2
        path: /export/joshua
```

The PersistentVolume carries `helm.sh/resource-policy: keep`, so an uninstall
leaves the data. `postgres.storage.volumeName` binds the database to a named
volume in the same way.

The database has the same two ways. `postgres.storage.existingClaim` binds a
claim you made yourself, and the StatefulSet then makes no claim of its own:

```yaml
postgres:
  storage:
    existingClaim: joshua-pgdata
```

Use it when you make the volumes outside the chart, because a volume lives
longer than a release. The claim must exist before the StatefulSet starts.
Without it, the StatefulSet makes the claim from `postgres.storage.size`,
`storageClass`, and `volumeName`.

`dataPermissions.enabled` runs a short init container that makes `/data` and its
two subdirectories writable for uid 1000. An NFS export usually arrives owned by
root, and Kubernetes does not apply `fsGroup` to an NFS volume. Leave it on
unless you know your storage arrives with the right owner.

## The MCP package store

An `mcp:` entry with a `package:` field is a server the gateway installs itself
(see docs/config.md). The install goes to `/opt/joshua-mcp` on a second volume,
which only the gateway mounts:

```yaml
gateway:
  mcpStore:
    enabled: true
    size: 2Gi
    storageClass: ""
    existingClaim: ""
```

It is `ReadWriteOnce`, because one pod mounts it, and it must not go on the
`/data` export: `node_modules` on NFS is slow, and this is derived data. Nothing
here is backed up. A lost volume costs one reinstall at the next start.

Turn it off only when no entry has a `package:` field. Without it an install
writes into the pod filesystem and runs again on every restart.

Each upstream credential is a key in `secrets.gateway`, as `${VAR:-}` in your
`joshua.yaml`. An entry whose credential is empty is turned off, and `/readyz`
counts it in `disabled`.

**Web search off the Anthropic server.** On the Anthropic server the internet
agent uses Anthropic's own `WebSearch` and needs nothing. When the `internet`
job moves to another server (Bedrock through LiteLLM, Ollama), web search
stops, unless `internet.search` names a SearXNG instance. The gateway calls
SearXNG, so its optional key is in `secrets.gateway` (the chart passes
`SEARXNG_API_KEY` by default), never in `secrets.core`:

```yaml
config: |
  ...
  internet:
    search:
      url: http://searxng:8080
      api_key: ${SEARXNG_API_KEY:-}
```

SearXNG must allow the `json` format. `docs/operations.md` has the recipe.

## The viewer

The chart can also run the web viewer, one React app that the gateway image
carries and a second entrypoint serves. It is off by default. A person signs
in on the viewer's own page and reads the wiki, their own profile, the
journal, their own attachments, and the shared profile. A member can move a
wiki page to the trash. The viewer holds one fleet token,
`JOSHUA_TOKEN_VIEWER`, and no upstream credential. It reads the volume, calls
core to check a sign-in, to search by meaning and to read the usage by day,
and calls the assignments container to read the
assignments of the person who signed in. Put the same `JOSHUA_TOKEN_VIEWER`
value in the viewer Secret and in the core Secret. Without it, the viewer
searches by words only and the usage page says that it is not configured.
When `assignments.enabled` is true, the chart sets `ASSIGNMENTS_URL` on the
viewer to `http://joshua-assignments:8000`. The assignments container must
then also hold the viewer's `JOSHUA_TOKEN_VIEWER`.

Two switches turn it on, and both are needed:

```yaml
# 1. put the pod in the cluster
viewer:
  enabled: true
  ingress:
    enabled: true
    className: nginx-internal
    host: <your host>
    annotations:
      cert-manager.io/cluster-issuer: letsencrypt-prod
    tls:
      enabled: true

# 2. let the process start, inside the joshua.yaml you pass as `config`
config: |
  ...
  viewer:
    enabled: true
    auth:
      method: pin
```

With only the first, the container exits at once and its log says why.

`viewer.auth.method` is `anonymous`, `pin`, or `password`, and it holds for
the whole instance. The viewer's Secret, named by `secrets.viewer` and made
outside the chart like every other, holds no password. `JOSHUA_TOKEN_VIEWER`
is the viewer's fleet token, the same value as in the core Secret.
`JOSHUA_VIEWER_SESSION_SECRET` signs the session cookie; without it each pod
mints its own key at start, so a restart signs everybody out:

```
kubectl -n <namespace> create secret generic joshua-viewer-secrets \
  --from-literal=JOSHUA_TOKEN_VIEWER="$JOSHUA_TOKEN_VIEWER" \
  --from-literal=JOSHUA_VIEWER_SESSION_SECRET="$(openssl rand -base64 33)"
```

Core holds every sign-in secret, as a salted hash in its `auth_secret` table,
and the viewer reaches it only through core's `/auth/*` routes with that fleet
token. A sign-in answers with one signed cookie: the browser session, or 30
days when the person checks "remember this device". The person who has
`role: owner` sets a secret, adds a person, changes a role, and takes a person
off the roster under Admin -> Users, with no setting in your values. The
owner's own first secret comes from the core pod:

```
kubectl -n <namespace> exec deploy/joshua-core -- \
  python -m joshua_core people auth-reset --id sam --secret '<a long secret>'
```

If you signed in with the viewer passwords before, core imports them once, at
its first start with the new sign-in. It reads `viewer.users` in your config
and `VIEWER_PASSWORDS` in the core Secret, writes a hash for each person who
has none, and marks the import done. Nothing is overwritten and it never runs
again. Delete both afterwards.

The viewer serves plain HTTP, and its session cookie crosses the wire with it.
Terminate TLS at the ingress, and keep the host on a network you trust: this
is the interface of one instance for the people of that instance, not a
service to publish.

The chat of the viewer takes one file per message, and
`channels.limits.max_attachment_bytes` of your config is the one limit of that
upload: the composer, the chat route, and this ingress read it. The chart
renders `nginx.ingress.kubernetes.io/proxy-body-size` from it, with a margin
of 2 MiB for the text of the message and the multipart headers, so a file over
the limit is refused by the application with a `413` that names the limit, and
not by the proxy. An annotation of `viewer.ingress.annotations` wins over the
rendered one. A config that the chart cannot read, `existingConfigMap`, leaves
the default of the key here, so set the annotation yourself when that config
raises the limit.

## Assignments

The chart can also run the assignments container, which runs long jobs for a
member in the background. It is off by default. It holds no model credential
and no upstream credential. It keeps its rows in the schema `assignments` of
the same database as core, so `DATABASE_URL` names that database. It reads
`/data` and writes nothing there. The chart points it at core and the
gateway (`CORE_URL`, `GATEWAY_URL`): core gives it the limits and forwards
its model calls, and the gateway gives it the MCP servers of a person.
[docs/assignments.md](../../docs/assignments.md) has the whole setup, with the
`mcp:` entry that lets the gateway call it.

Two switches turn it on, and both are needed:

```yaml
# 1. put the pod in the cluster
assignments:
  enabled: true
gitProxy:
  networkPolicy:
    gitHosts:
      cidrs: [<address range of each git host>]

# 2. let the process start, inside the joshua.yaml you pass as `config`
config: |
  ...
  assignments:
    enabled: true
```

With only the first, the container exits at once and its log says why.

Make the Secret named by `secrets.assignments`. `JOSHUA_TOKEN_ASSIGNMENTS` is
the fleet token of the container. Put the same value in the channels, core, and
gateway Secrets, so channels accepts the events the container sends.
`ASSIGNMENTS_TOKENS` is `<person-id>=<token>` pairs, comma separated:

```
kubectl -n <namespace> create secret generic joshua-assignments-secrets \
  --from-literal=DATABASE_URL="$DATABASE_URL" \
  --from-literal=JOSHUA_TOKEN_ASSIGNMENTS="$JOSHUA_TOKEN_ASSIGNMENTS" \
  --from-literal=ASSIGNMENTS_TOKENS="alex=$ASSIGNMENTS_TOKEN_ALEX"
```

When the viewer is on, add `JOSHUA_TOKEN_VIEWER` to the same Secret, with the
value of the viewer Secret. The manager checks it on its read API, so the
viewer can show each person their assignments.

The network policy lets only the gateway reach the pod, and the viewer too
when `viewer.enabled` is true. It lets the pod reach only gateway, channels,
core (the model forwarder), the database, the cluster DNS, and the git proxy.
The pod has no route off the cluster: its research goes to the `internet` MCP
server through the gateway, and its clone to the git proxy. Set
`assignments.networkPolicy.enabled: false` on a cluster with no network policy
support. `/work` is an emptyDir unless `assignments.work.existingClaim` names a
claim.

### The git proxy

A session clones over https and never holds a git token: it clones through the
git proxy, a read-only git server that puts the token of the host on the fetch
itself. The proxy is the assignments image with another entry point, it runs in
its own pod, and it renders with the assignments container (`gitProxy.enabled`,
true by default).

The proxy is the one pod of the release that reaches a git host, and it runs
beside the session pod and never in it: a network policy selects a pod, so a
rule that opened a git host to the proxy would open it to a shell in a session
too. Its own policy lets only the assignments pod reach it, on 8003, and lets
it reach the cluster DNS, the database, and the git hosts:

```yaml
gitProxy:
  networkPolicy:
    gitHosts:
      cidrs: [<address range of each git host>]
    # When postgres.enabled is false, the range of your own database.
    database:
      cidrs: [<address range of the database>]
```

A network policy matches addresses, not names, so give the address range of
each git host in `assignments.repos`, and leave the list empty when no
assignment clones from a host outside the cluster. A git host behind an ingress
of this cluster needs the pod range of the cluster as well: Kubernetes rewrites
the address of a LoadBalancer to the address of the ingress pod before the
policy is checked.

Make the Secret named by `secrets.gitProxy`, with the read token of each git
host in `assignments.platforms`, under the name that its `token_env` gives:

```
kubectl -n <namespace> create secret generic joshua-git-proxy-secrets \
  --from-literal=ASSIGNMENTS_GITLAB_TOKEN="$GITLAB_READ_TOKEN"
```

Add the same name to `secrets.gitProxy.keys`. `DATABASE_URL` reads the key of
the assignments Secret, so one database credential serves both pods; the proxy
reads the grant of a running session and the row of its assignment there. The
proxy holds no fleet token: the secret of the session, which the manager writes
into the `.gitconfig` of that session, is what opens the listener.

## Enhancements

An enhancement is an optional component from another project, not from
Joshua. It runs someone else's code, in its own pod, under its own license and
its own repository. Every enhancement is off by default.

The wiki is a folder of Markdown files at `/data/wiki`. Any tool that reads a
folder of Markdown files can be its frontend. Each enhancement fills a
**slot**: a role such as `wiki`. `use` in that slot names the **choice**, the
frontend that fills it. `docs/enhancements.md` has the full contract for the
folder and lists what each choice may and may not touch.

### Otter Wiki

[Otter Wiki](https://github.com/redimp/otterwiki) is a wiki over a git
repository of Markdown files. Turn it on:

```yaml
enhancements:
  wiki:
    use: otterwiki
    otterwiki:
      ingress:
        enabled: true
        className: nginx
        host: notes.example.com
        annotations:
          cert-manager.io/cluster-issuer: letsencrypt-prod
        tls:
          enabled: true
      persistence:
        size: 1Gi
```

The pod mounts the wiki alone, at `/app-data/repository`, through a subPath
mount. It never sees a person's journal, profile, or attachments. A second
claim, `enhancements.wiki.otterwiki.persistence` (`joshua-otterwiki-data`
unless you set `existingClaim`), holds `/app-data`: its accounts, its
settings, and its search database, apart from the wiki.

Otter Wiki needs no Secret. It writes its own `SECRET_KEY` into
`/app-data/settings.cfg` on first start. Open the site and register an
account; the first account becomes the admin.

Otter Wiki runs `git init` in the wiki on first start, so a `.git` directory
appears in `wiki/`. Joshua ignores dot-directories.

Otter Wiki serves plain HTTP behind its own login, and the session cookie
crosses the wire on each request. Terminate TLS at the ingress, and keep the
host off the public internet unless you mean to publish your notes.

The [Otter Wiki documentation](https://otterwiki.com/Configuration) is the
reference for every setting it reads. `docs/enhancements.md` has the Docker
Compose side of this same choice, and the folder contract every wiki frontend
follows.

## System prompt snippets

`core.userPrompts` adds your own instructions to the system prompt of every
session, with no image build. Each key is a file name that ends in `.md`, and
each value is the Markdown:

```yaml
core:
  userPrompts:
    10-house-rules.md: |
      ## House rules

      - Keep replies short.
      - Use metric units.
```

The chart puts the files in a ConfigMap, `joshua-user-prompts`, and mounts it as
the prompts `user/` directory of core. The composer sorts the files by name and
appends them after the kernel files, on every profile. A change to the values
restarts core. The chart stops with an error when a name does not end in `.md`,
or when the name is `README.md`, because the composer does not load these
files. When `userPrompts` is empty, core uses the `user/` directory in the
image. See [docs/config.md](../../docs/config.md#system-prompt-snippets).

## What the chart does not expose

Only `channels` has an Ingress, and only when you enable it. `core` holds the
agent and `gateway` holds every upstream credential, so neither is reachable
from outside the namespace.

`channels` needs an Ingress only when a channel gets a message pushed to it,
such as the iMessage webhook from BlueBubbles. Telegram polls out and needs
none.

```yaml
ingress:
  enabled: true
  className: nginx
  host: joshua.example.net
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
  tls:
    enabled: true
    # Empty means "<host>-tls".
    secretName: joshua-channels-tls
```

The chart stops with an error when `ingress.enabled` is true and
`ingress.host` is empty, because an Ingress with no host takes every request
that reaches the class. One host belongs to one Ingress: the admission webhook of
the controller refuses a second Ingress with the same host and path.

## Images

The three images share a tag, because they ship together. An empty
`image.tag` means the chart's `appVersion`. The chart builds each reference as
`<registry>/<repository>/joshua-ai-<component>:<tag>`.

Set `core.image`, `channels.image`, or `gateway.image` to a whole reference to
ignore that block for one container, such as a build in your own registry:

```yaml
core:
  image: registry.example.net/joshua/core:local-1
```

A package on a registry can be private, and that is a different setting from
the visibility of the repository. Check the package page after the first
release. When the package is private, name a pull secret in
`imagePullSecrets`.

## Run main, or a branch

A push to any branch, `main` included, builds the three images for amd64 and
tags them with the full commit SHA, as
`<registry>/<repository>/joshua-ai-<component>:<sha>`. A second tag,
`branch-<name>`, moves with each push, so `branch-main` is always the newest
commit on `main`. A branch build is not a release: it has no release page and
no packaged chart.

To follow `main` with ArgoCD, point the chart source at `main` and take the
image tag from the commit ArgoCD resolved:

```yaml
spec:
  sources:
    - repoURL: https://github.com/jakehigg/joshua-ai.git
      path: charts/joshua
      targetRevision: main
      helm:
        parameters:
          - name: image.tag
            value: $ARGOCD_APP_REVISION
```

A feature branch works the same way: set `targetRevision` to its name. Each
push then renders the chart of the new commit with the images of the same
commit. ArgoCD can see a commit before its build ends. The new pod waits in
`ImagePullBackOff` until the images arrive, and a container with the
`Recreate` strategy is down for that time. Use this on an instance that you
test, not on one that people use.

Without ArgoCD, the simple mutable option is `image.tag: branch-main`. It
moves to the newest commit on `main` at your next `helm upgrade`, with no
parameter to compute.

The chart version on `main` still carries the last release's version, while
its templates are newer. An empty `image.tag` against a chart from `main`
pulls that release's images, which may not match your templates. A release
tag is the only place the chart and its images are guaranteed to agree.

## Versions

The chart version and the application version are always the same. The chart
and the three containers ship together, and an interface between them can
change in any release before 1.0, so a chart must never meet an image it did
not ship with.

This makes an install safe by default: leave `image.tag` empty and the chart
pulls the images of its own version. Set `image.tag` only to pin a build you
made yourself, and then keep the chart at the version those images came from.
