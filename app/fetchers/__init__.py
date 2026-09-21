"""数据源 adapter 注册表。

新增来源只需：实现 fetch(directions, start, end, expansions) -> list[FetchedPaper] 的模块，
在 ADAPTERS 里登记一个名字；订阅的 source 字段填逗号分隔的 adapter 名即可组合。
"""
from app.fetchers import arxiv as arxiv_adapter
from app.fetchers import openalex as openalex_adapter
from app.fetchers import weixin as weixin_adapter

ADAPTERS = {
    "arxiv": arxiv_adapter,
    "openalex": openalex_adapter,
    "weixin": weixin_adapter,
}

SOURCE_LABELS = {"arxiv": "arXiv", "openalex": "OpenAlex", "weixin": "微信公众号"}

LEGACY_SOURCE = {"both": ["arxiv", "openalex"]}


def source_names(source: str) -> list[str]:
    names = LEGACY_SOURCE.get(source, None)
    if names is None:
        names = [s.strip() for s in (source or "").split(",") if s.strip()]
    return [n for n in names if n in ADAPTERS]


def resolve_sources(source: str) -> list:
    """'arxiv,weixin' / 'both'(旧值) → adapter 模块列表；未知名字忽略。"""
    return [ADAPTERS[n] for n in source_names(source)]


def source_label(source: str) -> str:
    names = LEGACY_SOURCE.get(source, None)
    if names is None:
        names = [s.strip() for s in (source or "").split(",") if s.strip()] or ["arxiv", "openalex"]
    return " + ".join(SOURCE_LABELS.get(n, n) for n in names)
