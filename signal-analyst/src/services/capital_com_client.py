"""Minimal Capital.com REST client used by the experimental NG pipeline.

The production trading path goes through TradeLab-Backend's CapitalComService
(which is fully featured + integrated with PositionMonitor + DCA). For the
experimental pipeline we deliberately bypass all that and talk to Capital.com
directly, so the experiment runs in complete isolation from the production
trades / dca_groups / analyst_reviews state.

Three endpoints used:
  POST   /api/v1/session       — authenticate, get CST + X-SECURITY-TOKEN
  POST   /api/v1/positions     — place a trade (with optional broker stop)
  DELETE /api/v1/positions/{dealId} — close an open position by dealId
  GET    /api/v1/positions/{dealId} — fetch live position (PnL, current price)

Credentials are read from /var/www/api/tradeit-api/tradingsettings.json on EC2
(same source as TradeLab-Backend, single source of truth). On other hosts the
client expects CAPITAL_API_KEY / CAPITAL_IDENTIFIER / CAPITAL_PASSWORD env vars.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api-capital.backend-capital.com"
TRADINGSETTINGS_PATHS = [
    Path("/var/www/api/tradeit-api/tradingsettings.json"),
    Path(__file__).resolve().parent.parent.parent / "tradingsettings.json",  # local dev fallback
]


def _load_creds() -> dict[str, str]:
    """Load Capital.com creds. EC2: from tradingsettings.json. Local dev: env vars."""
    for path in TRADINGSETTINGS_PATHS:
        if path.exists():
            try:
                with open(path) as f:
                    cfg = json.load(f)
                cc = cfg.get("CapitalCom", {})
                if cc.get("ApiKey") and cc.get("Identifier") and cc.get("Password"):
                    return {
                        "api_key":    cc["ApiKey"],
                        "identifier": cc["Identifier"],
                        "password":   cc["Password"],
                        "base_url":   cc.get("BaseUrl") or DEFAULT_BASE_URL,
                    }
            except Exception as e:
                log.warning("could not read creds from %s: %s", path, e)

    return {
        "api_key":    os.environ.get("CAPITAL_API_KEY", ""),
        "identifier": os.environ.get("CAPITAL_IDENTIFIER", ""),
        "password":   os.environ.get("CAPITAL_PASSWORD", ""),
        "base_url":   os.environ.get("CAPITAL_BASE_URL", DEFAULT_BASE_URL),
    }


class CapitalComError(Exception):
    """Raised when Capital.com returns an error response."""


class CapitalComClient:
    """Thin synchronous wrapper. Re-auths automatically on 401."""

    def __init__(self, timeout: float = 20.0):
        c = _load_creds()
        if not c["api_key"] or not c["identifier"] or not c["password"]:
            raise CapitalComError("Capital.com creds missing — check tradingsettings.json or env")
        self._creds = c
        self._client = httpx.Client(base_url=c["base_url"], timeout=timeout)
        self._cst: str | None = None
        self._security_token: str | None = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CapitalComClient":
        return self

    def __exit__(self, *a) -> None:
        self.close()

    # ─── Auth ──────────────────────────────────────────────────────────────────

    def authenticate(self) -> None:
        r = self._client.post(
            "/api/v1/session",
            json={"identifier": self._creds["identifier"], "password": self._creds["password"]},
            headers={"X-CAP-API-KEY": self._creds["api_key"], "Content-Type": "application/json"},
        )
        if r.status_code != 200:
            raise CapitalComError(f"auth failed: HTTP {r.status_code}: {r.text[:300]}")
        self._cst = r.headers.get("CST")
        self._security_token = r.headers.get("X-SECURITY-TOKEN")
        if not self._cst or not self._security_token:
            raise CapitalComError("auth response missing CST or X-SECURITY-TOKEN headers")
        log.info("Capital.com authenticated")

    def _auth_headers(self) -> dict[str, str]:
        if not self._cst or not self._security_token:
            self.authenticate()
        return {
            "CST": self._cst or "",
            "X-SECURITY-TOKEN": self._security_token or "",
            "Content-Type": "application/json",
        }

    def _request_with_retry(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Issue a request; on 401, re-auth once and retry."""
        for attempt in (1, 2):
            headers = kwargs.pop("headers", {}) | self._auth_headers()
            r = self._client.request(method, path, headers=headers, **kwargs)
            if r.status_code != 401 or attempt == 2:
                return r
            log.info("Capital.com 401 — re-authenticating and retrying")
            self._cst = None
            self.authenticate()
        return r  # type: ignore[return-value]

    # ─── Position operations ───────────────────────────────────────────────────

    def create_position(
        self,
        *,
        epic: str,
        direction: str,        # "BUY" | "SELL"
        size: float,
        stop_level: float | None = None,
        profit_level: float | None = None,
    ) -> dict[str, Any]:
        """Place a market position with optional broker-side stop. Returns the
        raw deal-reference response. Use get_deal_confirmation(dealReference) to
        get the filled price + dealId.
        """
        payload: dict[str, Any] = {
            "epic":           epic,
            "direction":      direction.upper(),
            "size":           size,
            "guaranteedStop": False,
            "forceOpen":      True,
        }
        if stop_level is not None:
            payload["stopLevel"] = stop_level
        if profit_level is not None:
            payload["profitLevel"] = profit_level

        r = self._request_with_retry("POST", "/api/v1/positions", json=payload)
        if r.status_code >= 400:
            raise CapitalComError(f"create_position HTTP {r.status_code}: {r.text[:500]}")
        return r.json()

    def get_deal_confirmation(self, deal_reference: str) -> dict[str, Any]:
        """After place_position, look up the actual fill details (price, dealId)."""
        r = self._request_with_retry("GET", f"/api/v1/confirms/{deal_reference}")
        if r.status_code >= 400:
            raise CapitalComError(f"deal confirmation HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def get_position(self, deal_id: str) -> dict[str, Any] | None:
        """Fetch live position state by dealId. Returns None on 404 (position closed)."""
        r = self._request_with_retry("GET", f"/api/v1/positions/{deal_id}")
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise CapitalComError(f"get_position HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def list_positions(self, epic_filter: str | None = None) -> list[dict[str, Any]]:
        """Fetch ALL open positions on the account. If epic_filter is set,
        returns only positions whose market.epic matches it. Used by pre-flight
        guards to detect existing exposure on the instrument before placing
        a new trade — belt-and-suspenders alongside the DB check, so we never
        stack two positions on the same instrument even if DB state drifts
        from the broker.
        """
        r = self._request_with_retry("GET", "/api/v1/positions")
        if r.status_code >= 400:
            raise CapitalComError(f"list_positions HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        positions = data.get("positions", []) or []
        if epic_filter:
            return [p for p in positions
                    if ((p.get("market") or {}).get("epic") or "").upper() == epic_filter.upper()]
        return positions

    def close_position(self, deal_id: str) -> dict[str, Any]:
        """Close a position at market. Returns the deal-reference response;
        use get_deal_confirmation() to look up the realized exit price."""
        r = self._request_with_retry("DELETE", f"/api/v1/positions/{deal_id}")
        if r.status_code >= 400:
            raise CapitalComError(f"close_position HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def get_trade_transactions(
        self,
        *,
        from_iso: str | None = None,
        to_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch realized TRADE transactions (one per closed position) from
        Capital.com's transaction history. Each transaction includes the
        dealId of the position that closed, the realized P/L (`size` field
        in account currency), and the close timestamp. Used by the watcher
        when reconciling a not-at-broker position to capture the actual
        P/L instead of writing the stop level as a placeholder.

        Pass `from_iso` / `to_iso` as 'YYYY-MM-DDTHH:MM:SS' UTC; omit for
        the broker's default window (last 10 minutes).
        """
        params: dict[str, Any] = {"type": "TRADE"}
        if from_iso:
            params["from"] = from_iso
        if to_iso:
            params["to"] = to_iso
        r = self._request_with_retry("GET", "/api/v1/history/transactions", params=params)
        if r.status_code >= 400:
            raise CapitalComError(f"get_trade_transactions HTTP {r.status_code}: {r.text[:300]}")
        return r.json().get("transactions", []) or []

    def update_position(
        self,
        deal_id: str,
        *,
        stop_level: float | None,
        profit_level: float | None,
    ) -> dict[str, Any]:
        """Update an open position's stop and take-profit levels.

        CRITICAL: Capital.com's PUT /positions/{dealId} REPLACES the entire
        stop/profit config — it does NOT merge. If you send only one of
        stopLevel/profitLevel, the other gets cleared. This helper enforces
        the safe pattern by always sending BOTH on every update. Pass the
        current value of whichever one you don't want to change.

        Pass None for either to leave it unset (positively cleared) — but
        be deliberate about that, since clearing a stop on an open position
        removes the safety net.
        """
        payload: dict[str, Any] = {}
        if stop_level is not None:
            payload["stopLevel"] = float(stop_level)
        if profit_level is not None:
            payload["profitLevel"] = float(profit_level)
        r = self._request_with_retry("PUT", f"/api/v1/positions/{deal_id}", json=payload)
        if r.status_code >= 400:
            raise CapitalComError(f"update_position HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    # ─── Market data ───────────────────────────────────────────────────────────

    def get_prices(
        self,
        epic: str,
        resolution: str = "MINUTE",
        max_bars: int = 15,
    ) -> list[dict[str, Any]]:
        """Fetch the most recent OHLC bars directly from Capital.com.

        Used by the watcher to evaluate triggers against live M1 data without
        going through the DB cache (which lags 15-60s). Returns bars oldest →
        newest with mid prices (avg of bid/ask).

        Resolutions: MINUTE, MINUTE_5, MINUTE_15, MINUTE_30, HOUR, HOUR_4, DAY, WEEK.
        max_bars: 1..1000.
        """
        r = self._request_with_retry(
            "GET",
            f"/api/v1/prices/{epic}",
            params={"resolution": resolution, "max": max_bars},
        )
        if r.status_code >= 400:
            raise CapitalComError(f"get_prices HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()

        def _mid(p: dict[str, Any] | None) -> float | None:
            if not p:
                return None
            bid = p.get("bid")
            ask = p.get("ask")
            if bid is None and ask is None:
                return None
            if bid is None:
                return float(ask)
            if ask is None:
                return float(bid)
            return (float(bid) + float(ask)) / 2.0

        out: list[dict[str, Any]] = []
        for p in data.get("prices", []):
            out.append({
                "snapshot_time": p.get("snapshotTime"),
                "snapshot_time_utc": p.get("snapshotTimeUTC"),
                "open":   _mid(p.get("openPrice")),
                "high":   _mid(p.get("highPrice")),
                "low":    _mid(p.get("lowPrice")),
                "close":  _mid(p.get("closePrice")),
                "volume": p.get("lastTradedVolume"),
            })
        return out


__all__ = ["CapitalComClient", "CapitalComError"]
