"""Audit whether saved full-text quotes mention the compound in top links.

This is a source relevance check, not a scientific validity or efficacy verdict.
"""

import argparse
import collections
import json
import re
import sqlite3
from pathlib import Path

from rank_links import ALIASES, normalize


def quote_mentions_compound(quote: str, compounds: list[str]) -> bool:
    normalized = " " + normalize("compound", quote) + " "
    return any(
        " " + variant + " " in normalized
        for compound in compounds
        for variant in ([compound] + [alias for alias, target in ALIASES["compound"].items()
                                     if target == compound])
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--db", type=Path, default=Path("work/enrichment/ranked_links.sqlite"))
    parser.add_argument("--evidence", type=Path, default=Path("work/enrichment/fulltext_evidence.jsonl"))
    parser.add_argument("--output-dir", type=Path, default=Path("work/enrichment"))
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")

    evidence = {item["doc_id"]: item for item in
                (json.loads(line) for line in args.evidence.open(encoding="utf-8"))}
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = db.execute(
        "SELECT * FROM ranked_links WHERE relationship_type='candidate' "
        "ORDER BY rank_score DESC LIMIT ?", (args.limit,)).fetchall()
    db.close()

    reviewed = []
    counts = collections.Counter()
    for rank, row in enumerate(rows, 1):
        doc_a, source_a, doc_b, source_b, score, shared_json, *_ = row
        shared = json.loads(shared_json)
        paper_id = doc_a if source_a == "pubmed" else doc_b if source_b == "pubmed" else None
        paper = evidence.get(paper_id) if paper_id else None
        relevant_claims = []
        if paper:
            relevant_claims = [claim for claim in paper.get("quote_verified_claims", [])
                               if quote_mentions_compound(claim.get("evidence_quote", ""),
                                                          shared.get("compound", []))]
        if not paper_id:
            status = "no_paper_in_link"
        elif not paper:
            status = "paper_fulltext_not_collected"
        elif not relevant_claims:
            status = "no_saved_quote_names_shared_compound"
        else:
            status = "saved_quote_names_shared_compound"
        counts[status] += 1
        reviewed.append({
            "rank": rank, "doc_id_a": doc_a, "doc_id_b": doc_b, "rank_score": score,
            "shared_compounds": shared.get("compound", []), "paper_id": paper_id,
            "pmcid": paper.get("pmcid") if paper else None,
            "evidence_status": status,
            "matching_quotes": [{"section": claim.get("section"),
                                 "observation": claim.get("observation"),
                                 "evidence_quote": claim.get("evidence_quote")}
                                for claim in relevant_claims],
        })

    claims = [claim for paper in evidence.values()
              for claim in paper.get("quote_verified_claims", [])]
    incomplete_quote_punctuation = sum(
        not re.search(r"[.!?;:)\]]$", claim.get("evidence_quote", "")) for claim in claims)
    incomplete_observation_punctuation = sum(
        not re.search(r"[.!?]$", claim.get("observation", "")) for claim in claims)
    report = {
        "top_candidate_links_reviewed": len(rows), "status_counts": dict(counts),
        "saved_fulltext_papers": len(evidence), "saved_claims": len(claims),
        "quotes_without_sentence_end_punctuation": incomplete_quote_punctuation,
        "observations_without_sentence_end_punctuation": incomplete_observation_punctuation,
        "interpretation": (
            "A matching quote only names a shared compound. It does not establish "
            "same regimen, population, outcome, efficacy, or novelty. Missing end "
            "punctuation may reflect an excerpt and is not proof of a cut model answer."
        ),
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "fulltext_link_review.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in reviewed),
        encoding="utf-8")
    (args.output_dir / "fulltext_link_review_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
