"""
從台灣期交所官網下載「前 30 個營業日」逐筆成交壓縮檔 (Daily_YYYY_MM_DD.zip)，
精準萃取台指期 (TX) 近月合約（自動處理結算日 13:30 換月與單邊口數 B+S 除以 2），
合成完整 30 個交易日的 5分K 與 60分K，並與最新 Yahoo/鉅亨網/FinMind 資料合併寫入 static/seed_history.json。
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402

TAIFEX_LIST_URL = "https://www.taifex.com.tw/cht/3/dlFutPrevious30DaysSalesData"


def _parse_single_taifex_zip(zip_bytes: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    解析單一期交所 Daily_YYYY_MM_DD.zip，回傳該營業日之 (bars_5m, bars_60m)。
    """
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not names:
        return [], []

    # 收集 (t5, t60, contract_month, trade_ts, seq, price, lots)
    raw_ticks: list[tuple[int, int, str, int, int, float, int]] = []
    seq = 0

    with zf.open(names[0]) as f:
        for raw_line in f:
            if b",TX " not in raw_line and b",TX," not in raw_line:
                continue
            line = raw_line.decode("cp950", errors="ignore")
            parts = line.split(",")
            if len(parts) < 6:
                continue
            if parts[1].strip() != "TX":
                continue
            c_month = parts[2].strip()
            # 僅保留標準 6 碼近遠月合約 (如 '202612')，排除週選/週期貨與跨月價差單 ('/')
            if len(c_month) != 6 or not c_month.isdigit():
                continue

            d_str = parts[0].strip()
            t_str = parts[3].strip().zfill(6)
            if len(d_str) != 8 or len(t_str) < 6:
                continue

            try:
                price = float(parts[4].strip())
                qty_bs = int(parts[5].strip())
            except ValueError:
                continue

            if price <= 0 or qty_bs <= 0:
                continue

            hhmmss = int(t_str[:6])
            # 僅納入有效交易時段：日盤 08:45:00~13:45:00 或 夜盤 15:00:00~05:00:00
            in_day = 84500 <= hhmmss <= 134500
            in_night = hhmmss >= 150000 or hhmmss <= 50000
            if not (in_day or in_night):
                continue

            try:
                dt = datetime.datetime(
                    int(d_str[0:4]),
                    int(d_str[4:6]),
                    int(d_str[6:8]),
                    int(t_str[0:2]),
                    int(t_str[2:4]),
                    int(t_str[4:6]),
                    tzinfo=app.TW_TZ,
                )
            except ValueError:
                continue

            t5 = app.calc_intraday_bar_time(dt, "5m")
            t60 = app.calc_intraday_bar_time(dt, "60m")
            lots = qty_bs // 2
            seq += 1
            raw_ticks.append((t5, t60, c_month, int(dt.timestamp()), seq, price, lots))

    if not raw_ticks:
        return [], []

    # 依每個 5m 時間桶挑選最小合約月份（即當時活躍近月；結算日 13:30 後近月消失時自動無縫接續次月）
    min_month_by_5m: dict[int, str] = {}
    for t5, _, c_month, _, _, _, _ in raw_ticks:
        prev_m = min_month_by_5m.get(t5)
        if prev_m is None or c_month < prev_m:
            min_month_by_5m[t5] = c_month

    near_ticks = [tk for tk in raw_ticks if tk[2] == min_month_by_5m[tk[0]]]
    near_ticks.sort(key=lambda x: (x[3], x[4]))

    buckets_5m: dict[int, dict[str, Any]] = {}
    buckets_60m: dict[int, dict[str, Any]] = {}

    for t5, t60, _, _, _, price, lots in near_ticks:
        b5 = buckets_5m.get(t5)
        if b5 is None:
            buckets_5m[t5] = {
                "time": t5,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": lots,
            }
        else:
            if price > b5["high"]:
                b5["high"] = price
            if price < b5["low"]:
                b5["low"] = price
            b5["close"] = price
            b5["volume"] += lots

        b60 = buckets_60m.get(t60)
        if b60 is None:
            buckets_60m[t60] = {
                "time": t60,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": lots,
            }
        else:
            if price > b60["high"]:
                b60["high"] = price
            if price < b60["low"]:
                b60["low"] = price
            b60["close"] = price
            b60["volume"] += lots

    bars_5m = [buckets_5m[k] for k in sorted(buckets_5m.keys())]
    bars_60m = [buckets_60m[k] for k in sorted(buckets_60m.keys())]
    return bars_5m, bars_60m


async def fetch_taifex_30days_kbars(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    resp = await client.get(TAIFEX_LIST_URL, headers=app.HTTP_HEADERS, timeout=15.0)
    resp.raise_for_status()

    # 僅選取 CP950 版路徑 (DailydownloadCSV/Daily_YYYY_MM_DD.zip)，避免與 UTF8 版重複下載
    matches = sorted(
        set(
            re.findall(
                r"https?://[^\s\"'<>]*DailydownloadCSV/Daily_[0-9_]+\.zip|/[^\s\"'<>]*DailydownloadCSV/Daily_[0-9_]+\.zip",
                resp.text,
            )
        )
    )
    urls = [m if m.startswith("http") else f"https://www.taifex.com.tw{m}" for m in matches]
    print(f"Found {len(urls)} TAIFEX daily zip archives to backfill...")

    sem = asyncio.Semaphore(5)

    async def download_and_parse(url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        async with sem:
            for attempt in range(2):
                try:
                    r = await client.get(url, headers=app.HTTP_HEADERS, timeout=30.0)
                    r.raise_for_status()
                    b5, b60 = await asyncio.to_thread(_parse_single_taifex_zip, r.content)
                    print(f"  Parsed {url.split('/')[-1]} -> 5m={len(b5)}, 60m={len(b60)}")
                    return b5, b60
                except Exception as exc:
                    if attempt == 1:
                        print(f"  Warning: skipped {url.split('/')[-1]} ({exc})")
                    await asyncio.sleep(0.5)
            return [], []

    results = await asyncio.gather(*(download_and_parse(u) for u in urls))

    map_5m: dict[int, dict[str, Any]] = {}
    map_60m: dict[int, dict[str, Any]] = {}
    for b5_list, b60_list in results:
        for b in b5_list:
            map_5m[b["time"]] = b
        for b in b60_list:
            map_60m[b["time"]] = b

    all_5m = [map_5m[k] for k in sorted(map_5m.keys())]
    all_60m = [map_60m[k] for k in sorted(map_60m.keys())]
    return all_5m, all_60m


async def main() -> None:
    out_path = ROOT / "static" / "seed_history.json"
    existing_5m: list[dict[str, Any]] = []
    existing_60m: list[dict[str, Any]] = []
    if out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            existing_5m = (old.get("modes", {}).get("full", {}).get("5m")) or (old.get("candles", {}).get("5m")) or []
            existing_60m = (old.get("modes", {}).get("full", {}).get("60m")) or (old.get("candles", {}).get("60m")) or []
        except Exception:
            pass

    async with httpx.AsyncClient(follow_redirects=True) as client:
        taifex_5m, taifex_60m = await fetch_taifex_30days_kbars(client)
        yahoo_5m, yahoo_60m, full_1d, day_1d = await asyncio.gather(
            app.fetch_yahoo_kbars(client, "5m", is_daily=False),
            app.fetch_yahoo_kbars(client, "60m", is_daily=False),
            app.fetch_cnyes_daily(client, days=730),
            app.fetch_finmind_day_only_daily(client, days=730),
        )

    # 依序疊加：既有歷史 -> Yahoo 近期分K -> 期交所官方逐筆精算分K（期交所官方數據優先，Yahoo 補足當晚進行中未結算盤）
    merged_5m_map: dict[int, dict[str, Any]] = {}
    for src in (existing_5m, yahoo_5m, taifex_5m):
        for b in src:
            merged_5m_map[int(b["time"])] = b
    # Yahoo 含有今晚最新未出壓縮檔之夜盤分 K，補上晚於期交所最後時間戳的部分
    max_taifex_5m = taifex_5m[-1]["time"] if taifex_5m else 0
    for b in yahoo_5m:
        if int(b["time"]) > max_taifex_5m:
            merged_5m_map[int(b["time"])] = b

    merged_60m_map: dict[int, dict[str, Any]] = {}
    for src in (existing_60m, yahoo_60m, taifex_60m):
        for b in src:
            merged_60m_map[int(b["time"])] = b
    max_taifex_60m = taifex_60m[-1]["time"] if taifex_60m else 0
    for b in yahoo_60m:
        if int(b["time"]) > max_taifex_60m:
            merged_60m_map[int(b["time"])] = b

    full_5m = [merged_5m_map[k] for k in sorted(merged_5m_map.keys())][-15000:]
    full_60m = [merged_60m_map[k] for k in sorted(merged_60m_map.keys())][-6000:]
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
    size_kb = out_path.stat().st_size / 1024
    print(
        f"\nSaved {out_path} ({size_kb:.1f} KB)!\n"
        f"  台指近全 (full): 5m={len(full_5m)}, 60m={len(full_60m)}, 1d={len(full_1d)}\n"
        f"  台指近   (day) : 5m={len(day_5m)}, 60m={len(day_60m)}, 1d={len(day_1d)}"
    )


if __name__ == "__main__":
    asyncio.run(main())
