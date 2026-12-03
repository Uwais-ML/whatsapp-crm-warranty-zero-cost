"""Read-only pgvector load profile with cached embeddings and a mocked LLM."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
import importlib
import json
import math
import os
from pathlib import Path
import statistics
import time
from types import SimpleNamespace

import psycopg2
from dotenv import load_dotenv

from Agent.Agent import Agent
from RAG.Retrival import Retrieval


CONCURRENCY_STAGES = (1, 5, 100)
MAX_ACTIVE_DATABASE_QUERIES = 10


def percentile95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


def load_cached_vector(database_url):
    with closing(psycopg2.connect(database_url)) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.chunk, c.embedding::text, p.document_key
                FROM pdf_chunks AS c
                JOIN pdf_parents AS p ON p.id = c.parent_id
                WHERE c.embedding IS NOT NULL
                ORDER BY
                    CASE WHEN p.document_key = 'Laptop_Problems_and_Fixes'
                         THEN 0 ELSE 1 END,
                    c.id
                LIMIT 1;
                """
            )
            result = cursor.fetchone()
    if result is None:
        raise RuntimeError(
            "No embedded RAG chunks were found; ingest the repair documents first."
        )

    query_text, vector_text, source_document = result
    vector_contents = vector_text.strip()[1:-1]
    vector = [float(value) for value in vector_contents.split(",")]
    if not vector or not all(math.isfinite(value) for value in vector):
        raise RuntimeError("The stored test embedding is empty or invalid.")
    return query_text, vector, source_document


def make_tool_response(query):
    tool_call = SimpleNamespace(
        id="traffic-search-call",
        function=SimpleNamespace(
            name="search_knowledge",
            arguments=json.dumps({"query": query, "k": 3}),
        ),
    )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=None, tool_calls=[tool_call])
            )
        ]
    )


def run_agent_query(query_text):
    final_response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="The repair information was retrieved.", tool_calls=None
                )
            )
        ]
    )

    def fake_create(**kwargs):
        if any(message.get("role") == "tool" for message in kwargs["messages"]):
            return final_response
        return make_tool_response(query_text)

    agent = Agent(api_key="local-traffic-test-key")
    agent.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=fake_create)
        )
    )
    result = agent.generate_response(query_text)
    if not result:
        raise RuntimeError("The mocked Agent returned an empty answer.")
    return result


def run_stage(label, users, operation):
    started = time.perf_counter()
    durations = []
    errors = []

    def measured_operation():
        operation_started = time.perf_counter()
        result = operation()
        return (time.perf_counter() - operation_started) * 1000, result

    with ThreadPoolExecutor(
        max_workers=min(users, MAX_ACTIVE_DATABASE_QUERIES)
    ) as executor:
        futures = [executor.submit(measured_operation) for _ in range(users)]
        for future in as_completed(futures):
            try:
                duration_ms, result = future.result()
                if not result:
                    errors.append("Retrieval returned no matching parent chunks.")
                durations.append(duration_ms)
            except Exception as error:
                errors.append(f"{type(error).__name__}: {error}")

    elapsed_seconds = time.perf_counter() - started
    print(
        f"{label} | users={users:>3} | completed={len(durations):>3} "
        f"| errors={len(errors)} | batch_rate={len(durations) / elapsed_seconds:.2f}/s "
        f"| db_concurrency_cap={min(users, MAX_ACTIVE_DATABASE_QUERIES)}"
    )
    if durations:
        print(
            f"    latency p50={statistics.median(durations):.1f} ms "
            f"p95={percentile95(durations):.1f} ms "
            f"max={max(durations):.1f} ms"
        )
    for error in errors[:5]:
        print(f"    error: {error}")
    return errors


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Load-test actual pgvector retrieval at 1, 5, and 100 requests. "
            "Reuses a stored vector and mocks LLM responses; no embedding or "
            "chat model API is called."
        )
    )
    parser.add_argument(
        "--confirm-test-database",
        action="store_true",
        help="Required: confirm DATABASE_URL points to the approved mock/staging database.",
    )
    args = parser.parse_args()
    if not args.confirm_test_database:
        parser.error(
            "Pass --confirm-test-database only after confirming DATABASE_URL "
            "is the approved non-production target."
        )

    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    database_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not database_url:
        parser.error("DATABASE_URL or Database_URL is not configured.")

    query_text, cached_vector, source_document = load_cached_vector(database_url)
    retriever = Retrieval(database_url)
    retriever.chunker.embedding = lambda _query: cached_vector
    # The preflight SELECT verified the existing tables; keep this load run read-only.
    retriever.chunker._schema_ready = True
    baseline = retriever.similarity_search(query_text, k=3)
    if not baseline:
        raise SystemExit("Baseline pgvector retrieval returned no parent chunks.")
    if source_document not in {
        document.metadata["document_key"] for document in baseline
    }:
        raise SystemExit(
            "The cached-vector baseline did not retrieve its source document."
        )

    print(
        f"Read-only RAG profile; source={source_document}; "
        f"stored vector dimensions={len(cached_vector)}."
    )
    print(
        "No embedding API or LLM calls; maximum 10 simultaneous database queries. "
        "Each virtual user issues one query per stage."
    )

    errors = []
    for users in CONCURRENCY_STAGES:
        errors.extend(
            run_stage(
                "RAG retrieval",
                users,
                lambda: retriever.similarity_search(query_text, k=3),
            )
        )

    agent_module = importlib.import_module("Agent.Agent")
    original_search = agent_module.TOOL_FUNCTIONS["search_knowledge"]

    def cached_search_knowledge(query, k=3):
        documents = retriever.similarity_search(query, k=k)
        if not documents or source_document not in {
            document.metadata["document_key"] for document in documents
        }:
            raise RuntimeError("Agent RAG tool did not retrieve its source document.")
        return [
            {
                "content": document.page_content,
                "document_key": document.metadata["document_key"],
                "similarity": document.metadata["similarity"],
            }
            for document in documents
        ]

    agent_module.TOOL_FUNCTIONS["search_knowledge"] = cached_search_knowledge
    try:
        for users in CONCURRENCY_STAGES:
            errors.extend(
                run_stage(
                    "Mocked Agent -> RAG",
                    users,
                    lambda: run_agent_query(query_text),
                )
            )
    finally:
        agent_module.TOOL_FUNCTIONS["search_knowledge"] = original_search

    if errors:
        raise SystemExit(f"Load profile completed with {len(errors)} errors.")


if __name__ == "__main__":
    main()
