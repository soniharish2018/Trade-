"""Environment configuration. Secrets come from the environment or .env, never from code."""

from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Core
    database_url: str = "postgresql://indexdesk:indexdesk@db:5432/indexdesk"
    public_base_url: str = "http://localhost:8000"
    app_token: SecretStr  # the phone signs in with this
    secret_key: SecretStr  # encrypts the Kite session at rest
    log_level: str = "INFO"

    # Zerodha Kite Connect: live prices, history, option chain, orders
    kite_api_key: str
    kite_api_secret: SecretStr
    kite_base_url: str = "https://api.kite.trade"
    kite_ws_url: str = "wss://ws.kite.trade"
    kite_login_url: str = "https://kite.zerodha.com/connect/login"
    kite_orders_ipv4: bool = True  # send orders over IPv4 only; set false if the IP you whitelisted is an IPv6 address

    # Hugging Face Inference Providers
    hf_token: SecretStr
    hf_base_url: str = "https://router.huggingface.co/v1"
    hf_daily_budget_usd: float = 3.0
    hf_bill_to: str = ""  # a Hugging Face organization to bill instead of your personal account
    # Scout: reads every index every 5 minutes, cheap and fast. Decider: strongest open model, consulted only when the
    # scout sees a trade, and its levels are the ones traded. Both can be changed in the app.
    scout_model: str = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    decider_model: str = "moonshotai/Kimi-K3.1-Pro"
    manage_model: str = ""  # empty: the decider manages open trades
    news_model: str = "deepseek-ai/DeepSeek-V4.1-Flash-1214"

    # Optional: Upstox's free read-only token adds overseas indices, FII/DII and the exchange calendar, and acts as a
    # second live price feed.
    upstox_access_token: SecretStr | None = None
    upstox_base_url: str = "https://api.upstox.com"
    upstox_ws_url: str = "wss://api.upstox.com/v3/feed/market-data-feed"
    upstox_assets_url: str = "https://assets.upstox.com/market-quote/instruments/exchange"

    # Optional: Firebase service-account file for push alerts
    fcm_credentials_file: str | None = None
    fcm_base_url: str = "https://fcm.googleapis.com"
    google_token_url: str = "https://oauth2.googleapis.com/token"

    # Provider order per job
    live_feed_order: str = "kite,upstox"
    candles_order: str = "kite,upstox"
    chain_order: str = "kite,upstox"

    news_poll_s: int = 45
    global_poll_s: int = 30
    chain_resync_s: int = 60

    @field_validator("app_token", "secret_key")
    @classmethod
    def _strong_enough(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 24:
            raise ValueError("must be at least 24 characters; make one with: openssl rand -hex 32")
        return v

    @field_validator("public_base_url", "upstox_base_url", "kite_base_url", "hf_base_url")
    @classmethod
    def _no_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    def order(self, name: str) -> list[str]:
        return [p.strip() for p in getattr(self, name).split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
