# System architecture

[中文项目介绍](../README.zh-CN.md) · [Overview](../README.md) · [Workflow](agent-workflow.md) · [Evidence lineage](evidence-lineage.md)

GEO Insight Agent connects a browser-based workspace, a Python agent application and an independently indexed knowledge environment. The architecture keeps three concerns explicit: what was observed, how an action was justified, and which version of a deliverable is being reviewed.

## Visual orientation / 直观架构导览

Start with these three complementary views, then use the editable technical diagrams below for module-level detail.

### Business flow / 业务全流程

![From observed answers to actionable deliverables](../assets/visuals/business-flow.png)

Collection, analysis, method retrieval, strategy and deliverables form the application path. The dashed handoff marks user review and implementation; comparable retesting closes the business loop.

### System layers / 系统分层

![Layered architecture](../assets/visuals/system-map.png)

The workspace communicates with the Python application over HTTP/SSE. The agent coordinates dedicated collection, research and model adapters, stores business state locally and accesses an independent knowledge environment through a read-only process bridge. The external-service connector groups application integrations; each service is accessed through its appropriate adapter.

### Evidence to artifacts / 从依据到成果

![Business and professional evidence supporting strategy](../assets/visuals/evidence-map.png)

Business evidence supports a diagnosis; original professional passages and their applicability support the method. Strategies connect both paths to content, website proposals and retest plans.

[See these stages in a real saved run →](live-walkthrough.md)

## Detailed architecture map

| View | Question it answers | Editable source |
| --- | --- | --- |
| System context | Who uses the system, and which external services does it interact with? | [context.mmd](../assets/diagrams/context.mmd) |
| Containers and services | Where do the UI, agent, tools, knowledge and state live? | [containers.mmd](../assets/diagrams/containers.mmd) |
| Agent workflow | How does a research goal become an evidence-grounded deliverable? | [workflow.mmd](../assets/diagrams/workflow.mmd) |
| Knowledge pipeline | How are professional sources retrieved and applied? | [knowledge.mmd](../assets/diagrams/knowledge.mmd) |
| Evidence relationships | How can a claim be traced back to observations and methods? | [lineage.mmd](../assets/diagrams/lineage.mmd) |
| Interaction sequence | How do actions, tool results and live updates reach the user? | [sequence.mmd](../assets/diagrams/sequence.mmd) |

The context and container views use C4-style levels of abstraction. The evidence view is a conceptual relationship model, rather than a literal database schema. SVG exports provide stable document rendering; each Mermaid file is the editable source for the corresponding view.

## 1. System context

![System context](../assets/diagrams/context.svg)

The research team supplies a business question, platform and sampling settings. The system observes authorized consumer-platform answers, checks relevant public websites, retrieves professional knowledge and uses a model for structured interpretation and writing.

| External actor or system | Information exchanged | Responsibility boundary |
| --- | --- | --- |
| Research and marketing team | Goals, settings, review decisions and revision requests | Select the objective, confirm access and implement reviewed actions |
| Consumer AI platform | Questions, answers and visible references | Platform behavior and account access remain external |
| Public business websites | Identity, services and page passages | Captured text establishes source evidence within its scope |
| Model provider | Scoped context and structured outputs | Interpretation and generation are checked against evidence and budget |
| Knowledge collection | Documents, chunks and professional methods | Source rights, original locations and applicability remain attached |
| Business deliverables | Strategies, articles, website proposals and retest plans | External publication is a user-controlled activity |

The system's output boundary is the reviewable business deliverable. A proposed website change does not itself modify a live site, and a proposed channel does not establish access to publish there.

## 2. Containers and service responsibilities

![Container and service view](../assets/diagrams/containers.svg)

### Workspace and application API

FastAPI serves the native HTML/JavaScript workspace alongside project-scoped business endpoints. The same application supplies history, sampling status, report details, evidence and artifact revisions. Persisted Server-Sent Events (SSE) carry stage updates to the research thread.

The frontend organizes information by task: a bottom composer starts research, the central thread shows progress and the final answer, and an artifact workspace presents long-form content. Evidence is opened on demand from the claim or deliverable.

### Agent orchestration

The supervisor graph coordinates collection, statistics, public research and delivery. The delivery flow incorporates a knowledge-grounded strategy graph with diagnosis, retrieval, generation and review nodes. Conditional routes request additional method evidence or revise failed strategies within bounded attempts.

| Module | Main responsibility |
| --- | --- |
| Collection | Freeze sampling slots, manage browser operations, capture observations and pause for human verification |
| Analytics | Extract candidates, preserve review coverage and compute population-specific metric snapshots |
| Public research | Check identity, relevant services, captured pages and target opportunities |
| Strategy | Connect diagnoses, business evidence and applicable professional methods |
| Delivery | Produce articles, website proposals, channels, report revisions and retest plans |
| Model adapter | Constrain structured responses and account for attempts and spending |
| Runtime Skills | Supply stage-specific business requirements and record their loaded versions |

The graph establishes stage order. Domain services enforce the contracts: references must resolve within the project, quotations must be supported by their source, and content must use eligible strategy and evidence references.

### Independent knowledge environment

The knowledge environment handles parsing, chunking, local embeddings, LanceDB, lexical/full-text indexes, RRF fusion and original passage lookup. Separating it from the application keeps document-processing and embedding dependencies independent of the main service.

The application's read-only adapter supports CLI JSON exchanges and a persistent JSON-lines worker. The worker accepts a restricted operation set, such as document search, method lookup and original chunk reads. Provider credentials are removed from the read-only subprocess environment.

A separately exposed MCP server provides project-scoped read-only evidence and knowledge tools for compatible clients. It is a tool access surface; the internal knowledge bridge remains a local process interface.

### Persistence

| Store | Contents | Purpose |
| --- | --- | --- |
| Business SQLite | Project scope, runs, attempts, observations, metrics, reports, artifacts and lineage | Durable business state and version references |
| Graph checkpoints | Orchestration state | Preserve execution state across supported workflow transitions |
| Local evidence files | Captures, source content, method bundles and exports | Retain original bytes and integrity digests |
| Knowledge stores | Source documents, chunks, catalogs, cards and retrieval indexes | Reusable retrieval with source locations |

Run records, graph checkpoints and artifact versions serve different purposes. A checkpoint captures execution state; an artifact revision records an authored output; raw evidence preserves what a source actually contained.

## 3. Agent workflow and review routing

![Agent workflow](../assets/diagrams/workflow.svg)

The main flow is collection → statistics → research → delivery. Within delivery, the strategy graph diagnoses a concrete problem, retrieves methods, generates proposed actions and reviews them.

Review combines semantic assessment with deterministic checks. Already approved items remain available while failed items can be revised. A request for additional methods can return to retrieval; a writing problem can return to generation. Missing business or channel evidence is recorded as a gap rather than repaired through unsupported wording.

Human verification is an explicit collection state. Sampling pauses, the user completes the challenge in the browser and submits “已验证,” and the collector rechecks the browser before continuing. No downstream result depends on bypassing that handoff.

See the [workflow guide](agent-workflow.md) for stage inputs, outputs and recovery behavior.

## 4. Knowledge retrieval and grounding

![Knowledge retrieval pipeline](../assets/diagrams/knowledge.svg)

Knowledge preparation and research-time retrieval are separate paths:

1. Import an authorized source and preserve its identity and original location.
2. Parse and chunk the document.
3. Build vector and lexical/full-text retrieval stores.
4. Optionally extract structured method cards through separately configured model processing.
5. At research time, construct a query from a business diagnosis.
6. Retrieve candidate sources and methods, using the selected retrieval mode.
7. Read original passages, verify quotations and evaluate platform, industry and implementation scope.
8. Attach accepted method evidence to the strategy alongside business evidence.

Hybrid document retrieval combines ranked results through RRF. Method-card lookup and original passage lookup retain their separate roles; the diagram describes the logical knowledge path rather than requiring every lookup to execute an identical ranking pipeline.

Retrieval scores express relevance. They do not establish marketing effectiveness or applicability to every generative engine. Original source limitations remain part of the strategy context.

See [knowledge setup](knowledge-base.md) for indexing and environment configuration.

## 5. Evidence and revision relationships

![Conceptual evidence relationship model](../assets/diagrams/lineage.svg)

A strategy connects diagnoses and method passages; diagnoses connect observations, metrics and public sources. Artifact revisions record the strategy basis, while report revisions organize the deliverables and retest arrangements for a run.

The diagram shows business relationships, not SQL tables or foreign-key declarations. Common references are scoped by project, object kind, identity and revision. The storage layer also records lineage edges, review states and integrity metadata beyond the simplified diagram.

Two independent paths explain an artifact:

- **Business path:** artifact → strategy → diagnosis → observation, metric or public-page evidence.
- **Method path:** artifact → strategy → knowledge evidence → original professional passage.

Scoped article and website edits produce new artifact/report revisions and preserve earlier versions. Review decisions apply to the version being reviewed; a later revision can require renewed review.

See [evidence lineage](evidence-lineage.md) for metric membership, original quotations and export integrity.

## 6. Request and event sequence

![Workspace interaction sequence](../assets/diagrams/sequence.svg)

User actions travel through HTTP requests. Long-running research emits persisted events that the workspace receives through SSE. Tool results and usage are saved before they are presented as research progress.

The tools participant groups distinct adapters for readability: browser collection, public research, model calls and knowledge lookup are separate operations. A human-verification branch applies to browser collection. Reading evidence does not require a new model request; a scoped content revision uses the run's evidence and remaining budget.

## Deployment and trust boundaries

The standard local setup runs the FastAPI application, a dedicated collection browser and the independent knowledge interpreter on the same machine. SQLite, evidence files and knowledge indexes are local persistence. Model APIs and observed public platforms are external services.

| Boundary | Control |
| --- | --- |
| Project access | Actor roles and project-scoped references |
| Browser account | Dedicated profile and locally recorded authorization |
| Public-page research | Scheme, public-address, redirect, port and TLS checks |
| External source content | Treated as evidence, without tool-execution authority |
| Model calls | Structured contracts, evidence validation and run-budget reservations |
| Knowledge subprocess | Restricted read-only operations and credential-filtered environment |
| Artifact revision | Expected report revision, eligible strategy references and retained history |

A local access token is configurable; no-auth operation is restricted to loopback. For setup details, see [configuration](configuration.md).
