"""Sample source-linked evidence passages from papers available through PMC BioC.

This is a local pilot. It leaves the main KG untouched and never publishes paper text.
Usage: work/venv/bin/python fulltext_pilot.py --limit 10
"""

import argparse
import json
import random
import re
import time
from pathlib import Path

import requests

BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmid}/unicode"
BODY_SECTIONS = {"INTRO", "METHODS", "RESULTS", "DISCUSS", "CONCL", "CASE", "OTHER"}
EXCLUDED_HEADINGS = re.compile(r"references|acknowledg|funding|author contrib|supplement|competing interest|ethics|data availability", re.I)
RESULT_CUES = re.compile(r"\b(found|observed|increased|decreased|reduced|improved|significant|hazard ratio|confidence interval|response rate|survival|p\s*[<=>]|results?)\b", re.I)


class RateLimited(Exception):
    """The public service asked us to stop for now."""


def sample_records(path: Path, seed: int, research_only: bool = False) -> list[dict]:
    # Reservoir ordering gives the same reproducible sample without loading embeddings.
    rng = random.Random(seed)
    records = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            if research_only and record.get("document_type") != "research_paper":
                continue
            records.append({
                "doc_id": record["doc_id"],
                "title": record.get("title") or record.get("raw_title"),
                "document_type": record.get("document_type"),
                "entities": [str(x).lower() for key in ("cancer_types", "pathways_mentioned", "compounds", "genes_proteins")
                             for x in (record.get(key) or []) if isinstance(x, str) and len(x) >= 4],
            })
    rng.shuffle(records)
    return records


def fetch_article(session: requests.Session, pmid: str) -> dict | None:
    for retry in range(2):
        response = session.get(BIOC_URL.format(pmid=pmid), timeout=35)
        if response.status_code not in (429, 503):
            break
        if retry:
            raise RateLimited(f"BioC returned {response.status_code} twice")
        retry_after = response.headers.get("Retry-After", "0")
        wait = max(int(retry_after) if retry_after.isdigit() else 0, 15)
        print(f"{pmid}: service busy ({response.status_code}); waiting {wait}s", flush=True)
        time.sleep(wait)
    if response.status_code in (404, 204):
        return None
    response.raise_for_status()
    try:
        collection = response.json()
    except ValueError:
        return None
    if not isinstance(collection, list):
        return None
    for item in collection:
        for document in item.get("documents", []):
            if document.get("passages") and str(document.get("id", "")).startswith("PMC"):
                return document
    return None


def select_passages(document: dict, entities: list[str], count: int = 4) -> list[dict]:
    heading = ""
    candidates = []
    for passage in document.get("passages", []):
        infons = passage.get("infons") or {}
        section = str(infons.get("section_type") or "").upper()
        kind = str(infons.get("type") or "")
        content = " ".join(str(passage.get("text") or "").split())
        if "title" in kind or kind == "front":
            if section in BODY_SECTIONS:
                heading = content
            continue
        if section not in BODY_SECTIONS or kind not in ("paragraph", "table"):
            continue
        if len(content) < 120 or EXCLUDED_HEADINGS.search(heading):
            continue
        matches = [entity for entity in entities if entity in content.lower()]
        score = len(set(matches)) * 3 + min(len(RESULT_CUES.findall(content)), 3)
        if section in ("RESULTS", "DISCUSS", "CONCL"):
            score += 3
        if re.search(r"results|findings|outcome|efficacy|survival|response|in vivo|in vitro", heading, re.I):
            score += 6
        if heading.lower() == "introduction":
            score -= 5
        candidates.append({
            "section": section,
            "heading": heading,
            "offset": passage.get("offset"),
            "excerpt": content[:600],
            "score": score,
        })
    candidates.sort(key=lambda item: (-item["score"], item["offset"] or 0))
    selected = []
    heading_counts = {}
    for item in candidates:
        if heading_counts.get(item["heading"], 0) >= 2:
            continue
        selected.append(item)
        heading_counts[item["heading"]] = heading_counts.get(item["heading"], 0) + 1
        if len(selected) == count:
            break
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kg", type=Path, default=Path("work/cancer_output/kg_pubmed.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("work/fulltext_pilot.jsonl"))
    parser.add_argument("--limit", type=int, default=10, help="Number of accessible papers to collect")
    parser.add_argument("--max-attempts", type=int, default=40)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--research-only", action="store_true", help="Sample only records labeled original research")
    args = parser.parse_args()
    if args.limit < 1 or args.max_attempts < args.limit:
        parser.error("limit must be positive and max-attempts must be at least limit")
    session = requests.Session()
    session.headers.update({"User-Agent": "OCKG-fulltext-evidence-pilot/0.1 (research; contact via repository)"})
    collected = 0
    attempted = 0
    unavailable = 0
    errors = 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as output:
        for record in sample_records(args.kg, args.seed, args.research_only):
            if collected >= args.limit or attempted >= args.max_attempts:
                break
            attempted += 1
            pmid = record["doc_id"].removeprefix("pubmed_")
            try:
                document = fetch_article(session, pmid)
            except RateLimited as exc:
                print(f"Stopping early: {exc}", flush=True)
                break
            except requests.RequestException as exc:
                errors += 1
                print(f"{pmid}: fetch error: {exc}", flush=True)
                time.sleep(1)
                continue
            time.sleep(2.0)  # Be conservative with the public text-mining service.
            if document is None:
                unavailable += 1
                continue
            passages = select_passages(document, record["entities"])
            if not passages:
                unavailable += 1
                continue
            pmcid = document["id"]
            payload = {
                "doc_id": record["doc_id"],
                "title": record["title"],
                "document_type": record["document_type"],
                "pmcid": pmcid,
                "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/" + pmcid + "/",
                "license": ((document.get("infons") or {}).get("license") or
                            ((document.get("passages") or [{}])[0].get("infons") or {}).get("license")),
                "passages": passages,
            }
            output.write(json.dumps(payload, ensure_ascii=False) + "\n")
            output.flush()
            collected += 1
            print(f"{pmid}: {pmcid}, {len(passages)} passages", flush=True)
    print(f"collected={collected} attempted={attempted} unavailable={unavailable} errors={errors} output={args.output}")


if __name__ == "__main__":
    main()
