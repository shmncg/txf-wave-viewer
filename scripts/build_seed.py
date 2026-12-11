"""
抓取最新「台指近全 (full)」與「台指近・純日盤 (day)」5m / 60m / 1d 歷史底圖並輸出至 static/seed_history.json，
供 GitHub Pages 靜態雲端版雙模式即時切換使用。
"""

import asyncio
import datetime
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402


async def main() -> None:
    async with httpx.AsyncClient(follow_redirects=True) as client:
        bars_5m, bars_60m, bars_full_1d, bars_day_1d = await asyncio.gather(
            app.fetch_yahoo_kbars(client, "5m", is_daily=False),
            app.fetch_yahoo_kbars(client, "60m", is_daily=False),
            app.fetch_cnyes_daily(client, days=730),
            app.fetch_finmind_day_only_daily(client, days=730),
        )

    day_5m = app.filter_day_session_bars(bars_5m)
    day_60m = app.filter_day_session_bars(bars_60m)

    out_path = ROOT / "static" / "seed_history.json"
    payload = {
        "generated_at": datetime.datetime.now(tz=app.TW_TZ).isoformat(),
        "modes": {
            "full": {
                "5m": bars_5m,
                "60m": bars_60m,
                "1d": bars_full_1d,
            },
            "day": {
                "5m": day_5m,
                "60m": day_60m,
                "1d": bars_day_1d,
            },
        },
        # 向下相容舊版欄位
        "candles": {
            "5m": bars_5m,
            "60m": bars_60m,
            "1d": bars_full_1d,
        },
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(
        f"Wrote {out_path} | full(5m={len(bars_5m)}, 60m={len(bars_60m)}, 1d={len(bars_full_1d)}) "
        f"| day(5m={len(day_5m)}, 60m={len(day_60m)}, 1d={len(bars_day_1d)})"
    )


if __name__ == "__main__":
    asyncio.run(main())
