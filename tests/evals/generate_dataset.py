"""Regenerate tests/evals/.dataset.json — single-turn goldens synthesized from
the repo docs with deepeval's Synthesizer.

    uv run --group evals --with chromadb python tests/evals/generate_dataset.py

chromadb is added on demand: only this script needs it, and it has open
advisories with no fixed release (they concern its server, not used here).

Generation + critique run on the OpenRouter judge (judge.py); context
construction uses ziro's own local MiniLM embeddings because OpenRouter
exposes no embeddings endpoint (deepeval's default embedder is OpenAI-only).
"""

from __future__ import annotations

from pathlib import Path

from deepeval.models import DeepEvalBaseEmbeddingModel
from deepeval.synthesizer import Synthesizer
from deepeval.synthesizer.config import ContextConstructionConfig, StylingConfig

from judge import make_judge

REPO = Path(__file__).resolve().parents[2]
OUT_DIR = Path(__file__).parent


class MiniLMEmbedder(DeepEvalBaseEmbeddingModel):
    """ziro's sentence-transformers model as the synthesizer embedder."""

    def __init__(self) -> None:
        self._embeddings = None
        super().__init__(model="all-MiniLM-L6-v2")

    def load_model(self):
        if self._embeddings is None:
            from ziro.core.embeddings import get_provider

            self._embeddings = get_provider().get()
        return self._embeddings

    def embed_text(self, text: str) -> list[float]:
        return self.load_model().embed_query(text)

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return self.load_model().embed_documents(texts)

    async def a_embed_text(self, text: str) -> list[float]:
        return self.embed_text(text)

    async def a_embed_texts(self, texts: list[str]) -> list[list[float]]:
        return self.embed_texts(texts)

    def get_model_name(self) -> str:
        return "all-MiniLM-L6-v2 (ziro EmbeddingsProvider)"


def main() -> None:
    docs = sorted(str(p) for p in (REPO / "docs").glob("*.md"))
    docs.append(str(REPO / "README.md"))
    judge = make_judge()
    synthesizer = Synthesizer(
        model=judge,
        styling_config=StylingConfig(
            scenario=(
                "Developers using the ziro terminal AI agent who ask it about "
                "its own features, configuration, architecture, and workflows"
            ),
            task=(
                "Answer questions about the ziro agent accurately, grounded in "
                "the repository's documentation, reading files or searching "
                "indexed docs when needed"
            ),
            input_format=(
                "Natural language developer questions, occasionally naming "
                "CLI commands, YAML policy files, or module paths"
            ),
            expected_output_format=(
                "A concise, technically accurate answer grounded in the ziro "
                "documentation"
            ),
        ),
    )
    synthesizer.generate_goldens_from_docs(
        document_paths=docs,
        include_expected_output=True,
        max_goldens_per_context=2,
        context_construction_config=ContextConstructionConfig(
            embedder=MiniLMEmbedder(),
            critic_model=judge,
            max_contexts_per_document=2,
            chunk_size=1024,
        ),
    )
    # save_as refuses dotted file names; write then rename to the
    # tests/evals/.dataset.json contract the eval suite loads.
    out = Path(
        synthesizer.save_as(
            file_type="json", directory=str(OUT_DIR), file_name="dataset"
        )
    )
    final = OUT_DIR / ".dataset.json"
    final.unlink(missing_ok=True)
    out.rename(final)
    print(f"wrote {final} ({len(synthesizer.synthetic_goldens)} goldens)")


if __name__ == "__main__":
    main()
