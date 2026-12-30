# The frontend of the viewer

The React app of the viewer. It is the whole interface: every screen is a
route of its router, and it reads one JSON API under `/api/v1/`. The gateway
image builds it (see `gateway/Dockerfile`) and copies `dist/` into
`joshua_gateway/static/`, which `joshua_gateway/viewer_spa.py` mounts at `/`.
With no build in the image, the viewer logs
`no frontend build; the React pages are off` and serves the JSON API alone.

`/` is the chat: the app sends the browser to the chat of the person who is
signed in, which the session names, and the wiki is `/wiki/`, from the
navigation.

The shell comes from the route alone, so no call holds the first paint. `App`
reads `GET /api/v1/session` for every screen under it and renders the route
while that answer is on its way: the shell is on the screen with no item in
its navigation, and the items appear when the answer is there
(`SessionWaitingContext`). Each panel reads its own data, shows its own
placeholder, and keeps its own error, so a slow or refused call fills in or
fails in one panel and the rest of the page works. The tree of the wiki is
the wiki page's own, and it reads one folder at a time
(`src/shell/treeSource.ts`).

## Work on it

```
cd gateway/frontend
npm ci
npm run dev        # the app on :5173, the JSON routes proxied to :8000
npm run typecheck
npm test
npm run build
```

`src/index.css` imports the two stylesheets of the viewer:
`joshua_gateway/ui/joshua-ui.css`, the master copy of the shared Joshua look,
which is never edited in a copy, and `src/viewer.css`, which holds what only
the viewer needs. The images of the look are in `public/`.

Every box that scrolls asks for it with `overflow-y: auto`, so a browser
gives it a bar only where its content overflows, and `src/index.css` styles
the bars once for the whole app: thin, with a thumb that is invisible at rest
and takes a colour while the pointer is over the box or the focus is in it. A
device with no pointer keeps the bar of its own system. The message box of the
composer grows with its text, and it turns its own `overflow-y` to `auto` only
at the maximum height, where it stops growing (`src/chat/Composer.tsx`).

Every text size in those stylesheets is a rem of the root font, so the one
rule on `html` in `src/index.css` sizes the whole app. `src/textSize.ts`
holds the size of this device: the Profile page writes the choice to
localStorage, nowhere else, and `main.tsx` puts it on the root element before
React renders, so a reload never paints the wrong size first.

Every JSON route of the viewer is under `/api/v1/`. `src/api/client.ts` holds
the base and sends the credentials of the page.

## The installed app

The viewer is a progressive web app, scoped to `/`: the whole viewer
installs, never the chat alone. `public/manifest.webmanifest` names it,
`public/sw.js` is its service worker, and `src/pwa.ts` registers the worker
in a build.

Add to Home Screen, from the address of the instance, puts a Joshua icon, the
elephant on the dark square, on the home screen. The `start_url` of the
manifest is `/`, so it opens at the chat, with no address bar and no browser
chrome, on the same dark background (`#080d17`), and it signs in as the
browser does. Every screen of the viewer is in it, the wiki among them,
because its scope is the whole app. On a slow network the shell comes from
the cache and the page is there at once; the data behind it still comes from
the network, because the worker caches no answer under `/api/v1/`. The tree
of the wiki is the one answer the browser's own cache keeps: it carries an
`ETag`, so a reload of the wiki page asks and gets 304 with no body.

A new build reaches an installed app on its own. The build writes an id into
`dist/sw.js` in place of `__BUILD_ID__` (`src/buildStamp.ts`). The id is
`BUILD_ID` when that variable is set, else a hash of the built `index.html`,
which names every hashed asset. Every build has a different worker, so the
browser installs it and its activate drops the cache of every older build.

The page asks for a new worker (`src/pwa.ts`) when it turns visible, on
focus, when the network returns, and every 30 minutes while it is visible.
When a new worker takes over a page that already had one, a hidden page
reloads at once. A visible page shows the toast "Joshua was updated" with a
Reload button, and reloads the next time it turns visible. A page reloads at
most once for a new worker, and not while a chat send is uploading.

The manifest declares `logo-192.png` and `logo-512.png`, both `purpose:
"any"`. It declares no maskable icon: the mark fills the square to its edges,
so a circular mask would cut the ear and the tusk.

Notifications are two handlers of that same worker, because a scope holds one
worker: `push` shows what the payload names, and `notificationclick` brings
the window to the path it names. `src/push.ts` is the rest — the permission,
the subscription, and the test send — and "Notifications on this device", on
the Profile page (`DeviceNotifications` in `src/pages/ProfileSettings.tsx`),
is where a person taps. A subscription is one person's and one device's, so it
is not a control of a workspace.
[docs/notifications.md](../../docs/notifications.md) has the whole flow,
including the home-screen requirement of iOS.

`src/shell/sections.ts` is the one source of the navigation.
`src/shell/AppNav.tsx` draws it as a drawer on a phone, and
`src/shell/panels.ts` keeps the folds of the desktop. A section carries a
`migrated` flag, which every section now has: the item is a router link, not
a plain `<a>`.
