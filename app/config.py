from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    model_config = {"env_prefix": "APR_", "env_file": ".env", "extra": "ignore"}

    data_dir: Path = Path("data")
    db_path: Path | None = None

    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_auth_token: str | None = None

    default_max_papers: int = 30
    first_run_lookback_days: int = 7
    # 每次抓取至少回看的天数（窗口 = min(上次运行, now - N 天)），配合去重兜底，避免漏掉早前发布的论文
    min_lookback_days: int = 14
    scheduler_tick_seconds: int = 60

    # URL 前缀（VS Code proxy 模式下为 /proxy/<port>/），仅用于页面链接生成
    base_path: str = ""

    @property
    def resolved_db_path(self) -> Path:
        if self.db_path:
            return self.db_path
        return self.data_dir / "papers.db"


settings = Settings()
