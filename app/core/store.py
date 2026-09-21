import json
from datetime import datetime, timedelta

from app.db import connect, loads
from app.models import Direction, FetchedPaper, Frequency, Subscription

DT_FMT = "%Y-%m-%d %H:%M:%S"


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in (DT_FMT, "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value[: len(fmt) + 2], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _row_to_subscription(row) -> Subscription:
    return Subscription(
        id=row["id"],
        name=row["name"],
        source=row["source"],
        frequency=Frequency(**loads(row["frequency"], {})),
        directions=[Direction(**d) for d in loads(row["directions"], [])],
        score_threshold=row["score_threshold"],
        max_papers=row["max_papers"],
        enabled=bool(row["enabled"]),
        last_run_at=_parse_dt(row["last_run_at"]),
        created_at=_parse_dt(row["created_at"]),
    )


def list_subscriptions(enabled: bool | None = None) -> list[Subscription]:
    query = "SELECT * FROM subscriptions"
    if enabled is not None:
        query += " WHERE enabled = ?"
        rows = _query(query, (int(enabled),))
    else:
        rows = _query(query)
    return [_row_to_subscription(r) for r in rows]


def get_subscription(sub_id: int) -> Subscription | None:
    rows = _query("SELECT * FROM subscriptions WHERE id = ?", (sub_id,))
    return _row_to_subscription(rows[0]) if rows else None


def _query(sql: str, params: tuple = ()):
    with connect() as conn:
        return conn.execute(sql, params).fetchall()


def _execute(sql: str, params: tuple = ()):
    with connect() as conn:
        conn.execute(sql, params)


def create_subscription(sub: Subscription) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO subscriptions (name, source, frequency, directions, score_threshold, max_papers, enabled)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sub.name,
                sub.source,
                sub.frequency.model_dump_json(),
                json.dumps([d.model_dump() for d in sub.directions], ensure_ascii=False),
                sub.score_threshold,
                sub.max_papers,
                int(sub.enabled),
            ),
        )
        return cur.lastrowid


def update_subscription(sub: Subscription) -> None:
    _execute(
        "UPDATE subscriptions SET name=?, source=?, frequency=?, directions=?, score_threshold=?,"
        " max_papers=?, enabled=? WHERE id=?",
        (
            sub.name,
            sub.source,
            sub.frequency.model_dump_json(),
            json.dumps([d.model_dump() for d in sub.directions], ensure_ascii=False),
            sub.score_threshold,
            sub.max_papers,
            int(sub.enabled),
            sub.id,
        ),
    )


def delete_subscription(sub_id: int) -> None:
    _execute("DELETE FROM subscriptions WHERE id=?", (sub_id,))


def update_last_run(sub_id: int, when: datetime) -> None:
    _execute("UPDATE subscriptions SET last_run_at=? WHERE id=?", (when.strftime(DT_FMT), sub_id))


def claim_run(sub_id: int, expected_last_run: datetime | None, when: datetime) -> bool:
    """CAS last_run_at：跨进程互斥（CLI 手动跑与调度器并发时只有一个能抢到）。"""
    with connect() as conn:
        cur = conn.execute(
            "UPDATE subscriptions SET last_run_at=? WHERE id=? AND last_run_at IS ?",
            (
                when.strftime(DT_FMT),
                sub_id,
                expected_last_run.strftime(DT_FMT) if expected_last_run else None,
            ),
        )
        return cur.rowcount > 0


def upsert_paper(paper: FetchedPaper, canonical_key: str) -> tuple[int, bool]:
    """Insert or enrich a paper row. Returns (paper_id, created). Never overwrites AI fields."""
    with connect() as conn:
        row = conn.execute(
            "SELECT id, abstract, url_pdf, doi, affiliations FROM papers WHERE canonical_key=?",
            (canonical_key,),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO papers (canonical_key, arxiv_id, doi, title, authors, affiliations, abstract,"
                " url_abs, url_pdf, categories, source, published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    canonical_key,
                    paper.arxiv_id,
                    paper.doi,
                    paper.title,
                    json.dumps(paper.authors, ensure_ascii=False),
                    json.dumps(paper.affiliations, ensure_ascii=False),
                    paper.abstract,
                    paper.url_abs,
                    paper.url_pdf,
                    json.dumps(paper.categories, ensure_ascii=False),
                    paper.source,
                    paper.published_at.isoformat() if paper.published_at else None,
                ),
            )
            return cur.lastrowid, True
        existing_extra = json.loads(row["affiliations"] or "[]")
        affs = existing_extra + [a for a in paper.affiliations if a not in existing_extra]
        conn.execute(
            "UPDATE papers SET abstract=COALESCE(abstract, ?), url_pdf=COALESCE(url_pdf, ?),"
            " doi=COALESCE(doi, ?), affiliations=? WHERE id=?",
            (paper.abstract, paper.url_pdf, paper.doi, json.dumps(affs, ensure_ascii=False), row["id"]),
        )
        return row["id"], False


def get_paper_by_key(canonical_key: str):
    rows = _query("SELECT * FROM papers WHERE canonical_key=?", (canonical_key,))
    return rows[0] if rows else None


def find_paper_by_title(title: str):
    """按规范化标题匹配已有论文（含回收站行）：同文不同 DOI/arXiv 变体跨批次归并用。"""
    from app.core import dedup

    norm = dedup.normalize_title(title)
    if len(norm) < 8:
        return None
    for row in _query("SELECT * FROM papers"):
        if dedup.normalize_title(row["title"] or "") == norm:
            return row
    return None


def merge_duplicate_papers(keeper_id: int, dup_id: int) -> bool:
    """把重复收录的 dup 行并入 keeper：补空字段、迁移引用，然后删除 dup 行（FTS 由触发器清理）。"""
    with connect() as conn:
        keeper = conn.execute("SELECT * FROM papers WHERE id=?", (keeper_id,)).fetchone()
        dup = conn.execute("SELECT * FROM papers WHERE id=?", (dup_id,)).fetchone()
        if keeper is None or dup is None or keeper_id == dup_id:
            return False

        sets, params = [], []
        for field in ("doi", "arxiv_id", "url_abs", "url_pdf", "title_zh", "summary_zh",
                      "innovations", "relevance_note", "published_at"):
            if keeper[field] in (None, "") and dup[field] not in (None, ""):
                sets.append(f"{field}=?")
                params.append(dup[field])
        if (dup["abstract"] or "") and len(dup["abstract"]) > len(keeper["abstract"] or ""):
            sets.append("abstract=?")
            params.append(dup["abstract"])
        for json_field in ("authors", "affiliations", "categories", "tags"):
            base = loads(keeper[json_field], [])
            extra = loads(dup[json_field], [])
            union = base + [x for x in extra if x not in base]
            if union != base:
                sets.append(f"{json_field}=?")
                params.append(json.dumps(union, ensure_ascii=False))
        if sets:
            params.append(keeper_id)
            conn.execute(f"UPDATE papers SET {', '.join(sets)} WHERE id=?", params)

        if conn.execute("SELECT 1 FROM marks WHERE paper_id=?", (keeper_id,)).fetchone() is None:
            conn.execute(
                "UPDATE marks SET paper_id=?, updated_at=datetime('now','localtime') WHERE paper_id=?",
                (keeper_id, dup_id),
            )
        for table in ("paper_chats", "notes"):
            conn.execute(f"UPDATE {table} SET paper_id=? WHERE paper_id=?", (keeper_id, dup_id))

        for row in conn.execute(
            "SELECT DISTINCT report_id FROM report_papers WHERE paper_id=?", (dup_id,)
        ).fetchall():
            clash = conn.execute(
                "SELECT 1 FROM report_papers WHERE report_id=? AND paper_id=?", (row["report_id"], keeper_id)
            ).fetchone()
            if clash is not None:
                conn.execute(
                    "DELETE FROM report_papers WHERE report_id=? AND paper_id=?", (row["report_id"], dup_id)
                )
            else:
                conn.execute(
                    "UPDATE report_papers SET paper_id=? WHERE report_id=? AND paper_id=?",
                    (keeper_id, row["report_id"], dup_id),
                )

        conn.execute("DELETE FROM papers WHERE id=?", (dup_id,))
        return True


def missing_summary_paper_ids() -> list[int]:
    rows = _query("SELECT id FROM papers WHERE summary_zh IS NULL AND deleted_at IS NULL")
    return [r["id"] for r in rows]


def add_paper_tag(paper_id: int, tag: str) -> None:
    with connect() as conn:
        row = conn.execute("SELECT tags FROM papers WHERE id=?", (paper_id,)).fetchone()
        if row is None:
            return
        tags = loads(row["tags"], [])
        if tag not in tags:
            tags.append(tag)
            conn.execute(
                "UPDATE papers SET tags=? WHERE id=?", (json.dumps(tags, ensure_ascii=False), paper_id)
            )


def get_paper(paper_id: int):
    rows = _query("SELECT * FROM papers WHERE id=?", (paper_id,))
    return rows[0] if rows else None


def set_paper_deleted(paper_id: int, deleted: bool) -> None:
    _execute(
        "UPDATE papers SET deleted_at=? WHERE id=?",
        (datetime.now().strftime(DT_FMT) if deleted else None, paper_id),
    )


def empty_trash() -> int:
    """永久删除回收站内全部论文（级联清理 marks/report_papers/paper_chats/FTS）。"""
    with connect() as conn:
        cur = conn.execute("DELETE FROM papers WHERE deleted_at IS NOT NULL")
        return cur.rowcount


def set_paper_summary(
    paper_id: int,
    title_zh: str | None,
    summary_zh: str | None,
    innovations: list[str] | None,
    relevance_note: str | None,
    force: bool = False,
) -> None:
    if force:
        # 重试/重新生成：新值优先，单字段为空时保留旧值
        sql = (
            "UPDATE papers SET title_zh=COALESCE(?, title_zh), summary_zh=COALESCE(?, summary_zh),"
            " innovations=COALESCE(?, innovations), relevance_note=COALESCE(?, relevance_note),"
            " summarized_at=datetime('now','localtime') WHERE id=?"
        )
    else:
        sql = (
            "UPDATE papers SET title_zh=COALESCE(title_zh,?), summary_zh=COALESCE(summary_zh,?),"
            " innovations=COALESCE(innovations,?), relevance_note=COALESCE(relevance_note,?),"
            " summarized_at=datetime('now','localtime') WHERE id=?"
        )
    _execute(
        sql,
        (
            title_zh,
            summary_zh,
            json.dumps(innovations, ensure_ascii=False) if innovations else None,
            relevance_note,
            paper_id,
        ),
    )


def reported_keys_for_subscription(sub_id: int) -> set[str]:
    rows = _query(
        "SELECT p.canonical_key FROM report_papers rp"
        " JOIN reports r ON r.id = rp.report_id"
        " JOIN papers p ON p.id = rp.paper_id"
        " WHERE r.subscription_id = ?",
        (sub_id,),
    )
    return {r["canonical_key"] for r in rows}


def reported_titles_for_subscription(sub_id: int) -> set[str]:
    """该订阅已报告过的标题指纹集合：同题不同 DOI 变体不再重复进报告。"""
    from app.core import dedup

    rows = _query(
        "SELECT DISTINCT p.title FROM report_papers rp"
        " JOIN reports r ON r.id = rp.report_id"
        " JOIN papers p ON p.id = rp.paper_id"
        " WHERE r.subscription_id = ?",
        (sub_id,),
    )
    keys = set()
    for r in rows:
        tkey = dedup.title_key(r["title"] or "")
        if tkey:
            keys.add(tkey)
    return keys


def get_keyword_expansion(sub_id: int, direction_name: str) -> dict | None:
    rows = _query(
        "SELECT terms, updated_at FROM keyword_expansions WHERE subscription_id=? AND direction_name=?",
        (sub_id, direction_name),
    )
    if not rows:
        return None
    return {"terms": loads(rows[0]["terms"], []), "updated_at": _parse_dt(rows[0]["updated_at"])}


def set_keyword_expansion(sub_id: int, direction_name: str, terms: list[str]) -> None:
    _execute(
        "INSERT INTO keyword_expansions (subscription_id, direction_name, terms, updated_at)"
        " VALUES (?,?,?,datetime('now','localtime'))"
        " ON CONFLICT(subscription_id, direction_name)"
        " DO UPDATE SET terms=excluded.terms, updated_at=excluded.updated_at",
        (sub_id, direction_name, json.dumps(terms, ensure_ascii=False)),
    )


def create_report(
    subscription_id: int,
    period_start: datetime,
    period_end: datetime,
    stats: dict,
    highlights: list[dict],
    rows: list[dict],
) -> int:
    """rows: [{paper_id, direction_name, score, matched_keywords, rank}]"""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO reports (subscription_id, period_start, period_end, stats, highlights)"
            " VALUES (?,?,?,?,?)",
            (
                subscription_id,
                period_start.strftime(DT_FMT),
                period_end.strftime(DT_FMT),
                json.dumps(stats, ensure_ascii=False),
                json.dumps(highlights, ensure_ascii=False),
            ),
        )
        report_id = cur.lastrowid
        for row in rows:
            conn.execute(
                "INSERT OR IGNORE INTO report_papers (report_id, paper_id, direction_name, score,"
                " matched_keywords, rank) VALUES (?,?,?,?,?,?)",
                (
                    report_id,
                    row["paper_id"],
                    row["direction_name"],
                    row["score"],
                    json.dumps(row["matched_keywords"], ensure_ascii=False),
                    row["rank"],
                ),
            )
        return report_id


def get_report(report_id: int):
    rows = _query("SELECT * FROM reports WHERE id=?", (report_id,))
    return rows[0] if rows else None


def latest_report_id(sub_id: int) -> int | None:
    rows = _query(
        "SELECT id FROM reports WHERE subscription_id=? ORDER BY created_at DESC, id DESC LIMIT 1", (sub_id,)
    )
    return rows[0]["id"] if rows else None


def list_report_ids(sub_id: int) -> list[int]:
    rows = _query(
        "SELECT id FROM reports WHERE subscription_id=? ORDER BY created_at DESC, id DESC", (sub_id,)
    )
    return [r["id"] for r in rows]


def delete_report(report_id: int) -> bool:
    """删除单期报告（含 report_papers 明细）；论文本身保留在文献库。"""
    with connect() as conn:
        conn.execute("DELETE FROM report_papers WHERE report_id=?", (report_id,))
        cur = conn.execute("DELETE FROM reports WHERE id=?", (report_id,))
        return cur.rowcount > 0


def prev_next_report(report_id: int) -> tuple[int | None, int | None]:
    row = _query("SELECT subscription_id FROM reports WHERE id=?", (report_id,))
    if not row:
        return None, None
    ids = list_report_ids(row[0]["subscription_id"])  # newest first
    if report_id not in ids:
        return None, None
    i = ids.index(report_id)
    return (ids[i + 1] if i + 1 < len(ids) else None), (ids[i - 1] if i > 0 else None)


def report_paper_rows(report_id: int) -> list[dict]:
    rows = _query(
        "SELECT rp.*, p.title, p.title_zh, p.authors, p.affiliations, p.abstract, p.summary_zh,"
        " p.innovations, p.relevance_note, p.arxiv_id, p.doi, p.url_abs, p.url_pdf, p.categories,"
        " p.published_at, p.source, p.tags, m.bookmarked, m.is_read, m.rating"
        " FROM report_papers rp"
        " JOIN papers p ON p.id = rp.paper_id"
        " LEFT JOIN marks m ON m.paper_id = p.id"
        " WHERE rp.report_id=? AND p.deleted_at IS NULL"
        " ORDER BY rp.rank",
        (report_id,),
    )
    return [dict(r) for r in rows]


def paper_counts_per_report(sub_id: int, days: int = 30) -> list[dict]:
    rows = _query(
        "SELECT r.id, date(r.created_at) AS d, COUNT(rp.paper_id) AS n"
        " FROM reports r LEFT JOIN report_papers rp ON rp.report_id = r.id"
        " WHERE r.subscription_id=? GROUP BY r.id ORDER BY r.created_at DESC LIMIT 60",
        (sub_id,),
    )
    by_date: dict[str, int] = {}
    for r in rows:
        by_date[r["d"]] = by_date.get(r["d"], 0) + r["n"]
    today = datetime.now().date()
    out = []
    for i in range(days - 1, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        out.append({"date": d, "count": by_date.get(d, 0)})
    return out


def keyword_freq(sub_id: int, limit: int = 18) -> list[tuple[str, int]]:
    rows = _query(
        "SELECT rp.matched_keywords FROM report_papers rp"
        " JOIN reports r ON r.id = rp.report_id"
        " WHERE r.subscription_id=? ORDER BY r.created_at DESC LIMIT 500",
        (sub_id,),
    )
    freq: dict[str, int] = {}
    for r in rows:
        for kw in loads(r["matched_keywords"], []):
            freq[kw] = freq.get(kw, 0) + 1
    return sorted(freq.items(), key=lambda kv: -kv[1])[:limit]


def list_paper_chats(paper_id: int) -> list[dict]:
    rows = _query(
        "SELECT id, messages, updated_at FROM paper_chats WHERE paper_id=?"
        " ORDER BY updated_at DESC, id DESC",
        (paper_id,),
    )
    sessions = []
    for r in rows:
        msgs = loads(r["messages"], [])
        first_q = next((m.get("content", "") for m in msgs if m.get("role") == "user"), "")
        sessions.append(
            {
                "id": r["id"],
                "updated_at": r["updated_at"],
                "count": len(msgs),
                "preview": first_q[:24] + "…" if len(first_q) > 24 else first_q or "（空会话）",
            }
        )
    return sessions


def get_paper_chat(session_id: int) -> list[dict]:
    rows = _query("SELECT messages FROM paper_chats WHERE id=?", (session_id,))
    return loads(rows[0]["messages"], []) if rows else []


def create_paper_chat(paper_id: int, messages: list[dict]) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO paper_chats (paper_id, messages) VALUES (?,?)",
            (paper_id, json.dumps(messages, ensure_ascii=False)),
        )
        return cur.lastrowid


def save_paper_chat(session_id: int, messages: list[dict]) -> None:
    _execute(
        "UPDATE paper_chats SET messages=?, updated_at=datetime('now','localtime') WHERE id=?",
        (json.dumps(messages, ensure_ascii=False), session_id),
    )


def delete_paper_chat(paper_id: int, session_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM paper_chats WHERE id=? AND paper_id=?", (session_id, paper_id)
        )
        return cur.rowcount > 0


def create_note(paper_id: int, content: str, kind: str = "clip") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO notes (paper_id, content, kind) VALUES (?,?,?)", (paper_id, content, kind)
        )
        return cur.lastrowid


def update_note(note_id: int, content: str) -> bool:
    with connect() as conn:
        cur = conn.execute("UPDATE notes SET content=? WHERE id=?", (content, note_id))
        return cur.rowcount > 0


def get_manual_note(paper_id: int):
    rows = _query(
        "SELECT id, content, tags, created_at FROM notes WHERE paper_id=? AND kind='manual' ORDER BY id DESC LIMIT 1",
        (paper_id,),
    )
    return dict(rows[0]) if rows else None


def list_notes(limit: int = 500, tag: str | None = None) -> list:
    where = " WHERE EXISTS (SELECT 1 FROM json_each(n.tags) WHERE json_each.value = ?)" if tag else ""
    sql = (
        "SELECT n.id, n.content, n.tags, n.created_at, n.paper_id, n.kind,"
        " p.title AS paper_title, p.title_zh AS paper_title_zh"
        " FROM notes n LEFT JOIN papers p ON p.id = n.paper_id"
        f"{where} ORDER BY n.id DESC LIMIT ?"
    )
    return _query(sql, (tag, limit) if tag else (limit,))


def distinct_note_tags() -> list:
    return _query(
        "SELECT je.value AS tag, COUNT(*) AS cnt FROM notes n, json_each(n.tags) je"
        " GROUP BY je.value ORDER BY cnt DESC, je.value"
    )


def untagged_note_ids() -> list[int]:
    return [r["id"] for r in _query("SELECT id FROM notes WHERE tags = '[]' ORDER BY id")]


def get_notes_by_ids(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return [
        dict(r)
        for r in _query(
            "SELECT n.id, n.content, n.tags, n.paper_id,"
            " COALESCE(NULLIF(p.title_zh, ''), p.title, '') AS paper_title"
            " FROM notes n LEFT JOIN papers p ON p.id = n.paper_id"
            f" WHERE n.id IN ({marks}) ORDER BY n.id",
            tuple(ids),
        )
    ]


def set_notes_tags(tagging: list[tuple[str, int]]) -> None:
    """tagging: [(tags_json, note_id), ...]，单事务批量写入。"""
    with connect() as conn:
        conn.executemany("UPDATE notes SET tags=? WHERE id=?", tagging)


def delete_note(note_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
        return cur.rowcount > 0


def create_research_task(paper_id: int | None, question: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO research_tasks (paper_id, question) VALUES (?,?)", (paper_id, question)
        )
        return cur.lastrowid


def get_research_task(task_id: int) -> dict | None:
    rows = _query(
        "SELECT rt.*, p.title AS paper_title, p.title_zh AS paper_title_zh"
        " FROM research_tasks rt LEFT JOIN papers p ON p.id = rt.paper_id"
        " WHERE rt.id=?",
        (task_id,),
    )
    return _research_row(rows[0]) if rows else None


def list_research_tasks(paper_id: int | None = None, limit: int = 100) -> list[dict]:
    sql = (
        "SELECT rt.*, p.title AS paper_title, p.title_zh AS paper_title_zh"
        " FROM research_tasks rt LEFT JOIN papers p ON p.id = rt.paper_id"
    )
    params: tuple = ()
    if paper_id:
        sql += " WHERE rt.paper_id=?"
        params = (paper_id,)
    sql += " ORDER BY rt.id DESC LIMIT ?"
    rows = _query(sql, params + (limit,))
    return [_research_row(r) for r in rows]


def _research_row(r) -> dict:
    return {
        "id": r["id"],
        "paper_id": r["paper_id"],
        "paper_title": r["paper_title_zh"] or r["paper_title"],
        "question": r["question"],
        "status": r["status"],
        "result": loads(r["result"], None),
        "sources": loads(r["sources"], []),
        "error": r["error"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def delete_research_task(task_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM research_tasks WHERE id=?", (task_id,))
        return cur.rowcount > 0


def cleanup_research_papers(tag: str) -> dict:
    """删除调研后清理其来源论文：订阅来源或有用户投入（收藏/评级/笔记/陪读）的只摘掉 tag，其余移入回收站。"""
    rows = _query(
        "SELECT p.id, p.tags,"
        " EXISTS(SELECT 1 FROM report_papers rp WHERE rp.paper_id = p.id) AS from_sub,"
        " COALESCE(m.bookmarked, 0) AS bookmarked, COALESCE(m.rating, 0) AS rating,"
        " EXISTS(SELECT 1 FROM notes n WHERE n.paper_id = p.id) AS has_note,"
        " EXISTS(SELECT 1 FROM paper_chats c WHERE c.paper_id = p.id) AS has_chat"
        " FROM papers p LEFT JOIN marks m ON m.paper_id = p.id"
        " WHERE p.deleted_at IS NULL AND p.tags LIKE ?",
        ("%" + tag + "%",),
    )
    trashed = untagged = 0
    for r in rows:
        tags = loads(r["tags"], [])
        if tag not in tags:
            continue  # LIKE 误命中（tag 是另一调研的前缀），跳过
        if r["from_sub"] or r["bookmarked"] or r["rating"] or r["has_note"] or r["has_chat"]:
            tags.remove(tag)
            _execute(
                "UPDATE papers SET tags=? WHERE id=?",
                (json.dumps(tags, ensure_ascii=False), r["id"]),
            )
            untagged += 1
        else:
            _execute("UPDATE papers SET deleted_at=datetime('now','localtime') WHERE id=?", (r["id"],))
            trashed += 1
    return {"trashed": trashed, "untagged": untagged}


def finish_research_task(
    task_id: int, status: str, result: dict | None, sources: list | None, error: str | None = None
) -> None:
    _execute(
        "UPDATE research_tasks SET status=?, result=?, sources=?, error=?,"
        " updated_at=datetime('now','localtime') WHERE id=?",
        (
            status,
            json.dumps(result, ensure_ascii=False) if result else None,
            json.dumps(sources, ensure_ascii=False) if sources is not None else None,
            error,
            task_id,
        ),
    )


def mark_paper(
    paper_id: int,
    bookmarked: bool | None = None,
    is_read: bool | None = None,
    rating: int | None = None,
) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO marks (paper_id) VALUES (?) ON CONFLICT(paper_id) DO NOTHING", (paper_id,)
        )
        if bookmarked is not None:
            conn.execute(
                "UPDATE marks SET bookmarked=?, updated_at=datetime('now','localtime') WHERE paper_id=?",
                (int(bookmarked), paper_id),
            )
        if is_read is not None:
            conn.execute(
                "UPDATE marks SET is_read=?, updated_at=datetime('now','localtime') WHERE paper_id=?",
                (int(is_read), paper_id),
            )
        if rating is not None:
            conn.execute(
                "UPDATE marks SET rating=?, updated_at=datetime('now','localtime') WHERE paper_id=?",
                (rating, paper_id),
            )
        row = conn.execute(
            "SELECT bookmarked, is_read, rating FROM marks WHERE paper_id=?", (paper_id,)
        ).fetchone()
    return {"bookmarked": bool(row["bookmarked"]), "is_read": bool(row["is_read"]), "rating": row["rating"]}


def library_papers(
    which: str = "all",
    rating: int | None = None,
    sub_id: int | None = None,
    sort: str = "rating",
    tag: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict]:
    where, params = _library_conditions(which, rating, sub_id, tag)
    if which == "trash":
        order = "p.deleted_at DESC"
    else:
        order = {
            "marked": "m.updated_at DESC",
            "published": "p.published_at IS NULL, p.published_at DESC, p.first_seen_at DESC",
        }.get(sort, "COALESCE(m.rating, 0) DESC, m.updated_at DESC, p.first_seen_at DESC")
    dir_cond = " AND r.subscription_id = ?" if sub_id is not None else ""
    sql = (
        "SELECT p.id, p.title, p.title_zh, p.summary_zh, p.innovations, p.relevance_note,"
        " p.authors, p.affiliations, p.abstract, p.categories, p.url_abs, p.url_pdf,"
        " p.published_at, p.source, p.tags, COALESCE(m.bookmarked, 0) AS bookmarked,"
        " COALESCE(m.is_read, 0) AS is_read, COALESCE(m.rating, 0) AS rating,"
        " (SELECT rp.direction_name FROM report_papers rp JOIN reports r ON r.id = rp.report_id"
        f"  WHERE rp.paper_id = p.id{dir_cond} ORDER BY r.created_at DESC LIMIT 1) AS direction_name"
        " FROM papers p LEFT JOIN marks m ON m.paper_id = p.id"
        + (f" WHERE {' AND '.join(where)}" if where else "")
        + f" ORDER BY {order}"
    )
    if limit is not None:
        sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
    rows = _query(sql, tuple(([sub_id] if sub_id is not None else []) + params))
    return [dict(r) for r in rows]


def _library_conditions(
    which: str, rating: int | None, sub_id: int | None, tag: str | None
) -> tuple[list[str], list]:
    where = []
    if which == "trash":
        where.append("p.deleted_at IS NOT NULL")
    else:
        where.append("p.deleted_at IS NULL")
        if which == "bookmarked":
            where.append("m.bookmarked = 1")
        elif which == "rated":
            where.append("m.rating > 0")
    params: list = []
    if rating is not None:
        if rating == 0:
            where.append("COALESCE(m.rating, 0) = 0")
        else:
            where.append("m.rating = ?")
            params.append(rating)
    if tag:
        where.append("p.tags LIKE ?")
        params.append(f'%"{tag}"%')
    if sub_id is not None:
        where.append(
            "p.id IN (SELECT rp.paper_id FROM report_papers rp JOIN reports r ON r.id = rp.report_id"
            " WHERE r.subscription_id = ?)"
        )
        params.append(sub_id)
    return where, params


def count_library_papers(
    which: str = "all",
    rating: int | None = None,
    sub_id: int | None = None,
    tag: str | None = None,
) -> int:
    where, params = _library_conditions(which, rating, sub_id, tag)
    rows = _query(
        "SELECT COUNT(*) AS n FROM papers p LEFT JOIN marks m ON m.paper_id = p.id"
        + (f" WHERE {' AND '.join(where)}" if where else ""),
        tuple(params),
    )
    return rows[0]["n"] if rows else 0


def rating_distribution() -> list[tuple[int, int]]:
    rows = _query(
        "SELECT rating, COUNT(*) AS n FROM marks WHERE rating > 0 GROUP BY rating ORDER BY rating DESC"
    )
    return [(r["rating"], r["n"]) for r in rows]


def distinct_paper_tags() -> list[tuple[str, int]]:
    rows = _query("SELECT tags FROM papers WHERE deleted_at IS NULL AND tags != '[]'")
    freq: dict[str, int] = {}
    for r in rows:
        for t in loads(r["tags"], []):
            freq[t] = freq.get(t, 0) + 1
    return sorted(freq.items(), key=lambda kv: -kv[1])


def get_paper_card_row(paper_id: int | None = None, title: str | None = None) -> dict | None:
    """调研详情页等场景：按 id（或标题兜底）取论文 + 标记状态，供文献库同款卡片渲染。"""
    if paper_id is not None:
        cond, param = "p.id=?", paper_id
    elif title:
        cond, param = "p.title=?", title
    else:
        return None
    rows = _query(
        "SELECT p.id, p.title, p.title_zh, p.summary_zh, p.innovations, p.relevance_note,"
        " p.authors, p.affiliations, p.abstract, p.categories, p.source, p.url_abs, p.url_pdf,"
        " p.tags, p.published_at,"
        " COALESCE(m.bookmarked, 0) AS bookmarked, COALESCE(m.is_read, 0) AS is_read,"
        " COALESCE(m.rating, 0) AS rating"
        f" FROM papers p LEFT JOIN marks m ON m.paper_id = p.id WHERE {cond} AND p.deleted_at IS NULL",
        (param,),
    )
    return dict(rows[0]) if rows else None


def update_paper_urls(paper_id: int, url_abs: str | None, url_pdf: str | None) -> bool:
    """原文失效后由用户手动修复链接；None 表示不改，空串表示清空。"""
    sets, params = [], []
    if url_abs is not None:
        sets.append("url_abs=?")
        params.append(url_abs.strip())
    if url_pdf is not None:
        sets.append("url_pdf=?")
        params.append(url_pdf.strip())
    if not sets:
        return False
    params.append(paper_id)
    with connect() as conn:
        cur = conn.execute(f"UPDATE papers SET {', '.join(sets)} WHERE id=? AND deleted_at IS NULL", params)
        return cur.rowcount > 0


def search_papers(q: str, limit: int = 50) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    has_cjk = any("一" <= ch <= "鿿" for ch in q)
    snippet_col = 3 if has_cjk else 2  # 3=summary_zh, 2=abstract
    if len(q) >= 3:
        rows = _query(
            "SELECT p.id, p.title, p.title_zh, p.summary_zh, p.abstract, p.url_abs, p.published_at,"
            " m.bookmarked, m.is_read,"
            " snippet(papers_fts, ?, '<mark>', '</mark>', '…', 24) AS snip"
            " FROM papers_fts JOIN papers p ON p.id = papers_fts.rowid"
            " LEFT JOIN marks m ON m.paper_id = p.id"
            " WHERE papers_fts MATCH ? AND p.deleted_at IS NULL LIMIT ?",
            (snippet_col, q, limit),
        )
    else:
        like = f"%{q}%"
        rows = _query(
            "SELECT p.id, p.title, p.title_zh, p.summary_zh, p.abstract, p.url_abs, p.published_at,"
            " m.bookmarked, m.is_read, NULL AS snip"
            " FROM papers p LEFT JOIN marks m ON m.paper_id = p.id"
            " WHERE p.deleted_at IS NULL AND (p.title LIKE ? OR p.title_zh LIKE ? OR p.summary_zh LIKE ?"
            " OR p.abstract LIKE ? OR p.authors LIKE ?) LIMIT ?",
            (like, like, like, like, like, limit),
        )
    return [dict(r) for r in rows]
