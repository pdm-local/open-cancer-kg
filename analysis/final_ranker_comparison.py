"""Freeze, draw, and automatically compare three rankings on an untouched frame.

Endpoints describe cached evidence coverage, not meaningful-link precision.
No network access, model calls, or extraction pipeline are used.
"""

import collections
import hashlib
import json
import random
import sqlite3
from pathlib import Path

from automated_link_screen import jsonl, key, screen, selected_records, sha256
from link_sample import normalized, present

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261127
EXPECTED = {
    "work/enrichment/ranked_links.sqlite": "636359285768f063417860c7a0f1dcd26bb3b37927ec4994087d344121fbde5c",
    "work/enrichment/v2_ranked_links_r5.sqlite": "e75a94d93c0465a427c1b1abfc25632f3466333d0f6957aeb65cee464d7a93e2",
    "rank_links_v2.py": "03fab84907c5bad68d50a649b53cc0b26687ea59bad2a7e15a102009dcb50131",
    "work/evaluation/heldout_sample.jsonl": "57be63849f999b5408b00719a76afb0e815bc505e7edd91b424547495ef0480d",
}


def baseline_tie(pair: tuple[str, str]) -> str:
    return hashlib.sha256(f"{SEED}|{pair[0]}|{pair[1]}".encode()).hexdigest()


def main() -> None:
    for name, expected in EXPECTED.items():
        if sha256(ROOT / name) != expected:
            raise SystemExit(f"Frozen input changed: {name}")
    output_dir = ROOT / "work/evaluation"
    sample_path = output_dir / "final_ranker_sample.jsonl"
    screen_path = output_dir / "final_ranker_screen.jsonl"
    report_path = output_dir / "final_ranker_report.json"
    if any(path.exists() for path in (sample_path, screen_path, report_path)):
        raise SystemExit("Final test output exists; refusing to overwrite")

    exposed = set()
    for name in ("work/enrichment/link_review_sample.jsonl",
                 "work/enrichment/fulltext_link_review.jsonl",
                 "work/evaluation/heldout_sample.jsonl"):
        exposed.update(key(row) for row in jsonl(ROOT / name))
    current = sqlite3.connect(f"file:{ROOT / 'work/enrichment/ranked_links.sqlite'}?mode=ro", uri=True)
    current.row_factory = sqlite3.Row
    v2 = sqlite3.connect(f"file:{ROOT / 'work/enrichment/v2_ranked_links_r5.sqlite'}?mode=ro", uri=True)
    v2.row_factory = sqlite3.Row
    rows = {}
    for dbrow in current.execute("SELECT * FROM ranked_links WHERE source_a='pubmed' AND source_b='trials'"):
        row = dict(dbrow)
        pair = key(row)
        if pair not in exposed:
            row["shared"] = json.loads(row.pop("shared_entities"))
            rows[pair] = row
    v2_count = 0
    for dbrow in v2.execute("SELECT doc_id_a,doc_id_b,base_score,v2_score FROM v2_ranked_links"):
        v2_count += 1
        pair = (dbrow["doc_id_a"], dbrow["doc_id_b"])
        if pair in rows:
            if rows[pair]["rank_score"] != dbrow["base_score"]:
                raise SystemExit(f"Base score differs for {pair}")
            rows[pair]["v2_score"] = dbrow["v2_score"]
    current.close()
    v2.close()
    if len(rows) != 118097 or v2_count != 118437 or any("v2_score" not in row for row in rows.values()):
        raise SystemExit("Frozen eligible frame or v2 coverage differs from preregistration")

    orders = {
        "shared_compound_baseline": sorted(rows, key=lambda p: (-len(set(rows[p]["shared"].get("compound") or [])), baseline_tie(p), p)),
        "current_ranker": sorted(rows, key=lambda p: (-rows[p]["rank_score"], p)),
        "v2_ranker": sorted(rows, key=lambda p: (-rows[p]["v2_score"], p)),
    }
    ranks = {name: {pair: i + 1 for i, pair in enumerate(order)} for name, order in orders.items()}
    top_union = set().union(*(set(order[:50]) for order in orders.values()))
    remainder = sorted(set(rows) - top_union)
    rng = random.Random(SEED)
    random_pairs = rng.sample(remainder, 150)
    selected = sorted(top_union) + random_pairs
    if len(set(selected)) != len(selected) or len(selected) != len(top_union) + 150:
        raise SystemExit("Selection failed uniqueness check")
    sample = []
    for pair in selected:
        row = rows[pair]
        sample.append({
            "doc_id_a": pair[0], "doc_id_b": pair[1],
            "shared": row["shared"], "rank_score": row["rank_score"],
            "v2_score": row["v2_score"], "relationship_type": row["relationship_type"],
            "sampling_group": "top_50_union" if pair in top_union else "uniform_random_remainder",
            "top_50_membership": [name for name, order in orders.items() if pair in order[:50]],
            "ranks": {name: ranks[name][pair] for name in orders},
            "stratum_N": len(top_union) if pair in top_union else len(remainder),
            "stratum_n": len(top_union) if pair in top_union else 150,
            "inclusion_probability": 1.0 if pair in top_union else 150 / len(remainder),
        })

    wanted = {id_ for row in sample for id_ in key(row)}
    raw, kg = {}, {}
    for source, cache in (("pubmed", "raw_cache_pubmed_50000.jsonl"),
                          ("trials", "raw_cache_trials_20000.jsonl")):
        raw.update(selected_records(ROOT / "work/cancer_output" / cache, wanted))
        kg.update(selected_records(ROOT / "work/cancer_output" / f"kg_{source}.jsonl", wanted))
    fulltext = {row["doc_id"]: row for row in jsonl(ROOT / "work/enrichment/fulltext_evidence.jsonl")
                if row["doc_id"] in wanted}
    screens = []
    for row in sample:
        checked = screen(row, raw, kg, fulltext)
        paper_id, trial_id = key(row)
        paper_text = raw.get(paper_id, {}).get("text", "")
        article = fulltext.get(paper_id)
        passage_match = bool(article and any(
            any(present(name, "compound", normalized(passage.get("excerpt", "")))
                for name in row["shared"].get("compound") or [])
            for passage in article.get("passages", [])))
        checked["linked_nct_string_in_cached_paper_text"] = trial_id.removeprefix("trial_").casefold() in paper_text.casefold()
        checked["saved_passage_names_shared_compound"] = passage_match
        checked["source_support_proxy"] = bool(checked["paper_compound_mention"] and
            checked["trial_compound_mention"] and checked["shared_compound_in_registered_interventions"])
        screens.append(checked)
    by_pair = {key(row): row for row in screens}

    def summarize(pairs: list[tuple[str, str]]) -> dict:
        items = [by_pair[pair] for pair in pairs]
        return {
            "n": len(items),
            "source_support_proxy": sum(row["source_support_proxy"] for row in items),
            "cached_paper_names_linked_nct": sum(row["linked_nct_string_in_cached_paper_text"] for row in items),
            "saved_passage_names_shared_compound": sum(row["saved_passage_names_shared_compound"] for row in items),
            "distinct_papers": len({row["doc_id_a"] for row in items}),
            "distinct_trials": len({row["doc_id_b"] for row in items}),
        }

    report = {
        "purpose": "Untouched eligible-frame automatic evidence comparison; not meaningful-link precision",
        "seed": SEED, "frozen_input_sha256": EXPECTED,
        "frame_declaration_sha256": sha256(ROOT / "analysis/final_test_frame.md"),
        "comparison_code_sha256": sha256(Path(__file__)),
        "eligible_frame_size": len(rows), "excluded_exposed_paper_trial_pairs": 340,
        "top_50_union_size": len(top_union), "random_remainder_size": len(remainder),
        "random_draw_size": 150, "sample_size": len(sample),
        "top_10_and_top_50": {name: {"top_10": summarize(order[:10]), "top_50": summarize(order[:50])}
                              for name, order in orders.items()},
        "uniform_random_remainder": summarize(random_pairs),
        "screen_status_counts": dict(collections.Counter(row["screen_status"] for row in screens)),
        "meaningful_link_labels": 0,
        "limitations": "Source-support overlaps ranker inputs; saved full text was preferentially collected; no scientific relevance, regimen, population, efficacy, or novelty adjudication. Top ranks exclude 340 previously exposed links.",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    sample_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in sample))
    screen_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in screens))
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
