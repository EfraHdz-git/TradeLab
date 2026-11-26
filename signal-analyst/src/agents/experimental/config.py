"""Per-instrument configuration for the experimental pipeline.

One INSTRUMENTS dict holds everything that varies between NATURALGAS,
OIL_CRUDE, and US500: position size, trading window, kill-switch env var
name, prompt module to import for macro context. The rest of the code is
written against this shape so adding a new instrument is one entry here.

Read the active instrument via `get_active_instrument()` — defaults to
NATURALGAS so legacy tests / one-off scripts keep working without the env.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time as dtime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


@dataclass(frozen=True)
class InstrumentConfig:
    """All per-instrument knobs in one place."""
    epic: str                       # Capital.com epic (matches the API symbol)
    size: float                     # Capital.com position size
    trading_window_start_utc: dtime
    trading_window_end_utc: dtime
    max_losses_per_day: int
    stop_pct_default: float         # fallback stop distance when agent doesn't propose one
    stop_pct_min: float             # clamp floor — tighter than this and spread whips you out
    stop_pct_max: float             # clamp ceiling — wider than this is catastrophic per-trade risk
    tp_pct_min: float               # min TP distance from entry (no max — let TP be structurally deep)
    max_hold_hours: float           # hard time cap, watcher-enforced
    # Minimum minutes between successive EXIT-mode LLM reviews for an open trade.
    # Watcher still polls existing exit triggers every 60s — only the LLM
    # re-evaluation slows down. 60 min gives a trade room to develop between
    # structural re-reads instead of getting "death-by-1000-cuts" tightened
    # every 15 min. Entry-mode cadence is unaffected.
    exit_review_min_interval_minutes: int
    kill_switch_env: str            # env var that gates this instrument's pipeline (1=on, 0=off)
    dry_run_env: str                # env var for dry-run mode (1=mock broker, 0=real)
    prompt_module: str              # module name in `.prompts` for macro context block


INSTRUMENTS: dict[str, InstrumentConfig] = {
    "NATURALGAS": InstrumentConfig(
        epic="NATURALGAS",
        # 2026-06-11: bumped 100 → 350 per user. 3.5× per-trade exposure.
        # Each 0.01 NG move = ~$3.50 MXN P/L per unit (vs $1 at size 100).
        # Broker-side stop distance unchanged (default 3% / agent structural).
        size=350.0,
        trading_window_start_utc=dtime(10, 0),
        trading_window_end_utc=dtime(17, 30),
        max_losses_per_day=2,
        stop_pct_default=0.03,
        # 2026-06-11: tp_pct_min lowered from 1.0% → 0.5% after the
        # exp_nat_4e679b5b SELL had its 0.68% TP rejected. NG ATR is
        # ~$0.04 (≈1.3% at $3.10); 0.5% is ~0.4 ATR — tight but valid for
        # sweep-reclaim setups where the immediate opposing zone is close.
        # stop_pct_min stays at 1.0% — stops should still have meaningful
        # distance to avoid being whipped out by spread/noise.
        stop_pct_min=0.01,
        stop_pct_max=0.05,
        tp_pct_min=0.005,
        # Bumped 6 → 12 on 2026-06-05 to give an adopted overnight SELL trade
        # (entered 09:13 UTC, held >5h already) room to keep developing under
        # structural management. NG often takes most of a session to reach
        # next-zone targets; 6h cap was forcing premature closes.
        max_hold_hours=12.0,
        exit_review_min_interval_minutes=60,
        kill_switch_env="EXPERIMENTAL_NG_ENABLED",
        dry_run_env="EXPERIMENTAL_NG_DRY_RUN",
        prompt_module="naturalgas",
    ),
    "OIL_CRUDE": InstrumentConfig(
        epic="OIL_CRUDE",
        size=5.0,
        trading_window_start_utc=dtime(10, 0),
        trading_window_end_utc=dtime(17, 30),
        max_losses_per_day=2,
        stop_pct_default=0.03,
        # Crude at ~$60-80 with M15 ATR ~$0.10-0.30. A 1-ATR structural stop is
        # ~0.2-0.5%, well under the previous 1% floor — agent stops were getting
        # rejected and falling back to the 3% default (3-7× the intended risk).
        stop_pct_min=0.002,
        stop_pct_max=0.05,
        tp_pct_min=0.002,
        max_hold_hours=6.0,
        exit_review_min_interval_minutes=60,
        kill_switch_env="EXPERIMENTAL_OIL_ENABLED",
        dry_run_env="EXPERIMENTAL_OIL_DRY_RUN",
        prompt_module="oil_crude",
    ),
    "US500": InstrumentConfig(
        epic="US500",
        size=0.05,
        # Matches NG/OIL window-end so all three instruments shut down for new
        # entries together (was full NYSE cash hours 13:30-20:00; trimmed to
        # 13:30-17:30 on 2026-06-03 per user pref — keeps the scout to a
        # 4-hour window aligned with peak US morning liquidity).
        trading_window_start_utc=dtime(13, 30),  # NYSE 9:30 ET
        trading_window_end_utc=dtime(17, 30),    # 11:30 ET
        max_losses_per_day=2,
        # US500 at ~7580 with M15 ATR 8-15pts. A 1-ATR structural stop is ~0.1-0.2%,
        # well under what the previous 0.5% floor allowed. First live US500 trade
        # (2026-06-03 exp_us5_a7e433690d434777) had its 0.29% structural stop AND
        # 0.32% TP1 both rejected — trade ran with 2% default stop / no TP. Lowering
        # the floor to 0.1% so reasonable structural levels go through.
        stop_pct_default=0.02,
        stop_pct_min=0.001,
        stop_pct_max=0.03,
        tp_pct_min=0.001,
        max_hold_hours=6.0,
        exit_review_min_interval_minutes=60,
        kill_switch_env="EXPERIMENTAL_US500_ENABLED",
        dry_run_env="EXPERIMENTAL_US500_DRY_RUN",
        prompt_module="us500",
    ),
}


def get_active_instrument() -> str:
    """Return the instrument the current process is configured for.
    Reads INSTRUMENT env var; defaults to NATURALGAS for back-compat."""
    name = (os.environ.get("INSTRUMENT") or "NATURALGAS").upper()
    if name not in INSTRUMENTS:
        raise ValueError(
            f"INSTRUMENT={name!r} is not configured. "
            f"Known: {sorted(INSTRUMENTS)}"
        )
    return name


def get_config(instrument: str | None = None) -> InstrumentConfig:
    """Return the InstrumentConfig for the given instrument or the active one."""
    name = instrument or get_active_instrument()
    return INSTRUMENTS[name]
