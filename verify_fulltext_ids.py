"""Verify saved PMID and PMCID pairs with NCBI's official ID Converter API."""

import argparse
import json
import time
from pathlib import Path

import requests

API = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("work/enrichment/fulltext_evidence.jsonl"))
    parser.add_argument("--report", type=Path, default=Path("work/enrichment/fulltext_identity_report.json"))
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.input.open(encoding="utf-8")]
    expected = {row["pmcid"]: row["doc_id"].removeprefix("pubmed_") for row in rows}
    found = {}
    session = requests.Session()
    for start in range(0, len(expected), 100):
        chunk = list(expected)[start:start + 100]
        for attempt in range(4):
            try:
                response = session.get(API, params={"ids": ",".join(chunk), "format": "json",
                                                    "tool": "OCKG-enrichment"}, timeout=60)
                response.raise_for_status()
                for record in response.json().get("records", []):
                    pmcid = record.get("pmcid")
                    if pmcid in expected:
                        found[pmcid] = str(record.get("pmid") or "")
                break
            except (requests.RequestException, ValueError):
                if attempt == 3:
                    raise
                time.sleep(3 * 2 ** attempt)
        time.sleep(0.5)
    mismatches = [{"pmcid": pmcid, "expected_pmid": pmid, "actual_pmid": found.get(pmcid)}
                  for pmcid, pmid in expected.items() if found.get(pmcid) != pmid]
    report = {"saved_pairs": len(rows), "unique_pmcids": len(expected),
              "verified_pairs": len(expected) - len(mismatches), "mismatches": mismatches}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if mismatches or len(rows) != len(expected):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
