import asyncio
import datetime
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import wave_analyzer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("txf-viewer")

TW_TZ = datetime.timezone(datetime.timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

YAHOO_CHART_URL = (
    "https://tw.stock.yahoo.com/_td-stock/api/resource/"
    "FinanceChartService.ApacLibraCharts;period={period};symbols=%5B%22WTX%26%22%5D"
)
CNYES_HISTORY_URL = (
    "https://ws.api.cnyes.com/ws/api/v1/charting/history"
    "?resolution=D&symbol=TWF:TXF:FUTURES&from={now_ts}&to={old_ts}"
)
FINMIND_DAILY_URL = "https://api.finmindtrade.com/api/v4/data"
TAIFEX_QUOTE_URL = "https://mis.taifex.com.tw/futures/api/getQuoteList"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def _make_empty_quote(symbol_name: str) -> dict[str, Any]:
    return {
        "symbol": symbol_name,
        "contract": "",
        "price": 0.0,
        "change": 0.0,
        "pct": 0.0,
        "open": 0.0,
        "high": 0.0,
        "low": 0.0,
        "ref_price": 0.0,
        "volume": 0,
        "session": "載入中",
        "is_trading": False,
        "updated_at": "",
    }


class MarketState:
    def __init__(self) -> None:
        # 雙版本同時常駐記憶體："full" = 台指近全(含夜盤), "day" = 台指近(純日盤 08:45~13:45)
        self.candles: dict[str, dict[str, list[dict[str, Any]]]] = {
            "full": {"5m": [], "60m": [], "1d": []},
            "day": {"5m": [], "60m": [], "1d": []},
        }
        self.quotes: dict[str, dict[str, Any]] = {
            "full": _make_empty_quote("台指近全"),
            "day": _make_empty_quote("台指近"),
        }
        self.last_market_type: str | None = None
        self.last_total_volume: int | None = None
        self.last_day_total_volume: int | None = None
        self.clients: set[WebSocket] = set()


state = MarketState()


def is_day_session_bar(ts_sec: int) -> bool:
    """判斷分 K 結束時間戳是否屬於純日盤一般交易時段 (週一至週五 08:45 < end <= 13:45)。"""
    dt = datetime.datetime.fromtimestamp(int(ts_sec), tz=TW_TZ)
    if dt.weekday() >= 5:
        return False
    hhmm = dt.hour * 100 + dt.minute
    return 845 < hhmm <= 1345


def filter_day_session_bars(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(b) for b in bars if isinstance(b.get("time"), int) and is_day_session_bar(b["time"])]


def get_wave_overlays(mode: str, tf: str) -> dict[str, Any]:
    m = mode if mode in ("full", "day") else "full"
    return wave_analyzer.analyze_market(tf, state.candles[m], state.quotes[m]["price"])


def detect_session(now_dt: datetime.datetime) -> tuple[str, str, bool]:
    """
    依據台灣時間回傳台指近全之 (期交所 MarketType, 顯示狀態文字, 是否盤中交易時段)
    MarketType: "0" = 日盤一般交易時段, "1" = 夜盤盤後交易時段
    """
    wd = now_dt.weekday()
    hhmmss = now_dt.hour * 10000 + now_dt.minute * 100 + now_dt.second

    if 0 <= wd <= 4:
        if 84500 <= hhmmss <= 134530:
            return "0", "日盤交易中", True
        if 134530 < hhmmss < 150000:
            return "0", "盤間休市", False
        if hhmmss >= 150000:
            return "1", "夜盤交易中", True

    if 1 <= wd <= 5 and hhmmss <= 50030:
        return "1", "夜盤交易中", True

    if 1 <= wd <= 4 and 50030 < hhmmss < 84500:
        return "1", "盤間休市", False

    return "1", "休市", False


def is_day_session_now(now_dt: datetime.datetime) -> bool:
    wd = now_dt.weekday()
    hhmmss = now_dt.hour * 10000 + now_dt.minute * 100 + now_dt.second
    return (0 <= wd <= 4) and (84500 <= hhmmss <= 134530)


def calc_intraday_bar_time(trade_dt: datetime.datetime, tf: str) -> int:
    ts = int(trade_dt.timestamp())
    hhmmss = trade_dt.hour * 10000 + trade_dt.minute * 100 + trade_dt.second

    if tf == "5m":
        if hhmmss in (134500, 50000):
            return (ts // 300) * 300
        return (ts // 300 + 1) * 300

    if tf == "60m":
        if 130000 <= hhmmss <= 134530:
            end_dt = trade_dt.replace(hour=13, minute=45, second=0, microsecond=0)
            return int(end_dt.timestamp())
        if hhmmss == 50000:
            return (ts // 3600) * 3600
        return (ts // 3600 + 1) * 3600

    raise ValueError(f"Unsupported intraday timeframe: {tf}")


def calc_trading_day_str(trade_dt: datetime.datetime, include_night: bool = True) -> str:
    d = trade_dt.date()
    if include_night and trade_dt.hour >= 15:
        d = d + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d = d + datetime.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


async def fetch_yahoo_kbars(client: httpx.AsyncClient, period: str, is_daily: bool = False) -> list[dict[str, Any]]:
    url = YAHOO_CHART_URL.format(period=period)
    resp = await client.get(url, headers=HTTP_HEADERS, timeout=10.0)
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, list) or not payload:
        return []

    chart = payload[0].get("chart", {})
    timestamps = chart.get("timestamp") or []
    quotes = (chart.get("indicators", {}).get("quote") or [{}])[0]
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    volumes = quotes.get("volume") or []

    by_time: dict[Any, dict[str, Any]] = {}
    for i, ts in enumerate(timestamps):
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        c = closes[i] if i < len(closes) else None
        v = volumes[i] if i < len(volumes) else 0
        if o is None or h is None or l is None or c is None:
            continue
        key: Any = (
            datetime.datetime.fromtimestamp(int(ts), tz=TW_TZ).strftime("%Y-%m-%d")
            if is_daily
            else int(ts)
        )
        by_time[key] = {
            "time": key,
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": int(round(float(v or 0) * 1000)),
        }

    return [by_time[k] for k in sorted(by_time.keys())]


async def fetch_cnyes_daily(client: httpx.AsyncClient, days: int = 730) -> list[dict[str, Any]]:
    """抓取台指近全（日＋夜全盤）近 2 年日 K。"""
    now_ts = int(datetime.datetime.now(tz=TW_TZ).timestamp()) + 86400 * 5
    old_ts = now_ts - 86400 * days
    url = CNYES_HISTORY_URL.format(now_ts=now_ts, old_ts=old_ts)
    resp = await client.get(url, headers=HTTP_HEADERS, timeout=10.0)
    resp.raise_for_status()
    data = (resp.json() or {}).get("data") or {}
    ts_list = data.get("t") or []
    opens = data.get("o") or []
    highs = data.get("h") or []
    lows = data.get("l") or []
    closes = data.get("c") or []
    volumes = data.get("v") or []

    by_day: dict[str, dict[str, Any]] = {}
    for i, ts in enumerate(ts_list):
        if i >= len(closes) or closes[i] is None:
            continue
        day_str = datetime.datetime.fromtimestamp(int(ts), tz=TW_TZ).strftime("%Y-%m-%d")
        by_day[day_str] = {
            "time": day_str,
            "open": float(opens[i]),
            "high": float(highs[i]),
            "low": float(lows[i]),
            "close": float(closes[i]),
            "volume": int(volumes[i] or 0),
        }

    return [by_day[k] for k in sorted(by_day.keys())]


async def fetch_finmind_day_only_daily(client: httpx.AsyncClient, days: int = 730) -> list[dict[str, Any]]:
    """
    抓取台指近（純日盤 08:45~13:45，trading_session == 'position'）近 2 年官方日 K，
    完整保留每日 08:45 跳空開盤缺口與純日盤高低收量。
    """
    start_date = (datetime.datetime.now(tz=TW_TZ).date() - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    resp = await client.get(
        FINMIND_DAILY_URL,
        params={"dataset": "TaiwanFuturesDaily", "data_id": "TX", "start_date": start_date},
        headers=HTTP_HEADERS,
        timeout=12.0,
    )
    resp.raise_for_status()
    rows = (resp.json() or {}).get("data") or []

    by_date: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in rows:
        if row.get("trading_session") != "position":
            continue
        cd = str(row.get("contract_date", "")).strip()
        # 僅取單一月份合約 (如 '202612')，排除跨月價差單 ('202612/202701') 與無成交列
        if len(cd) != 6 or not cd.isdigit():
            continue
        c_val = _safe_float(row.get("close"))
        o_val = _safe_float(row.get("open"))
        if c_val <= 0 or o_val <= 0:
            continue

        d_str = str(row.get("date", "")).strip()
        if not d_str:
            continue
        # 同一交易日取合約月份最小者即為近月 (台指近)
        if d_str not in by_date or cd < by_date[d_str][0]:
            by_date[d_str] = (
                cd,
                {
                    "time": d_str,
                    "open": o_val,
                    "high": _safe_float(row.get("max"), c_val),
                    "low": _safe_float(row.get("min"), c_val),
                    "close": c_val,
                    "volume": _safe_int(row.get("volume")),
                },
            )

    return [by_date[k][1] for k in sorted(by_date.keys())]


def merge_history_bars(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    永久保留 existing 中較早的長天期歷史 K 棒（如期交所 30 日回補基底），
    並疊加更新 incoming 最新區間，同時保護最右側已由即時 Tick 推進的高低收價。
    """
    if not incoming:
        return existing
    if not existing:
        return incoming

    live_last = existing[-1]
    merged: dict[Any, dict[str, Any]] = {b["time"]: b for b in existing}
    for b in incoming:
        merged[b["time"]] = b

    if live_last["time"] in merged:
        hist_bar = merged[live_last["time"]]
        merged[live_last["time"]] = {
            "time": live_last["time"],
            "open": hist_bar["open"],
            "high": max(hist_bar["high"], live_last["high"]),
            "low": min(hist_bar["low"], live_last["low"]),
            "close": live_last["close"],
            "volume": max(hist_bar["volume"], live_last["volume"]),
        }
    elif live_last["time"] > incoming[-1]["time"]:
        merged[live_last["time"]] = live_last

    return [merged[k] for k in sorted(merged.keys())]


def load_local_seed_history() -> None:
    """啟動時預先載入 static/seed_history.json 之 30+ 日長天期分 K 與日 K 基底。"""
    seed_path = STATIC_DIR / "seed_history.json"
    if not seed_path.exists():
        return
    try:
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        modes = seed.get("modes") or {}
        full_m = modes.get("full") or seed.get("candles") or {}
        day_m = modes.get("day") or {}
        f5 = full_m.get("5m") or []
        f60 = full_m.get("60m") or []
        f1d = full_m.get("1d") or []
        d1d = day_m.get("1d") or []
        if f5:
            state.candles["full"]["5m"] = f5
            state.candles["day"]["5m"] = day_m.get("5m") or filter_day_session_bars(f5)
        if f60:
            state.candles["full"]["60m"] = f60
            state.candles["day"]["60m"] = day_m.get("60m") or filter_day_session_bars(f60)
        if f1d:
            state.candles["full"]["1d"] = f1d
        if d1d:
            state.candles["day"]["1d"] = d1d
    except Exception as exc:
        logger.warning("Failed to preload seed_history.json: %s", exc)


async def sync_all_history(client: httpx.AsyncClient, initial: bool = False) -> None:
    tasks = [
        fetch_yahoo_kbars(client, "5m", is_daily=False),
        fetch_yahoo_kbars(client, "60m", is_daily=False),
        fetch_cnyes_daily(client, days=730),
        fetch_finmind_day_only_daily(client, days=730),
    ]
    res_5m, res_60m, res_full_1d, res_day_1d = await asyncio.gather(*tasks, return_exceptions=True)

    if isinstance(res_5m, list) and res_5m:
        state.candles["full"]["5m"] = merge_history_bars(state.candles["full"]["5m"], res_5m)
        day_5m = filter_day_session_bars(state.candles["full"]["5m"])
        if day_5m:
            state.candles["day"]["5m"] = merge_history_bars(state.candles["day"]["5m"], day_5m)
    elif isinstance(res_5m, Exception):
        logger.warning("Failed to sync 5m kbars: %s", res_5m)

    if isinstance(res_60m, list) and res_60m:
        state.candles["full"]["60m"] = merge_history_bars(state.candles["full"]["60m"], res_60m)
        day_60m = filter_day_session_bars(state.candles["full"]["60m"])
        if day_60m:
            state.candles["day"]["60m"] = merge_history_bars(state.candles["day"]["60m"], day_60m)
    elif isinstance(res_60m, Exception):
        logger.warning("Failed to sync 60m kbars: %s", res_60m)

    if isinstance(res_full_1d, list) and res_full_1d:
        state.candles["full"]["1d"] = merge_history_bars(state.candles["full"]["1d"], res_full_1d)
    else:
        try:
            fallback_1d = await fetch_yahoo_kbars(client, "d", is_daily=True)
            if fallback_1d:
                state.candles["full"]["1d"] = merge_history_bars(state.candles["full"]["1d"], fallback_1d)
        except Exception as exc:
            logger.warning("Failed to sync fallback full 1d kbars: %s", exc)

    if isinstance(res_day_1d, list) and res_day_1d:
        state.candles["day"]["1d"] = merge_history_bars(state.candles["day"]["1d"], res_day_1d)
    elif isinstance(res_day_1d, Exception):
        logger.warning("Failed to sync FinMind day-only 1d kbars: %s", res_day_1d)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "" or val == "-":
            return default
        return int(float(val))
    except (ValueError, TypeError):
        return default


def update_live_candle(mode: str, tf: str, bar_key: Any, price: float, vol_delta: int) -> dict[str, Any] | None:
    bars = state.candles[mode][tf]
    if not bars:
        new_bar = {
            "time": bar_key,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": max(0, vol_delta),
        }
        bars.append(new_bar)
        return new_bar

    last_bar = bars[-1]
    if tf == "1d" and isinstance(last_bar["time"], str) and isinstance(bar_key, str) and last_bar["time"] >= bar_key:
        last_bar["close"] = price
        last_bar["high"] = max(last_bar["high"], price)
        last_bar["low"] = min(last_bar["low"], price)
        if vol_delta > 0:
            last_bar["volume"] += vol_delta
        return last_bar

    if bar_key == last_bar["time"]:
        last_bar["close"] = price
        last_bar["high"] = max(last_bar["high"], price)
        last_bar["low"] = min(last_bar["low"], price)
        if vol_delta > 0:
            last_bar["volume"] += vol_delta
        return last_bar

    if bar_key > last_bar["time"]:
        new_bar = {
            "time": bar_key,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": max(0, vol_delta),
        }
        bars.append(new_bar)
        return new_bar

    return last_bar


async def _fetch_taifex_near_month(client: httpx.AsyncClient, mtype: str) -> dict[str, Any] | None:
    payload = {
        "MarketType": mtype,
        "SymbolType": "F",
        "KindID": "1",
        "CID": "TXF",
        "ExpireMonth": "",
        "RowSize": "全部",
        "PageNo": "",
        "SortColumn": "",
        "AscDesc": "A",
    }
    resp = await client.post(
        TAIFEX_QUOTE_URL,
        content=json.dumps(payload),
        headers={**HTTP_HEADERS, "Content-Type": "application/json"},
        timeout=6.0,
    )
    resp.raise_for_status()
    quote_list = (resp.json() or {}).get("RtData", {}).get("QuoteList") or []
    for item in quote_list:
        sym_id = str(item.get("SymbolID", ""))
        if sym_id.endswith("-S") or sym_id.endswith("-P"):
            continue
        if _safe_float(item.get("CLastPrice")) > 0:
            return item
    return None


def _parse_taifex_quote_dict(
    near_item: dict[str, Any],
    symbol_name: str,
    session_label: str,
    is_trading: bool,
    now_dt: datetime.datetime,
) -> tuple[dict[str, Any], datetime.datetime]:
    price = _safe_float(near_item.get("CLastPrice"))
    ref_price = _safe_float(near_item.get("CRefPrice"), price)
    diff = _safe_float(near_item.get("CDiff"), round(price - ref_price, 2))
    pct = _safe_float(
        near_item.get("CDiffRate"),
        round((diff / ref_price) * 100, 2) if ref_price else 0.0,
    )
    total_vol = _safe_int(near_item.get("CTotalVolume"))
    ctime = str(near_item.get("CTime", "")).zfill(6)
    cdate = str(near_item.get("CDate", ""))
    time_fmt = f"{ctime[0:2]}:{ctime[2:4]}:{ctime[4:6]}" if len(ctime) >= 6 else now_dt.strftime("%H:%M:%S")

    trade_dt = now_dt
    if len(cdate) == 8 and len(ctime) >= 6:
        try:
            trade_dt = datetime.datetime(
                int(cdate[0:4]),
                int(cdate[4:6]),
                int(cdate[6:8]),
                int(ctime[0:2]),
                int(ctime[2:4]),
                int(ctime[4:6]),
                tzinfo=TW_TZ,
            )
        except ValueError:
            trade_dt = now_dt

    q_dict = {
        "symbol": symbol_name,
        "contract": str(near_item.get("DispCName", "")).strip(),
        "price": price,
        "change": diff,
        "pct": pct,
        "open": _safe_float(near_item.get("COpenPrice"), price),
        "high": _safe_float(near_item.get("CHighPrice"), price),
        "low": _safe_float(near_item.get("CLowPrice"), price),
        "ref_price": ref_price,
        "volume": total_vol,
        "session": session_label,
        "is_trading": is_trading,
        "updated_at": time_fmt,
    }
    return q_dict, trade_dt


async def poll_day_closing_quote(client: httpx.AsyncClient) -> None:
    """於非日盤時段更新一次純日盤 (MarketType='0') 收盤報價列。"""
    now_dt = datetime.datetime.now(tz=TW_TZ)
    if is_day_session_now(now_dt):
        return
    try:
        day_item = await _fetch_taifex_near_month(client, "0")
        if day_item is not None:
            q_day, _ = _parse_taifex_quote_dict(day_item, "台指近", "日盤已收盤", False, now_dt)
            state.quotes["day"].update(q_day)
        elif state.candles["day"]["1d"]:
            last_1d = state.candles["day"]["1d"][-1]
            prev_1d = state.candles["day"]["1d"][-2] if len(state.candles["day"]["1d"]) >= 2 else last_1d
            diff = round(last_1d["close"] - prev_1d["close"], 2)
            pct = round((diff / prev_1d["close"]) * 100, 2) if prev_1d["close"] else 0.0
            state.quotes["day"].update(
                {
                    "symbol": "台指近",
                    "contract": "近月日盤",
                    "price": last_1d["close"],
                    "change": diff,
                    "pct": pct,
                    "open": last_1d["open"],
                    "high": last_1d["high"],
                    "low": last_1d["low"],
                    "ref_price": prev_1d["close"],
                    "volume": last_1d["volume"],
                    "session": "日盤已收盤",
                    "is_trading": False,
                    "updated_at": "13:45:00",
                }
            )
    except Exception as exc:
        logger.debug("Day closing quote poll error: %s", exc)


async def poll_taifex_quote(client: httpx.AsyncClient) -> bool:
    """
    向期交所官方行情網讀取最新近月成交價：
    - 日盤時段 (08:45~13:45)：同時更新「台指近全 (full)」與「台指近 (day)」！
    - 夜盤時段 (15:00~05:00)：僅更新「台指近全 (full)」，「台指近 (day)」維持日盤收盤不動！
    """
    now_dt = datetime.datetime.now(tz=TW_TZ)
    mtype, session_label, is_trading = detect_session(now_dt)

    near_item = await _fetch_taifex_near_month(client, mtype)
    if near_item is None and mtype == "1":
        near_item = await _fetch_taifex_near_month(client, "0")
        is_trading = False

    if near_item is None:
        state.quotes["full"]["session"] = session_label
        state.quotes["full"]["is_trading"] = is_trading
        return False

    q_full, trade_dt = _parse_taifex_quote_dict(near_item, "台指近全", session_label, is_trading, now_dt)
    total_vol = q_full["volume"]
    price = q_full["price"]

    if state.last_market_type != mtype or state.last_total_volume is None or total_vol < state.last_total_volume:
        vol_delta = 0
    else:
        vol_delta = total_vol - state.last_total_volume
    state.last_market_type = mtype
    state.last_total_volume = total_vol

    prev_sig = (
        state.quotes["full"]["price"],
        state.quotes["full"]["volume"],
        state.quotes["full"]["session"],
    )
    state.quotes["full"].update(q_full)

    if is_trading and price > 0:
        t5 = calc_intraday_bar_time(trade_dt, "5m")
        t60 = calc_intraday_bar_time(trade_dt, "60m")
        update_live_candle("full", "5m", t5, price, vol_delta)
        update_live_candle("full", "60m", t60, price, vol_delta)
        update_live_candle("full", "1d", calc_trading_day_str(trade_dt, include_night=True), price, vol_delta)

        # 若正處於日盤一般交易時段 (MarketType == "0")，同步推進「台指近 (純日盤)」
        if mtype == "0":
            q_day = {**q_full, "symbol": "台指近"}
            state.quotes["day"].update(q_day)
            if state.last_day_total_volume is None or total_vol < state.last_day_total_volume:
                day_vol_delta = 0
            else:
                day_vol_delta = total_vol - state.last_day_total_volume
            state.last_day_total_volume = total_vol

            update_live_candle("day", "5m", t5, price, day_vol_delta)
            update_live_candle("day", "60m", t60, price, day_vol_delta)
            update_live_candle("day", "1d", calc_trading_day_str(trade_dt, include_night=False), price, day_vol_delta)

    new_sig = (
        state.quotes["full"]["price"],
        state.quotes["full"]["volume"],
        state.quotes["full"]["session"],
    )
    return new_sig != prev_sig


def _build_ws_payload() -> dict[str, Any]:
    modes_payload: dict[str, Any] = {}
    for m in ("full", "day"):
        modes_payload[m] = {
            "quote": state.quotes[m],
            "bars": {
                tf: (state.candles[m][tf][-1] if state.candles[m][tf] else None)
                for tf in ("5m", "60m", "1d")
            },
            "wave_by_tf": wave_analyzer.analyze_all_timeframes(state.candles[m], state.quotes[m]["price"]),
        }
    return {
        "type": "tick",
        "modes": modes_payload,
        # 向下相容舊欄位 (預設 full)
        **modes_payload["full"],
    }


async def broadcast_live_update() -> None:
    if not state.clients:
        return
    msg = _build_ws_payload()
    dead: list[WebSocket] = []
    for ws in list(state.clients):
        try:
            await ws.send_json(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        state.clients.discard(ws)


async def background_worker() -> None:
    load_local_seed_history()
    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            await sync_all_history(client, initial=True)
            await poll_taifex_quote(client)
            await poll_day_closing_quote(client)
            logger.info(
                "Initial load complete: full(5m=%d,60m=%d,1d=%d price=%s) | day(5m=%d,60m=%d,1d=%d price=%s)",
                len(state.candles["full"]["5m"]),
                len(state.candles["full"]["60m"]),
                len(state.candles["full"]["1d"]),
                state.quotes["full"]["price"],
                len(state.candles["day"]["5m"]),
                len(state.candles["day"]["60m"]),
                len(state.candles["day"]["1d"]),
                state.quotes["day"]["price"],
            )
        except Exception as exc:
            logger.error("Initial load error: %s", exc)

        last_hist_sync = asyncio.get_event_loop().time()
        while True:
            now_dt = datetime.datetime.now(tz=TW_TZ)
            _, _, is_trading = detect_session(now_dt)
            sleep_sec = 1.5 if is_trading else 10.0

            try:
                changed = await poll_taifex_quote(client)
                if changed:
                    await broadcast_live_update()
            except Exception as exc:
                logger.debug("Quote poll error: %s", exc)

            now_loop = asyncio.get_event_loop().time()
            sync_interval = 60.0 if is_trading else 300.0
            if now_loop - last_hist_sync >= sync_interval:
                last_hist_sync = now_loop
                try:
                    await sync_all_history(client, initial=False)
                    await poll_day_closing_quote(client)
                except Exception as exc:
                    logger.debug("History sync error: %s", exc)

            await asyncio.sleep(sleep_sec)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(background_worker())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="台指近全 / 台指近 極簡即時看盤", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/kbars")
async def api_kbars(
    tf: str = Query("5m", pattern="^(5m|60m|1d)$"),
    mode: str = Query("full", pattern="^(full|day)$"),
) -> JSONResponse:
    return JSONResponse(
        {
            "mode": mode,
            "tf": tf,
            "quote": state.quotes[mode],
            "candles": state.candles[mode][tf],
            "wave_overlays": get_wave_overlays(mode, tf),
        }
    )


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    state.clients.add(ws)
    try:
        await ws.send_json(_build_ws_payload())
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        state.clients.discard(ws)
    except Exception:
        state.clients.discard(ws)


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="root_static")
