<img width="1944" height="432" alt="PriceRangerAI MCP" src="https://github.com/user-attachments/assets/1fcc8976-219b-47f0-8d53-c28d76a65761" />

[![OpenSSF Scorecard](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.scorecard.dev%2Fprojects%2Fgithub.com%2Fquant-exchange%2FPriceRangerMCP%3Fformat%3Djson&query=%24.score&label=OpenSSF%20Scorecard&suffix=%2F10&color=blue)](https://api.scorecard.dev/projects/github.com/quant-exchange/PriceRangerMCP?format=json)
[![CodeQL](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/codeql.yml)
[![Dependency audit](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/dependency-audit.yml/badge.svg?branch=main)](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/dependency-audit.yml)
[![Tests](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/quant-exchange/PriceRangerMCP/actions/workflows/tests.yml)
[![codecov](https://codecov.io/gh/quant-exchange/PriceRangerMCP/graph/badge.svg)](https://codecov.io/gh/quant-exchange/PriceRangerMCP)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

# PriceRanger Model Lab

**Test a price forecast before you trust it.** Model Lab is a free, open-source Python workbench
for comparing forecasts on the same hours. Find out where a model misses, whether it beats a
simple benchmark and how much fees change a simulated strategy. **The Lab never places orders.**

[Try one mock forecast in your browser](https://priceranger.ai/#try-it) ·
[See the walkthrough](#visual-walkthrough-how-the-model-lab-works) ·
[Build your own model](#1-learn-the-one-function-model-contract) ·
[Request live access](https://priceranger.ai/signup)

## Run the free demo

You need Git and Python 3.10 or newer. No account, token, broker connection or extra Python
packages. Run these commands in a terminal. On Windows, use `py -3` instead of `python3`.

```bash
git clone https://github.com/quant-exchange/PriceRangerMCP.git
cd PriceRangerMCP
python3 priceranger_lab.py serve --demo --open
```

The Lab opens a private page on your computer. If it doesn't open automatically, use the URL
printed in the terminal. Everything in this demo is synthetic, including the account reports.
Press **Ctrl+C** to stop the server and discard the temporary demo.

![Model Lab: what is running and what needs a look, then the models, and the selected replay's score, chart and latest miss](docs/img/model_lab_step1_replay.webp)

*4-hour synthetic example. Regime quantiles caught 55 of 60 closes. The 8.62% improvement
is a lower forecast score, not a trading return.*

**Want to build a model?** Select [**Build a model → Copy prompt**](docs/img/model_lab_recipe.webp). Paste it into your coding
assistant in the Lab folder to compare 12 vs. 24 recent returns on the same synthetic data.
The prompt contains no workspace data. The browser doesn't run Python or send anything to an AI.
The bundled demo stays separate from your editor experiments.

**Prefer a guided tour?** Give [START.md](START.md) to your coding assistant and say,
“Walk me through the offline demo. Explain one miss and show me what changes when fees rise.”
In VS Code you can also use **Tasks: Run Task → Model Lab: synthetic demo**.

## Work with your AI, day after day

The Lab is built for one person, a coding assistant and a private workspace. These run on your computer
and contact nothing.

| What you want | In the dashboard | In the terminal |
|---|---|---|
| **What is running, and what needs me?** | **Running now**, at the top | `today` |
| **Give a new AI chat a memory** | **Copy AI brief** | `brief` |
| **Is my forward test still running?** | Its card in **Running now** | `today` |
| **Decide what counts as a pass** | **Forward test → Set finish line** | `goal set --track TRACK --days 28 --yes` |
| **Ask another AI to break a model** | **Replay → Get a second opinion** | `review --run REPLAY_ID` |
| **Compare two models fairly** | **Replay → Compare with** | `compare REPLAY_A REPLAY_B` |
| **Call a model something readable** | **Replay → Rename** | `name my_model "Plain name" --about "What it does"` |
| **Survive a dead laptop** | A reminder under **Needs a look** | `backup --to /path/on/another/device` |

Put `python priceranger_lab.py` before each terminal command. `manage list` prints the IDs.

![Two models on the same 60 synthetic hours: their ranges, scores, coverage and which one missed](docs/img/model_lab_compare.webp)

*Synthetic example. The better overall score won on only 4 of 10 days, which is why the Lab shows both.*

- **AI brief.** What you tried, how each idea failed, what is running and how high the bar now is.
  Paste it at the start of a chat so your assistant stops suggesting ideas that already failed. You see
  the text before you copy it ([example](docs/img/model_lab_brief.webp)). It includes model names, notes and scores, but no prices, code or token.
  Whatever you paste or attach goes to that AI's provider.
- **Status.** *Running*, *Market closed* and *Stopped* are different things. Forward runners save a heartbeat
  and the reason they ended. Older runners have none, so the Lab judges them by their newest forecasts.
  Stock hours follow New York evenings, weekends and exchange holidays. An unusual closure can look like a stop.
- **Finish lines.** Choose the days and the least improvement before you look. Only forecasts sealed
  afterwards count. The test is judged **once**, on the first days with results, and needs the better score
  (or a profit after costs), 88–92% coverage for a forecast, and a steady day-to-day result. You can correct
  it until the next forecast is sealed. After that, a new idea needs a new model version. Stopping early
  is not a way out: a test that never finishes runs out of time.
- **Backups.** One zip of your replays, seals, bot reports and the `.py` and `.md` files in this folder,
  re-read and checked before the command says it worked. If your models live elsewhere, add
  `--models FOLDER [FOLDER ...]`. It names any replayed model version whose exact file it could not find. **It is not encrypted**, and it does not include
  `.env`. Copy it to another device and keep it private. `restore BACKUP.zip --to NEW_FOLDER` checks every
  file and never overwrites an existing workspace.

## Three things to try

1. **Learn what a good forecast looks like.** Choose **4 hours**, then **Models → Recent volatility**.
   It is under **Did not pass**. Open **Notes** and read **Plain English**, then **The math**.
   A 90% band aims to contain about 9 out of 10
   future **closing prices**. It says nothing about the path between now and the close.
2. **Challenge the model.** Select **Regime quantiles** on the same horizon. Under **Replay**,
   compare its score and how many closes landed inside. Tight ranges score better, and
   misses cost. A replay pass needs a lower score than the benchmark **and** 88–92% coverage.
   Use **Earlier miss** below the chart to see each close that got away, how far outside it landed, and
   whether the band caught it. A replay is not proof that the model will keep winning.
3. **Check a bot assumption.** Open **Planner** and change **Round-trip cost (bps)** from `2` to `10`
   (0.02% to 0.10%). Watch **Must win** rise while the forecast
   stays the same. The planner uses simulated fills. To check actual fees and slippage, compare
   [your bot's own reports with its sealed forecasts](#the-full-feedback-loop-from-model-to-market-and-back).

**Why a narrower forecast can lose:** At a starting price of $100, compare a $98–$102 range with
a $99–$101 range. If the close is $100.50, both cover it and the tighter range scores 2 instead
of 4. At $101.50, the tighter range misses by $0.50 and scores **12** instead of 2. The wider
range still scores 4. These are forecast scores, not returns.

## From mock data to your market

The **local harness stays free**. Use [the model contract](#1-learn-the-one-function-model-contract)
or [the coding-agent guide](LLM_PROMPT.md) to build a candidate. The Lab records forecasts locally
before the outcome is known and grades them later. A local checksum is not an independent timestamp.

**Hosted benchmarks are by invitation.** [Compare the bands](https://priceranger.ai/bands) or
[request live access](https://priceranger.ai/signup). Tell us the market, horizon and question
you want to test. Do not send credentials or account records.

One personal token connects the Lab to:

- **[REST API](https://priceranger.ai/developers):** up to 90 days of 1H and 4H forecasts paired
  with outcomes and hourly price and volume bars for permitted markets.
- **[Read-only MCP](https://priceranger.ai/mcp):** market context and forecasts for your AI assistant.
- **[Band library](#6-build-against-a-better-band-the-band-library):** test against persistence
  or the Pulse-QR 1H beta where available, on separate forward records.

The [MIT license](LICENSE) covers the open-source code and accompanying documentation. It does not
grant hosted access, trademark rights or permission to redistribute market data. See the
[service terms](https://priceranger.ai/terms) and [your responsibilities](#your-bot-your-responsibility).
Your model runs locally. PriceRanger does not operate your bot or give trading advice.

---

# Part 1: PriceRanger Model Lab Harness (Main Workbench)

## Run the Lab in Docker (Everything in One Image)

One image holds everything in this repository (the Lab, its examples, the starter models and the band
grader) and a Python research stack: NumPy, pandas, SciPy,
scikit-learn, XGBoost, PyTorch (CPU), Qiskit, statsmodels, arch, resvg-py and JupyterLab. You need
only Docker. Your token is passed in at run time and never stored in the image; the dashboard is published
on your machine's `127.0.0.1` only.

**From a clone, with docker compose** (recommended: edit models in this folder with your own editor):

```bash
git clone https://github.com/quant-exchange/PriceRangerMCP.git && cd PriceRangerMCP
docker compose build                                   # a few minutes the first time
docker compose run --rm --service-ports lab demo       # offline demo: open the printed URL
docker compose run --rm --service-ports lab demo --qiskit  # alternative: local circuit vs hybrid vs classical

cp env.example .env                                    # paste your member token: PRICERANGER_MCP_TOKEN=...
docker compose run --rm lab connect                    # checks REST and MCP with your token
docker compose up lab                                  # your member dashboard: open the printed URL
docker compose run --rm lab eval --model lab_quantile.py --assets BTC,ETH --horizon 4 --end YYYY-MM-DD --note "Regime quantiles"
docker compose run --rm lab forward --model lab_quantile.py --assets BTC,ETH --horizon 4
docker compose run --rm lab proof                      # every track's forward proof and the attempt count
docker compose run --rm --service-ports lab notebook   # JupyterLab with the same stack, on port 8888
```

The folder is mounted at `/workspace`, so `lab_runs/` and `forward_ledger/` (your private forecasts,
gitignored) are written here. The container runs as user 1000; set `LAB_UID` and `LAB_GID` in `.env` if
your user id differs.

**Requirements and troubleshooting:**

- **Compose 2.24 or newer.** `docker-compose.yml` uses `env_file: {path: .env, required: false}`, which
  Compose 1.x refuses to parse (`Additional property required is not allowed`). Check with
  `docker compose version`. On a host pinned to 1.x (Synology Container Manager, older Docker Engine
  installs) build and run the image directly instead of going through compose.
- **`docker build <git-url>` needs `git` on the *daemon's* PATH, not yours.** Hosts with a minimal
  daemon `PATH` (Synology's sees only `/usr/bin:/bin:/usr/sbin:/sbin`) fail with
  `unable to prepare context: unable to find 'git'.` Clone first and build from the directory:
  `git clone https://github.com/quant-exchange/PriceRangerMCP.git && cd PriceRangerMCP && docker build -t priceranger-lab .`
- **NAS boxes:** the first DSM user is usually uid `1026`, gid `100`, not 1000. Put `LAB_UID=1026` and
  `LAB_GID=100` in `.env` before `docker compose up`, or `lab_runs/` and `forward_ledger/` end up owned
  by a uid that does not exist on the host.
- **Serving the dashboard to another machine:** `serve` accepts `--allow-hosts nas.local,192.168.1.230`
  to widen the `Host` check that otherwise refuses everything but loopback. Names match
  case-insensitively, and an IPv6 address goes in brackets, as a browser sends it (`[fd00::5]`). The
  check is never disabled. Anyone with the private URL can manage this workspace by default. It is new on every start; to
  keep one bookmark working, add `--url-key FILE`, and delete that file whenever you want a new URL.
  Use `serve --read-only` for a viewer and only name hosts on a network you control.
  Publishing the port is the other half. Compose and the README publish `127.0.0.1:8765` only, which
  no other machine can reach, so a container also needs `ports: ["8765:8765"]` in `docker-compose.yml`
  (or `docker run -p 8765:8765 ...`). That listens on all host interfaces, so restrict it with the
  host's firewall if the machine is not on a network you trust.
  The dashboard is plain HTTP: the private per-launch URL, which is the only thing standing between
  another user on that network and your workspace, travels unencrypted. Use a trusted LAN, or put it
  behind a TLS reverse proxy that adds the public host name to `--allow-hosts`.

**Straight from GitHub, no clone** (your work stays in a Docker volume):

```bash
docker build -t priceranger-lab https://github.com/quant-exchange/PriceRangerMCP.git#main
docker run --rm -it -p 127.0.0.1:8765:8765 priceranger-lab demo

export PRICERANGER_TOKEN="paste_your_member_token_here"
docker run --rm -e PRICERANGER_TOKEN -v priceranger-lab:/workspace priceranger-lab connect
docker run --rm -it -e PRICERANGER_TOKEN -v priceranger-lab:/workspace -p 127.0.0.1:8765:8765 priceranger-lab serve
```

**Commands:** `demo`, `serve`, `today`, `brief`, `goal`, `compare`, `review`, `backup`, `restore`, `connect`, `eval`, `forward`, `settle`, `proof`, `manage`, `exec`, `alpaca`, `notes`, `note`, `timer`,
`tree`, `neural`, `band-check`, `quickstart`, `notebook`, `test`, `versions` and `shell`. Run the image with
no command to list them.

**Updates:**

- **Clone:** `git pull`, then `docker compose build`. The research stack is reinstalled only when its
  requirements change.
- **No clone:** run the same `docker build ... .git#main` command again. The next command you run refreshes
  the Lab's own files in your volume and keeps the previous copy of every file that changed in
  `.lab-backup/`. Your own models and data are never touched.

---

## Learn Why It Works: Every Model Explains Itself

![A model's notes in the Lab: plain English on the left, the same model as mathematics on the right](docs/img/model_lab_notes_explained.webp)

Model Lab is a classroom as much as a test bench. Every model ships a notes file with two sections:
**Plain English** (what it does, why it might work, and where it should fail) and **The math** (the
inputs and their timing, the estimator, the formula, and the assumptions to test). The Lab pins the
notes to the exact model version behind the evidence and shows them beside it, with the formulas drawn
as readable math and the raw source one tab away.

They are written for two readers:

- **A person learning** how a forecasting model really works, from the intuition to the formula, next
  to the evidence of whether it held.
- **The next coding LLM** that has to improve the model, which reads exactly what the last version
  assumed instead of guessing.

Worked examples: [`lab_volatility.md`](lab_volatility.md) (a 24-hour volatility range and how it is
graded), [`lab_quantile.md`](lab_quantile.md) (regime quantiles) and [`lab_trend_trade.md`](lab_trend_trade.md)
(a high-low range plus a trade).

---

## Visual Walkthrough: How the Model Lab Works

### Step 1: Iterate with Your LLM & Beat the 90% Band

[Open the 4-hour replay screenshot](docs/img/model_lab_step1_replay.webp) · Synthetic prices (`SIM`)

**What you're looking at (in plain English):**
- **The Bar to Beat (amber band):** PriceRanger's published **90% persistence band**: how far price
  normally moves over the next 1H or 4H based on current volatility. If your model can't beat this
  simple benchmark, it has no forecasting edge.
- **Your Candidate Model (blue band):** Every time you or your LLM edits a Python model and runs
  `eval`, Model Lab adds a replay under **Models**, grouped by where the model stands: in a forward
  test, passed, did not pass, or a trading rule. Search by name, model type, version or band. Select one to
  see it. **Full scores and version** holds the raw scores, the file's SHA-256 hash and the note you saved.
- **Names:** A short `--note` becomes the replay's title. Without one, or with a long one, the Lab uses the file
  name as words (`my_model` shows as “My model”) and puts the note underneath. **Rename** changes it for every
  version of that file. Names live in `lab_runs/names.json`, apart from the evidence, so a better name never
  rewrites a record. If a model went into a forward test as another file, say so with
  `name my_model "Plain name" --forward TRACK`, and its replay links to that test.
- **Model badges:** The illustration identifies the kind of model, not the band it is trying to beat.
  Select a replay to learn how that kind works. Without a label the Lab guesses from the file name and says
  so, or shows no badge.
  In a new model, set `MODEL_FAMILY = "tree"` at module level to declare the family explicitly.
  Choices: `tree`, `neural`, `quantum` (simulation), `quantum_hybrid`, `ml`, `statistical`,
  `rules`, `ensemble`, `custom`. Like any edit to a model file, this starts a new model hash.
- **Two rules to pass a replay** ([a pass is not an edge](#pass-is-not-an-edge)):
  1. **A better score than the band** (a lower Winkler 90% interval score): rewards tight bands, heavily penalizes
     misses (crimson dots on the chart).
  2. **88–92% of closes inside:** a narrow band that misses 20% of the time does not pass,
     which prevents fake "wins."

#### PASS is not an edge

A replay can only say a model fit the past. Nobody knows whether it has an edge until its forecasts are sealed
before the outcome and then graded. The Lab keeps the two apart:

| You see | What it means |
|---|---|
| **Passed the replay. Edge unknown.** | It beat the benchmark on past data. Worth a forward test, nothing more. |
| **Better on 14 of 30 days. That could easily be luck.** | A few good days made the score. Shown beside every replay. Days a model kept the band count as ties, not losses. |
| **NO EDGE YET** | A forward test is running. The checklist shows what is still missing. |
| **FORECAST EDGE** | Sealed forecasts beat the benchmark for 10+ days, too steadily for luck given every attempt you made, with 88–92% of closes inside. Better ranges, not a profit. |
| **TRADING EDGE** | Sealed orders made money after costs for 10+ days, too steadily for luck, and by more than the market's own move explains. Fills are simulated. |

Once a lead is proven, the Lab keeps saying whether it is **still there**:

| You see | What it means |
|---|---|
| **HOLDING** | Ahead over the last 14 finished days. |
| **FADING** | Behind over the last 14. Two bad weeks can be luck, so watch it. |
| **GONE** | Behind over the last 28. Stop relying on it. It says so until the model is ahead over 28 days again. |

One bad week is not enough: in simulations, a strong and steady lead would have been called fading by mistake in 47% of
90-day stretches judged on 7 days, but only 6% on 14. A lead that really dies is noticed after about two weeks.

A short test needs a higher bar: after 41 attempts, t ≥ 4.16 at 10 days but 3.34 at 28. A missed finish line blocks the
badge, and a model that fades loses it. Only finished UTC days count, so one rough hour cannot flip a badge. Checking every day still gives luck more chances, so the strongest
evidence is a finish line you set before the test. Demo data can never earn a badge.

---

#### Keep your workspace tidy

Under **Models**, select a replay to **Archive** or **Delete** it, or to **Restore** it in Archived. Each action
asks first and says what happens to new forecasts. A replay includes all its assets. When forward tests have
been stopped for over a week, **Needs a look** offers to archive them all at once.

For a whole **forward test** (a *track*: one version, band and horizon across all assets), open **Forward test →
Pause or retire this test**. That works for tests with no replay too. Pausing archives the test and its replays.
Choose **Show archived tests → Resume this test** to restore them. Switching between Active and Archived
changes both panels.

- **Archive** keeps the results available in Archived. The last active replay pauses new
  seals on its track. If another active replay shares it, the clock stays active.
- **Restore** or **Resume this test** allows the next eligible forecast from an updated watcher.
  This does not launch a process, backfill skipped hours, reset a score or rewrite a seal.
- **Delete** permanently removes the replay from the dashboard, not the disk. **Retire it for good**
  or deleting its last remaining replay retires that exact track permanently. If only archived
  siblings remain, the track stays paused. Deleted replays cannot be restored. Use Archive if unsure.
- Saved results, checksums, source files and account reports are not erased. `proof` still counts
  every attempt, including hidden ones. Existing seals can still settle. Nothing here controls
  an external bot or its orders.

**Update and restart older watchers first.** An old process or a separate copy of the timer cannot
honor these controls until updated. Use the same `--runs-dir` and `--ledger-dir` across commands.
Standalone timer tracks use the filename, not a version hash. Manage those
separately under **Forward test**. The Lab links one to a replay only when the file name matches, or when
you say so with `name --forward`.

```bash
python priceranger_lab.py manage list
# Copy an exact ID from the list. Preview any change by omitting --yes.
python priceranger_lab.py manage archive --run REPLAY_ID --yes
python priceranger_lab.py manage restore --run REPLAY_ID --yes
python priceranger_lab.py manage archive --track TRACK_ID --yes
python priceranger_lab.py manage delete --track TRACK_ID --yes
```

Track IDs include `@band` and `_h4` when applicable. The state file is
`forward_ledger/.lab-lifecycle.json`; back it up with the ledger. Keep the dashboard URL private.

### Step 2: Test costs, entries and stops in the Planner

![Planner settings, the plan as a price ladder and steps, and how it did in the replay for the model and the band](docs/img/model_lab_step2_planner.webp)

**A forecast can pass while a strategy loses.** In this 4-hour synthetic example, Regime
quantiles passed the forecast checks. But only **16 of 60** simulated entries filled, and
**18.75%** of those won, below the median **89.40%** needed to break even.

Open **Planner**. Change one setting at a time:

| Setting | What to watch |
| --- | --- |
| Side and Profit target | The ladder shows the direction and the target before costs. |
| Entry and Stop | Compare entering right away with a limit. Check what filled, what never did and what was stopped out. |
| Round-trip cost (bps) | Raise it from 2 to 10 basis points. Compare **Must win** and the average trade after costs. |
| Most you accept losing (%) | See the largest size that keeps five losses in a row within it. This is not a loss guarantee. |

Read **Model** and **Band** side by side under the same assumptions. The planner
estimates fills from closing prices, not actual executions. Changing settings never
places orders, changes the forecast score or rewrites a seal.

---

### Step 3: Seal Predictions on the Local SHA-256 Forward Clock

![A forward test with a finish line in progress, the checks an edge needs, and one graded synthetic forecast](docs/img/model_lab_step3_clock.webp)

*One settled 1-hour synthetic forecast (`SIM`), day 1 of a 10-day finish line. Not proof of a market edge.*

Open **Forward test** to see when the forecast was recorded and how it settled.
**Pause this test** stops new seals for that model version, band and horizon.
**Resume this test** allows the next eligible forecast from an updated watcher.
**Retire it for good** is permanent. [See what happens to linked replays](#keep-your-workspace-tidy).

Once a model clears historical replay, put it on the **Local SHA-256 Forward Clock**:
- Before the next 1H or 4H bar closes, Model Lab writes a **write-once JSON seal** with a 64-char
  `SHA-256` checksum (`forward_ledger/<model>-<hash>/issues/`).
- **Same inputs as replay.** Every forward runner hands the model the view `eval` gives it: receipt
  rows, close bars and OHLCV bars from before the anchor bar, nothing later. Each seal records what
  the harness passed in (`inputs`: rows, bars, ohlcv) beside the model's own `train_rows`.
- After the bar settles, `settle` (or `forward`) grades the sealed prediction against the actual
  settled close and verifies every hash automatically: no edits, no backdating, no hindsight.
- Each track gets a **day-level proof**: every UTC day counts once, and the bar it must clear rises
  with the number of attempts in your workspace (every `eval` run counts) and is higher for short tests, so trying 40 models
  until one passes is not mistaken for an edge. `python priceranger_lab.py proof` prints it.

#### Independent timestamps

A checksum shows a forecast was not edited later. It cannot show **when** it was made, because the issue time comes
from your own clock. Add `--timestamp` and an outside authority signs that time:

```bash
python priceranger_lab.py forward --model my_model.py --assets BTC,ETH --horizon 1 --watch --timestamp
```

- After each check, the Lab lists the hashes of the new seals in one small text file and asks a public timestamp
  authority (DigiCert, then Sectigo, then GlobalSign) to sign the time. **Only a hash of that list is sent**: never
  a forecast, a model or your token. It is off unless you ask for it, and the demo stays offline.
- It counts only when the signed time is **before the bar closed**. If no authority answers, the forecast is still
  sealed and is tried again while its bar is open. After that it stays without one: a timestamp cannot be added later.
- Each list names the one before it and counts your seals and attempts, so an earlier list cannot be dropped quietly.

Anyone you give the track folder to can check it with standard tools, without the Lab and without trusting you:

```bash
cd forward_ledger/my_model-<hash>
openssl ts -verify -data timestamps/NAME.txt -in timestamps/NAME.tsr -CAfile /etc/ssl/certs/ca-certificates.crt
openssl ts -reply -in timestamps/NAME.tsr -text | grep "Time stamp"
sha256sum --check --ignore-missing timestamps/NAME.txt
```

On a Mac, use `-CAfile /etc/ssl/cert.pem` and `shasum -a 256 --check --ignore-missing`. Or let
`python seal_timestamps.py forward_ledger/my_model-<hash>` check every seal, signature and link at once (it needs
`openssl` installed).

#### A public record nobody can edit

A folder alone cannot show that its **newest** list was deleted, or that you ran other tracks and kept quiet about
them. `--public-record` does everything `--timestamp` does, and also posts each list's hash to
[Sigstore's public log](https://docs.sigstore.dev/logging/overview/), which is built so that entries cannot be removed:

```bash
python priceranger_lab.py forward --model my_model.py --assets BTC,ETH --horizon 1 --watch --public-record
```

- Every track in the ledger posts under one key, `forward_ledger/.public-record-key.pem`, made on first use. **Keep it
  and never share it.** The public half is written inside each signed list.
- Anyone can search the log for everything your key ever posted. `python seal_timestamps.py forward_ledger/my_model-<hash>`
  does that search and names each list that is missing from your folder, from any track.
- **Entries are permanent and public.** They hold a hash, your public key and the time: never a forecast, a price, a model or
  your token. But anyone can see how often a key posts, and you cannot take an entry back.
- **Announce your public key before you start.** Then a forecast that was never posted, or was posted under some other
  key, is not part of your record, and you cannot swap in a better set later.

What no log can show: forecasts that were never posted at all, or whether a forecast was any good.

PriceRanger's own clocks post every track under this key, announced 2026-12-28 before its first entry.
`https://priceranger.ai/api/public-record` accounts for each list by day, with no login:

```text
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAExRsh7iHmOM7cRvrFuqGLPB9v0FDMfVBcUppXyKDojaq0kGWAWeWrMIJFm1Ad9MugeJxmWGKfGsMAv3UZ9WOqpQ==
```

---

### Step 4: Prove a Strategy Forward, After Costs

A better band is not a trade: it says how far price may go, not which way. To prove that a trading
rule makes money, return it from the same function and let the forward clock seal it with the band:

```python
return {"lo": lo, "hi": hi, "trade": {"side": "long", "entry": None, "take_profit": tp, "stop": sl}}
```

- **`side`** is `long`, `short` or `flat`. **`entry`** is a limit price, or `None` for a market order.
  `take_profit` and `stop` are optional prices on the right side of the entry.
- **Sealed with its cost.** The order and its cost per side are sealed before the bar, like the band.
  The defaults are **25 bps a side for crypto** (a retail taker fee) and **2 bps for stocks and
  metals** (about half a spread); change them with `--fee-bps`, or replay at what your own account
  paid with `eval --costs-from BOT` ([Close the Loop](#5-close-the-loop-paper-and-live-accounts-alpaca-first-any-venue)).
- **No head start.** An order trades from the **first hourly bar that opens after it was sealed**,
  about an hour after the anchor price it was built on, and is held for at most the horizon. Every
  payload says when that is: the order trades the first `horizon_hours` bars that open after
  `receipts_payload['decided_at_utc']`, so time-of-day and session logic can key off the bars the
  order really trades, not the band's target window.
- **Settled on highs and lows, conservatively.** It exits at the first bar that reaches the stop or
  take-profit; a bar that reaches both counts the **stop**, a bar that opens beyond a level exits at
  its open, and a take-profit cannot fill in a bar where a limit entry filled after the open.
  Otherwise it exits at the last bar's close.
- **Or roll the sell with each forecast.** Add `"roll_until": "2026-12-31 21:00:00"` (a UTC hour) to hold a fill until
  then instead: its sell moves to the `take_profit` in each later seal on that asset, and what is left goes at the last
  bar's close. The entry still works for the horizon only. To move the sell without a new order, return
  `{"side": "flat", "take_profit": tp}`.
- **Graded by day, beside the market.** The Lab reports fills, winners, the mean net return a trade
  and a day-level t test that it makes money, next to the market's own move over the same windows
  (a long-only rule in a rising market shows what it rode). It also splits the mean gross into
  **exposure** (the fills' net long or short share times the market's move, which a fixed holding
  would also have earned), **timing** (being long before rises and short before falls, beyond that)
  and **order rules** (what limits, take-profits and stops added or cost against holding each window),
  and says so when a fixed holding would have done as well (runs saved before this split get it from
  their own trades when the Lab loads them, with no new `eval`). A fill holding any of the same hourly
  bars as an earlier fill on that asset is left out. `eval` replays the same rule on history with
  the same timing and settlement; only the sealed forward record is evidence.

[`lab_trend_trade.py`](lab_trend_trade.py) is a worked example with notes: a range from each hour's
high and low, and a trend-following trade. It shows the contract, not an edge. Unlike the
forecast-only example in Step 3, this model also records a simulated strategy result after costs.

---

### Step 5: Measure Your Own Bot Against the Clock

![Model Lab Step 5: a bot's paper account reconciled against the sealed forward clock](docs/img/model_lab_step5_accounts.webp)

*Shown with the demo's synthetic paper bot.*

The forward clock settles a sealed trade on hourly bars; a real account fills it at real prices and real fees.
**Trades** joins the two trade by trade for any bot you run yourself: whether both filled, entry slippage
against the sealed limit, fees actual against sealed, and the shortfall between the clock's net and your
account's. Model Lab only reads your account. The bot that places the orders is yours to build and run: see
[The Full Feedback Loop](#the-full-feedback-loop-from-model-to-market-and-back),
[Close the Loop](#5-close-the-loop-paper-and-live-accounts-alpaca-first-any-venue) and
[Your Bot, Your Responsibility](#your-bot-your-responsibility).

---

## The Full Feedback Loop: From Model to Market and Back

Model Lab exists to make your models smarter, and a model learns fastest from what really happened to it. The loop
runs from your idea to a replay, to forecasts and orders sealed before the bar, to the result settled on the clock,
to what a real account got when it traded those orders, and back to the next version of the model. Model Lab is the
framework every step plugs into. The one step it never takes is the trade itself: that is your bot, on your account,
and PriceRanger has nothing to do with it.

```mermaid
flowchart LR
  subgraph LAB["Model Lab: on your machine, read-only toward any account"]
    A["Build<br/>model and notes"] --> B["Replay<br/>eval on settled receipts"]
    B --> C["Seal<br/>forecast and order, SHA-256, before the bar"]
    C --> D["Prove<br/>settled by the clock, graded by day"]
    F["Reconcile<br/>fills, slippage, fees, shortfall"] --> A
  end
  subgraph YOU["Yours alone: not PriceRanger"]
    E["Your bot<br/>your account, your keys, your orders"]
  end
  C -. "sealed orders your bot may act on" .-> E
  E -. "what happened: alpaca sync or exec ingest" .-> F
```

![From idea to proof in six steps: connect, build, replay, seal, prove and optional trades](docs/img/model_lab_loop.webp)

*Shown with synthetic forecast data.*

Open **Connection & your next step** for your data connection, recent activity and the full loop. It follows the selected
replay or the forward test you picked, on the current asset and horizon. A step lights up once its evidence exists: mint when it favours the model, red when it does
not, amber while it waits on time or fills. A model that returns trades is judged on its trades, an interval model
on its intervals. Select a step to jump to its evidence. Account reporting is optional.

| Step | Lights up when | Starts with |
|---|---|---|
| **1 · Connect** | REST and MCP both answer for your token (the demo uses simulated data) | `connect` |
| **2 · Build** | The model behind the track has at least one `eval` attempt | `eval --model your_model.py ...` |
| **3 · Replay** | Selected replay (or the latest matching one for another track): passed or not for a band, after-cost result per trade for a trade model. Never proof of an edge | `eval` |
| **4 · Seal** | Forecasts (and orders) are sealed in `forward_ledger/<track>/` before their deadline | `forward --watch` |
| **5 · Prove** | Sealed issues have settled and are graded by UTC day. Turns green only with an [edge badge](#pass-is-not-an-edge) | The clock settles each seal |
| **6 · Trades** | An account order names one of the track's seals (`client_order_id` `pr-<seal>-entry`, or `seal` in a report) | Your bot, then `alpaca --bot NAME` or `exec ingest` |

When all six have evidence, the strip reads as one line from seal to account: how many were sealed, settled and
traded, the fill agreement, entry slippage, shortfall against the clock and net per trade.

### How One Trade Is Reconciled

Each account trade is joined to the sealed record its orders name, then compared with what the clock says that
sealed order would have done:

- **Evidence or not.** An order that names a seal this workspace holds is **sealed** and counts as model evidence.
  Anything else is **unsealed**: an account result, never model evidence.
- **Status.** `working` (the entry is resting), `unfilled` (the entry ended without a fill), `open` (the entry
  filled and the exits are not done), `closed`, or `invalid` (the reports contradict each other, for example exits
  larger than entries).
- **Fill agreement.** Both filled, the clock filled and the venue missed, the venue filled and the clock did not,
  neither filled, or the clock is still pending.
- **Entry slippage.** The account's entry against the sealed limit (or the clock's fill), in basis points; positive
  means the account paid more than the seal.
- **Fees.** A trade can close before its fees post. Only **confirmed** closed trades count toward
  net results, win rate, day-level proof, implementation shortfall and measured costs.
  **Pending** means missing or ambiguous evidence. **Estimated** means an explicit estimate, not a receipt.
  Neither is counted as zero. The confirmed USD subtotal is not the entire account's P&L.
- **Implementation shortfall.** The clock's net minus the account's net: how much the real fills, fees and timing
  cost (or saved) against the sealed record.
- **Latency and the day-level test.** Time from seal to first fill, and the account's own net by day, held to the
  same attempt-adjusted bar as the clock.

Paper and live are kept apart, and reports are hash-chained, so a later edit or deletion shows (`exec verify`).

### Who Does What

| | PriceRanger and Model Lab | You |
|---|---|---|
| **Data** | Publishes the band, settled receipts and live MCP ranges | Decide what to use |
| **Models** | The harness: replay, sealed forward clock, notes, day-level proof | Write and own your models; the code stays on your machine |
| **Orders** | None. Model Lab never places, changes or cancels an order | Your bot, on your venue, with your keys |
| **Accounts** | Reads what your bot did: your keys, GET requests only, never stored; or your bot's own reports | Open, fund and run your paper or live account |
| **Decisions and risk** | No advice of any kind | Every trade, and every gain or loss |

To plug a bot in, follow [Close the Loop](#5-close-the-loop-paper-and-live-accounts-alpaca-first-any-venue).

---

## Elementary How-To: Build Your First Model in 4 Steps

### 1. Learn the One-Function Model Contract

Every model in Model Lab is just a plain Python file with **one function**:

```python
def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    """Return a 90% price range [lo, hi] strictly containing live_anchor.

    receipts_payload contains ONLY settled bars and receipts strictly BEFORE the anchor bar.
    """
    # Example: scale the published band by 0.95x
    mult = 0.95
    lo = live_anchor * (live_band_lo / live_anchor) ** mult
    hi = live_anchor * (live_band_hi / live_anchor) ** mult
    return {"lo": lo, "hi": hi, "multiplier": mult, "backend": "my_first_model"}
```

Look at [`lab_volatility.py`](lab_volatility.py) (18 lines) and [`lab_quantile.py`](lab_quantile.py)
(47 lines) for complete, working examples, and [`lab_trend_trade.py`](lab_trend_trade.py) for a model
that also returns a trade (Step 4). `receipts_payload['ohlcv']` holds each earlier hourly bar's
open, high, low, close and volume (`ohlcv_columns`); `bars` keeps the closes only.

Because the payload stops **before** the anchor bar, the anchor's own receipt is not in it: take the
band from `live_band_lo`/`live_band_hi` rather than looking it up in `rows`. The newest published
receipt is often an hour or two behind the newest bar, and reaching for it is the usual reason a first
model quietly returns the published band.

Two different things can look like "no answer", and the grader treats them separately. If the model
cannot answer at all (not enough history, an asset it does not cover), say so in `backend` (for example
`"fallback_short_history"`) or set `fallback: true`: those count as fallbacks, and a high count means
the run measured little. Deliberately returning the published band is not a fallback, because a model
that keeps the band and decides the trade instead is a legitimate design. That case is reported as
**Range left unchanged**, and a run where every row is unchanged says so rather than leaving a 0.00% tie to be
read as a result.

Every model also ships a notes file beside it, `my_first_model.md`, with two sections:
**`## Plain English`** (what it does, why it might work, where it should fail, no formulas) and
**`## The math`** (inputs and their timing, target, estimator, calibration, assumptions, in LaTeX;
see [Learn Why It Works](#learn-why-it-works-every-model-explains-itself) above).
`eval` and `forward` pin the notes to the exact model version, and the Lab shows them beside the
evidence in a scrolling panel, one tab per section, with the LaTeX drawn as readable math (hover a
formula for its source) and a third tab holding the raw file. They are written for two readers: a person
learning why a model works, and the next coding LLM that has to improve it. See
[`lab_volatility.md`](lab_volatility.md) and [`lab_quantile.md`](lab_quantile.md), and check yours with
`python priceranger_lab.py notes --model my_first_model.py`.

### Local Qiskit forecasts

The Lab image includes IBM's Qiskit SDK. No IBM account, hardware access or shots are needed.
To run outside Docker, use `python -m pip install "qiskit==2.6.3"` (Python 3.10+).
The regular Lab and its offline demo still work without Qiskit.

```bash
python priceranger_lab.py serve --demo --qiskit --open
```

The temporary dashboard compares three forecasts on identical simulated targets at 1H and 4H.
Each gets a separate synthetic seal and settlement **after** its replay window. None are live evidence.

* [Direct circuit](lab_qiskit.md): a two-qubit readout predicts the range width. A classical
  search fits the final rotation on settled receipts. The supplied band is not blended into the fit.
* [Hybrid](lab_qiskit_hybrid.md): a three-qubit swap test weights a classical volatility estimate
  against the supplied band. [Recent volatility](lab_volatility.md) is the classical control.

For member data, choose an exclusive development cutoff and use the ordinary Lab commands.
Replace `YYYY-MM-DD` below. Only run `forward` after approving the model; add `--watch`
to keep issuing and settling. Use the same `--band` on both commands for a library benchmark.

```bash
python priceranger_lab.py eval --model lab_qiskit.py --assets BTC --horizon 1 --end YYYY-MM-DD
python priceranger_lab.py eval --model lab_qiskit_hybrid.py --assets BTC --horizon 1 --end YYYY-MM-DD
python priceranger_lab.py forward --model lab_qiskit_hybrid.py --assets BTC --horizon 1
python priceranger_lab.py proof
```

Copy either model **and its notes** to start your own. Keep the circuit and calibration in
the entry file so edits change the track hash. Seals record the simulator and Qiskit version
in `backend`. Compare coverage and interval scores on later targets, not just a replay:
local simulation does not establish a quantum advantage.

### 2. Hand the Harness to Any Coding LLM

Open [`LLM_PROMPT.md`](LLM_PROMPT.md) and paste the prompt straight into **GitHub Copilot, Claude
Code, Cursor, Codex, or ChatGPT**. Because the Lab is driven by simple CLI commands and local JSONL
files, *any* LLM can:
1. Log its hypothesis (`priceranger_lab.py note "..."`)
2. Edit your local `.py` model file
3. Grade it strictly out of sample (`priceranger_lab.py eval ...`)
4. Inspect the misses and iterate live while you watch the dashboard update

### 3. Connect Your Member Token (Live 72 Assets)

Set your personal token from [priceranger.ai/settings](https://priceranger.ai/settings#api-token)
in your shell environment (never paste tokens into model files, prompts, or git):

**Linux, macOS, or WSL:**
```bash
export PRICERANGER_TOKEN='your_personal_token'
```

**PowerShell:**
```powershell
$env:PRICERANGER_TOKEN = 'your_personal_token'
```

**Windows Command Prompt:**
```bat
set PRICERANGER_TOKEN=your_personal_token
```

### 4. Run the Full Member Loop (Two Terminals)

**Terminal 1: Launch the local dashboard** (never receives your token; add `--read-only` to disable workspace changes):
```bash
python priceranger_lab.py serve --open
```
*(Or in VS Code: **Tasks: Run Task → Model Lab: member workspace**.)*

**Terminal 2: Verify token, evaluate attempts, and seal forward:**
```bash
# 1. Verify REST + MCP access across your permitted assets
python priceranger_lab.py connect

# 2. Log what you are testing (shows live in the UI activity feed)
python priceranger_lab.py note "Compare recent volatility vs regime quantiles on 4H"

# 3. Grade models on identical, pre-holdout targets (replace YYYY-MM-DD with your exclusive cutoff)
python priceranger_lab.py eval --model lab_volatility.py --assets BTC,ETH,SOL --horizon 4 --end 2026-11-12 --points 96 --note "01: Recent volatility"
python priceranger_lab.py eval --model lab_quantile.py   --assets BTC,ETH,SOL --horizon 4 --end 2026-11-12 --points 96 --note "02: Regime quantiles"
python priceranger_lab.py eval --model lab_trend_trade.py --assets BTC,ETH,SOL --horizon 4 --end 2026-11-12 --points 96 --note "03: Range band + trend trade"

# 4. Seal one live 4H forecast via MCP (add --watch --interval-minutes 15 to keep running)
python priceranger_lab.py forward --model lab_quantile.py --assets BTC,ETH,SOL --horizon 4

# 5. Later, settle sealed forecasts without issuing new ones (use model ID printed by forward, without _h4)
python priceranger_lab.py settle --track lab_quantile-<12char-hash> --assets BTC,ETH,SOL --horizon 4

# 6. Print every track's forward proof (bands and trades) and the attempt-adjusted bar
python priceranger_lab.py proof
```

Full rules, leakage guardrails, and file schemas are documented in [`LLM_PROMPT.md`](LLM_PROMPT.md).

**Connection & your next step** follows a model through Connect, Build, Replay, Seal,
Prove and optional Trades: see
[The Full Feedback Loop](#the-full-feedback-loop-from-model-to-market-and-back).

### 5. Close the Loop: Paper and Live Accounts (Alpaca First, Any Venue)

The forward clock proves what a model committed to. The account proves what the market gave it: fills,
slippage and fees. Model Lab reconciles the two trade by trade, so the intelligence loop runs on live feedback:

`eval` (replay) → `forward` (sealed order) → your bot on a paper or live account → `alpaca` or `exec ingest`
(what actually happened) → back to `eval --costs-from BOT` (the next replay at what the account really paid).

**Alpaca, the default venue.** Put your keys in `.env` (`APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`; paper unless
`ALPACA_PAPER_TRADE=false`), then sync:

```bash
python priceranger_lab.py alpaca --bot my-alpaca-paper                      # paper by default; --account live for live
python priceranger_lab.py alpaca --bot my-alpaca-paper --track MODEL@BAND     # two bots on one account: only this one's orders
python priceranger_lab.py alpaca --bot my-alpaca-paper --fees-only --days 30  # backfill activities only
python priceranger_lab.py exec report                                       # the reconciliation as JSON (also in the dashboard)
```

The Lab only reads from Alpaca: every request is a GET, it never places, changes or cancels an order, and it never
stores your keys. Your bot places the orders. To link an order to the sealed forward record it acted on, name the
seal in its `client_order_id`: `pr-<seal sha256>-entry` for the order that opens the trade and
`pr-<seal sha256>-exit-<tag>` for one that closes it. Bracket legs inherit their parent's seal. The seal is the
`sha256` in the issue file `forward` wrote: `forward_ledger/<track>/issues/<ASSET>/<YYYYMMDDTHH>.json`.

**Alpaca fee reconciliation.** Sync also pages through `FILL`, `CFEE` and `FEE` activities.
It saves only accounting fields in a checksummed `executions/<bot>/alpaca-activities.json`.
Use `--fees-only --days N` for older history. It does not re-ingest orders or edit the execution
ledger, saved replays or seals. The default sync revisits recent days for late charges.

- A crypto long can close with up to 0.5% less coin sold than bought. To confirm it, the Lab matches
  partial fills to order quantities and values, verifies the coin withheld against the difference and
  deducts posted USD sale charges **once**. A quantity difference alone does not prove fees.
- Anonymous USD crypto charges must balance against the day's sell fills. Published fee tiers can
  disambiguate posted amounts, never manufacture a missing fee. The Lab attributes daily CAT and REG
  charges only when they belong to a single equity trade with one sell order. Ambiguous days stay pending.
- An optional `--crypto-fee-bps` estimate is never a substitute for posted charges. Use one bot
  folder per account. Treat the activity file as private, just like the order ledger.

**Reading Trades.** Each account leads with its finished trades **before fees**, because brokers can take days to
confirm a fee or never report one. It switches to **after fees** only when every fee is confirmed, and only
those trades count as proof. **Fills, fees and skipped trades** has the rest. *Tried* means a reported entry,
not necessarily a fill. Unfilled entries are distinct from skipped chances. A partly filled entry can also be a
finished trade. The chances, skipped and put-off counts require the bot's decision log; a dash means
unknown, not zero. The Lab never infers eligibility from the full forecast history.

Optionally provide `executions/<bot>/opportunities.jsonl`, one JSON record per decision, with
`bot`, `account`, `asset`, verified `seal`, and `event` (`opened`, `skipped` with a `reason`, or
`deferred`). Only a single-account ledger can omit `account`. Repeated observations count once;
a later open or skip resolves a deferral. This log is read-only context, not proof of a fill.

**Any other venue or bot, in any language.** Append one JSON object per line to `executions/<bot>/inbox.jsonl`
(open, append, close) in the schema `priceranger.execution.v1` ([`execution_v1.schema.json`](execution_v1.schema.json)):
an `order` (with `trade_id`, `side`, `role`, `kind`, `qty` and the optional `seal`), then its `fill` events (`qty`,
`price`, `fee`), or a `cancel` or `reject`. `forward --watch` ingests new lines every tick and `exec ingest` does it
on demand. Ask your coding assistant to "write a bot for <venue> that trades the sealed orders in forward_ledger/
and reports priceranger.execution.v1 events" (the contract is in [`LLM_PROMPT.md`](LLM_PROMPT.md)).

```json
{"schema": "priceranger.execution.v1", "bot": "my-bot", "event_id": "e1", "type": "order", "account": "paper", "venue": "kraken", "asset": "BTC", "at_utc": "2026-12-13T14:00:05Z", "order_id": "K-1", "trade_id": "T-1", "side": "buy", "role": "entry", "kind": "limit", "qty": 0.01, "limit_price": 47000, "seal": "<sha256 of the sealed issue>"}
{"schema": "priceranger.execution.v1", "bot": "my-bot", "event_id": "e2", "type": "fill", "account": "paper", "venue": "kraken", "asset": "BTC", "at_utc": "2026-12-13T14:07:41Z", "order_id": "K-1", "qty": 0.01, "price": 47003.5, "fee": 1.17}
```

**Plug in your own bot: your code, your account, your risk.** Model Lab never places an order, and this
repository ships no order-placing code. A bot you write yourself, in any language and for any venue, plugs in
through the same contract:

1. **Trade only sealed orders.** Read the newest issue in `forward_ledger/<track>/issues/<ASSET>/`, act on its
   `trade` and keep that file's `sha256` as the order's seal. To compare like with like, enter from the first
   hourly bar that opens after the seal and close by the end of its horizon, as the clock does
   ([Step 4](#step-4-prove-a-strategy-forward-after-costs)). A model that returns no `trade` seals ranges only.
2. **Label every order with its seal:** the `client_order_id` on Alpaca, or `seal` in your
   `priceranger.execution.v1` events.
3. **Let the Lab read what happened:** `alpaca --bot NAME`, or `exec ingest` for an inbox you write.
4. **Keep it yours.** Develop the bot in its own folder outside your clone of this repository, with its keys in
   your environment. Start on a paper account, and go live only by your own explicit choice.

[`LLM_PROMPT.md`](LLM_PROMPT.md) gives a coding assistant the same contract, so you can ask it to build one.

**What you get, per bot, with paper and live kept apart:** fills against the clock (both, clock only, venue
only), entry slippage against the sealed limit, fees actual against the sealed assumption, implementation
shortfall (the clock's net minus the account's net), latency from seal to fill, and the day-level test on what
the account actually made, against the same attempt-adjusted bar. Unsealed trades count as account results, never
as model evidence. Reports are self-reported and hash-chained (`exec verify`): a later edit or deletion shows, but
the chain cannot prove the venue's numbers. Keep credentials out of reports; a `meta` key that looks like one is
refused.

**Feed what you paid back into replay.** `eval --costs-from BOT` replays each asset at the cost per side that bot's
account really paid. On every fee-confirmed sealed round trip that both the clock and the account filled, that is the clock's
assumed cost plus half the shortfall: fees, slippage and timing as the account paid them, averaged per asset from
whichever of the bot's accounts has the most. It applies once an asset has **10** such round trips, and it **never
goes below** the default or `--fee-bps`: paper fills are simulated, and a few lucky fills must not make a replay look
cheaper. Each run records the cost it used and why (`costs` in `lab_runs/history.jsonl`, and under the strategy
replay in the Lab).

```bash
python priceranger_lab.py eval --model my_model.py --assets BTC,NVDA --end 2026-12-15 --costs-from my-alpaca-paper
```

#### Your Bot, Your Responsibility

Model Lab is an open-source research harness. This guide shows how to build and run your own trading bot on
Alpaca or any other venue and feed its results back here. That bot is yours:

- **You run it, on your own accounts, at your own risk.** PriceRanger does not write, run, host or supervise your
  bot, does not place, route or manage your orders, never holds keys that can trade, and is not involved in your
  personal investments or trading decisions. Nothing in this repository places a trade.
- **Not advice.** Nothing in this repository, the REST API, MCP or the dashboard is financial, investment, tax or
  trading advice, or a recommendation to buy or sell anything. Forecasts, replays and forward results can be
  wrong, and past or forward results do not guarantee future returns. Trading can lose money quickly.
- **You are responsible** for your bot's code and every order it places, for your account and any losses, and for
  following your broker's terms and the laws where you live. Start on a paper account, keep positions small, and
  keep a kill switch you control.
- **As is.** The code is provided under the [MIT License](LICENSE), without warranty of any kind, and its authors
  and copyright holders are not liable for any claim, damages or other liability arising from its use.

### 6. Build Against a Better Band (the Band Library)

The published band is the **baseline**: the record every model is graded against, and the default everywhere.
PriceRanger also hosts other bands beside it, each run on PriceRanger's infrastructure and sealed by its own forward
clock every hour. That is the **band library**. Once your model beats the baseline, a library band is the next
band to beat, and you can build and seal against it without running anything yourself.

**One selection across interfaces.** Choose **Forecast band** on the [member dashboard](https://priceranger.ai/dashboard)
or [open BTC with Pulse-QR selected](https://priceranger.ai/dashboard/btc?band=pulse_qr).
For MCP, call `list_assets` with `{"full": true}`. Check `band_library.bands` for an ID and its
permitted `assets["1"]`, then call `get_range_forecast`, `get_agent_brief` or `get_price_ladder`
with `{"asset":"BTC","band":"pulse_qr"}`. The batch brief accepts `band` too. Omit `band` to
keep the original view. The selection is per request, not a change to your token.

Pulse-QR currently publishes the **1H 90% closing interval only**. Its ladder has just the two
Stretch bounds. No Typical, Rare, touch probabilities or fill estimates are implied. Check
`available` and `reason` on MCP (REST returns 404 without a current seal). A `fallback` row
explicitly copied persistence. Never substitute yesterday's row or another model's ladder.

```bash
curl -H "Authorization: Bearer $PRICERANGER_TOKEN" https://priceranger.ai/api/band-library      # the bands and their proof
curl -H "Authorization: Bearer $PRICERANGER_TOKEN" "https://priceranger.ai/api/band-live/BTC?band=pulse_qr&horizon=1"
curl -H "Authorization: Bearer $PRICERANGER_TOKEN" "https://priceranger.ai/api/band-receipts/BTC?band=pulse_qr&horizon=1"
python priceranger_lab.py eval    --model my_model.py --assets BTC,NVDA --horizon 1 --end 2026-12-16 --band pulse_qr
python priceranger_lab.py forward --model my_model.py --assets BTC,NVDA --horizon 1 --band pulse_qr --watch
```

- **`--band ID` changes the band to beat, nothing else.** Your `predict_live` receives that band as
  `live_band_lo`/`live_band_hi`, and in the receipts it fills `band90_lo`/`band90_hi`. The baseline for the same
  target stays in `baseline90_lo`/`baseline90_hi`, and `receipts_payload['band']` names the band. Scores, coverage,
  the day-level proof and the attempt-adjusted bar work exactly as against the baseline.
- **Each band shows its own record.** `/api/band-library` lists every band with its tier (`premium`: its sealed
  record beats the baseline, `beta` while that record is young; `candidate`: still being graded; `pack`: its lead
  has faded, and it keeps sealing and stays available), the horizons it offers, and its day-level result against
  the baseline overall, over the last 7 days and per asset, including the assets where it is behind.
- **One flag flips between them.** Leave `--band` off and the same model is graded against the baseline again; the
  same token serves both.
- **Tracks are kept apart.** A forward track against a library band is named `MODEL-<hash>@BAND`, and its seals
  record the band, so a result against one band is never read as a result against another.
- **A library band follows the baseline.** It can seal partway through the hour and reach the API a few minutes later.
  Until then `forward` reports `no_live_band` and tries again on its next tick. A band has receipts only from the
  hour its own clock started.

**A whole day, for stocks.** `--horizon 24` on `eval` and `forward` forecasts from one 4pm New York close to the next. One bar
is one trading day, so a model sees up to 500 days of them, today's included; a trade is held for one day. Run `forward`
between 4:25pm and 6pm New York on a trading day (1:25pm to 3pm on a half day). Its tracks end in `_h24`. Rows marked
`plain_replayed` are the same rule worked out for days before its first seal: fine to practise on, not a forward record.

Library bands come with an invitation, like the live receipts. The offline demo (`serve --demo`) shows the idea on
synthetic data: one attempt in the 4H timeline is graded against a synthetic tighter band.

---

# Part 2: Agentic Development Power for Trading Bots & More (MCP & Advanced Clients)

Once you're comfortable with Model Lab, or if you're building **autonomous trading bots, alert
engines, portfolio risk monitors, or multi-agent LangGraph workflows**, this repository also ships
production Python clients for the **13 read-only PriceRanger MCP tools** (`https://priceranger.ai/mcp`).

Install the optional MCP client dependencies:
```bash
# Minimal install for the 1-call quickstart:
python -m pip install "fastmcp>=3,<4"

# Full install for the 13-tool contract sweep, LLM grader, and tests:
python -m pip install -r requirements.txt
```

Set your token as `PRICERANGER_MCP_TOKEN` (when both are set, `PRICERANGER_MCP_TOKEN` wins over the
`PRICERANGER_TOKEN` alias):
```bash
export PRICERANGER_MCP_TOKEN='your_personal_token'
```

## 1. One-Call Agent Brief (`priceranger_mcp_quickstart.py`)

The simplest way to connect a bot or script to PriceRanger MCP. No LLM or provider key needed: it
verifies your profile (`whoami`), discovers your permitted symbols (`list_assets`), and prints a
compact `get_agent_brief` payload with live range levels, coverage, and warnings.

```bash
python priceranger_mcp_quickstart.py
# Or request the current 1H interval on a permitted market (macOS/Linux):
PRICERANGER_BAND=pulse_qr PRICERANGER_ASSET=BTC python priceranger_mcp_quickstart.py
```

Use `https://priceranger.ai/mcp` without a trailing slash. A personal token needs only an
`Authorization: Bearer <token>` header.

## 2. Deterministic 13-Tool Contract Sweep (`priceranger_mcp_tool_eval.py`)

Before letting an autonomous agent or trading bot depend on MCP data, run the deterministic sweep.
It calls all **13 public analytics tools**, checks schema types, freshness, null/thin fields, and
refuses undocumented or write-capable tools with a non-zero exit code.

<img width="1604" height="3164" alt="tool-sweep-dark" src="https://github.com/user-attachments/assets/783e86d3-9207-4df7-91c4-1717d12643c0" />

```bash
# Run full 13-tool sweep on your first permitted asset
python priceranger_mcp_tool_eval.py

# Target a specific permitted asset, or emit machine-readable JSON for CI/bots
python priceranger_mcp_tool_eval.py --asset ETH
python priceranger_mcp_tool_eval.py --json

# Inspect the 13-tool catalog & composition guide offline (no token needed)
python priceranger_mcp_tool_eval.py --catalog
python priceranger_mcp_tool_eval.py --composition
```

| Status | Meaning |
|---|---|
| `OK` | Checked evidence contract is usable (not proof of profitable trading) |
| `COLLECTING` | Explicitly immature evidence; not a measured win or loss |
| `STALE` | Structurally valid historical evidence, not a current forecast |
| `UNAVAILABLE` | Endpoint explicitly reports no available data (e.g. market closed) |
| `SKIPPED` | Required input unavailable; no guessed probe was sent |
| `THIN` / `FAIL` / `UNDOCUMENTED` | Contract or call failure (exits non-zero) |

## 3. Optional Autonomous LLM Grader (`priceranger_mcp_eval.py`)

Runs a LangGraph ReAct agent (OpenAI or Anthropic) over the MCP server to independently assess
current metrics, timestamps, baselines, and integration limitations.

<img width="2264" height="5317" alt="how-it-works-dark" src="https://github.com/user-attachments/assets/76985a6a-8a06-4754-bf18-6c461a576655" />

```bash
# Default (OpenAI):
export OPENAI_API_KEY='your_provider_key'
python priceranger_mcp_eval.py
```

Or switch to Anthropic in your local `config.yaml` and set `ANTHROPIC_API_KEY`:
```yaml
provider: anthropic
anthropic:
  model: claude-sonnet-4-5
  temperature: 0
  api_key_env: ANTHROPIC_API_KEY
```

The `api_key_env` field is an environment-variable name, never a secret key. Provider calls can
incur charges; Model Lab, `priceranger_mcp_quickstart.py`, and `priceranger_mcp_tool_eval.py` do
not require an LLM API key.

## 4. Standalone Starter Models & Band Grader

Prefer standalone CLI scripts outside Model Lab? The starter boosted tree, pure-NumPy neural net,
and independent band grader are in this repository, with a walkthrough at
[priceranger.ai/get-started](https://priceranger.ai/get-started). They use the same personal token:

```bash
# 1. Standalone walk-forward tree & neural baselines (1H or --horizon 4)
python -m pip install numpy xgboost
python starter_tree_model.py --assets BTC,ETH,SOL --horizon 4
python starter_neural_model.py --assets BTC,ETH,SOL --horizon 4

# 2. Grade PriceRanger's published 90% band yourself vs EWMA, GARCH(1,1) & diurnal EWMA
python -m pip install "resvg-py>=0.3.2,<1" tzdata   # tzdata needed on Windows only
python priceranger_band_check.py --assets BTC,ETH,SOL,NVDA,SPY
```

The PNG chart uses system fonts (on minimal Linux installs, install DejaVu Sans).
New Lab images no longer bundle LightGBM or Matplotlib. Rebuild the image or use a fresh
virtual environment: installing the updated requirements does not remove older packages.

---

## Files in This Repository

| File | Purpose | Token / LLM Needed? |
|---|---|---|
| `priceranger_lab.py` | **Model Lab** local web server + CLI (`serve`, `connect`, `note`, `notes`, `eval`, `forward`, `settle`, `proof`, `exec`, `alpaca`) | Optional (`--demo` needs none) |
| `lab_ui.html` & `pricerangerai-wordmark.png` | Self-contained dark Model Lab dashboard (loopback-only, zero external calls) | None |
| `lab_volatility.py` & `lab_quantile.py` | Two portable starter range models for Model Lab (`predict_live` contract) | None |
| `lab_qiskit.py` & `lab_qiskit_hybrid.py` | Direct circuit and hybrid range models using local Qiskit statevectors | None for simulation |
| `lab_trend_trade.py` | A range model that also returns a trade, to show the strategy clock (not an edge) | None |
| `lab_volatility.md`, `lab_quantile.md` & `lab_trend_trade.md` | Their model notes: plain English and the math, shown in the Lab | None |
| `starter_tree_model.py` & `starter_neural_model.py` | Standalone walk-forward baselines: a boosted quantile tree (XGBoost or scikit-learn) and a pure-NumPy neural net, 1H or 4H | Token |
| `priceranger_band_check.py` | Grades PriceRanger's published 90% band against EWMA, GARCH(1,1) and a time-of-day EWMA: the same script our server runs for the public scorecard | Token |
| `lab_execution.py` & `execution_v1.schema.json` | Execution feedback: the `priceranger.execution.v1` schema any paper or live bot reports in, the hash-chained ledger, and the three-way reconciliation (replay, sealed clock, account) | None |
| `lab_workspace.py` | The solo workflow: today, AI brief, test status, finish lines, comparison, review prompt and backups | None |
| `lab_alpaca.py` & `lab_fees.py` | Read-only Alpaca sync (GET requests only): finished orders, partial fills and posted fees, linked to seals by `client_order_id` | Your Alpaca keys, never stored |
| `starter_forward_timer.py` | SHA-256 write-once forward clock (bands and trades) used by Model Lab and standalone runs | Token for live seals |
| `seal_timestamps.py` | Independent timestamps and the public record for seals (`--timestamp`, `--public-record`), and the checker for them | None |
| `Dockerfile`, `docker-compose.yml` & `docker-entrypoint.sh` | One image with the Lab, the starter models and the research stack (see "Run the Lab in Docker") | Token at run time for live data |
| `requirements-lab.txt` | The research stack the image ships (NumPy, pandas, SciPy, scikit-learn, XGBoost, Qiskit, statsmodels, arch, JupyterLab) | None |
| `LLM_PROMPT.md` | Copy-paste prompt, leakage rules, and file contract for any coding LLM | None |
| `START.md` | Hand it to an AI assistant to set everything up with you, step by step, offline first | None |
| `env.example` & `config.yaml` | Secret-free environment template (token, optional Alpaca keys) and the LLM grader's settings | None |
| `.vscode/tasks.json` | One-click VS Code tasks for the synthetic demo and member workspace | None |
| `priceranger_mcp_quickstart.py` | One-call MCP research brief for bots & scripts | Token · No LLM |
| `priceranger_mcp_tool_eval.py` | Deterministic 13-tool MCP contract sweep | Token · No LLM |
| `priceranger_mcp_eval.py` | Autonomous LangGraph LLM grader over MCP | Token · OpenAI/Anthropic key |
| `test_lab.py`, `test_execution.py`, `test_examples.py`, `test_starter_kit.py`, `test_timestamps.py` & `test_band_check.py` | Offline synthetic regression test suites | None |
| `.github/workflows/` | CI: tests with coverage, CodeQL, `pip-audit` and the OpenSSF Scorecard (see "Security and Supply Chain") | None |
| `SECURITY.md` | How to report a vulnerability privately, and what is checked on every commit | None |

---

## Configuration

| Variable | Purpose |
|---|---|
| `PRICERANGER_TOKEN` | Personal bearer token for Model Lab, REST API, and starter timer |
| `PRICERANGER_MCP_TOKEN` | Canonical bearer token for MCP clients (takes precedence over `PRICERANGER_TOKEN`) |
| `PRICERANGER_API_TOKEN` | Alias accepted by Model Lab, timer, and `priceranger_band_check.py` |
| `PRICERANGER_API_URL` / `PRICERANGER_MCP_URL` | Optional endpoint overrides (default to `https://priceranger.ai` / `https://priceranger.ai/mcp`) |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | Optional provider key for `priceranger_mcp_eval.py` only |
| `PRICERANGER_EVAL_CONFIG` | Optional YAML config override for the LLM grader |
| `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` | Optional: your own Alpaca keys for the read-only `alpaca` sync (`ALPACA_API_KEY` / `ALPACA_SECRET_KEY` also work). Read from the environment, never stored |
| `ALPACA_PAPER_TRADE` | Optional: `false` points `alpaca` at the live account; paper otherwise |
| `LAB_UID` / `LAB_GID` | Docker only: the user the container runs as (default 1000), so the files it writes stay yours |

`env.example` is a secret-free template. No `.env` file is auto-loaded: on POSIX shells you can
copy it to a gitignored `.env` and export explicitly:
```bash
cp env.example .env
set -a && source .env && set +a
```

## Read the Results Honestly

- Check freshness, sample counts, 90% coverage, baseline comparisons, and warnings together.
- Historical replay scores and close-to-close ROI/limit proxies are for **research and decision
  support only**: not trading advice, return promises, or simulated order-book execution.
- Sealed trades are settled on hourly bars with a fixed cost per side: no slippage beyond it, no
  queue position, no partial fills. Treat a forward strategy result as the best case of its kind.
- Account results are reported by your own bot. They count as model evidence only when an order names its
  seal, and an account's profit alone does not prove a model.
- One strategy clearing its bar is a candidate, not a guarantee. Count every attempt, and keep it
  running: edges decay.
- Keep development replays, sealed holdouts, and live forward seals strictly separate.
- Local SHA-256 checksums verify local file integrity; they are not third-party attestations. For those, seal with
  `--timestamp` or `--public-record` ([Independent timestamps](#independent-timestamps)).
- Your models, code, and broker integrations stay on your machine and remain your property.

## Tests

```bash
python -m unittest discover -s . -p 'test_*.py' -v
```

All tests run offline on synthetic fixtures: covering causal replay cutoffs, paired EWMA scoring,
local SHA-256 tamper detection, independent timestamps, Model Lab UI serving, execution reports (schema, hash chain, reconciliation
and the read-only Alpaca sync), and all 13 MCP contract checks.

The Tests workflow runs the same suite on Python 3.10, 3.12 and 3.13 for every push and pull request,
with branch coverage that also follows the Lab's own subprocesses, and publishes it to Codecov. To see
the same report locally:

```bash
pip install coverage
python -m coverage run -m unittest && python -m coverage combine -q && python -m coverage report
```

## Security and Supply Chain

The badges at the top are live and link to their evidence:

| Badge | What it checks |
|---|---|
| **OpenSSF Scorecard** | An automated, public grade of this repository's practices (pinned dependencies, token permissions, static analysis, branch rules, security policy and more), re-run weekly and on every push. It scores practices, it is not an audit. |
| **CodeQL** | GitHub's static analysis over the Python code and the workflow files, on every push, every pull request and weekly. Findings land in the Security tab. |
| **Dependency audit** | `pip-audit` (PyPA) checks `requirements.txt` and `requirements-lab.txt` against known vulnerabilities on every push and daily. |
| **Tests** | The offline suite above on three Python versions, with a coverage report in each run's summary. |
| **codecov** | Line and branch coverage from that same run, uploaded to Codecov with GitHub's OIDC identity (no stored secret), with per-file detail. |

Nothing in this repository can place an order: the only broker adapter, `lab_alpaca.py`, sends GET requests
only, and order-placing code (bots, executors, broker SDKs) is kept out of the repository.

Dependabot also alerts on vulnerable dependencies and opens security fixes, secret scanning blocks committed
keys, and every workflow action is pinned to a commit SHA. To report a vulnerability, see
[SECURITY.md](SECURITY.md).
