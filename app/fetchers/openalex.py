import re
from datetime import datetime, timedelta

import httpx

from app.models import Direction, FetchedPaper

BASE = "https://api.openalex.org/works"
MAILTO = "paper-reader@example.com"
_ARXIV_ID_RE = re.compile(r"arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+/[0-9]{7})", re.IGNORECASE)


def _reconstruct_abstract(inverted: dict | None) -> str | None:
    if not inverted:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for idx in idxs:
            positions.append((idx, word))
    positions.sort()
    return " ".join(w for _, w in positions) or None


def _looks_english(title: str) -> bool:
    # OpenAlex topic 池会混入俄语等非英文地方期刊，关键词体系是英文的，直接过滤
    return all(ord(c) < 0x0250 or 0x2010 <= ord(c) <= 0x205F for c in title)


def _extract(work: dict) -> FetchedPaper | None:
    title = re.sub(r"\s+", " ", work.get("display_name") or "").strip()
    if not title or not _looks_english(title):
        return None
    arxiv_id = None
    for loc in work.get("locations") or []:
        url = loc.get("landing_page_url") or ""
        m = _ARXIV_ID_RE.search(url)
        if m:
            arxiv_id = m.group(1)
            break
    doi = (work.get("doi") or "").replace("https://doi.org/", "").lower() or None

    authors: list[str] = []
    affiliations: list[str] = []
    for authorship in (work.get("authorships") or [])[:30]:
        name = (authorship.get("author") or {}).get("display_name")
        if name:
            authors.append(name)
        for inst in authorship.get("institutions") or []:
            iname = inst.get("display_name")
            if iname and iname not in affiliations:
                affiliations.append(iname)
        if len(authors) >= 15:
            break

    categories: list[str] = []
    topic = work.get("primary_topic") or {}
    if topic.get("display_name"):
        categories.append(topic["display_name"])
    for t in (work.get("topics") or [])[:4]:
        if t.get("display_name") and t["display_name"] not in categories:
            categories.append(t["display_name"])

    pdf_url = None
    best = work.get("best_oa_location") or work.get("primary_location") or {}
    if best.get("pdf_url"):
        pdf_url = best["pdf_url"]
    landing = best.get("landing_page_url") or best.get("source", {}).get("landing_page_url")
    if arxiv_id:
        landing = f"https://arxiv.org/abs/{arxiv_id}"
        pdf_url = pdf_url or f"https://arxiv.org/pdf/{arxiv_id}"

    pub_date = work.get("publication_date")
    published_at = None
    if pub_date:
        try:
            published_at = datetime.fromisoformat(pub_date)
        except ValueError:
            pass

    return FetchedPaper(
        arxiv_id=arxiv_id,
        doi=doi,
        title=title,
        authors=authors,
        affiliations=affiliations[:5],
        abstract=_reconstruct_abstract(work.get("abstract_inverted_index")),
        url_abs=landing,
        url_pdf=pdf_url,
        categories=categories,
        published_at=published_at,
        source="openalex",
    )


def _search_term(direction: Direction, extra_terms: list[str] | None = None) -> str | None:
    kws = [k for k in direction.keywords if k.strip()]
    seen = {k.lower() for k in kws}
    kws += [t for t in (extra_terms or []) if t.strip() and t.lower() not in seen]
    terms: list[str] = []
    for k in kws:
        k = k.strip()
        if not k:
            continue
        if " " in k:
            k = f'"{k}"'
        terms.append(k)
    if not terms:
        return None
    return "|".join(terms)


def fetch(
    directions: list[Direction],
    start: datetime,
    end: datetime,
    limit_per_direction: int = 200,
    expansions: dict[str, list[str]] | None = None,
) -> list[FetchedPaper]:
    papers: list[FetchedPaper] = []
    expansions = expansions or {}
    with httpx.Client(timeout=30) as client:
        for direction in directions:
            searches: list[tuple[str, str]] = []  # (label, filter)
            common = (
                f"from_publication_date:{start:%Y-%m-%d},"
                f"to_publication_date:{end:%Y-%m-%d},"
                f"has_abstract:true,type:article,is_paratext:false,"
                f"primary_location.source.id:!S4306400562"
            )
            term = _search_term(direction, expansions.get(direction.name))
            if term:
                searches.append(("keywords", f"title_and_abstract.search:{term},{common}"))
            if direction.openalex_topics:
                # topic 过滤不依赖关键词短语，靠人工策展主题全量拉取，本地评分/复判收口
                topics = "|".join(t.strip() for t in direction.openalex_topics if t.strip())
                searches.append(("topics", f"topics.id:{topics},{common}"))
            if not searches:
                continue
            for label, flt in searches:
                cursor = "*"
                collected = 0
                try:
                    while cursor and collected < limit_per_direction:
                        resp = client.get(
                            BASE,
                            params={
                                "filter": flt,
                                "per-page": 100,
                                "sort": "publication_date:desc",
                                "cursor": cursor,
                                "mailto": MAILTO,
                            },
                        )
                        resp.raise_for_status()
                        data = resp.json()
                        for work in data.get("results", []):
                            paper = _extract(work)
                            if paper:
                                if label == "topics":
                                    # 记录命中的 topic id，供评分的"分类匹配"环节使用
                                    wk = {
                                        str(t.get("id") or "").rsplit("/", 1)[-1]
                                        for t in work.get("topics", [])
                                    }
                                    paper.categories += [tid for tid in direction.openalex_topics if tid in wk]
                                papers.append(paper)
                                collected += 1
                        cursor = data.get("meta", {}).get("next_cursor")
                except Exception as exc:
                    print(f"[openalex] direction '{direction.name}' [{label}] query failed: {exc}")
    return papers


def default_window(now: datetime) -> tuple[datetime, datetime]:
    return now - timedelta(days=7), now


def search_phrases(phrases: list[str], limit: int = 15) -> list[FetchedPaper]:
    """调研用的临时检索：近 3 年、按相关度排序，单页取回。"""
    terms = "|".join(
        (f'"{p.strip()}"' if " " in p.strip() else p.strip()) for p in phrases if p.strip()
    )
    if not terms:
        return []
    since = (datetime.now() - timedelta(days=1095)).strftime("%Y-%m-%d")
    flt = (
        f"title_and_abstract.search:{terms},from_publication_date:{since},"
        "has_abstract:true,type:article,is_paratext:false,"
        "primary_location.source.id:!S4306400562"
    )
    out: list[FetchedPaper] = []
    with httpx.Client(timeout=30) as client:
        try:
            resp = client.get(
                BASE,
                params={
                    "filter": flt,
                    "per-page": min(limit, 100),
                    "sort": "relevance_score:desc",
                    "mailto": MAILTO,
                },
            )
            resp.raise_for_status()
            for work in resp.json().get("results", []):
                paper = _extract(work)
                if paper:
                    out.append(paper)
        except Exception as exc:
            print(f"[openalex] research query failed: {exc}")
    return out[:limit]


def fetch_by_doi(doi: str) -> FetchedPaper | None:
    """按 DOI 精确取一篇（手动添加文献用）。"""
    with httpx.Client(timeout=20) as client:
        try:
            resp = client.get(f"{BASE}/doi:{doi}", params={"mailto": MAILTO})
            resp.raise_for_status()
            return _extract(resp.json())
        except Exception as exc:
            print(f"[openalex] fetch_by_doi '{doi}' failed: {exc}")
            return None


def resolve_topic_ids(names: list[str]) -> tuple[list[dict], list[str]]:
    """把 LLM 给出的 topic 名称解析成 OpenAlex topic id（LLM 不能直接写 id，会编造）。"""
    resolved: list[dict] = []
    missing: list[str] = []
    with httpx.Client(timeout=15) as client:
        for name in names:
            name = name.strip()
            if not name:
                continue
            try:
                resp = client.get(
                    "https://api.openalex.org/topics",
                    params={"search": name, "per-page": 1, "mailto": MAILTO},
                )
                resp.raise_for_status()
                results = resp.json().get("results") or []
                if results:
                    resolved.append(
                        {"id": str(results[0]["id"]).rsplit("/", 1)[-1], "name": results[0]["display_name"]}
                    )
                else:
                    missing.append(name)
            except Exception:
                missing.append(name)
    return resolved, missing
