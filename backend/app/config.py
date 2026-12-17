from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore", hide_input_in_errors=True)

    app_env: Literal["demo", "beta"] = "demo"
    database_url: str = f"sqlite:///{(BASE_DIR / 'wardrobe.db').as_posix()}"
    uploads_dir: str = str(BASE_DIR / "uploads")
    beta_data_dir: Path = BASE_DIR / "beta_data"
    wx_app_id: str = ""
    wx_app_secret: str = Field("", repr=False)
    invite_code: str = Field("", repr=False)
    max_members: int = Field(30, ge=1)
    session_hours: int = Field(24, ge=1, le=168)

    llm_api_key: str = Field("", repr=False)
    llm_base_url: str = ""
    llm_model: str = ""
    dashscope_api_key: str = Field("", repr=False)
    rag_mode: Literal["offline_local", "live_dashscope"] = "offline_local"
    rag_live_enabled: bool = False
    adaptive_context_enabled: bool = True
    mock_llm: bool = True
    seed_demo_data: bool = True
    monthly_budget_yuan: float = Field(10, ge=0, allow_inf_nan=False)
    budget_warn_ratio: float = Field(0.8, gt=0, le=1, allow_inf_nan=False)
    alert_webhook_url: str = Field("", repr=False)
    metrics_bearer_token: str = Field("", repr=False)
    daily_calls_per_user: int = Field(25, ge=1)
    max_output_tokens: int = Field(2200, ge=256, le=8192)
    # 每百万 token 的人民币价格，按输入长度分档。
    input_prices: tuple[float, float, float] = (0.2, 0.6, 1.2)
    output_prices: tuple[float, float, float] = (0.8, 2.4, 4.8)
    model_concurrency: int = Field(2, ge=1, le=10)
    max_image_bytes: int = 10 * 1024 * 1024
    max_image_pixels: int = 25_000_000
    max_image_side: int = 1600
    max_user_images: int = Field(400, ge=1)

    @model_validator(mode="after")
    def validate_environment(self):
        if self.app_env == "beta":
            for name in ("wx_app_id", "wx_app_secret", "invite_code", "llm_api_key", "llm_base_url", "llm_model"):
                if not getattr(self, name).strip():
                    raise RuntimeError(f"内测缺少 {name.upper()}")
            if (not 8 <= len(self.invite_code.strip()) <= 128 or self.invite_code.strip() != self.invite_code
                    or not self.llm_base_url.startswith("https://")):
                raise RuntimeError("内测邀请码须 8 到 128 位，首尾无空格，模型接口必须使用 HTTPS")
            endpoint = urlsplit(self.llm_base_url)
            if (not endpoint.hostname or endpoint.username or endpoint.query or endpoint.fragment or
                    any(c in self.llm_base_url for c in " {}")):
                raise RuntimeError("LLM_BASE_URL 必须是合法的模型接口地址，请替换工作空间占位符")
            if self.mock_llm or self.seed_demo_data:
                raise RuntimeError("内测必须关闭 MOCK_LLM 和 SEED_DEMO_DATA")
            if not all(0 < p < 1e6 for p in self.input_prices + self.output_prices):
                raise RuntimeError("需要配置有效的模型单价")
            root = self.beta_data_dir.resolve()
            if root == BASE_DIR or root.is_relative_to((BASE_DIR / "uploads").resolve()):
                raise RuntimeError("内测需要独立数据目录")
            self.beta_data_dir = root
            self.database_url = f"sqlite:///{(root / 'beta.db').as_posix()}"
            self.uploads_dir = str(root / "private")
        elif not self.mock_llm:
            raise RuntimeError("请使用 APP_ENV=beta 调用真实模型，避免发送演示或旧库数据")
        elif (Path(self.uploads_dir).resolve().is_relative_to(self.beta_data_dir.resolve()) or
              self.database_url.replace("\\", "/").lower().endswith("/beta.db")):
            raise RuntimeError("演示环境不能使用内测数据路径")
        if (self.rag_mode == "live_dashscope" or self.rag_live_enabled) and not self.dashscope_api_key.strip():
            raise RuntimeError("开启云端 RAG 需要配置 DASHSCOPE_API_KEY")
        return self

    @property
    def use_mock(self) -> bool:
        return self.app_env == "demo"

    @property
    def demo_mode(self) -> bool:
        return self.use_mock


settings = Settings()
