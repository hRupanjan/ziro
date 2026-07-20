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
├── next.config.ts          # text/plain headers for the scripts
└── public/                 # install scripts + brand assets, served at /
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

Then add `ziro-agent.com` as the production domain. Verify after the first
deploy that `https://ziro-agent.com/install.sh` returns `200` with
`content-type: text/plain`.
