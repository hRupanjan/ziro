# Ziro docs

The Ziro documentation site, built with [Mintlify](https://mintlify.com).

## Develop

From the repo root:

```bash
pnpm install
pnpm docs          # turbo run dev --filter=@ziro/docs
```

Or from this directory:

```bash
pnpm dev           # mint dev  -> http://localhost:3000
pnpm build         # mint validate (strict; non-zero exit on warnings)
pnpm check         # mint broken-links
```

## Layout

```
apps/docs/
├── docs.json          # site config + navigation (owns the sidebar)
├── style.css          # Ziro brand theme
├── index.mdx          # landing page
├── quickstart.mdx
├── installation.mdx
├── concepts/          # how Ziro works
├── interfaces/        # TUI, slash commands, headless
├── guides/            # task-oriented how-tos
├── reference/         # CLI, config files, environment, SDK
├── icons/             # one icon per page, drawn for Ziro
├── logo/              # navbar logos (light/dark)
├── snippets/          # the pictures, as components
└── images/            # svg/, png/, animated/ brand assets, tui/ screens
```

## Icons

Every page has its own icon in `icons/`, and a card shows the icon of the page it
links to. They speak the language of the home page: a dot is the agent, a ring is a
boundary, a line is something moving. Icons shared with "Also on board" are the
same drawings as in `apps/web/app/page.tsx`, so change both together. Draw new ones
on a 24 by 24 grid with 1.9 wide strokes, in plain black: the site colours them.

Mintlify shows them as images, which CSS cannot recolour, so `style.css` leaves them
black on light, turns them bone with a filter on dark, and puts a lime tile behind
the page you are on or the link you point at. Keep the files plain black, or the
filter gives the wrong colour, and check a new one at 16 px, its size in the sidebar.

## Analytics

Google Analytics 4 is wired in `docs.json`:

```json
"integrations": {
  "ga4": { "measurementId": "G-XXXXXXXXXX" }
}
```

**Replace `G-XXXXXXXXXX` with the real Measurement ID** from Google Analytics
(Admin, then Data Streams, then your web stream). Until you do, the site loads
the GA script against a property that does not exist, which is harmless but
records nothing.

`docs.json` does not interpolate environment variables, so the ID has to be
committed literally. That is fine: a GA4 Measurement ID is not a secret. It is
served to every visitor in the page source of any site running GA, and it grants
no access to the analytics property. Use a build step to rewrite `docs.json`
only if you need different properties for staging and production.

## Adding a page

1. Create the `.mdx` file with `title` and `description` frontmatter.
2. Add its path to `navigation` in `docs.json`. A page not listed there does not
   appear in the sidebar.
3. Link to it with a root-relative path and no extension: `/guides/providers`.

## Brand

Monotone charcoal plus one neon lime. Tokens live in `style.css` and mirror the
source asset README.

| Token     | Hex       | Use                        |
| --------- | --------- | -------------------------- |
| Neon lime | `#C4F03C` | accents on dark surfaces   |
| Neon (lt) | `#9FD11E` | lines on light surfaces    |
| Ink       | `#0E100F` | rings and text on light    |
| Bone      | `#E8EAE3` | rings and text on dark     |
| Muted     | `#8A8F86` | secondary text             |
| Paper     | `#F4F5F0` | page background on light   |

Text and headings use Space Grotesk, code uses JetBrains Mono. Corners are 6 px.
Lime is never text on a light surface: it is an underline, a marker or a tile there,
and the words stay ink. New rules in `style.css` should use the `--z-*` tokens, which
swap with the theme.

The wordmark in `logo/` is drawn as outlines, because a page cannot lend its fonts to
an image.

## Pages and pictures

A page opens with one sentence, one picture and the shortest thing to do. Details stay
on the page in closed accordions, and what only helps an LLM goes in
`<Visibility for="agents">`, with a text version of each picture. When you turn a
heading into an accordion, give it the old anchor as `id`, so links keep working.

The pictures are components in `snippets/pictures.jsx`, coloured by the `.pic` rules in
`style.css`. The screens in `images/tui/` are Textual's own SVG export of the real
terminal UI with a fake runner, saved as WebP.
