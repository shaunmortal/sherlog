#!/bin/bash
# one fault after another, each after a clean 9-minute baseline. productCatalogFailure is left out: its targeting
# rule turns it off for every product until the rule itself is edited, so setting its default does nothing.
set -u
PY=${PY:-python}  # with the backend's requirements installed
while read -r flag variant after; do
  "$PY" otel_run.py fault "$flag" "$variant" --out docs --baseline 540 --after "$after" || echo "FAILED $flag"
done <<'LIST'
paymentFailure 50% 180
adHighCpu on 180
cartFailure 50% 180
emailMemoryLeak 100x 240
recommendationCacheFailure on 240
adFailure on 180
intlShippingSlowdown 5sec 180
adManualGc on 180
LIST
echo QUEUE DONE
