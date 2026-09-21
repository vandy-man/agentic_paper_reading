import hashlib
import re

from app.models import FetchedPaper

_VERSION_RE = re.compile(r"v\d+$")


def normalize_title(title: str) -> str:
    # \w 保留 CJK 等Unicode词字符：中文标题（公众号文章）不能折成空串，否则指纹全撞车
    return re.sub(r"[^\w]+", " ", title.lower()).strip()


def canonical_key(paper: FetchedPaper) -> str:
    if paper.arxiv_id:
        return "arxiv:" + _VERSION_RE.sub("", paper.arxiv_id)
    if paper.doi:
        return "doi:" + paper.doi.lower()
    digest = hashlib.sha1(normalize_title(paper.title).encode()).hexdigest()[:16]
    return "title:" + digest


def title_key(title: str) -> str | None:
    """规范化标题指纹；标题太短时返回 None（不参与按标题归并，防误伤）。"""
    norm = normalize_title(title)
    if len(norm) < 8:
        return None
    return "title:" + hashlib.sha1(norm.encode()).hexdigest()[:16]


def merge_duplicates(papers: list[FetchedPaper]) -> list[FetchedPaper]:
    """Merge papers sharing a canonical key or normalized title, preferring arXiv metadata.

    同一论文常以不同 DOI 出现（期刊 DOI 与 Zenodo 版本 DOI 等），
    仅按 canonical_key 去重会漏，故再按标题指纹做二级归并。
    """
    merged: dict[str, FetchedPaper] = {}
    title_owner: dict[str, str] = {}  # title_key -> canonical key
    for paper in papers:
        key = canonical_key(paper)
        tkey = title_key(paper.title)
        if tkey and tkey in title_owner and title_owner[tkey] != key:
            key = title_owner[tkey]
        existing = merged.get(key)
        if existing is None:
            merged[key] = paper
            if tkey and tkey not in title_owner:
                title_owner[tkey] = key
            continue
        primary, other = (paper, existing) if paper.arxiv_id and not existing.arxiv_id else (existing, paper)
        for field in ("abstract", "url_abs", "url_pdf", "doi", "arxiv_id", "published_at"):
            if getattr(primary, field) is None and getattr(other, field) is not None:
                setattr(primary, field, getattr(other, field))
        if len(other.abstract or "") > len(primary.abstract or ""):
            primary.abstract = other.abstract
        if not primary.authors and other.authors:
            primary.authors = other.authors
        for aff in other.affiliations:
            if aff and aff not in primary.affiliations:
                primary.affiliations.append(aff)
        for cat in other.categories:
            if cat and cat not in primary.categories:
                primary.categories.append(cat)
        merged[key] = primary
    return list(merged.values())
