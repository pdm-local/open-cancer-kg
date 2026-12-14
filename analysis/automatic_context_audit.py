"""Audit selected full-text passages and trial partners for the frozen sample.

All signals are source-coverage or conflict-review flags, never truth labels.
"""

import collections
import hashlib
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from link_sample import normalized, present  # noqa: E402
from rank_links import normalize  # noqa: E402


def jsonl(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def selected(path: Path, ids: set[str]) -> dict:
    return {row["doc_id"]: row for row in jsonl(path) if row.get("doc_id") in ids}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def trial_drugs(interventions: list[str]) -> list[str]:
    names = []
    for field in interventions:
        if re.search(r"\(DRUG\)\s*$", field, flags=re.I):
            name = normalize("compound", re.sub(r"\s*\(DRUG\)\s*$", "", field, flags=re.I))
            if name and name not in names:
                names.append(name)
    return names


def source_support(row: dict) -> bool:
    return bool(row["paper_compound_mention"] and row["trial_compound_mention"]
                and row["shared_compound_in_registered_interventions"])


def estimate_random_baseline(rows: list[dict], frame_size: int) -> dict:
    """Design-based rate for a uniform random row in the eligible ranked pool."""
    top = [row for row in rows if row["sampling_group"] == "top_50_eligible"]
    groups = collections.defaultdict(list)
    for row in rows:
        if row["sampling_group"] == "stratified_random":
            groups[row["stratum"]].append(row)
    total = sum(source_support(row) for row in top)
    variance = 0.0
    for group in groups.values():
        n, N = len(group), group[0]["stratum_N"]
        mean = sum(source_support(row) for row in group) / n
        total += N * mean
        if n < N and n > 1:
            sample_variance = mean * (1 - mean) * n / (n - 1)
            variance += N * N * (1 - n / N) * sample_variance / n
    rate = total / frame_size
    se = math.sqrt(variance) / frame_size
    return {"estimated_rate": rate, "standard_error": se,
            "approximate_95_percent_interval": [max(0, rate - 1.96 * se),
                                                 min(1, rate + 1.96 * se)],
            "interpretation": "Uniform random selection from the same eligible ranked pool; source-support proxy, not relevance precision."}


def main() -> None:
    evaluation = ROOT / "work/evaluation"
    sample_path = evaluation / "heldout_sample.jsonl"
    screen_path = evaluation / "automatic_evidence_screen.jsonl"
    report_path = evaluation / "automatic_screen_report.json"
    output = evaluation / "automatic_context_audit.jsonl"
    summary_path = evaluation / "automatic_context_report.json"
    if output.exists() or summary_path.exists():
        raise SystemExit("Context audit output exists; refusing to overwrite")
    sample = list(jsonl(sample_path))
    rows = list(jsonl(screen_path))
    prior = json.loads(report_path.read_text())
    if len(sample) != 200 or len(rows) != 200 or prior["sample_size"] != 200:
        raise SystemExit("Expected the frozen 200-link sample")
    if any((a["doc_id_a"], a["doc_id_b"]) != (b["doc_id_a"], b["doc_id_b"])
           for a, b in zip(sample, rows)):
        raise SystemExit("Screen and sample order differ")

    papers = {row["doc_id_a"] for row in rows}
    trials = {row["doc_id_b"] for row in rows}
    raw = selected(ROOT / "work/cancer_output/raw_cache_pubmed_50000.jsonl", papers)
    paper_kg = selected(ROOT / "work/cancer_output/kg_pubmed.jsonl", papers)
    fulltext = selected(ROOT / "work/enrichment/fulltext_evidence.jsonl", papers)
    trial_kg = selected(ROOT / "work/cancer_output/kg_trials.jsonl", trials)
    if len(raw) != len(papers) or len(paper_kg) != len(papers) or len(trial_kg) != len(trials):
        raise SystemExit("A selected local source record is missing")

    audited = []
    for row in rows:
        paper_id = row["doc_id_a"]
        raw_text = raw[paper_id]["text"]
        paper_text = normalized(raw_text)
        article = fulltext.get(paper_id)
        passages = []
        if article:
            for passage in article.get("passages", []):
                if any(present(name, "compound", normalized(passage.get("excerpt", "")))
                       for name in row["shared"]["compound"]):
                    passages.append({
                        "url": article.get("source_url"),
                        "section": passage.get("section"),
                        "heading": passage.get("heading"),
                        "offset": passage.get("offset"),
                        "excerpt": passage.get("excerpt", "")[:500],
                    })
        names = trial_drugs(trial_kg[row["doc_id_b"]].get("registered_interventions") or [])
        partners = [name for name in names if name not in row["shared"]["compound"]]
        partner_mentions = {name: present(name, "compound", paper_text) for name in partners}
        audited.append({
            "doc_id_a": paper_id, "doc_id_b": row["doc_id_b"],
            "sampling_group": row["sampling_group"],
            "screen_status": row["screen_status"],
            "paper_document_type_from_kg": paper_kg[paper_id].get("document_type"),
            "paper_study_phase_from_kg": paper_kg[paper_id].get("study_phase"),
            "linked_nct_string_in_cached_paper_text": row["doc_id_b"].removeprefix("trial_").casefold() in raw_text.casefold(),
            "matching_saved_passage_count": len(passages),
            "matching_saved_passages": passages[:2],
            "registered_drugs": names,
            "other_registered_drugs": partners,
            "other_registered_drugs_named_in_cached_paper": partner_mentions,
            "possible_partner_context_gap": bool(partners and not all(partner_mentions.values())),
            "interpretation": "Passage and partner mentions are review flags; an omitted abstract term is not a proven mismatch.",
        })

    counts = collections.Counter()
    for row in audited:
        if row["matching_saved_passage_count"]:
            counts["links_with_saved_passage_naming_shared_drug"] += 1
        if row["screen_status"] == "registered_drug_no_matching_saved_quote" and row["matching_saved_passage_count"]:
            counts["no_matching_quote_but_matching_saved_passage"] += 1
        if len(row["registered_drugs"]) > 1:
            counts["trial_has_multiple_registered_drugs"] += 1
        if row["possible_partner_context_gap"]:
            counts["other_registered_drug_not_named_in_cached_paper"] += 1
        if row["linked_nct_string_in_cached_paper_text"]:
            counts["linked_nct_string_in_cached_paper_text"] += 1
        if row["paper_document_type_from_kg"] == "review":
            counts["paper_kg_type_review"] += 1
    top = [row for row in rows if row["sampling_group"] == "top_50_eligible"]
    report = {
        "input_sample_sha256": sha256(sample_path),
        "input_screen_sha256": sha256(screen_path),
        "audit_code_sha256": sha256(Path(__file__)),
        "sample_size": len(rows),
        "distinct_papers": len(papers), "distinct_trials": len(trials),
        "flag_counts": dict(counts),
        "source_support_proxy": {
            "definition": "Shared drug named in both cached source texts and in registered interventions",
            "top_50_eligible": {"supported": sum(source_support(row) for row in top), "n": len(top)},
            "uniform_random_baseline": estimate_random_baseline(rows, prior["eligible_frame_size"]),
            "caution": "This proxy overlaps the ranker's trial-intervention penalty and is not independent evidence of meaningful links. Full-text collection was prioritized by ranking, so quote coverage cannot be compared as an unbiased baseline.",
        },
        "meaningful_link_labels": 0,
    }
    output.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in audited), encoding="utf-8")
    summary_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
