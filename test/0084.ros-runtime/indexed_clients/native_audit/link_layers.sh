#!/usr/bin/env bash
# run.sh supplies a private network namespace, no device access and one
# writable directory. Recompile both references in the second workspace.
set -euo pipefail
run_layer() (
    cd "$1"
    python3 -B "$RUNNERS/vendor_packages.py"
    export LD_LIBRARY_PATH="$PWD/objects:$N/tools/usr/lib/x86_64-linux-gnu"
    python3 -B "$RUNNERS/kinova_pair.py"
    python3 -B "$RUNNERS/layer_checks.py"
    python3 -B "$RUNNERS/doosan_pair.py"
    python3 -B - <<'PY'
from evidence import ROOT, guard
from verify import LAYER_PINS, load, verify_layer_run
guard()
verify_layer_run({name:load(ROOT / (name+".json")) for name in LAYER_PINS})
PY
)
run_layer "$PWD"
mkdir -p layer-repeat/cpp
ln -s "$PWD/upstream" layer-repeat/upstream
run_layer "$PWD/layer-repeat"
