"""Render FastAPI service: real-time BotGuard 3x3 board generator from live GMO Coin 1H candles."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linter" / "botguard_linter"))

from export_live_boards import ALGO_PARAMS, generate_live_sessions  # noqa: E402

app = FastAPI(title="BotGuard Live Board Generator", version=ALGO_PARAMS["version"])
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

CACHE_TTL_SEC = 900  # 15 minutes
_cache: dict = {"ts": 0.0, "payload": None}


@app.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "algo": ALGO_PARAMS["version"],
        "cached_age_sec": round(time.time() - _cache["ts"], 1) if _cache["payload"] else None,
    }


@app.get("/boards")
def get_boards(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and _cache["payload"] is not None and (now - _cache["ts"]) < CACHE_TTL_SEC:
        return _cache["payload"]
    sessions = generate_live_sessions(days=10)
    payload = {"source": "render_live_gmo", "sessions": sessions}
    _cache["ts"] = now
    _cache["payload"] = payload
    return payload
