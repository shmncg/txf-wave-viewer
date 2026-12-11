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
TAIFEX_QUOTE_URL = "https://mis.taifex.com.tw/futures/api/getQuoteList"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


class MarketState:
    def __init__(self) -> None:
        self.candles: dict[str, list[dict[str, Any]]] = {
            "5m": [],
            "60m": [],
            "1d": [],
        }
        self.quote: dict[str, Any] = {
            "symbol": "台指近全",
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
        self.last_market_type: str | None = None
        self.last_total_volume: int | None = None
        self.clients: set[WebSocket] = set()


state = MarketState()


def get_wave_overlays(tf: str) -> dict[str, Any]:
    """
    計算指定週期之波浪虛線折線、(1)-(5)/(A)-(B)-(C) 標記點與跨週期 Step 1~3 進場順序狀態。
    """
    return wave_analyzer.analyze_market(tf, state.candles, state.quote["price"])


def detect_session(now_dt: datetime.datetime) -> tuple[str, str, bool]:
    """
    依據台灣時間回傳 (期交所 MarketType, 顯示狀態文字, 是否盤中交易時段)
    MarketType: "0" = 日盤一般交易時段, "1" = 夜盤盤後交易時段
    """
    wd = now_dt.weekday()  # 0=Mon .. 6=Sun
    hhmmss = now_dt.hour * 10000 + now_dt.minute * 100 + now_dt.second

    # 週一至週五
    if 0 <= wd <= 4:
        if 84500 <= hhmmss <= 134530:
            return "0", "日盤交易中", True
        if 134530 < hhmmss < 150000:
            return "0", "盤間休市", False
        if hhmmss >= 150000:
            return "1", "夜盤交易中", True

    # 週二至週六凌晨 00:00 ~ 05:00 (歸屬前一日開啟之夜盤)
    if 1 <= wd <= 5 and hhmmss <= 50030:
        return "1", "夜盤交易中", True

    # 週二至週五清晨 05:00 ~ 08:45
    if 1 <= wd <= 4 and 50030 < hhmmss < 84500:
        return "1", "盤間休市", False

    # 週末或週一清晨休市，預設顯示最後一盤(夜盤)收盤資訊
    return "1", "休市", False


def calc_intraday_bar_time(trade_dt: datetime.datetime, tf: str) -> int:
    """
    計算分 K 歸屬之時間戳（對齊 Yahoo WTX& K 棒結束時間規則）
    """
    ts = int(trade_dt.timestamp())
    hhmmss = trade_dt.hour * 10000 + trade_dt.minute * 100 + trade_dt.second

    if tf == "5m":
        if hhmmss in (134500, 50000):
            return (ts // 300) * 300
        return (ts // 300 + 1) * 300

    if tf == "60m":
        # 日盤最後一小時為 13:00 ~ 13:45，結束時間固定對齊 13:45
        if 130000 <= hhmmss <= 134530:
            end_dt = trade_dt.replace(hour=13, minute=45, second=0, microsecond=0)
            return int(end_dt.timestamp())
        if hhmmss == 50000:
            return (ts // 3600) * 3600
        return (ts // 3600 + 1) * 3600

    raise ValueError(f"Unsupported intraday timeframe: {tf}")


def calc_trading_day_str(trade_dt: datetime.datetime) -> str:
    """
    計算全盤日 K 歸屬營業日 (YYYY-MM-DD)：15:00 開盤之夜盤歸屬次一營業日。
    """
    d = trade_dt.date()
    if trade_dt.hour >= 15:
        d = d + datetime.timedelta(days=1)
    while d.weekday() >= 5:  # 跳過週六(5)、週日(6)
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
        # Yahoo WTX& 成交量單位為「千口」，乘以 1000 還原為實際「口數」以與期交所即時口數一致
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
    """
    抓取近 2 年（約 500 根）全盤日 K，供第二階段大波段波浪定位使用。
    注意鉅亨網參數順序：from 為較新時間戳、to 為較舊時間戳。
    """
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


def merge_history_bars(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    合併背景同步之歷史 K 棒，保留最右側已由期交所即時 Tick 更新的最新價格與高低點，避免畫面回跳。
    """
    if not incoming:
        return existing
    if not existing:
        return incoming

    live_last = existing[-1]
    merged: dict[Any, dict[str, Any]] = {b["time"]: b for b in incoming}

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


async def sync_all_history(client: httpx.AsyncClient, initial: bool = False) -> None:
    tasks = [
        fetch_yahoo_kbars(client, "5m", is_daily=False),
        fetch_yahoo_kbars(client, "60m", is_daily=False),
        fetch_cnyes_daily(client, days=730),
    ]
    res_5m, res_60m, res_1d = await asyncio.gather(*tasks, return_exceptions=True)

    if isinstance(res_5m, list) and res_5m:
        state.candles["5m"] = res_5m if initial else merge_history_bars(state.candles["5m"], res_5m)
    elif isinstance(res_5m, Exception):
        logger.warning("Failed to sync 5m kbars: %s", res_5m)

    if isinstance(res_60m, list) and res_60m:
        state.candles["60m"] = res_60m if initial else merge_history_bars(state.candles["60m"], res_60m)
    elif isinstance(res_60m, Exception):
        logger.warning("Failed to sync 60m kbars: %s", res_60m)

    if isinstance(res_1d, list) and res_1d:
        state.candles["1d"] = res_1d if initial else merge_history_bars(state.candles["1d"], res_1d)
    else:
        # 備援：若鉅亨網日 K 異常，自動改抓 Yahoo 日 K
        try:
            fallback_1d = await fetch_yahoo_kbars(client, "d", is_daily=True)
            if fallback_1d:
                state.candles["1d"] = fallback_1d if initial else merge_history_bars(state.candles["1d"], fallback_1d)
        except Exception as exc:
            logger.warning("Failed to sync fallback 1d kbars: %s", exc)

    # 若尚未取得期交所即時報價，先以最新 5m K 棒填補初始價格顯示
    if state.quote["price"] == 0.0 and state.candles["5m"]:
        last_bar = state.candles["5m"][-1]
        prev_close = state.candles["1d"][-2]["close"] if len(state.candles["1d"]) >= 2 else last_bar["open"]
        diff = round(last_bar["close"] - prev_close, 2)
        pct = round((diff / prev_close) * 100, 2) if prev_close else 0.0
        state.quote.update(
            {
                "price": last_bar["close"],
                "open": last_bar["open"],
                "high": last_bar["high"],
                "low": last_bar["low"],
                "ref_price": prev_close,
                "change": diff,
                "pct": pct,
            }
        )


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


def update_live_candle(tf: str, bar_key: Any, price: float, vol_delta: int) -> dict[str, Any] | None:
    bars = state.candles[tf]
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
    # 若為日 K 且歷史端點已建立下一個營業日（例如遇連假歸屬更後面日期），直接更新最後一根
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


async def poll_taifex_quote(client: httpx.AsyncClient) -> bool:
    """
    向期交所官方行情網讀取最新台指期近月成交價，若有更新回傳 True。
    """
    now_dt = datetime.datetime.now(tz=TW_TZ)
    mtype, session_label, is_trading = detect_session(now_dt)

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

    # 挑選第一檔有效近月期貨合約（排除現貨列 TXF-S / TXF-P）
    near_item: dict[str, Any] | None = None
    for item in quote_list:
        sym_id = str(item.get("SymbolID", ""))
        if sym_id.endswith("-S") or sym_id.endswith("-P"):
            continue
        if _safe_float(item.get("CLastPrice")) > 0:
            near_item = item
            break

    # 若夜盤剛開盤尚未成交，退回讀取日盤收盤資訊顯示於頂部列
    if near_item is None and mtype == "1":
        payload["MarketType"] = "0"
        resp0 = await client.post(
            TAIFEX_QUOTE_URL,
            content=json.dumps(payload),
            headers={**HTTP_HEADERS, "Content-Type": "application/json"},
            timeout=6.0,
        )
        for item in (resp0.json() or {}).get("RtData", {}).get("QuoteList") or []:
            sym_id = str(item.get("SymbolID", ""))
            if not (sym_id.endswith("-S") or sym_id.endswith("-P")) and _safe_float(item.get("CLastPrice")) > 0:
                near_item = item
                is_trading = False
                break

    if near_item is None:
        state.quote["session"] = session_label
        state.quote["is_trading"] = is_trading
        return False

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

    # 計算本次單量差值（換盤或首次啟動時歸零基準，避免把整日累積總量灌入單根分 K）
    if state.last_market_type != mtype or state.last_total_volume is None or total_vol < state.last_total_volume:
        vol_delta = 0
    else:
        vol_delta = total_vol - state.last_total_volume
    state.last_market_type = mtype
    state.last_total_volume = total_vol

    time_fmt = f"{ctime[0:2]}:{ctime[2:4]}:{ctime[4:6]}" if len(ctime) >= 6 else now_dt.strftime("%H:%M:%S")

    prev_sig = (state.quote["price"], state.quote["volume"], state.quote["session"])
    state.quote.update(
        {
            "symbol": "台指近全",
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
    )

    # 僅在盤中交易時段將最新 Tick 推進三週期最右側 K 棒
    if is_trading and price > 0:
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

        update_live_candle("5m", calc_intraday_bar_time(trade_dt, "5m"), price, vol_delta)
        update_live_candle("60m", calc_intraday_bar_time(trade_dt, "60m"), price, vol_delta)
        update_live_candle("1d", calc_trading_day_str(trade_dt), price, vol_delta)

    new_sig = (state.quote["price"], state.quote["volume"], state.quote["session"])
    return new_sig != prev_sig


async def broadcast_live_update() -> None:
    if not state.clients:
        return
    wave_by_tf = wave_analyzer.analyze_all_timeframes(state.candles, state.quote["price"])
    msg = {
        "type": "tick",
        "quote": state.quote,
        "bars": {
            tf: (state.candles[tf][-1] if state.candles[tf] else None)
            for tf in ("5m", "60m", "1d")
        },
        "wave_by_tf": wave_by_tf,
    }
    dead: list[WebSocket] = []
    for ws in list(state.clients):
        try:
            await ws.send_json(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        state.clients.discard(ws)


async def background_worker() -> None:
    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            await sync_all_history(client, initial=True)
            await poll_taifex_quote(client)
            logger.info(
                "Initial load complete: 5m=%d, 60m=%d, 1d=%d, price=%s (%s)",
                len(state.candles["5m"]),
                len(state.candles["60m"]),
                len(state.candles["1d"]),
                state.quote["price"],
                state.quote["session"],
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


app = FastAPI(title="台指近全 極簡即時看盤", lifespan=lifespan)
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
async def api_kbars(tf: str = Query("5m", pattern="^(5m|60m|1d)$")) -> JSONResponse:
    return JSONResponse(
        {
            "tf": tf,
            "quote": state.quote,
            "candles": state.candles[tf],
            "wave_overlays": get_wave_overlays(tf),
        }
    )


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    state.clients.add(ws)
    try:
        # 連線建立立即推送一次最新報價、各週期當根 K 棒與波浪定位狀態
        wave_by_tf = wave_analyzer.analyze_all_timeframes(state.candles, state.quote["price"])
        await ws.send_json(
            {
                "type": "tick",
                "quote": state.quote,
                "bars": {
                    tf: (state.candles[tf][-1] if state.candles[tf] else None)
                    for tf in ("5m", "60m", "1d")
                },
                "wave_by_tf": wave_by_tf,
            }
        )
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        state.clients.discard(ws)
    except Exception:
        state.clients.discard(ws)


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="root_static")
