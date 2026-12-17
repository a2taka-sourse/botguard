"""Render FastAPI service: async Stale-While-Revalidate BotGuard 3x3 board & Plan A Exit Audit API."""

from __future__ import annotations

import asyncio
import json
import math
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linter" / "botguard_linter"))

from export_live_boards import ALGO_PARAMS, generate_live_sessions  # noqa: E402

CACHE_TTL_SEC = 900  # 15 minutes
FALLBACK_JSON = ROOT / "docs" / "live_boards.json"

_refresh_lock = asyncio.Lock()
_cache: dict[str, Any] = {
    "ts": 0.0,
    "payload": None,
    "audit": None,
    "source": "uninitialized",
    "refreshing": False,
    "last_error": None,
}


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = min(len(xs), len(ys))
    if n < 3:
        return 0.0
    xs, ys = xs[:n], ys[:n]
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0.0 or dy == 0.0:
        return 0.0
    return max(-1.0, min(1.0, num / (dx * dy)))


def compute_exit_audit(payload: dict[str, Any]) -> dict[str, Any]:
    """Compute Plan A Exit Fragility & Forced-Flow Type A/B triage from live board sessions."""
    sessions = payload.get("sessions") or []
    if not sessions:
        return {
            "triage": "STANDBY",
            "reason": "no_sessions_available",
            "hidden_corr_max": 0.0,
            "hidden_corr_bps": 0,
            "hidden_corr_gt_070": False,
            "pairwise_corr": {},
            "forced_flow_events": 0,
            "max_z": 0.0,
            "max_abs_shock_bps": 0.0,
            "source": payload.get("source", "unknown"),
        }

    latest = sessions[0]
    by_time: dict[str, dict[str, float]] = {}
    forced_flow_events = 0
    max_z = 0.0
    max_abs_shock_bps = 0.0

    for board in latest.get("boards") or []:
        for cell in board.get("cells") or []:
            t = str(cell.get("time", ""))
            asset = str(cell.get("asset", ""))
            ret_bps = float(cell.get("ret_bps", 0.0))
            z = float(cell.get("z", 0.0))
            if t and asset:
                by_time.setdefault(t, {})[asset] = ret_bps
            if z > max_z:
                max_z = z
            if abs(ret_bps) > max_abs_shock_bps:
                max_abs_shock_bps = abs(ret_bps)
            if z >= 2.0 and ret_bps <= -150.0:
                forced_flow_events += 1

    assets = latest.get("assets") or ["BTC", "ETH", "SOL"]
    pairwise: dict[str, float] = {}
    max_corr = 0.0
    times = sorted(by_time.keys())

    for i in range(len(assets)):
        for j in range(i + 1, len(assets)):
            a, b = assets[i], assets[j]
            xs, ys = [], []
            for t in times:
                row = by_time[t]
                if a in row and b in row:
                    xs.append(row[a])
                    ys.append(row[b])
            corr = round(_pearson(xs, ys), 4)
            pairwise[f"{a}-{b}"] = corr
            if abs(corr) > max_corr:
                max_corr = abs(corr)

    hidden_corr_bps = int(round(max_corr * 10000))
    hidden_corr_gt_070 = max_corr > 0.70

    if forced_flow_events == 0:
        triage = "STANDBY"
        reason = "peacetime_fragile_watch" if hidden_corr_gt_070 else "peacetime_exit_healthy"
    elif hidden_corr_gt_070 and max_z >= 2.5:
        triage = "TYPE_B_STRUCTURAL_FATAL"
        reason = "hidden_corr_gt_070_exit_crunch"
    else:
        triage = "TYPE_A_HEADLINE_PSEUDO"
        reason = "headline_overreaction_exit_intact"

    return {
        "algo": ALGO_PARAMS["version"],
        "triage": triage,
        "reason": reason,
        "hidden_corr_max": round(max_corr, 4),
        "hidden_corr_bps": hidden_corr_bps,
        "hidden_corr_gt_070": hidden_corr_gt_070,
        "pairwise_corr": pairwise,
        "forced_flow_events": forced_flow_events,
        "max_z": round(max_z, 3),
        "max_abs_shock_bps": round(max_abs_shock_bps, 1),
        "market_window": latest.get("market_window", ""),
        "board_hash": latest.get("board_hash", ""),
        "generated_at_jst": latest.get("generated_at_jst", ""),
        "source": payload.get("source", "fallback_snapshot"),
    }


def _load_fallback_snapshot() -> None:
    if FALLBACK_JSON.exists():
        data = json.loads(FALLBACK_JSON.read_text(encoding="utf-8"))
        payload = {"source": "snapshot_warm_start", "sessions": data.get("sessions", [])}
        _cache["payload"] = payload
        _cache["audit"] = compute_exit_audit(payload)
        _cache["source"] = "snapshot_warm_start"
        _cache["ts"] = 0.0  # mark stale so first live refresh runs in background


async def _refresh_boards_bg() -> None:
    if _refresh_lock.locked():
        return
    async with _refresh_lock:
        _cache["refreshing"] = True
        try:
            sessions = await asyncio.to_thread(generate_live_sessions, 10)
            payload = {"source": "render_live_gmo", "sessions": sessions}
            _cache["payload"] = payload
            _cache["audit"] = compute_exit_audit(payload)
            _cache["source"] = "render_live_gmo"
            _cache["ts"] = time.time()
            _cache["last_error"] = None
        except Exception as exc:  # noqa: BLE001
            _cache["last_error"] = str(exc)
        finally:
            _cache["refreshing"] = False


def _maybe_schedule_refresh(force: bool = False) -> None:
    now = time.time()
    stale = _cache["payload"] is None or (now - _cache["ts"]) >= CACHE_TTL_SEC
    if (force or stale) and not _refresh_lock.locked():
        asyncio.create_task(_refresh_boards_bg())


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _load_fallback_snapshot()
    _maybe_schedule_refresh(force=True)
    yield


app = FastAPI(
    title="BotGuard Live Board & Plan A Exit Audit API",
    version=ALGO_PARAMS["version"],
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "algo": ALGO_PARAMS["version"],
        "source": _cache["source"],
        "refreshing": _cache["refreshing"],
        "cached_age_sec": round(time.time() - _cache["ts"], 1) if _cache["ts"] > 0 else None,
        "last_error": _cache["last_error"],
    }


@app.get("/boards")
async def get_boards(refresh: bool = False) -> dict[str, Any]:
    if _cache["payload"] is None:
        await _refresh_boards_bg()
    else:
        _maybe_schedule_refresh(force=refresh)
    return _cache["payload"]


@app.get("/audit")
async def get_audit(refresh: bool = False) -> dict[str, Any]:
    if _cache["audit"] is None:
        await _refresh_boards_bg()
    else:
        _maybe_schedule_refresh(force=refresh)
    return _cache["audit"]
