#!/usr/bin/env bash
# Run in the same workspace as the public API probes (inside.sh).
set -eu
PYTHONPATH="$RUNNERS:$PYTHONPATH" python3 -B -c 'from evidence import guard; guard()'
python3 "$I/upstream_matrix.py" --sdk "$SDK" --output "$PWD/reference" --interfaces "$Z/interfaces" --aimdk "$Z/aimdk.zip" --limx "$Z/limx" --require-lossless
options=(--sdk "$SDK" --runtime "$Z/build/paired/x86_64/uwvm2-ros" --jobs 4 --reference "$PWD/reference")
for d in "$Z"/build/main/*/clients; do
    p=$(basename "$(dirname "$d")")
    if [[ -d managed-build/$p/clients ]]; then
        for lang in go d nim odin; do
            if [[ -d $d/$lang && ! -e managed-build/$p/clients/$lang ]]; then
                ln -s "$d/$lang" "managed-build/$p/clients/$lang"
            fi
        done
    fi
done
python3 "$I/field_matrix.py" "${options[@]}" --compiler "$Z/bin/guestcc" --output fields --require-lossless >fields.log 2>&1 &
first=$!
python3 "$I/field_readers.py" "${options[@]}" --clients "$Z/build/main" --output projected >projected.log 2>&1 &
second=$!
python3 "$I/field_clients.py" "${options[@]}" --prefixes typed-names/prefixes --clients managed-build --output typed --jobs 16 --runtime-timeout 600 >typed.log 2>&1 &
third=$!
failed=0
for job in "$first" "$second"; do
    wait "$job" || failed=1
done
if ! wait "$third"; then
    # Only same-binary Go AOT timeouts may be retried. The final report
    # rechecks both the first attempts and the successful retries.
    python3 -B "$RUNNERS/retry_go.py" || failed=1
fi
exit "$failed"
