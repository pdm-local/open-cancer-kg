"""Create a reproducible source-comparison sample for the completed KG.

Checks exact/normalized mentions and numbers. A pass is a consistency check,
not a clinical or scientific correctness verdict.
"""

import argparse
import collections
import json
import random
import re
import unicodedata
from pathlib import Path

SOURCE_FILES = {
    "pubmed": "raw_cache_pubmed_50000.jsonl",
    "trials": "raw_cache_trials_20000.jsonl",
    "pubchem": "raw_cache_pubchem_100.jsonl",
}
ENTITY_FIELDS = ("cancer_types", "pathways_mentioned", "compounds", "genes_proteins")
NUMBERS = re.compile(r"(?<![\w.\-])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
STOP = {"the", "and", "for", "with", "from", "that", "this", "were", "was", "are", "has", "have", "into", "their", "which", "study", "cancer", "tumor", "cells", "patients", "treatment", "results"}


def norm(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[a-z0-9]+", value))


def tokens(value: str) -> set[str]:
    return {word for word in norm(value).split() if len(word) > 2 and word not in STOP}


def sample_kg(path: Path, count: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    sample = []
    with path.open(encoding="utf-8") as handle:
        for seen, line in enumerate(handle, 1):
            record = json.loads(line)
            record.pop("embedding", None)
            record.pop("embed_string", None)
            if len(sample) < count:
                sample.append(record)
            else:
                place = rng.randrange(seen)
                if place < count:
                    sample[place] = record
    return sample


def source_texts(path: Path, wanted: set[str]) -> dict[str, str]:
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            item = json.loads(line)
            if item["doc_id"] in wanted:
                found[item["doc_id"]] = item["text"]
    return found


def numerical_claims(text: str) -> set[str]:
    return {x.replace(",", "") for x in NUMBERS.findall(text)}


def sentence_overlap(summary: str, source: str) -> list[dict]:
    source_sentences = [tokens(s) for s in re.split(r"(?<=[.!?])\s+|\n+", source)]
    result = []
    for sentence in re.split(r"(?<=[.!?])\s+", summary):
        words = tokens(sentence)
        if not words:
            continue
        best = max((len(words & candidate) / len(words) for candidate in source_sentences), default=0)
        result.append({"sentence": sentence, "best_source_token_recall": round(best, 3)})
    return result


def check(record: dict, source: str | None) -> dict:
    source = source or ""
    source_norm = norm(source)
    missing_entities = {}
    for field in ENTITY_FIELDS:
        values = [x for x in (record.get(field) or []) if isinstance(x, str) and x.strip()]
        missing = [x for x in values if norm(x) and norm(x) not in source_norm]
        if missing:
            missing_entities[field] = missing
    summary = str(record.get("summary") or "")
    effect = (record.get("experimental_result") or {}).get("effect")
    asserted_numbers = numerical_claims(summary + " " + str(effect or ""))
    missing_numbers = sorted(asserted_numbers - numerical_claims(source))
    overlap = sentence_overlap(summary, source)
    flags = []
    if not source:
        flags.append("source_cache_missing")
    if missing_entities:
        flags.append("entity_name_not_in_source_text")
    if missing_numbers:
        flags.append("number_not_in_source_text")
    if any(x["best_source_token_recall"] < 0.25 for x in overlap):
        flags.append("summary_sentence_low_lexical_support")
    if record.get("source") == "trials" and effect:
        flags.append("trial_effect_from_registration")
    return {
        "doc_id": record["doc_id"], "source": record["source"],
        "source_url": record.get("source_url") or (
            "https://pubmed.ncbi.nlm.nih.gov/" + record["doc_id"].removeprefix("pubmed_") + "/"
            if record["source"] == "pubmed" else None),
        "title": record.get("title"),
        "generated_summary": summary,
        "generated_effect": effect,
        "flags": flags,
        "missing_lexical_entity_names": missing_entities,
        "numbers_not_in_source_text": missing_numbers,
        "summary_sentence_overlap": overlap,
        "verification_status": "needs_source_review",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("work/cancer_output"))
    parser.add_argument("--report-dir", type=Path, default=Path("work/enrichment"))
    parser.add_argument("--per-source", type=int, default=40)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    checked = []
    for source, cache in SOURCE_FILES.items():
        records = sample_kg(args.output_dir / f"kg_{source}.jsonl", args.per_source, args.seed)
        texts = source_texts(args.output_dir / cache, {r["doc_id"] for r in records})
        checked.extend(check(record, texts.get(record["doc_id"])) for record in records)
    counts = collections.Counter(flag for item in checked for flag in item["flags"])
    report = {
        "sample_size": len(checked),
        "per_source": dict(collections.Counter(item["source"] for item in checked)),
        "flags": dict(counts),
        "interpretation": "Automated source-consistency screen only; flagged records require review and unflagged records are not proven correct.",
    }
    (args.report_dir / "accuracy_sample.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in checked), encoding="utf-8")
    (args.report_dir / "accuracy_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
