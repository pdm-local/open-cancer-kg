"""Conservative development reranker for existing paper-trial candidates.

This ranks source-review priority only. Flags are not adjudicated mismatches.
It reads the frozen ranked table and cached source fields, never the held-out
sample, full-text collection status, or evaluation labels.
"""

import argparse
import collections
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from rank_links import normalize

ROOT = Path(__file__).resolve().parent
PENALTIES = {
    "paper_review": 12,
    "formulation_not_confirmed_in_trial": 18,
    "biomarker_polarity_conflict": 30,
    "partner_not_named_in_cached_paper": 4,
    "line_of_therapy_context_gap": 12,
    "paper_title_compound_not_registered_in_trial": 10,
}
PARTNER_PENALTY_CAP = 12
FORMULATION_RE = re.compile(r"\b(?:nanoparticl\w*|nano.deliver\w*|liposom\w*|micell\w*|drug.loaded)\b", re.I)
NON_SPECIFIC_TITLE_COMPOUND_RE = re.compile(
    r"\b(?:nps?|nanoparticl\w*|liposom\w*|micell\w*|polymer\w*|particle\w*|carrier\w*|"
    r"chemotherap\w*|immunotherap\w*|inhibitors?|therapy|drugs?)\b", re.I
)
BIOMARKERS = ("ALK", "HER2", "EGFR", "BRCA")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_terms(text: str) -> str:
    return " " + normalize("compound", text) + " "


def mentioned(name: str, text: str) -> bool:
    return " " + name + " " in canonical_terms(text)


def registered_drugs(interventions: list[str]) -> list[str]:
    names = []
    for field in interventions:
        if re.search(r"\(DRUG\)\s*$", field, re.I):
            name = normalize("compound", re.sub(r"\s*\(DRUG\)\s*$", "", field, flags=re.I))
            if name not in {"", "placebo"} and name not in names:
                names.append(name)
    return names


def compound_name(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return normalize("compound", value) if isinstance(value, str) else ""


def polarity(text: str, marker: str) -> set[str]:
    stem = re.escape(marker)
    positive = re.search(rf"\b{stem}\s*(?:-\s*)?positive\b|\b{stem}\s*\+", text, re.I)
    negative = re.search(rf"\b{stem}\s*(?:-\s*)?negative\b|\b{stem}\s*-\s*(?![a-z])", text, re.I)
    return ({"positive"} if positive else set()) | ({"negative"} if negative else set())


def context_flags(paper: dict, trial: dict, shared: dict) -> list[str]:
    """Return review flags from cached text/metadata, with cautious semantics."""
    flags = []
    paper_text = paper.get("text", "")
    trial_text = trial.get("text", "")
    trial_title = trial.get("title", "")
    if paper.get("document_type") == "review":
        flags.append("paper_review")
    elif paper.get("study_phase") == "preclinical":
        flags.append("paper_preclinical")
    if FORMULATION_RE.search(paper_text) and not FORMULATION_RE.search(trial_text):
        flags.append("formulation_not_confirmed_in_trial")
    if (re.search(r"\bfirst[- ]line\b", trial_title, re.I) and
            re.search(r"\b(?:resistance|relapse|progression|previously treated)\b",
                      paper.get("title", ""), re.I)):
        flags.append("line_of_therapy_context_gap")
    for marker in BIOMARKERS:
        a = polarity(paper_text[:1800], marker)
        b = polarity(trial_title, marker)
        if len(a) == len(b) == 1 and a != b:
            flags.append("biomarker_polarity_conflict")
            break
    shared_names = set(shared.get("compound") or [])
    trial_drugs = registered_drugs(trial.get("registered_interventions") or [])
    title_compounds = [compound_name(value) for value in paper.get("compounds") or []]
    if any(name and len(name) >= 5 and name not in shared_names and name not in trial_drugs and
           not NON_SPECIFIC_TITLE_COMPOUND_RE.search(name) and
           mentioned(name, paper.get("title", "")) for name in title_compounds):
        flags.append("paper_title_compound_not_registered_in_trial")
    partner_missing = [name for name in trial_drugs
                       if name not in shared_names and not mentioned(name, paper_text)]
    if partner_missing:
        flags.append("partner_not_named_in_cached_paper")
    return flags


def adjusted_score(base_score: float, flags: list[str], partner_count: int = 1) -> float:
    penalty = sum(value for name, value in PENALTIES.items()
                  if name in flags and name != "partner_not_named_in_cached_paper")
    if "partner_not_named_in_cached_paper" in flags:
        penalty += min(PARTNER_PENALTY_CAP, PENALTIES["partner_not_named_in_cached_paper"] * partner_count)
    return round(base_score - penalty, 3)


def load_cache(path: Path, wanted: set[str]) -> dict:
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if row.get("doc_id") in wanted:
                found[row["doc_id"]] = {"title": row.get("title", ""), "text": row.get("text", "")}
    return found


def load_kg(path: Path, wanted: set[str], fields: tuple[str, ...]) -> dict:
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if row.get("doc_id") in wanted:
                found[row["doc_id"]] = {key: row.get(key) for key in fields}
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "work/enrichment/ranked_links.sqlite")
    parser.add_argument("--output", type=Path, default=ROOT / "work/enrichment/v2_ranked_links.sqlite")
    parser.add_argument("--report", type=Path, default=ROOT / "work/enrichment/v2_ranker_report.json")
    args = parser.parse_args()
    if args.output.exists() or args.report.exists():
        raise SystemExit("V2 reranker output exists; refusing to overwrite")
    manifest = json.loads((ROOT / "analysis/v2_manifest.json").read_text())
    if sha256(args.input) != manifest["artifacts"]["work/enrichment/ranked_links.sqlite"]["sha256"]:
        raise SystemExit("Input ranked database differs from frozen manifest")
    source = sqlite3.connect(f"file:{args.input}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    paper_ids, trial_ids = set(), set()
    for a, b in source.execute("SELECT doc_id_a, doc_id_b FROM ranked_links WHERE source_a='pubmed' AND source_b='trials'"):
        paper_ids.add(a)
        trial_ids.add(b)
    cache = ROOT / "work/cancer_output"
    papers = load_cache(cache / "raw_cache_pubmed_50000.jsonl", paper_ids)
    trials = load_cache(cache / "raw_cache_trials_20000.jsonl", trial_ids)
    paper_kg = load_kg(cache / "kg_pubmed.jsonl", paper_ids, ("document_type", "study_phase", "compounds"))
    trial_kg = load_kg(cache / "kg_trials.jsonl", trial_ids, ("registered_interventions",))
    if len(papers) != len(paper_ids) or len(trials) != len(trial_ids) or len(paper_kg) != len(paper_ids) or len(trial_kg) != len(trial_ids):
        raise SystemExit("A ranked paper or trial is missing a local source record")
    for doc_id, values in paper_kg.items():
        papers[doc_id].update(values)
    for doc_id, values in trial_kg.items():
        trials[doc_id].update(values)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    output = sqlite3.connect(args.output)
    output.executescript("""
        CREATE TABLE v2_ranked_links (
            doc_id_a TEXT NOT NULL, doc_id_b TEXT NOT NULL,
            base_score REAL NOT NULL, v2_score REAL NOT NULL,
            shared_entities TEXT NOT NULL, pipeline_relationship_type TEXT NOT NULL,
            context_flags TEXT NOT NULL, unconfirmed_partner_drugs TEXT NOT NULL,
            PRIMARY KEY (doc_id_a, doc_id_b)
        );
        CREATE INDEX v2_score_order ON v2_ranked_links(v2_score DESC, doc_id_a, doc_id_b);
    """)
    flag_counts = collections.Counter()
    batch = []
    for row in source.execute("SELECT * FROM ranked_links WHERE source_a='pubmed' AND source_b='trials'"):
        paper, trial = papers[row["doc_id_a"]], trials[row["doc_id_b"]]
        shared = json.loads(row["shared_entities"])
        flags = context_flags(paper, trial, shared)
        partners = [name for name in registered_drugs(trial.get("registered_interventions") or [])
                    if name not in set(shared.get("compound") or []) and not mentioned(name, paper["text"])]
        score = adjusted_score(row["rank_score"], flags, len(partners))
        flag_counts.update(flags)
        batch.append((row["doc_id_a"], row["doc_id_b"], row["rank_score"], score,
                      row["shared_entities"], row["relationship_type"],
                      json.dumps(flags), json.dumps(partners)))
        if len(batch) >= 2000:
            output.executemany("INSERT INTO v2_ranked_links VALUES (?,?,?,?,?,?,?,?)", batch)
            output.commit()
            batch.clear()
    if batch:
        output.executemany("INSERT INTO v2_ranked_links VALUES (?,?,?,?,?,?,?,?)", batch)
    output.commit()
    total = output.execute("SELECT COUNT(*) FROM v2_ranked_links").fetchone()[0]
    report = {
        "input_ranked_db_sha256": sha256(args.input),
        "code_sha256": sha256(Path(__file__)),
        "paper_trial_pairs": total,
        "paper_records": len(papers), "trial_records": len(trials),
        "flag_counts": dict(flag_counts),
        "penalties": PENALTIES, "partner_penalty_cap": PARTNER_PENALTY_CAP,
        "interpretation": "Development review priority only; flags and scores are not verified relationships or calibrated probabilities.",
        "heldout_usage": "The 200-link held-out sample and labels were not read by this reranker.",
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    source.close()
    output.close()


if __name__ == "__main__":
    main()
