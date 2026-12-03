"""Load the public chat route locally with a simulated Agent and no database."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import socket
import statistics
import threading
import time
from uuid import uuid4

import requests
import uvicorn

from Backend import Public_facing as public_api


CONCURRENCY_STAGES = (1, 2, 5, 10)
MAX_STAGE_SECONDS = 60
MAX_SIMULATED_LATENCY_SECONDS = 30
MAX_TOTAL_DURATION_SECONDS = 120


def percentile95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


def build_simulated_dependencies(latency_seconds):
    conversations = {}
    conversations_lock = threading.Lock()

    def load_conversation(conversation_id):
        with conversations_lock:
            state = conversations.get(conversation_id)
            return dict(state) if state else None

    def save_conversation(conversation_id, state):
        with conversations_lock:
            conversations[conversation_id] = dict(state)

    class SimulatedAgent:
        def __init__(self, conversation_state=None):
            self.turns = int((conversation_state or {}).get("turns", 0))

        async def stream_response(self, _prompt):
            yield {"type": "status", "text": "Searching (simulated)"}
            await asyncio.sleep(latency_seconds)
            yield {
                "type": "delta",
                "text": "Simulated Agent response; no upstream model was called.",
            }

        def export_state(self):
            return {"turns": self.turns + 1}

    return SimulatedAgent, load_conversation, save_conversation


def start_local_api(latency_seconds):
    simulated_agent, load_conversation, save_conversation = (
        build_simulated_dependencies(latency_seconds)
    )
    public_api.Agent = simulated_agent
    public_api.load_conversation = load_conversation
    public_api.save_conversation = save_conversation

    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_socket.bind(("127.0.0.1", 0))
    server_socket.listen(128)
    server_socket.setblocking(False)

    server = uvicorn.Server(
        uvicorn.Config(
            public_api.app,
            log_level="error",
            access_log=False,
            lifespan="off",
        )
    )
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [server_socket]},
        daemon=True,
    )
    thread.start()
    base_url = f"http://127.0.0.1:{server_socket.getsockname()[1]}"

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not thread.is_alive():
            raise RuntimeError("The local Uvicorn server stopped during startup.")
        try:
            response = requests.get(f"{base_url}/docs", timeout=0.5)
            if response.status_code == 200:
                return base_url, server, server_socket, thread
        except requests.RequestException:
            time.sleep(0.05)

    server.should_exit = True
    thread.join(timeout=3)
    server_socket.close()
    raise RuntimeError("The local Uvicorn server did not become ready.")


def simulate_user(base_url, stage_seconds, latency_seconds):
    conversation_id = str(uuid4())
    deadline = time.monotonic() + stage_seconds
    samples = []
    errors = []

    with requests.Session() as session:
        while time.monotonic() < deadline:
            started = time.perf_counter()
            status_ms = None
            first_delta_ms = None
            saw_done = False
            try:
                with session.post(
                    f"{base_url}/chat/stream",
                    json={
                        "conversation_id": conversation_id,
                        "message": "Synthetic load-test turn",
                    },
                    headers={"Accept": "text/event-stream"},
                    stream=True,
                    timeout=(5, latency_seconds + 15),
                ) as response:
                    if response.status_code != 200:
                        raise RuntimeError(
                            f"Chat endpoint returned HTTP {response.status_code}."
                        )
                    for line in response.iter_lines(chunk_size=1, decode_unicode=True):
                        if not line or not line.startswith("data: "):
                            continue
                        event = json.loads(line[6:])
                        elapsed_ms = (time.perf_counter() - started) * 1000
                        if event.get("type") == "status" and status_ms is None:
                            status_ms = elapsed_ms
                        elif event.get("type") == "delta" and first_delta_ms is None:
                            first_delta_ms = elapsed_ms
                        elif event.get("type") == "error":
                            raise RuntimeError("The API returned an SSE error event.")
                        elif event.get("type") == "done":
                            saw_done = True

                total_ms = (time.perf_counter() - started) * 1000
                if status_ms is None or first_delta_ms is None or not saw_done:
                    raise RuntimeError("The API stream ended before all events arrived.")
                samples.append(
                    {
                        "status_ms": status_ms,
                        "first_delta_ms": first_delta_ms,
                        "total_ms": total_ms,
                    }
                )
            except (requests.RequestException, RuntimeError, json.JSONDecodeError) as error:
                errors.append(str(error))
                break

    return samples, errors


def print_stage(stage, samples, errors, elapsed_seconds):
    if not samples:
        print(f"{stage:>2} users | 0 requests | errors={len(errors)}")
        return

    print(
        f"{stage:>2} users | requests={len(samples):>3} "
        f"| throughput={len(samples) / elapsed_seconds:.2f}/s "
        f"| errors={len(errors)}"
    )
    for metric, label in (
        ("status_ms", "first status"),
        ("first_delta_ms", "first answer"),
        ("total_ms", "complete"),
    ):
        values = [sample[metric] for sample in samples]
        print(
            f"    {label:<12} p50={statistics.median(values):.0f} ms "
            f"p95={percentile95(values):.0f} ms "
            f"max={max(values):.0f} ms"
        )


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Exercise the actual local /chat/stream route with a simulated Agent. "
            "The server binds to localhost; Groq and PostgreSQL are not used."
        )
    )
    parser.add_argument(
        "--stage-seconds",
        type=int,
        default=10,
        help="Duration of each concurrency stage (1-60 seconds).",
    )
    parser.add_argument(
        "--simulated-latency-seconds",
        type=float,
        default=2.2,
        help="Fixed delay before the mock Agent answer (0.05-30 seconds).",
    )
    args = parser.parse_args()
    if not 1 <= args.stage_seconds <= MAX_STAGE_SECONDS:
        parser.error(f"--stage-seconds must be between 1 and {MAX_STAGE_SECONDS}.")
    if not 0.05 <= args.simulated_latency_seconds <= MAX_SIMULATED_LATENCY_SECONDS:
        parser.error(
            "--simulated-latency-seconds must be between 0.05 and "
            f"{MAX_SIMULATED_LATENCY_SECONDS}."
        )
    maximum_runtime = len(CONCURRENCY_STAGES) * (
        args.stage_seconds + args.simulated_latency_seconds
    )
    if maximum_runtime > MAX_TOTAL_DURATION_SECONDS:
        parser.error(
            "The four stages and final in-flight responses would exceed the "
            f"{MAX_TOTAL_DURATION_SECONDS}-second maximum runtime."
        )

    base_url, server, server_socket, server_thread = start_local_api(
        args.simulated_latency_seconds
    )
    print(
        f"Local API traffic only; simulated Agent delay="
        f"{args.simulated_latency_seconds:.2f}s; "
        f"stages={CONCURRENCY_STAGES}; "
        f"stage duration={args.stage_seconds}s."
    )
    print("Agent and conversation persistence are mocked; no Groq or database calls.")

    failed_requests = 0
    try:
        for stage in CONCURRENCY_STAGES:
            stage_started = time.monotonic()
            with ThreadPoolExecutor(max_workers=stage) as executor:
                futures = [
                    executor.submit(
                        simulate_user,
                        base_url,
                        args.stage_seconds,
                        args.simulated_latency_seconds,
                    )
                    for _ in range(stage)
                ]
                results = [future.result() for future in futures]
            elapsed_seconds = time.monotonic() - stage_started
            samples = [sample for user_samples, _ in results for sample in user_samples]
            errors = [error for _, user_errors in results for error in user_errors]
            failed_requests += len(errors)
            if not samples:
                failed_requests += 1
            print_stage(stage, samples, errors, elapsed_seconds)
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        server_socket.close()

    if server_thread.is_alive():
        raise SystemExit("Local API server did not shut down cleanly.")
    if failed_requests:
        raise SystemExit(f"Traffic test completed with {failed_requests} failed requests.")


if __name__ == "__main__":
    main()
