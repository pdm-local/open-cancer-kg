"""Collect quote-backed paper observations through PMC's official OAI full-text API.

Only JATS articles with reusable full text are returned by the OAI service.
PMID and PMCID are checked against both the ID Converter and article XML.
"""

import argparse
import json
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from fulltext_evidence import IDCONV, extract_claims, priority_ids, records_for_ids
from fulltext_pilot import select_passages

OAI = "https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/"
VALID_PMCID = re.compile(r"PMC\d+")


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def text_of(element: ET.Element) -> str:
    return " ".join("".join(element.itertext()).split())


def pmcid_map(session: requests.Session, ids: list[str]) -> dict[str, str]:
    found = {}
    for start in range(0, len(ids), 100):
        chunk = [value.removeprefix("pubmed_") for value in ids[start:start + 100]]
        response = session.get(IDCONV, params={"ids": ",".join(chunk), "format": "json",
                                                "tool": "OCKG-enrichment"}, timeout=60)
        response.raise_for_status()
        for item in response.json().get("records", []):
            pmid, pmcid = str(item.get("pmid") or ""), str(item.get("pmcid") or "")
            if pmid in chunk and VALID_PMCID.fullmatch(pmcid):
                found["pubmed_" + pmid] = pmcid
        time.sleep(0.5)
    return found


def fetch_article(session: requests.Session, pmcid: str) -> ET.Element | None:
    response = session.get(OAI, params={"verb": "GetRecord",
                                        "identifier": "oai:pubmedcentral.nih.gov:" + pmcid.removeprefix("PMC"),
                                        "metadataPrefix": "pmc"},
                           headers={"Accept-Encoding": "gzip, deflate"}, timeout=60)
    if response.status_code == 429:
        raise RuntimeError("PMC OAI returned 429")
    if response.status_code == 400:
        root = ET.fromstring(response.content)
        errors = [element.attrib.get("code") for element in root.iter() if local(element.tag) == "error"]
        if errors and all(code in {"cannotDisseminateFormat", "idDoesNotExist", "noRecordsMatch"}
                          for code in errors):
            return None
    response.raise_for_status()
    root = ET.fromstring(response.content)
    article = next((element for element in root.iter() if local(element.tag) == "article"), None)
    return article


def parse_article(article: ET.Element, pmid: str, pmcid: str) -> tuple[dict, str | None] | None:
    ids = {element.attrib.get("pub-id-type"): text_of(element)
           for element in article.iter() if local(element.tag) == "article-id"}
    if ids.get("pmid") != pmid or ids.get("pmcid") != pmcid:
        return None
    body = next((element for element in article if local(element.tag) == "body"), None)
    if body is None:
        return None
    passages = []
    offset = 0

    def walk(parent: ET.Element, heading: str = "", section: str = "OTHER") -> None:
        nonlocal offset
        for element in parent:
            kind = local(element.tag)
            if kind == "sec":
                title = next((text_of(child) for child in element if local(child.tag) == "title"), heading)
                cue = (element.attrib.get("sec-type") or "") + " " + title
                label = next((name for pattern, name in (
                    (r"result|finding|outcome", "RESULTS"),
                    (r"discussion", "DISCUSS"),
                    (r"conclusion", "CONCL"),
                    (r"method|material|patient", "METHODS"),
                    (r"intro|background", "INTRO"),
                    (r"case", "CASE"),
                ) if re.search(pattern, cue, re.I)), section)
                if title:
                    passages.append({"infons": {"section_type": label, "type": "front"},
                                     "text": title, "offset": offset})
                walk(element, title, label)
            elif kind == "p":
                content = text_of(element)
                passages.append({"infons": {"section_type": section, "type": "paragraph"},
                                 "text": content, "offset": offset})
                offset += len(content) + 1
            elif kind not in ("title", "table-wrap", "fig", "supplementary-material"):
                walk(element, heading, section)

    walk(body)
    license_element = next((element for element in article.iter() if local(element.tag) == "license"), None)
    license_text = text_of(license_element)[:300] if license_element is not None else None
    return {"passages": passages}, license_text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ranked-db", type=Path, default=Path("work/enrichment/ranked_links.sqlite"))
    parser.add_argument("--kg", type=Path, default=Path("work/cancer_output/kg_pubmed.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("work/enrichment/fulltext_evidence.jsonl"))
    parser.add_argument("--attempts", type=Path, default=Path("work/enrichment/oai_attempts.jsonl"))
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--max-papers", type=int, default=0, help="Stop after this many fetch attempts; 0 means all")
    parser.add_argument("--model", default="qwen3.6:35b")
    args = parser.parse_args()
    ids = priority_ids(args.ranked_db, args.limit)
    records = records_for_ids(args.kg, set(ids))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.attempts.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(line)["doc_id"] for line in args.output.open(encoding="utf-8")} if args.output.exists() else set()
    unavailable = {json.loads(line)["doc_id"] for line in args.attempts.open(encoding="utf-8")} if args.attempts.exists() else set()
    remaining = [value for value in ids if value in records and records[value]["document_type"] == "research_paper"
                 and value not in done and value not in unavailable]
    http = requests.Session()
    llm = requests.Session()
    mapping = pmcid_map(http, remaining)
    print(f"priority_papers={len(ids)} remaining={len(remaining)} pmcid_mapped={len(mapping)}", flush=True)
    saved = 0
    fetched = 0
    with args.output.open("a", encoding="utf-8") as output, args.attempts.open("a", encoding="utf-8") as attempts:
        for doc_id in remaining:
            if args.max_papers and fetched >= args.max_papers:
                break
            pmcid = mapping.get(doc_id)
            if not pmcid:
                attempts.write(json.dumps({"doc_id": doc_id, "status": "no_pmcid"}) + "\n")
                attempts.flush()
                continue
            pmid = doc_id.removeprefix("pubmed_")
            article = fetch_article(http, pmcid)
            fetched += 1
            if article is None:
                attempts.write(json.dumps({"doc_id": doc_id, "status": "no_reusable_fulltext"}) + "\n")
                attempts.flush()
                continue
            parsed = parse_article(article, pmid, pmcid)
            if parsed is None:
                attempts.write(json.dumps({"doc_id": doc_id, "status": "identity_or_body_unverified"}) + "\n")
                attempts.flush()
                print(f"{doc_id}: skipped; article identifiers or body missing for {pmcid}", flush=True)
                continue
            document, license_text = parsed
            passages = select_passages(document, records[doc_id]["entities"])
            if not passages:
                attempts.write(json.dumps({"doc_id": doc_id, "status": "no_selected_passages"}) + "\n")
                attempts.flush()
                continue
            try:
                claims, rejected = extract_claims(llm, args.model, passages)
            except Exception as exc:
                print(f"{doc_id}: model extraction failed: {exc}", flush=True)
                continue
            payload = {"doc_id": doc_id, "pmcid": pmcid,
                       "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/" + pmcid + "/",
                       "source_service": "PMC OAI-PMH", "document_type": "research_paper",
                       "license": license_text, "passages": passages,
                       "quote_verified_claims": claims, "rejected_claims": rejected,
                       "claim_limitations": "Attribution checked by exact quote; scientific interpretation not independently verified"}
            output.write(json.dumps(payload, ensure_ascii=False) + "\n")
            output.flush()
            saved += 1
            print(f"{doc_id}: {pmcid} passages={len(passages)} accepted={len(claims)} saved={saved}", flush=True)
            time.sleep(0.4)
    print(f"finished fetched={fetched} saved={saved} total={sum(1 for _ in args.output.open(encoding='utf-8'))}", flush=True)


if __name__ == "__main__":
    main()
