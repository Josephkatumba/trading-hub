"""Publication policy: limits and switches. Every number here is an initial policy to be validated
by the forward record, not a guarantee of profitability.

Environment (backend/.env, never committed):
  TRADEDEN_PUBLICATION_ENABLED         "1" starts the publication worker with the engine; "0" forbids it
                                       entirely; unset (default): publication.governance starts it only
                                       when publication is armed (publication.safety.status)
  TRADEDEN_AUTONOMOUS_PROMOTION        "1" (default): publication.governance promotes and demotes strategies
                                       on evidence alone; "0": promotion only by an administrator
  TRADEDEN_PUBLICATION_EMERGENCY_STOP  "1" stops every community send immediately (also: CLI emergency-stop)
  TRADEDEN_COMMUNITY_TELEGRAM_MODE     auto (default) | dry_run | test | production
                                         auto        production once TRADEDEN_COMMUNITY_CHAT_ID is set AND the
                                                     destination passed publication.safety.verify_telegram
                                                     (bot rights + a delivered test message); else dry_run
                                         dry_run     render and log messages, send nothing
                                         test        send to TRADEDEN_COMMUNITY_TEST_CHAT_ID only
                                         production  send to TRADEDEN_COMMUNITY_CHAT_ID; also requires
                                                     TRADEDEN_COMMUNITY_PRODUCTION_APPROVED=1 or a valid
                                                     verification
  TRADEDEN_COMMUNITY_BOT_TOKEN         bot token (falls back to TRADEDEN_TELEGRAM_BOT_TOKEN)
  TRADEDEN_COMMUNITY_CHAT_ID           the private channel / group id (e.g. -100...)
  TRADEDEN_COMMUNITY_TEST_CHAT_ID      a test destination (your own chat or a test group)
  TRADEDEN_COMMUNITY_MANUAL_APPROVAL   "1": each community signal waits for an administrator's approval;
                                       default "0": gate-approved signals of PRODUCTION strategies publish
                                       automatically (owner policy 2026-12-11)
  TRADEDEN_ADMIN_TOKEN                 required header X-TradeDen-Admin for admin API calls
                                       (if unset, admin endpoints are refused: fail closed)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from pathlib import Path

from storage_config import data_directory

EAT = timezone(timedelta(hours=3), "EAT")


@dataclass(frozen=True)
class Policy:
    # scoring
    publish_min_score: int = 80          # 80-89 high quality, 90+ exceptional
    watchlist_min_score: int = 70        # 70-79 recorded as watchlist, never published
    min_net_rr: float = 1.5              # to TP2, after spread and commission
    max_cost_share: float = 0.25         # (spread + commission) / risk
    max_quote_age_s: float = 300.0
    # frequency (community scope; the paper scope has its own identical counters)
    max_per_day: int = 2                 # owner policy 2026-12-11: at most 2 a day initially
    max_per_strategy_per_day: int = 1
    platform_cooldown_min: int = 60
    symbol_cooldown_h: float = 4.0
    duplicate_window_h: float = 12.0
    max_open_per_group: int = 1
    daily_loss_limit_r: float = -2.0
    weekly_loss_limit_r: float = -5.0
    # lifecycle
    entry_valid_bars: int = 8            # pending entries expire after this many entry-timeframe bars
    max_hold_hours: float = 48.0         # active signals are closed at market (EXPIRED) after this
    exit_fractions_3: tuple[float, float, float] = (0.5, 0.3, 0.2)
    exit_fractions_2: tuple[float, float] = (0.5, 0.5)
    breakeven_after_tp1: bool = True
    # monitoring
    monitor_window: int = 30
    monitor_min_resolved: int = 10
    max_drawdown_r: float = 8.0
    max_signals_per_week: int = 12


POLICY = Policy()

PAPER_STAGES = ("PAPER_TESTING", "VALIDATION")
COMMUNITY_STAGES = ("PRODUCTION",)

# Correlated instruments: at most POLICY.max_open_per_group open signals per group and direction.
GROUPS = {
    "XAUUSD": "METALS", "XAGUSD": "METALS",
    "BTCUSD": "CRYPTO", "ETHUSD": "CRYPTO", "SOLUSD": "CRYPTO", "XRPUSD": "CRYPTO", "LTCUSD": "CRYPTO",
    "NAS100": "US_INDICES", "US500": "US_INDICES", "US30": "US_INDICES", "US2000": "US_INDICES",
    "GER40": "EU_INDICES", "UK100": "EU_INDICES", "EU50": "EU_INDICES", "FRA40": "EU_INDICES",
    "JP225": "ASIA_INDICES", "HK50": "ASIA_INDICES", "AUS200": "ASIA_INDICES",
    "USOIL": "OIL", "UKOIL": "OIL", "XTIUSD": "OIL", "XBRUSD": "OIL",
}
FX = ("USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK")
CRYPTO_24_7 = ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "LTCUSD")


def publication_dir() -> Path:
    path = data_directory() / "publication"
    path.mkdir(parents=True, exist_ok=True)
    return path


def enabled() -> bool:
    return os.getenv("TRADEDEN_PUBLICATION_ENABLED", "").strip() == "1"


# Strategies the owner has barred from automatic promotion, whatever their evidence.
OWNER_HOLDS = {
    "bollinger_reversion": "owner 2026-12-11: do not reactivate as a production candidate (H-M1 REJECTED)",
}


def telegram_mode() -> str:
    mode = os.getenv("TRADEDEN_COMMUNITY_TELEGRAM_MODE", "auto").strip().lower()
    if mode not in ("auto", "dry_run", "test", "production"):
        return "dry_run"
    if mode in ("auto", "production"):
        from publication import safety
        verified = safety.telegram_verified()
        if mode == "auto":
            return "production" if verified and os.getenv("TRADEDEN_COMMUNITY_CHAT_ID", "").strip() else "dry_run"
        if os.getenv("TRADEDEN_COMMUNITY_PRODUCTION_APPROVED", "").strip() != "1" and not verified:
            return "dry_run"     # production needs the owner flag or a verified destination
    return mode


def manual_approval() -> bool:
    return os.getenv("TRADEDEN_COMMUNITY_MANUAL_APPROVAL", "0").strip() == "1"


def autonomous_promotion() -> bool:
    return os.getenv("TRADEDEN_AUTONOMOUS_PROMOTION", "1").strip() != "0"


def worker_setting() -> str:
    """'on', 'off' or 'auto' (unset): see TRADEDEN_PUBLICATION_ENABLED above."""
    v = os.getenv("TRADEDEN_PUBLICATION_ENABLED", "").strip()
    return "on" if v == "1" else "off" if v == "0" else "auto"


def fx_legs(symbol: str, direction: str) -> list[tuple[str, int]]:
    """Currency exposure of an FX pair: LONG EURUSD = (+EUR, -USD)."""
    s = symbol.upper()
    if len(s) != 6 or s[:3] not in FX or s[3:] not in FX:
        return []
    sign = 1 if direction == "LONG" else -1
    return [(s[:3], sign), (s[3:], -sign)]


def group_of(symbol: str) -> str | None:
    return GROUPS.get(symbol.upper())
