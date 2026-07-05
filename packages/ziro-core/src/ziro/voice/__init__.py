"""Voice I/O: push-to-talk speech-in / speech-out around the interactive turn.

Pure I/O — no graph, no LLM call. STT produces the text that feeds the existing
build_human_message path; TTS consumes the post-output-guard reply text. Backends
are pluggable (STTBackend / TTSBackend protocols), selected by voice_policy.yaml,
and default OFF — a missing/disabled config makes the whole surface invisible.
"""
