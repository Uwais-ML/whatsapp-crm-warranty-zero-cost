# WhatsApp Client AI Bot

An AI-powered customer support and appointment-booking bot for a laptop repair business, built with FastAPI, PostgreSQL + `pgvector`, parent-child RAG, tool-calling, and a live web simulator.

## Features

- **Tool-Calling AI Agent (`Agent/`)**:
  - Streams responses via Server-Sent Events (`POST /chat/stream`) and persists conversation state in PostgreSQL (`agent_conversations`).
  - Defaults to Groq's OpenAI-compatible endpoint (`openai/gpt-oss-20b`), configurable via `LLM_BASE_URL` and `LLM_MODEL`.
  - **Deterministic Business Tools (`Tools/`)**:
    - `check_working_hours`: Fetches live store hours and today's status (`GET /working-hours`, `GET /today`).
    - `check_offers`: Fetches active deals (`GET /offers`) so the bot never hallucinates fake promotions.
    - `book_appointment`: Collects booking details, screens suspicious/test requests with local pattern checks + an LLM policy classifier, and submits (`POST /appointments`) only after explicit `yes` confirmation.
    - `search_knowledge`: Queries the PostgreSQL + `pgvector` knowledge base off the event loop.
- **Parent-Child RAG Pipeline (`RAG/`)**:
  - `Chunking.py`: Loads `.pdf` and `.txt` documents, deduplicates by `document_key` and content hash, splits into parent/child chunks, embeds with Gemini, and stores them atomically in `pdf_parents` and `pdf_chunks`.
  - `Retrival.py`: Performs child-vector similarity search and returns matching parent context.
- **Public & Admin FastAPI Backends (`Backend/`)**:
  - **Public API (`Backend/Public_facing.py`)**: `POST /chat/stream`, `POST /appointments`, `GET /offers`, `GET /today`, `GET /working-hours`.
  - **Admin API (`Backend/Admin_facing.py`)**: Bearer-token-protected (`ADMIN_API_TOKEN`) routes for managing offers, today's status, and working hours (`POST /admin/offers`, `PUT`/`DELETE /admin/offers/{offer_id}`, `PUT /admin/today`, `PUT /admin/working-hours`).
- **Interactive Frontend Simulator (`Frontend/`)**:
  - WhatsApp-style bot simulator with message debouncing (800 ms quiet window, 2 s max wait), streaming responses, appointment request form, and business manager UI.
- **Warranty Reminder Sandbox**:
  - Manage each customer's device and expiry date, configure a shared reminder schedule, and advance a simulated date to preview the exact customer messages.
  - The Warranty Lab preview never sends WhatsApp messages or marks reminders sent. The separate scheduled reminder command uses the saved schedule for actual delivery.
- **Testing & Load Profiling (`Tests/`)**:
  - Unit and streaming tests (with mocked LLM), plus opt-in live RAG evaluation (`Hit Rate@3`), API latency, and concurrency/load profiles.

---

## Quick Start

### Option A: Docker Setup (Recommended)

The repository includes a `Dockerfile` and `docker-compose.yml` so you can build and run the entire stack—including **PostgreSQL + `pgvector`**, **Public API (`8000`)**, **Admin API (`8001`)**, and **Frontend (`5173`)**—without installing PostgreSQL locally.

1. **Configure `.env`:**
   Ensure your `.env` file in the project root has your API keys and tokens:
   - `GROQ_API_KEY` (or `OPENAI_API_KEY`)
   - `GEMINI_API_KEY` (or `GOOGLE_API_KEY` / `EMBEDDING`)
   - `ADMIN_API_TOKEN`
   - *(Optional for live WhatsApp)* `WHATSAPP_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID`
   - `WHATSAPP_VERIFY_TOKEN` (custom secret used for Meta's webhook handshake)
   - `WHATSAPP_APP_SECRET` (Meta app secret used to validate webhook signatures)
   - *(Note: `docker-compose.yml` automatically sets `DATABASE_URL` to connect to the `db` container; for local non-Docker runs, set `DATABASE_URL` in `.env`.)*

2. **Build and start the containers:**
   ```bash
   docker compose up --build
   ```

3. **Open the Frontend:**
   Visit **`http://localhost:5173`**, open **Settings**, set Public API to `http://localhost:8000`, Admin API to `http://localhost:8001`, and enter your `ADMIN_API_TOKEN`.

4. **Run the warranty reminder check (optional):**
   ```bash
   docker compose run --rm public-api python -m Backend.warranty_reminders
   ```
   The checker uses the schedule saved in the Warranty Lab (default: 10, 7, 4,
   and 1 day before expiry). Repeating the check does not send duplicate
   reminders for the same milestone. For automatic delivery, configure your
   host scheduler to run this check daily. The Warranty Lab's simulated previews
   never contact WhatsApp.

---

### Option B: Local Python Setup

### 1. Environment Setup

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

Configure your `.env` file (or environment variables) with:
- `DATABASE_URL` (PostgreSQL connection string with `pgvector` enabled)
- `GROQ_API_KEY` (or `OPENAI_API_KEY`)
- `GEMINI_API_KEY` (or `GOOGLE_API_KEY` / `EMBEDDING`) for RAG embeddings
- `ADMIN_API_TOKEN` for Admin API routes

### 2. Start the Servers

Open three terminals (with `venv` activated):

**Public API (port 8000):**
```bash
uvicorn Backend.Public_facing:app --reload --port 8000
```

**Admin API (port 8001):**
```bash
uvicorn Backend.Admin_facing:app --reload --port 8001
```

**Frontend Simulator (port 5173):**
```bash
python3 -m http.server 5173 --directory Frontend
```

Then open **`http://localhost:5173`** in your browser. In **Settings**, set the Public API to `http://localhost:8000`, Admin API to `http://localhost:8001`, and enter your `ADMIN_API_TOKEN`.

### Meta WhatsApp Webhook

The public API exposes `GET /webhook` for Meta's verification handshake and
`POST /webhook` for signed notifications. Configure `WHATSAPP_VERIFY_TOKEN`
and `WHATSAPP_APP_SECRET` in `.env`; keep the app secret private. The verify
token is a separate custom value and must match the value entered in Meta.

Set Meta's callback URL to `https://<your-public-host>/webhook`. Meta requires
a publicly reachable HTTPS URL, so `http://localhost:8000/webhook` is only
useful locally; use a secure tunnel or deploy the API to test callbacks.
Incoming text messages are passed to the existing assistant and its replies
are sent through the WhatsApp Cloud API. Delivery status notifications are
accepted and logged. Non-text inbound messages are acknowledged but not handled.
Webhook signatures are checked with `WHATSAPP_APP_SECRET`, and duplicate
message IDs are deduplicated in PostgreSQL.
Run `PYTHONPATH=. pytest -q Tests/test_whatsapp_webhook.py` to test the full
webhook-to-reply flow against a local WhatsApp Cloud API simulator. The test
does not contact Meta or send real messages.

---

## Running Tests

Install dev dependencies and run the default unit/streaming test suite:

```bash
python -m pip install -r requirements-dev.txt
PYTHONPATH=. pytest
```

Optional live integration & load tests:
```bash
RUN_RAG_EVALUATION=1 RUN_API_LATENCY_TESTS=1 PYTHONPATH=. pytest -q -s
RUN_LIVE_AGENT_TESTS=1 PYTHONPATH=. pytest Tests/test_agentic_workflows.py -q
python3 Tests/frontend_traffic.py
python3 -m Tests.api_traffic
```
