"""Check sampled link sources locally and write explicit unresolved reasons.

This is a read-only check of frozen caches and saved passages. It neither calls
external services nor decides that a scientific link is true or false.
"""

import collections
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from link_sample import normalized, present  # noqa: E402


def rows(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def selected(path: Path, wanted: set[str]) -> dict:
    return {row["doc_id"]: row for row in rows(path) if row.get("doc_id") in wanted}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def same_title(a: str, b: str) -> bool:
    return normalized(a) == normalized(b)


def main() -> None:
    folder = ROOT / "work/evaluation"
    sample_path = folder / "heldout_sample.jsonl"
    screen_path = folder / "automatic_evidence_screen.jsonl"
    context_path = folder / "automatic_context_audit.jsonl"
    output = folder / "source_checks.jsonl"
    unresolved_output = folder / "unresolved_links.jsonl"
    report_path = folder / "source_check_report.json"
    if any(path.exists() for path in (output, unresolved_output, report_path)):
        raise SystemExit("Source-check output exists; refusing to overwrite")
    sample, screen, context = (list(rows(path)) for path in
                               (sample_path, screen_path, context_path))
    if not len(sample) == len(screen) == len(context) == 200:
        raise SystemExit("Expected the frozen 200-link sample and checks")
    if any((a["doc_id_a"], a["doc_id_b"]) != (b["doc_id_a"], b["doc_id_b"])
           for group_a, group_b in ((sample, screen), (sample, context))
           for a, b in zip(group_a, group_b)):
        raise SystemExit("Sample, screen, and context rows do not align")
    paper_ids = {row["doc_id_a"] for row in sample}
    trial_ids = {row["doc_id_b"] for row in sample}
    source_dir = ROOT / "work/cancer_output"
    paper_raw = selected(source_dir / "raw_cache_pubmed_50000.jsonl", paper_ids)
    trial_raw = selected(source_dir / "raw_cache_trials_20000.jsonl", trial_ids)
    paper_kg = selected(source_dir / "kg_pubmed.jsonl", paper_ids)
    trial_kg = selected(source_dir / "kg_trials.jsonl", trial_ids)
    checked = []
    counts = collections.Counter()
    reason_counts = collections.Counter()
    for link, prior, context_row in zip(sample, screen, context):
        paper_id, trial_id = link["doc_id_a"], link["doc_id_b"]
        p, t = paper_raw.get(paper_id), trial_raw.get(trial_id)
        pk, tk = paper_kg.get(paper_id), trial_kg.get(trial_id)
        paper_id_format = bool(re.fullmatch(r"pubmed_\d+", paper_id))
        trial_id_format = bool(re.fullmatch(r"trial_NCT\d{8}", trial_id))
        paper_title_match = bool(p and pk and same_title(p.get("title", ""), pk.get("raw_title", "")))
        trial_title_match = bool(t and tk and same_title(t.get("title", ""), tk.get("raw_title", "")))
        expected_trial_url = prior["trial_url"]
        trial_url_match = bool(tk and tk.get("source_url") == expected_trial_url)
        internal_identity_consistent = bool(paper_id_format and trial_id_format and
                                            paper_title_match and trial_title_match and trial_url_match)
        shared_cancers = link["shared"].get("cancer_type") or []
        ptext = normalized(p.get("text", "")) if p else ""
        ttext = normalized(t.get("text", "")) if t else ""
        cancer_named_in_both = any(present(name, "cancer_type", ptext) and
                                   present(name, "cancer_type", ttext)
                                   for name in shared_cancers)
        reasons = []
        if not internal_identity_consistent:
            reasons.append("local_source_identity_inconsistent")
        if not cancer_named_in_both:
            reasons.append("shared_cancer_not_named_in_both_cached_texts")
        if not prior["paper_compound_mention"] or not prior["trial_compound_mention"]:
            reasons.append("shared_drug_not_named_in_both_cached_texts")
        if not prior["shared_compound_in_registered_interventions"]:
            reasons.append("shared_drug_not_confirmed_as_registered_intervention")
        if prior["paper_scope"] == "cached_abstract_only":
            reasons.append("paper_fulltext_not_saved")
        elif not context_row["matching_saved_passage_count"]:
            reasons.append("saved_passages_do_not_name_linked_drug")
        if context_row["possible_partner_context_gap"]:
            reasons.append("other_registered_drug_not_named_in_cached_paper")
        if pk and pk.get("document_type") == "review":
            reasons.append("paper_kg_marks_review")
        # These two limitations apply to every link in this automatic local pass.
        reasons.extend(("external_source_identity_not_rechecked",
                        "paper_compound_role_and_regimen_not_adjudicated"))
        item = {
            "doc_id_a": paper_id, "doc_id_b": trial_id,
            "paper_url": prior["paper_url"], "trial_url": prior["trial_url"],
            "sampling_group": link["sampling_group"],
            "internal_source_identity_consistent": internal_identity_consistent,
            "paper_cache_kg_title_match": paper_title_match,
            "trial_cache_kg_title_match": trial_title_match,
            "trial_registry_url_matches_id": trial_url_match,
            "shared_cancer_named_in_both_cached_texts": cancer_named_in_both,
            "paper_scope": prior["paper_scope"],
            "targeted_saved_passage_count": context_row["matching_saved_passage_count"],
            "screen_status": prior["screen_status"],
            "unresolved_reasons": reasons,
            "relationship_label": None,
            "interpretation": "Local source consistency and term coverage only; absence from a cache is not a source-level mismatch.",
        }
        checked.append(item)
        counts["links"] += 1
        counts["internal_source_identity_consistent"] += internal_identity_consistent
        counts["paper_title_match"] += paper_title_match
        counts["trial_title_match"] += trial_title_match
        counts["trial_url_match"] += trial_url_match
        counts["shared_cancer_named_in_both_cached_texts"] += cancer_named_in_both
        counts["targeted_saved_passage_names_drug"] += context_row["matching_saved_passage_count"] > 0
        reason_counts.update(reasons)
    report = {
        "scope": "Local cache and saved-passage checks for the frozen 200 paper-trial links",
        "sample_sha256": digest(sample_path),
        "screen_sha256": digest(screen_path),
        "context_sha256": digest(context_path),
        "code_sha256": digest(Path(__file__)),
        "counts": dict(counts),
        "unresolved_reason_counts": dict(reason_counts),
        "unresolved_links": len(checked),
        "external_identity_checks_performed": 0,
        "scientific_relationship_labels": 0,
        "note": "Every link remains unresolved for scientific relationship until paper role, regimen, and population are independently established. No sampled row was dropped or replaced.",
    }
    output.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in checked), encoding="utf-8")
    unresolved_output.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in checked
                                          if x["unresolved_reasons"]), encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
