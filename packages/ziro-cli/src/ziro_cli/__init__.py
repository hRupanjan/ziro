"""Ziro CLI front-end: the TUI, slash commands, onboarding, and console entry points.

F24: configure HuggingFace offline mode first, before any submodule import can
pull in ``transformers``/``huggingface_hub`` (the offline flag is frozen at first
import). Every front-end package must do this in its own ``__init__``.
"""
from ziro._hf_bootstrap import configure_hf_offline

configure_hf_offline()
