"""The Skills panel for the Ziro TUI — a read-only popup over the skills library.

Opened by ``/skills`` (or :meth:`ZiroTUI.action_open_skills`). A
:class:`textual.screen.ModalScreen` that lists every skill the agent can reach
(``ziro.core.skills_catalog.list_skills``) with its name + description. It is
purely informational — it never runs a turn or mutates state — so it is safe to
open while a turn is in flight.

The library is read on a worker thread (it walks every skill and plugin on disk,
seconds on a large library), so the popup opens at once with a loader.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.markdown import Markdown as RichMarkdown
from rich.markup import escape
from rich.text import Text
from rich.theme import Theme as RichTheme
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, LoadingIndicator, Static

from ziro_cli.tui.theme import active
from ziro.core.skills_catalog import skill_source_tag

if TYPE_CHECKING:
    from ziro.core.skills_catalog import SkillInfo
    from ziro_cli.tui.theme import Palette


class _Description:
    """A skill description as Rich Markdown in the palette's colours.

    Rich's defaults draw code as cyan on black and code blocks on Monokai's
    background, which clash with the theme (black boxes on a light one)."""

    def __init__(self, text: str, p: "Palette") -> None:
        ansi = "ansi_dark" if p.dark else "ansi_light"  # token colours only, no background
        self._md = RichMarkdown(text, style=p.muted, code_theme=ansi)
        self._theme = RichTheme({"markdown.code": f"bold {p.foreground}"})

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        # Inline code takes its style from the console theme, not from code_theme.
        with console.use_theme(self._theme):
            yield from console.render(self._md, options)


class SkillsModal(ModalScreen[None]):
    """Scrollable list of the agent's skills (name, id, description). View-only.

    ``skills`` renders that list directly; without it the modal loads the library
    (narrowed to ``scope``) off the UI thread and shows a loader meanwhile."""

    BINDINGS = [("escape", "dismiss", "Close"), ("enter", "dismiss", "Close")]

    def __init__(
        self, skills: "list[SkillInfo] | None" = None, *, scope: set[str] | None = None,
    ) -> None:
        super().__init__()
        self._skills = skills
        self._scope = scope

    def compose(self) -> ComposeResult:
        with Vertical(id="skills-panel"):
            yield Static(self._title(), id="skills-title", classes="modal-title")
            with VerticalScroll(id="skills-list"):
                if self._skills is None:
                    yield LoadingIndicator(id="skills-loading")
                else:
                    yield from self._entries(self._skills)
            yield Static(
                "↑↓ · PgUp/PgDn  scroll      Esc  close", classes="modal-hint"
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="skills-close", variant="primary")

    def on_mount(self) -> None:
        if self._skills is None:
            self._load()

    def _title(self) -> str:
        return "Skills: loading…" if self._skills is None else f"Skills: {len(self._skills)} available"

    def _entries(self, skills: "list[SkillInfo]") -> list[Widget]:
        p = active()
        if not skills:
            return [Static(f"[{p.muted}]No skills found. Add skills under skills/"
                           f"<name>/SKILL.md.[/{p.muted}]")]
        out: list[Widget] = []
        for sk in skills:
            # One bordered entry per skill: bold accent name (with its id)
            # over the description rendered as Markdown (muted, subordinate).
            # A single Static per entry: a Markdown widget plus a container each
            # took about 1.5 s to lay out for 68 skills.
            title = (
                f"[b]{escape(sk.name)}[/b]  [dim]{escape(sk.skill_id)}[/dim]"
                if sk.skill_id != sk.name
                else f"[b]{escape(sk.name)}[/b]"
            )
            title += f"  [dim]· {escape(skill_source_tag(sk))}[/dim]"
            body: list[RenderableType] = [Text.from_markup(title)]
            if sk.description:
                body.append(_Description(sk.description, p))
            out.append(Static(Group(*body), classes="skill-entry"))
        return out

    @work(exclusive=True, group="skills-load")
    async def _load(self) -> None:
        # Looked up at call time so a test can monkeypatch skills_catalog.list_skills.
        from ziro.core.skills_catalog import list_skills

        try:
            skills: list[SkillInfo] | None = await asyncio.to_thread(list_skills, scope=self._scope)
            error = ""
        except Exception as exc:  # noqa: BLE001 - shown in the popup, never a crash
            skills, error = None, f"{type(exc).__name__}: {exc}"
        if not self.is_attached:  # closed before the library finished loading
            return
        # Taken before any await: the popup can close mid-mount, and a query on a
        # torn-down screen raises NoMatches, which would fail the worker and the app.
        box = self.query_one("#skills-list", VerticalScroll)
        heading = self.query_one("#skills-title", Static)
        if skills is None:
            p = active()
            await box.mount(Static(f"[{p.muted}]Could not load the skills library: {escape(error)}[/{p.muted}]"))
            title = "Skills: unavailable"
        else:
            self._skills = skills
            await box.mount_all(self._entries(skills))
            title = self._title()
        if not self.is_attached:
            return
        # The loader and title change only once the entries are mounted: no blank flash.
        await box.query("#skills-loading").remove()
        heading.update(title)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)
