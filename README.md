<img width="1944" height="432" alt="cd6a8608-3ff6-40ed-a55c-28cc55b37bf3" src="https://github.com/user-attachments/assets/1fcc8976-219b-47f0-8d53-c28d76a65761" />

#

> [!WARNING]
> **Access is invite-only for now.** The Open R&D period has ended. The code in this repository
> stays public and current, but personal tokens for the PriceRanger MCP server and REST API are
> issued by invitation only while we move to a paid subscription with a trial. We will update this
> README when subscriptions open.

# PriceRanger MCP Examples

Python clients for the read-only [PriceRanger MCP](https://priceranger.ai/mcp).
Access requires an invited account for now (see the note above). These examples read published
ranges, forecast results, coverage, uncertainty, and warnings. They do not place
trades, manage accounts, or expose our private trading desk.

## Model Lab: build a range model in your editor

Run `python priceranger_lab.py serve --demo --open` for a **synthetic, offline** walkthrough (Python
3.10+, no pip or npm install). Switch to `python priceranger_lab.py serve` for your private
workspace. The dashboard follows CLI events from any coding assistant: compare historical
attempts on identical receipts, inspect misses, plan buy/sell ROI goals with stop-out survival
math and exchange limit-order cancel rules, and watch **separately graded** local forward seals.
Members use one token for REST and MCP; no token goes to the browser. See the [agent prompt,
commands and file contract](LLM_PROMPT.md). In VS Code, open this folder and use **Tasks: Run Task → Model Lab**.

## Start Here: One Research Brief

No LLM, provider API key, or broker account is needed.

```bash
python -m pip install "fastmcp>=3,<4"
```

Generate a personal token in [Settings](https://priceranger.ai/settings#mcp-token).
Keep it in your environment or secret manager, not in the script or source control.

### Linux, macOS, or WSL

```bash
export PRICERANGER_MCP_TOKEN='your_personal_token'
python priceranger_mcp_quickstart.py
```

### PowerShell

```powershell
$env:PRICERANGER_MCP_TOKEN = 'your_personal_token'
python priceranger_mcp_quickstart.py
```

### Windows Command Prompt

```bat
set PRICERANGER_MCP_TOKEN=your_personal_token
python priceranger_mcp_quickstart.py
```

The script confirms the public analytics profile, calls `list_assets`, selects
from `allowed_to_you`, and prints a compact `get_agent_brief` response. It uses
the same workflow as the MCP and Settings Python reference. It does not assume
that BTC, or any other particular symbol, belongs to your token's scope.

Use `https://priceranger.ai/mcp` without a trailing slash. A personal token needs
only an Authorization bearer header. Never send broker keys to this endpoint.
The examples accept `PRICERANGER_TOKEN` as a legacy alias; when both are set,
`PRICERANGER_MCP_TOKEN` wins. Rotate expired or lost tokens in Settings.

## Files in This Repository

| File | Purpose | LLM required? |
|---|---|---|
| `priceranger_mcp_quickstart.py` | Read one permitted research brief | No |
| `priceranger_mcp_tool_eval.py` | Check the public catalog and evidence contracts | No |
| `priceranger_mcp_eval.py` | Ask an LLM to assess current evidence and integration limits | Yes |
| `test_examples.py` | Synthetic regression tests; no network or provider calls | No |

For the advanced examples and tests:

```bash
python -m pip install -r requirements.txt
```

The full install includes both optional LLM providers. Only the selected
provider is imported when building the grader. The LangGraph prebuilt agent is
pinned to its supported 1.2 line; its deprecation warning is not a service result.

## Starter Models & Sealed Forward Timer (Site Downloads)

The Lab includes the same standalone forward timer used by the starter kit. The starter
models, forward timer, and independent band grader are also available directly at
[priceranger.ai/get-started](https://priceranger.ai/get-started) and
`https://priceranger.ai/downloads/` (same personal token):

```bash
export PRICERANGER_TOKEN='your_personal_token'
python -m pip install numpy xgboost

# Download the standalone starter scripts from priceranger.ai
curl -sLO https://priceranger.ai/downloads/starter_tree_model.py
curl -sLO https://priceranger.ai/downloads/starter_neural_model.py
curl -sLO https://priceranger.ai/downloads/starter_forward_timer.py

# 1. Walk-forward boosted tree (XGBoost, or --backend sklearn)
python starter_tree_model.py --assets BTC,ETH,SOL

# 2. Walk-forward pure-NumPy neural network (no PyTorch or GPU required)
python starter_neural_model.py --assets BTC,ETH,SOL

# 3. Start the sealed hourly forward timer (seals >= 60s before bar close)
python starter_forward_timer.py --model tree --assets BTC,ETH,SOL --watch
```

Any custom or LLM-written Python script that defines
`predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc)`
can be passed via `--model ./my_model.py`. See
[priceranger.ai/get-started](https://priceranger.ai/get-started) for the full
interactive walkthrough and copy-paste LLM starter prompt.

## Deterministic Tool Sweep

<img width="1604" height="3164" alt="tool-sweep-dark" src="https://github.com/user-attachments/assets/783e86d3-9207-4df7-91c4-1717d12643c0" />

```bash
python priceranger_mcp_tool_eval.py
python priceranger_mcp_tool_eval.py --asset ETH
python priceranger_mcp_tool_eval.py --json
```

The sweep expects the 13 public analytics tools. It reports undocumented tools,
missing tools, and private/write-capable names as failures and never invokes
unknown tools. It requires the public analytics profile and resolves asset scope
through `list_assets.allowed_to_you`. An empty scope or an out-of-scope override
stops the run instead of guessing BTC.

Evidence checks validate presence, types, finite values, and explicit states.
Present-but-null evidence is not a pass. Legitimate immature or unavailable
results are labeled rather than converted into numerical claims. Touch probes
use a valid published forecast center; if no center exists, that probe is skipped
with a reason instead of inventing a price.

| Status | Meaning |
|---|---|
| `OK` | The checked evidence contract is usable, not proof of profitable trading |
| `COLLECTING` | Explicitly immature evidence; not a measured win or loss |
| `STALE` | Structurally valid historical evidence, not a current forecast |
| `UNAVAILABLE` | The endpoint explicitly reports no available data |
| `SKIPPED` | A required input is unavailable; no guessed probe was sent |
| `THIN` | Missing, null, malformed, or unsupported evidence |
| `FAIL` | The tool call failed |
| `UNDOCUMENTED` | An unexpected tool appeared in the catalog and was not called |

`FAIL`, `THIN`, catalog drift, or leaked private/write tools produce a nonzero
exit. A zero exit means contract checks passed; review all other states before
using the data. This is a client-side diagnostic, not independent certification.

```bash
python priceranger_mcp_tool_eval.py --catalog
python priceranger_mcp_tool_eval.py --composition
```

Those two documentation commands need no token. The catalog text is generated
from the sweep's plan, so it stays aligned with the checks it actually performs.

## Grade the 90% Band Yourself (Site Download)

`priceranger_band_check.py` (hosted at `https://priceranger.ai/downloads/priceranger_band_check.py`)
downloads 90 days of hourly receipts for the 90% product band on every published
asset: the price each band was published on, the band, the EWMA yardstick
published beside it, the settled close of the bar it forecast, and every traded
bar. It rebuilds EWMA, GARCH(1,1) and a time-of-day EWMA from those closes,
scores all four with the interval (Winkler) score at alpha 0.10, and writes one
PNG (skill per asset and per US stock session) plus a CSV and a JSON. Every
formula is in the file. It needs `matplotlib` and your personal token from
[Settings](https://priceranger.ai/settings#api-token), the same token MCP uses;
no LLM is needed. It needs Python 3.9 or newer and is tested on 3.9, 3.12 and
3.14, PriceRanger's own runtime. The receipts contain licensed prices: evaluate
them, do not redistribute them. The [API page](https://priceranger.ai/developers)
shows the same script's output on our own receipts, refreshed after every band
cycle.

```bash
python -m pip install "matplotlib>=3.5,<4" tzdata                     # tzdata matters on Windows only
export PRICERANGER_API_TOKEN='your_personal_token'
curl -sLO https://priceranger.ai/downloads/priceranger_band_check.py
python priceranger_band_check.py                                      # writes priceranger_band_check.png
python priceranger_band_check.py --save-dir receipts                  # keep the downloads
python priceranger_band_check.py --from-dir receipts --end 2026-11-12 # re-grade offline, up to a date
```

On PowerShell, set the token with `$env:PRICERANGER_API_TOKEN = 'your_personal_token'`.
`PRICERANGER_MCP_TOKEN` works too. Without a token, `--email you@example.com`
signs in with your password (prompted, or `PRICERANGER_PASSWORD`) and any 2FA
code. Credentials are never written to disk.

- Positive skill means the band had the lower mean interval score. ▲ / ▼ mark
  per-asset differences that survive Benjamini–Yekutieli correction at 5%
  within each asset class.
- Every baseline is centred on the published anchor and updated with it, so it
  knows exactly what the band knew.
- The time-of-day profile is pooled across the selected assets of a class and
  built from earlier days only, so grading a subset with `--assets` changes it
  slightly.

## Optional LLM Grader

<img width="2264" height="5317" alt="how-it-works-dark" src="https://github.com/user-attachments/assets/76985a6a-8a06-4754-bf18-6c461a576655" />

```bash
export OPENAI_API_KEY='your_provider_key'
python priceranger_mcp_eval.py
```

Or select Anthropic in your local `config.yaml` and set `ANTHROPIC_API_KEY`:

```yaml
provider: anthropic
anthropic:
  model: claude-sonnet-4-5
  temperature: 0
  api_key_env: ANTHROPIC_API_KEY
```

With no config file, the grader uses its built-in OpenAI defaults. The
`api_key_env` field is an environment-variable name, never a key. Do not commit
your actual tokens, keys, or local config secrets. Provider calls can incur
charges; the deterministic sweep and quick start do not need a provider key.

The grader verifies the catalog before binding tools, checks identity and scope,
and filters the public routing artifact to permitted assets. It asks for current
metrics, timestamps, baselines, and limitations. It does not assume that one
horizon wins, that a result is unique, or that a future paid/model service exists.
The LLM's answer is a judgment, not a contract test or a trading signal.

## Configuration

| Variable | Purpose |
|---|---|
| `PRICERANGER_MCP_TOKEN` | Canonical personal bearer token; required for reads |
| `PRICERANGER_TOKEN` | Legacy fallback when the canonical token is empty |
| `PRICERANGER_MCP_URL` | Endpoint override for all examples; defaults to the public HTTPS URL |
| `PRICERANGER_OPERATOR` | Advanced shared-admin-token identity only; personal tokens do not need it |
| `PRICERANGER_EVAL_CONFIG` | Optional grader configuration file |
| `PRICERANGER_EDGE_UNIVERSE_URL` | Optional public routing artifact URL |
| `PRICERANGER_EDGE_UNIVERSE_PATH` | Optional local routing artifact for the grader |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | Optional grader provider credential |

`env.example` is a secret-free template. No dotenv loader runs automatically.
On POSIX shells, you can copy it to a gitignored `.env` and load it explicitly:

```bash
cp env.example .env
set -a
source .env
set +a
```

On PowerShell or Command Prompt, set process environment variables directly or
use your secret manager. Values containing shell metacharacters need the quoting
rules of that shell. Do not print tokens while troubleshooting.

## Read the Results Honestly

- Check freshness, sample counts, target coverage, baseline comparisons, and warnings together.
- Price-center grades are not buy/sell signals. A positive estimate is not proof of a tradable edge.
- Keep forward evidence, development holdouts, and replay separate.
- Touch/fill estimates are not actual order-book execution.
- Corrected range-edge accounting is stop-first; check execution reconciliation before treating a counterfactual estimate as execution-proven.
- Missing, collecting, stale, and losing results remain part of the record.
- Your software and broker connection are yours. These examples do not expose or operate our private desk.
- Bring-your-own-model hosted uploads remain future R&D; use `starter_forward_timer.py` for local SHA-256-sealed forward grading today.

Bearer authentication and paced requests remain in the advanced clients. Polling
faster does not create fresher research. Respect rate-limit and retry responses.

## Tests

```bash
python -m unittest discover -s . -p 'test_*.py' -v
```

Tests use synthetic responses only. They cover null evidence, invalid types,
asset scope, missing probe prices, stale/collecting/unavailable results,
band-lane research fencing, neutral grader wording, and refusal of
unexpected/private tool catalogs.
