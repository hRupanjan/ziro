"""The Skills panel for the Ziro TUI — a read-only popup over the skills library.

Opened by ``/skills`` (or :meth:`ZiroTUI.action_open_skills`). A
:class:`textual.screen.ModalScreen` that lists every skill the agent can reach
(``ziro.core.skills_catalog.list_skills``) with its name + description. It is
purely informational — it never runs a turn or mutates state — so it is safe to
open while a turn is in flight.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Markdown, Static

from ziro_cli.tui.theme import active
from ziro.core.skills_catalog import skill_source_tag

if TYPE_CHECKING:
    from ziro.core.skills_catalog import SkillInfo


class SkillsModal(ModalScreen[None]):
    """Scrollable list of the agent's skills (name, id, description). View-only."""

    BINDINGS = [("escape", "dismiss", "Close"), ("enter", "dismiss", "Close")]

    def __init__(self, skills: "list[SkillInfo]") -> None:
        super().__init__()
        self._skills = skills

    def compose(self) -> ComposeResult:
        p = active()
        with Vertical(id="skills-panel"):
            yield Static(
                f"Skills: {len(self._skills)} available",
                id="skills-title", classes="modal-title",
            )
            with VerticalScroll(id="skills-list"):
                if self._skills:
                    for sk in self._skills:
                        # One bordered entry per skill: bold accent name (with its id)
                        # over the description rendered as Markdown (muted, subordinate).
                        title = (
                            f"[b]{sk.name}[/b]  [dim]{sk.skill_id}[/dim]"
                            if sk.skill_id != sk.name
                            else f"[b]{sk.name}[/b]"
                        )
                        title += f"  [dim]· {skill_source_tag(sk)}[/dim]"
                        with Vertical(classes="skill-entry"):
                            yield Static(title, classes="skill-name")
                            if sk.description:
                                yield Markdown(sk.description, classes="skill-desc")
                else:
                    yield Static(
                        f"[{p.muted}]No skills found. Add skills under skills/"
                        f"<name>/SKILL.md.[/{p.muted}]"
                    )
            yield Static(
                "↑↓ · PgUp/PgDn  scroll      Esc  close", classes="modal-hint"
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="skills-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)
