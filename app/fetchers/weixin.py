"""微信公众号文章数据源（搜狗微信搜索适配器）。

低频礼貌抓取：同一会话先搜索种 cookie，页间/解析间均 sleep；
命中 antispider 时退避重试一次，仍失败则放弃当前请求保留已有结果。
"""
import re
import time
from datetime import datetime

import httpx

from app.models import Direction, FetchedPaper

SEARCH_URL = "https://weixin.sogou.com/weixin"
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    " (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
_DELAY = 4.0          # 两次请求之间的间隔（秒）
_MAX_QUERIES = 6      # 每个方向最多检索的查询数
_MAX_PAGES = 2        # 每个查询最多翻页数
_MAX_RESOLVE = 15     # 单次运行最多解析多少条加密链接
_BLOCK_RETRIES = 1

_TITLE_RE = re.compile(r'<h3>\s*<a[^>]*uigs="article_title_\d+"[^>]*>(.*?)</a>', re.S)
_SNIPPET_RE = re.compile(r'<p class="txt-info"[^>]*>(.*?)</p>', re.S)
_ACCOUNT_RE = re.compile(r'<span class="all-time-y2"[^>]*>(.*?)</span>', re.S)
_TIME_RE = re.compile(r"timeConvert\('(\d+)'\)")
_LINK_RE = re.compile(r'href="(/link\?url=[^"]+)"')
_URL_FRAG_RE = re.compile(r"url\s*\+=\s*'([^']*)'")


def _clean(fragment: str) -> str:
    text = re.sub(r"<!--red_beg-->|<!--red_end-->", "", fragment)
    return re.sub(r"<[^>]+>", "", text).strip()


def _antispider(body: str) -> bool:
    return "antispider" in body[:3000] or "请依次点击" in body


def _parse_page(html: str, query: str) -> list[dict]:
    items = []
    blocks = re.split(r'<div class="txt-box">', html)[1:]
    for block in blocks:
        title_m = _TITLE_RE.search(block)
        if not title_m:
            continue
        time_m = _TIME_RE.search(block)
        link_m = _LINK_RE.search(block)
        account_m = _ACCOUNT_RE.search(block)
        snippet_m = _SNIPPET_RE.search(block)
        items.append(
            {
                "title": _clean(title_m.group(1)),
                "snippet": _clean(snippet_m.group(1)) if snippet_m else None,
                "account": _clean(account_m.group(1)) if account_m else None,
                "ts": int(time_m.group(1)) if time_m else None,
                "link": "https://weixin.sogou.com" + link_m.group(1).replace("&amp;", "&") if link_m else None,
                "query": query,
            }
        )
    return items


def _resolve(client: httpx.Client, link: str) -> str | None:
    """加密跳转链接 → 真实 mp.weixin.qq.com 文章链接（页面 JS 把地址拆成多个 url+= 片段）。"""
    try:
        resp = client.get(link, follow_redirects=False)
    except httpx.HTTPError:
        return None
    if resp.status_code != 200 or _antispider(resp.text):
        return None
    real = "".join(_URL_FRAG_RE.findall(resp.text))
    return real or None


def fetch(
    directions: list[Direction],
    start: datetime,
    end: datetime,
    limit_per_direction: int = 200,
    expansions: dict[str, list[str]] | None = None,
) -> list[FetchedPaper]:
    papers: list[FetchedPaper] = []
    expansions = expansions or {}
    resolved = 0
    headers = {"User-Agent": _UA, "Referer": "https://weixin.sogou.com/"}
    with httpx.Client(headers=headers, timeout=15, follow_redirects=True) as client:
        for direction in directions:
            # LLM 生成的微信热词查询优先：搜狗按相关度排序，冷词/学术词只会翻出旧热文，
            # 只有热点表达（如「AI 推荐」「大模型 智能体」）能命中近期文章
            ai_queries = [q.strip() for q in (expansions or {}).get(f"weixin::{direction.name}", []) if q.strip()]
            kws = [k.strip() for k in direction.keywords if k.strip()]
            kws.sort(key=lambda k: 0 if re.search(r"[一-鿿]", k) else 1)  # 中文词比英文泛词命中率高
            seen: set[str] = set()
            queries = []
            for q in ai_queries + kws:
                if q not in seen:
                    seen.add(q)
                    queries.append(q)
            queries = queries[:_MAX_QUERIES]
            for query in queries:
                for page in range(1, _MAX_PAGES + 1):
                    try:
                        resp = client.get(
                            SEARCH_URL,
                            params={"type": "2", "query": query, "page": page, "ie": "utf8"},
                        )
                    except httpx.HTTPError as exc:
                        print(f"[weixin] '{query}' page {page} request failed: {exc}")
                        break
                    if resp.status_code != 200 or _antispider(resp.text):
                        for attempt in range(_BLOCK_RETRIES):
                            time.sleep(30)
                            resp = client.get(
                                SEARCH_URL,
                                params={"type": "2", "query": query, "page": page, "ie": "utf8"},
                            )
                            if resp.status_code == 200 and not _antispider(resp.text):
                                break
                        else:
                            print(f"[weixin] '{query}' page {page} blocked by antispider, give up this query")
                            break
                    for item in _parse_page(resp.text, query):
                        if item["ts"] is None:
                            published = None
                        else:
                            published = datetime.fromtimestamp(item["ts"])
                            if not (start.replace(hour=0, minute=0, second=0) <= published <= end):
                                continue
                        papers.append(
                            FetchedPaper(
                                title=item["title"],
                                authors=[item["account"]] if item["account"] else [],
                                affiliations=[],
                                abstract=item["snippet"],
                                url_abs=item["link"],
                                url_pdf=None,
                                doi=None,
                                arxiv_id=None,
                                categories=[],
                                published_at=published,
                                source="weixin",
                                search_terms=[query],
                            )
                        )
                    time.sleep(_DELAY)

        # 窗口过滤完成后统一解析真实链接（每条一次请求，受 _MAX_RESOLVE 约束）
        for paper in papers:
            if resolved >= _MAX_RESOLVE:
                break
            if paper.url_abs and "sogou.com/link" in paper.url_abs:
                time.sleep(_DELAY)
                real = _resolve(client, paper.url_abs)
                if real:
                    paper.url_abs = real
                resolved += 1
    return papers
