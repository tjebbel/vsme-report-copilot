# VSME Report Copilot

**A full-stack GenAI SaaS that drafts the sustainability report of a small company under the EU Voluntary Standard (VSME), from the company's own data, live in the browser.**

![tests](https://github.com/tjebbel/vsme-report-copilot/actions/workflows/ci.yml/badge.svg)

Banks, investors and large customers ask SMEs for sustainability data, and since 2026 the EU Voluntary Standard (Delegated Regulation (EU) 2026/1560, formerly VSME) is the format those requests are meant to stay within. This app takes a company through the Basic Module, disclosures B1 to B11:

1. **Sign up** and add the company.
2. **Enter the data** in eleven short forms. Dutch number formats such as `2.400.000` and `420,5` are understood.
3. **See what is missing and what does not add up**: completeness per disclosure, consistency checks, and derived values such as GHG intensity and the renewable share, calculated in code rather than by the model.
4. **Draft each section with AI**, streamed word by word. The model only sees that company's data, and any number in the draft that is not in the data is flagged.
5. **Check the data with an AI review agent** that reads the disclosures through tools, recalculates sums and flags problems.
6. **Export** the report as Markdown.

Plans limit AI use per month, every request is rate limited, and drafts of unchanged data are replayed from a cache at no cost.

## Architecture

```mermaid
flowchart TD
    U["User request<br/>web app"] --> G["API gateway<br/>auth, routing, rate limits"]
    G --> B["Business logic API<br/>companies, datapoints, checks"]
    G --> A["AI agent service<br/>LLM calls and tools"]
    G --> P["Billing service<br/>plans and usage limits"]
    A -. "agent may call again" .-> A
    B --> D["Data and storage<br/>PostgreSQL or SQLite, Redis"]
    A --> D
    P --> D
    D --> L["Live UI response<br/>server-sent events"]
```

| Box in the diagram | Where it lives | What it does |
|---|---|---|
| API gateway | [`app/gateway.py`](app/gateway.py) | Argon2 password hashing, JWT in an httpOnly cookie or a bearer header, per-user rate limits (Redis when configured), request ids and timing logs |
| Business logic API | [`app/services/reports.py`](app/services/reports.py), [`app/vsme.py`](app/vsme.py) | The B1 to B11 datapoint model, validation, completeness with size-dependent requirements, derived metrics, consistency checks, export |
| AI agent service | [`app/services/ai.py`](app/services/ai.py) | Streamed drafting from the data only, a number check on every draft, and a review agent with `get_disclosure`, `calculate` and `flag_issue` tools |
| Billing service | [`app/services/billing.py`](app/services/billing.py) | Free and Pro plans, monthly usage per user, 402 when a limit is reached |
| Data and storage | [`app/models.py`](app/models.py), [`app/db.py`](app/db.py) | SQLAlchemy 2.0 on SQLite locally or PostgreSQL in Docker; Redis for shared rate limits |
| Live UI response | [`app/routers/api.py`](app/routers/api.py), [`app/static/app.js`](app/static/app.js) | Server-sent events over a POST request, rendered token by token |
| Pages | [`app/routers/web.py`](app/routers/web.py), [`app/templates/`](app/templates) | Server-rendered with Jinja and HTMX: forms save in place and update the completeness header |

The JSON API is documented at `/docs` (OpenAPI).

### Design choices

* **The model writes, the code calculates.** Totals, shares and GHG intensity come from Python; the prompt hands them to the model as given values. A number check compares every figure in the draft with the data and flags the rest.
* **Pay only for new work.** A draft is keyed by a hash of its inputs, model and prompt version. Unchanged data replays the stored draft without an LLM call or a credit.
* **Fair metering.** Usage is reserved before the AI call, so parallel requests cannot overrun a plan, and refunded when the call fails.
* **Private by default.** Someone else's report returns 404, not 403, so ids cannot be probed. API keys and the session secret live in `.env`.
* **Streaming that survives proxies.** Drafts are server-sent events over `fetch` and `POST` (a credit-spending action should not be a `GET`), with `X-Accel-Buffering: no` for nginx.
* **One language, few moving parts.** Python on the server, HTMX for interactivity, no build step. CSS and JavaScript libraries are bundled, so pages work without third-party CDNs.

## Run it

You need Python 3.11 or newer.

```bash
git clone https://github.com/tjebbel/vsme-report-copilot.git
cd vsme-report-copilot
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # add SECRET_KEY and your ANTHROPIC_API_KEY
uvicorn app.main:create_app --factory --reload
```

Open http://localhost:8000. Data is stored in `copilot.db` (SQLite).

### With PostgreSQL and Redis

```bash
docker compose up --build
```

Compose starts the app, PostgreSQL 16 and Redis 7 and wires them together through `DATABASE_URL` and `REDIS_URL`.

### Choose a model

`LLM_PROVIDER=anthropic` (default, `claude-sonnet-5-5`), `openai` (`gpt-5-mini`) or `ollama` (free and local, `qwen2.5:7b`), with `LLM_MODEL` to override.

## Use the API

```bash
curl -X POST localhost:8000/api/auth/register -H 'content-type: application/json' \
     -d '{"email": "you@company.nl", "password": "a-long-password"}'
TOKEN=$(curl -s -X POST localhost:8000/api/auth/token -H 'content-type: application/json' \
     -d '{"email": "you@company.nl", "password": "a-long-password"}' | python -c 'import sys, json; print(json.load(sys.stdin)["access_token"])')
AUTH="Authorization: Bearer $TOKEN"

curl -X POST localhost:8000/api/companies -H "$AUTH" -H 'content-type: application/json' -d '{"name": "Bakkerij De Korenschoof", "sector": "Bakery"}'
curl -X POST localhost:8000/api/companies/1/reports -H "$AUTH" -H 'content-type: application/json' -d '{"year": 2026}'
curl -X PUT localhost:8000/api/reports/1/disclosures/B3 -H "$AUTH" -H 'content-type: application/json' \
     -d '{"values": {"electricity_mwh": "180", "fuels_mwh": "420,5", "scope1_tco2e": "76", "scope2_location_tco2e": "54"}}'
curl -N -X POST localhost:8000/api/reports/1/disclosures/B3/draft -H "$AUTH"    # streams events
```

## Tests

```bash
pytest
```

18 tests, without an API key: a scripted stand-in for the LLM drives streaming, the cache, the number check, quotas, rate limits, refunds on failure, the review agent's tool loop and the HTMX pages.

## Limits

* **Billing is a demo.** Switching plans takes no payment; Stripe Checkout and webhooks are the next step.
* No email verification or password reset yet.
* Cookie sessions rely on `SameSite=Lax` against cross-site form posts; add CSRF tokens before exposing forms to third-party embeds.
* Only the Basic Module, in English. The forms are a plain-language selection of its datapoints: check the official text before filing.
* No vector database: drafting works from structured data, so it does not need retrieval. The [ESG RAG assistant](https://github.com/tjebbel/esg-rag-assistant) covers search over the standard's text.

## Ideas to extend

* Stripe Checkout and webhook-driven plan changes.
* The Comprehensive Module (C1 to C9) and Dutch-language drafts.
* PDF export, and a share link for a bank or a customer.
* Ask the ESG RAG assistant for guidance next to each form.

## License

MIT. Bundled: [Pico CSS](https://picocss.com) (MIT) and [htmx](https://htmx.org) (0BSD), licenses in `app/static/vendor/`.
