import sys
import threading
import time
from datetime import datetime, timedelta

from app.config import settings
from app.core import dedup, scoring, store
from app.core.llm import LLM
from app.fetchers import resolve_sources, source_names
from app.models import FetchedPaper, ScoredPaper

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
status: dict[int, dict] = {}


def _lock_for(sub_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(sub_id, threading.Lock())


def get_status(sub_id: int) -> dict:
    return status.get(sub_id, {"state": "idle"})


def run_subscription(sub_id: int) -> int | None:
    """Run the full fetch->dedup->score->summarize->store cycle. Returns report_id."""
    lock = _lock_for(sub_id)
    if not lock.acquire(blocking=False):
        status[sub_id] = {"state": "running", "message": "already running"}
        return None
    try:
        status[sub_id] = {"state": "running", "message": "started", "started_at": datetime.now().isoformat()}
        return _run(sub_id)
    except Exception as exc:
        status[sub_id] = {
            "state": "error",
            "message": str(exc),
            "finished_at": datetime.now().isoformat(),
        }
        print(f"[pipeline] subscription {sub_id} failed: {exc}")
        return None
    finally:
        lock.release()


def _run(sub_id: int) -> int | None:
    sub = store.get_subscription(sub_id)
    if sub is None:
        raise ValueError(f"subscription {sub_id} not found")
    now = datetime.now()
    start = sub.last_run_at or now - timedelta(days=settings.first_run_lookback_days)
    start = min(start, now - timedelta(days=settings.min_lookback_days))
    # 跨进程 CAS：CLI 手动跑与调度器并发时，后来者直接放弃，避免同一窗口生成重复报告
    if not store.claim_run(sub_id, sub.last_run_at, now):
        status[sub_id] = {
            "state": "skipped",
            "message": "another run already claimed this window",
            "finished_at": datetime.now().isoformat(),
        }
        print(f"[pipeline] subscription {sub_id} skipped: window already claimed")
        return None

    llm = LLM()
    expansions = _expand_keywords(llm, sub_id, sub.directions, now, want_weixin="weixin" in source_names(sub.source))

    fetched: list[FetchedPaper] = []
    for adapter in resolve_sources(sub.source):
        fetched += adapter.fetch(sub.directions, start, now, expansions=expansions)

    unique = dedup.merge_duplicates(fetched)
    already_reported = store.reported_keys_for_subscription(sub_id)
    already_reported_titles = store.reported_titles_for_subscription(sub_id)

    scored: list[ScoredPaper] = []
    borderline: list[ScoredPaper] = []
    for paper in unique:
        key = dedup.canonical_key(paper)
        tkey = dedup.title_key(paper.title)
        if key in already_reported or (tkey and tkey in already_reported_titles):
            continue
        result = scoring.score_paper(paper, sub.directions)
        if result is None:
            continue
        direction_name, score, matched_keywords, matched_categories = result
        sp = ScoredPaper(
            paper=paper,
            direction_name=direction_name,
            score=score,
            matched_keywords=matched_keywords,
            matched_categories=matched_categories,
        )
        if score >= sub.score_threshold:
            scored.append(sp)
        elif score >= 20 or scoring.is_search_driven(paper.source):
            # 类目匹配但关键词弱，或搜索驱动来源（公众号按方向衍生的热词检索命中）：
            # 相关性交给 LLM 复判把关
            borderline.append(sp)
    scored.sort(key=lambda s: (-s.score, -(s.paper.published_at.timestamp() if s.paper.published_at else 0)))

    directions_desc = _directions_brief(sub.directions)
    ai_promoted = _adjudicate_borderline(llm, borderline, sub.score_threshold, directions_desc)
    if ai_promoted:
        scored.extend(ai_promoted)
    selected = scored[: sub.max_papers]
    llm_failures = 0
    report_rows: list[dict] = []
    paper_ids: list[int] = []

    for rank, sp in enumerate(selected, start=1):
        key = dedup.canonical_key(sp.paper)
        existing = store.get_paper_by_key(key)
        if existing is None:
            same = store.find_paper_by_title(sp.paper.title)
            if same is not None:
                # 同题不同 DOI/arXiv 变体（期刊 DOI 与 Zenodo 版本等）：并入已有论文
                existing = same
                key = same["canonical_key"]
        if existing is not None and existing["deleted_at"]:
            continue  # 已丢进回收站的论文不再进任何报告
        paper_id, _created = store.upsert_paper(sp.paper, key)
        store.add_paper_tag(paper_id, f"订阅·{sub.name}")
        paper_ids.append(paper_id)

        needs_summary = existing is None or existing["summary_zh"] is None
        if needs_summary and llm.available:
            result = llm.summarize_paper(sp.paper.title, sp.paper.abstract or "", directions_desc)
            if result:
                innovations = result.get("innovations")
                if isinstance(innovations, str):
                    innovations = [innovations]
                store.set_paper_summary(
                    paper_id,
                    str(result.get("title_zh") or "") or None,
                    str(result.get("summary_zh") or "") or None,
                    innovations if isinstance(innovations, list) else None,
                    str(result.get("relevance_note") or "") or None,
                )
            else:
                llm_failures += 1
            time.sleep(0.3)

        report_rows.append(
            {
                "paper_id": paper_id,
                "direction_name": sp.direction_name,
                "score": sp.score,
                "matched_keywords": sp.matched_keywords,
                "rank": rank,
            }
        )

    highlights = _pick_highlights(llm, selected, paper_ids, directions_desc)

    by_direction: dict[str, int] = {}
    for row in report_rows:
        by_direction[row["direction_name"]] = by_direction.get(row["direction_name"], 0) + 1

    stats = {
        "fetched": len(fetched),
        "unique": len(unique),
        "qualified": len(scored),
        "included": len(report_rows),
        "by_direction": by_direction,
        "llm_available": llm.available,
        "llm_failures": llm_failures,
        "ai_promoted": len(ai_promoted),
    }
    report_id = store.create_report(sub_id, start, now, stats, highlights, report_rows)
    status[sub_id] = {
        "state": "ok",
        "message": f"report #{report_id}: {stats['included']} papers",
        "report_id": report_id,
        "finished_at": datetime.now().isoformat(),
    }
    return report_id


def _directions_brief(directions) -> str:
    """给 LLM 复判/精选看的方向说明：有自然语言描述用描述，否则退化为名称+关键词。"""
    parts = []
    for d in directions:
        if d.description:
            parts.append(f"{d.name}：{d.description[:300]}")
        else:
            kws = "、".join(d.keywords[:8])
            parts.append(f"{d.name}（关键词：{kws}）" if kws else d.name)
    return "；".join(parts) or "(未设置方向)"


def _expand_keywords(llm: LLM, sub_id: int, directions, now: datetime, want_weixin: bool = False) -> dict[str, list[str]]:
    """LLM 自动扩词（每方向缓存 7 天）：扩词只并入检索查询，不参与评分与命中展示。

    want_weixin 时额外为每方向生成微信公众号热词查询，缓存键为 "weixin::<方向名>"。
    """
    out: dict[str, list[str]] = {}
    for d in directions:
        cached = store.get_keyword_expansion(sub_id, d.name)
        if cached and cached["terms"] and cached["updated_at"] and (now - cached["updated_at"]).days < 7:
            out[d.name] = cached["terms"]
            continue
        terms = llm.expand_keywords(d.name, d.keywords, description=d.description) if llm.available else []
        if terms:
            store.set_keyword_expansion(sub_id, d.name, terms)
            out[d.name] = terms
        elif cached and cached["terms"]:
            out[d.name] = cached["terms"]  # 过期缓存也好过没有
        print(f"[pipeline] keyword expansion '{d.name}': {len(out.get(d.name, []))} terms")

        if not want_weixin:
            continue
        wk = f"weixin::{d.name}"
        cached_q = store.get_keyword_expansion(sub_id, wk)
        if cached_q and cached_q["terms"] and cached_q["updated_at"] and (now - cached_q["updated_at"]).days < 7:
            out[wk] = cached_q["terms"]
            continue
        queries = llm.weixin_queries(d.name, d.keywords, description=d.description) if llm.available else []
        if queries:
            store.set_keyword_expansion(sub_id, wk, queries)
            out[wk] = queries
        elif cached_q and cached_q["terms"]:
            out[wk] = cached_q["terms"]
        print(f"[pipeline] weixin queries '{d.name}': {len(out.get(wk, []))}")
    return out


def _adjudicate_borderline(
    llm: LLM, borderline: list[ScoredPaper], threshold: int, directions: str
) -> list[ScoredPaper]:
    """LLM 复判边缘论文（规则分 20~阈值）：标题不含领域词但主题相关的论文由 LLM 提携入选。"""
    if not borderline or not llm.available:
        return []
    # 同分很多（topic 匹配的都记 20）：arXiv 源优先、更新时间靠前优先，保证送审的是最值得看的
    borderline.sort(
        key=lambda s: (
            -s.score,
            0 if s.paper.source == "arxiv" else 1,
            -(s.paper.published_at.timestamp() if s.paper.published_at else 0),
        )
    )
    promoted: list[ScoredPaper] = []
    for chunk_start in range(0, min(len(borderline), 60), 15):
        chunk = borderline[chunk_start : chunk_start + 15]
        items = [
            {"idx": i, "title": sp.paper.title, "abstract": sp.paper.abstract or ""}
            for i, sp in enumerate(chunk)
        ]
        judgments = llm.adjudicate_relevance(items, directions)
        if not judgments:
            continue
        for j in judgments[: len(chunk)]:
            try:
                idx = int(j.get("idx"))
            except (TypeError, ValueError):
                continue
            if not 0 <= idx < len(chunk) or not j.get("relevant"):
                continue
            sp = chunk[idx]
            promoted.append(
                ScoredPaper(
                    paper=sp.paper,
                    direction_name=sp.direction_name,
                    score=max(sp.score, threshold),
                    matched_keywords=sp.matched_keywords + ["AI复判"],
                    matched_categories=sp.matched_categories,
                )
            )
        time.sleep(0.3)
    return promoted


def _pick_highlights(llm: LLM, selected: list[ScoredPaper], paper_ids: list[int], directions: str) -> list[dict]:
    def fallback() -> list[dict]:
        return [
            {"paper_id": paper_ids[i], "reason": "综合相关度最高"}
            for i in range(min(3, len(paper_ids)))
        ]

    if not selected:
        return []
    if not llm.available:
        return fallback()

    items = []
    for i, sp in enumerate(selected[:12]):
        existing = store.get_paper_by_key(dedup.canonical_key(sp.paper))
        if existing is None:
            existing = store.find_paper_by_title(sp.paper.title)
        summary_zh = existing["summary_zh"] if existing else None
        title_zh = existing["title_zh"] if existing else None
        items.append({"idx": i, "title": sp.paper.title, "title_zh": title_zh, "summary_zh": summary_zh, "score": sp.score})
    picks = llm.pick_highlights(items, directions)
    if not picks:
        return fallback()
    highlights = []
    for pick in picks[:5]:
        try:
            idx = int(pick["idx"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= idx < len(paper_ids):
            highlights.append({"paper_id": paper_ids[idx], "reason": str(pick.get("reason") or "")})
    return highlights or fallback()


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("usage: python -m app.core.pipeline <subscription_id | list>")
        sys.exit(0)
    if sys.argv[1] == "list":
        for sub in store.list_subscriptions():
            print(f"{sub.id}\t{sub.name}\tlast_run={sub.last_run_at}")
        return
    sub_id = int(sys.argv[1])
    report_id = run_subscription(sub_id)
    print(f"status: {get_status(sub_id)}")
    if report_id:
        print(f"report #{report_id} created")


if __name__ == "__main__":
    main()
