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
├── logo/              # navbar logos (light/dark)
└── images/            # svg/, png/, animated/ brand assets
```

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
| Neon (lt) | `#9FD11E` | accents on light surfaces  |
| Ink       | `#0E100F` | rings and text on light    |
| Bone      | `#E8EAE3` | rings and text on dark     |
| Muted     | `#8A8F86` | secondary text             |

Headings use Space Grotesk 600, matching the wordmark.
