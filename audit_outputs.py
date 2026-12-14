"""Audit a local OCKG run without loading its embeddings into memory."""

import argparse
import collections
import json
from pathlib import Path


def audit(output_dir: Path) -> dict:
    report = {"sources": {}, "issues": []}
    for path in sorted(output_dir.glob("kg_*.jsonl")):
        source = path.stem.removeprefix("kg_")
        counts = collections.Counter()
        bad_ids = collections.defaultdict(list)
        seen = set()
        with path.open(encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, 1):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    counts["invalid_json"] += 1
                    bad_ids["invalid_json"].append(line_no)
                    continue
                counts["records"] += 1
                doc_id = record.get("doc_id")
                if not doc_id or doc_id in seen:
                    counts["missing_or_duplicate_id"] += 1
                    bad_ids["missing_or_duplicate_id"].append(doc_id or line_no)
                seen.add(doc_id)
                if not str(record.get("summary") or "").strip():
                    counts["empty_summary"] += 1
                    bad_ids["empty_summary"].append(doc_id)
                if not record.get("embedding"):
                    counts["missing_embedding"] += 1
                    bad_ids["missing_embedding"].append(doc_id)
                result = record.get("experimental_result") or {}
                if isinstance(result, dict) and result.get("followed_up") is not None:
                    counts["unverified_follow_up"] += 1
                if source == "trials":
                    study_type = record.get("registered_study_type") or "UNKNOWN"
                    counts[f"study_type_{study_type.lower()}"] += 1
                    if study_type == "INTERVENTIONAL" and not record.get("registered_phase"):
                        counts["interventional_missing_phase"] += 1
                    if study_type == "INTERVENTIONAL" and not record.get("registered_interventions"):
                        counts["interventional_missing_interventions"] += 1
                    if record.get("registry_has_results") is True:
                        counts["registry_results_posted_not_ingested"] += 1
                    if isinstance(result, dict) and result.get("outcome") not in (None, "inconclusive"):
                        counts["trial_outcome_from_registration"] += 1
                if not any(record.get(k) for k in (
                    "cancer_types", "pathways_mentioned", "compounds", "genes_proteins"
                )):
                    counts["all_entities_empty"] += 1
                summary = str(record.get("summary") or "").rstrip()
                if summary and summary[-1] not in ".!?\u201d\"')]:":
                    counts["summary_may_be_cut"] += 1
                    bad_ids["summary_may_be_cut"].append(doc_id)
        report["sources"][source] = dict(counts)
        for issue, values in bad_ids.items():
            if values:
                report["issues"].append({
                    "source": source, "issue": issue, "count": len(values),
                    "examples": values[:10],
                })
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, nargs="?", default=Path("work/cancer_output"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = audit(args.output_dir)
    rendered = json.dumps(result, indent=2)
    print(rendered)
    if args.report:
        args.report.write_text(rendered + "\n", encoding="utf-8")
    critical = {"invalid_json", "missing_or_duplicate_id", "empty_summary", "missing_embedding"}
    if any(any(counts.get(key, 0) for key in critical)
           for counts in result["sources"].values()):
        raise SystemExit("Output audit failed: inspect the report for structural issues")
