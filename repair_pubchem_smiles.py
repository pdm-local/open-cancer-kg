"""Fill missing SMILES on the existing PubChem KG records from PubChem CID data."""

import argparse
import json
import os
import time
from pathlib import Path

import requests


def main(path: Path) -> None:
    records = [json.loads(line) for line in path.open(encoding="utf-8")]
    session = requests.Session()
    fixed = 0
    for rec in records:
        if rec.get("pubchem_smiles"):
            continue
        cid = rec["doc_id"].removeprefix("pubchem_")
        url = f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/{cid}/property/CanonicalSMILES,IsomericSMILES/JSON"
        for attempt in range(4):
            try:
                response = session.get(url, timeout=20)
                response.raise_for_status()
                prop = response.json()["PropertyTable"]["Properties"][0]
                smiles = (prop.get("SMILES") or prop.get("ConnectivitySMILES")
                          or prop.get("CanonicalSMILES") or prop.get("IsomericSMILES"))
                if smiles:
                    rec["pubchem_smiles"] = smiles
                    fixed += 1
                break
            except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
                print(f"CID {cid} attempt {attempt + 1}: {exc}", flush=True)
                time.sleep(2 ** attempt)
        time.sleep(0.2)

    temp = path.with_suffix(".jsonl.smiles.tmp")
    backup = path.with_suffix(".jsonl.before-smiles")
    with temp.open("w", encoding="utf-8") as target:
        for rec in records:
            target.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if not backup.exists():
        os.link(path, backup)
    os.replace(temp, path)
    print(f"Filled SMILES for {fixed}/{len(records)} compounds; backup {backup}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=Path("work/cancer_output/kg_pubchem.jsonl"))
    args = parser.parse_args()
    main(args.path)
