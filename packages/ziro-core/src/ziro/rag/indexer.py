"""Document indexing: load → split → embed → store."""

import os

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from ziro.core import config
from ziro.core.config import get_embeddings
from ziro.core.paths import resolve_workspace_data_dir

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200


def index_documents(sources: list[str], collection: str = "docs") -> int:
    """Load, split, embed, and store documents. Returns number of chunks indexed."""
    docs = _load_sources(sources)
    if not docs:
        print(f"No documents found in: {sources}")
        return 0

    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
    splits = splitter.split_documents(docs)
    embeddings = get_embeddings()

    if config.use_production():
        from langchain_postgres import PGVector

        PGVector.from_documents(
            documents=splits,
            embedding=embeddings,
            collection_name=collection,
            connection=config.get_database_url(),
            pre_delete_collection=False,
        )
    else:
        from langchain_community.vectorstores import FAISS

        faiss_base = str(resolve_workspace_data_dir())
        os.makedirs(faiss_base, exist_ok=True)
        vs = FAISS.from_documents(splits, embeddings)
        vs.save_local(os.path.join(faiss_base, f"faiss_{collection}"))

    print(f"Indexed {len(splits)} chunks into '{collection}'")
    return len(splits)


def index_raw_documents(docs: list[Document], collection: str = "docs") -> int:
    """Index pre-constructed Document objects (used by skills loader)."""
    if not docs:
        return 0

    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
    splits = splitter.split_documents(docs)
    embeddings = get_embeddings()

    if config.use_production():
        from langchain_postgres import PGVector

        PGVector.from_documents(
            documents=splits,
            embedding=embeddings,
            collection_name=collection,
            connection=config.get_database_url(),
            pre_delete_collection=True,
        )
    else:
        from langchain_community.vectorstores import FAISS

        faiss_base = str(resolve_workspace_data_dir())
        os.makedirs(faiss_base, exist_ok=True)
        vs = FAISS.from_documents(splits, embeddings)
        vs.save_local(os.path.join(faiss_base, f"faiss_{collection}"))

    return len(splits)


def _load_sources(sources: list[str]) -> list[Document]:
    docs = []
    for source in sources:
        if os.path.isdir(source):
            from langchain_community.document_loaders import DirectoryLoader, TextLoader

            # Markdown is the dominant docs format in real repos — index it
            # alongside plain text (TextLoader reads both verbatim).
            for pattern in ("**/*.txt", "**/*.md"):
                loader = DirectoryLoader(
                    source,
                    glob=pattern,
                    loader_cls=TextLoader,
                    loader_kwargs={"encoding": "utf-8"},
                    silent_errors=True,
                )
                docs.extend(loader.load())
        elif source.lower().endswith(".pdf"):
            from langchain_community.document_loaders import PyPDFLoader

            docs.extend(PyPDFLoader(source).load())
        elif os.path.isfile(source):
            from langchain_community.document_loaders import TextLoader

            docs.extend(TextLoader(source, encoding="utf-8").load())
        else:
            print(f"Skipping unknown source: {source}")
    return docs


if __name__ == "__main__":
    import sys

    paths = sys.argv[1:] or ["./docs"]
    index_documents(paths)
