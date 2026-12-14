"""Draw the preregistered paper-trial sample and screen cached evidence locally.

This is an automated evidence-availability screen, not adjudicated link precision.
It never calls a source API, model, or the extraction/ranking pipeline.
"""

import argparse
import collections
import hashlib
import json
import random
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from link_sample import normalized, present, source_excerpt
from review_fulltext_links import quote_mentions_compound

ROOT = Path(__file__).resolve().parents[1]
QUOTAS = {
    ("candidate", True): 25, ("candidate", False): 45,
    ("background_mention_only", True): 15,
    ("background_mention_only", False): 35,
    ("trial_role_unknown", True): 8,
    ("trial_role_unknown", False): 13,
    ("explicit_registry_match", True): 2,
    ("explicit_registry_match", False): 7,
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def jsonl(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def selected_records(path: Path, wanted: set[str]) -> dict:
    return {row["doc_id"]: row for row in jsonl(path) if row.get("doc_id") in wanted}


def key(row: dict) -> tuple[str, str]:
    return row["doc_id_a"], row["doc_id_b"]


def screen(row: dict, raw: dict, kg: dict, fulltext: dict) -> dict:
    paper_id, trial_id = key(row)
    paper_raw, trial_raw = raw.get(paper_id), raw.get(trial_id)
    paper_kg, trial_kg = kg.get(paper_id), kg.get(trial_id)
    names = row["shared"]["compound"]
    paper_text = normalized(paper_raw["text"]) if paper_raw else ""
    trial_text = normalized(trial_raw["text"]) if trial_raw else ""
    interventions = trial_kg.get("registered_interventions") or [] if trial_kg else []
    intervention_text = normalized(" ".join(interventions))
    paper_mentions = any(present(name, "compound", paper_text) for name in names)
    trial_mentions = any(present(name, "compound", trial_text) for name in names)
    registered = any(present(name, "compound", intervention_text) for name in names)
    saved = fulltext.get(paper_id)
    quotes = [claim for claim in saved.get("quote_verified_claims", [])
              if quote_mentions_compound(claim.get("evidence_quote", ""), names)] if saved else []
    cached_id_consistent = bool(
        paper_raw and trial_raw and paper_kg and trial_kg and
        paper_raw["doc_id"] == paper_kg["doc_id"] and
        trial_raw["doc_id"] == trial_kg["doc_id"]
    )
    if not cached_id_consistent:
        status = "missing_or_inconsistent_local_source"
    elif not paper_mentions or not trial_mentions:
        status = "shared_compound_not_found_in_both_cached_sources"
    elif not interventions:
        status = "trial_intervention_field_empty"
    elif not registered:
        status = "shared_compound_not_registered_intervention"
    elif quotes:
        status = "registered_drug_and_matching_saved_quote"
    elif saved:
        status = "registered_drug_no_matching_saved_quote"
    else:
        status = "registered_drug_no_saved_fulltext"
    return {
        **row,
        "source_identity_check": "cached_ids_consistent" if cached_id_consistent else "unresolved",
        "paper_url": f"https://pubmed.ncbi.nlm.nih.gov/{paper_id.removeprefix('pubmed_')}/",
        "trial_url": f"https://clinicaltrials.gov/study/{trial_id.removeprefix('trial_')}",
        "paper_scope": "saved_selected_passages" if saved else "cached_abstract_only",
        "paper_compound_mention": paper_mentions,
        "trial_compound_mention": trial_mentions,
        "shared_compound_in_registered_interventions": registered,
        "registered_interventions": interventions,
        "saved_quote_count_naming_shared_compound": len(quotes),
        "matching_quote_evidence": [{
            "quote": claim.get("evidence_quote", "")[:400],
            "section": claim.get("section"), "offset": claim.get("offset"),
            "url": saved.get("source_url"),
        } for claim in quotes[:2]],
        "paper_source_excerpt": source_excerpt(paper_raw["text"], names)[:400] if paper_raw else "",
        "trial_source_excerpt": source_excerpt(trial_raw["text"], names)[:400] if trial_raw else "",
        "screen_status": status,
        "relationship_label": None,
        "outcome_label": None,
        "label_note": "Automated checks cannot establish matching regimen, population, efficacy, or novelty.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261126)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "work/evaluation")
    args = parser.parse_args()
    manifest_path = ROOT / "analysis/v2_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    db_path = ROOT / "work/enrichment/ranked_links.sqlite"
    if sha256(db_path) != manifest["artifacts"]["work/enrichment/ranked_links.sqlite"]["sha256"]:
        raise SystemExit("Ranked database differs from frozen manifest; refusing to draw")
    outputs = [args.output_dir / name for name in
               ("heldout_sample.jsonl", "automatic_evidence_screen.jsonl", "automatic_screen_report.json")]
    if any(path.exists() for path in outputs):
        raise SystemExit("Evaluation output already exists; refusing to replace it")

    exposed = set()
    for name in ("link_review_sample.jsonl", "fulltext_link_review.jsonl"):
        exposed.update(key(row) for row in jsonl(ROOT / "work/enrichment" / name))
    fulltext = {row["doc_id"]: row for row in jsonl(ROOT / "work/enrichment/fulltext_evidence.jsonl")}
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    universe = []
    for dbrow in db.execute(
        "SELECT * FROM ranked_links WHERE source_a='pubmed' AND source_b='trials' "
        "ORDER BY rank_score DESC, doc_id_a, doc_id_b"
    ):
        row = dict(dbrow)
        if key(row) in exposed:
            continue
        row["shared"] = json.loads(row.pop("shared_entities"))
        universe.append(row)
    db.close()
    if len(universe) != 118297:
        raise SystemExit(f"Expected 118297 eligible pairs, found {len(universe)}; refusing to draw")
    top = universe[:50]
    pools = collections.defaultdict(list)
    for row in universe[50:]:
        pools[(row["relationship_type"], row["doc_id_a"] in fulltext)].append(row)
    rng = random.Random(args.seed)
    selected = []
    for rank, row in enumerate(top, 1):
        selected.append({**row, "sampling_group": "top_50_eligible", "eligible_rank": rank,
                         "stratum": "certainty", "stratum_N": 50, "stratum_n": 50,
                         "inclusion_probability": 1.0})
    stratum_counts = {}
    for stratum, quota in QUOTAS.items():
        pool = pools[stratum]
        if len(pool) < quota:
            raise SystemExit(f"Stratum {stratum} has only {len(pool)} rows; refusing to draw")
        name = f"{stratum[0]}|{'saved_fulltext' if stratum[1] else 'no_saved_fulltext'}"
        stratum_counts[name] = {"N": len(pool), "n": quota}
        for row in rng.sample(pool, quota):
            selected.append({**row, "sampling_group": "stratified_random",
                             "eligible_rank": None, "stratum": name,
                             "stratum_N": len(pool), "stratum_n": quota,
                             "inclusion_probability": quota / len(pool)})
    if len(selected) != 200 or len({key(row) for row in selected}) != 200:
        raise SystemExit("Sample size or uniqueness check failed")

    wanted = {doc_id for row in selected for doc_id in key(row)}
    raw = {}
    kg = {}
    for source, cache in (("pubmed", "raw_cache_pubmed_50000.jsonl"),
                          ("trials", "raw_cache_trials_20000.jsonl")):
        raw.update(selected_records(ROOT / "work/cancer_output" / cache, wanted))
        kg.update(selected_records(ROOT / "work/cancer_output" / f"kg_{source}.jsonl", wanted))
    screens = [screen(row, raw, kg, fulltext) for row in selected]
    counts = collections.Counter(row["screen_status"] for row in screens)
    report = {
        "purpose": "Automated cached-source evidence coverage, not meaningful-link precision",
        "manifest_sha256": sha256(manifest_path),
        "screen_code_sha256": sha256(Path(__file__)),
        "seed": args.seed,
        "eligible_frame_size": len(universe),
        "previously_exposed_paper_trial_pairs_excluded": 140,
        "sample_size": len(selected),
        "top_eligible_certainty_size": 50,
        "strata_after_top_50": stratum_counts,
        "screen_status_counts": dict(counts),
        "meaningful_link_labels": 0,
        "limitations": "No external ID check, full source review, outcome adjudication, or human ground truth. Missing quotes are unresolved, not false links.",
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for path, rows in zip(outputs[:2], (selected, screens)):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    outputs[2].write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
