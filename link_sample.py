"""Make a reproducible source-text review set for ranked cross-source links."""

import argparse
import collections
import json
import random
import re
import sqlite3
import unicodedata
from pathlib import Path

from rank_links import ALIASES, RAW_CACHES


def normalized(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", text).casefold())) + " "


def present(name: str, kind: str, text: str) -> bool:
    variants = [name] + [alias for alias, target in ALIASES.get(kind, {}).items() if target == name]
    return any(" " + variant + " " in text for variant in variants)


def load_texts(directory: Path, wanted: set[str]) -> dict[str, str]:
    texts = {}
    for filename in RAW_CACHES:
        with (directory / filename).open(encoding="utf-8") as handle:
            for line in handle:
                item = json.loads(line)
                if item["doc_id"] in wanted:
                    texts[item["doc_id"]] = item["text"]
    return texts


def source_excerpt(text: str, terms: list[str]) -> str:
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
    for term in terms:
        for sentence in sentences:
            if present(term, "compound", normalized(sentence)):
                return sentence[:700]
    return text[:700]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("work/enrichment/ranked_links.sqlite"))
    parser.add_argument("--source-dir", type=Path, default=Path("work/cancer_output"))
    parser.add_argument("--output-dir", type=Path, default=Path("work/enrichment"))
    parser.add_argument("--per-group", type=int, default=50)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = conn.execute("SELECT * FROM ranked_links ORDER BY rank_score DESC LIMIT ?", (args.per_group,)).fetchall()
    rng = random.Random(args.seed)
    reservoir = []
    for seen, row in enumerate(conn.execute("SELECT * FROM ranked_links"), 1):
        if len(reservoir) < args.per_group:
            reservoir.append(row)
        else:
            place = rng.randrange(seen)
            if place < args.per_group:
                reservoir[place] = row
    conn.close()
    selected = [("top", row) for row in rows] + [("random", row) for row in reservoir]
    wanted = {doc_id for _, row in selected for doc_id in (row[0], row[2])}
    texts = load_texts(args.source_dir, wanted)
    output = []
    for group, row in selected:
        doc_a, source_a, doc_b, source_b, rank, shared_json, mentions, context_mentions, relationship = row
        shared = json.loads(shared_json)
        a = texts.get(doc_a, "")
        b = texts.get(doc_b, "")
        a_norm, b_norm = normalized(a), normalized(b)
        term_support = {
            kind: {name: [present(name, kind, a_norm), present(name, kind, b_norm)]
                   for name in shared.get(kind, [])}
            for kind in ("compound", "cancer_type", "pathway", "gene")
        }
        output.append({
            "group": group, "doc_id_a": doc_a, "source_a": source_a,
            "doc_id_b": doc_b, "source_b": source_b,
            "rank_score": rank, "shared": shared,
            "relationship_type": relationship,
            "term_support_by_source": term_support,
            "excerpt_a": source_excerpt(a, shared.get("compound", [])),
            "excerpt_b": source_excerpt(b, shared.get("compound", [])),
            "review_status": "source_terms_checked; biological_relevance_and_novelty_unverified",
        })
    path = args.output_dir / "link_review_sample.jsonl"
    path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in output), encoding="utf-8")
    counts = collections.Counter()
    for item in output:
        counts[item["group"]] += 1
        if any(all(flags) for flags in item["term_support_by_source"]["compound"].values()):
            counts[item["group"] + "_compound_in_both"] += 1
        if any(all(flags) for kind in ("cancer_type", "pathway")
               for flags in item["term_support_by_source"][kind].values()):
            counts[item["group"] + "_context_in_both"] += 1
    report = {"counts": dict(counts), "sample_file": str(path),
              "interpretation": "Term mention is a relevance proxy, not scientific validity or novelty."}
    (args.output_dir / "link_sample_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
