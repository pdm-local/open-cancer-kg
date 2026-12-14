"""Audit the independent evidence, trial-results, and ranked-link outputs."""

import argparse
import json
import re
import sqlite3
from pathlib import Path


def ids(path: Path, key: str) -> list[str]:
    return [json.loads(line)[key] for line in path.open(encoding="utf-8") if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path("work/enrichment"))
    parser.add_argument("--kg", type=Path, default=Path("work/cancer_output/kg_trials.jsonl"))
    args = parser.parse_args()
    expected = set()
    with args.kg.open(encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            if record.get("registry_has_results") is True:
                expected.add(record["doc_id"].removeprefix("trial_"))
    results_path = args.dir / "trial_results.jsonl"
    result_ids = ids(results_path, "nct_id")
    result_set = set(result_ids)
    report = {
        "posted_result_trials_expected": len(expected),
        "posted_result_trials_ingested": len(result_set & expected),
        "missing_trial_results": sorted(expected - result_set),
        "unexpected_trial_results": sorted(result_set - expected),
        "duplicate_trial_result_ids": len(result_ids) - len(result_set),
    }
    db = sqlite3.connect(f"file:{args.dir / 'ranked_links.sqlite'}?mode=ro", uri=True)
    report["ranked_links"] = db.execute("SELECT COUNT(*) FROM ranked_links").fetchone()[0]
    report["compound_source_mentions"] = dict(db.execute(
        "SELECT compound_source_mentions, COUNT(*) FROM ranked_links GROUP BY 1").fetchall())
    report["context_source_mentions"] = dict(db.execute(
        "SELECT context_source_mentions, COUNT(*) FROM ranked_links GROUP BY 1").fetchall())
    report["relationship_types"] = dict(db.execute(
        "SELECT relationship_type, COUNT(*) FROM ranked_links GROUP BY 1").fetchall())
    db.close()
    evidence_path = args.dir / "fulltext_evidence.jsonl"
    evidence = [json.loads(line) for line in evidence_path.open(encoding="utf-8")] if evidence_path.exists() else []
    invalid_quotes = []
    invalid_pmc_ids = []
    fulltext_ids = set()
    duplicate_fulltext_ids = []
    claims = 0
    for item in evidence:
        if item["doc_id"] in fulltext_ids:
            duplicate_fulltext_ids.append(item["doc_id"])
        fulltext_ids.add(item["doc_id"])
        if (not re.fullmatch(r"PMC\d+", str(item.get("pmcid") or "")) or
                item.get("source_url") != "https://pmc.ncbi.nlm.nih.gov/articles/" + str(item.get("pmcid")) + "/"):
            invalid_pmc_ids.append(item["doc_id"])
        for claim in item.get("quote_verified_claims", []):
            claims += 1
            index = claim["passage_index"]
            if not 0 <= index < len(item["passages"]):
                invalid_quotes.append(item["doc_id"])
                continue
            source = " ".join(item["passages"][index]["excerpt"].split())
            quote = " ".join(claim["evidence_quote"].split())
            if quote not in source:
                invalid_quotes.append(item["doc_id"])
    report["fulltext_papers"] = len(evidence)
    report["quote_verified_claims"] = claims
    report["invalid_quotes"] = invalid_quotes
    report["invalid_pmc_ids"] = invalid_pmc_ids
    report["duplicate_fulltext_ids"] = duplicate_fulltext_ids
    accuracy = args.dir / "accuracy_report.json"
    if accuracy.exists():
        report["accuracy_screen"] = json.loads(accuracy.read_text())
    path = args.dir / "enrichment_audit.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if (report["missing_trial_results"] or report["duplicate_trial_result_ids"] or
            invalid_quotes or invalid_pmc_ids or duplicate_fulltext_ids):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
