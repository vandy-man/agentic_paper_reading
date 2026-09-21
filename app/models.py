from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

FrequencyKind = Literal["daily", "weekly", "every_n_days"]


class Direction(BaseModel):
    name: str
    keywords: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    # OpenAlex topic 过滤（形如 T10382 的 topic id，逗号分隔录入；空则只用关键词检索）
    openalex_topics: list[str] = Field(default_factory=list)
    # 自然语言描述关注点（可空）：填写后可由 AI 生成检索方案；也用于 LLM 复判/精选时理解意图
    description: str = ""


class Frequency(BaseModel):
    kind: FrequencyKind = "daily"
    time: str = "07:00"
    weekdays: list[int] = Field(default_factory=lambda: [0])
    n_days: int = 2

    def next_run(self, last_run: datetime | None) -> datetime | None:
        """First scheduled slot strictly after last_run; None means due immediately."""
        if last_run is None:
            return None
        hour, minute = map(int, self.time.split(":")[:2])

        def is_scheduled_day(d: datetime) -> bool:
            if self.kind == "weekly":
                return d.weekday() in self.weekdays
            if self.kind == "every_n_days":
                return (d.date() - last_run.date()).days % max(1, self.n_days) == 0
            return True

        candidate = last_run.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= last_run:
            candidate += timedelta(days=1)
        steps = 0
        while not is_scheduled_day(candidate) and steps < 400:
            candidate += timedelta(days=1)
            steps += 1
        return candidate


class Subscription(BaseModel):
    id: int | None = None
    name: str
    # 逗号分隔的数据源 adapter 名（arxiv/openalex/weixin），"both" 为旧值的兼容写法
    source: str = "both"
    frequency: Frequency = Field(default_factory=Frequency)
    directions: list[Direction] = Field(default_factory=list)
    score_threshold: int = 35
    max_papers: int = 30
    enabled: bool = True
    last_run_at: datetime | None = None
    created_at: datetime | None = None


class FetchedPaper(BaseModel):
    arxiv_id: str | None = None
    doi: str | None = None
    title: str
    authors: list[str] = Field(default_factory=list)
    affiliations: list[str] = Field(default_factory=list)
    abstract: str | None = None
    url_abs: str | None = None
    url_pdf: str | None = None
    categories: list[str] = Field(default_factory=list)
    published_at: datetime | None = None
    source: str
    # 命中的检索词（如公众号文章按关键词搜到）：作为相关性保底证据参与评分
    search_terms: list[str] = Field(default_factory=list)


class ScoredPaper(BaseModel):
    paper: FetchedPaper
    direction_name: str
    score: int
    matched_keywords: list[str]
    matched_categories: list[str]
