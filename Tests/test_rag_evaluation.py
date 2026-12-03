import os

import pytest

from RAG.Retrival import Retrieval


EVALUATION_CASES = (
    (
        "Laptop will not turn on, overheating, or a cracked display: what repairs are offered?",
        "Laptop_Problems_and_Fixes",
    ),
    (
        "Where is Pranav Repair Shop located and what products does it sell wholesale?",
        "Pranav_Repair_Shop",
    ),
)


@pytest.mark.skipif(
    os.getenv("RUN_RAG_EVALUATION") != "1",
    reason="Set RUN_RAG_EVALUATION=1 to run the live embedding and PostgreSQL evaluation.",
)
def test_rag_retrieval_hit_rate_at_three(record_property):
    database_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    assert database_url, "Set DATABASE_URL or Database_URL in .env to run RAG evaluation."

    retriever = Retrieval(database_url)
    hits = 0
    misses = []

    for query, expected_document_key in EVALUATION_CASES:
        results = retriever.similarity_search(query, k=3)
        retrieved_keys = [result.metadata.get("document_key") for result in results]
        if expected_document_key in retrieved_keys:
            hits += 1
        else:
            misses.append(
                {
                    "query": query,
                    "expected_document_key": expected_document_key,
                    "retrieved_document_keys": retrieved_keys,
                }
            )

    hit_rate_at_three = hits / len(EVALUATION_CASES)
    record_property("rag_hit_rate_at_3", hit_rate_at_three)
    print(f"RAG Hit Rate@3: {hits}/{len(EVALUATION_CASES)} ({hit_rate_at_three:.0%})")
    assert hit_rate_at_three == 1.0, f"RAG evaluation misses: {misses}"
