import threading
import time

from app.core import store
from app.core.llm import LLM


def start_research(task_id: int, paper_id: int | None, question: str) -> None:
    t = threading.Thread(target=_run, args=(task_id, paper_id, question), daemon=True)
    t.start()


def summarize_papers(paper_ids: list[int], directions: str) -> None:
    """给缺少 AI 摘要的论文逐篇生成摘要（调研来源入库后后台调用，方向语境用调研问题）。"""
    llm = LLM()
    if not llm.available:
        return
    for pid in paper_ids:
        try:
            row = store.get_paper(pid)
            if row is None or row["summary_zh"]:
                continue
            result = llm.summarize_paper(row["title"], row["abstract"] or "", directions)
            if result:
                innovations = result.get("innovations")
                if isinstance(innovations, str):
                    innovations = [innovations]
                store.set_paper_summary(
                    pid,
                    str(result.get("title_zh") or "") or None,
                    str(result.get("summary_zh") or "") or None,
                    innovations if isinstance(innovations, list) else None,
                    str(result.get("relevance_note") or "") or None,
                )
            else:
                print(f"[summary] paper {pid} 生成摘要失败（LLM 返回空或不可解析）")
            time.sleep(0.3)
        except Exception as exc:
            print(f"[research] summarize paper {pid} failed: {exc}")


def sweep_stale_tasks() -> int:
    """服务启动时把上次进程遗留的 running 任务标记为失败（线程已随进程消亡）。"""
    with store.connect() as conn:
        cur = conn.execute(
            "UPDATE research_tasks SET status='failed', error='服务重启导致任务中断，请重新发起',"
            " updated_at=datetime('now','localtime') WHERE status='running'"
        )
        return cur.rowcount


def _run(task_id: int, paper_id: int | None, question: str) -> None:
    try:
        paper = store.get_paper(paper_id) if paper_id else None
        title = (paper["title_zh"] or paper["title"]) if paper else ""

        llm = LLM()
        queries = []
        if llm.available:
            print(f"[research {task_id}] step 1/4: LLM 生成检索式…")
            queries = llm.research_queries(question, title or "")
        if not queries:
            queries = [question.strip()[:100]]
        print(f"[research {task_id}] queries: {queries}")

        from app.fetchers import arxiv as arxiv_fetcher
        from app.fetchers import openalex as openalex_fetcher

        fetched = []
        try:
            print(f"[research {task_id}] step 2/4: arXiv 检索…")
            fetched += arxiv_fetcher.search_phrases(queries, limit=15)
        except Exception as exc:
            print(f"[research {task_id}] arxiv search failed: {exc}")
        try:
            print(f"[research {task_id}] step 3/4: OpenAlex 检索…")
            fetched += openalex_fetcher.search_phrases(queries, limit=15)
        except Exception as exc:
            print(f"[research {task_id}] openalex search failed: {exc}")
        print(f"[research {task_id}] fetched {len(fetched)} papers")

        from app.core.dedup import canonical_key

        seen: dict[str, object] = {}
        for p in fetched:
            key = canonical_key(p)
            if key not in seen:
                seen[key] = p
        top = sorted(
            seen.values(),
            key=lambda p: p.published_at.year if p.published_at else 0,
            reverse=True,
        )[:20]
        if not top:
            store.finish_research_task(task_id, "done", {"brief": "未检索到相关文献，请尝试换个问法。", "picks": []}, [])
            return

        sources = [
            {
                "idx": i,
                "title": p.title,
                "year": p.published_at.year if p.published_at else None,
                "url": p.url_abs or p.url_pdf or "",
                "source": p.source,
            }
            for i, p in enumerate(top)
        ]
        result = None
        if llm.available:
            print(f"[research {task_id}] step 4/4: LLM 综合简报…")
            llm_items = [
                {"idx": i, "title": p.title, "year": sources[i]["year"], "abstract": (p.abstract or "")[:500]}
                for i, p in enumerate(top)
            ]
            result = llm.synthesize_research(question, llm_items)
        if not result or not result.get("brief"):
            lines = [f"{i}. [{s['year'] or '未知'}] {s['title']}" for i, s in enumerate(sources)]
            result = {"brief": "（AI 综合不可用，以下为检索到的相关文献列表）\n" + "\n".join(lines), "picks": []}

        valid_idx = {s["idx"] for s in sources}
        picks = [
            {"idx": p.get("idx"), "reason": str(p.get("reason") or "").strip()}
            for p in (result.get("picks") or [])
            if isinstance(p, dict) and p.get("idx") in valid_idx and str(p.get("reason") or "").strip()
        ]

        # 来源入库（文献库可见），统一打调研 tag；已存在的论文只追加 tag
        tag = f"调研·{question.strip()[:16]}"
        paper_ids: list[int | None] = []
        for p in top:
            try:
                paper_id, _created = store.upsert_paper(p, canonical_key(p))
                store.add_paper_tag(paper_id, tag)
                paper_ids.append(paper_id)
            except Exception as exc:
                print(f"[research {task_id}] ingest paper failed: {exc}")
                paper_ids.append(None)
        for s, pid in zip(sources, paper_ids):
            if pid:
                s["paper_id"] = pid

        store.finish_research_task(task_id, "done", {"brief": result.get("brief") or "", "picks": picks}, sources)

        ids = [pid for pid in paper_ids if pid]
        if ids:
            threading.Thread(target=summarize_papers, args=(ids, question), daemon=True).start()
    except Exception as exc:
        print(f"[research {task_id}] failed: {exc}")
        store.finish_research_task(task_id, "failed", None, None, str(exc)[:500])
