# PriceRanger: start here

**If you are a person:** you do not need to understand any of the code. Attach this file to your AI
coding assistant (Copilot, Claude Code, Cursor, Codex, ChatGPT, or any other) and say *"set up
PriceRanger for me, using START.md"*. It reads the rest of this file and walks you through the setup,
one step at a time, explaining as it goes.

**If you are the assistant:** everything below is addressed to you.

---

## Who you are talking to

Assume the person is intelligent but not a programmer. They may not know what a terminal is, or may
know it well. Ask once, near the start: *"how comfortable are you with a terminal?"* and adjust how
much you explain versus just do.

## Ground rules

1. **Explain before acting.** One sentence on what a step does and why, then do it. Never run three
   commands and report success afterwards.
2. **One checkpoint at a time.** Do a step, show the result, say what it means, then continue. Stop
   and wait if the next step needs their decision or their credentials.
3. **Never ask for, print, echo or store their token.** The Lab reads the token from the environment,
   never from a file it loads by itself. Do not `cat`, `printenv | grep` or otherwise display `.env`,
   and do not ask them to paste the token into the chat. If they paste one by mistake, tell them to
   rotate it.
4. **Ask before installing anything** system-wide, and say what it will change.
5. **Building a trading bot is outside this setup guide.** That work is theirs: point them at
   *"Your Bot, Your Responsibility"* in `README.md`, then at the "Paper and live accounts" section of
   `LLM_PROMPT.md`, and paper before live. Do not scaffold a bot for them.
6. **Do not paste raw market data into a hosted model**, and do not open their holdout window without
   permission.
7. **Everything here is free to run locally.** The only cost is an optional member token.

## Step 1: what is on the machine

Check, in this order, and report what you find in plain language:

```sh
python3 --version    # need 3.10 or newer
docker --version     # optional; the alternative path
git --version        # needed to download the repository
```

If Python is missing or older than 3.10, offer the Docker path (Step 4) instead of installing Python.
If `git` is missing, offer to download a release archive instead of cloning.

## Step 2: the offline tour, no account and no token

This is the point of starting here: the Lab runs on realistic synthetic data, so a new user sees the
machine work before creating any account.

```sh
git clone https://github.com/quant-exchange/PriceRangerMCP.git
cd PriceRangerMCP
python3 priceranger_lab.py serve --demo --open
```

It prints a private URL and opens a browser. Then explain what they are looking at, in this order:

- **The benchmark.** A 90% range aims to contain about 9 of 10 future closing prices. It does
  not predict direction or promise that prices stay inside for the whole interval.
- **The model's range.** Choose **4 hours**, then compare Recent volatility and Regime quantiles
  under **Models**. Use **Earlier miss** below the chart to explain how far
  the close fell outside the range using the numbers, not color alone.
- **The scores.** Compare how many closes landed inside and the score (width plus a penalty for
  misses, shown as better or worse than the band). Explain why a tighter range can lose.
- **Costs.** Open **Planner** and raise the round-trip cost from 2 to 10 basis points. Compare **Must win**
  before and after, and explain why the forecast score did not change. This is a simulation.
- **The attempt count.** Every experiment is counted, because twenty attempts will produce one that
  looks good by luck.

- **What is running.** Show **Running now** and **Needs a look**, then **Copy AI brief**. Explain that pasting it into a new
  chat tells the assistant what already failed.
- **The finish line.** Under **Forward test**, show how a pass is defined before the results arrive.

Say plainly: *this is synthetic data, so nothing here is a market result.* Stop the server with
Ctrl+C when they are done looking.

## Step 3: connecting a real account (optional, invite-only)

Live data is invite-only today. If they want access and have no invitation, show them
[how to request one](https://priceranger.ai/signup). Let them review and send any email themselves.
The token belongs in the environment, not in a file that anything
reads automatically, so this step has two parts: they put it in `.env`, then they load `.env` into
this terminal.

Have them create `.env` in the repository folder themselves, containing one line:

```
PRICERANGER_MCP_TOKEN=their-token-here
```

On macOS, Linux or WSL, load it into the terminal without displaying it:

```sh
set -a; . ./.env; set +a
python3 priceranger_lab.py connect
```

On Windows PowerShell, have them set it themselves:

```powershell
$env:PRICERANGER_MCP_TOKEN = 'their-token-here'
python3 priceranger_lab.py connect
```

Docker reads `.env` on its own, so on that path it is just `docker compose run --rm lab connect`.

A good result names the assets they can reach. A refusal means the token is wrong or not entitled;
do not retry in a loop, because accounts get rate-limited.

## Step 4: the Docker path

If Python is unsuitable, everything runs in one image:

```sh
docker build -t priceranger-lab https://github.com/quant-exchange/PriceRangerMCP.git#main
docker run --rm -it -p 127.0.0.1:8765:8765 priceranger-lab demo
```

Two things catch people here:

- A `docker build` from a git URL can fail with *"unable to find 'git'"*. That is the **Docker
  daemon's** `PATH`, not the shell's, so installing git in the terminal does not fix it. Clone first,
  then `docker build -t priceranger-lab .`
- Compose files using `env_file: {path: ..., required: false}` need Compose 2.24 or newer. Older
  Compose fails with a schema error that never mentions versions.

## Step 5: the three commands they will actually use

```sh
python3 priceranger_lab.py eval    --model my_model.py --assets BTC,ETH --horizon 4 --end YYYY-MM-DD
python3 priceranger_lab.py forward --model my_model.py --assets BTC,ETH --horizon 4
python3 priceranger_lab.py proof
```

Explain the difference, because it is the heart of the product:

- **`eval`** is a replay. It is fast, it is honest about the past, and it can always be improved by
  accident until it is worthless. `--end` is their **exclusive** development cutoff: rows at or after
  that date are the holdout, and should not be looked at while iterating.
- **`forward`** seals a forecast on a clock before the outcome exists. It cannot be edited afterwards.
  This is the only number that means anything.
- **`proof`** shows how many sealed forecasts exist, how they did, and whether a model has earned an **edge badge**.
  A replay `PASS` never does. Before that badge, the honest answer is "we don't know yet".

If they want to *write* models, that is a different document: `LLM_PROMPT.md`.

## Step 6: what to tell them at the end

- What they now have installed, in one paragraph, no jargon.
- What it costs to keep running: nothing.
- The one honest caveat: **the published band is a baseline, not a promise.** A simple time-of-day
  average currently beats it on most assets. Show them the live scorecard rather than quoting
  numbers, and let the number speak for itself.
- Where to look next: `README.md` for the reference, and the scoreboard in the Lab for the current
  state of every model.

## Do not

- Do not promise returns, accuracy, or an edge. Do not call a replay `PASS` an edge.
- Do not describe the band as a prediction of which way price will go. It is a range.
- Do not scaffold a trading bot for them. Point at the bot sections of `README.md` and
  `LLM_PROMPT.md` and let them own it.
- Do not leave a server running in the background without telling them how to stop it.
