import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class WhatsAppSandbox:
    """Local fake of the WhatsApp Cloud API messages endpoint for tests."""

    def __init__(self, access_token: str):
        self.messages: list[dict[str, str]] = []
        recorded_messages = self.messages

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if not self.path.startswith("/v20.0/") or not self.path.endswith(
                    "/messages"
                ):
                    self._respond(404, {"error": "Unknown sandbox endpoint"})
                    return
                if not secrets.compare_digest(
                    self.headers.get("Authorization", ""),
                    f"Bearer {access_token}",
                ):
                    self._respond(401, {"error": "Invalid sandbox access token"})
                    return

                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                    payload = json.loads(self.rfile.read(content_length))
                except (ValueError, json.JSONDecodeError):
                    self._respond(400, {"error": "Invalid JSON request"})
                    return

                recipient = payload.get("to")
                msg_type = payload.get("type")
                body_text: str | None = None
                if msg_type == "text":
                    text = payload.get("text", {})
                    if isinstance(text, dict) and isinstance(text.get("body"), str):
                        body_text = text["body"]
                elif msg_type == "interactive":
                    interactive = payload.get("interactive", {})
                    body = interactive.get("body", {}) if isinstance(interactive, dict) else {}
                    if (
                        isinstance(interactive, dict)
                        and interactive.get("type") == "button"
                        and isinstance(body, dict)
                        and isinstance(body.get("text"), str)
                    ):
                        body_text = body["text"]

                if (
                    payload.get("messaging_product") != "whatsapp"
                    or not isinstance(recipient, str)
                    or body_text is None
                ):
                    self._respond(400, {"error": "Unsupported WhatsApp message"})
                    return

                message_id = f"wamid.sandbox.{len(recorded_messages) + 1}"
                phone_number_id = self.path.split("/")[-2]
                recorded_messages.append(
                    {
                        "id": message_id,
                        "phone_number_id": phone_number_id,
                        "to": recipient,
                        "text": body_text,
                    }
                )
                self._respond(
                    200,
                    {
                        "messaging_product": "whatsapp",
                        "contacts": [{"input": recipient, "wa_id": recipient}],
                        "messages": [{"id": message_id}],
                    },
                )

            def _respond(self, status_code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def api_base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/v20.0"

    def __enter__(self) -> "WhatsAppSandbox":
        self._prev_no_proxy = os.environ.get("NO_PROXY")
        existing = [p.strip() for p in (self._prev_no_proxy or "").split(",") if p.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in existing:
                existing.append(host)
        os.environ["NO_PROXY"] = ",".join(existing)
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        if self._prev_no_proxy is None:
            os.environ.pop("NO_PROXY", None)
        else:
            os.environ["NO_PROXY"] = self._prev_no_proxy
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
