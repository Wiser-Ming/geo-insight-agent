<div align="center">

# GEO Insight Agent

**An evidence-grounded AI research agent for Generative Engine Optimization.**

From observed AI answers to a researchable business opportunity, a cited strategy, and reviewable content.

[中文](README.zh-CN.md) · [Quick start](#quick-start) · [Architecture](docs/architecture.md) · [Evaluation](docs/evaluation.md)

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![LangGraph](https://img.shields.io/badge/Workflow-LangGraph-193C57)

</div>

![Synthetic demonstration of the research workspace](assets/screenshots/workspace.png)

> **Early release · v0.1.0.** Screenshots and the bundled demo are explicitly synthetic. They demonstrate the implemented interface, not a real company's visibility or marketing performance. Original project code is available under [Apache-2.0](LICENSE); third-party components retain their own terms.

## Why this exists

A chatbot can suggest “publish useful content.” A marketing team needs to know **which business problem was observed, which source supports it, which method applies, and what to change**.

GEO Insight Agent keeps those decisions connected. It collects authorized consumer-web observations, freezes the sample and denominators, investigates business evidence, retrieves GEO methods and original passages, and produces strategies and drafts that can be checked before anyone publishes.

It also preserves a useful negative result: an unsuccessful search, a rejected strategy, or an incomplete article stays visible as a limitation rather than turning into a generic success story.

## Product tour

![Synthetic UI walkthrough; no live services used](assets/demo.gif)

| Research thread | Documents and evidence |
| --- | --- |
| Bottom composer, platform and sampling options, actual model usage | On-demand artifact workspace instead of a wall of report panels |
| Saved task history and live SSE business events | Target selection, diagnostics, methods, actions, article, website and retest |
| Pause/resume/cancel and human CAPTCHA handoff | Original answers, archived page excerpts and knowledge source locations |
| Finite follow-ups over the current saved report | Copy/download and immutable delivery versions |

<details><summary>More product views — all Synthetic Demo</summary>

![Synthetic target and competitor view](assets/screenshots/target.png)
![Synthetic knowledge evidence view](assets/screenshots/knowledge.png)
![Synthetic strategy view](assets/screenshots/strategy.png)
![Synthetic website revision view](assets/screenshots/website.png)
![Synthetic full article view](assets/screenshots/article.png)

</details>

## How it works

![Implemented research and evidence architecture](assets/architecture.svg)

```mermaid
flowchart LR
  Q[User query] --> O[Authorized live AI observations]
  O --> A[Brand and source analytics]
  A --> T[Opportunity-aware target selection]
  T --> R[Public website and competitor research]
  R --> D[Business diagnosis]
  D --> K[Task-specific GEO knowledge retrieval]
  K --> S[Strategy generation]
  S --> V[Model review and deterministic gates]
  V -->|targeted feedback, bounded| K
  V --> X[Reviewable deliverables]
  O -. business evidence .-> X
  K -. method evidence .-> X
```

The two evidence paths answer different questions:

- **Business evidence:** Why does this company need this work? Observations, metric members, verified page captures and diagnosis IDs.
- **Method evidence:** Why use this approach? Knowledge record, applicable conditions, source chunk, source title and page/heading location.

A quoted website is not automatically a publishable channel. A public company page does not establish account ownership. A generated prototype is not a deployed website.

## Engineering highlights

- **Live observation:** independent Doubao sessions through an authorized, account-bound Playwright workflow. No CAPTCHA solving; the person completes verification in a usable browser and confirms “已验证”.
- **Opportunity-aware selection:** prioritizes observed businesses with relevant services, evidence coverage and an investigable opportunity. Unknown score dimensions remain unknown.
- **Agentic RAG:** diagnosis-specific method queries, original-passage checks, versioned knowledge bundles, and bounded retrieval feedback. No whole-library prompt dump.
- **Adaptive workflow:** LangGraph condition routing, local review feedback, retained partial results and persisted provider receipts.
- **Context engineering:** compact decision packets, explicit allowed IDs, task-specific skills and separate business/method context.
- **Auditable execution:** SQLite revisions, raw evidence digests, lineage edges, SSE events, conservative request reservations and uncertain-cost accounting.
- **Runtime skills and MCP:** scoped business guidance and read-only tools; these are implemented capabilities, not labels added to the README.

DeepSeek handles task interpretation, candidate extraction, diagnosis and grounded writing/review. Deterministic code handles scope, provenance, quote binding, arithmetic, budget admission and release gates. [Read the technical walkthrough](docs/agent-workflow.md).

## Quick start

Requirements: Python **3.12**, [uv](https://docs.astral.sh/uv/), and a recent Chromium-compatible browser. No database server, API key or account is required for the synthetic demo.

```bash
git clone https://github.com/Wiser-Ming/geo-insight-agent.git
cd geo-insight-agent
uv sync --locked
uv run --locked playwright install chromium
uv run --locked geo-insight init --project geo-case --data-dir data/local
uv run --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
```

Open **http://127.0.0.1:8768/?demo=1**. The API and static frontend run in the same process; there is no separate frontend build.

For the empty live workspace, open **http://127.0.0.1:8768/**. Services remain disabled until configured. The unauthenticated mode binds only to loopback.

### Live configuration

Copy `.env.example` to `.env`, enter your own key, explicitly set the per-run budget, and use `uv run --env-file .env ...`. The application does not silently load secrets from arbitrary files. On Windows, `start-workbench.ps1` can use existing user environment variables.

Live mode also requires an independently built knowledge index, a valid local platform permission record and account binding, and a dedicated browser profile. Login state and permission records are deliberately absent from this release. Follow [configuration](docs/configuration.md) and [knowledge setup](docs/knowledge-base.md). Do not reuse another person's profile or authorization.

```powershell
.\start-workbench.ps1 -Port 8768 -ModelCostMicros 1500000 `
  -KnowledgeHome .\knowledge_base -KnowledgePython .\knowledge_base\.venv\Scripts\python.exe
```

That argument is an explicit **¥1.50 per-run ceiling**, not a promise that a workflow will complete within it. A request is refused if its conservative reservation does not fit. Monetary estimates and unaccounted attempts are shown separately.

## Knowledge base

The release includes the local indexing/retrieval implementation, source metadata, configuration and a download helper. It excludes books, paper PDFs, private training material, vector indexes and extracted proprietary text.

```bash
uv sync --project knowledge_base --locked
uv run python scripts/fetch_knowledge_sources.py --source G03
uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm
uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json
```

Downloads are opt-in and limited to allowlisted public HTTPS sources. Consult the source's terms before ingestion or redistribution. Card extraction is a separate paid operation; it is not run by the no-LLM command. [Details and limitations](docs/knowledge-base.md).

## Evaluation and current limits

[Evaluation](docs/evaluation.md) separates engineering checks, real-run observations, business review and unmeasured marketing effects. Synthetic screenshots are not included in real-run counts. Failed A/B evidence remains a failed result.

The system supports finite follow-ups over saved methods, articles, website changes and retest plans. Operators can request a scoped article or website revision from the homepage; it retains the current evidence, approved strategies and per-run budget, saves a new draft/report revision, and leaves other artifacts unchanged. This is not arbitrary multi-turn research. Channels may remain conditional until the business confirms accounts, rights and fees. Industry content requires professional review. No publishing or website deployment occurs automatically.

AI answers vary across sessions and platforms. Google/Bing guidance is scoped to its source; it is not presented as Doubao's internal ranking rules. No method guarantees citations, rankings, recommendation share or revenue. Real marketing effectiveness requires actual implementation followed by a frozen, comparable retest.

## Project structure

```text
src/geo_insight/   agent, collection, analytics, evidence, delivery, API and web UI
skills/           runtime business guidance
knowledge_base/   isolated knowledge indexing and retrieval implementation
third_party/      attributed Apache-2.0 browser skill
tests/            controlled engineering tests and local HTML fixtures
docs/             architecture, workflow, lineage, configuration and evaluation
assets/           original diagrams and explicitly synthetic product screenshots
scripts/          public-source download and release verification utilities
```

## Development

```bash
uv run --locked pytest -q
```

Tests use controlled local observations and HTML pages unless explicitly stated. Running them does not authorize paid calls or real sampling. [Evidence lineage](docs/evidence-lineage.md) explains how real operations differ.

## Roadmap

Business quality and evidence coverage come first: more reliable competitor research, stronger channel rule coverage, richer scoped revision controls, and better prospective evaluation. These are development goals, not shipped guarantees.

## License and acknowledgements

Original project code, including the separate knowledge service, is licensed under [Apache License 2.0](LICENSE). Third-party software retains its own terms; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Interface research drew on Deep Agents UI, Agent Chat UI, assistant-ui, OpenHands and AG-UI. Their assets, branding and application code were not copied into this interface.
