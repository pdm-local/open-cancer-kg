#!/bin/bash
# Resume source-linked PMC evidence collection after temporary service limits.
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO"
mkdir -p work/enrichment
FULLTEXT_LIMIT="${FULLTEXT_LIMIT:-500}"
FULLTEXT_MAX_ATTEMPTS="${FULLTEXT_MAX_ATTEMPTS:-48}"
for attempt in $(seq 1 "$FULLTEXT_MAX_ATTEMPTS"); do
  echo "Full-text attempt $attempt/$FULLTEXT_MAX_ATTEMPTS: $(date -u)"
  if work/venv/bin/python fulltext_evidence.py --limit "$FULLTEXT_LIMIT" --batch-size 10; then
    work/venv/bin/python verify_fulltext_ids.py
    work/venv/bin/python audit_enrichment.py
    echo "Full-text enrichment finished: $(date -u)"
    exit 0
  fi
  if [ "$attempt" -lt "$FULLTEXT_MAX_ATTEMPTS" ]; then
    echo "Source service unavailable; retrying in 15 minutes"
    sleep 900
  fi
done
echo "Full-text enrichment stopped after $FULLTEXT_MAX_ATTEMPTS attempts; saved records remain resumable" >&2
exit 2
