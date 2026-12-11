"""
台指近全 第二階段核心引擎：ATR 動態波浪定位 (1-5 / A-B-C) 與三步驟進場順序 (Step 1 -> 2 -> 3)
純 Python 實作，零額外第三方套件相依。
"""

from __future__ import annotations

from typing import Any

ATR_MULTIPLIERS: dict[str, float] = {
    "1d": 1.5,
    "60m": 1.8,
    "5m": 2.0,
}


def compute_atr_series(bars: list[dict[str, Any]], period: int = 14) -> list[float]:
    """計算每根 K 棒對應之平滑 ATR(14) 序列。"""
    n = len(bars)
    if n == 0:
        return []

    trs: list[float] = []
    for i, b in enumerate(bars):
        h = float(b["high"])
        l = float(b["low"])
        if i == 0:
            tr = h - l
        else:
            prev_c = float(bars[i - 1]["close"])
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)

    atrs: list[float] = []
    running = 0.0
    for i, tr in enumerate(trs):
        if i < period:
            running += tr
            val = running / (i + 1)
        else:
            val = (atrs[-1] * (period - 1) + tr) / period
        min_floor = max(10.0, float(bars[i]["close"]) * 0.0004)
        atrs.append(max(val, min_floor))

    return atrs


def extract_swings(bars: list[dict[str, Any]], tf: str) -> list[dict[str, Any]]:
    """
    以 ATR 動態門檻提取嚴格高低交替且時間遞增的波段轉折點 (ZigZag Pivots)。
    回傳元素格式:
      { "idx": int, "time": int|str, "value": float, "kind": "H"|"L", "confirmed": bool, "atr": float }
    """
    n = len(bars)
    if n < 5:
        return []

    mult = ATR_MULTIPLIERS.get(tf, 1.8)
    atrs = compute_atr_series(bars, period=14)

    pivots: list[dict[str, Any]] = []
    direction = 0  # 1: 尋找高點(上升段), -1: 尋找低點(下降段)

    cand_h_idx = 0
    cand_h = float(bars[0]["high"])
    cand_l_idx = 0
    cand_l = float(bars[0]["low"])

    for i in range(1, n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        thresh = mult * atrs[i]

        if direction == 0:
            if h >= cand_h:
                cand_h = h
                cand_h_idx = i
            if l <= cand_l:
                cand_l = l
                cand_l_idx = i

            if (h - cand_l) >= thresh and i > cand_l_idx:
                pivots.append(
                    {
                        "idx": cand_l_idx,
                        "time": bars[cand_l_idx]["time"],
                        "value": cand_l,
                        "kind": "L",
                        "confirmed": True,
                        "atr": atrs[cand_l_idx],
                    }
                )
                direction = 1
                cand_h = h
                cand_h_idx = i
            elif (cand_h - l) >= thresh and i > cand_h_idx:
                pivots.append(
                    {
                        "idx": cand_h_idx,
                        "time": bars[cand_h_idx]["time"],
                        "value": cand_h,
                        "kind": "H",
                        "confirmed": True,
                        "atr": atrs[cand_h_idx],
                    }
                )
                direction = -1
                cand_l = l
                cand_l_idx = i

        elif direction == 1:
            if h >= cand_h:
                cand_h = h
                cand_h_idx = i
            elif (cand_h - l) >= thresh and i > cand_h_idx:
                pivots.append(
                    {
                        "idx": cand_h_idx,
                        "time": bars[cand_h_idx]["time"],
                        "value": cand_h,
                        "kind": "H",
                        "confirmed": True,
                        "atr": atrs[cand_h_idx],
                    }
                )
                direction = -1
                cand_l = l
                cand_l_idx = i

        elif direction == -1:
            if l <= cand_l:
                cand_l = l
                cand_l_idx = i
            elif (h - cand_l) >= thresh and i > cand_l_idx:
                pivots.append(
                    {
                        "idx": cand_l_idx,
                        "time": bars[cand_l_idx]["time"],
                        "value": cand_l,
                        "kind": "L",
                        "confirmed": True,
                        "atr": atrs[cand_l_idx],
                    }
                )
                direction = 1
                cand_h = h
                cand_h_idx = i

    # 附加末端正在發展中的極值點 (confirmed=False)
    if pivots:
        last_idx = pivots[-1]["idx"]
        if direction == 1 and cand_h_idx > last_idx:
            pivots.append(
                {
                    "idx": cand_h_idx,
                    "time": bars[cand_h_idx]["time"],
                    "value": cand_h,
                    "kind": "H",
                    "confirmed": False,
                    "atr": atrs[cand_h_idx],
                }
            )
            # 若自發展中高點已明顯拉回 (>= 0.85 * ATR)，補上尾端進行中回檔點以即時反映 2浪/B浪末端
            tail_low_idx = cand_h_idx
            tail_low = cand_h
            for j in range(cand_h_idx + 1, n):
                if float(bars[j]["low"]) < tail_low:
                    tail_low = float(bars[j]["low"])
                    tail_low_idx = j
            if tail_low_idx > cand_h_idx and (cand_h - tail_low) >= 0.85 * atrs[-1]:
                pivots[-1]["confirmed"] = True
                pivots.append(
                    {
                        "idx": tail_low_idx,
                        "time": bars[tail_low_idx]["time"],
                        "value": tail_low,
                        "kind": "L",
                        "confirmed": False,
                        "atr": atrs[tail_low_idx],
                    }
                )

        elif direction == -1 and cand_l_idx > last_idx:
            pivots.append(
                {
                    "idx": cand_l_idx,
                    "time": bars[cand_l_idx]["time"],
                    "value": cand_l,
                    "kind": "L",
                    "confirmed": False,
                    "atr": atrs[cand_l_idx],
                }
            )
            tail_high_idx = cand_l_idx
            tail_high = cand_l
            for j in range(cand_l_idx + 1, n):
                if float(bars[j]["high"]) > tail_high:
                    tail_high = float(bars[j]["high"])
                    tail_high_idx = j
            if tail_high_idx > cand_l_idx and (tail_high - cand_l) >= 0.85 * atrs[-1]:
                pivots[-1]["confirmed"] = True
                pivots.append(
                    {
                        "idx": tail_high_idx,
                        "time": bars[tail_high_idx]["time"],
                        "value": tail_high,
                        "kind": "H",
                        "confirmed": False,
                        "atr": atrs[tail_high_idx],
                    }
                )

    return pivots


def _check_impulse_5(pts: list[dict[str, Any]]) -> tuple[bool, str, float]:
    """
    檢查 6 個轉折點 [P0, P1, P2, P3, P4, P5] 是否符合 5 浪推動鐵律。
    回傳 (是否成立, "UP"|"DOWN", 結構分數)
    """
    if len(pts) != 6:
        return False, "", 0.0

    v = [p["value"] for p in pts]
    if pts[0]["kind"] == "L":  # 多方推動 1-2-3-4-5
        w1 = v[1] - v[0]
        w3 = v[3] - v[2]
        w5 = v[5] - v[4]
        if w1 <= 0 or w3 <= 0 or w5 <= 0:
            return False, "", 0.0
        # 鐵律 1: 2浪不破1浪底; 3浪過1浪高; 5浪過3浪高(或至少持平衰竭)
        if not (v[2] > v[0] and v[3] > v[1] and v[4] > v[2] and v[5] >= v[3] - 0.1 * w3):
            return False, "", 0.0
        # 鐵律 2: 3浪不是最短的一浪
        if w3 < w1 and w3 < w5:
            return False, "", 0.0
        # 鐵律 3: 4浪低點不重疊1浪高點 (期貨允許極微小毛刺 8%)
        if v[4] < v[1] - 0.08 * w1:
            return False, "", 0.0
        overlap_bonus = 20.0 if v[4] >= v[1] else 5.0
        w3_bonus = 15.0 if w3 >= w1 else 5.0
        return True, "UP", 100.0 + overlap_bonus + w3_bonus

    if pts[0]["kind"] == "H":  # 空方推動 1-2-3-4-5
        w1 = v[0] - v[1]
        w3 = v[2] - v[3]
        w5 = v[4] - v[5]
        if w1 <= 0 or w3 <= 0 or w5 <= 0:
            return False, "", 0.0
        if not (v[2] < v[0] and v[3] < v[1] and v[4] < v[2] and v[5] <= v[3] + 0.1 * w3):
            return False, "", 0.0
        if w3 < w1 and w3 < w5:
            return False, "", 0.0
        if v[4] > v[1] + 0.08 * w1:
            return False, "", 0.0
        overlap_bonus = 20.0 if v[4] <= v[1] else 5.0
        w3_bonus = 15.0 if w3 >= w1 else 5.0
        return True, "DOWN", 100.0 + overlap_bonus + w3_bonus

    return False, "", 0.0


def classify_wave_structure(pivots: list[dict[str, Any]], live_price: float) -> dict[str, Any]:
    """
    對轉折點序列進行客觀波浪定位，標出最近一組活躍波浪 (1)-(5) 與 (A)-(B)-(C)，
    並判定目前是否處於三大黃金轉折準備區（2浪尾、B浪尾、C浪尾）。
    """
    empty_res: dict[str, Any] = {
        "labels": {},  # pivot idx -> label string
        "wave_dir": "NEUTRAL",  # 當前波段主方向 UP / DOWN
        "wave_name": "盤整結構建立中",
        "setup_zone": None,  # "WAVE2_END" | "WAVEB_END" | "WAVEC_END" | None
        "target_dir": None,  # 擬進場方向 "LONG" | "SHORT" | None
        "anchor_pivot": None,  # 轉折區極值點 dict
        "invalidation_price": None,
    }
    m = len(pivots)
    if m < 3:
        return empty_res

    best_match: dict[str, Any] | None = None
    best_score = -1.0

    # 1. 優先檢查「完整 5 浪推動 + 後續 0~3 段 A-B-C 修正」(共需 6 ~ 9 個轉折點)
    for post_legs in (3, 2, 1, 0):
        need = 6 + post_legs
        if m < need:
            continue
        sub = pivots[m - need :]
        ok5, imp_dir, base_score = _check_impulse_5(sub[:6])
        if not ok5:
            continue

        p5 = sub[5]["value"]
        labels_map: dict[int, str] = {
            sub[1]["idx"]: "(1)",
            sub[2]["idx"]: "(2)",
            sub[3]["idx"]: "(3)",
            sub[4]["idx"]: "(4)",
            sub[5]["idx"]: "(5)",
        }

        if post_legs == 0:
            cand = {
                "score": base_score,
                "labels": labels_map,
                "wave_dir": imp_dir,
                "wave_name": f"{'多方' if imp_dir == 'UP' else '空方'} (5)浪末段",
                "setup_zone": None,  # 第5浪末段警戒不追、不摸頂抓A浪
                "target_dir": None,
                "anchor_pivot": sub[5],
                "invalidation_price": sub[4]["value"],
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 1:
            labels_map[sub[6]["idx"]] = "(A)"
            corr_dir = "空方修正" if imp_dir == "UP" else "多方反彈"
            cand = {
                "score": base_score + 10.0,
                "labels": labels_map,
                "wave_dir": "DOWN" if imp_dir == "UP" else "UP",
                "wave_name": f"{corr_dir} (A)浪推進中",
                "setup_zone": None,
                "target_dir": None,
                "anchor_pivot": sub[6],
                "invalidation_price": p5,
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 2:
            pa = sub[6]["value"]
            pb = sub[7]["value"]
            len_a = abs(p5 - pa)
            if len_a <= 0:
                continue
            # B浪不可大幅突破第5浪極值
            valid_b = (pb <= p5 + 0.04 * len_a) if imp_dir == "UP" else (pb >= p5 - 0.04 * len_a)
            if not valid_b:
                continue
            retrace_b = abs(pb - pa) / len_a
            labels_map[sub[6]["idx"]] = "(A)"
            labels_map[sub[7]["idx"]] = "(B)"
            in_b_zone = 0.28 <= retrace_b <= 0.98 and (
                (imp_dir == "UP" and live_price <= p5) or (imp_dir == "DOWN" and live_price >= p5)
            )
            t_dir = "SHORT" if imp_dir == "UP" else "LONG"
            cand = {
                "score": base_score + 20.0,
                "labels": labels_map,
                "wave_dir": "DOWN" if imp_dir == "UP" else "UP",
                "wave_name": f"{'空方' if t_dir == 'SHORT' else '多方'}修正 (B)浪尾" if in_b_zone else "(B)浪整理中",
                "setup_zone": "WAVEB_END" if in_b_zone else None,
                "target_dir": t_dir if in_b_zone else None,
                "anchor_pivot": sub[7],
                "invalidation_price": p5,
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 3:
            pa = sub[6]["value"]
            pb = sub[7]["value"]
            pc = sub[8]["value"]
            len_a = abs(p5 - pa)
            if len_a <= 0:
                continue
            valid_b = (pb <= p5 + 0.04 * len_a) if imp_dir == "UP" else (pb >= p5 - 0.04 * len_a)
            valid_c = (pc < pb) if imp_dir == "UP" else (pc > pb)
            if not (valid_b and valid_c):
                continue
            len_c = abs(pb - pc)
            c_ratio = len_c / len_a
            labels_map[sub[6]["idx"]] = "(A)"
            labels_map[sub[7]["idx"]] = "(B)"
            labels_map[sub[8]["idx"]] = "(C)"
            # C浪進入 0.618 ~ 2.0 倍 A浪或已破 A 浪終點，即視為 C浪尾準備反手區
            broke_a = (pc <= pa) if imp_dir == "UP" else (pc >= pa)
            in_c_zone = (broke_a or c_ratio >= 0.618) and c_ratio <= 2.2
            t_dir = "LONG" if imp_dir == "UP" else "SHORT"
            cand = {
                "score": base_score + 25.0,
                "labels": labels_map,
                "wave_dir": imp_dir,
                "wave_name": f"ABC修正 (C)浪尾(擬翻{'多' if t_dir == 'LONG' else '空'})" if in_c_zone else "ABC修正 (C)浪推進中",
                "setup_zone": "WAVEC_END" if in_c_zone else None,
                "target_dir": t_dir if in_c_zone else None,
                "anchor_pivot": sub[8],
                "invalidation_price": pc,
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

    # 2. 檢查進行中的推動浪 (1)-(2)-(3)-(4) [5點]、(1)-(2)-(3) 或 獨立 (A)-(B)-(C) [4點]、(1)-(2) 或 (A)-(B) [3點]
    if m >= 5:
        sub5 = pivots[m - 5 :]
        v = [p["value"] for p in sub5]
        if sub5[0]["kind"] == "L":
            w1 = v[1] - v[0]
            if w1 > 0 and v[2] > v[0] and v[3] > v[1] and v[4] > v[2] and v[4] >= v[1] - 0.08 * w1:
                cand = {
                    "score": 92.0,
                    "labels": {
                        sub5[1]["idx"]: "(1)",
                        sub5[2]["idx"]: "(2)",
                        sub5[3]["idx"]: "(3)",
                        sub5[4]["idx"]: "(4)",
                    },
                    "wave_dir": "UP",
                    "wave_name": "多方 (4)浪整理中",
                    "setup_zone": None,
                    "target_dir": None,
                    "anchor_pivot": sub5[4],
                    "invalidation_price": v[1],
                }
                if cand["score"] > best_score:
                    best_score = cand["score"]
                    best_match = cand
        else:
            w1 = v[0] - v[1]
            if w1 > 0 and v[2] < v[0] and v[3] < v[1] and v[4] < v[2] and v[4] <= v[1] + 0.08 * w1:
                cand = {
                    "score": 92.0,
                    "labels": {
                        sub5[1]["idx"]: "(1)",
                        sub5[2]["idx"]: "(2)",
                        sub5[3]["idx"]: "(3)",
                        sub5[4]["idx"]: "(4)",
                    },
                    "wave_dir": "DOWN",
                    "wave_name": "空方 (4)浪整理中",
                    "setup_zone": None,
                    "target_dir": None,
                    "anchor_pivot": sub5[4],
                    "invalidation_price": v[1],
                }
                if cand["score"] > best_score:
                    best_score = cand["score"]
                    best_match = cand

    if m >= 4:
        sub4 = pivots[m - 4 :]
        v = [p["value"] for p in sub4]
        # 判斷背景前波起點以區分「主升/主跌 (1)-(2)-(3)」與「拉回修正 (A)-(B)-(C)」
        prior_vals = [p["value"] for p in pivots[max(0, m - 9) : m - 3]]
        if sub4[0]["kind"] == "L" and v[1] > v[0] and v[2] > v[0] and v[3] > v[1]:
            len1 = v[1] - v[0]
            len3 = v[3] - v[2]
            prior_high = max(prior_vals) if prior_vals else v[3]
            # 若 P0 之前是大幅下跌、且本次三段反彈尚未過前波大高點且 C 與 A 幅度相近，視為多方反彈 ABC (C浪尾擬放空)
            is_abc_bounce = (prior_high > v[3]) and (0.6 <= (len3 / len1) <= 1.65) and (v[0] <= min(prior_vals))
            if is_abc_bounce:
                cand = {
                    "score": 88.0,
                    "labels": {sub4[1]["idx"]: "(A)", sub4[2]["idx"]: "(B)", sub4[3]["idx"]: "(C)"},
                    "wave_dir": "DOWN",
                    "wave_name": "反彈ABC (C)浪尾(擬翻空)",
                    "setup_zone": "WAVEC_END",
                    "target_dir": "SHORT",
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v[3],
                }
            else:
                cand = {
                    "score": 86.0,
                    "labels": {sub4[1]["idx"]: "(1)", sub4[2]["idx"]: "(2)", sub4[3]["idx"]: "(3)"},
                    "wave_dir": "UP",
                    "wave_name": "多方 (3)浪主升推進中",
                    "setup_zone": None,
                    "target_dir": None,
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v[2],
                }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif sub4[0]["kind"] == "H" and v[1] < v[0] and v[2] < v[0] and v[3] < v[1]:
            len1 = v[0] - v[1]
            len3 = v[2] - v[3]
            prior_low = min(prior_vals) if prior_vals else v[3]
            is_abc_pullback = (prior_low < v[3]) and (0.6 <= (len3 / len1) <= 1.65) and (v[0] >= max(prior_vals))
            if is_abc_pullback:
                cand = {
                    "score": 88.0,
                    "labels": {sub4[1]["idx"]: "(A)", sub4[2]["idx"]: "(B)", sub4[3]["idx"]: "(C)"},
                    "wave_dir": "UP",
                    "wave_name": "拉回ABC (C)浪尾(擬翻多)",
                    "setup_zone": "WAVEC_END",
                    "target_dir": "LONG",
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v[3],
                }
            else:
                cand = {
                    "score": 86.0,
                    "labels": {sub4[1]["idx"]: "(1)", sub4[2]["idx"]: "(2)", sub4[3]["idx"]: "(3)"},
                    "wave_dir": "DOWN",
                    "wave_name": "空方 (3)浪主跌推進中",
                    "setup_zone": None,
                    "target_dir": None,
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v[2],
                }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

    # 3. 檢查最新 3 點結構 (1)-(2) 回檔尾 (準備做第 3 浪主升/主跌)
    if best_match is None or best_match["setup_zone"] is None:
        sub3 = pivots[m - 3 :]
        v = [p["value"] for p in sub3]
        if sub3[0]["kind"] == "L" and v[1] > v[0] and v[0] < v[2] < v[1]:
            w1 = v[1] - v[0]
            retrace = (v[1] - v[2]) / w1 if w1 > 0 else 0.0
            in_w2_zone = 0.28 <= retrace <= 0.88 and v[0] < live_price < (v[1] + 0.1 * w1)
            if in_w2_zone and best_score < 95.0:
                best_match = {
                    "score": 90.0,
                    "labels": {sub3[1]["idx"]: "(1)", sub3[2]["idx"]: "(2)"},
                    "wave_dir": "UP",
                    "wave_name": "多方 (2)浪尾(擬接3浪)",
                    "setup_zone": "WAVE2_END",
                    "target_dir": "LONG",
                    "anchor_pivot": sub3[2],
                    "invalidation_price": v[0],
                }
        elif sub3[0]["kind"] == "H" and v[1] < v[0] and v[1] < v[2] < v[0]:
            w1 = v[0] - v[1]
            retrace = (v[2] - v[1]) / w1 if w1 > 0 else 0.0
            in_w2_zone = 0.28 <= retrace <= 0.88 and (v[1] - 0.1 * w1) < live_price < v[0]
            if in_w2_zone and best_score < 95.0:
                best_match = {
                    "score": 90.0,
                    "labels": {sub3[1]["idx"]: "(1)", sub3[2]["idx"]: "(2)"},
                    "wave_dir": "DOWN",
                    "wave_name": "空方 (2)浪尾(擬接3浪)",
                    "setup_zone": "WAVE2_END",
                    "target_dir": "SHORT",
                    "anchor_pivot": sub3[2],
                    "invalidation_price": v[0],
                }

    if best_match is None:
        last_p = pivots[-1]
        prev_p = pivots[-2]
        up_leg = last_p["value"] > prev_p["value"]
        return {
            **empty_res,
            "wave_dir": "UP" if up_leg else "DOWN",
            "wave_name": "多方波段推進中" if up_leg else "空方波段推進中",
        }

    return best_match


def _find_5m_small_123(
    bars_5m: list[dict[str, Any]],
    pivots_5m: list[dict[str, Any]],
    target_dir: str,
    anchor_60m_time: Any,
    live_price: float,
) -> tuple[int, float | None, float | None, str]:
    """
    當 Step 1 (60分K 進入轉折準備區) 成立時，檢查 5分K 是否走出小 1-2-3 結構。
    回傳: (step: 1|2|3, trigger_price, stop_price, detail_msg)
    """
    if not bars_5m or len(pivots_5m) < 2:
        return 1, None, None, "等待 5分K 走出小1-2止穩結構"

    # 60分K 時間戳為該小時結束時間，往前預留 75 分鐘以涵蓋該小時內真實出現的 5分K 極值點
    min_time = (int(anchor_60m_time) - 4500) if isinstance(anchor_60m_time, (int, float)) else 0
    recent_pivs = [p for p in pivots_5m if isinstance(p["time"], (int, float)) and p["time"] >= min_time]
    if len(recent_pivs) < 2:
        recent_pivs = pivots_5m[-5:]

    atrs_5m = compute_atr_series(bars_5m, period=14)
    cur_atr = atrs_5m[-1] if atrs_5m else 25.0

    if target_dir == "LONG":
        low_candidates = [(i, p) for i, p in enumerate(recent_pivs) if p["kind"] == "L"]
        if not low_candidates:
            return 1, None, None, "等待 5分K 落底打出第一隻腳"

        p0_pos, p0 = min(low_candidates, key=lambda x: x[1]["value"])
        if live_price <= p0["value"]:
            return 1, None, p0["value"], "5分K 持續探底中，等待止跌"

        after_p0 = recent_pivs[p0_pos + 1 :]
        if not after_p0:
            # 檢查 K 棒是否已自 P0 拉出初步小反彈 + 小回檔
            return 1, None, p0["value"], f"5分K 初步止跌(守 {int(p0['value'])})，等待小1-2結構"

        p1 = next((p for p in after_p0 if p["kind"] == "H"), None)
        if p1 is None:
            return 1, None, p0["value"], f"5分K 初步止跌(守 {int(p0['value'])})，等待小1浪高點"

        p1_idx_in_after = after_p0.index(p1)
        p2 = next((p for p in after_p0[p1_idx_in_after + 1 :] if p["kind"] == "L"), None)

        # 若尚未形成正式 P2 轉折，檢查 K 棒自 P1 後是否已有小幅回檔整理且不破 P0
        has_pullback = False
        if p2 is not None and p2["value"] > p0["value"]:
            has_pullback = True
        elif p1["idx"] < len(bars_5m) - 1:
            post_low = min(float(b["low"]) for b in bars_5m[p1["idx"] + 1 :])
            if p0["value"] < post_low <= (p1["value"] - 0.6 * cur_atr):
                has_pullback = True

        if not has_pullback:
            return 1, None, p0["value"], f"5分K 小1浪上攻中，等待小2浪回測不破 {int(p0['value'])}"

        trigger = float(p1["value"])
        stop = float(p0["value"])
        if live_price >= trigger:
            return 3, trigger, stop, f"突破 5分K 小1浪高 {int(trigger)}，多單進場觸發！"
        return 2, trigger, stop, f"5分K 小1-2完成，突破 {int(trigger)} 觸發做多"

    # target_dir == "SHORT"
    high_candidates = [(i, p) for i, p in enumerate(recent_pivs) if p["kind"] == "H"]
    if not high_candidates:
        return 1, None, None, "等待 5分K 見頂打出第一高點"

    p0_pos, p0 = max(high_candidates, key=lambda x: x[1]["value"])
    if live_price >= p0["value"]:
        return 1, None, p0["value"], "5分K 持續創高中，等待止漲"

    after_p0 = recent_pivs[p0_pos + 1 :]
    if not after_p0:
        return 1, None, p0["value"], f"5分K 初步遇壓(守 {int(p0['value'])})，等待小1-2結構"

    p1 = next((p for p in after_p0 if p["kind"] == "L"), None)
    if p1 is None:
        return 1, None, p0["value"], f"5分K 初步遇壓(守 {int(p0['value'])})，等待小1浪低點"

    p1_idx_in_after = after_p0.index(p1)
    p2 = next((p for p in after_p0[p1_idx_in_after + 1 :] if p["kind"] == "H"), None)

    has_bounce = False
    if p2 is not None and p2["value"] < p0["value"]:
        has_bounce = True
    elif p1["idx"] < len(bars_5m) - 1:
        post_high = max(float(b["high"]) for b in bars_5m[p1["idx"] + 1 :])
        if (p1["value"] + 0.6 * cur_atr) <= post_high < p0["value"]:
            has_bounce = True

    if not has_bounce:
        return 1, None, p0["value"], f"5分K 小1浪回落中，等待小2浪反彈不過 {int(p0['value'])}"

    trigger = float(p1["value"])
    stop = float(p0["value"])
    if live_price <= trigger:
        return 3, trigger, stop, f"跌破 5分K 小1浪低 {int(trigger)}，空單進場觸發！"
    return 2, trigger, stop, f"5分K 小1-2完成，跌破 {int(trigger)} 觸發做空"


def _build_chart_overlays_for_tf(
    pivots: list[dict[str, Any]],
    wave_info: dict[str, Any],
    max_pivots: int = 15,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """
    將指定週期之近期波段轉折點轉為前端 Lightweight Charts 所需之:
      (confirmed_line, developing_line, markers)
    只取最近 max_pivots 個關鍵轉折點，保持畫面極簡清晰。
    """
    if not pivots:
        return [], [], []

    recent = pivots[-max_pivots:]
    confirmed_pts = [p for p in recent if p["confirmed"]]
    confirmed_line = [{"time": p["time"], "value": p["value"]} for p in confirmed_pts]

    developing_line: list[dict[str, Any]] = []
    if len(recent) >= 2 and not recent[-1]["confirmed"]:
        developing_line = [
            {"time": recent[-2]["time"], "value": recent[-2]["value"]},
            {"time": recent[-1]["time"], "value": recent[-1]["value"]},
        ]

    labels_map: dict[int, str] = wave_info.get("labels") or {}
    markers: list[dict[str, Any]] = []
    for p in recent:
        lbl = labels_map.get(p["idx"])
        if not lbl:
            continue
        is_corr = lbl in ("(A)", "(B)", "(C)")
        color = "#f59e0b" if is_corr else "#c084fc"
        markers.append(
            {
                "time": p["time"],
                "position": "aboveBar" if p["kind"] == "H" else "belowBar",
                "color": color,
                "shape": "circle",
                "text": lbl,
            }
        )

    return confirmed_line, developing_line, markers


def analyze_all_timeframes(
    candles_by_tf: dict[str, list[dict[str, Any]]],
    live_price: float,
) -> dict[str, dict[str, Any]]:
    """
    一次完成 1d / 60m / 5m 三週期波浪運算與跨週期 Step 1~3 進場順序評估，
    供 API 單一週期查詢與 WebSocket 即時推播共用，避免重複計算。
    """
    bars_1d = candles_by_tf.get("1d") or []
    bars_60m = candles_by_tf.get("60m") or []
    bars_5m = candles_by_tf.get("5m") or []

    eff_price = live_price
    if eff_price <= 0 and bars_5m:
        eff_price = float(bars_5m[-1]["close"])

    pivs_1d = extract_swings(bars_1d, "1d")
    pivs_60m = extract_swings(bars_60m, "60m")
    pivs_5m = extract_swings(bars_5m, "5m")

    info_1d = classify_wave_structure(pivs_1d, eff_price)
    info_60m = classify_wave_structure(pivs_60m, eff_price)
    info_5m = classify_wave_structure(pivs_5m, eff_price)

    day_bias = "日K偏多" if info_1d["wave_dir"] == "UP" else ("日K偏空" if info_1d["wave_dir"] == "DOWN" else "日K整理")

    step = 0
    direction: str | None = info_60m.get("target_dir")
    trigger_price: float | None = None
    stop_price: float | None = None
    detail_msg = "60分K 未達三大轉折區（2浪尾／B浪尾／C浪尾），觀望等待"

    if info_60m.get("setup_zone") and direction in ("LONG", "SHORT"):
        anchor = info_60m.get("anchor_pivot") or {}
        step, trigger_price, stop_price, detail_msg = _find_5m_small_123(
            bars_5m=bars_5m,
            pivots_5m=pivs_5m,
            target_dir=direction,
            anchor_60m_time=anchor.get("time", 0),
            live_price=eff_price,
        )

    entry_plan = {
        "day_bias": day_bias,
        "day_wave": info_1d["wave_name"],
        "h1_wave": info_60m["wave_name"],
        "setup_zone": info_60m.get("setup_zone"),
        "step": step,
        "direction": direction,
        "trigger_price": trigger_price,
        "stop_price": stop_price if step in (2, 3) else None,
        "detail": detail_msg,
    }

    out: dict[str, dict[str, Any]] = {}
    for tf, (pivs, info) in (
        ("1d", (pivs_1d, info_1d)),
        ("60m", (pivs_60m, info_60m)),
        ("5m", (pivs_5m, info_5m)),
    ):
        confirmed_line, developing_line, markers = _build_chart_overlays_for_tf(pivs, info)
        out[tf] = {
            "confirmed_line": confirmed_line,
            "developing_line": developing_line,
            "markers": markers,
            "tf_wave_name": info["wave_name"],
            "entry_plan": entry_plan,
        }
    return out


def analyze_market(
    active_tf: str,
    candles_by_tf: dict[str, list[dict[str, Any]]],
    live_price: float,
) -> dict[str, Any]:
    """單一週期查詢入口。"""
    all_res = analyze_all_timeframes(candles_by_tf, live_price)
    return all_res.get(active_tf, all_res["5m"])
