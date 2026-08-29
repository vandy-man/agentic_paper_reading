import re
import time
from datetime import datetime, timedelta

import arxiv

from app.models import Direction, FetchedPaper

_ARXIV_ID_RE = re.compile(r"arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+/[0-9]{7})", re.IGNORECASE)


def extract_arxiv_id(entry_id: str) -> str | None:
    m = _ARXIV_ID_RE.search(entry_id)
    return m.group(1) if m else None


def build_queries(
    direction: Direction, start: datetime, end: datetime, extra_terms: list[str] | None = None
) -> list[str]:
    """类目策略：第 1 个类目为主类目，配全量词表（含 LLM 扩词）；其余外围类目只配基础关键词。"""
    cats = [c.strip() for c in direction.categories if c.strip()]
    base_kws = [k.strip() for k in direction.keywords if k.strip()]
    seen = {k.lower() for k in base_kws}
    all_kws = base_kws + [t for t in (extra_terms or []) if t.strip() and t.lower() not in seen]
    # arXiv API only handles whole-day boundaries in submittedDate
    day_start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = end.replace(hour=23, minute=59, second=0, microsecond=0)
    date_range = f"submittedDate:[{day_start:%Y%m%d%H%M} TO {day_end:%Y%m%d%H%M}]"

    def kw_group(kws: list[str]) -> str | None:
        return "(" + " OR ".join(f'all:"{k}"' for k in kws) + ")" if kws else None

    queries: list[str] = []
    if not cats:
        g = kw_group(all_kws)
        if g:
            queries.append(" AND ".join([g, date_range]))
        return queries
    if not base_kws:  # 无关键词：所有类目一起查
        queries.append(" AND ".join(["(" + " OR ".join(f"cat:{c}" for c in cats) + ")", date_range]))
        return queries
    core = f"cat:{cats[0]}"
    g_all = kw_group(all_kws)
    queries.append(" AND ".join([core, g_all, date_range]))
    if len(cats) > 1:
        broad = "(" + " OR ".join(f"cat:{c}" for c in cats[1:]) + ")"
        queries.append(" AND ".join([broad, kw_group(base_kws), date_range]))
    return queries


def fetch(
    directions: list[Direction],
    start: datetime,
    end: datetime,
    limit_per_direction: int = 300,
    expansions: dict[str, list[str]] | None = None,
) -> list[FetchedPaper]:
    papers: list[FetchedPaper] = []
    expansions = expansions or {}
    client = arxiv.Client(page_size=100, delay_seconds=3.0)
    for direction in directions:
        queries = build_queries(direction, start, end, expansions.get(direction.name))
        for query in queries:
            search = arxiv.Search(
                query=query,
                max_results=limit_per_direction,
                sort_by=arxiv.SortCriterion.SubmittedDate,
            )
            # arXiv API has transient 503/429s; retry a few times before giving up on this query
            for attempt in range(3):
                try:
                    batch = _fetch_direction(client, search)
                    papers.extend(batch)
                    break
                except Exception as exc:
                    if attempt < 2:
                        wait = 10 * (attempt + 1)
                        print(
                            f"[arxiv] direction '{direction.name}' attempt {attempt + 1} failed ({exc}); retry in {wait}s"
                        )
                        time.sleep(wait)
                    else:
                        print(f"[arxiv] direction '{direction.name}' query failed after retries: {exc}")
    return papers


def _fetch_direction(client: arxiv.Client, search: arxiv.Search) -> list[FetchedPaper]:
    out: list[FetchedPaper] = []
    for result in client.results(search):
        arxiv_id = extract_arxiv_id(result.entry_id)
        if not arxiv_id:
            continue
        out.append(
            FetchedPaper(
                arxiv_id=arxiv_id,
                doi=result.doi,
                title=re.sub(r"\s+", " ", result.title).strip(),
                authors=[a.name for a in result.authors],
                abstract=re.sub(r"\s+", " ", result.summary or "").strip() or None,
                url_abs=f"https://arxiv.org/abs/{arxiv_id}",
                url_pdf=result.pdf_url,
                categories=list(result.categories or []),
                published_at=result.published,
                source="arxiv",
            )
        )
    return out


def default_window(now: datetime) -> tuple[datetime, datetime]:
    return now - timedelta(days=7), now


def fetch_by_id(arxiv_id: str) -> FetchedPaper | None:
    """按 arXiv ID 精确取一篇（手动添加文献用）。"""
    client = arxiv.Client(page_size=10, delay_seconds=1.0)
    search = arxiv.Search(id_list=[arxiv_id])
    try:
        results = _fetch_direction(client, search)
        return results[0] if results else None
    except Exception as exc:
        print(f"[arxiv] fetch_by_id '{arxiv_id}' failed: {exc}")
        return None


def search_phrases(phrases: list[str], limit: int = 15) -> list[FetchedPaper]:
    """调研用的临时检索：不限类目、近 3 年、按相关度排序。"""
    query = " OR ".join(f'all:"{p.strip()}"' for p in phrases if p.strip())
    if not query:
        return []
    start = (datetime.now() - timedelta(days=1095)).replace(hour=0, minute=0, second=0, microsecond=0)
    date_range = f"submittedDate:[{start:%Y%m%d%H%M} TO {datetime.now():%Y%m%d%H%M}]"
    client = arxiv.Client(page_size=100, delay_seconds=3.0)
    search = arxiv.Search(
        query=f"({query}) AND {date_range}",
        max_results=limit,
        sort_by=arxiv.SortCriterion.Relevance,
    )
    for attempt in range(3):
        try:
            return _fetch_direction(client, search)
        except Exception as exc:
            if attempt < 2:
                time.sleep(10 * (attempt + 1))
            else:
                print(f"[arxiv] research query failed: {exc}")
    return []
