"""Read selected PMC paper passages and save only quote-verified observations.

Prioritizes PubMed records in ranked links. Output is separate from the main KG.
The LLM's quote must occur in the selected source passage, or the observation
is discarded. This validates attribution, not scientific truth.
"""

import argparse
import difflib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

import requests

from fulltext_pilot import select_passages

BIOC = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{ids}/unicode"
IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
SYSTEM = (
    "Read only the supplied paper body passages. Return JSON with a claims array. "
    "Each claim must be a directly reported observation in one passage, with "
    "passage_index (0-based), a concise observation, and evidence_quote copied "
    "EXACTLY from that passage. Give at most two claims. Do not infer clinical "
    "efficacy, future follow-up, or novelty. If no direct observation is present, "
    "return {\"claims\":[]}."
)


class SourceRateLimited(RuntimeError):
    """The source asked us to pause requests."""


def priority_ids(db_path: Path, limit: int) -> list[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    ids = []
    seen = set()
    for a, sa, b, sb in conn.execute(
            "SELECT doc_id_a,source_a,doc_id_b,source_b FROM ranked_links ORDER BY rank_score DESC"):
        for doc_id, source in ((a, sa), (b, sb)):
            if source == "pubmed" and doc_id not in seen:
                ids.append(doc_id)
                seen.add(doc_id)
                if len(ids) >= limit:
                    conn.close()
                    return ids
    conn.close()
    return ids


def records_for_ids(path: Path, ids: set[str]) -> dict[str, dict]:
    found = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            record = json.loads(line)
            if record["doc_id"] in ids:
                found[record["doc_id"]] = {
                    "doc_id": record["doc_id"], "title": record.get("raw_title") or record.get("title"),
                    "document_type": record.get("document_type"),
                    "entities": [x.lower() for field in ("cancer_types", "pathways_mentioned", "compounds", "genes_proteins")
                                 for x in (record.get(field) or []) if isinstance(x, str) and len(x) >= 4],
                }
    return found


def fetch_batch(session: requests.Session, pmids: list[str]) -> list[dict]:
    if not pmids:
        return []
    url = BIOC.format(ids=",".join(pmids))
    last_error = None
    for attempt in range(4):
        try:
            response = session.get(url, timeout=90)
            if response.status_code == 429:
                raise SourceRateLimited("BioC returned 429")
            if response.status_code in (500, 502, 503, 504):
                raise RuntimeError(f"BioC returned {response.status_code}")
            response.raise_for_status()
            if response.text.startswith("[Error] : No result can be found"):
                # The service rejects a whole multi-ID request when one article
                # is unavailable. Split it so available neighbors are retained.
                if len(pmids) == 1:
                    return []
                middle = len(pmids) // 2
                left = fetch_batch(session, pmids[:middle])
                time.sleep(0.4)
                return left + fetch_batch(session, pmids[middle:])
            payload = response.json()
            if not isinstance(payload, list):
                raise ValueError("BioC response was not a collection list")
            return [document for collection in payload if isinstance(collection, dict)
                    for document in collection.get("documents", [])]
        except SourceRateLimited:
            raise
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = exc
            if attempt == 3:
                break
            wait = 30 * 2 ** attempt
            print(f"BioC fetch failed ({exc}); waiting {wait}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"BioC batch failed after four tries: {last_error}")


def tidy(value: str) -> str:
    return " ".join(str(value).split())


def map_documents(documents: list[dict], records: dict[str, dict]) -> dict[str, dict]:
    mapped = {}
    titles = {doc_id: tidy(record["title"]).casefold() for doc_id, record in records.items()}
    for document in documents:
        passages = document.get("passages") or []
        if not passages:
            continue
        info = passages[0].get("infons") or {}
        pmid = info.get("article-id_pmid")
        doc_id = "pubmed_" + str(pmid) if pmid else None
        if doc_id not in records:
            paper_title = tidy(passages[0].get("text") or "").casefold()
            matches = [(difflib.SequenceMatcher(None, paper_title, title).ratio(), candidate)
                       for candidate, title in titles.items()]
            best = max(matches, default=(0, None))
            doc_id = best[1] if best[0] >= 0.9 else None
        if doc_id in records:
            mapped[doc_id] = document
    return mapped


def resolve_pmcid(session: requests.Session, document: dict, pmid: str) -> str | None:
    passages = document.get("passages") or []
    info = (passages[0].get("infons") or {}) if passages else {}
    for candidate in (document.get("id"), info.get("article-id_pmc")):
        value = str(candidate or "")
        if re.fullmatch(r"(?:PMC)?\d+", value):
            return value if value.startswith("PMC") else "PMC" + value
    response = session.get(IDCONV, params={"ids": pmid, "format": "json",
                                            "tool": "OCKG-enrichment"}, timeout=30)
    response.raise_for_status()
    for item in response.json().get("records", []):
        if str(item.get("pmid")) == pmid and re.fullmatch(r"PMC\d+", str(item.get("pmcid") or "")):
            return item["pmcid"]
    return None


def extract_claims(session: requests.Session, model: str, passages: list[dict]) -> tuple[list[dict], int]:
    payload = {
        "model": model, "system": SYSTEM, "stream": False, "think": False,
        "format": "json", "options": {"temperature": 0, "num_predict": 1200},
        "prompt": "Passages:\n" + "\n\n".join(
            f"[{i}] Heading: {p['heading']}\n{p['excerpt']}" for i, p in enumerate(passages)) +
            "\n\nReturn JSON now.",
    }
    response = session.post(os.getenv("OLLAMA_BASE", "http://localhost:11434") + "/api/generate",
                            json=payload, timeout=240)
    response.raise_for_status()
    parsed = json.loads(response.json().get("response") or "{}")
    candidates = parsed.get("claims", []) if isinstance(parsed, dict) else []
    accepted = []
    rejected = 0
    for claim in candidates[:2]:
        if not isinstance(claim, dict):
            rejected += 1
            continue
        index = claim.get("passage_index")
        quote = tidy(claim.get("evidence_quote") or "")
        observation = tidy(claim.get("observation") or "")
        if not isinstance(index, int) or index < 0 or index >= len(passages) or len(quote) < 20 or not observation:
            rejected += 1
            continue
        if quote not in tidy(passages[index]["excerpt"]):
            rejected += 1
            continue
        accepted.append({"observation": observation, "evidence_quote": quote,
                         "passage_index": index, "section": passages[index]["section"],
                         "offset": passages[index]["offset"]})
    return accepted, rejected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ranked-db", type=Path, default=Path("work/enrichment/ranked_links.sqlite"))
    parser.add_argument("--kg", type=Path, default=Path("work/cancer_output/kg_pubmed.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("work/enrichment/fulltext_evidence.jsonl"))
    parser.add_argument("--limit", type=int, default=200, help="Number of prioritized papers to attempt")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--model", default="qwen3.6:35b")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 20:
        parser.error("batch-size must be 1..20")
    ids = priority_ids(args.ranked_db, args.limit)
    records = records_for_ids(args.kg, set(ids))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(line)["doc_id"] for line in args.output.open(encoding="utf-8")} if args.output.exists() else set()
    to_try = [doc_id for doc_id in ids if doc_id in records
              and records[doc_id]["document_type"] == "research_paper" and doc_id not in done]
    http = requests.Session()
    llm = requests.Session()
    print(f"priority_papers={len(ids)} remaining={len(to_try)}", flush=True)
    saved = 0
    attempted = 0
    stopped_reason = None
    with args.output.open("a", encoding="utf-8") as output:
        for start in range(0, len(to_try), args.batch_size):
            batch = to_try[start:start + args.batch_size]
            try:
                documents = fetch_batch(http, [x.removeprefix("pubmed_") for x in batch])
            except Exception as exc:
                print(f"Stopping for source service: {exc}", flush=True)
                stopped_reason = str(exc)
                break
            attempted += len(batch)
            mapped = map_documents(documents, {x: records[x] for x in batch})
            for doc_id in batch:
                document = mapped.get(doc_id)
                if not document:
                    continue
                record = records[doc_id]
                passages = select_passages(document, record["entities"])
                if not passages:
                    continue
                try:
                    pmcid = resolve_pmcid(http, document, doc_id.removeprefix("pubmed_"))
                except requests.RequestException as exc:
                    print(f"{doc_id}: could not resolve PMC ID: {exc}", flush=True)
                    continue
                if not pmcid:
                    print(f"{doc_id}: no verifiable PMC ID", flush=True)
                    continue
                try:
                    claims, rejected = extract_claims(llm, args.model, passages)
                except Exception as exc:
                    print(f"{doc_id}: model extraction failed: {exc}", flush=True)
                    continue
                payload = {
                    "doc_id": doc_id, "pmcid": pmcid,
                    "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/" + pmcid + "/",
                    "document_type": record["document_type"],
                    "license": ((document.get("infons") or {}).get("license") or
                                ((document.get("passages") or [{}])[0].get("infons") or {}).get("license")),
                    "passages": passages, "quote_verified_claims": claims,
                    "rejected_claims": rejected,
                    "claim_limitations": "Attribution checked by exact quote; scientific interpretation not independently verified",
                }
                output.write(json.dumps(payload, ensure_ascii=False) + "\n")
                output.flush()
                saved += 1
                print(f"{doc_id}: {pmcid} passages={len(passages)} accepted={len(claims)} rejected={rejected}", flush=True)
            print(f"batch={start // args.batch_size + 1} / {(len(to_try) + args.batch_size - 1) // args.batch_size} mapped={len(mapped)} saved={saved}", flush=True)
            time.sleep(2)
    report = {"priority_papers": len(ids), "research_eligible_remaining": len(to_try),
              "attempted_this_run": attempted, "saved_this_run": saved,
              "saved_total": sum(1 for _ in args.output.open(encoding="utf-8")),
              "stopped_reason": stopped_reason,
              "coverage_note": "Only papers available through the PMC BioC service with selected body passages are saved"}
    args.output.with_name("fulltext_run_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    if stopped_reason:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
