# Configuration and modes

## Synthetic Demo

Start the normal loopback server and open `/?demo=1`. The bundled JavaScript builds a clearly labeled synthetic report. It makes no model, external search or consumer-platform calls and does not import examples into a formal cohort. Use the “进入真实工作区” link to leave demo mode.

## Live model and budget

Use your own `DEEPSEEK_API_KEY`, the documented base URL/model, `GEO_LIVE_MODEL_PROJECT` matching the server project, and an explicit `GEO_LIVE_MODEL_COST_MICROS` ceiling. One million micro-yuan equals CNY 1. The CLI `serve` reads process environment; `uv run --env-file .env` loads the example file explicitly. The PowerShell launcher can load an existing Windows user environment key without printing it.

Financial reservations, actual returned usage estimates and uncertain attempts share a run ledger. A budget rejection does not erase earlier calls. Per-run ceilings do not provide an account-wide spending cap.

## Consumer-web collection

Only use live mode with the necessary platform/account authorization. The project records its scope; it cannot grant permission on behalf of a platform. Create a dedicated profile through the existing local command:

```bash
uv run --locked geo-insight collect prepare --project geo-case --data-dir data/local --account-alias my-account
```

Complete login manually. Follow the command's local output and the permission schema in `collection/capability.py` and selectors in `collection/doubao_page.py`; set `GEO_COLLECTION_BROWSER_CONFIG` to your local record and `GEO_COLLECTION_PROFILE_ROOT` to your own profile root. Dates must include a timezone. No example provides forged account hashes or authorization. Do not commit the resulting files.

On CAPTCHA, the collector pauses and the workbench offers a human handoff. Complete the challenge with the mouse in the actual browser, then enter `已验证`. The service checks the challenge and sampling window before resuming; it never solves the challenge automatically.

## Knowledge service

`GEO_KNOWLEDGE_HOME` points to the included knowledge directory after indexing. `GEO_KNOWLEDGE_PYTHON` points to the independent environment's Python executable. Linux users explicitly select `knowledge_base/.venv/bin/python`; Windows users can select `knowledge_base/.venv/Scripts/python.exe`. The read-only bridge removes paid-provider keys from its subprocess environment.

For Windows launcher compatibility, pass `-KnowledgeHome` and `-KnowledgePython` explicitly if the knowledge environment is not the default sibling `.venv-kb` directory. Public-source extraction and local transformer downloads require their own setup; the UI demo does not require either.

## Local access

No-login mode is limited to `127.0.0.1`. An optional `GEO_INSIGHT_WORKBENCH_TOKEN` enables a local access gate. Do not expose the no-auth workspace through a public proxy. `GEO_PUBLIC_DNS_MODE=public_doh` is an explicit alternative resolver for environments with synthetic DNS mappings; private addresses, unsafe ports, redirects and TLS remain checked.
