#!/bin/sh
# Entry point for the PriceRanger Model Lab image. Run with no arguments for the command list.
set -eu

SHIPPED=/opt/priceranger-lab
cd /workspace

BUILD=$(cat "$SHIPPED/.lab-build")
# First run on an empty workspace (a named volume, or a fresh folder): copy the Lab in and mark the workspace as one
# the image manages. A mounted clone of the repository is never marked: `git pull` updates it.
if [ ! -f priceranger_lab.py ]; then
    cp -R "$SHIPPED"/. /workspace/
    rm -f /workspace/.lab-build
    echo "$BUILD" > .lab-managed
    echo "[lab] Copied the Model Lab into /workspace. Your models, lab_runs/ and forward_ledger/ live here." >&2
elif [ -f .lab-managed ] && [ "$(cat .lab-managed)" != "$BUILD" ]; then
    # A newer image: refresh the Lab's own files. Your models and data are not touched, and the previous copy of
    # every shipped file that changed (yours or ours) is kept in .lab-backup/ first.
    backup=".lab-backup/$(date -u +%Y%m%dT%H%M%SZ)"
    for path in "$SHIPPED"/* "$SHIPPED"/.[!.]*; do
        [ -f "$path" ] || continue
        name=$(basename "$path")
        [ "$name" = .lab-build ] && continue
        if [ -f "$name" ] && ! cmp -s "$path" "$name"; then
            mkdir -p "$backup"
            cp -p "$name" "$backup/$name"
        fi
        cp "$path" "$name"
    done
    echo "$BUILD" > .lab-managed
    echo "[lab] Updated the Model Lab files in /workspace to this image." \
         "$( [ -d "$backup" ] && echo "The previous copies of the files that changed are in $backup/." )" >&2
fi

usage() {
    cat <<'EOF'
PriceRanger Model Lab: commands

  demo                  Offline synthetic demo. No token, no live data. Open the printed URL.
  demo --qiskit         Local Qiskit circuit and hybrid forecasts vs recent volatility, 1H and 4H
  serve                 Your member workspace dashboard (lab_runs/ and forward_ledger/ in /workspace).
  connect               Check your token against the REST API and MCP.
  today | brief         What needs you, and a memory for your next AI chat (Markdown to paste)
  goal set|list         Fix what counts as a pass before a forward test shows results
  compare | review      Two replays on the same hours; a prompt asking another AI to break a model
  backup | restore      One checked zip of your workspace and models, and how to unpack it
  eval | forward | settle | proof | notes | note | manage
                        The Lab CLI, e.g.  eval --model lab_quantile.py --assets BTC --horizon 4 --end YYYY-MM-DD
  timer ...             starter_forward_timer.py (standalone sealed forward clock)
  tree ... | neural ... starter_tree_model.py / starter_neural_model.py
  band-check ...        priceranger_band_check.py (grade the published band yourself)
  exec ingest|report|verify
                        Paper and live bot reports (priceranger.execution.v1) against the sealed clock
  alpaca --bot NAME     Read an Alpaca account's finished orders (GET only; keys from the environment)
  quickstart ...        priceranger_mcp_quickstart.py (one-call MCP brief)
  notebook              JupyterLab on port 8888, with the research stack
  test                  Run the offline test suites
  versions              Show the Python research stack
  shell                 A shell in /workspace

Your member token comes from the environment: PRICERANGER_TOKEN (or PRICERANGER_MCP_TOKEN). Pass it with
--env-file .env or -e; it is never stored in the image. The dashboard is published on 127.0.0.1 only.
EOF
}

command="${1:-help}"
[ $# -gt 0 ] && shift

case "$command" in
    demo)
        # The container listens on all its interfaces so the published port can reach it; publish it on the
        # host's 127.0.0.1 only (compose and the README do).
        exec python priceranger_lab.py serve --demo --bind 0.0.0.0 --port 8765 "$@" ;;
    serve)
        exec python priceranger_lab.py serve --bind 0.0.0.0 --port 8765 "$@" ;;
    connect|eval|forward|settle|proof|notes|note|manage|exec|alpaca|today|brief|goal|compare|review|backup|restore)
        exec python priceranger_lab.py "$command" "$@" ;;
    timer)
        exec python starter_forward_timer.py "$@" ;;
    tree)
        exec python starter_tree_model.py "$@" ;;
    neural)
        exec python starter_neural_model.py "$@" ;;
    band-check)
        exec python priceranger_band_check.py "$@" ;;
    quickstart)
        exec python priceranger_mcp_quickstart.py "$@" ;;
    notebook)
        exec jupyter lab --ip 0.0.0.0 --port 8888 --no-browser --ServerApp.root_dir=/workspace "$@" ;;
    test)
        exec python -m unittest discover -s . -p 'test_*.py' "$@" ;;
    versions)
        exec python - <<'EOF'
import importlib, platform
print('Python', platform.python_version())
for name in ('numpy', 'pandas', 'scipy', 'sklearn', 'xgboost', 'torch', 'qiskit', 'statsmodels', 'arch',
             'resvg_py', 'fastmcp', 'jupyterlab'):
    try:
        print(f'{name:12s}', importlib.import_module(name).__version__)
    except Exception as err:  # noqa: BLE001
        print(f'{name:12s} unavailable: {err}')
EOF
        ;;
    shell|bash|sh)
        exec bash "$@" ;;
    help|-h|--help)
        usage ;;
    *)
        exec "$command" "$@" ;;
esac
