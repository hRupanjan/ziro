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
│   ├── page.tsx            # the page, and the "what you get" copy
│   ├── globals.css         # brand tokens and page styles
│   ├── Terminal.tsx        # the hero: a scripted replay of a real turn
│   ├── terminal.css
│   └── InstallCommand.tsx  # OS tabs and copy button
├── next.config.ts          # /docs redirects + headers for the scripts and schemas
├── .env.example            # NEXT_PUBLIC_GA_ID template
└── public/                 # install scripts, config schemas, brand assets, served at /
```

## Design notes

The hero is a recreation of the Ziro TUI, not a screenshot: the same header
(agent, flavour, model), transcript, todo and active-tools side pane, and the
status footer with its context meter. It replays one real debugging turn. The
page demonstrates the product instead of describing it.

Type is Space Grotesk for display and JetBrains Mono for anything that is
terminal or data. Colours are the brand tokens, mirrored from
`apps/docs/style.css`; keep the two in sync.

Motion respects `prefers-reduced-motion`: the replay renders its final state
immediately instead of animating.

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
