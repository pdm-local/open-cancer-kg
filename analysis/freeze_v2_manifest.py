"""Hash the existing local v2 snapshot without running or changing the pipeline."""

import hashlib
import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = [
    "pipeline.py", "query.py", "run_all.sh", "requirements.txt",
    "audit_outputs.py", "audit_enrichment.py", "rank_links.py", "link_sample.py",
    "accuracy_sample.py", "trial_results.py", "fulltext_evidence.py",
    "fulltext_oai.py", "fulltext_pilot.py", "verify_fulltext_ids.py",
    "review_fulltext_links.py", "enriched_query.py", "refresh_trial_cache.py",
    "repair_trial_fields.py", "repair_pubchem_smiles.py",
    "sanitize_unverifiable_claims.py", "run_fulltext_enrichment.sh",
    "run_fulltext_oai.sh", "analysis/paper_numbers.py",
    "analysis/freeze_v2_manifest.py",
]
ARTIFACTS = [
    "work/cancer_output/raw_cache_pubmed_50000.jsonl",
    "work/cancer_output/raw_cache_trials_20000.jsonl",
    "work/cancer_output/raw_cache_pubchem_100.jsonl",
    "work/cancer_output/raw_cache_pubchem_10000.jsonl",
    "work/cancer_output/kg_pubmed.jsonl",
    "work/cancer_output/kg_trials.jsonl",
    "work/cancer_output/kg_pubchem.jsonl",
    "work/cancer_output/trial_registered_fields.jsonl",
    "work/cancer_pipeline.db", "work/enrichment/ranked_links.sqlite",
    "work/enrichment/trial_results.jsonl",
    "work/enrichment/fulltext_evidence.jsonl",
    "work/output_audit.json", "work/enrichment/enrichment_audit.json",
    "work/enrichment/link_report.json",
    "work/enrichment/fulltext_identity_report.json",
    "work/enrichment/fulltext_link_review_report.json",
]


def metadata(relative: str) -> dict:
    path = ROOT / relative
    if not path.is_file():
        return {"present": False}
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    stat = path.stat()
    return {
        "present": True,
        "bytes": stat.st_size,
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "sha256": digest.hexdigest(),
    }


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def candidate_universe() -> dict:
    ranked = sqlite3.connect(
        f"file:{ROOT / 'work/enrichment/ranked_links.sqlite'}?mode=ro", uri=True
    )
    graph = sqlite3.connect(
        f"file:{ROOT / 'work/cancer_pipeline.db'}?mode=ro", uri=True
    )
    pairs = {
        f"{a}:{b}": n for a, b, n in ranked.execute(
            "SELECT source_a, source_b, COUNT(*) FROM ranked_links GROUP BY 1,2"
        )
    }
    relationships = {
        name: n for name, n in ranked.execute(
            "SELECT relationship_type, COUNT(*) FROM ranked_links GROUP BY 1"
        )
    }
    result = {
        "database": "work/enrichment/ranked_links.sqlite",
        "table": "ranked_links",
        "all_ranked_cross_source_pairs": sum(pairs.values()),
        "source_pairs": pairs,
        "pipeline_relationship_types": relationships,
        "source_table": "work/cancer_pipeline.db: crossref",
        "source_crossref_pairs": graph.execute("SELECT COUNT(*) FROM crossref").fetchone()[0],
        "uniqueness": "ranked_links primary key (doc_id_a, doc_id_b)",
    }
    ranked.close()
    graph.close()
    return result


def main() -> None:
    manifest = {
        "snapshot_created_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "Local v2 work/ snapshot, distinct from released OCKG v1.0",
        "base_commit": git("rev-parse", "HEAD"),
        "working_tree_status_before_manifest": git("status", "--short"),
        "code": {name: metadata(name) for name in CODE},
        "artifacts": {name: metadata(name) for name in ARTIFACTS},
        "source_retrieval_utc_from_logs": {
            "pubmed_primary_cache": "2026-11-09 21:05:21 UTC",
            "trials_primary_cache": "2026-11-13 22:59:56 UTC",
            "pubchem_10000_cache": "2026-11-16 11:53:00 UTC",
            "note": "These are log timestamps for original cache saves, not a verified retrieval time for each record. Later repairs may have changed cache bytes.",
        },
        "configured_defaults_in_current_code": {
            "extraction_model": "qwen3.6:35b",
            "embedding_model": "qwen3-embedding:4b",
            "extraction_prompt": "pipeline.py: EXTRACTION_SYSTEM and extract_cancer_record",
            "qa_prompt": "pipeline.py: QA_SYSTEM (QA files are outside the evaluated link universe)",
            "fulltext_prompt": "fulltext_evidence.py (see hashed code)",
            "ranking": "rank_links.py: ALIASES, GENERIC_COMPOUNDS, score_pair, main",
            "rank_weights": "5*max compound rarity + 2*max cancer rarity + 2*max pathway rarity + max gene rarity; +5 if cancer and pathway both shared",
            "rarity": "log1p(total indexed documents / (1 + entity document frequency))",
            "rank_penalties": "12 per missing source compound mention, 8 per missing context mention, 20 unknown trial intervention, 35 background-only trial drug, 30 explicit registry match",
            "original_crossref": "pipeline.py: run_crossref",
            "note": "Code hashes freeze these definitions; exact per-record model version and historical code state were not recorded in the artifacts.",
        },
        "candidate_universe": candidate_universe(),
        "identity_check": "Saved work/enrichment/fulltext_identity_report.json reports 740/740 PMID-PMCID pairs verified; external check not repeated for this freeze.",
        "limitations": [
            "Released v1.0 files are not present locally and are not hashed by this manifest.",
            "Local work/ includes repaired and incremental outputs; a single historical code commit cannot be assigned to every artifact.",
            "No model weights, Ollama build/digest, API response snapshots, or per-record source retrieval timestamps are frozen here.",
            "Hashing a live SQLite file is only stable if no concurrent process writes to it; run with pipeline stopped.",
        ],
    }
    output = ROOT / "analysis/v2_manifest.json"
    output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
