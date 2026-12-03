import asyncio
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from RAG.Retrival import Retrieval


def search_knowledge(query: str, k: int = 3) -> list[dict[str, Any]]:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    database_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    documents = Retrieval(database_url).similarity_search(query, k=k)
    return _format_documents(documents)


async def search_knowledge_async(query: str, k: int = 3) -> list[dict[str, Any]]:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    database_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    documents = await Retrieval(database_url).asimilarity_search(query, k=k)
    return _format_documents(documents)


def _format_documents(documents: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "content": document.page_content,
            "document_key": document.metadata["document_key"],
            "similarity": document.metadata["similarity"],
        }
        for document in documents
    ]
