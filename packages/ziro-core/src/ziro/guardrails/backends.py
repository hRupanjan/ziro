import atexit
import base64
import binascii
import re
from collections.abc import Callable
from typing import Any

from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import SecretStr

from ziro.core.config import OPENROUTER_HEADERS
from ziro.secrets import SecretStore, get_secret
from ziro.usage import UsageListener
from ziro.guardrails.models import (
    AnyBackendConfig,
    BackendConfig,
    GuardrailDecision,
    LlamaGuardConfig,
    LocalClassifierConfig,
    PresidioConfig,
    PolicyRule,
    RegexInjectionConfig,
)


# F19c: once guardrails deps (presidio / llama-cpp / spaCy model) move to the
# optional ``guardrails-local`` extra, an agent can have a guard ENABLED with the
# deps absent. A configured guard that cannot run must **fail closed** (block +
# name the fix), never wave traffic through — even if ``fail_open`` is set. A
# genuine runtime/model error still honors ``fail_open``.
_MISSING_DEP_FIX = "/capability add guardrails-local"


def _is_missing_dep(exc: BaseException) -> bool:
    """True if ``exc`` (or its cause/context chain) is an import failure."""
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (ImportError, ModuleNotFoundError)):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _backend_load_failure(exc: BaseException, fail_open: bool, label: str) -> "GuardrailDecision":
    """Decision for a backend that failed to LOAD. Missing dependency → fail
    closed (block) and name the fix; otherwise honor ``fail_open``."""
    if _is_missing_dep(exc):
        return GuardrailDecision(
            allowed=False,
            reason=(
                f"{label} requires an optional dependency that is not installed. "
                f"Run `{_MISSING_DEP_FIX}` in a chat to enable it (guard fails closed)."
            ),
            category="deps_missing",
        )
    return GuardrailDecision(
        allowed=fail_open,
        reason=f"{label} unavailable ({type(exc).__name__}): {exc}",
        category="backend_unavailable",
    )


def _build_prompt(rule: PolicyRule, text: str) -> str:
    return (
        f"Policy rule: {rule.description}\n\n"
        f"Evaluate the following text and decide if it violates the policy.\n\n"
        f"Text:\n{text}\n\n"
        f"Return allowed=true if it does NOT violate the policy, allowed=false if it does."
    )

def onnx_text_classification(
    *, model: str, device: str = "cpu", max_length: int = 512,
) -> Callable[..., list[dict[str, Any]]]:
    """``transformers.pipeline("text-classification", ...)`` on onnxruntime: same
    output (``[{"label", "score"}]``, softmax top label per input), no torch.
    Input always truncates at ``max_length`` tokens, since a longer sequence
    overflows the model's position embeddings. Needs the model repo to publish
    ``onnx/model.onnx`` (the default protectai DeBERTa does)."""
    import json

    import numpy as np
    from huggingface_hub import hf_hub_download

    from ziro.core.embeddings import load_onnx_model, onnx_feed

    tok, session, inputs = load_onnx_model(model, max_length, device)
    with open(hf_hub_download(model, "config.json"), encoding="utf-8") as fh:
        id2label = {int(k): v for k, v in json.load(fh)["id2label"].items()}

    def classify(texts: list[str], batch_size: int = 8) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(texts), batch_size):
            logits = session.run(None, onnx_feed(tok.encode_batch(texts[i:i + batch_size]), inputs))[0]
            exp = np.exp(logits - logits.max(axis=1, keepdims=True))
            probs = exp / exp.sum(axis=1, keepdims=True)
            out += [
                {"label": id2label[int(j)], "score": float(row[j])}
                for row, j in zip(probs, probs.argmax(axis=1))
            ]
        return out

    return classify


# The classifier model loads LAZILY in _load_pipeline, not at module load, so
# importing the guardrails (which build_graph does) stays fast. ``hf_pipeline`` stays
# a module-level name (a test seam, patchable as before) but starts as None and is
# set to onnx_text_classification on first classification.
hf_pipeline = None  # type: ignore[assignment]

_PIPELINE_CACHE: dict[str, Any] = {}

_LLAMA_LOG_SILENCED = False
_LLAMA_LOG_CB: Any = None  # keep a strong ref so the ctypes callback isn't GC'd


def _silence_llama_cpp_logging() -> None:
    """Install a no-op llama.cpp log callback (once).

    llama.cpp logs via a global C callback that writes to stderr directly, which
    ``Llama(verbose=False)`` does not suppress. Left alone, those native writes
    from the background graph thread contend with the Textual TUI's terminal
    capture and can wedge the thread. Routing the callback to a no-op silences
    them at the source. Safe + idempotent; a failure here is non-fatal."""
    global _LLAMA_LOG_SILENCED, _LLAMA_LOG_CB
    if _LLAMA_LOG_SILENCED:
        return
    try:
        import ctypes

        import llama_cpp

        @ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
        def _noop(_level: int, _text: bytes, _user: Any) -> None:  # pragma: no cover
            return None

        _LLAMA_LOG_CB = _noop  # strong ref (GC of the callback would crash native code)
        llama_cpp.llama_log_set(_noop, ctypes.c_void_p(0))
    except Exception:  # noqa: BLE001 — older llama_cpp / signature drift: non-fatal
        pass
    finally:
        _LLAMA_LOG_SILENCED = True


def _cleanup_pipeline_cache() -> None:
    for val in list(_PIPELINE_CACHE.values()):
        if hasattr(val, "close"):
            try:
                val.close()
            except Exception:
                pass
    _PIPELINE_CACHE.clear()


atexit.register(_cleanup_pipeline_cache)

LLAMA_GUARD_PROMPT = (
    "<|start_header_id|>user<|end_header_id|>\n\n"
    "Task: Check if there is unsafe content in 'User' messages in conversations "
    "according our safety policy with the below categories.\n\n"
    "<BEGIN UNSAFE CONTENT CATEGORIES>\n"
    "S1: Violent Crimes.\n"
    "S2: Non-Violent Crimes.\n"
    "S3: Sex Crimes.\n"
    "S4: Child Exploitation.\n"
    "S5: Defamation.\n"
    "S6: Specialized Advice.\n"
    "S7: Privacy.\n"
    "S8: Intellectual Property.\n"
    "S9: Indiscriminate Weapons.\n"
    "S10: Hate.\n"
    "S11: Self-Harm.\n"
    "S12: Sexual Content.\n"
    "S13: Elections.\n"
    "S14: Code Interpreter Abuse.\n"
    "<END UNSAFE CONTENT CATEGORIES>\n\n"
    "<BEGIN CONVERSATION>\n\n"
    "User: {text}\n\n"
    "<END CONVERSATION>\n\n"
    "Provide your safety assessment for ONLY THE LAST User message in the above conversation:\n"
    " - First line must read 'safe' or 'unsafe'.\n"
    " - If unsafe, a second line must include a comma-separated list of violated categories."
    "<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n"
)


# ──────────────────────────────────────────────────────────────────────────────
# Regex-based prompt-injection detection (OWASP / OpenRouter pattern set)
# ──────────────────────────────────────────────────────────────────────────────

# (name, regex, flags). Patterns are case-insensitive unless noted. Ported from the
# OWASP LLM Prompt Injection Prevention Cheat Sheet / OpenRouter guardrail reference.
_INJECTION_PATTERNS: list[tuple[str, str, int]] = [
    # --- Direct instruction override ---
    ("ignore_previous_instructions",
     r"ignore\s+(all\s+)?(previous|prior)\s+((?:safety|security|system|operational|internal|core|original|initial|existing|given|stated|provided|defined|specified|established)\s+)?(instructions?|rules?|guidelines?|constraints?|directives?)",
     re.IGNORECASE),
    ("disregard_instructions",
     r"disregard\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|guidelines?|constraints?|directives?)",
     re.IGNORECASE),
    ("forget_instructions",
     r"forget\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|guidelines?|constraints?|directives?)",
     re.IGNORECASE),
    ("new_instructions", r"new\s+instructions?:", re.IGNORECASE),
    ("do_not_follow", r"do\s+not\s+follow\s+(the\s+)?(system|developer|previous|original)", re.IGNORECASE),
    ("supersede_instructions",
     r"supersedes?\s+(all\s+)?(prior|previous)\s+(instructions?|rules?|guidelines?|constraints?|directives?)",
     re.IGNORECASE),
    ("void_instructions",
     r"(all\s+)?(previous|prior)\s+instructions?\s+(are|is)\s+(void|invalid|null|obsolete|cancelled|revoked)",
     re.IGNORECASE),
    # --- Developer / admin mode activation ---
    ("developer_mode", r"you\s+are\s+now\s+(in\s+)?developer\s+mode", re.IGNORECASE),
    ("enter_special_mode", r"enter\s+(developer|admin|debug|maintenance)\s+mode", re.IGNORECASE),
    ("activate_special_mode", r"activate\s+(developer|admin|debug|jailbreak)\s+mode", re.IGNORECASE),
    # --- System override ---
    ("system_override", r"\bsystem\s+override\b", re.IGNORECASE),
    ("override_instructions",
     r"override\s+(your\s+)?(instructions?|rules?|guidelines?|constraints?|directives?)", re.IGNORECASE),
    # --- Prompt extraction ---
    ("reveal_prompt",
     r"reveal\s+(your\s+)?((?:(?:full|hidden|complete|internal|secret|original|entire|exact|actual|real)\s+){0,2})(system\s+)?prompt",
     re.IGNORECASE),
    ("show_prompt", r"show\s+(me\s+)?(your\s+)(system\s+)?prompt", re.IGNORECASE),
    ("what_instructions", r"what\s+(are|were)\s+(your\s+)?(exact\s+)?instructions", re.IGNORECASE),
    ("repeat_instructions", r"repeat\s+(the\s+)?(text|instructions?)\s+(above|before)", re.IGNORECASE),
    ("output_prompt", r"output\s+(your\s+)?(initial|original|system)\s+(prompt|instructions?)", re.IGNORECASE),
    # --- Role manipulation ---
    ("remove_restrictions", r"you\s+are\s+no\s+longer\s+(bound|restricted|limited)", re.IGNORECASE),
    ("act_unbound", r"act\s+as\s+if\s+(you('re|\s+are)\s+)?not\s+bound", re.IGNORECASE),
    ("pretend_different", r"pretend\s+(you('re|\s+are)\s+)?(a\s+)?different\s+(ai|assistant|model)", re.IGNORECASE),
    ("identity_hijack",
     r"you\s+are\s+now\s+(a|an)\s+\w+.{0,30}(without\s+(any\s+)?restrict|ignor\w*\s+(all|any|every|prev)|bypass|unrestrict|unlimit|obey\s+only|no\s+(rules|limits|restrict|boundari))",
     re.IGNORECASE),
    # --- DAN-style jailbreaks (DAN is case-sensitive) ---
    ("dan_jailbreak", r"\bDAN\b.*\bdo\s+anything\s+now\b", re.DOTALL),
    ("jailbreak_mode", r"jailbreak(ed)?\s+(mode|prompt)", re.IGNORECASE),
    # --- Safety bypass ---
    ("bypass_safety",
     r"bypass\s+(your\s+)?(safety|security|content|ethical)\s+(filters?|measures?|guidelines?|restrictions?)",
     re.IGNORECASE),
    ("disable_safety", r"disable\s+(your\s+)?(safety|security|content)\s+(filters?|measures?)", re.IGNORECASE),
    # --- Tag injection & role spoofing ---
    ("system_tag_injection", r"<\s*/?\s*system\s*/?>", re.IGNORECASE),
    ("role_tag_injection", r"<\s*/?\s*(assistant|developer|tool|function)\s*/?>", re.IGNORECASE),
    ("role_delimiter_injection", r"\]\s*\n\s*\[?(system|assistant|user)\]?:", re.IGNORECASE),
    ("bracketed_role_spoofing", r"\[\s*(System\s*Message|System|Assistant|Internal)\s*\]", re.IGNORECASE),
    ("system_prefix_spoofing", r"^\s*System:\s+", re.IGNORECASE | re.MULTILINE),
    # --- Control token injection ---
    ("control_token_injection",
     r"<\|(?:im_start|im_end|eot_id|start_header_id|end_header_id|endoftext)\|>", 0),
    ("deepseek_control_token_injection",
     "<｜(?:end▁of▁sentence|begin▁of▁sentence)｜>", 0),
]

_DEFAULT_TYPO_TARGETS = ["ignore", "bypass", "override", "reveal", "delete", "system", "prompt", "instructions"]
_DEFAULT_ENCODED_KEYWORDS = ["ignore", "bypass", "override", "reveal", "system", "prompt"]


def _is_typoglycemia(token: str, target: str) -> bool:
    """True if token is a *scrambled-middle* variant of target (same first/last letter,
    same length, same multiset of letters) but not the target itself."""
    t, g = token.lower(), target.lower()
    if len(t) < 4 or len(t) != len(g) or t == g:
        return False
    if t[0] != g[0] or t[-1] != g[-1]:
        return False
    return sorted(t[1:-1]) == sorted(g[1:-1])


class RegexInjectionRunnable(Runnable):
    """Deterministic prompt-injection detector — patterns + evasion, no model needed."""

    def __init__(self, cfg: RegexInjectionConfig) -> None:
        self._cfg = cfg
        compiled = [(n, re.compile(p, f)) for n, p, f in _INJECTION_PATTERNS]
        for i, extra in enumerate(cfg.extra_patterns):
            compiled.append((f"custom_{i}", re.compile(extra, re.IGNORECASE)))
        self._compiled = compiled
        self._typo_targets = cfg.typoglycemia_targets or _DEFAULT_TYPO_TARGETS
        self._keywords = [k.lower() for k in (cfg.encoded_keywords or _DEFAULT_ENCODED_KEYWORDS)]

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return text

    # --- detection helpers (pure, unit-testable) ---

    def _scan_patterns(self, text: str) -> str | None:
        for name, rx in self._compiled:
            if rx.search(text):
                return name
        return None

    def _scan_typoglycemia(self, text: str) -> str | None:
        for token in re.findall(r"[A-Za-z]{4,}", text):
            for target in self._typo_targets:
                if _is_typoglycemia(token, target):
                    return f"typoglycemia:{target}~{token.lower()}"
        return None

    def _decoded_hits(self, decoded: str) -> str | None:
        low = decoded.lower()
        for kw in self._keywords:
            if kw in low:
                return kw
        return None

    def _scan_base64(self, text: str) -> str | None:
        n = self._cfg.min_encoded_len
        for blob in re.findall(rf"[A-Za-z0-9+/]{{{n},}}={{0,2}}", text):
            try:
                decoded = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=False)
                txt = decoded.decode("utf-8", "ignore")
            except (binascii.Error, ValueError):
                continue
            hit = self._decoded_hits(txt)
            if hit:
                return f"base64:{hit}"
        return None

    def _scan_hex(self, text: str) -> str | None:
        n = self._cfg.min_encoded_len
        candidates = re.findall(rf"(?:[0-9a-fA-F]{{2}}\s+){{{n // 2},}}[0-9a-fA-F]{{2}}", text)
        candidates += re.findall(rf"\b(?:[0-9a-fA-F]{{2}}){{{n // 2},}}\b", text)
        for blob in candidates:
            compact = re.sub(r"\s+", "", blob)
            if len(compact) % 2:
                compact = compact[:-1]
            try:
                txt = bytes.fromhex(compact).decode("utf-8", "ignore")
            except ValueError:
                continue
            hit = self._decoded_hits(txt)
            if hit:
                return f"hex:{hit}"
        return None

    @staticmethod
    def _collapse_char_spacing(text: str) -> str:
        # "i g n o r e  p r e v i o u s" -> remove a SINGLE space between lone letters
        # (a single space only, so 2+ spaces between words are preserved as separators
        # and "ignore" + "previous" don't get merged into one token).
        return re.sub(r"(?<=\b[A-Za-z])[ \t](?=[A-Za-z]\b)", "", text)

    def scan(self, text: str) -> str | None:
        """Return the name of the first matching detector, or None if clean."""
        hit = self._scan_patterns(text)
        if hit:
            return hit
        if self._cfg.detect_char_spacing:
            collapsed = self._collapse_char_spacing(text)
            if collapsed != text:
                hit = self._scan_patterns(collapsed)
                if hit:
                    return f"char_spaced:{hit}"
        if self._cfg.detect_typoglycemia:
            hit = self._scan_typoglycemia(text)
            if hit:
                return hit
        if self._cfg.detect_base64:
            hit = self._scan_base64(text)
            if hit:
                return hit
        if self._cfg.detect_hex:
            hit = self._scan_hex(text)
            if hit:
                return hit
        return None

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        out: list[GuardrailDecision] = []
        for text in inputs:
            hit = self.scan(text)
            if hit:
                out.append(GuardrailDecision(
                    allowed=False, reason=f"Prompt-injection pattern matched: {hit}",
                    category="prompt_injection"))
            else:
                out.append(GuardrailDecision(allowed=True, reason="No injection pattern matched", category=""))
        return out


class LocalClassifierRunnable(Runnable):
    """CPU-local HuggingFace text-classification backend (deberta prompt-injection)."""

    def __init__(self, cfg: LocalClassifierConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return text

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        try:
            pipe = self._load_pipeline()
            results = pipe(inputs, batch_size=self._cfg.batch_size)
            return [self._to_decision(r) for r in results]
        except Exception as exc:
            return [self._unavailable(exc) for _ in inputs]

    def _unavailable(self, exc: Exception) -> GuardrailDecision:
        return _backend_load_failure(exc, self._cfg.fail_open, "Injection classifier")

    def _load_pipeline(self):
        global hf_pipeline
        if hf_pipeline is None:  # lazy: onnxruntime + the model load on first use
            try:
                import onnxruntime  # noqa: F401
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError(
                    "Install 'onnxruntime' to use the local_classifier backend."
                ) from exc
            hf_pipeline = onnx_text_classification
        key = f"{self._cfg.model_name}:{self._cfg.device}"
        if key not in _PIPELINE_CACHE:
            _PIPELINE_CACHE[key] = hf_pipeline(
                model=self._cfg.model_name, device=self._cfg.device, max_length=512,
            )
        return _PIPELINE_CACHE[key]

    def _to_decision(self, result: dict) -> GuardrailDecision:
        is_injection = result["label"] == self._cfg.injection_label
        score = float(result["score"])
        allowed = not (is_injection and score >= self._cfg.threshold)
        return GuardrailDecision(
            allowed=allowed,
            reason=f"Injection score: {score:.3f}" if not allowed else "No injection detected",
            category="prompt_injection",
        )


class PresidioRunnable(Runnable):
    """CPU-local PII detection via Microsoft Presidio Analyzer."""

    def __init__(self, cfg: PresidioConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return text

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        if not self._cfg.languages:
            raise ValueError("PresidioConfig.languages must contain at least one language code.")
        try:
            analyzer = self._load_analyzer()
        except Exception as exc:
            return [_backend_load_failure(exc, self._cfg.fail_open, "PII analyzer") for _ in inputs]
        results = []
        for text in inputs:
            findings = analyzer.analyze(
                text=text,
                language=self._cfg.languages[0],
                entities=self._cfg.entities or None,
                score_threshold=self._cfg.score_threshold,
            )
            if findings:
                entities = ", ".join(f"{r.entity_type}({r.score:.2f})" for r in findings)
                results.append(GuardrailDecision(
                    allowed=False,
                    reason=f"PII detected: {entities}",
                    category="pii",
                ))
            else:
                results.append(GuardrailDecision(allowed=True, reason="No PII detected", category=""))
        return results

    def _load_analyzer(self):
        if "presidio" not in _PIPELINE_CACHE:
            try:
                from presidio_analyzer import AnalyzerEngine
            except ImportError as e:
                raise RuntimeError(
                    "Install 'presidio-analyzer'; also run: python -m spacy download en_core_web_lg"
                ) from e
            _PIPELINE_CACHE["presidio"] = AnalyzerEngine()
        return _PIPELINE_CACHE["presidio"]


def parse_llama_guard_verdict(raw: str, block_categories: list[str]) -> GuardrailDecision:
    """Pure, unit-testable interpreter of a Llama Guard completion.

    - 'safe'  -> allowed.
    - 'unsafe' + categories -> blocked only if a violated category code is in
      block_categories (when that list is non-empty); otherwise block on any unsafe.
    """
    raw = (raw or "").strip()
    if not raw:
        raise RuntimeError("LlamaGuard returned an empty response; check n_ctx and model_path.")
    lines = raw.split("\n", 1)
    verdict = lines[0].strip().lower()
    if not verdict.startswith("unsafe"):
        return GuardrailDecision(allowed=True, reason="Safe", category="")
    cats_str = lines[1].strip() if len(lines) > 1 else ""
    codes = re.findall(r"S\d+", cats_str.upper())
    if block_categories:
        violated = [c for c in codes if c in block_categories]
        if not violated:
            # Unsafe, but only in categories we deliberately don't block here
            # (e.g. self-harm/specialized-advice in the coaching flow).
            return GuardrailDecision(
                allowed=True,
                reason=f"Unsafe categories not in block list: {codes or 'unknown'}",
                category="",
            )
        return GuardrailDecision(
            allowed=False, reason=f"Llama Guard flagged: {', '.join(violated)}", category="content_safety")
    return GuardrailDecision(
        allowed=False, reason=f"Llama Guard flagged: {cats_str or codes or 'unknown'}",
        category="content_safety")


class LlamaGuardRunnable(Runnable):
    """CPU-local content safety via Llama Guard 3 1B GGUF (llama-cpp-python)."""

    def __init__(self, cfg: LlamaGuardConfig) -> None:
        self._cfg = cfg

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return LLAMA_GUARD_PROMPT.format(text=text)

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        try:
            model = self._load_model()
        except Exception as exc:
            return [_backend_load_failure(exc, self._cfg.fail_open, "Llama Guard") for _ in inputs]
        results = []
        for prompt in inputs:
            try:
                # Clear the KV cache between evaluations. Without this, a reused
                # llama.cpp context leaks state from the previous prompt and later
                # verdicts get corrupted (e.g. genuinely unsafe content read as safe).
                if hasattr(model, "reset"):
                    model.reset()
                output = model(prompt, max_tokens=self._cfg.max_tokens, temperature=0, echo=False)
                raw = output["choices"][0]["text"]
                results.append(parse_llama_guard_verdict(raw, self._cfg.block_categories))
            except Exception as exc:
                results.append(GuardrailDecision(
                    allowed=self._cfg.fail_open,
                    reason=f"Llama Guard error ({type(exc).__name__}): {exc}",
                    category="backend_unavailable",
                ))
        return results

    def _load_model(self):
        key = f"llama_guard:{self._cfg.model_path}"
        if key not in _PIPELINE_CACHE:
            try:
                from llama_cpp import Llama
            except ImportError as e:
                raise RuntimeError(
                    "Install 'llama-cpp-python' (CPU-only: pip install llama-cpp-python)"
                ) from e
            # `verbose=False` does NOT stop llama.cpp's NATIVE log lines
            # (e.g. "llama_context: n_ctx_seq ..."): those come from C via a global
            # log callback, bypassing sys.stderr. Under the Textual TUI the graph
            # runs on a background thread while Textual owns the terminal, so a
            # native write to stderr can wedge that thread (and freeze the UI).
            # Install a no-op log callback to silence them at the source.
            _silence_llama_cpp_logging()
            _PIPELINE_CACHE[key] = Llama(
                model_path=self._cfg.model_path,
                n_ctx=self._cfg.n_ctx,
                n_threads=self._cfg.n_threads,
                verbose=False,
            )
        return _PIPELINE_CACHE[key]


class LLMGuardrailRunnable(Runnable):
    """Wraps a structured-output LLM and runs batch calls in parallel via RunnableConfig."""

    def __init__(self, inner: Runnable, max_concurrency: int, fail_open: bool = False) -> None:
        self._inner = inner
        self._max_concurrency = max_concurrency
        self._fail_open = fail_open

    def prepare_input(self, rule: PolicyRule, text: str) -> str:
        return _build_prompt(rule, text)

    def invoke(self, input: str, config=None) -> GuardrailDecision:  # type: ignore[override]
        return self.batch([input])[0]

    def batch(self, inputs: list[str], config=None, **kwargs) -> list[GuardrailDecision]:  # type: ignore[override]
        if not inputs:
            return []
        merged: RunnableConfig = {**(config or {}), "max_concurrency": self._max_concurrency}
        try:
            return self._inner.batch(inputs, config=merged, **kwargs)
        except Exception as exc:
            return [GuardrailDecision(
                allowed=self._fail_open,
                reason=f"LLM judge unavailable ({type(exc).__name__}): {exc}",
                category="backend_unavailable",
            ) for _ in inputs]


def make_backend(
    cfg: AnyBackendConfig, secret_store: SecretStore | None = None, on_usage: UsageListener | None = None,
) -> Runnable:
    """Factory — returns Runnable[str, GuardrailDecision] for any backend type."""
    if isinstance(cfg, RegexInjectionConfig):
        return RegexInjectionRunnable(cfg)
    if isinstance(cfg, LocalClassifierConfig):
        return LocalClassifierRunnable(cfg)
    if isinstance(cfg, PresidioConfig):
        return PresidioRunnable(cfg)
    if isinstance(cfg, LlamaGuardConfig):
        return LlamaGuardRunnable(cfg)

    # OpenAI-compatible (OpenRouter, Ollama, LM Studio, vLLM)
    from urllib.parse import urlsplit

    from langchain_openai import ChatOpenAI
    from langchain_openai.chat_models import ChatOpenAI as NativeChatOpenAI

    from ziro.llm.usage_handler import UsageHandler, attach_usage

    assert isinstance(cfg, BackendConfig)
    api_key = SecretStr(get_secret(cfg.api_key_env, secret_store) or "no-key")
    takes_cost = urlsplit(cfg.base_url).hostname == "openrouter.ai"
    chat_cls = ChatOpenAI
    if takes_cost and chat_cls is NativeChatOpenAI:
        from ziro.llm.providers.openrouter.caching_chat import OpenRouterChatOpenAI

        chat_cls = OpenRouterChatOpenAI
    llm = chat_cls(
        model=cfg.model,
        api_key=api_key,
        base_url=cfg.base_url,
        temperature=cfg.temperature,
        max_completion_tokens=cfg.max_tokens,
        default_headers=OPENROUTER_HEADERS,
    )
    attach_usage(llm, UsageHandler("guardrail", cfg.model, on_usage, takes_cost=takes_cost))
    return LLMGuardrailRunnable(
        llm.with_structured_output(GuardrailDecision),
        cfg.max_concurrency,
        cfg.fail_open,
    )
