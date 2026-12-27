# @ziro/web

`ziro-agent.com`. A landing page today. The intention is that it grows into a
web client that talks to a Ziro gateway, which is why it is a real Next.js app
rather than a static page.

## Develop

From the repo root:

```bash
pnpm install
pnpm --filter @ziro/web dev     # http://localhost:3100
```

Or from this directory:

```bash
pnpm dev      # next dev
pnpm build    # next build
pnpm check    # tsc --noEmit
pnpm start    # serve the production build
```

## It serves the install scripts

`public/install.sh` and `public/install.ps1` are the **only** copies in the
repository. Everything points at them:

```bash
curl -fsSL https://ziro-agent.com/install.sh | bash
iwr -useb https://ziro-agent.com/install.ps1 | iex
```

They live here rather than in `apps/docs` because Mintlify only serves an
allowlist of file extensions and `.sh` is not on it. Next.js serves anything in
`public/` at the URL root with no such restriction.

`next.config.ts` forces `Content-Type: text/plain` on both. Without it a browser
downloads them as an attachment; with it they open as readable text, so telling
people to read a script before piping it into a shell is honest advice rather
than a formality. Editing either file ships it on the next deploy.

## It serves the config schemas

`public/schemas/` holds the JSON Schemas for Ziro's YAML config, served at
`https://ziro-agent.com/schemas/v1/`. Editors use them for completion, hover
docs and typo detection. Like the install scripts, these are the **only**
copies in the repository.

They are generated from the Pydantic models, never edited by hand. From the
repo root:

```bash
ziro schema --write   # regenerate after changing a config model
ziro schema --check   # exit 1 if the committed files are out of date
```

`tests/test_config_schemas.py` fails until the committed files match the
models, so a stale schema cannot merge. A Pydantic upgrade can change the
generated output too; regenerate and commit when it does.

Versioning: within `v1` only additive changes are allowed (new optional fields,
new sections, widened enums, description changes). Removing or renaming a key,
narrowing a type, or making a field required means a new `v2/` directory, and
`v1/` stays published unchanged, because older installs keep pointing at it.

`next.config.ts` serves them as `application/schema+json` with
`Access-Control-Allow-Origin: *`, since browser-based editors fetch schemas
cross-origin.

## Analytics

Google Analytics loads only when `NEXT_PUBLIC_GA_ID` is set. Copy
`.env.example` to `.env.local` for local work, and set the same variable in the
Vercel project for production:

```bash
NEXT_PUBLIC_GA_ID=G-XXXXXXXXXX
```

Unset means no tag loads at all, which is the right behaviour for local
development, preview deployments, and forks. Two things to know:

- `NEXT_PUBLIC_` values are inlined into the client bundle at **build** time, so
  changing this in Vercel needs a redeploy before it takes effect.
- The ID is a public identifier, not a secret. Every site running GA serves it
  in the page source. `.env.local` is gitignored regardless.

The docs site has its own analytics config in `apps/docs/docs.json`, which takes
a literal ID because `docs.json` does not read environment variables.

## Redirects

`/docs` and everything under it forward to the documentation site with a 308:

```
/docs                   -> https://docs.ziro-agent.com
/docs/guides/providers  -> https://docs.ziro-agent.com/guides/providers
```

The `:path*` form preserves deep links, so a shared URL lands on the page it
names instead of the docs home page. These are permanent redirects, which
browsers cache aggressively. Flip `permanent: false` in `next.config.ts` before
deploying if `/docs` might later become a page on this site.

## Layout

```
apps/web/
├── app/
│   ├── layout.tsx          # fonts, metadata, Open Graph
│   ├── page.tsx            # the page: words, scene order, feature index
│   ├── globals.css         # brand tokens, navigation, film, feature index
│   ├── story.css           # the story's layouts and scroll distances
│   ├── story.ts            # one timeline from scroll position to picture
│   ├── scenes/
│   │   ├── geometry.ts     # the one coordinate system every scene draws in
│   │   ├── art.tsx         # each scene as server-rendered markup, finished state
│   │   ├── timelines.ts    # one GSAP timeline per scene, driven by the page
│   │   └── scenes.css      # how scenes look, shared with the social image
│   ├── Motion.tsx          # scrubbing, the live gate, the marker, the two buttons
│   ├── journey.ts          # carries the buttons from the marker to the closing mark
│   ├── hint.ts             # opens the sound button into a pill, once per visitor
│   ├── sense.ts            # when the page may be heard and felt
│   ├── sound.ts            # the voices, computed; loaded after the first click or key
│   ├── MotionGate.tsx      # loads GSAP and Motion.tsx once the page is readable
│   ├── Dial.tsx            # the scene marker, plain anchor links
│   ├── SteerRun.tsx        # /steer as one long line, the only sideways scene
│   ├── Film.tsx            # poster, then the video on click; upright on phones
│   └── InstallCommand.tsx  # OS tabs and copy button
├── next.config.ts          # /docs redirects + headers for the scripts and schemas
├── .env.example            # NEXT_PUBLIC_GA_ID template
└── public/                 # install scripts, config schemas, film, brand assets, served at /
```

## Design notes

One instrument carries the page: the gimbal from the mark. The neon Z is the
agent. The bone rings are your rules: the segmented ring is permissions, the
graduated one is the sandbox wall. The hero shows it as an object in 3D. As you
scroll it levels out, and every scene then happens to those same two rings.
Between scenes they lift back into the object, turn over, and lock down as the
rings of the next one. The Z only sways while they turn: it is a stack of flat
layers, and side-on it would come apart. Keep the colours honest: neon is the
agent and what it may do, bone is a rule, muted is anything standing by.

The words only finish a thought the scene has shown. A caption is a sentence; a
note is there only when a limit has to be said, such as the sandbox being opt-in.
The page stays under 180 words outside the mock-ups.

What the scenes show is real: the settings file works as written, the buttons
are the ones the approval dialog has, and the subagent and tool names exist.
Check a claim against the code before changing one. The agents differ: `default`
asks before it runs commands or writes files, `coder` does so only when
configured, so never write that Ziro always asks.

Type is Space Grotesk for words and JetBrains Mono for anything a terminal would
print. Colours are the brand tokens, mirrored from `apps/docs/style.css`; keep
the two in sync.

### Motion

- `art.tsx` renders every scene finished. `timelines.ts` rewinds it and plays it
  to exactly that state. So no JavaScript, reduced motion and the pause button
  all show the same complete picture, with nothing pinned.
- The scroll position is the clock. `story.ts` builds one timeline measured in
  pixels of scrolling, and `Motion.tsx` scrubs it. Scrolling back rewinds. Only
  the hero gimbal and the closing one move by themselves.
- Scrolling stays native. Each scene is a CSS `position: sticky` frame in a tall
  section, so anchors, reload and the back button need no help. The distances are
  the `--h`, `--p` and `--k` variables in `story.css` and nowhere else; the script
  reads them from there. The media query for the long layout is written twice, in
  `story.css` and as `LONG` in `Motion.tsx`, and the two have to match.
- The gate is real. Scrolling brings the call to the ring and only a button
  decides it. Scroll on without deciding and it goes on waiting. A decision
  survives scrolling on; scrolling back past the call rewinds it.
- GSAP with ScrollTrigger is the only motion library, and it loads after the
  page is readable. If it fails, the still page stays. Until it arrives the
  frames are opaque cards that slide over one another.
- Drawings are sized from the width and the height of the window (`svh`), so none
  is ever cut. The closing one shares the last window with the footer, and on a
  phone on its side the whole install command is in the first. Fixed controls have
  a reserved strip of their own.
- Animate `transform` and `opacity` only.

### Sound and touch

- Sounds belong to moments, not to scroll distance. Each scene in `timelines.ts`
  has a list of cues in its own seconds (`story.ts` for `/steer` and the
  handovers), played when that timeline passes them, softer and lower on the way
  back. When a tween moves, move its cue.
- Scrolling faster than anyone can watch, or a jump through the marker, plays one
  whoosh and the arrival. At most 8 voices at once and 10 a second. Nothing plays
  while the page is being placed: on load, on resize, on play.
- Browsers allow sound only after a click, a tap or a key. Until then nothing is
  downloaded or created and the speaker has no waves. Off is remembered. Pause,
  a hidden tab and the film playing with sound all silence the page.
- Once per visitor, soon after they begin to scroll, the sound button opens into a
  pill, "Turn on sound", for about six seconds (`hint.ts`). It opens only where it
  covers no text, link or button, and waits for the next free place otherwise.
- The strong moments also pulse on phones that can (`navigator.vibrate`), under the
  same switch. iPhones offer web pages no such thing, so they get sound only.
- The buttons ride in a lane along the right edge on their way between the marker
  and the closing mark. Keep it free: 50px on narrow layouts, the page's own margin
  on wide ones.

The film, its posters and its captions in `public/` are written by
`apps/launch-video`. That package also makes `og.png` from the hero's gimbal.

## Deploying to Vercel

The repository is a pnpm monorepo, so point the Vercel project at this
directory:

| Setting | Value |
| --- | --- |
| Root Directory | `apps/web` |
| Framework Preset | Next.js |
| Install Command | default (Vercel detects pnpm) |
| Build Command | default (`next build`) |
| Environment Variables | `NEXT_PUBLIC_GA_ID` for production |

Then add `ziro-agent.com` as the production domain. After the first deploy,
check both of the things that can only be confirmed in production:

```bash
curl -sI https://ziro-agent.com/install.sh | head -3   # 200, text/plain
curl -sI https://ziro-agent.com/docs | head -3         # 308 to docs.ziro-agent.com
curl -sI https://ziro-agent.com/schemas/v1/agent-settings.schema.json | head -5   # 200, application/schema+json
```
