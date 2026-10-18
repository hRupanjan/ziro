# UI themes

A theme is a single YAML file declaring eight color slots. Drop one in any of the
discovery roots and it appears in `/theme` automatically — no code change.

## Discovery roots (later overrides earlier by `name`)

1. `ziro_cli/tui/themes/`: bundled with the CLI (this folder)
2. `./themes/` — project-local, share by committing to the repo
3. `~/.ziro/themes/` — personal, applies across projects

## Authoring a theme

Copy any file here (e.g. `ziro.yaml`, the shipped default) and change the colors:

```yaml
name: dracula          # unique id; also the /theme argument
label: Dracula         # shown in the /theme list
background: "#282A36"  # the app background
surface:    "#1E1F29"  # lifted panels (modal, input)
panel:      "#21222C"  # side pane / suggestions backdrop
foreground: "#F8F8F2"  # body text
primary:    "#FF79C6"  # accent 1 — you / focus / in-progress / input border
secondary:  "#8BE9FD"  # accent 2 — agent / section headers / borders
muted:      "#6272A4"  # dim meta text
error:      "#FF5555"  # error / refusal states only
```

All eight color slots are required (a missing one is skipped with a warning).
Hex values must be quoted (YAML reads an unquoted `#...` as a comment).

## Using it

- `/theme` — list available themes (current marked `→`)
- `/theme dracula` — switch live (TUI and REPL); the choice persists across restarts
- `python -m ziro_cli.main --user <id> --theme dracula` — launch in a theme (overrides the
  saved preference for that launch)

The chosen theme is remembered in `./data/ui_prefs.json`.
