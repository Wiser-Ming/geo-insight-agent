# Knowledge library

[Overview](../README.md) · [Architecture](architecture.md) · [Configuration](configuration.md)

The knowledge service supplies professional methods and original passages for business-specific GEO strategy. It maintains source identity, location and applicability so the agent can explain why a method is relevant to a diagnosis.

![Knowledge pipeline](../assets/diagrams/knowledge.svg)

## What the service provides

| Capability | Purpose |
| --- | --- |
| Source catalog | Identify a document, its origin and import settings |
| Parsing and chunking | Preserve searchable text with source locations |
| Local embeddings | Retrieve passages by semantic similarity |
| Keyword and full-text search | Find exact terms and related lexical matches |
| Hybrid retrieval | Combine ranked document results with RRF |
| Method cards | Organize structured guidance and its source references |
| Original passage lookup | Check the wording behind a retrieved method |
| Read-only application bridge | Connect the independent environment to the agent |

The source catalog is included with the code. Import the documents you are authorized to use and build their indexes locally.

## 1. Install the independent environment

From the repository root:

~~~bash
uv sync --project knowledge_base --locked
~~~

The knowledge service has its own Python 3.12 environment and lockfile. It contains the document-processing and embedding dependencies separately from the application environment.

## 2. Choose and import sources

Inspect knowledge_base/catalog/sources.json for document identities and source metadata. For the allowlisted public guide G03:

~~~bash
uv run python scripts/fetch_knowledge_sources.py --source G03
~~~

The helper saves the source in local ignored storage and updates its catalog path. It checks supported HTTPS hosts and redirects. Review source terms when importing additional documents; public access and redistribution rights are separate.

## 3. Build original-source retrieval

~~~bash
uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm
~~~

This prepares parsed passages and retrieval indexes without paid method-card extraction. Initial local model weights may need to download. Keep the resulting indexes and model cache available for the application's read-only retrieval process.

## 4. Check retrieval

~~~bash
uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json
~~~

| Mode | Use |
| --- | --- |
| keyword | Lexical matching |
| fts | Full-text retrieval |
| vector | Local semantic retrieval |
| hybrid | Rank fusion across retrieval paths |

Inspect the returned source identities and chunks. Original passages remain useful evidence even when structured method cards have not been extracted.

## 5. Connect the main application

Set GEO_KNOWLEDGE_HOME to the indexed knowledge_base directory and GEO_KNOWLEDGE_PYTHON to the independent environment's interpreter.

Typical interpreter locations:

- Windows: knowledge_base/.venv/Scripts/python.exe
- Linux: knowledge_base/.venv/bin/python

Use absolute paths in the running application's environment. The bridge uses local models and indexes and removes paid-provider keys from its read-only subprocess environment. Complete model preparation before starting research.

## Structured method cards

Cards describe a method, concept, metric or finding and keep references to the source passages. Extracting them is a separate configured operation; source entries use llm_extraction=false by default.

Original-source indexing and model-based card extraction are independent choices. If enabling extraction, configure its provider and budget separately from the main agent's run ceiling.

## Applying knowledge to a business problem

The agent starts with a concrete diagnosis, constructs a knowledge query, retrieves candidates and reads original support. It then evaluates the source's engine scope, industry assumptions, implementation conditions and limitations.

A method is accepted as strategy evidence only with its source context. Retrieval relevance alone does not establish applicability. A guide for one engine can inform an editorial practice without establishing another engine's internal ranking behavior.

See [evidence lineage](evidence-lineage.md) for how method references connect to strategies and deliverables.
