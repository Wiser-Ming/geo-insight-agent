# Rebuilding knowledge locally

The independent environment includes the existing haiku.rag adapter, local sentence-transformer embeddings, document and card stores, keyword/FTS indexes, RRF retrieval, card extraction and original passage lookup. The release contains **code and metadata**, not the original internal library, its indexes or extracted copyrighted text.

1. Run `uv sync --project knowledge_base --locked` to install its separate Python 3.12 environment. Dependencies are pinned in its project metadata; the root agent lock does not lock this separate environment.
2. Inspect `knowledge_base/catalog/sources.json` and each source's terms. `scripts/fetch_knowledge_sources.py --source G03` explicitly downloads one allowlisted public guide to local ignored storage and updates its catalog path. No bulk paper download occurs by default.
3. Run `uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm`. Initial local model weights may download. This builds source retrieval without sending the document to a model.
4. Run `uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json`. Inspect source IDs and chunks. Vector and hybrid modes use local embeddings.
5. Point the main agent's `GEO_KNOWLEDGE_HOME` and `GEO_KNOWLEDGE_PYTHON` to this directory/environment. Original-document evidence can support a scoped editorial method after review, even without pre-extracted cards.

Card extraction is a separate paid operation with its own configuration. Source entries are shipped with `llm_extraction=false`; deciding to enable extraction does not inherit the main agent's financial permission. Do not run it without a separate cost decision.

Local/private documents are intentionally absent. Public availability does not establish redistribution rights. The fetch helper only accepts selected catalog HTTPS hosts, rejects cross-host redirects and does not bypass restrictions. Imported materials remain in ignored local directories.

Capability boundaries matter: a framework dependency supporting cross-encoders does not prove an independent reranker was deployed; source content is not automatically a validated method; and publication of a paper does not validate the method for every generative engine. Preserve original scope and limitations.
