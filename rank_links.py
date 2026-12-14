"""Normalize conservative entity aliases and rank existing cross-source links.

The resulting score prioritizes review. It is not a probability or evidence of
novelty, efficacy, or a biological mechanism.
"""

import argparse
import collections
import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

ALIASES = {
    "compound": {
        "5 fu": "fluorouracil", "5 fluorouracil": "fluorouracil", "fluoro uracil": "fluorouracil",
        "taxol": "paclitaxel", "cis platin": "cisplatin", "keytruda": "pembrolizumab",
        "opdivo": "nivolumab", "herceptin": "trastuzumab", "adriamycin": "doxorubicin",
    },
    "cancer_type": {
        "breast neoplasms": "breast cancer", "colorectal neoplasms": "colorectal cancer",
        "colon cancer": "colorectal cancer", "colon carcinoma": "colorectal cancer",
        "non small cell lung carcinoma": "non small cell lung cancer",
        "nsclc": "non small cell lung cancer", "hcc": "hepatocellular carcinoma",
        "aml": "acute myeloid leukemia", "gbm": "glioblastoma",
    },
    "pathway": {
        "pi3k akt mtor": "pi3k akt mtor", "pi3k akt": "pi3k akt",
        "nf kb": "nf kappa b", "nf κb": "nf kappa b",
        "pd l1": "pd l1", "pd1": "pd 1", "pdl1": "pd l1",
    },
    "gene": {"p53": "tp53", "her2": "erbb2", "pd l1": "cd274"},
}
GENERIC_COMPOUNDS = {"chemotherapy", "immunotherapy", "targeted therapy", "parp inhibitors", "nanoparticles", "drugs", "antioxidants"}
RAW_CACHES = ("raw_cache_pubmed_50000.jsonl", "raw_cache_trials_20000.jsonl", "raw_cache_pubchem_100.jsonl")


def normalize(entity_type: str, raw: str) -> str:
    value = unicodedata.normalize("NFKC", raw).casefold().strip()
    value = value.replace("α", "alpha").replace("β", "beta").replace("κ", "kappa")
    value = " ".join(re.findall(r"[a-z0-9]+", value))
    return ALIASES.get(entity_type, {}).get(value, value)


def load_entities(conn: sqlite3.Connection) -> dict[str, dict[str, set[str]]]:
    entities = collections.defaultdict(lambda: collections.defaultdict(set))
    for entity_type, name, doc_id in conn.execute("SELECT entity_type, entity_name, doc_id FROM entity_index"):
        canonical = normalize(entity_type, name)
        if canonical:
            entities[doc_id][entity_type].add(canonical)
    return entities


def document_frequency(entities: dict) -> dict[tuple[str, str], int]:
    counts = collections.Counter()
    for kinds in entities.values():
        for kind, names in kinds.items():
            counts.update((kind, name) for name in names)
    return counts


def load_source_mentions(output_dir: Path, wanted: set[str]) -> dict[str, str]:
    texts = {}
    for filename in RAW_CACHES:
        with (output_dir / filename).open(encoding="utf-8") as handle:
            for line in handle:
                item = json.loads(line)
                if item["doc_id"] in wanted:
                    texts[item["doc_id"]] = " " + " ".join(re.findall(
                        r"[a-z0-9]+", unicodedata.normalize("NFKC", item["text"]).casefold())) + " "
    return texts


def load_trial_interventions(path: Path) -> dict[str, str]:
    """Keep the registered interventions separate from background drug mentions."""
    interventions = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            names = record.get("registered_interventions") or []
            interventions[record["doc_id"]] = " " + " ".join(re.findall(
                r"[a-z0-9]+", unicodedata.normalize("NFKC", " ".join(names)).casefold())) + " "
    return interventions


def mentioned(kind: str, canonical: str, source_text: str) -> bool:
    variants = [canonical] + [alias for alias, target in ALIASES.get(kind, {}).items() if target == canonical]
    return any(" " + variant + " " in source_text for variant in variants)


def score_pair(a: dict, b: dict, frequency: dict, total: int) -> tuple[float, dict] | None:
    shared = {kind: sorted(a.get(kind, set()) & b.get(kind, set()))
              for kind in ("compound", "cancer_type", "pathway", "gene")}
    specific_compounds = [name for name in shared["compound"] if name not in GENERIC_COMPOUNDS]
    if not specific_compounds or not (shared["cancer_type"] or shared["pathway"]):
        return None
    def rarity(kind: str, name: str) -> float:
        return math.log1p(total / (1 + frequency.get((kind, name), 0)))
    compound = max(rarity("compound", name) for name in specific_compounds)
    cancer = max((rarity("cancer_type", name) for name in shared["cancer_type"]), default=0)
    pathway = max((rarity("pathway", name) for name in shared["pathway"]), default=0)
    gene = max((rarity("gene", name) for name in shared["gene"]), default=0)
    rank = 5 * compound + 2 * cancer + 2 * pathway + gene
    if shared["cancer_type"] and shared["pathway"]:
        rank += 5
    return round(rank, 3), shared


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("work/cancer_pipeline.db"))
    parser.add_argument("--output", type=Path, default=Path("work/enrichment/ranked_links.sqlite"))
    parser.add_argument("--report", type=Path, default=Path("work/enrichment/link_report.json"))
    parser.add_argument("--source-cache-dir", type=Path, default=Path("work/cancer_output"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    entities = load_entities(source)
    frequency = document_frequency(entities)
    source_texts = load_source_mentions(args.source_cache_dir, set(entities))
    trial_interventions = load_trial_interventions(args.source_cache_dir / "kg_trials.jsonl")
    output = sqlite3.connect(args.output)
    output.executescript("""
        DROP TABLE IF EXISTS ranked_links;
        CREATE TABLE ranked_links (
            doc_id_a TEXT NOT NULL, source_a TEXT NOT NULL,
            doc_id_b TEXT NOT NULL, source_b TEXT NOT NULL,
            rank_score REAL NOT NULL, shared_entities TEXT NOT NULL,
            compound_source_mentions INTEGER NOT NULL,
            context_source_mentions INTEGER NOT NULL,
            relationship_type TEXT NOT NULL,
            PRIMARY KEY (doc_id_a, doc_id_b)
        );
        CREATE INDEX ranked_links_score ON ranked_links(rank_score DESC);
    """)
    seen = kept = filtered = 0
    batch = []
    for doc_a, src_a, doc_b, src_b in source.execute(
            "SELECT doc_id_a, source_a, doc_id_b, source_b FROM crossref"):
        seen += 1
        result = score_pair(entities.get(doc_a, {}), entities.get(doc_b, {}), frequency, len(entities))
        if result is None:
            filtered += 1
            continue
        score, shared = result
        specific = [name for name in shared["compound"] if name not in GENERIC_COMPOUNDS]
        source_mentions = max((int(mentioned("compound", name, source_texts.get(doc_a, ""))) +
                               int(mentioned("compound", name, source_texts.get(doc_b, "")))
                               for name in specific), default=0)
        context_mentions = max((int(mentioned(kind, name, source_texts.get(doc_a, ""))) +
                                int(mentioned(kind, name, source_texts.get(doc_b, "")))
                                for kind in ("cancer_type", "pathway") for name in shared[kind]), default=0)
        if source_mentions < 2:
            score = round(score - (2 - source_mentions) * 12, 3)
        if context_mentions < 2:
            score = round(score - (2 - context_mentions) * 8, 3)
        relationship = "candidate"
        trial_id = doc_a if src_a == "trials" else doc_b if src_b == "trials" else None
        if trial_id:
            registered = trial_interventions.get(trial_id, "")
            if not registered.strip():
                relationship = "trial_role_unknown"
                score = round(score - 20, 3)
            elif not any(mentioned("compound", name, registered) for name in specific):
                relationship = "background_mention_only"
                score = round(score - 35, 3)
        if {src_a, src_b} == {"pubmed", "trials"}:
            paper_id = doc_a if src_a == "pubmed" else doc_b
            if trial_id.removeprefix("trial_").casefold() in source_texts.get(paper_id, ""):
                relationship = "explicit_registry_match"
                score = round(score - 30, 3)
        batch.append((doc_a, src_a, doc_b, src_b, score, json.dumps(shared),
                      source_mentions, context_mentions, relationship))
        kept += 1
        if len(batch) >= 2000:
            output.executemany("INSERT INTO ranked_links VALUES (?,?,?,?,?,?,?,?,?)", batch)
            output.commit()
            batch.clear()
    if batch:
        output.executemany("INSERT INTO ranked_links VALUES (?,?,?,?,?,?,?,?,?)", batch)
    output.commit()
    top = [{"doc_id_a": row[0], "source_a": row[1], "doc_id_b": row[2],
            "source_b": row[3], "rank_score": row[4], "shared": json.loads(row[5]),
            "compound_source_mentions": row[6], "context_source_mentions": row[7],
            "relationship_type": row[8]}
           for row in output.execute("SELECT * FROM ranked_links ORDER BY rank_score DESC LIMIT 20")]
    report = {
        "input_links": seen, "ranked_links": kept, "filtered_generic_or_no_specific_match": filtered,
        "alias_counts": {kind: len(names) for kind, names in ALIASES.items()},
        "source_mention_distribution": dict(output.execute(
            "SELECT compound_source_mentions, COUNT(*) FROM ranked_links GROUP BY 1").fetchall()),
        "context_mention_distribution": dict(output.execute(
            "SELECT context_source_mentions, COUNT(*) FROM ranked_links GROUP BY 1").fetchall()),
        "relationship_types": dict(output.execute(
            "SELECT relationship_type, COUNT(*) FROM ranked_links GROUP BY 1").fetchall()),
        "score_meaning": "Rarity-weighted review priority, not calibrated confidence or novelty",
        "top_links": top,
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "top_links"}, indent=2))
    source.close()
    output.close()


if __name__ == "__main__":
    main()
