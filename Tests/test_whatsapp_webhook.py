import hashlib
import hmac
import importlib
import json
from uuid import NAMESPACE_URL, uuid5

from fastapi.testclient import TestClient

from Backend.Public_facing import app
from Tests.whatsapp_sandbox import WhatsAppSandbox


webhook = importlib.import_module("Backend.whatsapp_webhook")


def _signed_headers(
    payload: dict, secret: str = "test-app-secret"
) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return body, {"X-Hub-Signature-256": f"sha256={signature}"}


def test_webhook_verification_returns_challenge(monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "local-verify-secret")

    with TestClient(app) as client:
        response = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "local-verify-secret",
                "hub.challenge": "challenge-value",
            },
        )

    assert response.status_code == 200
    assert response.text == "challenge-value"


def test_webhook_verification_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "local-verify-secret")

    with TestClient(app) as client:
        response = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong-token",
                "hub.challenge": "challenge-value",
            },
        )

    assert response.status_code == 403


def test_webhook_rejects_invalid_signature(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")

    with TestClient(app) as client:
        response = client.post(
            "/webhook",
            content=b'{"object":"whatsapp_business_account"}',
            headers={"X-Hub-Signature-256": "sha256=invalid"},
        )

    assert response.status_code == 401


def test_webhook_accepts_signed_status_updates(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "statuses": [{"id": "wamid.status", "status": "delivered"}]
                        }
                    }
                ]
            }
        ],
    }
    body, headers = _signed_headers(payload)

    with TestClient(app) as client:
        response = client.post("/webhook", content=body, headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "status": "accepted",
        "messages_processed": 0,
        "status_updates": 1,
    }


def test_webhook_processes_text_and_sends_assistant_reply(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")
    monkeypatch.setenv("WHATSAPP_TOKEN", "sandbox-access-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "test-phone-id")
    monkeypatch.setattr(webhook, "_claim_message", lambda _message_id: True)
    statuses = []
    saved = []

    monkeypatch.setattr(
        webhook,
        "_set_message_status",
        lambda message_id, state: statuses.append((message_id, state)),
    )
    monkeypatch.setattr(webhook, "load_conversation", lambda _conversation_id: None)
    monkeypatch.setattr(
        webhook,
        "save_conversation",
        lambda conversation_id, state: saved.append((conversation_id, state)),
    )

    class FakeAgent:
        def __init__(self, conversation_state):
            assert conversation_state is None

        async def stream_response(self, prompt):
            assert prompt == "Hello from WhatsApp"
            yield {"type": "delta", "text": "Hi "}
            yield {"type": "delta", "text": "there!"}

        def export_state(self):
            return {"messages": [{"role": "assistant", "content": "Hi there!"}]}

    monkeypatch.setattr(webhook, "Agent", FakeAgent)
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.inbound",
                                    "from": "12025550147",
                                    "type": "text",
                                    "text": {"body": "Hello from WhatsApp"},
                                }
                            ]
                        }
                    }
                ]
            }
        ],
    }
    body, headers = _signed_headers(payload)

    with WhatsAppSandbox(access_token="sandbox-access-token") as sandbox:
        monkeypatch.setenv("WHATSAPP_GRAPH_API_BASE_URL", sandbox.api_base_url)
        with TestClient(app) as client:
            response = client.post("/webhook", content=body, headers=headers)
        assert sandbox.messages == [
            {
                "id": "wamid.sandbox.1",
                "phone_number_id": "test-phone-id",
                "to": "12025550147",
                "text": "Hi there!",
            }
        ]

    expected_conversation_id = uuid5(NAMESPACE_URL, "whatsapp:12025550147")
    assert response.status_code == 200
    assert response.json()["messages_processed"] == 1
    assert saved == [
        (
            expected_conversation_id,
            {"messages": [{"role": "assistant", "content": "Hi there!"}]},
        )
    ]
    assert statuses == [("wamid.inbound", "processed")]


def test_webhook_skips_duplicate_messages(monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")
    monkeypatch.setenv("WHATSAPP_TOKEN", "test-access-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "test-phone-id")
    monkeypatch.setattr(webhook, "_claim_message", lambda _message_id: False)
    monkeypatch.setattr(
        webhook,
        "send_whatsapp_message",
        lambda *_args: (_ for _ in ()).throw(AssertionError("duplicate was sent")),
    )
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.duplicate",
                                    "from": "12025550147",
                                    "type": "text",
                                    "text": {"body": "Hello"},
                                }
                            ]
                        }
                    }
                ]
            }
        ],
    }
    body, headers = _signed_headers(payload)

    with TestClient(app) as client:
        response = client.post("/webhook", content=body, headers=headers)

    assert response.status_code == 200
    assert response.json()["messages_processed"] == 0


def test_twilio_webhook_rejects_invalid_signature(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "twilio-secret")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+17372212163")

    with TestClient(app) as client:
        response = client.post(
            "/twilio/webhook",
            data={"MessageSid": "SM123", "From": "whatsapp:+918691899367", "Body": "Hi"},
            headers={"X-Twilio-Signature": "invalid"},
        )

    assert response.status_code == 401


def test_twilio_webhook_processes_message_and_replies(monkeypatch):
    import base64
    import hashlib
    import hmac

    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC-test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "twilio-secret")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+17372212163")

    class FakeAgent:
        def __init__(self, conversation_state=None):
            self.conversation_state = conversation_state

        async def stream_response(self, _text):
            yield {"type": "delta", "text": "Hello from bot!"}

        def export_state(self):
            return {"messages": [{"role": "assistant", "content": "Hello from bot!"}]}

    sent = []
    saved = []
    statuses = []
    monkeypatch.setattr(webhook, "Agent", FakeAgent)
    monkeypatch.setattr(webhook, "load_conversation", lambda _cid: None)
    monkeypatch.setattr(
        webhook,
        "save_conversation",
        lambda cid, state: saved.append((cid, state)),
    )
    monkeypatch.setattr(webhook, "_claim_message", lambda _mid: True)
    monkeypatch.setattr(
        webhook,
        "_set_message_status",
        lambda mid, st: statuses.append((mid, st)),
    )
    monkeypatch.setattr(
        webhook,
        "send_whatsapp_message",
        lambda phone, text, **kwargs: sent.append((phone, text, kwargs)) or True,
    )

    form = {"MessageSid": "SM-twilio-1", "From": "whatsapp:+918691899367", "Body": "Need help"}
    url = "https://demo.ngrok-free.app/twilio/webhook"
    payload = url + "".join(f"{k}{v}" for k, v in sorted(form.items()))
    sig = base64.b64encode(
        hmac.new(b"twilio-secret", payload.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")

    with TestClient(app) as client:
        response = client.post(
            "/twilio/webhook",
            data=form,
            headers={
                "X-Twilio-Signature": sig,
                "X-Forwarded-Proto": "https",
                "Host": "demo.ngrok-free.app",
            },
        )

    assert response.status_code == 200
    assert (
        response.text
        == '<?xml version="1.0" encoding="UTF-8"?><Response><Message>Hello from bot!</Message></Response>'
    )
    assert sent == []
    assert statuses == [("SM-twilio-1", "processed")]
    assert len(saved) == 1
