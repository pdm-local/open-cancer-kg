"""Fetch posted ClinicalTrials.gov result tables for trials in the local KG.

Stores registry data separately from protocol-derived KG claims. No efficacy
label is inferred from a posted result table.
"""

import argparse
import json
import time
from pathlib import Path

import requests

API = "https://clinicaltrials.gov/api/v2/studies"


def posted_ids(kg_path: Path) -> list[str]:
    ids = []
    with kg_path.open(encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            if record.get("registry_has_results") is True:
                ids.append(record["doc_id"].removeprefix("trial_"))
    return sorted(set(ids))


def saved_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(encoding="utf-8") as handle:
        return {json.loads(line)["nct_id"] for line in handle if line.strip()}


def fetch_batch(session: requests.Session, ids: list[str]) -> list[dict]:
    for attempt in range(5):
        try:
            response = session.get(API, params={
                "format": "json", "pageSize": len(ids), "filter.ids": ",".join(ids),
            }, timeout=90)
            if response.status_code in (429, 500, 502, 503, 504):
                wait = min(60, 3 * 2 ** attempt)
                print(f"Registry busy ({response.status_code}); retry in {wait}s", flush=True)
                time.sleep(wait)
                continue
            response.raise_for_status()
            data = response.json()
            return data.get("studies", [])
        except (requests.RequestException, ValueError) as exc:
            if attempt == 4:
                raise RuntimeError(f"Could not fetch {ids[0]}..{ids[-1]}: {exc}") from exc
            time.sleep(min(60, 3 * 2 ** attempt))
    raise RuntimeError(f"Registry remained busy for {ids[0]}..{ids[-1]}")


def parse_result(study: dict) -> dict | None:
    nct_id = (study.get("protocolSection") or {}).get("identificationModule", {}).get("nctId")
    results = study.get("resultsSection")
    if not nct_id or not results:
        return None
    module = results.get("outcomeMeasuresModule") or {}
    measures = module.get("outcomeMeasures") or []
    return {
        "nct_id": nct_id,
        "doc_id": "trial_" + nct_id,
        "source_url": "https://clinicaltrials.gov/study/" + nct_id + "?tab=results",
        "has_posted_results": bool(study.get("hasResults")),
        "primary_outcome_count": sum(m.get("type") == "PRIMARY" for m in measures),
        "outcome_measure_count": len(measures),
        "results_section": results,
        "interpretation": None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kg", type=Path, default=Path("work/cancer_output/kg_trials.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("work/enrichment/trial_results.jsonl"))
    parser.add_argument("--limit", type=int, default=None, help="Process a small pilot first")
    parser.add_argument("--batch-size", type=int, default=25)
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 100:
        parser.error("batch-size must be 1..100")
    expected = posted_ids(args.kg)
    if args.limit is not None:
        expected = expected[:args.limit]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    done = saved_ids(args.output)
    todo = [nct_id for nct_id in expected if nct_id not in done]
    print(f"expected={len(expected)} already_saved={len(done & set(expected))} remaining={len(todo)}", flush=True)
    session = requests.Session()
    session.headers.update({"User-Agent": "OCKG-results-ingestion/0.1 (research; contact via repository)"})
    missed = []
    with args.output.open("a", encoding="utf-8") as output:
        for start in range(0, len(todo), args.batch_size):
            batch = todo[start:start + args.batch_size]
            studies = fetch_batch(session, batch)
            found = set()
            for study in studies:
                result = parse_result(study)
                if result and result["nct_id"] in batch:
                    output.write(json.dumps(result, ensure_ascii=False) + "\n")
                    found.add(result["nct_id"])
            output.flush()
            missed.extend(set(batch) - found)
            print(f"checked={len(done & set(expected)) + start + len(batch)} / {len(expected)} "
                  f"missing={len(missed)}", flush=True)
            time.sleep(0.5)
    missing_path = args.output.with_name("trial_results_missing.json")
    missing_path.write_text(json.dumps(sorted(missed), indent=2) + "\n", encoding="utf-8")
    print(f"complete: saved={len(saved_ids(args.output) & set(expected))}/{len(expected)} missing={len(missed)}")
    if missed:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
