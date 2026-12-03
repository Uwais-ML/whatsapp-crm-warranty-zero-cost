from contextlib import closing
import asyncio
import math
import logging
import time
from collections.abc import Sequence

import psycopg2
from langchain_core.documents import Document

from RAG.Chunking import Chunking


logger = logging.getLogger(__name__)


class Retrieval:
    def __init__(self, db_url: str):
        self.db_url = db_url
        self.chunker = Chunking(db_url)

    def similarity_search(self, query: str, k: int = 4) -> list[Document]:
        started_at = time.perf_counter()
        if k < 1:
            raise ValueError("k must be at least 1.")

        embedding_started_at = time.perf_counter()
        vector_values: Sequence[float] = self.chunker.embedding(query)
        embedding_ms = (time.perf_counter() - embedding_started_at) * 1000
        if not vector_values or not all(math.isfinite(float(value)) for value in vector_values):
            raise ValueError("The query embedding must contain finite values.")
        vector = "[" + ",".join(format(float(value), ".17g") for value in vector_values) + "]"

        self.chunker.ensure_schema()
        sql = """
            WITH query_embedding AS (
                SELECT %s::vector AS value
            ),
            nearest_parents AS (
                SELECT DISTINCT ON (p.id)
                    p.id AS parent_id,
                    p.content,
                    p.document_key,
                    p.document_hash,
                    c.chunk AS matched_child_chunk,
                    c.embedding <=> query_embedding.value AS distance
                FROM pdf_chunks AS c
                JOIN pdf_parents AS p ON p.id = c.parent_id
                CROSS JOIN query_embedding
                ORDER BY p.id, c.embedding <=> query_embedding.value
            )
            SELECT parent_id, content, document_key, document_hash,
                   matched_child_chunk, 1 - distance AS similarity
            FROM nearest_parents
            ORDER BY distance
            LIMIT %s;
        """

        database_started_at = time.perf_counter()
        with closing(psycopg2.connect(self.db_url)) as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, (vector, k))
                rows = cursor.fetchall()
        database_ms = (time.perf_counter() - database_started_at) * 1000
        logger.info(
            "RAG retrieval timings embedding_ms=%.2f database_ms=%.2f total_ms=%.2f",
            embedding_ms,
            database_ms,
            (time.perf_counter() - started_at) * 1000,
        )

        return [
            Document(
                page_content=content,
                metadata={
                    "parent_id": parent_id,
                    "document_key": key,
                    "document_hash": document_hash,
                    "matched_child_chunk": child,
                    "similarity": float(similarity),
                },
            )
            for parent_id, content, key, document_hash, child, similarity in rows
        ]

    async def asimilarity_search(self, query: str, k: int = 4) -> list[Document]:
        return await asyncio.to_thread(self.similarity_search, query, k)
