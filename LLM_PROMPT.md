# Work with me in Model Lab

Open this folder in VS Code. No provider SDK, hosted agent, broker, or JavaScript build is required.
From a terminal, run `python priceranger_lab.py serve --demo --open` for the **offline synthetic tour**.
The demo actually runs the three included models and the local grader. It does not read your token, call
an API, or incorporate your real ledger. Stop it with Ctrl+C before starting the member workspace.
Keep `lab_ui.html` and `pricerangerai-wordmark.png` beside the Lab script: both views use the
bundled website wordmark without contacting an image or font service.

## Start every session with the brief

Run `python priceranger_lab.py brief` first (or paste the dashboard's **Copy AI brief**). It lists what was
already tried, how each idea failed, what is running and how high the bar is. Then:

- Do not repeat a failed idea unless you can say what is different this time.
- Record the hypothesis with `note` before you test it: the next session reads those notes.
- Give each new model a name a person would use: a short `eval --note`, or
  `name my_model "Plain name" --about "One plain sentence on what it does"`. No paths, dates or codes in it.
- Before a forward test, agree a finish line with me and set it with `goal set --track TRACK --days N --yes`.
  Never set, change or work around one without asking. It locks with the first forecast sealed after it.
- Use `compare REPLAY_A REPLAY_B` to compare two versions. It scores only the hours both forecast.
- **Never call a replay an edge.** A `PASS` only means the model is worth a forward test. Say how many days it won
  (`daily` in the `eval` output) beside the score. Use the word "edge" only when `edge.earned` is true in `proof`.
- `review --run REPLAY_ID` writes a prompt for a *different* AI. Do not answer it yourself for a model you built.
- Suggest `backup` after meaningful work. Never upload a backup anywhere: it is not encrypted.

## Paste into your coding assistant

> Help me build a Python model for PriceRanger's 90% price range. Read this file first. Use only a
> model I have reviewed, a permitted asset, and a development window I approve. Don't print any
> credentials, feed raw receipts to a hosted LLM, open the holdout, or trade. Record your hypothesis
> with the Lab `note` command. Run the reference model, implement one change in my local model,
> and write or update its notes file (`my_model.md`: "## Plain English", then "## The math"), then
> grade it on **the identical targets**. Show me the interval scores, coverage, miss direction,
> and where the idea failed as well as where it helped. If the model returns a `trade`, also show its
> net return after costs, its winners and the market's move over the same windows. Distinguish
> development replay from live forward results, and report how many attempts the workspace holds
> (`python priceranger_lab.py proof`). If I approve the model, issue one new forward forecast. Don't
> start a watcher or change the experiment after seeing its forward results without asking me.

Two contract details catch most first models:

- The payload ends **before** the anchor bar, so the anchor's own receipt is absent. Take the band from
  the `live_band_lo`/`live_band_hi` arguments; looking for it in `rows` is the usual reason a model
  quietly returns the published band.
- If the model cannot answer (not enough history, an asset it does not cover), label it:
  `"backend": "fallback_short_history"` or `"fallback": true`. Those count as fallbacks, and a high
  count means the run measured little. Deliberately returning the published band is different: it is
  a legitimate design (keep the band, decide the trade), it is reported as `SAME AS BAND`, and a run
  where every row is one says so instead of leaving a 0.00% tie to be read as a result.

## Member workflow

0. **Prefer Docker?** Every command below also runs as `docker compose run --rm lab <command>` (and the
   dashboard as `docker compose up lab`) with the research stack preinstalled; the token goes in `.env`.
   See README.md, "Run the Lab in Docker".
1. Use Python 3.10+ and set your member token **in the CLI environment**, not in a model, prompt,
   task, command line, or browser. `PRICERANGER_TOKEN`, `PRICERANGER_API_TOKEN`, and
   `PRICERANGER_MCP_TOKEN` are supported by the timer. `connect` really reads the REST asset
   index and MCP `list_assets`; the UI reports the time of this check, not an always-on entitlement.
2. Run `python priceranger_lab.py serve` (or **Tasks: Run Task → Model Lab: member workspace**).
   Open the printed **private loopback URL** in a browser or VS Code's **Simple Browser: Show**.
   In Remote SSH, forward that port **privately** to localhost. The server needs no member token.
   Anyone with its private URL can manage the local workspace unless started with `serve --read-only`.
   Restart it to invalidate the URL.
3. In a second terminal in the same folder run the commands below. Replace `YYYY-MM-DD` with
   your **exclusive UTC development cutoff**. Preserve your organization's holdout. Use only data
   licensed for the intended evaluation or training. The supplied quantile example fits on
   synthetic returns, not on the member's market data.

   ```sh
   python priceranger_lab.py connect
   python priceranger_lab.py note "Hypothesis: recent volatility alone misses regime changes."
   python priceranger_lab.py eval --model lab_volatility.py --assets BTC,ETH --horizon 4 --end YYYY-MM-DD --points 96 --note "01: Recent volatility"
   python priceranger_lab.py eval --model lab_quantile.py --assets BTC,ETH --horizon 4 --end YYYY-MM-DD --points 96 --note "02: Regime quantiles"
   python priceranger_lab.py forward --model lab_quantile.py --assets BTC,ETH --horizon 4
   ```

4. `forward` checks accepted receipts for settlements and uses MCP `get_range_forecast` by default.
   For stocks, `--horizon 24` forecasts from one 4pm New York close to the next: daily bars, the day that just closed included,
   and `forward` must run between 4:25pm and 6pm New York.
   For a library benchmark, use `--band pulse_qr --horizon 1` on both `eval` and `forward`;
   the Lab loads its sealed row from REST. To inspect it via MCP, check `list_assets(full=true)`
   and pass `band="pulse_qr"` to `get_range_forecast` with an offered asset. Check `available`
   and `fallback`; never infer other ladder rungs. The SHA-256 timer issues once before its deadline.
   No available band or a missed
   cutoff means **no new seal**. Repeat later to settle, even if the market is closed, or add
   `--watch --interval-minutes 15` to keep running locally. Stop with Ctrl+C. A checksum is a
   local integrity check, **not an independent timestamp or a hosted submission**.
   `forward --timestamp` adds an independent one; it is the user's choice, because it contacts an outside authority.
   `forward --public-record` also posts each hash to a public log. Entries are permanent, so never turn it on unasked.
   To settle a previous revision without executing the model or issuing more forecasts, run
   `python priceranger_lab.py settle --track MODEL_ID --assets BTC,ETH --horizon 4`. Use the model
   ID printed by `forward`, without the `_h4` directory suffix. `python priceranger_lab.py proof`
   prints every track's forward proof, its trades and the attempt count as one line of JSON.

## Paper and live accounts: building a bot and reporting what it did

When the member asks for a bot (Alpaca by default, or any venue they name):

- Say this first, plainly: the bot and every order it places are the member's own, on their own accounts and at
  their own risk. PriceRanger is not involved in their trading or investments, nothing here is financial advice,
  and they should start on a paper account (README.md, "Your Bot, Your Responsibility").
- Trade only sealed orders. Read the newest issue in `forward_ledger/<track>/issues/<ASSET>/`, act on its `trade`
  (`side`, `entry` limit or market, `take_profit`, `stop`) and keep that file's `sha256` as the order's seal.
- On Alpaca, set `client_order_id` to `pr-<seal>-entry` (closing orders `pr-<seal>-exit-<tag>`), prefer a bracket
  order for the take-profit and stop, and let `python priceranger_lab.py alpaca --bot NAME` read the results.
  Default to the paper account. Live trading needs the member's explicit, per-run choice.
- On any other venue, append `priceranger.execution.v1` events to `executions/<bot>/inbox.jsonl`
  (`execution_v1.schema.json`): the `order` first (with its `seal`), then each `fill` (`qty`, `price`, and `fee`
  in the quote currency), `cancel` or `reject`. Use the venue's ids for `order_id`, a unique `event_id` per event
  and UTC timestamps. `exec ingest` (or a running `forward --watch`) folds them into the hash-chained ledger.
- Read keys from the environment only. Never put a key, secret or token in a report, a model file, a prompt or a
  commit; the Lab refuses report fields that look like credentials.
- Judge the bot with `exec report` or the dashboard: fill agreement and shortfall against the clock, entry
  slippage and fees. An account's profit alone does not prove a model, and unsealed trades are not model evidence.
- Report confirmed, pending and estimated costs separately. Only confirmed closes enter net results or
  measured costs. For delayed Alpaca fees, use `alpaca --bot NAME --fees-only --days N` to refresh
  activities without rewriting fills. Never infer a skipped opportunity from a missing order.

## Model notes: plain English and the math

Every model `name.py` ships a `name.md` beside it with two sections, in this order:

- **`## Plain English`**: what the model does, why it might beat the published band, and where it
  should fail, written for someone with no formulas. Name the market situations, not the code.
- **`## The math`**: the same model as mathematics. Define the inputs and their timing (what is known
  at the anchor), the target, the estimator and its loss, any calibration step, the forecast
  formula, and the assumptions a reader should test. Use `$inline$` and `$$display$$` LaTeX.

`lab_volatility.md`, `lab_quantile.md` and `lab_trend_trade.md` are worked examples. `eval` and
`forward` copy the notes
into `lab_runs/notes/<model>-<entry-hash>.md`, so the explanation stays pinned to the exact code
behind each result, and the Lab shows it beside the evidence in a scrolling panel with a tab per
section. Check a notes file before grading with `python priceranger_lab.py notes --model name.py`
(non-zero exit when a section is missing). When you change the model, update its notes in the same
step: notes that describe a different version are flagged as such in the Lab.

## Model and file contract

Use the same synchronous entry point as the starter timer:

```python
def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    # Replace the baseline with your candidate. Only use information available at issuance.
    return {"lo": live_band_lo, "hi": live_band_hi, "backend": "my_baseline"}
```

Return positive finite bounds with `lo < live_anchor < hi`. Model scripts are ordinary **trusted
local Python**, not sandboxed plugins. Do not fetch future data, read another model's outcomes, or
send your code, token, or prices anywhere. Use an isolated environment for unfamiliar code.

For a new model, declare its badge with a module-level `MODEL_FAMILY`, e.g.
`MODEL_FAMILY = "neural"`. Choose `tree`, `neural`, `quantum` (simulation), `quantum_hybrid`,
`ml`, `statistical`, `rules`, `ensemble` or `custom`. Do not edit a sealed model just to label it.

`receipts_payload['bars']` holds `[bar_utc, close]` pairs; `receipts_payload['ohlcv']` holds the same
bars as `[bar_utc, open, high, low, close, volume]` (see `ohlcv_columns`). Both stop strictly before
the anchor bar. Older receipt files may lack `ohlcv`: fall back to `bars`.

For circuit-based forecasts, copy `lab_qiskit.py` (direct width) or `lab_qiskit_hybrid.py`
(swap-test blend) and the matching `.md`. The Lab image includes Qiskit. Use exact local
statevectors, not remote jobs. Keep the model logic in the hashed entry file, report the
backend and compare against `lab_volatility.py` on identical targets. Try `serve --demo --qiskit`
offline. Use the same `eval` and, only after approval, `forward` commands as any other model.

A model may also return a trading rule beside its band, which the Lab seals and settles:

```python
    return {"lo": lo, "hi": hi,
            "trade": {"side": "long",          # "long", "short" or "flat"
                      "entry": None,           # a limit price, or None for market
                      "take_profit": tp,       # optional, above the entry for a long
                      "stop": sl}}             # optional, below the entry for a long
```

- **Timing:** an order trades from the **first hourly bar that opens after its seal** (in replay:
  after the anchor bar closes, which is the same bar) and is held for at most `horizon_hours` bars.
  Prices that moved in that first hour are not yours. `receipts_payload['decided_at_utc']` is that
  moment: the order trades the first `horizon_hours` bars that open after it. For a 1H forecast that is
  the bar *after* the target bar, so key any time-of-day or session rule off these bars, not the target.
- **Settlement:** market orders fill at that bar's open; a limit fills when a bar trades through it
  (at the open if it opens beyond). The first bar reaching the stop or take-profit exits there; a
  bar reaching both counts the stop; a bar opening beyond a level exits at its open; no
  take-profit in a bar where a limit filled after the open. Otherwise exit at the last bar's close.
  A fill holding any of the same hourly bars as an earlier-decided fill on that asset is not graded.
- **Rolling exit (optional):** `"roll_until": "YYYY-MM-DD HH:00:00"` (UTC) holds a fill until then, its take-profit
  moving to the one in each later seal. `{"side": "flat", "take_profit": tp}` moves it without a new order.
- **Cost:** `net_bps = 10^4 × side × (exit/entry − 1) − 2 × fee_bps`. The cost per side is sealed
  with the order: `--fee-bps`, else 25 for crypto and 2 for stocks and metals. `eval --costs-from BOT`
  replays an asset at what that bot's account really paid a side once it has 10 sealed round trips there,
  never below that default. Unfilled and `flat` orders return 0.
- `lab_trend_trade.py` is the worked example. Its notes must say what the trade assumes too.

- **Replay:** for each traded test target the Lab calls the model with only earlier settled
  receipt rows and bars **strictly before the anchor bar's start**, plus the price and band actually
  published at that anchor. The current row's settled close is never a model input. Forward runners
  pass exactly the same view, so a model written for `eval` behaves the same live; each seal records
  the harness-measured `inputs` beside the model's own `train_rows`. The first
  14 calendar days are warm-up; 4H targets are non-overlapping **per asset**. `--points` limits
  the last eligible targets per asset (use a small number first for models that refit on every call).
- **Band library:** the published band is the baseline and the default. `--band ID` (on `eval` and
  `forward`) builds against a band PriceRanger hosts beside it instead: `live_band_lo`/`live_band_hi` and
  the receipts' `band90_lo`/`band90_hi` are then that band, the baseline is in `baseline90_lo`/
  `baseline90_hi`, and `receipts_payload['band']` names it. Write the model so it reads the band it is
  given; never assume which one it is.
- **Score:** lower 90% Winkler interval score (% of the published anchor) is better.
  `vs_band_pct = 100 × (1 − sum(candidate scores) / sum(published scores))`. Coverage is the
  fraction of closes inside the interval. A historical PASS requires *both* positive skill and
  88–92% coverage. EWMA is paired only where available. UTC buckets and published half-width
  buckets are diagnostics, not independent trials. Neither skill nor coverage is a trading return.
- **Local records:** `lab_runs/history.jsonl` receives one JSON object per completed attempt,
  including the model entry-file SHA-256, cutoff, source, note, scores, per-asset time series,
  breaches and diagnostics (`eval` prints the scores only). `lab_runs/events.jsonl` records CLI
  milestones and optional `note` events. Any editor can drive this contract. The Lab doesn't
  inspect or transmit IDE chats.
- **Workspace management:** `manage list` shows replay and track IDs. Preview `manage archive`,
  `manage restore` or `manage delete` with `--run ID` or `--track ID`. Only add `--yes` after
  explicit approval. Delete permanently hides an entry but never erases evidence or lowers the
  proof threshold. Archiving the last active replay pauses new seals on that exact version, band
  and horizon across assets. Do not change the lifecycle file directly or bypass a retired track.
- **Forward evidence:** the Lab pools a track's settled grades by UTC day and reports days better
  than the published band and a day-level t statistic; for trades, days with a positive mean net
  return and the same t. Every `eval` run counts as an attempt, as does a forward track of a model
  never evaluated, and the bar is the one-sided Student t value for a chance of `0.05/attempts` with
  `days − 1` degrees of freedom, over 10 or more days (for 41 attempts: 4.16 at 10 days, 3.34 at 28).
  Verdicts: `collecting`, `negative`, `unproven`, `below_bar`, `early`, `proven`. Attempts in another folder or your head are not counted: report them.
- **Edge badge:** each track in `proof` has `edge: {kind, earned, checks}`. `forecast` needs 10+ sealed days, a `t`
  past the bar and 88–92% coverage. `trading` (in `strategy`) needs 10+ days with fills, a `t` past the bar, a profit
  per trade after costs, and more than the market's own move explains. A missed or expired finish line blocks either.
  Only finished UTC days count. It can be lost again: `freshness.state` is `holding`, `fading` (behind over 14 finished
  days) or `gone` (behind over 28). Give it, with its date (`last_day`), whenever you call something an edge. A forecast edge is not a profit, and a trading edge uses simulated fills.
- **Forward:** `forward_ledger/<model>-<entry-hash>[_h4]/{issues,settlements,trades}/<ASSET>/`
  is the original timer format. A changed entry file gets a new track. Changes to **imports,
  weights or environment** aren't in that entry hash: version your whole model separately.
  `serve --ledger-dir PATH` also watches pre-existing starter-timer ledgers. Their unversioned
  tracks are separate from Lab replays. Restart older watchers with updated code to honor pauses.
  Each settlement and trade must pass its own checksum and link to a verified issue. 4H score
  totals exclude overlapping targets; trade totals exclude overlapping fills. Keep the runner going to build a prospective record.
- **Limit-order planner:** **Planner** in the Lab sets a profit target,
  passive limit entry offset, stop-out rule, round-trip fee, and max drawdown budget directly
  against the active model's 90% range and replay receipts. It computes breakeven win rate,
  5-stop survival position sizing, and explicit cancel/replace rules for resting exchange limit
  orders (chase-cancel, expiry-cancel, stop-out/cancel-TP, and new-seal reprice). The planner
  replays closes, so its fills are close-to-close proxies for decision support only—never trading
  advice or automated order routing. To prove a rule, return it as a `trade` (above).
- Use the same `--runs-dir PATH` / `--ledger-dir PATH` in the CLI and server when overriding
  defaults. These files contain private forecasts and licensed prices. Never commit or publish
  them. Stop the browser and CLI before removing your local data.
