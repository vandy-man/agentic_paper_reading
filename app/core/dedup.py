import hashlib
import re

from app.models import FetchedPaper

_VERSION_RE = re.compile(r"v\d+$")


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def canonical_key(paper: FetchedPaper) -> str:
    if paper.arxiv_id:
        return "arxiv:" + _VERSION_RE.sub("", paper.arxiv_id)
    if paper.doi:
        return "doi:" + paper.doi.lower()
    digest = hashlib.sha1(normalize_title(paper.title).encode()).hexdigest()[:16]
    return "title:" + digest


def merge_duplicates(papers: list[FetchedPaper]) -> list[FetchedPaper]:
    """Merge papers sharing a canonical key, preferring arXiv-sourced metadata."""
    merged: dict[str, FetchedPaper] = {}
    for paper in papers:
        key = canonical_key(paper)
        existing = merged.get(key)
        if existing is None:
            merged[key] = paper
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
    return list(merged.values())
