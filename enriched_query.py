"""Browse ranked links with source-backed paper observations and trial tables."""

import json
import sqlite3
from pathlib import Path

from rank_links import ALIASES, normalize

ENRICHMENT = Path("work/enrichment")
OUTPUT = Path("work/cancer_output")


def selected_rows(compound: str | None, limit: int) -> list[tuple]:
    db = sqlite3.connect(f"file:{ENRICHMENT / 'ranked_links.sqlite'}?mode=ro", uri=True)
    rows = []
    name = normalize("compound", compound) if compound else None
    # The index provides rank order. Inspect more candidates when a compound filter is used.
    cursor = db.execute("SELECT * FROM ranked_links WHERE relationship_type='candidate' "
                        "ORDER BY rank_score DESC")
    for row in cursor:
        shared = json.loads(row[5])
        if name and name not in shared.get("compound", []):
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    db.close()
    return rows


def load_selected(path: Path, wanted: set[str]) -> dict[str, dict]:
    if not wanted or not path.exists():
        return {}
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            item = json.loads(line)
            if item.get("doc_id") in wanted:
                found[item["doc_id"]] = item
                if len(found) == len(wanted):
                    break
    return found


def load_trial_results(wanted: set[str]) -> dict[str, dict]:
    path = ENRICHMENT / "trial_results.jsonl"
    if not wanted or not path.exists():
        return {}
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            item = json.loads(line)
            if item.get("doc_id") in wanted:
                found[item["doc_id"]] = item
                if len(found) == len(wanted):
                    break
    return found


def compact(value: object, length: int = 150) -> str:
    string = " ".join(str(value or "").split())
    return string if len(string) <= length else string[:length - 1] + "…"


def claim_mentions_shared_compound(claim: dict, compounds: list[str]) -> bool:
    text = " " + normalize("compound", str(claim.get("evidence_quote", ""))) + " "
    for compound in compounds:
        variants = [compound] + [alias for alias, target in ALIASES["compound"].items() if target == compound]
        if any(" " + variant + " " in text for variant in variants):
            return True
    return False


def show_paper(doc_id: str, evidence: dict, compounds: list[str]) -> None:
    item = evidence.get(doc_id)
    if not item:
        print("    Full-text evidence: unavailable in the collected PMC set")
        return
    print(f"    Full text: {item['source_url']}")
    claims = [claim for claim in item.get("quote_verified_claims", [])
              if claim_mentions_shared_compound(claim, compounds)]
    if not claims:
        print("    Full-text observations mentioning the shared compound: none accepted")
    for claim in claims[:2]:
        print(f"    Observation: {compact(claim['observation'], 210)}")
        print(f"    Quote ({claim['section']}, offset {claim['offset']}): "
              f"{compact(claim['evidence_quote'], 210)}")


def show_trial(doc_id: str, result: dict, record: dict) -> None:
    print("    Registered interventions: " +
          compact(", ".join(record.get("registered_interventions") or []) or "none listed", 210))
    if not result:
        print("    Posted results: none collected for this trial")
        print(f"    Registry: https://clinicaltrials.gov/study/{doc_id.removeprefix('trial_')}")
        return
    print(f"    Posted results: {result['source_url']}")
    outcomes = result.get("results_section", {}).get("outcomeMeasuresModule", {}).get("outcomeMeasures", [])
    for measure in (x for x in outcomes if x.get("type") == "PRIMARY"):
        print("    Primary measure: " + compact(measure.get("title"), 160))
        denominators = {count.get("groupId"): count.get("value")
                        for denom in measure.get("denoms", []) for count in denom.get("counts", [])}
        for group in measure.get("groups", [])[:2]:
            group_id = group.get("id")
            denominator = denominators.get(group_id)
            if denominator == "0":
                print(f"      {compact(group.get('title'), 65)}: no participants analyzed")
                continue
            values = [m.get("value") for cls in measure.get("classes", [])
                      for cat in cls.get("categories", [])
                      for m in cat.get("measurements", []) if m.get("groupId") == group_id]
            if values:
                print(f"      {compact(group.get('title'), 65)}: " +
                      compact(", ".join(str(v) for v in values[:3]), 80) +
                      (" " + str(measure.get("unitOfMeasure")) if measure.get("unitOfMeasure") else "") +
                      (f" (denominator {denominator})" if denominator is not None else ""))
        break
    print("    Result tables are descriptive; assess design and comparator before interpreting effects.")


def show_links(compound: str | None = None, limit: int = 10) -> None:
    if not (ENRICHMENT / "ranked_links.sqlite").exists():
        raise SystemExit("Ranked links are missing; run rank_links.py first")
    rows = selected_rows(compound, limit)
    wanted_papers = {doc for row in rows for doc, src in ((row[0], row[1]), (row[2], row[3])) if src == "pubmed"}
    wanted_trials = {doc for row in rows for doc, src in ((row[0], row[1]), (row[2], row[3])) if src == "trials"}
    papers = load_selected(ENRICHMENT / "fulltext_evidence.jsonl", wanted_papers)
    trials = load_trial_results(wanted_trials)
    records = load_selected(OUTPUT / "kg_pubmed.jsonl", wanted_papers)
    records.update(load_selected(OUTPUT / "kg_trials.jsonl", wanted_trials))
    wanted_pubchem = {doc for row in rows for doc, src in ((row[0], row[1]), (row[2], row[3])) if src == "pubchem"}
    records.update(load_selected(OUTPUT / "kg_pubchem.jsonl", wanted_pubchem))
    print(f"Ranked source links: {len(rows)} shown. Score is review priority, not confidence or novelty.")
    print("Shared terms do not establish the same formulation, combination, biomarker group, or treatment effect.\n")
    for row in rows:
        doc_a, src_a, doc_b, src_b, score, shared_json, compound_mentions, context_mentions, relationship = row
        shared = json.loads(shared_json)
        print(f"{score:.1f} | {doc_a} ↔ {doc_b}")
        print("  Shared: " + "; ".join(f"{kind}: {', '.join(names[:3])}" for kind, names in shared.items() if names))
        print(f"  Source mentions: compound {compound_mentions}/2, context {context_mentions}/2")
        for doc_id, source in ((doc_a, src_a), (doc_b, src_b)):
            record = records.get(doc_id, {})
            print(f"  {source}: {compact(record.get('raw_title') or record.get('title'), 170)}")
            if source == "pubmed":
                print(f"    Abstract: https://pubmed.ncbi.nlm.nih.gov/{doc_id.removeprefix('pubmed_')}/")
                show_paper(doc_id, papers, shared.get("compound", []))
            elif source == "trials":
                show_trial(doc_id, trials.get(doc_id), record)
            elif source == "pubchem":
                print(f"    PubChem: https://pubchem.ncbi.nlm.nih.gov/compound/{doc_id.removeprefix('pubchem_')}")
        print()
