"""Environment-driven configuration via pydantic-settings."""

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Server
    host: str = "0.0.0.0"
    port: int = 5030
    log_level: str = "INFO"

    # Claude Agent SDK
    model: str = "claude-sonnet-4-6"
    max_agent_turns: int = 15
    # 90s accommodates 3-6 tool calls (chart screenshot can take ~10s; natgas_central
    # scrape takes 15-25s on cache miss). Shorter runs are cheaper; 90s is the ceiling.
    analyst_timeout_seconds: int = 90
    # Discovery agent (NatGasAgent) does a broader scan: 5 playbooks, pattern-detection,
    # S/R, swings, aggregated 4H/1D/1W indicator series. Fires multiple times per day.
    # The experimental scout's new prompt (trigger grammar + structure snapshot + plain-
    # English summary + reasoning) pushes typical runs to 6-7 min, so we need headroom
    # above the median. 720s = 12 min ceiling. Most runs still finish in ~2-3 min.
    discovery_timeout_seconds: int = 720

    # DB (TradeLab SQL Server)
    db_server: str = "localhost"
    db_name: str = "trading"
    db_user: str = "sa"
    db_password: str = ""
    db_driver: str = "ODBC Driver 18 for SQL Server"
    db_trust_cert: bool = True
    # Encrypt=no is appropriate when connecting via SSH tunnel (the SSH layer encrypts
    # the data). On EC2 with a direct localhost connection, Encrypt=yes is preferred.
    db_encrypt: bool = True

    # News APIs
    eia_api_key: str = ""
    finnhub_api_key: str = ""

    # Natural Gas Central (paywalled, NG only)
    natgas_central_email: str = ""
    natgas_central_password: str = ""
    natgas_central_url: str = "https://natgascentral.com/dailyreports/"

    # Safety
    # fail_open_on_analyst_error: if the agent crashes/times out, should we default
    # to ALLOW (analyst is advisory) or BLOCK (analyst is a hard guardrail)?
    # 2026-04-23: flipped to False per user directive — the agent is the only guardrail,
    # no trade without a successful review.
    fail_open_on_analyst_error: bool = False
    max_signals_per_5h_window: int = 25

    # Playwright MCP for chart screenshots is slow on cold start (15–30s) and
    # requires Node. Disable to force structured-only runs for smoke tests or
    # when chart screenshots aren't worth the latency.
    enable_playwright_chart_tools: bool = True

    def db_connection_string(self) -> str:
        encrypt = "yes" if self.db_encrypt else "no"
        trust = "yes" if self.db_trust_cert else "no"
        return (
            f"DRIVER={{{self.db_driver}}};"
            f"SERVER={self.db_server};"
            f"DATABASE={self.db_name};"
            f"UID={self.db_user};"
            f"PWD={self.db_password};"
            f"Encrypt={encrypt};"
            f"TrustServerCertificate={trust};"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
