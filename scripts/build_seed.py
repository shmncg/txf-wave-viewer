"""
每日增量更新與永久累加腳本 (供本機或 GitHub Actions 定時排程執行)：
先讀取既有 static/seed_history.json 的長天期分 K 基底（如期交所 30 日回補歷史），
再將最新 Yahoo 分K、鉅亨網全盤日K 與 FinMind 純日盤日K 合併累加寫回，確保舊分 K 永遠不會被洗掉。
"""

import asyncio
import datetime
import json
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402


async def main() -> None:
    out_path = ROOT / "static" / "seed_history.json"
    existing_5m: list[dict[str, Any]] = []
    existing_60m: list[dict[str, Any]] = []
    existing_full_1d: list[dict[str, Any]] = []
    existing_day_1d: list[dict[str, Any]] = []

    if out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            modes = old.get("modes") or {}
            full_m = modes.get("full") or old.get("candles") or {}
            day_m = modes.get("day") or {}
            existing_5m = full_m.get("5m") or []
            existing_60m = full_m.get("60m") or []
            existing_full_1d = full_m.get("1d") or []
            existing_day_1d = day_m.get("1d") or []
        except Exception:
            pass

    async with httpx.AsyncClient(follow_redirects=True) as client:
        bars_5m, bars_60m, bars_full_1d, bars_day_1d = await asyncio.gather(
            app.fetch_yahoo_kbars(client, "5m", is_daily=False),
            app.fetch_yahoo_kbars(client, "60m", is_daily=False),
            app.fetch_cnyes_daily(client, days=730),
            app.fetch_finmind_day_only_daily(client, days=730),
        )

    def merge_keep_all(old_list: list[dict[str, Any]], new_list: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        by_t: dict[Any, dict[str, Any]] = {b["time"]: b for b in old_list}
        for b in new_list:
            by_t[b["time"]] = b
        return [by_t[k] for k in sorted(by_t.keys())][-limit:]

    full_5m = merge_keep_all(existing_5m, bars_5m, limit=15000)
    full_60m = merge_keep_all(existing_60m, bars_60m, limit=6000)
    full_1d = merge_keep_all(existing_full_1d, bars_full_1d, limit=1500)
    day_1d = merge_keep_all(existing_day_1d, bars_day_1d, limit=1500)
    day_5m = app.filter_day_session_bars(full_5m)
    day_60m = app.filter_day_session_bars(full_60m)

    payload = {
        "generated_at": datetime.datetime.now(tz=app.TW_TZ).isoformat(),
        "modes": {
            "full": {
                "5m": full_5m,
                "60m": full_60m,
                "1d": full_1d,
            },
            "day": {
                "1d": day_1d,
            },
        },
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"Updated {out_path} | full(5m={len(full_5m)}, 60m={len(full_60m)}, 1d={len(full_1d)}) "
        f"| day(5m={len(day_5m)}, 60m={len(day_60m)}, 1d={len(day_1d)})"
    )


if __name__ == "__main__":
    asyncio.run(main())
