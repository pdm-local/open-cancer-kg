"""Make a diverse, source-review queue from the development reranker output."""

import argparse
import collections
import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def choose(rows, limit: int, per_paper: int, per_trial: int) -> list[dict]:
    paper_counts = collections.Counter()
    trial_counts = collections.Counter()
    selected = []
    for row in rows:
        paper, trial = row[0], row[1]
        if paper_counts[paper] >= per_paper or trial_counts[trial] >= per_trial:
            continue
        selected.append({
            "queue_rank": len(selected) + 1,
            "doc_id_a": paper, "doc_id_b": trial,
            "base_score": row[2], "v2_score": row[3],
            "context_flags": json.loads(row[4]),
            "paper_url": f"https://pubmed.ncbi.nlm.nih.gov/{paper.removeprefix('pubmed_')}/",
            "trial_url": f"https://clinicaltrials.gov/study/{trial.removeprefix('trial_')}",
        })
        paper_counts[paper] += 1
        trial_counts[trial] += 1
        if len(selected) == limit:
            break
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "work/enrichment/v2_ranked_links_r5.sqlite")
    parser.add_argument("--output", type=Path, default=ROOT / "work/enrichment/v2_review_queue.jsonl")
    parser.add_argument("--report", type=Path, default=ROOT / "work/enrichment/v2_review_queue_report.json")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--per-paper", type=int, default=2)
    parser.add_argument("--per-trial", type=int, default=2)
    args = parser.parse_args()
    if min(args.limit, args.per_paper, args.per_trial) < 1:
        parser.error("limits must be positive")
    if args.output.exists() or args.report.exists():
        raise SystemExit("Review queue output exists; refusing to overwrite")
    db = sqlite3.connect(f"file:{args.input}?mode=ro", uri=True)
    rows = db.execute(
        "SELECT doc_id_a,doc_id_b,base_score,v2_score,context_flags "
        "FROM v2_ranked_links ORDER BY v2_score DESC, doc_id_a, doc_id_b"
    )
    queue = choose(rows, args.limit, args.per_paper, args.per_trial)
    db.close()
    if len(queue) != args.limit:
        raise SystemExit(f"Only {len(queue)} links satisfied the diversity limits")
    report = {
        "input_db_sha256": sha256(args.input),
        "code_sha256": sha256(Path(__file__)),
        "queue_size": len(queue),
        "max_links_per_paper": args.per_paper,
        "max_links_per_trial": args.per_trial,
        "distinct_papers": len({item["doc_id_a"] for item in queue}),
        "distinct_trials": len({item["doc_id_b"] for item in queue}),
        "interpretation": "Diverse review queue, not validated paper-trial relevance.",
    }
    args.output.write_text("".join(json.dumps(item) + "\n" for item in queue))
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
