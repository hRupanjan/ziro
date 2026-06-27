"""DeepAgent package.

F24: configure HuggingFace offline mode **first** — before any submodule import can
pull in ``transformers``/``huggingface_hub`` (whose offline flag is frozen at import).
See :mod:`app._hf_bootstrap`.
"""

from app._hf_bootstrap import configure_hf_offline

configure_hf_offline()
