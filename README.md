# VSME Report Copilot

**A full-stack GenAI SaaS that drafts the sustainability report of a small company under the EU Voluntary Standard (VSME), from the company's own data, live in the browser.**

![tests](https://github.com/tjebbel/vsme-report-copilot/actions/workflows/ci.yml/badge.svg)

**[See one recorded run on a fictional bakery](https://huggingface.co/spaces/Tjebbe/vsme-report-copilot)**: the inputs, the calculated metrics, eight drafted disclosures and the review that finds a planted inconsistency. It is a recording of 31 December made with [`scripts/record_demo.py`](scripts/record_demo.py) ([`demo/recording.json`](demo/recording.json)); the page does not call a model.

Banks, investors and large customers ask SMEs for sustainability data, and since 2026 the EU Voluntary Standard (Delegated Regulation (EU) 2026/1560, formerly VSME) is the format those requests are meant to stay within. This app takes a company through the Basic Module, disclosures B1 to B11:

1. **Sign up** and add the company.
2. **Enter the data** in eleven short forms. Waste, sites and other lists are tables in the form, with the official codes offered while you type. Dutch and English notation are both understood, `2.400.000` and `420,5` as well as `420.5`. A number that could mean two things a factor of a thousand apart, such as `180,000`, is refused with both readings. For B3, a **calculator** turns kWh, m³, litres and GJ from the energy bills into MWh and Scope 1 and 2 emissions, showing the factor behind each line.
3. **See what is missing and what does not add up**: completeness per disclosure, consistency checks, likely unit mistakes (kWh entered as MWh, kilograms as tonnes), and derived values such as the renewable share, the accident rate and the share of waste that is recycled, calculated in code rather than by the model.
4. **Draft each section with AI**, in English or Dutch, streamed word by word. The model only sees that company's data, and any number in the draft that is not in the data is flagged.
5. **Check the data with an AI review agent** that reads the disclosures through tools, recalculates sums and flags problems.
6. **Export** to **EFRAG's official VS Digital Template**, to **Inline XBRL** (made and validated by EFRAG's own converter), or as Markdown.
7. **Share** a read-only link with a bank or a customer, with an end date, and withdraw it when you like.

Plans limit AI use per month, upgrades go through Stripe Checkout (test mode), every request is rate limited, every LLM call is traced with its tokens and cost, and drafts of unchanged data are replayed from a cache at no cost.

**In short**

| Question | Answer |
|---|---|
| Can a bank or customer use the result? | Yes: the export fills EFRAG's official template and converts to Inline XBRL [without errors or warnings](https://tjebbe-vsme-report-copilot.static.hf.space/sample-report.html) |
| Can the model make up figures? | Totals and rates come from code, and every number in a draft is compared with the company's data; what does not match is flagged |
| Is it in use? | No. It is a portfolio project, tested with a fictional bakery |

## Why export to EFRAG's template

A report only helps an SME if the bank or customer can use it. For their own sustainability reporting, large companies may only ask SMEs in their value chain for the datapoints in Annex II of the Voluntary Standard (the value-chain cap), and EFRAG publishes a Digital Template in Excel, a licence-free XBRL taxonomy, and a converter that turns a filled template into machine-readable Inline XBRL, open source under the MIT licence, so software can build on them. Dutch banks have worked together since 2023 on uniform ESG data definitions, so that clients are not asked for the same data in different ways (the NVB's ESG Data project, run by SBR Nexus since 2025).

So the copilot writes the company's Basic Module data into the official **VS Digital Template 2.0.1** (published 1 December 2026), cell by cell, under the XBRL element names EFRAG's converter reads. It fills every table of the Basic Module, from the company identifier and the waste by European waste code to B11 fines, and lists what is left for Excel. The template only accepts its own lists, so the app translates: "Nederland" becomes "Netherlands (Kingdom of the)", and an SBI or NACE code becomes the full name of that class. What it cannot match, it leaves to the user. Values go straight into the sheet XML, because round-tripping the workbook through a spreadsheet library drops its dropdowns and checks. A CI job opens the export in LibreOffice, compares the totals and rates the template calculates with those of the app, and checks that the template marks no section as unfinished.

A filled template is still a spreadsheet. The last step, Inline XBRL, is what software can read, and for that the app calls [EFRAG's converter](https://github.com/EFRAG-EU/Digital-Template-to-XBRL-Converter) instead of a rewrite of it. LibreOffice first calculates the workbook, because the converter reads the results of formulas and a file written without Excel does not hold them yet. The [`inline xbrl`](.github/workflows/ixbrl.yml) workflow converts the export of a fictional bakery: **the XBRL validator in EFRAG's converter reports no errors or warnings on [the result](demo/sample-report.html)** ([see it as a page](https://tjebbe-vsme-report-copilot.static.hf.space/sample-report.html)). Valid is not the same as complete. The page also shows which sections the template marks as unfinished.

## The fields follow the law, not the recommendation

The first version of the forms was based on the VSME recommendation of 2025. Delegated Regulation (EU) 2026/1560 kept most of it, but not all, and filling EFRAG's new template exposed the differences. On 29 December 2026 every field was compared with Annex I of the regulation and with the template:

| Disclosure | 2025 recommendation | Adopted standard, and now this app |
|---|---|---|
| B3 | GHG intensity per turnover | Not asked; the app still shows it as an extra figure |
| B5 | Area of the sites in hectares | The name of the biodiversity-sensitive area |
| B7 | Amounts recycled and disposed | Share recycled and share prepared for reuse, per type of waste |
| B8 | Turnover rate from 50 employees | Moved to C5, in the Comprehensive Module |
| B9 | Accident rate | Rate per 100 or per 500 full-time workers, in the template |
| B10 | Training hours by gender; pay gap from 150 employees | Average training hours per employee; pay gap only if the law already asks for it |
| B3, B6, B7 | For every company | Voluntary up to 10 employees |

On 31 December 2026 three points from the general rules (paragraphs 14, 22 and 27) were added:

* **Last year's figures.** From the second report on they stand next to this year's, on a shared page, in the Markdown export and, through EFRAG's converter, in the Inline XBRL report. Pollutants, waste, materials and countries are compared by kind, not by row. EFRAG's Excel template has no column for the previous year.
* **Subsidiaries.** A group lists them with their registered addresses.
* **Confidential sections.** A company can leave a section out. The report says so and the box in EFRAG's template is ticked, while what was filled in stays in the app: not in an export, a shared link or a new draft.

## What research says about the problem

These summaries are based on the abstracts, so treat them as pointers.

* **SMEs lack capacity.** A review of 37 studies sorts the barriers into financial, attitudinal, knowledge and technology, organisational, regulatory and socio-environmental ones ([Setyaningsih et al. 2024](https://doi.org/10.1080/23311975.2023.2298215)). Among 203 accounting practitioners, missing knowledge, resources and data-capture tools held reporting back ([O'Reilly et al. 2024](https://doi.org/10.1108/jaar-08-2023-0250)). Hence plain-language forms, a list of what is missing and a drafted text in one place.
* **No promise of cheaper credit.** Disclosure goes with a lower cost of debt in EU companies ([Eliwa et al. 2021](https://doi.org/10.1016/j.cpa.2019.102097)), but among listed Italian SMEs environmental disclosure went with a *higher* cost of capital, except in family firms ([Gjergji et al. 2020](https://doi.org/10.1002/bse.2647)). These are associations in listed firms. The app is built to answer data requests, not to lower an interest rate.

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
| API gateway | [`app/gateway.py`](app/gateway.py) | Argon2 password hashing, JWT in an httpOnly cookie or a bearer header, rate limits per user, per IP address and per account (Redis when configured), refusal of cross-site posts, security headers, request ids and timing logs |
| Accounts | [`app/services/accounts.py`](app/services/accounts.py), [`app/services/mail.py`](app/services/mail.py) | Sign-up, login, password change, reset by email, a JSON copy of all stored data, account deletion |
| Business logic API | [`app/services/reports.py`](app/services/reports.py), [`app/vsme.py`](app/vsme.py), [`app/services/template_lists.py`](app/services/template_lists.py) | The B1 to B11 datapoint model, tables, the official lists of countries, sectors and wastes, validation, completeness with size-dependent requirements, derived metrics, consistency checks, export |
| AI agent service | [`app/services/ai.py`](app/services/ai.py) | Streamed drafting from the data only, a number check on every draft, and a review agent with `get_disclosure`, `calculate` and `flag_issue` tools |
| Billing service | [`app/services/billing.py`](app/services/billing.py), [`app/services/payments.py`](app/services/payments.py) | Free and Pro plans, monthly usage per user, 402 when a limit is reached; Stripe Checkout, customer portal and signed webhooks |
| Data and storage | [`app/models.py`](app/models.py), [`app/db.py`](app/db.py) | SQLAlchemy 2.0 on SQLite locally or PostgreSQL in Docker; Redis for shared rate limits |
| Live UI response | [`app/routers/api.py`](app/routers/api.py), [`app/static/app.js`](app/static/app.js) | Server-sent events over a POST request, rendered token by token |
| Observability | [`app/telemetry.py`](app/telemetry.py) | One span per LLM call with OpenTelemetry GenAI attributes (model, input and output tokens, latency, time to first token, cost); OTLP export when configured |
| Report export | [`app/services/efrag_template.py`](app/services/efrag_template.py), [`app/services/ixbrl.py`](app/services/ixbrl.py) | Fills EFRAG's VS Digital Template; runs EFRAG's converter as a separate process for Inline XBRL; Markdown export in `reports.py` |
| Sharing | [`app/services/sharing.py`](app/services/sharing.py) | Signed read-only links with an end date, withdrawal and a visit count |
| Pages | [`app/routers/web.py`](app/routers/web.py), [`app/templates/`](app/templates) | Server-rendered with Jinja and HTMX: forms save in place and update the completeness header |

The JSON API is documented at `/docs` (OpenAPI).

### Design choices

* **The model writes, the code calculates.** Totals, shares and rates come from Python; the prompt hands them to the model as given values. A number check compares every figure in the draft with the data and flags the rest.
* **Pay only for new work.** A draft is keyed by a hash of its inputs, model and prompt version. Unchanged data replays the stored draft without an LLM call or a credit.
* **Fair metering.** Usage is reserved before the AI call and refunded when the call fails, the credit-reservation pattern Stripe recommends for AI products. Counting and reserving happen under a lock on the user's row, so parallel requests cannot overrun a plan; a test sends twelve at once.
* **A misread number is a wrong report.** `0.125` typed as 125, or a stored `12.375` that comes back as 12375 on the next save, is an error no language model check would find. So the parser refuses what it cannot be sure of, the form shows how it read `1.250`, and saving an unchanged form changes nothing.
* **Only Stripe can upgrade a plan.** The plan changes when a signed webhook arrives (HMAC-SHA256, five-minute tolerance), never on the redirect back from Checkout, and each event is applied once because Stripe retries. Without Stripe keys the app runs in demo mode.
* **Cost is a first-class metric.** Every usage event stores input and output tokens and their cost at your configured prices, and every LLM call is a `gen_ai` span that any OpenTelemetry backend can show. The billing page shows the month's AI spend.
* **Private by default.** Someone else's report returns 404, not 403, so ids cannot be probed. API keys and the session secret live in `.env`. Users can download everything stored about them and delete reports, companies or the whole account.
* **Sessions end when they should.** A token carries a mark of the password it was issued under, so a password change logs out every other device and a deleted account's token opens nothing, without a session table.
* **A customer gets less than a bank.** A share link shows either the whole report or only the datapoints of the value-chain cap: what a customer that reports under CSRD may ask a supplier for (Annex II of the regulation), and fewer still for a company with 10 employees or fewer. The mapping from Annex II to the fields is in [`app/vsme.py`](app/vsme.py); it follows a reading of the annex, not a legal review.
* **A link is a key.** A share link carries a signature made with `SECRET_KEY`, so someone who reads the database cannot open reports with it. Wrong, expired and withdrawn links give the same page. The links stay out of the log and out of search engines, and the page a bank sees holds nothing about the account. Before sharing, the owner sees which checks are still open.
* **Hardened pages.** Posts that another website triggers are refused by their `Sec-Fetch-Site` or `Origin` header, the Content-Security-Policy allows no inline scripts, login guesses are limited per address and per account, and an unknown email takes as long to refuse as a wrong password. Errors from the model provider go to the log, not to the page.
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

### Inline XBRL (optional)

```bash
git clone https://github.com/EFRAG-EU/Digital-Template-to-XBRL-Converter.git ../converter
python3 -m venv ../converter/.venv && ../converter/.venv/bin/pip install ../converter
# .env: IXBRL_CONVERTER=../converter, and LibreOffice installed (brew install --cask libreoffice)
```

On a Mac, also set `SOFFICE=/Applications/LibreOffice.app/Contents/MacOS/soffice`. The converter runs in its own environment, without this app's keys, one report at a time. Without these settings the button does not appear.

### Password reset (optional)

Set `SMTP_HOST`, `SMTP_FROM` and, if the server asks for them, `SMTP_USER` and `SMTP_PASSWORD`. Reset links use `PUBLIC_BASE_URL`, work for 30 minutes and only once.

### Stripe test mode

```bash
# .env: STRIPE_SECRET_KEY=sk_test_..., STRIPE_PRICE_PRO=price_..., STRIPE_WEBHOOK_SECRET=whsec_...
stripe listen --forward-to localhost:8000/api/billing/webhook
```

The Pro button then opens Stripe Checkout; pay with a test card and the webhook upgrades the account. Use test-mode keys only; going live also needs VAT settings, invoices and terms.

### Tracing

`pip install -e ".[otel]"` and set `OTEL_EXPORTER_OTLP_ENDPOINT` (or `OTEL_TRACES_EXPORTER=console`) to send a span per LLM call to Jaeger, Grafana Tempo, Langfuse or Datadog. Without it, spans are logged as one JSON line each.

### Choose a model

`LLM_PROVIDER=anthropic` (default, `claude-sonnet-5-5`), `openai` (`gpt-5-mini`) or `ollama` (free and local, `qwen2.5:7b`), with `LLM_MODEL` to override. Start Ollama with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`: by default it reads 4,096 tokens and silently drops the rest, and the review agent sends more.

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
     -d '{"values": {"electricity_mwh": "180", "fuels_mwh": "420,5", "fuels_renewable_mwh": "0", "scope1_tco2e": "76", "scope2_location_tco2e": "54"}}'
curl -X PUT localhost:8000/api/reports/1/disclosures/B7 -H "$AUTH" -H 'content-type: application/json' \
     -d '{"values": {"circular_practices": "none", "waste": [{"type": "20 01 08", "amount": 14, "unit": "tonnes", "recycled_pct": 100, "reuse_pct": 0}]}}'
curl -N -X POST localhost:8000/api/reports/1/disclosures/B3/draft -H "$AUTH"    # streams events
curl -X PATCH localhost:8000/api/reports/1 -H "$AUTH" -H 'content-type: application/json' -d '{"language": "nl"}'   # Dutch drafts
curl -o report.xlsx localhost:8000/api/reports/1/export.xlsx -H "$AUTH"          # EFRAG VS Digital Template
curl -o report.zip localhost:8000/api/reports/1/export.xbrl.zip -H "$AUTH"       # Inline XBRL report package
curl -X POST localhost:8000/api/reports/1/shares -H "$AUTH" -H 'content-type: application/json' -d '{"recipient": "My bank", "days": 30}'   # add "scope": "cap" for a customer: only the value-chain cap datapoints
```

## Tests

```bash
pytest                                                     # SQLite
TEST_DATABASE_URL=postgresql+psycopg://user@host/db pytest  # the same suite on PostgreSQL
ruff check .
```

167 tests, without an API key: a scripted stand-in for the LLM drives streaming, the cache, the number check, quotas under parallel requests, rate limits, refunds on failure, the review agent's tool loop, Dutch drafts and the HTMX pages. [`tests/test_security.py`](tests/test_security.py) covers password guessing, session ends, cross-site posts, headers and odd input, [`tests/test_numbers_and_units.py`](tests/test_numbers_and_units.py) the reading of typed numbers, and [`tests/test_tables.py`](tests/test_tables.py) the fields with rows. The converter has a stand-in in the ordinary suite; the `inline xbrl` workflow runs the real one. Stripe webhooks are tested with signed, tampered, replayed and duplicate events. The EFRAG export is checked for structure (formulas, dropdowns and named ranges untouched) and, where LibreOffice is installed, for the template's own calculations. CI runs the suite on Python 3.12 and 3.13, against PostgreSQL 16, and the LibreOffice check.

## Trade-offs and what to change next

* **Server-rendered pages with HTMX, no JavaScript framework.** One codebase, fast to build and easy to test end to end. A richer editor, with comments or live collaboration, would outgrow it.
* **Writing into EFRAG's workbook at the XML level.** openpyxl drops the template's data-validation extensions, so the export edits the cell XML directly, and a LibreOffice recalculation in CI proves that the formulas still work. It is more code, and it has to be re-checked with every new template version.
* **Credits reserved before each model call.** A failed call is refunded and a user can never overspend the plan, at the price of one more database write per request.
* **Plain HTTPS calls to Stripe instead of the SDK.** Fewer dependencies and a webhook handler that is short enough to read in full, without the SDK's typed objects and automatic API versioning.
* **EFRAG's converter as a separate program.** It is the reference implementation, so its verdict counts and new taxonomy versions come with an update. The price is a second environment, LibreOffice and about half a minute per report.
* **Tables stored as JSON in one column.** A waste table is saved and validated as one datapoint, which keeps the model of the report simple. Questions across companies, such as all mixed waste in a sector, would need real tables.
* **Fuel in MWh, typed over the template's formula.** The template fills fuel use from its own converter sheet, with typical heating values that differ from the Dutch ones in the calculator. It leaves those two cells unlocked, so the export writes the company's own MWh there and the report shows one figure instead of two.

## Limits

* The energy calculator only knows the Dutch factors for 2025 and 2026 and says so when a report covers another country or year. It uses direct (TTW) emissions and the average grid and heat-network factors; add newer or other lists in [`app/emissions.py`](app/emissions.py).
* Stripe runs in test mode; live payments also need VAT handling, invoices and terms of service.
* No email verification: an account works before the address is confirmed.
* The tables are created at start-up, and one added column is filled in by hand (`app/db.py`). A bigger change to an existing table needs a migration tool such as Alembic before the app holds data worth keeping.
* Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to its address and `COOKIE_SECURE=true`; otherwise every visitor shares one IP address in the rate limits.
* Only the Basic Module, in plain language, compared with the regulation but not reviewed by a lawyer. Check the official text and EFRAG's validation sheet before filing.
* No vector database: drafting works from structured data, so it does not need retrieval. The [ESG RAG assistant](https://github.com/tjebbel/esg-rag-assistant) covers search over the standard's text.

## Ideas to extend

* The Comprehensive Module (C1 to C9), and the remaining Basic Module tables (subsidiaries, pollutants).
* Usage-based billing with Stripe meters for AI drafts beyond the plan.
* Ask the ESG RAG assistant for guidance next to each form.

## Sources

* Emission factors for 2025 and 2026: [co2emissiefactoren.nl](https://co2emissiefactoren.nl) (natural gas 1.779 kg CO2e per Nm³, diesel B7 2.462 and petrol E10 2.139 per litre, electricity of unknown origin 0.220 per kWh in 2025 and [0.200 in 2026](https://co2emissiefactoren.nl/factoren/2026/11/elektriciteit/), average heat network 31.95 and [34.31](https://co2emissiefactoren.nl/factoren/2026/12/warmtelevering/) per GJ, all without the supply chain). Heating values: natural gas 31.65 MJ per Nm³ from the [Netherlands list of fuels, January 2026](https://english.rvo.nl/sites/default/files/2026-06/the-Netherlands-list-of-fuels-January-2026.pdf); diesel 36.0 and petrol 31.4 MJ per litre from the notes in the [2024 factor list](https://www.co2emissiefactoren.nl/wp-content/uploads/2024/03/CO2emissiefactoren-2024-2015-dd-20-3-2024.pdf)
* [Delegated Regulation (EU) 2026/1560](https://eur-lex.europa.eu/eli/reg_del/2026/1560/oj/eng), Annex I (the Voluntary Standard) and Annex II (the value-chain cap)
* [EFRAG: VS Digital Template and XBRL Taxonomy](https://www.efrag.org/en/vs-digital-template-and-xbrl-taxonomy) and the [Digital-Template-to-XBRL converter](https://github.com/EFRAG-EU/Digital-Template-to-XBRL-Converter) (MIT)
* [Ondernemersplein: CSRD voor mkb-bedrijven](https://ondernemersplein.overheid.nl/duurzaam-ondernemen/duurzame-bedrijfsvoering/csrd-voor-mkb-bedrijven-dit-moet-u-weten/) (value-chain cap) and [Accountancy Vanmorgen on the NVB ESG Data project](https://www.accountancyvanmorgen.nl/?p=135005)
* [Stripe: usage-based billing for AI companies](https://stripe.com/resources/more/ai-companies-and-usage-based-billing)
* [OpenTelemetry: GenAI observability](https://opentelemetry.io/blog/2026/genai-observability/)

## License

MIT. Bundled: [Pico CSS](https://picocss.com) (MIT) and [htmx](https://htmx.org) (0BSD), licenses in `app/static/vendor/`, and EFRAG's VS Digital Template 2.0.1 (MIT, © EFRAG), license in `app/data/efrag/`.
