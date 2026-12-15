from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    database_url: str = f"sqlite:///{(BASE_DIR / 'wardrobe.db').as_posix()}"
    uploads_dir: str = str(BASE_DIR / "uploads")

    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""

    mock_llm: bool = True
    seed_demo_data: bool = True

    max_image_bytes: int = 10 * 1024 * 1024  # 10MB
    max_image_pixels: int = 25_000_000
    max_image_side: int = 1600

    @property
    def use_mock(self) -> bool:
        # 未配置真实 Key 时始终走演示引擎，保证开箱即用
        return self.mock_llm or not self.llm_api_key

    @property
    def demo_mode(self) -> bool:
        return self.use_mock


settings = Settings()
