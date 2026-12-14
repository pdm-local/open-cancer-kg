"""Put corrected registry phase/interventions into the existing raw trial cache."""

import json
import os
import re
from pathlib import Path

import requests

from repair_trial_fields import registered_fields


def main() -> None:
    output = Path("work/cancer_output")
    source = output / "raw_cache_trials_20000.jsonl"
    fresh = {}
    newer = output / "raw_cache_trials_20000_v2.jsonl"
    for line in newer.open(encoding="utf-8"):
        item = json.loads(line)
        fresh[item["doc_id"]] = registered_fields(item["text"])
    for line in (output / "trial_registered_fields.jsonl").open(encoding="utf-8"):
        item = json.loads(line)
        fresh[item["doc_id"]] = item["fields"]

    cache_ids = {json.loads(line)["doc_id"] for line in source.open(encoding="utf-8")}
    missing = sorted(cache_ids - fresh.keys())
    if missing:
        response = requests.get(
            "https://clinicaltrials.gov/api/v2/studies",
            params={"filter.ids": ",".join(x.removeprefix("trial_") for x in missing),
                    "pageSize": 100,
                    "fields": "NCTId,Phase,InterventionName,InterventionType,OverallStatus"},
            timeout=30,
        )
        response.raise_for_status()
        for study in response.json().get("studies", []):
            p = study["protocolSection"]
            fresh["trial_" + p["identificationModule"]["nctId"]] = {
                "registration_status": p.get("statusModule", {}).get("overallStatus", ""),
                "registered_phase": "; ".join(p.get("designModule", {}).get("phases", [])),
                "registered_interventions": [
                    f"{i['name']} ({i['type']})" if i.get("type") else i["name"]
                    for i in p.get("armsInterventionsModule", {}).get("interventions", []) if i.get("name")
                ],
            }
    if not cache_ids <= fresh.keys():
        raise RuntimeError(f"Registry fields missing for {len(cache_ids - fresh.keys())} cached trials")

    temp = source.with_suffix(".jsonl.registry.tmp")
    backup = source.with_suffix(".jsonl.before-registry-fields")
    with source.open(encoding="utf-8") as old, temp.open("w", encoding="utf-8") as new:
        for line in old:
            item = json.loads(line)
            fields = fresh[item["doc_id"]]
            text = item["text"]
            status_phase = f"Status: {fields['registration_status']} | Phase: {fields['registered_phase']}"
            study_type = (f"Study type: {fields.get('registered_study_type', '')} | "
                          f"Results posted: {str(bool(fields.get('registry_has_results'))).lower()}")
            interventions = "Interventions: " + "; ".join(fields["registered_interventions"])
            text, n1 = re.subn(r"^Status: .*? \| Phase: .*?$", lambda _: status_phase,
                               text, count=1, flags=re.MULTILINE)
            text, n2 = re.subn(r"^Interventions: .*?$", lambda _: interventions,
                               text, count=1, flags=re.MULTILINE)
            if n1 != 1 or n2 != 1:
                raise RuntimeError(f"Unexpected raw trial format for {item['doc_id']}")
            if re.search(r"^Study type: ", text, flags=re.MULTILINE):
                text = re.sub(r"^Study type: .*?$", lambda _: study_type,
                              text, count=1, flags=re.MULTILINE)
            else:
                text = text.replace(status_phase + "\n", status_phase + "\n" + study_type + "\n", 1)
            item["text"] = text
            new.write(json.dumps(item, ensure_ascii=False) + "\n")
    if not backup.exists():
        os.link(source, backup)
    os.replace(temp, source)
    print(f"Updated raw cache for {len(cache_ids)} trial IDs; backup {backup}")


if __name__ == "__main__":
    main()
