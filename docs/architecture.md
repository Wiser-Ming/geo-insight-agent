# Architecture

The FastAPI process serves the same static HTML/JavaScript workspace and authenticated project-scoped API. SSE carries persisted business events; there is no simulated progress timer. The frontend uses native components rather than React.

LangGraph coordinates collection research and delivery. `agent/geo_strategy.py` diagnoses a concrete problem, retrieves structured methods and original passages, generates a strategy and reviews it. Conditional routes return to retrieval or revision within a fixed bound. Evidence gaps do not become invented facts. `delivery/graph.py` stages content and website artifacts using approved strategy references.

The independent `knowledge_base` environment handles parsing, chunking, local embeddings, LanceDB, full-text retrieval and RRF fusion. `knowledge/worker.py` exposes a limited JSON protocol to the agent environment. An optional cross-encoder dependency does not prove a reranker was used; actual receipts must establish that.

SQLite stores project scopes, task and attempt state, metric snapshots, delivery revisions and lineage. Raw captures and method bundles are addressed by digest. Model calls and paid searches use the existing run ledger. Unknown request charges remain conservatively occupied rather than silently freed.

Public page reads validate allowed schemes, public address scope and a fixed connection IP; HTTPS reads also validate TLS. A public DoH resolver is an explicit deployment option, not permission to access private addresses. The workflow does not execute instructions found in source pages or knowledge snippets.

See [workflow](agent-workflow.md), [lineage](evidence-lineage.md), [configuration](configuration.md) and [evaluation](evaluation.md).
