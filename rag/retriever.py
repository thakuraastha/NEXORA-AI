import hashlib
from functools import lru_cache
from backend.core.config import settings
from rag.embeddings import embeddings

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def collection_name():
    """The existing MiniLM index keeps its name; any other model gets its own collection."""
    model = settings().embedding_model
    if model == DEFAULT_EMBEDDING_MODEL:
        return "nexora_runbooks"
    return "nexora_runbooks_" + hashlib.sha256(model.encode()).hexdigest()[:12]


@lru_cache
def store():
    from langchain_chroma import Chroma

    return Chroma(
        collection_name=collection_name(), embedding_function=embeddings(), persist_directory=settings().chroma_path
    )


def retrieve(query, k=4):
    database = store()
    if database._collection.count() == 0:
        raise ValueError(
            f"Knowledge base collection {collection_name()} is empty for {settings().embedding_model}. Run python -m rag.ingest"
        )
    return database.as_retriever(search_kwargs={"k": k}).invoke(query)
