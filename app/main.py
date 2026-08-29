import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import scheduler
from app.core.research import sweep_stale_tasks, summarize_papers
from app.core.store import missing_summary_paper_ids
from app.db import init_db
from app.web.routes import router

STATIC_DIR = Path(__file__).parent / "web" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    n = sweep_stale_tasks()
    if n:
        print(f"[research] {n} 个上次遗留的 running 任务已标记失败")
    # 摘要生成偶发失败（LLM 输出格式问题）时静默缺摘要，启动时后台补扫
    pending = missing_summary_paper_ids()
    if pending:
        print(f"[summary] 启动补扫 {len(pending)} 篇缺摘要论文")
        threading.Thread(
            target=summarize_papers, args=(pending, "搜索推荐与大模型技术"), daemon=True
        ).start()
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="Agentic Paper Reading", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(router)
