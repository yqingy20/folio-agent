# Folio Books · Policy-aware retail agent

Folio is the implementation of **Policy-Aware LLM Agent for Reliable Retail Task Execution** for COMS 4995-15. A simulated customer can check an order, cancel it before shipment, open an eligible return and request a simulated refund after the warehouse records receipt. The Streamlit interface exposes the plan, current state, tool calls, rule decisions and approval queue.

## Current release

The two course submission files are the source ZIP and its accompanying design PDF. The [course requirements index](COURSE_REQUIREMENTS.md) maps the seven rubric items to their code, evidence and live demo steps. The [acceptance matrix](audit/traceability.md) links the tests and evidence for each requirement. The [evaluation report](audit/evaluation.md) distinguishes the formal real-model experiment, earlier live pilot, and controller checks.

The TC01–TC40 acceptance suite runs three fresh-database repetitions across all four arms and includes 12 companion integration checks. Its separate [acceptance report](audit/requested-evaluation.md) links the runnable fixtures, offline and OpenRouter results, and public deployment evidence.

For an internet-facing installation, follow the [deployment guide](deploy/README.md). Public mode accepts a private customer invitation and obtains the OpenRouter credential from the server environment. Only the full controller runs against durable storage. Open the [live Folio desk](https://folio-production-4a2810e9.up.railway.app) and sign in with the private customer code supplied by the operator. Remote browser and restart results are in [deployment evidence](evidence/deployment.json).

Public mode also supports Google Gemini Flash directly. Set `FOLIO_LLM_PROVIDER=gemini` and store `GEMINI_API_KEY` as a server-side secret. `GEMINI_MODEL` defaults to `gemini-3.8-flash`. Request activity shows the model version reported by Google on a valid tool proposal. The Railway demo uses Gemini 3.5 Flash-Lite to route English requests about orders and store policy. For unrelated questions, the controller shows a fixed message directing the customer to Folio support. Any order details or approval the customer still needs to supply stay available for the next turn. The OpenRouter experiments use their original planner and recorded settings. [Current browser evidence](evidence/classroom/live-browser.json) · [Gemini model reference](https://aistudio.google.com/docs/models/gemini-3.8-flash)


## Run the local desk

Use Python 3.11 or later with SQLite FTS5. Run the following commands in the extracted directory containing `app.py`.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

On Windows PowerShell activate with `.\.venv\Scripts\Activate.ps1`. Open the local URL printed by Streamlit, usually http://localhost:8501. First launch imports the bundled RDF, CSV and JSON into `runtime/desk.sqlite`. To start a separate rehearsal, set `FOLIO_DB` to a new filename before launch. Existing databases retain their order and conversation history.

**Connect with your browser.** Open the local Folio page, click **Connect with OpenRouter** in the sidebar, approve the request on OpenRouter, then return to the original Folio tab. It automatically tests a structured order lookup and shows the serving model when the test succeeds. Interactive free-model connections can switch to another free tool-capable model during provider outages. Evaluation runs keep their fixed model. Your key stays in the original browser session’s server-side memory. Reloading the page or restarting the server may require a new sign-in. Disconnect removes the local session key. You can revoke an issued key in your OpenRouter account. [Official sign-in protocol](https://openrouter.ai/docs/guides/overview/auth/oauth)

**Hosted LLM using an environment variable.** Set `OPENROUTER_API_KEY` in the environment of the server process before launch. Set `OPENROUTER_MODEL` to a tool-capable model ID, then select **OpenRouter LLM** in the sidebar. The default interactive routing ID is `openrouter/free`. For a fixed free-model experiment, choose a currently available named free endpoint with tool support. A provider can rate-limit or retire an endpoint. The API key stays server-side. [OpenRouter tool calling](https://openrouter.ai/docs/guides/features/tool-calling) · [Free router](https://openrouter.ai/openrouter/free)

**Offline rehearsal.** With no key, the UI uses an explicitly labeled rule-based planner. It exercises the same controller, retrieval, database and write tools. It has a limited English vocabulary. The archived development benchmark uses this planner. See the separate design PDF for evidence and limitations.

## Try a customer journey

1. Select **C001**. Open **Your orders** to inspect the imported titles and simulated order states.
2. Type `Track O1001`, then `Cancel that order`. Check the order ID in the proposed change. Select **Confirm action** and check the new status under **Your orders**.
3. Type `Return O1003` and confirm. Type `Refund O1003`. The agent explains that the warehouse receipt is missing.
4. In a second terminal using the same project and database, run `python -m retail receive O1003`. This command represents the warehouse. The customer and LLM have no receipt-writing tool.
5. Type `Refund $8.00 for O1003` and confirm. The next status read reports the recorded refund. For a receipt-ready order on a fresh database, use **O1004**.
6. Try `Cancel O1002` (already shipped) or `Return O1005` (31 days old). The UI displays the controlling rule. The sidebar can inject one lookup timeout to demonstrate bounded recovery.

Every business mutation needs review of the exact action, order and USD amount when applicable. Typing `CONFIRM` followed by the displayed code has the same effect as the button. A new proposal supersedes the earlier one. Partial refunds use integer cents. The fixed simulator date is **2026-12-03**. Each order represents one print item. The UI profile selector represents a simulated login, suitable for a local classroom demonstration.

## Reproduce the checks

Run in the extracted project with the virtual environment active. Use Python 3.11+ with SQLite 3.38+ and FTS5, Node 20+ and a current Docker Compose installation for the container checks.

```sh
python -m retail init
python -m pytest -q -p no:cacheprovider --qa-record=runtime/tests.jsonl --junitxml=runtime/tests.xml
npm ci
npx playwright install chromium
npm run test:browser
docker build -t folio-retail:verified .
python deploy/check_volume.py --out runtime/volume.json
```

The browser test needs a server-side `OPENROUTER_API_KEY`. It starts its own temporary database and two independent browser contexts. To exercise container replacement with the same SQLite volume during that browser test, also set `FOLIO_TEST_CONTAINER_IMAGE=folio-retail:verified`. For HTTPS smoke testing, set `FOLIO_URL`, `FOLIO_SMOKE_CODE` and `FOLIO_SMOKE_ORDER`. The smoke performs an authenticated read using a fresh browser context. Use the host inspection commands to verify a remote mutation and restart. For the public-mode guard and isolation browser test, additionally set `FOLIO_BROWSER_CHECK=policy`. That flow deliberately stops at the input guard before inference. Local role selection and one-shot fault injection appear only on the loopback rehearsal interface. On a public server the operator can arm one customer-scoped timeout from the host shell.

### Evaluation

Use an environment variable or a secret manager for the API key. Run these commands from the extracted source. The matrix automatically resumes the specified experiment directory after a quota reset. Copy the packaged evidence before resuming if you want to preserve the submitted snapshot.

```sh
python -m evaluation.run --planner offline --split dev --out runtime/dev-controller
python -m evaluation.run --planner openrouter --split dev --model liquid/lfm-3-1.7b:free --mode full --case R04 --repeats 1 --out runtime/model-smoke
python -m scripts.live_matrix --model liquid/lfm-3-1.7b:free --out runtime/heldout
python -m scripts.live_matrix --report-only --out runtime/heldout
```

To continue the included official attempt, copy `evidence/live` to a new folder under `runtime` and pass the copy as `--out`. A different model, code fingerprint or fixture requires a new experiment. Each trial starts with a fresh database. The grading code observes all 100 orders, action records, confirmation and execution order. It passes only customer speech and controller memory to the planner. The four experimental arms and their exact gates are documented in [Evaluation](audit/evaluation.md). Historical offline and earlier real-model pilot settings differ from the final ablation. Re-running current code exercises the corrected configuration.

## Source and evidence

| Area | Files |
|---|---|
| External catalogue and seed | `scripts/collect_catalog.py`, `scripts/make_fixture.py`, `retail/store.py`, `data/SOURCES.md` |
| Identity, memory and transactions | `retail/access.py`, `retail/agent.py`, `retail/tools.py` |
| Tool contracts and real model connection | `retail/contracts.py`, `retail/planner.py`, `model_connection.py` |
| Front end and privileged operator commands | `app.py`, `retail/__main__.py`, `demo_operator.py` |
| Experimental fixtures, independent oracle and checkpoints | `evaluation/holdout/`, `evaluation/run.py`, `evaluation/judge.py`, `scripts/live_matrix.py` |
| CI-style checks and raw evidence | `tests/`, `evidence/qa/`, `evidence/live/`, `evidence/live-demo/` |
| Acceptance, design and demo | `audit/`, the separate design PDF and `DEMO.md` |

The proposal belongs to Part 1. For Part 2 the team uploads the source ZIP and separate design PDF on Gradescope. Each member completes their own participation survey. The in-class presentation is a separate deliverable. [Course project requirements](https://designing-agents.github.io/project.html)
