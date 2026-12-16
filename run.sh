#!/usr/bin/env bash
# HitRun P3 — Linux/macOS helper.  Usage: ./run.sh setup|test|backtest|signal|refresh|notify
set -e
cd "$(dirname "$0")"
PY=.venv/bin/python
cmd="${1:-}"
if [ "$#" -gt 0 ]; then shift; fi
if [ "$#" -eq 0 ] && [ -f holdings.json ] && { [ "$cmd" = signal ] || [ "$cmd" = notify ]; }; then
  set -- --holdings holdings.json
fi
case "$cmd" in
  setup)    python3 -m venv .venv && $PY -m pip install -r requirements.txt ;;
  test)     $PY -m pytest -q tests ;;
  backtest) $PY backtest.py ;;
  refresh)  $PY data.py refresh ;;
  signal)   $PY live_signal.py --refresh --json results/current_signal.json "$@" ;;
  notify)   $PY live_signal.py --refresh --notify --json results/current_signal.json "$@" ;;
  *) echo "usage: $0 setup|test|backtest|refresh|signal|notify" ;;
esac
