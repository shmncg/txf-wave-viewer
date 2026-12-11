"""
抓取最新台指近全 5m / 60m / 1d 歷史底圖並輸出至 static/seed_history.json，
供 GitHub Pages 純靜態雲端版作為多週期歷史基底（再由瀏覽端即時疊加鉅亨網當日全盤分 K 與秒級報價）。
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
        bars_5m, bars_60m, bars_1d = await asyncio.gather(
            app.fetch_yahoo_kbars(client, "5m", is_daily=False),
            app.fetch_yahoo_kbars(client, "60m", is_daily=False),
            app.fetch_cnyes_daily(client, days=730),
        )

    out_path = ROOT / "static" / "seed_history.json"
    payload = {
        "generated_at": datetime.datetime.now(tz=app.TW_TZ).isoformat(),
        "candles": {
            "5m": bars_5m,
            "60m": bars_60m,
            "1d": bars_1d,
        },
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {out_path} (5m={len(bars_5m)}, 60m={len(bars_60m)}, 1d={len(bars_1d)})")


if __name__ == "__main__":
    asyncio.run(main())
