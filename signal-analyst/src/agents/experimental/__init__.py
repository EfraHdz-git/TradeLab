"""Experimental multi-instrument structural trading pipeline.

Replaces the legacy `experimental_ng_*` single-file modules with a DRY,
parameterized package that supports multiple instruments (NATURALGAS,
OIL_CRUDE, US500). Each module has one focused concern; no file exceeds
~400 lines.

Module map:
  config.py         — INSTRUMENTS dict (size, window, kill-switch env, etc.)
  prompts/          — shared scaffold + per-instrument macro context
  guards.py         — kill_switch, trading_window, no_open_position, daily_loss_cap
  broker.py         — Capital.com placement, close, stop/TP resolution, position lookup
  triggers.py       — load/mark/cancel/expire watch_triggers
  verdict.py        — extract JSON output from agent text (balanced-brace scanner)
  extension.py      — mechanical TP1→TP2 + 50% lock at 80% progress
  extremes_guard.py — block entries at the 20-bar M15 extreme on wrong side
  persistence.py    — scheduled_runs, trades, exit_reviews row writers
  strategist.py     — unified LLM call (entry + exit), CLI main()
  watcher.py        — long-running daemon, ticks every 60s

Entrypoints (each driven by an INSTRUMENT env var):
  python -m src.agents.experimental.strategist     # 15-min timer
  python -m src.agents.experimental.watcher        # long-running daemon
"""
