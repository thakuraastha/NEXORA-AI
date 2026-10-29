from functools import lru_cache
from backend.core.config import settings
from rag.embeddings import embeddings


@lru_cache
def store():
    from langchain_chroma import Chroma

    return Chroma(
        collection_name="nexora_runbooks", embedding_function=embeddings(), persist_directory=settings().chroma_path
    )


def retrieve(query, k=4):
    database = store()
    if database._collection.count() == 0:
        raise ValueError("Knowledge base is empty. Run python -m rag.ingest")
    return database.as_retriever(search_kwargs={"k": k}).invoke(query)
