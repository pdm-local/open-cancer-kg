#!/bin/bash
# Resume quote-backed PMC full-text collection through the OAI-PMH API.
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO"
mkdir -p work/enrichment
FULLTEXT_LIMIT="${FULLTEXT_LIMIT:-2000}"
FULLTEXT_MAX_ATTEMPTS="${FULLTEXT_MAX_ATTEMPTS:-48}"
for attempt in $(seq 1 "$FULLTEXT_MAX_ATTEMPTS"); do
  echo "OAI full-text attempt $attempt/$FULLTEXT_MAX_ATTEMPTS: $(date -u)"
  if work/venv/bin/python fulltext_oai.py --limit "$FULLTEXT_LIMIT"; then
    work/venv/bin/python verify_fulltext_ids.py
    work/venv/bin/python audit_enrichment.py
    echo "OAI full-text enrichment finished: $(date -u)"
    exit 0
  fi
  if [ "$attempt" -lt "$FULLTEXT_MAX_ATTEMPTS" ]; then
    echo "OAI source unavailable; retrying in 15 minutes"
    sleep 900
  fi
done
echo "OAI full-text enrichment stopped after $FULLTEXT_MAX_ATTEMPTS attempts; saved records remain resumable" >&2
exit 2
