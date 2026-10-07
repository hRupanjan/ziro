# Outside-project media via `@` and drag-and-drop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a user share a screenshot (or any media file) that lives outside the project, mid-conversation, by typing `@~/Pictures/shot.png` or by dropping the file onto the terminal, without copying it into the project.

**Architecture:** Two changes. (1) `parse_refs` (shared by the TUI, `-p`, the plain REPL and queued jobs) accepts a reference whose *typed* path points outside the project when it is a media file, under the same rules `--attach` already uses (deny rules, size caps, `attachments.enabled`); outside text files and folders get a refusal notice instead of silently staying prose. (2) The TUI input turns a paste that consists only of existing file paths (what a terminal emits on drag-and-drop) into `@` references, so the parser in (1) takes over.

**Tech Stack:** Python 3.11, Textual 8.2 (`TextArea._on_paste`, bracketed paste is enabled on Windows too), stdlib `os.path`, `urllib.parse`, pytest.

**Spec:** this plan carries its own spec (agreed in the PR #125 thread, 2026-10-06): items 1 and 2 of the proposal. Clipboard image paste (item 3) and an outside-path picker (item 4) are out of scope.

## Spec

1. `@<path>` where the path *as typed* (after `~` expansion) lies outside the project:
   - existing media file (image, audio, video, PDF): attached natively, exactly like `--attach`;
   - deny-listed (any path component matches `deny_paths`): refused with `[refused: sensitive path: <raw>]`;
   - existing text file, binary file or folder: refused with a notice naming the rule;
   - path that does not exist: stays literal text, no notice (unchanged rule, keeps `@/team` prose);
   - size caps (`max_bytes`) and `attachments.enabled` apply (already enforced in `build_human_message`).
2. A project path that only *resolves* outside through a symlink stays refused (`escapes project root`), as today. Only an explicitly typed outside location (absolute, `~`, or `..`) opts in.
3. With `fs.confine: false` nothing changes (outside paths already resolve).
4. TUI: a paste whose every whitespace-separated token is an existing file or folder (quoted, single-quoted, backslash-escaped on POSIX, or a `file://` URI) is inserted as `@` references instead of raw text: project-relative for paths inside the project, absolute for outside ones, quoted when they contain a space. Any other paste is inserted unchanged.
5. Docs say all of the above.

## Global Constraints

- No em-dashes in user-facing text (notices, docs, comments users see).
- Keep `mypy .` green; no declared `Any`.
- No new dependencies.
- Never write stdout/stderr from the graph background thread (nothing here should, but do not add prints).
- `pytest`: serial or `-n 4` max, never `-n auto`.
- Notice strings are user-facing: plain words, no jargon, no em-dashes.

## Review Focus

1. **Windows drive paths** (`@C:\Users\me\Pictures\shot.png`, and the same with a trailing comma). Expected: attached; the trailing-punctuation retry still works. Test in Task 1.
2. **Symlink inside the project pointing outside** (a cloned repo's `logo.png -> ~/Pictures/passport.jpg`). Expected: refused as today, never uploaded. Test in Task 1 (skips where symlinks are unavailable, runs on CI/WSL).
3. **Ordinary text paste that happens to contain a path-like word** (`see /tmp and fix it`). Expected: inserted unchanged. Test in Task 2.
4. **Dropped path with spaces** in each terminal style: Windows Terminal `"C:\My Pics\a.png"`, GNOME `'/home/u/My Pics/a.png' `, macOS `/Users/u/My\ Pics/a.png`. Expected: one `@"..."` reference. Test in Task 2.
5. **macOS `/tmp` vs `/private/tmp`** (path typed through a symlinked ancestor of the project root). Expected: treated as inside the project, not as an outside file. Test in Task 1 (simulated with a symlinked root; skips without symlinks).

---

## Branch

`#125` (`feat/at-file-references`) is not merged yet. Create `feat/at-outside-media` from `feat/at-file-references`. Open the PR against `master` once #125 merges (or against `feat/at-file-references` if asked to stack).

```bash
git checkout feat/at-file-references && git pull --ff-only
git checkout -b feat/at-outside-media
```

## File Structure

- Modify `packages/ziro-core/src/ziro/io/references.py`: outside-media branch in `_to_ref`, two small helpers. Owns everything about what an `@` token resolves to.
- Modify `app/tui/widgets.py`: pure `paste_as_refs()` next to `at_token` / `at_insert`, and `ChatInput._on_paste`. Owns the input box.
- Modify `apps/docs/interfaces/file-references.mdx`, `.claude/skills/configuring-ziro-agents/config-files-reference.md`: docs.
- Tests: `tests/test_references.py`, `tests/test_tui_at_picker.py`, `tests/test_tui.py`.

---

### Task 1: `@` accepts outside-project media

**Files:**
- Modify: `packages/ziro-core/src/ziro/io/references.py` (`_to_ref`, new `_outside_path`, new `_outside_ref`, module docstring)
- Modify: `apps/docs/interfaces/file-references.mdx` (Syntax bullets, "Files outside the project")
- Modify: `.claude/skills/configuring-ziro-agents/config-files-reference.md` (the `@path` paragraph after the attachments block)
- Test: `tests/test_references.py`

**Interfaces:**
- Consumes: `resolve_project_path(path, cfg) -> (Path | None, str)`, `is_denied(target, cfg) -> bool`, `is_gitignored` (all `ziro.fs.tools`); `classify(path) -> Kind`, `MEDIA_KINDS` (`ziro.io.media`); `WORKSPACE_ROOT` (`ziro.core.paths`, imported into `references` so tests can monkeypatch `references.WORKSPACE_ROOT`).
- Produces: `parse_refs(text, max_refs, fs_cfg) -> (list[Ref], list[str])` unchanged signature. For an outside media ref, `Ref.rel` is the token as typed (e.g. `~/Pictures/shot.png`), `Ref.path` the resolved absolute path. Notice text for outside non-media: `@<raw>: outside the project, only media files (image, audio, video, PDF) can be referenced from there`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_references.py` (the `ws` fixture makes `tmp_path / "proj"` the project, so `tmp_path` itself is outside):

```python
import os


def test_outside_media_absolute_is_attached(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    refs, notes = _parse(f"what is in @{img}")
    assert [(r.rel, r.kind, r.path) for r in refs] == [(str(img), "image", img.resolve())]
    assert notes == []


def test_outside_media_with_trailing_comma(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    refs, _ = _parse(f"see @{img}, please")
    assert [r.kind for r in refs] == ["image"]


def test_outside_media_quoted_with_space(ws, tmp_path):
    (tmp_path / "My Pics").mkdir()
    img = tmp_path / "My Pics" / "a.png"
    img.write_bytes(_PNG)
    refs, notes = _parse(f'see @"{img}"')
    assert [r.kind for r in refs] == ["image"] and notes == []


def test_outside_media_via_home(ws, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Pictures").mkdir(parents=True)
    (home / "Pictures" / "shot.png").write_bytes(_PNG)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    refs, notes = _parse("look @~/Pictures/shot.png")
    assert [(r.rel, r.kind) for r in refs] == [("~/Pictures/shot.png", "image")]
    assert notes == []


def test_outside_media_via_dotdot(ws, tmp_path):
    (tmp_path / "desk.png").write_bytes(_PNG)
    refs, _ = _parse("look @../desk.png")
    assert [(r.rel, r.kind) for r in refs] == [("../desk.png", "image")]


def test_outside_text_refused_with_notice(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("no")
    refs, notes = _parse("@../outside.txt")
    assert refs == []
    assert notes == ["@../outside.txt: outside the project, only media files "
                     "(image, audio, video, PDF) can be referenced from there"]


def test_outside_folder_refused_with_notice(ws, tmp_path):
    (tmp_path / "pics").mkdir()
    refs, notes = _parse(f"@{tmp_path / 'pics'}")
    assert refs == [] and "outside the project" in notes[0]


def test_outside_home_text_gets_notice_not_silence(ws, tmp_path, monkeypatch):
    # Before this change @~/... was always left as prose with no notice.
    home = tmp_path / "home"
    home.mkdir()
    (home / "notes.md").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    refs, notes = _parse("@~/notes.md")
    assert refs == [] and "outside the project" in notes[0]


def test_outside_deny_listed_refused(ws, tmp_path):
    # Deny floor (SENSITIVE_DENY_DEFAULTS): ".git" component, ".env" name.
    (tmp_path / ".git").mkdir()
    key = tmp_path / ".git" / "id.png"
    key.write_bytes(_PNG)
    secret = tmp_path / ".env"
    secret.write_text("x")
    refs, notes = _parse(f"@{key} @{secret}")
    assert refs == []
    assert notes == [f"[refused: sensitive path: {key}]", f"[refused: sensitive path: {secret}]"]


def test_outside_missing_stays_literal(ws, tmp_path):
    assert _parse(f"@{tmp_path / 'nope.png'} and @/team") == ([], [])


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")


def test_project_symlink_to_outside_media_still_refused(ws, tmp_path):
    secret = tmp_path / "passport.jpg"
    secret.write_bytes(_PNG)
    _symlink_or_skip(ws / "logo.jpg", secret)
    refs, notes = _parse("@logo.jpg")
    assert refs == [] and "escapes project root" in notes[0]


def test_path_through_symlinked_root_counts_as_inside(ws, tmp_path):
    # macOS: /tmp/proj is /private/tmp/proj. A path typed through the alias
    # must be treated as a project path (text allowed), not an outside one.
    alias = tmp_path / "alias"
    _symlink_or_skip(alias, ws)
    refs, notes = _parse(f"@{alias / 'src' / 'a.py'}")
    assert [(r.rel, r.kind) for r in refs] == [("src/a.py", "text")] and notes == []


def test_outside_media_build_turn_respects_disabled(ws, tmp_path):
    from ziro.io.attachments import AttachmentConfig, build_turn
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    human, _ = build_turn(f"@{img}", None, AttachmentConfig(enabled=False), FsConfig(), "t")
    assert "attachments are disabled" in human.additional_kwargs["ziro_notices"][0]
```

Replace the old escape test (its expectation changes from the generic refusal to the outside-text notice; the new `test_outside_text_refused_with_notice` covers it):

```python
def test_escape_refused_with_notice(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("no")
    refs, notes = _parse("@../outside.txt")
    assert refs == [] and "outside the project" in notes[0]
```

Check the `ws` fixture: it must create `src/a.py` (it does, `test_basic_and_quoted` uses it). Add `import pytest` / `from pathlib import Path` at the top if not already imported (both already are).

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_references.py -q -p no:cacheprovider`
Expected: the new outside-media tests FAIL (refs empty, notices say `escapes project root` or are empty); symlink tests SKIP on Windows without privilege.

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/io/references.py`, add `import os`, extend the docstring, and add the helpers above `_to_ref`:

```python
"""``@path`` references in user input, and ``--attach`` paths.

A token counts only at the start of the input or after whitespace, and only
when it resolves to an existing path, so prose like ``me@x.com`` or ``@team``
is left alone. Resolution reuses ``read_file``'s confinement and deny rules,
and also refuses gitignored paths (media never passes through ``read_file``,
so the check has to live here too).

A path typed as outside the project (absolute, ``~`` or ``..``) may name a
media file, like ``--attach``: the user wrote that location themselves. Text
outside stays unreadable (``read_file`` is confined), so it gets a notice."""
```

```python
def _outside_path(expanded: str) -> Path | None:
    """The typed path, made absolute against the project root without
    following symlinks, when it points outside the project; else ``None``.
    A project path that only resolves outside through a symlink does not
    count (the user did not ask for an outside file), and neither does a path
    typed through an alias of the project root (macOS ``/tmp`` vs
    ``/private/tmp``)."""
    root = WORKSPACE_ROOT.resolve()
    p = Path(expanded)
    lexical = Path(os.path.abspath(p if p.is_absolute() else root / p))
    if lexical.is_relative_to(root) or lexical.is_relative_to(os.path.abspath(WORKSPACE_ROOT)):
        return None
    return None if lexical.resolve().is_relative_to(root) else lexical


def _outside_ref(raw: str, typed: Path, fs_cfg: FsConfig) -> tuple[Ref | None, str]:
    from ziro.fs.tools import is_denied

    target = typed.resolve()
    if not target.exists():
        return None, ""  # prose like @/team
    if is_denied(typed, fs_cfg) or is_denied(target, fs_cfg):
        return None, f"[refused: sensitive path: {raw}]"
    kind = classify(target)
    if kind not in MEDIA_KINDS:
        return None, (f"@{raw}: outside the project, only media files "
                      "(image, audio, video, PDF) can be referenced from there")
    return Ref(rel=raw, path=target, kind=kind), ""
```

Then in `_to_ref`, expand `~` and route outside paths before the project resolution (only when confinement is on; with `confine: false` the existing path already resolves outside paths):

```python
def _to_ref(raw: str, fs_cfg: FsConfig) -> tuple[Ref | None, str]:
    from ziro.fs.scratch import is_scratch_uri
    from ziro.fs.tools import is_gitignored, resolve_project_path

    if is_scratch_uri(raw):
        return None, ""
    try:
        expanded = os.path.expanduser(raw)
        if fs_cfg.confine and (outside := _outside_path(expanded)) is not None:
            return _outside_ref(raw, outside, fs_cfg)
        target, reason = resolve_project_path(expanded, fs_cfg)
        if target is None:
            # Only a path the user really wrote (it exists) earns a refusal;
            # anything else stays literal prose, no notice.
            p = Path(expanded)
            return None, reason if (p if p.is_absolute() else WORKSPACE_ROOT / p).exists() else ""
        # ... rest unchanged (exists check, gitignore, rel, Ref)
```

Keep the existing `except (OSError, ValueError)` around the whole body: `os.path.abspath` / `Path.resolve` raise `ValueError` on NUL bytes, which `test_nul_byte_token_returns_nothing` pins.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_references.py tests/test_build_turn.py tests/test_expand_refs.py -q -p no:cacheprovider`
Expected: all PASS (symlink tests SKIP on Windows without privilege).

- [ ] **Step 5: Docs**

`apps/docs/interfaces/file-references.mdx`, Syntax section, replace the outside-paths bullet:

```markdown
- `deny_paths` entries (secrets, policy files, `.git`) and gitignored paths are
  refused with a notice.
- A path outside the project (absolute, `~/...` or `../...`) works for media
  files: `@~/Pictures/shot.png`, `@C:\Users\me\Desktop\shot.png`. Text files and
  folders outside the project are refused with a notice, because the agent can
  only read inside the project. A project file that is a symlink to somewhere
  outside is refused too.
```

Replace the start of "## Files outside the project" (keep the `--attach` example that follows):

```markdown
## Files outside the project

Reference outside media directly with `@`, as above, at any point in the
conversation. You can also drag a file onto the terminal window: the TUI turns
the dropped path into an `@` reference.

`--attach <path>` does the same from the command line, in an interactive session
or with `-p`. It is repeatable and applies to the first message.
```

`.claude/skills/configuring-ziro-agents/config-files-reference.md`, the paragraph starting `` `@path` / `@"path with spaces"` ``: change "`--attach <path>` may point outside the project (media only)" to "`@` and `--attach` may point outside the project for media files only (absolute, `~`, `..`); outside text/folders are refused with a notice".

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/io/references.py tests/test_references.py apps/docs/interfaces/file-references.mdx .claude/skills/configuring-ziro-agents/config-files-reference.md
git commit -m "feat(refs): @ accepts media files outside the project"
```

---

### Task 2: Drag-and-drop (paste of file paths) becomes `@` references

**Files:**
- Modify: `app/tui/widgets.py` (new `paste_as_refs` next to `at_insert`; `ChatInput._on_paste`)
- Test: `tests/test_tui_at_picker.py`, `tests/test_tui.py`

**Interfaces:**
- Consumes: Task 1's parser accepts absolute outside media paths and `@"..."` quoting (no code dependency, only behavior); `WORKSPACE_ROOT` from `ziro.core.paths`.
- Produces: `paste_as_refs(text: str, root: Path, *, posix: bool = os.name != "nt") -> str | None`. Returns the replacement text (each ref formatted `@path ` or `@"path" `, joined, one trailing space) or `None` to insert the paste unchanged.

- [ ] **Step 1: Write the failing unit tests**

Append to `tests/test_tui_at_picker.py`:

```python
from pathlib import Path

from app.tui.widgets import paste_as_refs


@pytest.fixture
def files(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x")
    out = tmp_path / "My Pics"
    out.mkdir()
    (out / "a.png").write_bytes(b"x")
    (tmp_path / "b.png").write_bytes(b"x")
    return root, tmp_path


def test_paste_outside_file_becomes_absolute_ref(files):
    root, outside = files
    p = outside / "b.png"
    assert paste_as_refs(str(p), root) == f"@{p} "


def test_paste_inside_file_becomes_relative_ref(files):
    root, _ = files
    assert paste_as_refs(str(root / "src" / "a.py"), root) == "@src/a.py "


def test_paste_double_quoted_with_space(files):  # Windows Terminal
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(f'"{p}"', root) == f'@"{p}" '


def test_paste_single_quoted_with_trailing_space(files):  # GNOME Terminal
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(f"'{p}' ", root, posix=True) == f'@"{p}" '


def test_paste_backslash_escaped_space_posix(files):  # macOS Terminal, iTerm2
    root, outside = files
    p = outside / "My Pics" / "a.png"
    escaped = str(p).replace(" ", "\\ ")
    assert paste_as_refs(escaped, root, posix=True) == f'@"{p}" '


def test_paste_file_uri(files):  # some Linux file managers
    root, outside = files
    p = outside / "My Pics" / "a.png"
    assert paste_as_refs(p.as_uri(), root) == f'@"{p}" '


def test_paste_several_files(files):
    root, outside = files
    a, b = root / "src" / "a.py", outside / "b.png"
    assert paste_as_refs(f'"{a}" "{b}"', root) == f"@src/a.py @{b} "


def test_paste_of_prose_is_untouched(files):
    root, outside = files
    assert paste_as_refs(f"see {outside} and fix it", root) is None
    assert paste_as_refs("hello world", root) is None
    assert paste_as_refs("", root) is None


def test_paste_with_missing_file_is_untouched(files):
    root, outside = files
    assert paste_as_refs(f'"{outside / "b.png"}" "{outside / "nope.png"}"', root) is None
```

Note on Windows: `str(p)` is a `C:\...` path; the `posix=False` default must not treat its backslashes as escapes. The `posix=True` tests also run on Windows: single-quoted input is taken verbatim, and the escaped-space test works because unescaping only touches a `\` followed by a character that is not a word character, `\` or `/` (so `\U` in `C:\Users` and `\M` in `\My` are kept, `\ ` becomes a space). Implement exactly that rule (Step 3).

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_tui_at_picker.py -q -p no:cacheprovider`
Expected: FAIL with `ImportError: cannot import name 'paste_as_refs'`.

- [ ] **Step 3: Implement `paste_as_refs`**

In `app/tui/widgets.py`, below `at_insert` (add `import os` and `from pathlib import Path` at the top if missing; `re` is already imported):

```python
_PASTE_TOKEN = re.compile(r'"([^"]+)"|\'([^\']+)\'|((?:\\.|\S)+)')
_POSIX_ESCAPE = re.compile(r"\\([^\w\\/])")  # "\ " "\(" "\'" but not "\U" in C:\Users


def paste_as_refs(text: str, root: Path, *, posix: bool = os.name != "nt") -> str | None:
    """What a terminal pastes when a file is dropped on it, as ``@`` references.
    ``None`` (insert the paste as is) unless every token is an existing path."""
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname

    refs: list[str] = []
    for m in _PASTE_TOKEN.finditer(text.strip()):
        raw = m.group(1) or m.group(2) or m.group(3)
        if m.group(3) and posix:
            raw = _POSIX_ESCAPE.sub(r"\1", raw)
        if raw.startswith("file://"):
            raw = url2pathname(unquote(urlparse(raw).path))
        p = Path(raw).expanduser()
        if not (p.is_absolute() and p.exists()) or '"' in raw:
            return None
        resolved, base = p.resolve(), root.resolve()
        shown = resolved.relative_to(base).as_posix() if resolved.is_relative_to(base) else raw
        refs.append(f'@"{shown}"' if " " in shown else f"@{shown}")
    return " ".join(refs) + " " if refs else None
```

Why absolute-only: a dropped file is always pasted as an absolute path (or a `file://` URI); requiring it keeps a pasted relative word like `README.md` as plain text.

On Windows, `url2pathname("/C:/x/My%20Pics/a.png")` after `unquote` gives `C:\x\My Pics\a.png`; on POSIX it gives the path unchanged. `Path.as_uri()` in the test produces the matching form on each OS.

- [ ] **Step 4: Run to verify the unit tests pass**

Run: `uv run pytest tests/test_tui_at_picker.py -q -p no:cacheprovider`
Expected: PASS.

- [ ] **Step 5: Write the failing widget test**

Append to `tests/test_tui.py` (uses the file's existing `_FakeRunner` and `ZiroTUI`):

```python
async def test_dropped_file_path_becomes_at_reference(tmp_path, monkeypatch):
    from textual import events

    from app.tui import widgets
    from app.tui.widgets import ChatInput

    img = tmp_path / "shot.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(widgets, "WORKSPACE_ROOT", tmp_path / "proj")
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one(ChatInput)
        inp.value = "what is in"
        inp.post_message(events.Paste(str(img)))
        await pilot.pause()
        assert inp.value == f"what is in @{img} "
        inp.value = ""
        inp.post_message(events.Paste("plain words"))
        await pilot.pause()
        assert inp.value == "plain words"
```

Run: `uv run pytest tests/test_tui.py::test_dropped_file_path_becomes_at_reference -q -p no:cacheprovider`
Expected: FAIL (`AttributeError: module 'app.tui.widgets' has no attribute 'WORKSPACE_ROOT'`, then the raw path inserted).

- [ ] **Step 6: Implement `ChatInput._on_paste`**

In `app/tui/widgets.py` add `from ziro.core.paths import WORKSPACE_ROOT` to the imports (module level, so the test can monkeypatch it), and to `ChatInput`:

```python
    async def _on_paste(self, event: events.Paste) -> None:
        # Dropping a file on the terminal pastes its path; make it an @ reference
        # (the parser decides what is allowed). Any other paste is untouched.
        refs = None if self.read_only else paste_as_refs(event.text, WORKSPACE_ROOT)
        if refs is None:
            await super()._on_paste(event)
            return
        event.stop()
        event.prevent_default()
        row, col = self.cursor_location
        before = self.document.get_line(row)[:col]
        self.insert(refs if not before or before[-1].isspace() else " " + refs)
```

`paste_as_refs` is defined later in the module than `ChatInput`; that is fine because it is looked up at call time.

- [ ] **Step 7: Run the widget and picker tests**

Run: `uv run pytest tests/test_tui.py tests/test_tui_at_picker.py -q -p no:cacheprovider`
Expected: PASS.

- [ ] **Step 8: Manual check on a real terminal**

Run `ziro` in Windows Terminal, type `what is in`, drag a PNG from Explorer onto the window. Expected: the input shows `what is in @C:\...\shot.png ` (quoted if the path has spaces); Enter sends it and the transcript shows `attached: C:\...\shot.png`. Repeat with a `.txt` from the Desktop: the notice `...: outside the project, only media files ... can be referenced from there` appears and nothing is attached. Record the result in the PR description. If the drop arrives as keystrokes instead of a paste on some terminal, note the terminal in the PR; no code change for it in this plan.

- [ ] **Step 9: Docs**

`apps/docs/interfaces/file-references.mdx`, "## Picker" section, add at the end:

```markdown
Dropping a file onto the terminal window inserts it as an `@` reference
(project-relative inside the project, the full path outside it). Pasted text
that is not a list of existing file paths is inserted as is.
```

- [ ] **Step 10: Commit**

```bash
git add app/tui/widgets.py tests/test_tui.py tests/test_tui_at_picker.py apps/docs/interfaces/file-references.mdx
git commit -m "feat(tui): dropping a file on the input inserts an @ reference"
```

---

### Task 3: Whole-branch verification

- [ ] **Step 1:** `uv run mypy .` → `Success: no issues found`.
- [ ] **Step 2:** `uv run pytest -q -n 4 -p no:cacheprovider tests -m "not e2e" --ignore=tests/evals` → all pass apart from known flakes; rerun any failure alone before calling it a flake.
- [ ] **Step 3:** Live `-p` check: `ziro -p "what colour is this? @<abs path to a red PNG outside the project>"` with a vision model (`gemini-2.5-flash-lite` worked for #125). Expected: correct answer and `[ziro] attached: <path>` on stderr.
- [ ] **Step 4:** Symlink tests: run `tests/test_references.py` in WSL (or rely on CI) so the two symlink tests actually execute.
- [ ] **Step 5:** Push and open the PR (see Branch section for the base).
