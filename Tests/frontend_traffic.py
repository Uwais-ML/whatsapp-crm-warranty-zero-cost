"""Bounded local traffic test for the frontend with a simulated Agent stream."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import statistics
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4


FRONTEND_DIR = Path(__file__).resolve().parents[1] / "Frontend"
MAX_USERS = 10
MAX_DURATION_SECONDS = 60
MAX_SIMULATED_LATENCY_SECONDS = 30


class TrafficHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    simulated_latency_seconds = 2.2
    latency_lock = threading.Lock()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND_DIR), **kwargs)

    def log_message(self, _format, *_args):
        return

    def do_POST(self):
        if self.path != "/mock/chat/stream":
            self.send_error(404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if not 0 < content_length <= 4096:
                self.send_error(400, "Invalid request body size")
                return
            payload = json.loads(self.rfile.read(content_length))
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("conversation_id"), str)
                or not isinstance(payload.get("message"), str)
            ):
                self.send_error(400, "Invalid simulated chat request")
                return
        except (ValueError, json.JSONDecodeError):
            self.send_error(400, "Invalid JSON request body")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(
            b'data: {"type":"status","text":"Thinking (simulated)"}\n\n'
        )
        self.wfile.flush()

        with self.latency_lock:
            delay = self.simulated_latency_seconds
        time.sleep(delay)

        self.wfile.write(
            b'data: {"type":"delta","text":"Simulated Agent response; no model API was called."}\n\n'
            b'data: {"type":"done"}\n\n'
        )
        self.wfile.flush()
        self.close_connection = True


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Generate bounded localhost traffic against the frontend and a mock "
            "SSE Agent. No Groq/OpenAI API calls are made."
        )
    )
    parser.add_argument("--users", type=int, default=5, help="Concurrent simulated users (1-10).")
    parser.add_argument(
        "--duration-seconds",
        type=int,
        default=30,
        help="Traffic duration (1-60 seconds).",
    )
    parser.add_argument(
        "--mean-latency-seconds",
        type=float,
        default=2.2,
        help="Fixed mock Agent delay per response (0.05-30 seconds).",
    )
    args = parser.parse_args()
    if not 1 <= args.users <= MAX_USERS:
        parser.error(f"--users must be between 1 and {MAX_USERS}.")
    if not 1 <= args.duration_seconds <= MAX_DURATION_SECONDS:
        parser.error(
            f"--duration-seconds must be between 1 and {MAX_DURATION_SECONDS}."
        )
    if not 0.05 <= args.mean_latency_seconds <= MAX_SIMULATED_LATENCY_SECONDS:
        parser.error(
            "--mean-latency-seconds must be between 0.05 and "
            f"{MAX_SIMULATED_LATENCY_SECONDS}."
        )
    return args


def fetch_asset(base_url, path):
    with urlopen(f"{base_url}{path}", timeout=5) as response:
        body = response.read()
        if response.status != 200 or not body:
            raise RuntimeError(f"Frontend asset {path} was not served successfully.")


def simulated_user(base_url, deadline):
    assets = ("/", "/app.js", "/styles.css")
    for path in assets:
        fetch_asset(base_url, path)

    conversation_id = str(uuid4())
    samples = []
    while time.monotonic() < deadline:
        payload = json.dumps(
            {
                "conversation_id": conversation_id,
                "message": "Synthetic traffic test turn",
            }
        ).encode("utf-8")
        request = Request(
            f"{base_url}/mock/chat/stream",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        started = time.perf_counter()
        with urlopen(request, timeout=MAX_SIMULATED_LATENCY_SECONDS + 10) as response:
            first_event = response.readline()
            status_ms = (time.perf_counter() - started) * 1000
            body = first_event + response.read()
        total_ms = (time.perf_counter() - started) * 1000
        if response.status != 200 or b'"type":"delta"' not in body:
            raise RuntimeError("The mock Agent did not return a valid SSE response.")
        samples.append((status_ms, total_ms))
    return samples


def percentile95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


def main():
    args = parse_args()
    TrafficHandler.simulated_latency_seconds = args.mean_latency_seconds
    server = ThreadingHTTPServer(("127.0.0.1", 0), TrafficHandler)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    deadline = time.monotonic() + args.duration_seconds

    print(
        f"Local-only traffic: users={args.users}, duration={args.duration_seconds}s, "
        f"simulated Agent delay={args.mean_latency_seconds:.2f}s"
    )
    print("Mock SSE endpoint only; no Groq key or external network request is used.")

    all_samples = []
    errors = []
    try:
        with ThreadPoolExecutor(max_workers=args.users) as executor:
            futures = [
                executor.submit(simulated_user, base_url, deadline)
                for _ in range(args.users)
            ]
            for future in as_completed(futures):
                try:
                    all_samples.extend(future.result())
                except (OSError, RuntimeError, URLError) as error:
                    errors.append(str(error))
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)

    if not all_samples:
        raise SystemExit(f"No simulated chat requests completed. Errors: {errors}")

    status_times = [sample[0] for sample in all_samples]
    total_times = [sample[1] for sample in all_samples]
    print(f"Completed simulated chats: {len(all_samples)}")
    print(
        "Time to first SSE status (ms): "
        f"mean={statistics.mean(status_times):.1f}, "
        f"p95={percentile95(status_times):.1f}"
    )
    print(
        "Full mocked response time (ms): "
        f"mean={statistics.mean(total_times):.1f}, "
        f"p95={percentile95(total_times):.1f}, "
        f"max={max(total_times):.1f}"
    )
    if errors:
        print(f"Failed simulated users: {len(errors)}")
        for error in errors[:5]:
            print(f"- {error}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
