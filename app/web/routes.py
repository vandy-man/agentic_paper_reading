import asyncio
import hashlib
import json
import re
import threading
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.core import pipeline, store
from app.core.research import start_research, summarize_papers
from app.core.llm import LLM
from app.db import loads
from app.fetchers import arxiv as arxiv_fetcher
from app.fetchers import openalex as openalex_fetcher
from app import fetchers as fetchers_pkg
from app.fetchers import SOURCE_LABELS, source_label
from app.models import Direction, Frequency, Subscription

router = APIRouter()
templates = Jinja2Templates(directory="app/web/templates")
templates.env.globals["base"] = settings.base_path.rstrip("/")


def _parse_directions(form) -> list[Direction]:
    directions: list[Direction] = []
    idx = 0
    while f"direction_name_{idx}" in form:
        name = (form.get(f"direction_name_{idx}") or "").strip()
        keywords = [k.strip() for k in (form.get(f"direction_keywords_{idx}") or "").split(",") if k.strip()]
        categories = [c.strip() for c in (form.get(f"direction_categories_{idx}") or "").split(",") if c.strip()]
        topics = [t.strip() for t in (form.get(f"direction_topics_{idx}") or "").split(",") if t.strip()]
        description = (form.get(f"direction_desc_{idx}") or "").strip()
        if name:
            directions.append(
                Direction(
                    name=name,
                    keywords=keywords,
                    categories=categories,
                    openalex_topics=topics,
                    description=description,
                )
            )
        idx += 1
    return directions


def _source_options(sub) -> list[dict]:
    """表单数据源多选框：[(name, label, checked)]；旧值 both 展开为 arxiv+openalex。"""
    names = fetchers_pkg.LEGACY_SOURCE.get(sub.source, None) if sub else None
    if names is None:
        raw = (sub.source if sub else "") or ""
        names = [s.strip() for s in raw.split(",") if s.strip()] or ["arxiv", "openalex"]
    return [
        {"name": n, "label": fetchers_pkg.SOURCE_LABELS.get(n, n), "checked": n in names}
        for n in fetchers_pkg.ADAPTERS
    ]


def _form_to_subscription(form, sub_id: int | None = None) -> Subscription:
    weekdays = [int(w) for w in form.getlist("freq_weekdays") if w.isdigit()]
    frequency = Frequency(
        kind=form.get("freq_kind") or "daily",
        time=(form.get("freq_time") or "07:00")[:5],
        weekdays=weekdays or [0],
        n_days=max(1, int(form.get("freq_n_days") or 2)),
    )
    known = set(fetchers_pkg.ADAPTERS)
    srcs = [s for s in form.getlist("source") if s in known]
    return Subscription(
        id=sub_id,
        name=(form.get("name") or "").strip() or "未命名订阅",
        source=",".join(srcs) or "arxiv,openalex",
        frequency=frequency,
        directions=_parse_directions(form),
        score_threshold=max(0, int(form.get("score_threshold") or 35)),
        max_papers=max(1, int(form.get("max_papers") or 30)),
        enabled=form.get("enabled") != "off",
    )


@router.get("/home")
async def home_alias():
    # 相对跳转：经 code-server 时落在 /proxy/<port>/，直连时落在 /
    return RedirectResponse("./", status_code=307)


@router.get("/")
async def home(request: Request):
    subs = store.list_subscriptions()
    current = dict(request.query_params)
    per_page = 8
    groups = []
    for sub in subs:
        if sub.id is None:
            continue
        ids = store.list_report_ids(sub.id)

        def page_url(p: int, sub_id: int = sub.id, cur: dict = current) -> str:
            # 翻某一组的页时保留其它组的页码参数
            params = dict(cur)
            key = f"p{sub_id}"
            if p > 1:
                params[key] = str(p)
            else:
                params.pop(key, None)
            qs = urlencode(params)
            return f"{settings.base_path.rstrip('/')}/" + (f"?{qs}" if qs else "")

        try:
            page = max(1, int(current.get(f"p{sub.id}", 1)))
        except (TypeError, ValueError):
            page = 1
        pages = max(1, -(-len(ids) // per_page))
        page = min(page, pages)
        reports = []
        for rid in ids[(page - 1) * per_page : (page - 1) * per_page + per_page]:
            rep = store.get_report(rid)
            stats = loads(rep["stats"], {})
            reports.append(
                {
                    "id": rid,
                    "created_at": rep["created_at"],
                    "period_start": rep["period_start"],
                    "period_end": rep["period_end"],
                    "count": stats.get("included", 0),
                }
            )
        page_nums = _page_window(page, pages)
        groups.append(
            {
                "sub": sub,
                "reports": reports,
                "total": len(ids),
                "page": page,
                "pages": pages,
                "page_nums": page_nums,
                "page_urls": {n: page_url(n) for n in page_nums if n != "…"},
                "prev_url": page_url(max(1, page - 1)),
                "next_url": page_url(min(pages, page + 1)),
            }
        )
    return templates.TemplateResponse(request, "home.html", {"groups": groups})


@router.get("/subscriptions")
async def subscriptions(request: Request):
    subs = store.list_subscriptions()
    cards = []
    for sub in subs:
        latest_id = store.latest_report_id(sub.id) if sub.id else None
        due = sub.frequency.next_run(sub.last_run_at)
        cards.append(
            {
                "sub": sub,
                "latest_report_id": latest_id,
                "next_run": due,
                "status": pipeline.get_status(sub.id) if sub.id else {},
                "source_label": source_label(sub.source),
            }
        )
    return templates.TemplateResponse(request, "subscriptions.html", {"cards": cards})


@router.get("/subscriptions/new")
async def subscription_new(request: Request):
    return templates.TemplateResponse(request, "sub_form.html", {"sub": None, "source_options": _source_options(None)})


@router.post("/subscriptions/new")
async def subscription_create(request: Request):
    form = await request.form()
    sub_id = store.create_subscription(_form_to_subscription(form))
    threading.Thread(target=pipeline.run_subscription, args=(sub_id,), daemon=True).start()
    return RedirectResponse(f"{settings.base_path.rstrip('/')}/subscriptions", status_code=303)


@router.get("/subscriptions/{sub_id}/edit")
async def subscription_edit(request: Request, sub_id: int):
    sub = store.get_subscription(sub_id)
    if sub is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "sub_form.html", {"sub": sub, "source_options": _source_options(sub)})


@router.post("/subscriptions/{sub_id}/edit")
async def subscription_update(request: Request, sub_id: int):
    sub = store.get_subscription(sub_id)
    if sub is None:
        raise HTTPException(404)
    updated = _form_to_subscription(await request.form(), sub_id=sub_id)
    updated.last_run_at = sub.last_run_at
    store.update_subscription(updated)
    return RedirectResponse(f"{settings.base_path.rstrip('/')}/subscriptions", status_code=303)


@router.post("/subscriptions/{sub_id}/delete")
async def subscription_delete(sub_id: int):
    store.delete_subscription(sub_id)
    return RedirectResponse(f"{settings.base_path.rstrip('/')}/subscriptions", status_code=303)


@router.post("/api/subscriptions/{sub_id}/run")
async def subscription_run(sub_id: int):
    if store.get_subscription(sub_id) is None:
        raise HTTPException(404)
    threading.Thread(target=pipeline.run_subscription, args=(sub_id,), daemon=True).start()
    return {"ok": True}


@router.post("/api/directions/draft")
async def direction_draft(payload: dict):
    """自然语言描述 → 检索方案草稿：LLM 出关键词/类目/topic 名，topic 名经 OpenAlex 解析成 id。"""
    description = (payload.get("description") or "").strip()
    if not description:
        raise HTTPException(400, "description required")
    llm = LLM()
    if not llm.available:
        raise HTTPException(503, "LLM unavailable")
    profile = llm.draft_search_profile(description)
    if not profile:
        raise HTTPException(502, "LLM returned no usable profile")
    topics, unresolved = openalex_fetcher.resolve_topic_ids(profile.get("topic_names") or [])
    return {
        "keywords": profile.get("keywords") or [],
        "categories": profile.get("categories") or [],
        "topics": topics,
        "unresolved_topics": unresolved,
    }


@router.get("/api/status")
async def status():
    return {str(k): v for k, v in pipeline.status.items()}


@router.post("/api/papers/{paper_id}/trash")
async def paper_trash(paper_id: int, payload: dict):
    if store.get_paper(paper_id) is None:
        raise HTTPException(404)
    trashed = bool(payload.get("trashed", True))
    store.set_paper_deleted(paper_id, trashed)
    return {"ok": True, "trashed": trashed}


@router.post("/api/trash/empty")
async def trash_empty():
    deleted = store.empty_trash()
    return {"ok": True, "deleted": deleted}


@router.post("/api/papers/{paper_id}/mark")
async def mark(paper_id: int, payload: dict):
    if store.get_paper(paper_id) is None:
        raise HTTPException(404)
    rating = payload.get("rating")
    if rating is not None:
        try:
            rating = max(0, min(5, int(rating)))
        except (TypeError, ValueError):
            raise HTTPException(400, "rating must be an integer 0-5")
    result = store.mark_paper(
        paper_id,
        bookmarked=payload.get("bookmarked"),
        is_read=payload.get("is_read"),
        rating=rating,
    )
    return result


@router.post("/api/papers/{paper_id}/urls")
async def paper_update_urls(paper_id: int, payload: dict):
    """原文链接失效后，由用户手动修复原文 / PDF 链接。"""
    def clean(v: str | None) -> str | None:
        if v is None:
            return None
        v = str(v).strip()
        if v and not (v.startswith("http://") or v.startswith("https://")):
            raise HTTPException(400, "链接必须以 http:// 或 https:// 开头")
        return v

    url_abs, url_pdf = clean(payload.get("url_abs")), clean(payload.get("url_pdf"))
    if url_abs is None and url_pdf is None:
        raise HTTPException(400, "没有要修改的链接")
    if not store.update_paper_urls(paper_id, url_abs, url_pdf):
        raise HTTPException(404)
    return {"ok": True, "url_abs": url_abs, "url_pdf": url_pdf}


@router.post("/api/papers/{paper_id}/resummarize")
def paper_resummarize(paper_id: int):
    """手动（重新）生成 AI 摘要。同步调用 LLM（数秒到几十秒），放线程池避免阻塞事件循环。"""
    paper = store.get_paper(paper_id)
    if paper is None:
        raise HTTPException(404)
    llm = LLM()
    if not llm.available:
        raise HTTPException(503, "LLM 不可用")
    try:
        tags = json.loads(paper["tags"] or "[]")
    except (TypeError, json.JSONDecodeError):
        tags = []
    directions = "、".join(t[3:] for t in tags if str(t).startswith("订阅·")) or "搜索推荐与大模型技术"
    result = llm.summarize_paper(paper["title"], paper["abstract"] or "", directions)
    if not result:
        raise HTTPException(502, "生成失败（LLM 返回空或不可解析），请稍后重试")
    innovations = result.get("innovations")
    if isinstance(innovations, str):
        innovations = [innovations]
    store.set_paper_summary(
        paper_id,
        str(result.get("title_zh") or "") or None,
        str(result.get("summary_zh") or "") or None,
        innovations if isinstance(innovations, list) else None,
        str(result.get("relevance_note") or "") or None,
        force=True,
    )
    return {"ok": True, "summary_zh": str(result.get("summary_zh") or "")}


READ_SYSTEM = (
    "你是一位耐心的论文陪读助手，正在陪用户精读一篇论文。以论文给出的信息为主要依据回答问题，"
    "可以补充必要的背景知识帮助理解，但补充时要注明是论文之外的背景。使用简体中文，回答清晰、循序渐进，"
    "善用分点，公式用文本表述。用户可能是该方向的新手，避免使用不解释的术语。"
    "排版使用简单 Markdown：小标题用 ###，重点用 **加粗**，行内术语或代码用反引号包裹，"
    "列表用 - 或 1. 编号；不要使用表格和引用块。"
    "当用户要求画图/可视化时，用 Mermaid 语法输出，按内容选最合适的图类型："
    "模块结构与数据流用 flowchart TD/LR；模块间交互顺序用 sequenceDiagram；"
    "全文结构/概念层级用 mindmap；组件组成与依赖用 classDiagram；状态流转用 stateDiagram-v2；"
    "发展脉络用 timeline；构成占比用 pie；方法二维对比用 quadrantChart；数值对比用 xychart-beta。"
    "每张图单独一个 ```mermaid 代码块，节点标签用简短中文，语法必须严格合法"
    "（节点 id 用英文、标签内避免使用括号等特殊字符），代码块外可配简短文字说明。"
    "除 mermaid 外不要输出其它代码块。"
)


def _read_context(paper) -> str:
    authors = "、".join(loads(paper["authors"], [])[:10])
    innovations = "\n".join(
        f"- {x}" for x in loads(paper["innovations"], [])
    )
    parts = [
        f"论文信息（本次陪读的对象）：",
        f"标题：{paper['title']}",
    ]
    if paper["title_zh"]:
        parts.append(f"中文标题：{paper['title_zh']}")
    if authors:
        parts.append(f"作者：{authors}")
    if paper["abstract"]:
        parts.append(f"摘要：{paper['abstract'][:6000]}")
    if paper["summary_zh"]:
        parts.append(f"AI 摘要：{paper['summary_zh']}")
    if innovations:
        parts.append(f"创新点：\n{innovations}")
    if paper["relevance_note"]:
        parts.append(f"与关注方向的关系：{paper['relevance_note']}")
    return READ_SYSTEM + "\n\n" + "\n".join(parts)


@router.get("/api/papers/{paper_id}/chat")
async def paper_chat_get(paper_id: int, session_id: int | None = None):
    if store.get_paper(paper_id) is None:
        raise HTTPException(404)
    sessions = store.list_paper_chats(paper_id)
    active = session_id if session_id in {s["id"] for s in sessions} else (sessions[0]["id"] if sessions else None)
    messages = store.get_paper_chat(active) if active else []
    return {"sessions": sessions, "session_id": active, "messages": messages}


@router.post("/api/papers/{paper_id}/chat")
async def paper_chat_post(paper_id: int, payload: dict):
    question = (payload.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question required")
    paper = store.get_paper(paper_id)
    if paper is None:
        raise HTTPException(404)
    llm = LLM()
    if not llm.available:
        raise HTTPException(503, "LLM unavailable")
    session_id = payload.get("session_id")
    history = store.get_paper_chat(session_id) if session_id else []
    answer = llm.chat_history(_read_context(paper), history[-12:] + [{"role": "user", "content": question}])
    if not answer or not answer.get("content"):
        raise HTTPException(502, "LLM failed to answer")
    assistant_msg = {"role": "assistant", "content": answer["content"]}
    if answer.get("thinking"):
        assistant_msg["thinking"] = answer["thinking"]
    messages = history + [
        {"role": "user", "content": question},
        assistant_msg,
    ]
    if session_id:
        store.save_paper_chat(session_id, messages)
    else:
        session_id = store.create_paper_chat(paper_id, messages)
    return {
        "session_id": session_id,
        "sessions": store.list_paper_chats(paper_id),
        "messages": messages,
    }


@router.post("/api/papers/{paper_id}/chat/append")
async def paper_chat_append(paper_id: int, payload: dict):
    """把前端构造好的问答（如「原文定位」的结果）写入会话，行为与正常提问一致。"""
    if store.get_paper(paper_id) is None:
        raise HTTPException(404)
    msgs = [
        {"role": m["role"], "content": str(m["content"])}
        for m in (payload.get("messages") or [])
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ]
    if not msgs:
        raise HTTPException(400, "messages required")
    session_id = payload.get("session_id")
    if session_id:
        messages = store.get_paper_chat(session_id) + msgs
        store.save_paper_chat(session_id, messages)
    else:
        session_id = store.create_paper_chat(paper_id, msgs)
        messages = msgs
    return {
        "session_id": session_id,
        "sessions": store.list_paper_chats(paper_id),
        "messages": messages,
    }


@router.post("/api/papers/{paper_id}/chat/stream")
async def paper_chat_stream(paper_id: int, payload: dict):
    question = (payload.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question required")
    paper = store.get_paper(paper_id)
    if paper is None:
        raise HTTPException(404)
    llm = LLM()
    if not llm.available:
        raise HTTPException(503, "LLM unavailable")
    session_id = payload.get("session_id")
    history = store.get_paper_chat(session_id) if session_id else []

    def gen():
        nonlocal session_id
        # 立即发出首帧：让客户端与中间代理尽早进入流式状态
        yield 'data: {"type": "start"}\n\n'
        thinking_parts: list[str] = []
        content_parts: list[str] = []
        had_error = False
        for kind, delta in llm.chat_history_stream(
            _read_context(paper), history[-12:] + [{"role": "user", "content": question}]
        ):
            if kind == "error":
                had_error = True
                yield f"data: {json.dumps({'type': 'error', 'detail': delta}, ensure_ascii=False)}\n\n"
                break
            (thinking_parts if kind == "thinking" else content_parts).append(delta)
            yield f"data: {json.dumps({'type': kind, 'delta': delta}, ensure_ascii=False)}\n\n"
        content = "".join(content_parts).strip()
        if had_error or not content:
            if not had_error:
                yield f"data: {json.dumps({'type': 'error', 'detail': 'LLM failed to answer'}, ensure_ascii=False)}\n\n"
            return
        thinking = "".join(thinking_parts).strip()
        assistant_msg = {"role": "assistant", "content": content}
        if thinking:
            assistant_msg["thinking"] = thinking
        messages = history + [
            {"role": "user", "content": question},
            assistant_msg,
        ]
        if session_id:
            store.save_paper_chat(session_id, messages)
        else:
            session_id = store.create_paper_chat(paper_id, messages)
        yield (
            "data: "
            + json.dumps(
                {
                    "type": "done",
                    "session_id": session_id,
                    "sessions": store.list_paper_chats(paper_id),
                    "messages": messages,
                },
                ensure_ascii=False,
            )
            + "\n\n"
        )

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        # no-transform：code-server 的 compression 中间件据此跳过 gzip，否则 SSE 会被整体缓冲
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


_ARXIV_URL_RE = re.compile(
    r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?|[a-z\-]+/[0-9]{7}(?:v\d+)?)", re.IGNORECASE
)
_ARXIV_BARE_RE = re.compile(
    r"^([0-9]{4}\.[0-9]{4,5}(?:v\d+)?|[a-z\-]+/[0-9]{7}(?:v\d+)?)$", re.IGNORECASE
)
_DOI_URL_RE = re.compile(r"(?:doi\.org/|^)(10\.\d{4,9}/[^\s\"<>]+)$", re.IGNORECASE)


def _parse_paper_query(raw: str) -> tuple[str | None, str | None]:
    """Returns (arxiv_id, doi) parsed from a user-pasted link / id / doi."""
    raw = raw.strip().rstrip(").,;")
    m = _ARXIV_URL_RE.search(raw) or _ARXIV_BARE_RE.match(raw)
    if m:
        return m.group(1), None
    m = _DOI_URL_RE.search(raw)
    if m:
        return None, m.group(1).lower()
    return None, None


async def _ensure_pdf(paper) -> Path:
    """确保论文 PDF 已下载到本地缓存，返回路径。"""
    cache_dir = settings.data_dir / "pdf_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{hashlib.md5(paper['url_pdf'].encode()).hexdigest()}.pdf"
    if not path.exists():
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=120) as client:
                resp = await client.get(
                    paper["url_pdf"],
                    headers={"User-Agent": "Mozilla/5.0 (agentic-paper-reading)"},
                )
            if resp.status_code != 200 or b"%PDF" not in resp.content[:1024]:
                raise HTTPException(502, "failed to fetch pdf")
            path.write_bytes(resp.content)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(502, f"failed to fetch pdf: {exc}")
    return path


def _pdf_text(pdf_path: Path) -> str:
    """提取 PDF 全文（按页标记，缓存到同名 .txt）。"""
    txt_path = pdf_path.with_suffix(".txt")
    if txt_path.exists():
        return txt_path.read_text()
    from pypdf import PdfReader

    parts = []
    try:
        for i, page in enumerate(PdfReader(str(pdf_path)).pages):
            t = (page.extract_text() or "").strip()
            if t:
                parts.append(f"[PAGE {i + 1}]\n{t}")
    except Exception as exc:
        raise HTTPException(502, f"failed to extract pdf text: {exc}")
    text = "\n\n".join(parts)
    txt_path.write_text(text)
    return text


@router.get("/api/papers/{paper_id}/pdf")
async def paper_pdf(paper_id: int):
    """代理论文 PDF（本地缓存），供 pdf.js 同源加载。"""
    paper = store.get_paper(paper_id)
    if paper is None or not paper["url_pdf"]:
        raise HTTPException(404)
    path = await _ensure_pdf(paper)
    return FileResponse(path, media_type="application/pdf")


ALIGN_CHUNK_CHARS = 60000


def _align_chunks(paper_text: str) -> list[str]:
    """按 [PAGE n] 边界把超长全文切成 ≈ALIGN_CHUNK_CHARS 的片段。"""
    if len(paper_text) <= ALIGN_CHUNK_CHARS:
        return [paper_text]
    parts = re.split(r"(?=^\[PAGE \d+\]$)", paper_text, flags=re.M)
    chunks: list[str] = []
    cur = ""
    for part in parts:
        if not part.strip():
            continue
        if cur and len(cur) + len(part) > ALIGN_CHUNK_CHARS:
            chunks.append(cur)
            cur = part
        else:
            cur = cur + "\n\n" + part if cur else part
    if cur.strip():
        chunks.append(cur)
    return chunks[:10]


@router.post("/api/papers/{paper_id}/locate")
async def paper_locate(paper_id: int, payload: dict):
    """划选内容 → 全文 AI 对齐：LLM 读原文（长文分段并行），返回逐字引用供前端精确定位。"""
    q = (payload.get("q") or "").strip()
    if not q:
        raise HTTPException(400, "q required")
    paper = store.get_paper(paper_id)
    if paper is None:
        raise HTTPException(404)
    if not paper["url_pdf"]:
        raise HTTPException(404)
    llm = LLM()
    if not llm.available:
        raise HTTPException(503, "LLM unavailable")
    paper_text = _pdf_text(await _ensure_pdf(paper))
    results = await asyncio.gather(
        *(run_in_threadpool(llm.locate_align, q, c, paper["title"]) for c in _align_chunks(paper_text)),
        return_exceptions=True,
    )
    quotes = [quote for r in results if not isinstance(r, Exception) for quote in r]
    return {"quotes": quotes[:8]}


@router.post("/api/papers/add")
async def paper_add(payload: dict):
    """手动添加文献：贴 arXiv 链接/ID 或 DOI，抓取元数据入库并后台生成 AI 摘要。"""
    raw = (payload.get("query") or "").strip()
    if not raw:
        raise HTTPException(400, "query required")
    arxiv_id, doi = _parse_paper_query(raw)
    paper = arxiv_fetcher.fetch_by_id(arxiv_id) if arxiv_id else None
    if paper is None and doi:
        paper = openalex_fetcher.fetch_by_doi(doi)
    if paper is None:
        raise HTTPException(404, "未找到该文献，支持 arXiv 链接 / arXiv ID / DOI（含 doi.org 链接）")

    from app.core.dedup import canonical_key

    paper_id, created = store.upsert_paper(paper, canonical_key(paper))
    if created:
        store.add_paper_tag(paper_id, "手动添加")
        threading.Thread(
            target=summarize_papers, args=([paper_id], "用户手动收藏的文献"), daemon=True
        ).start()
    row = store.get_paper(paper_id)
    return {
        "paper_id": paper_id,
        "created": created,
        "title": (row["title_zh"] or row["title"]) if row else paper.title,
    }


@router.post("/api/notes")
async def note_create(payload: dict):
    content = (payload.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "content required")
    paper_id = payload.get("paper_id")
    if paper_id is None or store.get_paper(paper_id) is None:
        raise HTTPException(404, "paper not found")
    kind = "manual" if payload.get("kind") == "manual" else "clip"
    limit = 20000 if kind == "manual" else 2000
    return {"id": store.create_note(int(paper_id), content[:limit], kind)}


@router.put("/api/notes/{note_id}")
async def note_update(note_id: int, payload: dict):
    content = (payload.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "content required")
    if not store.update_note(note_id, content[:20000]):
        raise HTTPException(404)
    return {"ok": True}


@router.get("/api/papers/{paper_id}/note")
async def paper_manual_note(paper_id: int):
    """该论文的手写笔记（每篇至多一篇，再次撰写即编辑）。"""
    if store.get_paper(paper_id) is None:
        raise HTTPException(404)
    return store.get_manual_note(paper_id) or {}


@router.delete("/api/notes/{note_id}")
async def note_delete(note_id: int):
    if not store.delete_note(note_id):
        raise HTTPException(404)
    return {"ok": True}


@router.get("/notes")
async def notes_page(request: Request, tag: str = ""):
    notes = [dict(r) for r in store.list_notes(tag=tag or None)]
    for n in notes:
        n["tags_list"] = loads(n["tags"], [])
        n["suggested"] = _suggestions.get(n["id"]) or []
    return templates.TemplateResponse(
        request,
        "notes.html",
        {
            "notes": notes,
            "tag": tag,
            "tags": [(r["tag"], r["cnt"]) for r in store.distinct_note_tags()],
            "untagged": len(store.untagged_note_ids()),
            "suggestion_count": len(_suggestions),
        },
    )


_tagging = {"running": False, "total": 0, "done": 0}
_suggestions: dict[int, list[str]] = {}


def _suggest_tags_worker(ids: list[int]) -> None:
    """分批把未打标笔记交给 LLM 生成标签建议，只存建议、等人确认后入库。"""
    try:
        llm = LLM()
        notes = store.get_notes_by_ids(ids)
        vocab = [r["tag"] for r in store.distinct_note_tags()]
        for i in range(0, len(notes), 40):
            chunk = notes[i : i + 40]
            result = llm.tag_notes(chunk, vocab) if llm.available else None
            if result and isinstance(result.get("results"), list):
                valid_ids = {n["id"] for n in chunk}
                for item in result["results"]:
                    try:
                        nid = int(item.get("id"))
                    except (TypeError, ValueError):
                        continue
                    if nid not in valid_ids or not isinstance(item.get("tags"), list):
                        continue
                    tags, seen = [], set()
                    for t in item["tags"]:
                        t = str(t).strip()
                        if t and len(t) <= 12 and t not in seen:
                            tags.append(t)
                            seen.add(t)
                    if tags:
                        _suggestions[nid] = tags[:3]
                        for t in tags[:3]:
                            if t not in vocab:
                                vocab.append(t)
            _tagging["done"] += len(chunk)
    except Exception as exc:
        print(f"[notes] suggest tags failed: {exc}")
    finally:
        _tagging["running"] = False


@router.post("/api/notes/suggest")
async def notes_suggest_tags():
    if _tagging["running"]:
        raise HTTPException(409, "已有任务在进行中")
    ids = [i for i in store.untagged_note_ids() if i not in _suggestions]
    if not ids:
        return {"started": False, "total": 0}
    _tagging.update(running=True, total=len(ids), done=0)
    threading.Thread(target=_suggest_tags_worker, args=(ids,), daemon=True).start()
    return {"started": True, "total": len(ids)}


@router.get("/api/notes/tag/status")
async def notes_tag_status():
    return _tagging


def _clean_tag(value) -> str:
    t = str(value or "").strip()
    return t if t and len(t) <= 12 else ""


@router.post("/api/notes/apply")
async def notes_apply_suggestions(payload: dict):
    """人确认后的 AI 建议标签入库：items=[{id, tags:[...]}]，与已有标签合并。"""
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "items required")
    ids = []
    for it in items:
        if isinstance(it, dict) and it.get("id") is not None:
            try:
                ids.append(int(it["id"]))
            except (TypeError, ValueError):
                continue
    rows = {r["id"]: r for r in store.get_notes_by_ids(ids)} if ids else {}
    updates = []
    applied = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            nid = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        row = rows.get(nid)
        if row is None:
            continue
        existing = loads(row["tags"], [])
        merged, seen = list(existing), set(existing)
        for t in it.get("tags") or []:
            t = _clean_tag(t)
            if t and t not in seen:
                merged.append(t)
                seen.add(t)
        if merged != existing:
            updates.append((json.dumps(merged[:6], ensure_ascii=False), nid))
        _suggestions.pop(nid, None)
        applied += 1
    if updates:
        store.set_notes_tags(updates)
    return {"applied": applied}


@router.post("/api/notes/tag-manual")
async def notes_tag_manual(payload: dict):
    """手动批量打标：给一批笔记追加同一个标签。"""
    tag = _clean_tag(payload.get("tag"))
    ids = payload.get("ids")
    if not tag:
        raise HTTPException(400, "标签必填（不超过 12 个字）")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, "ids required")
    clean_ids = []
    for i in ids:
        try:
            clean_ids.append(int(i))
        except (TypeError, ValueError):
            continue
    rows = {r["id"]: r for r in store.get_notes_by_ids(clean_ids)}
    updates = []
    for nid, row in rows.items():
        existing = loads(row["tags"], [])
        if tag not in existing:
            updates.append((json.dumps(existing + [tag], ensure_ascii=False), nid))
        _suggestions.pop(nid, None)
    if updates:
        store.set_notes_tags(updates)
    return {"tagged": len(rows)}


@router.post("/api/notes/suggest/discard")
async def notes_discard_suggestions():
    cleared = len(_suggestions)
    _suggestions.clear()
    return {"cleared": cleared}


@router.post("/api/research")
async def research_create(payload: dict):
    question = (payload.get("question") or "").strip()[:600]
    if not question:
        raise HTTPException(400, "question required")
    paper_id = payload.get("paper_id")
    if paper_id is not None and store.get_paper(paper_id) is None:
        raise HTTPException(404, "paper not found")
    task_id = store.create_research_task(paper_id, question)
    start_research(task_id, paper_id, question)
    return {"id": task_id}


@router.get("/api/research/tasks")
async def research_tasks(paper_id: int | None = None):
    return {"tasks": store.list_research_tasks(paper_id)}


@router.get("/research")
async def research_list(request: Request):
    return templates.TemplateResponse(
        request, "research.html", {"tasks": store.list_research_tasks()}
    )


_BRIEF_NUM_BREAK = re.compile(r"([。！？；])\s*(?=(?:\d{1,2}|[一二三四五六七八九十]{1,3})[.、．](?!\d))")


def _format_brief(brief: str) -> str:
    # LLM 有时把编号点挤在一行：句末标点后跟编号标记时补换行（排除 3.5 这类小节号）
    return _BRIEF_NUM_BREAK.sub(r"\1\n", brief or "")


@router.get("/research/{task_id}")
async def research_detail(request: Request, task_id: int):
    task = store.get_research_task(task_id)
    if task is None:
        raise HTTPException(404)
    if isinstance(task["result"], dict) and task["result"].get("brief"):
        task["result"]["brief"] = _format_brief(task["result"]["brief"])
    cards, missing = [], []
    for s in task["sources"]:
        row = store.get_paper_card_row(paper_id=s.get("paper_id"), title=s.get("title"))
        if row:
            row["source_idx"] = s.get("idx")
            row["tags_list"] = loads(row["tags"], [])
            row["authors_list"] = loads(row["authors"], [])
            row["affiliations_list"] = loads(row["affiliations"], [])[:3]
            row["categories_list"] = loads(row["categories"], [])
            row["innovations_list"] = loads(row["innovations"], [])
            row["published_day"] = (row["published_at"] or "")[:10]
            cards.append(row)
        else:
            missing.append(s)
    return templates.TemplateResponse(
        request, "research_detail.html", {"task": task, "cards": cards, "missing_sources": missing}
    )


@router.delete("/api/research/{task_id}")
async def research_delete(task_id: int):
    task = store.get_research_task(task_id)
    if task is None or not store.delete_research_task(task_id):
        raise HTTPException(404)
    tag = f"调研·{task['question'].strip()[:16]}"
    stats = store.cleanup_research_papers(tag)
    return {"ok": True, **stats}


@router.delete("/api/papers/{paper_id}/chat/{session_id}")
async def paper_chat_delete(paper_id: int, session_id: int):
    if not store.delete_paper_chat(paper_id, session_id):
        raise HTTPException(404)
    return {"ok": True, "sessions": store.list_paper_chats(paper_id)}


@router.get("/report/{report_id}")
async def report(request: Request, report_id: int):
    rep = store.get_report(report_id)
    if rep is None:
        raise HTTPException(404)
    sub = store.get_subscription(rep["subscription_id"])
    rows = store.report_paper_rows(report_id)
    for row in rows:
        row["authors_list"] = loads(row["authors"], [])
        row["affiliations_list"] = loads(row["affiliations"], [])[:3]
        row["innovations_list"] = loads(row["innovations"], [])
        row["categories_list"] = loads(row["categories"], [])
        row["tags_list"] = loads(row["tags"], [])
        row["matched_list"] = loads(row["matched_keywords"], [])
        row["published_day"] = (row["published_at"] or "")[:10]
    paper_by_id = {r["paper_id"]: r for r in rows}
    highlights = [
        {"paper": paper_by_id.get(h["paper_id"]), "reason": h["reason"]}
        for h in loads(rep["highlights"], [])
    ]
    highlights = [h for h in highlights if h["paper"]]

    direction_order = [d.name for d in sub.directions] if sub else []
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["direction_name"], []).append(row)
    ordered_groups = [(name, groups[name]) for name in direction_order if name in groups]
    for name, group in groups.items():
        if name not in direction_order:
            ordered_groups.append((name, group))

    prev_id, next_id = store.prev_next_report(report_id)
    return templates.TemplateResponse(
        request,
        "report.html",
        {
            "rep": rep,
            "sub": sub,
            "stats": loads(rep["stats"], {}),
            "highlights": highlights,
            "groups": ordered_groups,
            "prev_id": prev_id,
            "next_id": next_id,
            "trend": store.paper_counts_per_report(rep["subscription_id"]),
            "hot_keywords": store.keyword_freq(rep["subscription_id"]),
        },
    )


@router.get("/archive")
async def archive_alias():
    # 相对跳转到首页（归档已并入首页）：经 code-server 与直连均正确
    return RedirectResponse("./", status_code=307)


@router.delete("/api/reports/{report_id}")
async def report_delete(report_id: int):
    if not store.delete_report(report_id):
        raise HTTPException(404)
    return {"ok": True}


def _lib_url(
    filter_: str,
    rating: int | None,
    sub: int | None,
    sort: str,
    tag: str | None = None,
    page: int = 1,
) -> str:
    params = [f"filter={filter_}"]
    if rating is not None:
        params.append(f"rating={rating}")
    if sub:
        params.append(f"sub={sub}")
    if tag:
        params.append(f"tag={quote(tag)}")
    params.append(f"sort={sort}")
    if page > 1:
        params.append(f"page={page}")
    return f"{settings.base_path.rstrip('/')}/library?" + "&".join(params)


def _page_window(page: int, pages: int, span: int = 2) -> list:
    nums = [n for n in range(1, pages + 1) if n == 1 or n == pages or abs(n - page) <= span]
    out: list = []
    for n in nums:
        if out and n - out[-1] > 1:
            out.append("…")
        out.append(n)
    return out


@router.get("/library")
async def library(
    request: Request,
    filter: str = "all",
    rating: int | None = None,
    sub: int | None = None,
    sort: str | None = None,
    tag: str = "",
    page: int = 1,
    paper: int | None = None,
):
    which = filter if filter in ("all", "bookmarked", "rated", "trash") else "all"
    rating = rating if rating in (0, 1, 2, 3, 4, 5) else None
    if sort not in ("rating", "marked", "published"):
        sort = "rating" if which in ("bookmarked", "rated") else "published"
    per_page = 20
    focus = store.get_paper_card_row(paper_id=paper) if paper is not None else None
    if focus:
        # 单篇定位模式（笔记页 📄 跳转）：只展示这一篇，忽略筛选与分页
        focus["tags_list"] = loads(focus["tags"], [])
        focus["authors_list"] = loads(focus["authors"], [])
        focus["affiliations_list"] = loads(focus["affiliations"], [])[:3]
        focus["categories_list"] = loads(focus["categories"], [])
        focus["innovations_list"] = loads(focus["innovations"], [])
        focus["published_day"] = (focus["published_at"] or "")[:10]
        papers = [focus]
        total = 1
        pages = 1
        page = 1
    else:
        total = store.count_library_papers(which, rating=rating, sub_id=sub, tag=tag or None)
        pages = max(1, -(-total // per_page))
        page = min(max(1, page), pages)
        papers = store.library_papers(
            which, rating=rating, sub_id=sub, sort=sort, tag=tag or None,
            limit=per_page, offset=(page - 1) * per_page,
        )
        for p in papers:
            p["innovations_list"] = loads(p["innovations"], [])
            p["tags_list"] = loads(p["tags"], [])
            p["authors_list"] = loads(p["authors"], [])
            p["affiliations_list"] = loads(p["affiliations"], [])[:3]
            p["categories_list"] = loads(p["categories"], [])
            p["published_day"] = (p["published_at"] or "")[:10]

    def url(
        f: str = which,
        r: int | None = rating,
        s: int | None = sub,
        so: str = sort,
        t: str | None = tag or None,
        p: int = 1,
    ) -> str:
        return _lib_url(f, r, s, so, t, p)

    dist = store.rating_distribution()
    subs = [(s.id, s.name) for s in store.list_subscriptions() if s.id]
    all_tags = store.distinct_paper_tags()
    page_nums = _page_window(page, pages)
    return templates.TemplateResponse(
        request,
        "library.html",
        {
            "papers": papers,
            "focus_paper": bool(focus),
            "filter": which,
            "rating": rating,
            "sub": sub,
            "sort": sort,
            "tag": tag,
            "total": total,
            "page": page,
            "pages": pages,
            "page_nums": page_nums,
            "page_urls": {n: url(p=n) for n in page_nums if n != "…"},
            "prev_url": url(p=max(1, page - 1)),
            "next_url": url(p=min(pages, page + 1)),
            "subs": subs,
            "tags": all_tags,
            "tab_urls": {f: url(f=f) for f in ("all", "bookmarked", "rated", "trash")},
            "rating_clear_url": url(r=None),
            "rating_urls": {r: (url(r=None) if r == rating else url(r=r)) for r in range(1, 6)},
            "unrated_url": url(r=None) if rating == 0 else url(r=0),
            "sort_urls": {k: url(so=k) for k in ("rating", "marked", "published")},
            "sub_clear_url": url(s=None),
            "sub_urls": {sid: (url(s=None) if sid == sub else url(s=sid)) for sid, _ in subs},
            "tag_clear_url": url(t=None),
            "tag_urls": {name: (url(t=None) if name == tag else url(t=name)) for name, _ in all_tags},
        },
    )


@router.get("/search")
async def search(request: Request, q: str = ""):
    results = store.search_papers(q) if q else []
    for p in results:
        p["published_day"] = (p["published_at"] or "")[:10]
        snip = p.get("snip") or ""
        snip = (
            snip.replace("<mark>", "\x01").replace("</mark>", "\x02")
        )
        import html

        p["snip"] = html.escape(snip).replace("\x01", "<mark>").replace("\x02", "</mark>")
    return templates.TemplateResponse(request, "search.html", {"q": q, "results": results})
