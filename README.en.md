# Koti

**Compares your suppliers' quotes with AI, inside Odoo, and tells you which one to pick and why.**

[Versión en español](README.md) · [Code guide (Spanish)](docs/GUIA-DEL-CODIGO.md) · [Odoo module (koti-odoo)](https://github.com/diegohdez-dev/koti-odoo)

![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB) ![Odoo 19](https://img.shields.io/badge/Odoo-19-714B67) ![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-pgvector-336791) ![LangGraph](https://img.shields.io/badge/LangGraph-agent-1C3C3C) ![MIT license](https://img.shields.io/badge/license-MIT-green)

A buyer receives PDF quotes from several suppliers on their Odoo requests for quotation (RFQs) and clicks **"Comparar con Koti"** (Compare with Koti). Koti reads each PDF, puts everything in the same currency and lead-time units, checks each supplier's real delivery history and recommends one. It then fills in that RFQ and explains its decision in one paragraph.

**Koti never confirms, cancels or sends anything.** The AI proposes; a person decides.

<p align="center">
  <img src="docs/img/piezas.png" width="49%" alt="Koti's building blocks">
  <img src="docs/img/viaje.png" width="49%" alt="The journey of a quote">
</p>

*(The diagrams are in Spanish: the left one shows the building blocks, the right one the nine steps from incoming PDF to the buyer's confirmation.)*

## Results

Measured with **evals**: answers written by a purchasing person, compared against Koti's output.

| Metric | Result |
|---|---|
| Correctly read fields across 15 PDF quotes (supplier, currency, VAT, line items, totals, lead times…) | **168 of 169 (99%)** with Gemini · 169 of 169 with Groq |
| Quotes read with zero errors | **14 of 15** |
| Recommendations matching a person's decision | **3 of 3** with Groq, in two runs (Gemini run pending: the free daily quota ran out) |
| PDFs with hidden prompt injection that fooled the agent | **0** |
| AI cost per quote read | ≈ 0.004 USD |
| AI cost per full comparison | ≈ 0.02 USD |
| Automated tests | 68 in the service + 11 in the Odoo module |

The 15 PDFs are fictional and deliberately hard: messy tables, a letter with no table, a scanned PDF, Mexican pesos, an ambiguous "$", VAT-inclusive prices, business days, a near-copy of another quote, an incomplete quote that looks cheap and two with instructions hidden for the AI. Full reports are in [evals/results/](evals/results/).

## How it works

1. **The admin connects their Odoo** from Purchase → Settings → Koti: picks an AI model and pastes their own keys (BYOK). Nobody has to approve anything; Koti verifies the request really comes from that Odoo.
2. **PDFs arrive.** The supplier replies by email (or the buyer attaches the file). Odoo notifies Koti with a signed webhook, and Koti reads it in the background.
3. **The buyer clicks "Comparar con Koti".** Code normalizes the alternatives, an agent looks into the history and recommends, and the result shows up in the RFQ's Koti tab.
4. **The buyer reviews and confirms** the order in Odoo.

<p align="center">
  <img src="docs/img/odoo-koti.png" width="720" alt="Koti tab in an Odoo RFQ showing the recommendation">
  <br><sub>The Koti tab inside the RFQ: recommendation, reasons, discarded quotes, main risk and what to check (demo data; the module UI is in Spanish).</sub>
</p>

The rule behind the whole design: **the AI reads, understands and recommends; code calculates, validates and writes.** The AI does no arithmetic, and the agent has no tool that can write to Odoo.

## Under the hood

| Piece | What it does | Technique |
|---|---|---|
| PDF reading | PDF → validated JSON, with arithmetic checks | Structured output, Pydantic |
| Memory | Odoo purchase history, exact on-time rate per supplier | SQL + RAG with pgvector embeddings |
| Matching | "Lámina acero 2mm" in the PDF = `Steel sheet 2 mm` in Odoo | Embeddings + LLM confirmation |
| Comparison | Same currency (Odoo's rates), net of VAT, calendar days, copies and incomplete quotes | Code only |
| Agent | Investigates with read-only tools and returns a structured recommendation | LangGraph, tool calling |
| Prompt-injection defense | Hidden or AI-directed text is detected and that quote cannot be recommended | Code before the LLM, 4 layers |
| Resilience | Retries, per-minute limits, fallback model and another provider (Gemini → Groq) | Own layer over a common interface |
| Multi-tenancy | Each company sees only its data, with encrypted keys | PostgreSQL Row-Level Security, Fernet |
| Integration | Signed webhooks, job queue, worker | FastAPI, HMAC-SHA256, `SKIP LOCKED` |

## Tech stack

Python 3.14 · FastAPI · LangGraph · Pydantic · SQLAlchemy · PostgreSQL 18 + pgvector · Google Gemini (models and embeddings) · Groq · Odoo 19 (JSON-2 API) · Docker

This repository is the **service** (AI, API, queue and database). The Odoo module lives in [koti-odoo](https://github.com/diegohdez-dev/koti-odoo). They share only the signed-webhook contract.

## Getting started (development)

You need Docker, Python 3.14, an Odoo 19 instance with Purchase (Docker works) and a Google Gemini key ([aistudio.google.com](https://aistudio.google.com)). A Groq key is optional ([console.groq.com](https://console.groq.com)).

1. Copy `.env.example` to `.env` and fill in your values.
2. `docker compose up -d`
3. `python -m venv .venv` and `pip install -r requirements.txt`
4. Create an Odoo test database with Purchase, Inventory and `purchase_requisition`, and load the sample data with `scripts/seed_odoo.py` (see the Spanish README for the exact commands).
5. Install the [koti-odoo](https://github.com/diegohdez-dev/koti-odoo) module.
6. Run `python -m app.cli serve` (API on http://127.0.0.1:8090) and `python -m app.cli worker`. For a local Odoo, set `KOTI_ALLOW_PRIVATE_ODOO=true`; in production it must be `false`.
7. In Odoo: Purchase → Configuration → Settings → Koti → **Conectar con Koti** (the module's UI is in Spanish).

Tests: `python -m pytest` (no network, no AI quota).

## Known limitations

- Odoo must be able to reach Koti's API; a polling mode for closed installations is pending.
- Koti does not yet check that a PDF really is a quote, or that its supplier matches the RFQ's.
- AI providers: Gemini and Groq. OpenAI and Claude are planned on the same layer.

## How it was built

Koti is a learning project, built in six stages: extraction → history and RAG → agent → evals → multi-tenancy → Odoo integration. The plan, in Spanish, is in [PROJECT-PLAN.md](PROJECT-PLAN.md).

## License

[MIT](LICENSE)
