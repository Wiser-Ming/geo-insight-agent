<div align="center">

# GEO Insight Agent

**Turn AI search visibility into evidence-grounded marketing actions.**

One workspace for answer collection, source research, strategy, content creation, website improvements and retest planning.

[中文](README.zh-CN.md) · [Quick start](#quick-start) · [Architecture](docs/architecture.md) · [Agent workflow](docs/agent-workflow.md) · [Configuration](docs/configuration.md)

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![LangGraph](https://img.shields.io/badge/Agent-LangGraph-173554)
![Knowledge Retrieval](https://img.shields.io/badge/Knowledge-Hybrid_RAG-0F766E)

</div>

![Real Doubao research run in the workspace](assets/live/01-overview.jpg)

*Real run: divorce-lawyer recommendations in Chengdu · 10 captured answers · deliverables pending professional review.*

## Overview

Generative Engine Optimization (GEO) concerns how businesses and content are understood, mentioned and cited in AI-generated answers. A useful business investigation goes beyond counting mentions: it needs to explain which businesses are recommended, which sources are used, what information is missing, and what the team should change next.

GEO Insight Agent connects those questions in an evidence-grounded research workspace. It combines authorized platform observations, public business pages, reproducible metrics and professional knowledge to produce concrete actions, complete articles, website change proposals and retest plans.

It serves brand marketers, content teams, website owners and GEO practitioners preparing research and execution plans for clients. The consumer-web collection integration currently targets Doubao. Business evidence and professional method evidence remain separately traceable throughout the workflow.

## Follow a real run

A saved Doubao investigation used **5 questions across 2 rounds**, imported **10 answers**, and produced **3 diagnoses, 7 knowledge records, 2 strategies, an article and a website proposal**.

![Actual sampling questions and import states](assets/live/02-sampling.jpg)

The investigation then connected answers to grouped metrics, sources and business diagnoses. Its six recommendation observations and four knowledge observations retain separate populations and review states.

![Actual findings and source populations](assets/live/03-analysis.jpg)

Actions were translated into a page-specific before/after proposal and readable content. The screenshot below shows the saved website proposal; professional review and business confirmation remain part of implementation.

![Actual website improvement proposal](assets/live/07-website.jpg)

[Explore all nine real screenshots, article content and result summary →](docs/live-walkthrough.md)

## Business questions and deliverables

| Business question | What the agent investigates | Deliverable |
| --- | --- | --- |
| Does the brand appear when people ask AI for this service? | Independent answers under a frozen question and round plan; mentions, recommendations and citation evidence | Observation records and metric snapshots |
| Which business deserves deeper research? | Observed presence, service fit, identity evidence and researchable gaps | Target rationale and comparison references |
| What information supports the AI answer? | Inline citations, reference panels, source ownership and captured page content | Source analysis and evidence gaps |
| What should the team do next? | Diagnosis-specific methods, implementation conditions, channels and acceptance criteria | Executable action plan |
| What should we write or change? | Approved strategies grounded in business facts and actual captured pages | Complete article and website before/after proposal |
| How will we evaluate implementation? | Baseline questions, sample members and comparable measurement conditions | Retest plan |

## End-to-end workflow

For a query such as “recommended divorce lawyers in Chengdu,” select the collection platform, question count and rounds. The workspace then builds a connected investigation:

1. **Plan the sample.** Expand the goal into independently answerable questions, separate recommendation and knowledge intents, and freeze the run conditions.
2. **Collect answers.** Ask questions through an authorized browser, saving answers, visible references, timestamps and slot states. Pause for human verification when necessary.
3. **Analyze brands and sources.** Show observed businesses, recommendation evidence, reference sources and the members behind each metric.
4. **Research a business.** Check identity, website and service information, then establish the facts and gaps relevant to a researchable opportunity.
5. **Retrieve professional methods.** Search GEO knowledge for the diagnosis, inspect original passages and evaluate applicability.
6. **Develop actions.** Specify the problem, rationale, steps, channel conditions, responsible role and acceptance criteria.
7. **Create deliverables.** Assemble a research answer, article, website proposal, channel plan and retest plan.
8. **Inspect and refine.** Open supporting evidence or request a scoped revision of an article or website proposal.

Legal services are one use case. Recommendations depend on the actual question, available sources and industry requirements; qualified professionals should review externally published specialist content.

![Business flow from observations to human implementation](assets/visuals/business-flow.png)

<details>
<summary>Expand the original technical workflow</summary>

![Research and delivery workflow](assets/diagrams/workflow.svg)

</details>

## What the workspace delivers

### Business and source diagnosis

The report distinguishes platform observations, verified page facts and model judgments. It explains why a business was selected, which pages support a service claim, what remains unknown and how those gaps affect action planning. An unsuccessful page read remains a research status rather than becoming proof that a business lacks a service.

Brand metrics retain their numerator, denominator and sample members. Recommendation and knowledge questions have separate populations, and extraction review coverage remains visible. Inline citations and reference panels are recorded separately so their evidential roles can be understood.

### An actionable marketing strategy

Each strategy connects a concrete diagnosis with business facts and professional methods. Actions include the intended improvement, prerequisites, execution steps, channel conditions and acceptance criteria. Method references retain original locations and scope for review before implementation.

A source cited by an AI answer is a research lead. Selecting that source as a publication channel also requires checking ownership, access, rules and content conditions. Owned websites and external channels have distinct implementation requirements.

### Content and website improvements

Articles are generated around the user question, verified business information and approved strategies. Website proposals refer to captured pages and present the relevant original copy alongside proposed changes. Scoped heading edits preserve unrelated page content.

Users can request changes to a specific article or website proposal from the home workspace. Revisions reuse the run's evidence, approved strategies and budget, and save new artifact and report versions. Users review and implement external publication or live website changes.

### A comparable retest plan

Retest plans retain baseline questions, platform settings, rounds and metric definitions. They support comparable observations after implementation. Changes in mentions, recommendations and citations require actual sampling; leads and conversions should be assessed against the business's own outcome data.

## A workspace organized around the research task

![Workspace interaction with the built-in example](assets/demo.gif)

| Workspace area | What users can do |
| --- | --- |
| Bottom composer | Enter a goal, select the platform and sampling settings, and see the model and run spending |
| Research thread | Follow collection, public research, method retrieval, strategy review and delivery |
| Final answer | Move from key findings to actions, content and retest arrangements |
| Artifact workspace | Read articles, website changes, action steps and method references; request scoped edits |
| Evidence detail | Inspect the answer, page passage, metric members or original professional source behind a claim |
| Research history | Reopen saved runs, reports and artifact versions |

Progress comes from persisted service events. Human verification, missing information and budget stops are represented as actionable states.

<details>
<summary>Explore the built-in example's business, knowledge, strategy, website and article views</summary>

### Business research

![Business research example](assets/screenshots/target.png)

### Methods and original passages

![Knowledge retrieval example](assets/screenshots/knowledge.png)

### Action plan

![Strategy example](assets/screenshots/strategy.png)

### Website before/after

![Website improvement example](assets/screenshots/website.png)

### Complete article

![Article example](assets/screenshots/article.png)

</details>

## System architecture

The system combines a local workspace, an agent application, an independent knowledge service and local persistence. FastAPI serves the UI, business API and event stream. LangGraph coordinates collection, statistics, research and delivery. A separate Python environment provides knowledge retrieval and original passage lookup.

![Layered system architecture](assets/visuals/system-map.png)

Read the illustration from users, through the agent, to data/knowledge and external services. Browser, public-page and model access use their respective adapters; knowledge retrieval connects through the local read-only bridge.

<details>
<summary>Expand the original container and service architecture</summary>

![Container and service architecture](assets/diagrams/containers.svg)

</details>

| Layer | Components | Responsibility |
| --- | --- | --- |
| Interaction | Native HTML / JavaScript | Research thread, composer, artifacts, evidence, revisions and human handoff |
| Application | FastAPI, SSE | Project-scoped actions, status, persisted events and access control |
| Orchestration | LangGraph | Stage dependencies, strategy review, bounded retrieval and revision |
| Business services | Collection, analytics, research, strategy and delivery | Convert observations and sources into diagnoses, actions and deliverables |
| Model | DeepSeek adapter | Goal interpretation, extraction, diagnosis, writing and semantic review |
| Knowledge | Independent retrieval service | Parsing, chunks, vector/full-text search, method cards and source lookup |
| Persistence | SQLite, evidence files, LanceDB | Runs, spending, metrics, artifact versions, lineage and knowledge indexes |
| Tool access | Project-scoped read-only MCP | Controlled evidence and knowledge access for compatible clients |

Models handle interpretation and generation. Programmatic controls enforce metric populations, reference scope, quotation checks, permissions, budget and revision constraints. The application bridges to its knowledge environment through a local JSON-lines worker; MCP is a separate read-only tool interface.

[Explore the architecture guide and all six diagrams →](docs/architecture.md)

## Knowledge-driven strategy and two evidence paths

A strategy must explain **why this business needs an action** and **why the proposed method fits the problem**.

- **Business evidence** comes from observed answers, metric snapshots and captured public pages.
- **Method evidence** comes from professional sources, original passages and their applicability conditions.

The knowledge service supports vector retrieval, keyword/full-text retrieval and Reciprocal Rank Fusion (RRF). The agent constructs queries from a diagnosis, reads original passages, checks quotations and knowledge versions, and evaluates platform and industry scope. Structured method cards help locate guidance; original passages support verification.

![Business and method evidence behind each deliverable](assets/visuals/evidence-map.png)

<details>
<summary>Expand the original knowledge retrieval pipeline</summary>

![Knowledge retrieval and grounded strategy](assets/diagrams/knowledge.svg)

</details>

Retrieval relevance and method applicability are assessed separately. Google or Bing guidance is used within its stated scope rather than treated as Doubao's internal ranking rules. See the [knowledge guide](docs/knowledge-base.md).

## Traceability by design

Each stage retains the data needed to check its conclusions.

| Object | Retained information | Inspection path |
| --- | --- | --- |
| Sampling plan | Questions, intent groups, platform, rounds and run conditions | Run plan and slots |
| Observation | Submitted question, answer, time, visible reference state and raw digest | Captured answer |
| Metric snapshot | Value, numerator/denominator members and review coverage | Sample membership and definitions |
| Business fact | Source page, original passage and capture status | Page evidence |
| Method evidence | Source, chunk location, quote, applicability and knowledge version | Original professional passage |
| Strategy and artifact | Diagnosis, business and method references; revision relationships | Backward trace from a deliverable |
| Run record | Stage events, request attempts, spending and stop reasons | Run status and usage |

Reports and artifacts use versioned references. Export manifests and digests support integrity checks while lineage connects observations, methods and edits. See [evidence lineage](docs/evidence-lineage.md).

## Quick start

Requirements: **Python 3.12** and [uv](https://docs.astral.sh/uv/).

~~~bash
git clone https://github.com/Wiser-Ming/geo-insight-agent.git
cd geo-insight-agent
uv sync --locked
uv run --locked playwright install chromium
uv run --locked geo-insight init --project geo-case --data-dir data/local
uv run --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
~~~

Open the [example workspace](http://127.0.0.1:8768/?demo=1) without model credentials, or the [research workspace](http://127.0.0.1:8768/) for your own runs. The main service serves the frontend directly.

### Configure live research

Copy `.env.example` to `.env` and supply your model, budget, knowledge and browser settings.

| Variable | Purpose |
| --- | --- |
| DEEPSEEK_API_KEY | Your model provider key |
| DEEPSEEK_BASE_URL, DEEPSEEK_MODEL | Provider endpoint and model |
| GEO_LIVE_MODEL_PROJECT | Project matching the server argument |
| GEO_LIVE_MODEL_COST_MICROS | Per-run ceiling in micro-yuan |
| GEO_COLLECTION_BROWSER_CONFIG | Local browser and authorization record |
| GEO_COLLECTION_PROFILE_ROOT | Data-directory root used for browser preparation; see configuration |
| GEO_KNOWLEDGE_HOME, GEO_KNOWLEDGE_PYTHON | Indexed knowledge directory and its Python interpreter |

For example, GEO_LIVE_MODEL_COST_MICROS=1500000 sets a CNY 1.50 ceiling for one run. Requests reserve budget before execution; used, reserved and uncertain amounts remain accounted for. When no further request fits, the workflow preserves completed work and stops new paid calls.

Load the environment file explicitly:

~~~bash
uv run --env-file .env --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
~~~

On Windows, the launcher also accepts explicit knowledge paths:

~~~powershell
.\start-workbench.ps1 -Port 8768 -ModelCostMicros 1500000 `
  -KnowledgeHome .\knowledge_base -KnowledgePython .\knowledge_base\.venv\Scripts\python.exe
~~~

### Prepare the collection browser

After obtaining the required platform and account authorization, prepare a dedicated profile:

~~~bash
uv run --locked geo-insight collect prepare --project geo-case --data-dir data/local --account-alias my-account
~~~

After signing in, follow [configuration](docs/configuration.md) to bind the visible account, create the local authorization JSON and run preflight. If a CAPTCHA appears, sampling pauses and the workspace offers a handoff. Complete it with the mouse in the actual browser, then enter “已验证” in the workspace to recheck and resume.

### Build the knowledge library

The knowledge service uses its own environment and a source catalog. This example indexes one public guide:

~~~bash
uv sync --project knowledge_base --locked
uv run python scripts/fetch_knowledge_sources.py --source G03
uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm
uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json
~~~

--no-llm builds original-source retrieval without paid method-card extraction. The first local embedding run may download model weights. Point the main application's knowledge settings to this environment after indexing. See [knowledge setup](docs/knowledge-base.md) for sources, cards and retrieval modes.

## Operation and deployment

- Use an authorized account and dedicated profile for consumer-web collection; sign-in and CAPTCHA completion are manual.
- The default workspace binds to loopback. Configure GEO_INSIGHT_WORKBENCH_TOKEN when using the access gate, and keep unauthenticated services off public interfaces.
- Model spending is managed per run. Optional paid knowledge-card extraction is configured separately.
- Users review and implement content and website changes; retained evidence and revisions support handover and retesting.
- AI answers vary between runs. Evaluate strategy outcomes through comparable sampling and relevant business measures.

## Technology and repository map

| Technology | Role |
| --- | --- |
| Python 3.12, FastAPI, Pydantic | Application service, interfaces and data contracts |
| LangGraph, SQLite Checkpointer | Workflow orchestration and checkpoints |
| Playwright | Authorized web collection and browser interaction |
| DeepSeek | Structured interpretation, diagnosis, writing and review |
| haiku.rag adapter, sentence-transformers, LanceDB | Local knowledge processing and hybrid retrieval |
| SQLite, local files | Business records, spending, evidence and artifact revisions |
| HTML, JavaScript, SSE, MCP | Workspace, live events and read-only tool access |

~~~text
geo-insight-agent/
├── src/geo_insight/
│   ├── web/           # Workspace, business API and event stream
│   ├── agent/         # Orchestration, model calls and grounded strategy
│   ├── collection/    # Sampling, browser collection and verification
│   ├── analytics/     # Extraction, metrics and populations
│   ├── casework/      # Public business research
│   ├── delivery/      # Actions, content, website and report versions
│   ├── knowledge/     # Independent knowledge environment bridge
│   └── core/          # Storage, project scope and references
├── knowledge_base/    # Independent knowledge service and source catalog
├── skills/            # Agent stage instructions
├── third_party/       # Browser tools and upstream notices
├── tests/             # Automated checks
├── docs/              # Architecture and usage guides
└── assets/            # Interface examples and editable diagrams
~~~

Local checks:

~~~bash
uv run --locked pytest -q
uv run python scripts/verify_release.py
~~~

## Documentation

| Guide | Contents |
| --- | --- |
| [Architecture](docs/architecture.md) | System context, containers, modules, knowledge and data boundaries |
| [Real run walkthrough](docs/live-walkthrough.md) | Nine genuine screenshots connecting sampling, analysis, methods, strategy and deliverables |
| [Agent workflow](docs/agent-workflow.md) | Stage contracts, review loops, verification and artifact revision |
| [Evidence lineage](docs/evidence-lineage.md) | Metric populations, two evidence paths, versions and exports |
| [Measurement and retesting](docs/evaluation.md) | Visibility metrics, review coverage, baselines and comparable follow-up |
| [Configuration](docs/configuration.md) | Model, budget, browser, knowledge and local access |
| [Knowledge library](docs/knowledge-base.md) | Source import, indexing, retrieval and original passage lookup |
| [Workspace guide](docs/ui-design.md) | Research layout and artifact interaction |

## License

Licensed under [Apache-2.0](LICENSE). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party components.
