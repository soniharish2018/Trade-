"""Environment configuration. Secrets come from the environment or .env, never from code."""

from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BROKERS = {"zerodha": "Zerodha", "upstox": "Upstox"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Core
    database_url: str = "postgresql://indexdesk:indexdesk@db:5432/indexdesk"
    public_base_url: str = "http://localhost:8000"
    app_token: SecretStr  # the phone signs in with this
    secret_key: SecretStr  # encrypts the broker session at rest
    log_level: str = "INFO"

    # The broker that logs in, streams prices and takes the orders: zerodha or upstox
    broker: str = "zerodha"
    # Send orders over IPv4 only; set false if the IP you whitelisted is an IPv6 address
    orders_ipv4: bool = Field(True, validation_alias=AliasChoices("orders_ipv4", "kite_orders_ipv4"))

    # Zerodha Kite Connect: live prices, history, option chain, orders
    kite_api_key: str = ""
    kite_api_secret: SecretStr = SecretStr("")
    kite_base_url: str = "https://api.kite.trade"
    kite_ws_url: str = "wss://ws.kite.trade"
    kite_login_url: str = "https://kite.zerodha.com/connect/login"

    # Upstox: the API key and secret of your app at account.upstox.com/developer/apps. The redirect URL registered
    # there must be this server's address followed by /api/upstox/callback (PUBLIC_BASE_URL, or UPSTOX_REDIRECT_URL).
    upstox_api_key: str = ""
    upstox_api_secret: SecretStr = SecretStr("")
    upstox_redirect_url: str = ""
    upstox_algo_name: str = ""  # only for an algo registered with the exchange; sent as X-Algo-Name
    upstox_login_url: str = "https://api.upstox.com/v2/login/authorization/dialog"
    upstox_hft_url: str = "https://api-hft.upstox.com"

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

    # Optional: Upstox's free read-only Analytics token adds overseas indices, FII/DII and the exchange calendar, and acts
    # as a second live price feed. With BROKER=upstox it also keeps prices flowing before the day's login.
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

    @field_validator("public_base_url", "upstox_base_url", "upstox_hft_url", "kite_base_url", "hf_base_url")
    @classmethod
    def _no_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("broker")
    @classmethod
    def _known_broker(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in BROKERS:
            raise ValueError("must be zerodha or upstox")
        return v

    @model_validator(mode="after")
    def _broker_keys(self) -> Settings:
        if self.broker == "zerodha" and not (self.kite_api_key and self.kite_api_secret.get_secret_value()):
            raise ValueError("BROKER=zerodha needs KITE_API_KEY and KITE_API_SECRET")
        if self.broker == "upstox" and not (self.upstox_api_key and self.upstox_api_secret.get_secret_value()):
            raise ValueError("BROKER=upstox needs UPSTOX_API_KEY and UPSTOX_API_SECRET")
        return self

    @property
    def broker_name(self) -> str:
        return BROKERS[self.broker]

    @property
    def upstox_callback(self) -> str:
        """Must match a redirect URL registered in the Upstox app, character for character."""
        return self.upstox_redirect_url or f"{self.public_base_url}/api/upstox/callback"

    def order(self, name: str) -> list[str]:
        return [p.strip() for p in getattr(self, name).split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
