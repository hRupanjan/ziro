"""Carbon palette for the DeepAgent UI (TUI + REPL).

Single source of truth for the redesign: a Textual ``Theme`` plus the two accent
constants used by the handful of direct-markup spots (TUI speaker labels, REPL
banner/prompts). Carbon-black background, two accents only — amber (primary) and
steel-blue (secondary); a muted red is reserved strictly for error states.
"""

from __future__ import annotations

from typing import Any

from textual.theme import Theme

# The two brand accents (+ neutral dim + a semantic error color).
AMBER = "#E8A33D"   # primary: you, focus, in-progress, prompt caret, tokens
STEEL = "#6FA8C7"   # secondary: agent, section headers, hairline borders
MUTED = "#6B7280"   # dim secondary text / meta / scroll hints
ERROR = "#C5524A"   # semantic only: error / refusal lines

CARBON = Theme(
    name="deepagent-carbon",
    primary=AMBER,
    secondary=STEEL,
    accent=AMBER,
    warning=AMBER,
    error=ERROR,
    success=STEEL,
    foreground="#D7D3CA",
    background="#0E0F13",
    surface="#15171C",
    panel="#1B1E25",
    dark=True,
    variables={
        "text-muted": MUTED,
        "border": STEEL,
        "border-blurred": MUTED,
    },
)


def apply_theme(app: Any) -> bool:
    """Register + activate the carbon theme on ``app``.

    Wrapped so a future Textual Theme-API change degrades to the built-in dark
    theme instead of wedging startup. Returns ``True`` on success, ``False`` if
    registration/activation raised.
    """
    try:
        app.register_theme(CARBON)
        app.theme = "deepagent-carbon"
        return True
    except Exception:  # noqa: BLE001 — never fail startup on a cosmetic step
        return False
