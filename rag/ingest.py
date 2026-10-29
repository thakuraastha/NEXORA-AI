"""Build an idempotent, local Sentence Transformers + Chroma runbook index."""

import hashlib
from backend.core.config import ROOT
from rag.retriever import store


def ingest():
    from langchain_core.documents import Document

    docs, ids = [], []
    for path in sorted((ROOT / "knowledge_base").glob("*.md")):
        for section in path.read_text().split("\n## "):
            if len(section) < 60:
                continue
            source = path.name + "#" + section.splitlines()[0].lstrip("# ").strip()
            docs.append(Document(page_content=section, metadata={"source": source}))
            ids.append(hashlib.sha256((source + section).encode()).hexdigest())
    database = store()
    old = set(database.get()["ids"]) - set(ids)
    database.add_documents(docs, ids=ids)
    if old:
        database.delete(ids=list(old))
    return len(docs)


if __name__ == "__main__":
    print(f"Indexed {ingest()} runbook sections")
