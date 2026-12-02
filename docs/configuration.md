# Configuration

[Overview](../README.md) · [Architecture](architecture.md) · [Knowledge setup](knowledge-base.md)

This guide covers the local workspace, model budget, collection account and knowledge environment.

## Workspace modes

Start the application and open the root URL for your research workspace. Add /?demo=1 to explore the bundled example without model, search or consumer-platform calls.

The application serves the frontend and API together. No separate frontend build or server is required.

## Model and run budget

Copy .env.example to .env and fill in your own values:

| Setting | Meaning |
| --- | --- |
| DEEPSEEK_API_KEY | Model provider credential |
| DEEPSEEK_BASE_URL | Provider endpoint |
| DEEPSEEK_MODEL | Provider model name |
| GEO_LIVE_MODEL_PROJECT | Same project identifier used by the server |
| GEO_LIVE_MODEL_COST_MICROS | Explicit per-run ceiling in micro-yuan |

One million micro-yuan is CNY 1. For example, 1500000 sets a CNY 1.50 ceiling for one run. Requests reserve budget before execution. Returned usage, estimated charges and uncertain attempts remain accounted for; completed work is retained when another request would exceed the ceiling.

Load the environment file explicitly:

~~~bash
uv run --env-file .env --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
~~~

A run ceiling applies to that run, including eligible artifact revisions. It is not an account-wide limit across all research tasks or a budget for separately configured knowledge-card extraction.

## Consumer-web collection

Use a platform/account for which you have the required authorization. Local configuration records that authorization and binds it to the intended account; it does not grant permission on the platform's behalf.

The setup has three parts: prepare a dedicated profile, record its actual account binding and scope, then check the browser before research.

### 1. Prepare a dedicated profile

~~~bash
uv run --locked geo-insight collect prepare --project geo-case --data-dir data/local --account-alias my-account
~~~

Sign in normally in the opened browser and press Enter in the terminal when ready. The command returns browser and control states. It does not automatically create a browser authorization JSON file.

Choose a locator that uniquely identifies a visible account label for the signed-in account. Use the browser's inspection tools to identify that element. Bind the account by rerunning preparation with the actual locator:

~~~bash
uv run --locked geo-insight collect prepare --project geo-case --data-dir data/local --account-alias my-account --account-selector "<VISIBLE_ACCOUNT_LABEL_SELECTOR>"
~~~

Replace the placeholder before running. A successful binding returns browser_state=account_label_bound and account_identity_sha256. Save that returned digest for the configuration below. The collector checks the same visible identity when starting collection.

Close any manually opened instance using the same dedicated profile before starting another preparation or collection operation.

### 2. Create a local browser configuration

Create data/local/geo-live-browser.json using the following structure. All angle-bracket values are unfilled placeholders; replace them with your actual authorization scope, timezone-aware dates, account digest and current page locators before use.

~~~json
{
  "permission": {
    "project_id": "geo-case",
    "account_alias": "my-account",
    "approval_ref": "<YOUR_AUTHORIZATION_REFERENCE_OR_SCOPE_RECORD>",
    "valid_from": "<ISO_8601_START_WITH_TIMEZONE>",
    "valid_until": "<ISO_8601_END_WITH_TIMEZONE>",
    "max_slots": null,
    "min_interval_seconds": 20,
    "allow_screenshots": false,
    "account_identity_sha256": "<DIGEST_RETURNED_BY_PREPARE>"
  },
  "selectors": {
    "new_conversation": "<NEW_CONVERSATION_SELECTOR>",
    "editor": "<EDITOR_SELECTOR>",
    "send": "<SEND_BUTTON_SELECTOR>",
    "question": "<SUBMITTED_QUESTION_SELECTOR>",
    "answer": "<ANSWER_SELECTOR>",
    "generating": "<GENERATING_STATE_SELECTOR>",
    "completed": "<COMPLETED_STATE_SELECTOR>",
    "login": "<LOGIN_REQUIRED_SELECTOR>",
    "blocked": "<BLOCKED_OR_VERIFICATION_SELECTOR>",
    "panel": "<REFERENCE_PANEL_SELECTOR>",
    "inline": "<INLINE_REFERENCE_SELECTOR>",
    "account_identity": "<SAME_VISIBLE_ACCOUNT_LABEL_SELECTOR>"
  }
}
~~~

| Field | How to fill it |
| --- | --- |
| project_id, account_alias | Match the prepared project and account alias |
| approval_ref | Your genuine permission reference or local scope record |
| valid_from, valid_until | Actual authorized interval, including timezone offset; the current time must fall within it |
| max_slots | A positive submission allowance if one applies; use null when your authorization has no numeric cap |
| min_interval_seconds | Positive interval consistent with the permitted collection scope; 20 is an example setting |
| account_identity_sha256 | The exact digest returned by account binding |
| selectors.account_identity | The same visible identity locator used to obtain the digest |
| Other selectors | Locators verified against the current page and state |

The selector keys match [PageSelectors](../src/geo_insight/collection/doubao_page.py). The permission fields match [BrowserPermission](../src/geo_insight/collection/capability.py). Optional page-context fields are documented in that data class. The Doubao integration also uses its own browser-control probes; verify the current page instead of assuming that locator values are stable.

Use only local ignored storage for this file, login state and browser profiles.

### 3. Set paths and run preflight

Set GEO_COLLECTION_BROWSER_CONFIG to the absolute path of the completed JSON file.

GEO_COLLECTION_PROFILE_ROOT is the **data-directory root** used for browser preparation, not the final Chromium profile directory. If preparation used data/local, use that directory's absolute path or leave the variable unset when the service uses the same data directory. The browser manager appends browser/<project>/consumer-account-<alias-digest> itself. Do not point the variable at the final consumer-account-* directory.

The default configuration file can be checked directly:

~~~bash
uv run --locked geo-insight collect preflight --project geo-case --data-dir data/local --browser-config data/local/geo-live-browser.json
~~~

Preflight opens the dedicated browser and reports sign-in, challenge and control states without submitting a research question. Resolve login_required, captcha_required, profile_busy or missing required controls before starting research. The live run additionally validates permission dates, scope and the actual account identity.

Start the workbench with the same project/data directory and the configured environment file, then submit the research goal from the home composer.

### Human verification during collection

If a CAPTCHA appears, the collector saves a paused state and the workspace offers a handoff. Complete the challenge with the mouse in the actual browser, then enter “已验证” in the workspace. The service rechecks the challenge and sampling window before continuing.

If the challenge remains visible, keep the run paused and finish it manually before requesting another check.

## Knowledge environment

Build the independent knowledge environment as described in [knowledge setup](knowledge-base.md).

| Setting | Expected value |
| --- | --- |
| GEO_KNOWLEDGE_HOME | Absolute path to the indexed knowledge_base directory |
| GEO_KNOWLEDGE_PYTHON | Python executable from the independent knowledge environment |

Typical interpreter paths are knowledge_base/.venv/Scripts/python.exe on Windows and knowledge_base/.venv/bin/python on Linux. Pass the path explicitly when it differs from the application's default sibling environment.

The read-only bridge strips provider keys from the subprocess environment and uses locally prepared retrieval models and indexes. Prepare required model weights during knowledge setup.

## Windows launcher

The launcher accepts explicit project, data directory, budget and knowledge paths:

~~~powershell
.\start-workbench.ps1 -Project geo-case -Port 8768 -ModelCostMicros 1500000 `
  -KnowledgeHome .\knowledge_base -KnowledgePython .\knowledge_base\.venv\Scripts\python.exe
~~~

It can use existing process or Windows user environment model settings. To use an access token, set GEO_INSIGHT_WORKBENCH_TOKEN and add -RequireAccessToken to the launcher.

## Local access and public research

Without a token, the workspace is limited to 127.0.0.1. Keep unauthenticated access local. Public-page research checks address scope, ports, redirects and TLS; GEO_PUBLIC_DNS_MODE=public_doh is an explicit resolver alternative for environments that require it.

## Common setup states

| State | What to check |
| --- | --- |
| Model unavailable | Provider key, model name, project match and explicit budget |
| Knowledge unavailable | Knowledge paths, independent interpreter, built indexes and local model cache |
| Login required | Sign in using the same dedicated account profile |
| Account label unverified | Locator visibility and the digest returned by account binding |
| Profile busy | Another browser instance or collection task using the same profile |
| Permission rejected | Project, dates, timezone, scope and allowed slot count |
| Budget stopped | Run usage, reservations and remaining ceiling |
