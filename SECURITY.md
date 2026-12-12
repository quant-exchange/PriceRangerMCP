# Security Policy

## Reporting a Vulnerability

Please report security issues privately through GitHub: use
**[Report a vulnerability](https://github.com/quant-exchange/PriceRangerMCP/security/advisories/new)**
on this repository's Security tab. Do not open a public issue, and never paste a member token, API key
or broker credential into an issue, pull request or log.

Include what you found, how to reproduce it, and what an attacker could do with it. We will acknowledge
your report, keep you updated while we fix it, and credit you in the published advisory if you would like.

## Scope

- The code in this repository: the Model Lab (`priceranger_lab.py`, `lab_ui.html`), the forward clock
  (`starter_forward_timer.py`), the MCP examples, and the Docker image built from this `Dockerfile`.
- The hosted endpoints these tools call: `https://priceranger.ai/api/band-receipts` and
  `https://priceranger.ai/mcp`. Test only with your own token, stay read-only, and do not try to reach
  other members' data or degrade the service.

## Supported Versions

Only the latest commit on `main` is supported. Fixes land there: pull `main` or rebuild the Docker image
to pick them up.

## How This Repository Is Checked

- Every push and pull request runs the test suite with coverage, CodeQL static analysis (Python and
  GitHub Actions workflows) and `pip-audit` over both requirements files. `pip-audit` also runs daily, so a
  newly published advisory turns the badge red even when no code changed.
- Dependabot alerts on known vulnerabilities, opens security fixes for the Python dependencies, and keeps
  the pinned GitHub Actions current.
- Every workflow action is pinned to a full commit SHA, and workflows run with read-only tokens unless a
  job needs more.
- The OpenSSF Scorecard runs weekly and on every push to `main`. Its public report is linked from the
  README badge.
- Secret scanning with push protection is on, and `main` cannot be force-pushed or deleted.
