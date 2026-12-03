"""Settings read from environment only (docker compose injects .env)."""
from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TRADE_SYMBOLS = ["XAUUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT"]
SYMBOL_MARKET = {"XAUUSDT": "forex", "BTCUSDT": "crypto", "ETHUSDT": "crypto", "SOLUSDT": "crypto"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    # Facebook
    page_id: str = Field("", validation_alias="PAGE_ID")
    access_token: str = Field("", validation_alias="ACCESS_TOKEN")
    meta_app_id: str = Field("", validation_alias="META_APP_ID")
    meta_app_secret: str = Field("", validation_alias="META_APP_SECRET")
    auto_publish: bool = Field(False, validation_alias="AUTO_PUBLISH")

    # Schedule
    timezone: str = Field("Asia/Manila", validation_alias="TIMEZONE")
    news_times: str = Field("07:00,07:30", validation_alias="NEWS_TIMES")
    recap_time: str = Field("20:00", validation_alias="RECAP_TIME")

    # LLM
    openrouter_key: str = Field("", validation_alias=AliasChoices("OPEN_ROUTER_KEY", "OPENROUTER_API_KEY"))
    openrouter_model: str = Field("", validation_alias="OPENROUTER_MODEL")
    openrouter_fallbacks: str = Field("", validation_alias="OPENROUTER_FALLBACK_MODELS")
    openrouter_base_url: str = Field("https://openrouter.ai/api/v1", validation_alias="OPENROUTER_BASE_URL")

    # Telegram
    telegram_bot_token: str = Field("", validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field("", validation_alias="TELEGRAM_CHAT_ID")

    # Binance futures testnet (accepts the misspelled TESNET name too)
    binance_key: str = Field("", validation_alias=AliasChoices("BINANCE_TESTNET_KEY", "BINANCE_TESNET_KEY"))
    binance_secret: str = Field("", validation_alias="BINANCE_TESTNET_SECRET")
    binance_base_url: str = Field("https://testnet.binancefuture.com", validation_alias="BINANCE_BASE_URL")

    # Trading / risk
    mode: str = Field("paper", validation_alias="MODE")
    live_confirm: str = Field("", validation_alias="LIVE_CONFIRM")
    risk_pct: float = Field(1.0, validation_alias="RISK_PCT")
    min_rr: float = Field(2.0, validation_alias="MIN_RR")
    daily_loss_cap_pct: float = Field(3.0, validation_alias="DAILY_LOSS_CAP_PCT")
    start_equity: float = Field(10000.0, validation_alias="START_EQUITY")

    # Storage
    db_path: str = Field("data/finagent.db", validation_alias="DB_PATH")
    export_dir: str = Field("exports", validation_alias="EXPORT_DIR")

    @property
    def live_unlocked(self) -> bool:
        return self.mode == "live" and self.live_confirm == "I_UNDERSTAND_THIS_USES_REAL_MONEY"

    @property
    def news_time_list(self) -> list[str]:
        return [t.strip() for t in self.news_times.split(",") if t.strip()]

    @property
    def model_chain(self) -> list[str]:
        chain = [self.openrouter_model] + [m.strip() for m in self.openrouter_fallbacks.split(",")]
        return [m for m in chain if m]


@lru_cache
def get_settings() -> Settings:
    return Settings()
