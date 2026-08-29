"""Smoke test fetchers against real APIs. Run: uv run python scripts/smoke_fetchers.py"""

from datetime import datetime, timedelta

from app.fetchers import arxiv, openalex
from app.models import Direction

end = datetime.now()
start = end - timedelta(days=3)
directions = [
    Direction(
        name="LLM Agents",
        keywords=["large language model agent", "tool use", "reasoning"],
        categories=["cs.AI", "cs.CL"],
    )
]

print("=== arXiv ===")
papers = arxiv.fetch(directions, start, end, limit_per_direction=20)
print(f"got {len(papers)} papers")
for p in papers[:3]:
    print(f"- [{p.arxiv_id}] {p.title[:70]} | cats={p.categories[:3]} | pub={p.published_at}")

print("\n=== OpenAlex ===")
papers2 = openalex.fetch(directions, start, end, limit_per_direction=30)
print(f"got {len(papers2)} papers")
for p in papers2[:3]:
    print(
        f"- [arxiv_id={p.arxiv_id}, doi={p.doi}] {p.title[:70]} | "
        f"abs={len(p.abstract or '')}ch | src={p.source}"
    )
