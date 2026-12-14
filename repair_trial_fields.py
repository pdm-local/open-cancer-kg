"""Refresh registered trial fields in an existing OCKG run.

Run from the repository root with the project venv. The original KG file is
hard-linked as a backup before the updated file is installed.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests


def registered_fields(text: str) -> dict:
    lines = text.splitlines()
    status_phase = next((x for x in lines if x.startswith("Status: ")), "")
    intervention_line = next((x for x in lines if x.startswith("Interventions: ")), "")
    status, _, phase = status_phase.removeprefix("Status: ").partition(" | Phase: ")
    interventions = intervention_line.removeprefix("Interventions: ")
    return {
        "registration_status": status.strip(),
        "registered_phase": phase.strip(),
        "registered_interventions": [x.strip() for x in interventions.split("; ") if x.strip()],
    }


def main(work: Path) -> None:
    work = work.resolve()
    os.chdir(work)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    output = work / "cancer_output"
    kg = output / "kg_trials.jsonl"
    fresh_cache = output / "raw_cache_trials_20000_v2.jsonl"
    field_cache = output / "trial_registered_fields.jsonl"
    fresh = {}
    old_ids = set()
    with kg.open(encoding="utf-8") as source:
        for line in source:
            old_ids.add(json.loads(line)["doc_id"])
    if fresh_cache.exists():
        with fresh_cache.open(encoding="utf-8") as cache:
            for line in cache:
                item = json.loads(line)
                if item["doc_id"] in old_ids:
                    fresh[item["doc_id"]] = registered_fields(item["text"])
    if field_cache.exists():
        with field_cache.open(encoding="utf-8") as cache:
            for line in cache:
                item = json.loads(line)
                fresh[item["doc_id"]] = item["fields"]

    missing = sorted(doc_id for doc_id in old_ids
                     if not fresh.get(doc_id, {}).get("registered_study_type"))
    print(f"Need registry fields for {len(missing)} IDs", flush=True)
    with field_cache.open("a", encoding="utf-8") as cache:
        for offset in range(0, len(missing), 100):
            batch = missing[offset:offset + 100]
            for attempt in range(4):
                try:
                    response = requests.get(
                        "https://clinicaltrials.gov/api/v2/studies",
                        params={
                            "filter.ids": ",".join(x.removeprefix("trial_") for x in batch),
                            "pageSize": 100,
                            "fields": "NCTId,Phase,InterventionName,InterventionType,OverallStatus,StudyType,HasResults",
                        }, timeout=30,
                    )
                    response.raise_for_status()
                    studies = response.json().get("studies", [])
                    break
                except (requests.RequestException, ValueError) as exc:
                    print(f"Batch {offset // 100 + 1} attempt {attempt + 1}: {exc}", flush=True)
                    time.sleep(2 ** attempt)
            else:
                raise RuntimeError(f"Registry batch failed: {batch[0]} to {batch[-1]}")
            for study in studies:
                proto = study["protocolSection"]
                doc_id = "trial_" + proto["identificationModule"]["nctId"]
                fields = {
                    "registration_status": proto.get("statusModule", {}).get("overallStatus", ""),
                    "registered_phase": "; ".join(proto.get("designModule", {}).get("phases", [])),
                    "registered_interventions": [
                        f"{i['name']} ({i['type']})" if i.get("type") else i["name"]
                        for i in proto.get("armsInterventionsModule", {}).get("interventions", [])
                        if i.get("name")
                    ],
                    "registered_study_type": proto.get("designModule", {}).get("studyType", ""),
                    "registry_has_results": bool(study.get("hasResults", False)),
                }
                fresh[doc_id] = fields
                cache.write(json.dumps({"doc_id": doc_id, "fields": fields}) + "\n")
            cache.flush()
            print(f"Registry fields: {len(fresh)}/{len(old_ids)} IDs", flush=True)

    matched = len(old_ids & fresh.keys())
    print(f"Matched {matched}/{len(old_ids)} existing IDs", flush=True)
    if len(old_ids) == 0 or matched / len(old_ids) < 0.995:
        raise RuntimeError("Trial ID coverage below 99.5%; original KG left untouched")

    temp = kg.with_suffix(".jsonl.trial-fields.tmp")
    backup = kg.with_suffix(".jsonl.before-trial-fields")
    if backup.exists():
        backup = kg.with_suffix(".jsonl.before-study-type")
    changed = 0
    with kg.open(encoding="utf-8") as source, temp.open("w", encoding="utf-8") as target:
        for line in source:
            rec = json.loads(line)
            fields = fresh.get(rec["doc_id"])
            if fields:
                rec.update(fields)
                rec["source_url"] = "https://clinicaltrials.gov/study/" + rec["doc_id"].removeprefix("trial_")
                changed += 1
                target.write(json.dumps(rec, ensure_ascii=False) + "\n")
            else:
                target.write(line)
    if not backup.exists():
        os.link(kg, backup)
    os.replace(temp, kg)
    print(f"Updated {changed} records; backup: {backup}; registry cache: {field_cache}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path(__file__).resolve().parent / "work")
    args = parser.parse_args()
    main(args.work)
