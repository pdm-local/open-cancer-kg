"""Remove unsupported follow-up and trial outcome claims from an existing run."""

import argparse
import json
import os
from pathlib import Path


def sanitize(output_dir: Path) -> None:
    for path in sorted(output_dir.glob("kg_*.jsonl")):
        backup = path.with_suffix(".jsonl.before-claim-sanitization")
        temp = path.with_suffix(".jsonl.claims.tmp")
        changed = 0
        with path.open(encoding="utf-8") as source, temp.open("w", encoding="utf-8") as target:
            for line in source:
                rec = json.loads(line)
                result = rec.get("experimental_result")
                if isinstance(result, dict):
                    original = dict(result)
                    result["followed_up"] = None
                    if rec.get("source") == "trials":
                        result["effect"] = None
                        result["outcome"] = "inconclusive"
                    changed += result != original
                target.write(json.dumps(rec, ensure_ascii=False) + "\n" if isinstance(result, dict) else line)
        if not backup.exists():
            os.link(path, backup)
        os.replace(temp, path)
        print(f"{path.name}: changed {changed} records; backup {backup}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, nargs="?", default=Path("work/cancer_output"))
    args = parser.parse_args()
    sanitize(args.output_dir)
