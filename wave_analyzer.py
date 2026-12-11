"""
台指近全 第二階段核心引擎：ATR 動態波浪定位 (1-5 推動浪 / 四大 A-B-C 修正浪含奔跑型) 與三步驟進場順序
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
    """檢查 6 個轉折點 [P0..P5] 是否符合 5 浪推動鐵律。"""
    if len(pts) != 6:
        return False, "", 0.0

    v = [p["value"] for p in pts]
    if pts[0]["kind"] == "L":
        w1, w3, w5 = v[1] - v[0], v[3] - v[2], v[5] - v[4]
        if w1 <= 0 or w3 <= 0 or w5 <= 0:
            return False, "", 0.0
        if not (v[2] > v[0] and v[3] > v[1] and v[4] > v[2] and v[5] >= v[3] - 0.1 * w3):
            return False, "", 0.0
        if w3 < w1 and w3 < w5:
            return False, "", 0.0
        if v[4] < v[1] - 0.08 * w1:
            return False, "", 0.0
        return True, "UP", 100.0 + (20.0 if v[4] >= v[1] else 5.0) + (15.0 if w3 >= w1 else 5.0)

    if pts[0]["kind"] == "H":
        w1, w3, w5 = v[0] - v[1], v[2] - v[3], v[4] - v[5]
        if w1 <= 0 or w3 <= 0 or w5 <= 0:
            return False, "", 0.0
        if not (v[2] < v[0] and v[3] < v[1] and v[4] < v[2] and v[5] <= v[3] + 0.1 * w3):
            return False, "", 0.0
        if w3 < w1 and w3 < w5:
            return False, "", 0.0
        if v[4] > v[1] + 0.08 * w1:
            return False, "", 0.0
        return True, "DOWN", 100.0 + (20.0 if v[4] <= v[1] else 5.0) + (15.0 if w3 >= w1 else 5.0)

    return False, "", 0.0


def _match_abc_5pivots(sub5: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    給定 5 個連續轉折點 [P_prev, P0(起點), PA, PB, PC]，辨識四大 ABC 修正型態：
      1. 奔跑型 ABC (Running Flat): B 突破 P0 極值、且 C 不破 PA 極值（極強勢順勢換手！）
      2. 擴張型 ABC (Expanded Flat): B 突破 P0 極值、且 C 反向跌破/突破 PA 極值（穿頭破底洗盤）
      3. 平台型 ABC (Regular Flat): B 齊平 P0 極值 (0.85~1.005*A)、C 回測 PA 附近
      4. 鋸齒型 ABC (Zigzag): B 不過 P0 (<0.85*A)、C 破 PA 或達 0.60~2.1*A
    """
    if len(sub5) != 5:
        return None

    p_prev, p0, pa, pb, pc = sub5
    vp, v0, va, vb, vc = p_prev["value"], p0["value"], pa["value"], pb["value"], pc["value"]

    # 多頭趨勢中之回檔 ABC (P_prev=L -> P0=H -> PA=L -> PB=H -> PC=L)，完成後順大勢做多
    if p_prev["kind"] == "L" and p0["kind"] == "H":
        prior_rise = v0 - vp
        len_a = v0 - va
        len_b = vb - va
        len_c = vb - vc
        if prior_rise <= 0 or len_a <= 0 or len_b <= 0 or len_c <= 0:
            return None
        # A 與 C 皆不可跌破前波起漲低點 vp，確保仍屬多方趨勢內的修正波
        if va <= vp or vc <= vp or prior_rise < 1.1 * len_a:
            return None

        b_a = len_b / len_a
        c_a = len_c / len_a
        c_b = len_c / len_b

        # 1. 多方奔跑型 ABC: B 突破 P0 創高 + C 拉回不破 A 底 (vc > va) 且進入 P0 附近整理
        if 1.005 <= b_a <= 1.95 and vc > va and c_b >= 0.30 and vc <= (v0 + 0.25 * len_a):
            return {
                "abc_type": "RUNNING",
                "score": 96.0,
                "labels": {
                    pa["idx"]: "(A)",
                    pb["idx"]: "(B)過高",
                    pc["idx"]: "(C)奔跑",
                },
                "label_styles": {
                    pa["idx"]: "running",
                    pb["idx"]: "running",
                    pc["idx"]: "running",
                },
                "wave_dir": "UP",
                "wave_name": "🔥 多方奔跑型ABC (C)浪尾(強勢擬多)",
                "setup_zone": "WAVEC_RUNNING_END",
                "target_dir": "LONG",
                "anchor_pivot": pc,
                "invalidation_price": va,
            }

        # 2. 多方擴張型 ABC: B 穿頭過 P0 + C 破 A 底洗盤 (但不破前波起點 vp)
        if 1.005 <= b_a <= 1.75 and vc <= va and 0.85 <= c_a <= 2.25:
            return {
                "abc_type": "EXPANDED",
                "score": 91.0,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)穿頭", pc["idx"]: "(C)擴張"},
                "label_styles": {},
                "wave_dir": "UP",
                "wave_name": "擴張型ABC (C)浪尾(破底擬翻多)",
                "setup_zone": "WAVEC_END",
                "target_dir": "LONG",
                "anchor_pivot": pc,
                "invalidation_price": vc,
            }

        # 3. 多方平台型 ABC: B 接近前高 P0 + C 回測 A 低點附近
        if 0.85 <= b_a < 1.005 and 0.70 <= c_a <= 1.35:
            return {
                "abc_type": "FLAT",
                "score": 89.5,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)", pc["idx"]: "(C)平台"},
                "label_styles": {},
                "wave_dir": "UP",
                "wave_name": "平台型ABC (C)浪尾(支撐擬多)",
                "setup_zone": "WAVEC_END",
                "target_dir": "LONG",
                "anchor_pivot": pc,
                "invalidation_price": min(va, vc),
            }

        # 4. 多方鋸齒型 ABC: B 不過高 + C 破 A 低或達 0.60~2.1*A
        if 0.25 <= b_a < 0.85 and vc <= (va + 0.05 * len_a) and 0.60 <= c_a <= 2.10:
            return {
                "abc_type": "ZIGZAG",
                "score": 89.0,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)", pc["idx"]: "(C)"},
                "label_styles": {},
                "wave_dir": "UP",
                "wave_name": "鋸齒型ABC (C)浪尾(修正滿足擬多)",
                "setup_zone": "WAVEC_END",
                "target_dir": "LONG",
                "anchor_pivot": pc,
                "invalidation_price": vc,
            }

    # 空頭趨勢中之反彈 ABC (P_prev=H -> P0=L -> PA=H -> PB=L -> PC=H)，完成後順大勢做空
    if p_prev["kind"] == "H" and p0["kind"] == "L":
        prior_drop = vp - v0
        len_a = va - v0
        len_b = va - vb
        len_c = vc - vb
        if prior_drop <= 0 or len_a <= 0 or len_b <= 0 or len_c <= 0:
            return None
        if va >= vp or vc >= vp or prior_drop < 1.1 * len_a:
            return None

        b_a = len_b / len_a
        c_a = len_c / len_a
        c_b = len_c / len_b

        # 1. 空方奔跑型 ABC: B 直接跌破 P0 創新低 + C 反彈不過 A 高 (vc < va)
        if 1.005 <= b_a <= 1.95 and vc < va and c_b >= 0.30 and vc >= (v0 - 0.25 * len_a):
            return {
                "abc_type": "RUNNING",
                "score": 96.0,
                "labels": {
                    pa["idx"]: "(A)",
                    pb["idx"]: "(B)破低",
                    pc["idx"]: "(C)奔跑",
                },
                "label_styles": {
                    pa["idx"]: "running",
                    pb["idx"]: "running",
                    pc["idx"]: "running",
                },
                "wave_dir": "DOWN",
                "wave_name": "🔥 空方奔跑型ABC (C)浪尾(強勢擬空)",
                "setup_zone": "WAVEC_RUNNING_END",
                "target_dir": "SHORT",
                "anchor_pivot": pc,
                "invalidation_price": va,
            }

        # 2. 空方擴張型 ABC
        if 1.005 <= b_a <= 1.75 and vc >= va and 0.85 <= c_a <= 2.25:
            return {
                "abc_type": "EXPANDED",
                "score": 91.0,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)破底", pc["idx"]: "(C)擴張"},
                "label_styles": {},
                "wave_dir": "DOWN",
                "wave_name": "擴張型ABC (C)浪尾(穿頭擬翻空)",
                "setup_zone": "WAVEC_END",
                "target_dir": "SHORT",
                "anchor_pivot": pc,
                "invalidation_price": vc,
            }

        # 3. 空方平台型 ABC
        if 0.85 <= b_a < 1.005 and 0.70 <= c_a <= 1.35:
            return {
                "abc_type": "FLAT",
                "score": 89.5,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)", pc["idx"]: "(C)平台"},
                "label_styles": {},
                "wave_dir": "DOWN",
                "wave_name": "平台型ABC (C)浪尾(遇壓擬空)",
                "setup_zone": "WAVEC_END",
                "target_dir": "SHORT",
                "anchor_pivot": pc,
                "invalidation_price": max(va, vc),
            }

        # 4. 空方鋸齒型 ABC
        if 0.25 <= b_a < 0.85 and vc >= (va - 0.05 * len_a) and 0.60 <= c_a <= 2.10:
            return {
                "abc_type": "ZIGZAG",
                "score": 89.0,
                "labels": {pa["idx"]: "(A)", pb["idx"]: "(B)", pc["idx"]: "(C)"},
                "label_styles": {},
                "wave_dir": "DOWN",
                "wave_name": "鋸齒型ABC (C)浪尾(反彈滿足擬空)",
                "setup_zone": "WAVEC_END",
                "target_dir": "SHORT",
                "anchor_pivot": pc,
                "invalidation_price": vc,
            }

    return None


def classify_wave_structure(pivots: list[dict[str, Any]], live_price: float) -> dict[str, Any]:
    """
    對轉折點序列進行客觀波浪定位，標出活躍波浪 (1)-(5) 與四大 (A)-(B)-(C)（含奔跑型），
    並判定目前是否處於黃金轉折準備區（2浪尾、B浪尾、C浪尾／奔跑型C浪尾）。
    """
    empty_res: dict[str, Any] = {
        "labels": {},
        "label_styles": {},
        "abc_type": None,
        "wave_dir": "NEUTRAL",
        "wave_name": "盤整結構建立中",
        "setup_zone": None,
        "target_dir": None,
        "anchor_pivot": None,
        "invalidation_price": None,
    }
    m = len(pivots)
    if m < 3:
        return empty_res

    best_match: dict[str, Any] | None = None
    best_score = -1.0

    # 1. 檢查「完整 5 浪推動 + 後續 0~3 段 A-B-C 修正（含奔跑型／擴張型）」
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
                **empty_res,
                "score": base_score,
                "labels": labels_map,
                "wave_dir": imp_dir,
                "wave_name": f"{'多方' if imp_dir == 'UP' else '空方'} (5)浪末段",
                "anchor_pivot": sub[5],
                "invalidation_price": sub[4]["value"],
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 1:
            labels_map[sub[6]["idx"]] = "(A)"
            corr_dir = "拉回修正" if imp_dir == "UP" else "反彈修正"
            cand = {
                **empty_res,
                "score": base_score + 10.0,
                "labels": labels_map,
                "wave_dir": "DOWN" if imp_dir == "UP" else "UP",
                "wave_name": f"{corr_dir} (A)浪推進中",
                "anchor_pivot": sub[6],
                "invalidation_price": p5,
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 2:
            pa, pb = sub[6]["value"], sub[7]["value"]
            len_a = abs(p5 - pa)
            if len_a <= 0:
                continue
            b_a = abs(pb - pa) / len_a
            if b_a > 1.85:
                continue
            b_overshoot = (pb > p5) if imp_dir == "UP" else (pb < p5)
            labels_map[sub[6]["idx"]] = "(A)"
            labels_map[sub[7]["idx"]] = ("(B)過高" if imp_dir == "UP" else "(B)破低") if b_overshoot else "(B)"
            in_b_zone = 0.28 <= b_a <= 1.02 and (
                (imp_dir == "UP" and live_price <= p5) or (imp_dir == "DOWN" and live_price >= p5)
            )
            t_dir = "SHORT" if imp_dir == "UP" else "LONG"
            w_name = (
                f"強勢{'過高' if imp_dir == 'UP' else '破低'} (B)浪(留意奔跑型C浪)"
                if b_overshoot
                else (f"{'拉回' if imp_dir == 'UP' else '反彈'} (B)浪尾(擬接C浪)" if in_b_zone else "(B)浪整理中")
            )
            cand = {
                **empty_res,
                "score": base_score + 20.0,
                "labels": labels_map,
                "wave_dir": "DOWN" if imp_dir == "UP" else "UP",
                "wave_name": w_name,
                "setup_zone": "WAVEB_END" if in_b_zone else None,
                "target_dir": t_dir if in_b_zone else None,
                "anchor_pivot": sub[7],
                "invalidation_price": p5,
            }
            if cand["score"] > best_score:
                best_score = cand["score"]
                best_match = cand

        elif post_legs == 3:
            abc_res = _match_abc_5pivots(sub[4:9])
            if abc_res:
                merged_labels = {**labels_map, **abc_res["labels"]}
                cand = {
                    **empty_res,
                    **abc_res,
                    "score": base_score + 30.0,
                    "labels": merged_labels,
                }
                if cand["score"] > best_score:
                    best_score = cand["score"]
                    best_match = cand

    # 2. 直接以最近 5 點檢查獨立四大 ABC 修正結構（含 🔥 奔跑型 ABC！）
    if m >= 5:
        abc5 = _match_abc_5pivots(pivots[m - 5 :])
        if abc5 and abc5["score"] > best_score:
            best_score = abc5["score"]
            best_match = {**empty_res, **abc5}

    # 3. 檢查進行中的推動第 4 浪 [5點: P0..P4]
    if m >= 5 and 92.0 > best_score:
        sub5 = pivots[m - 5 :]
        v = [p["value"] for p in sub5]
        if sub5[0]["kind"] == "L":
            w1 = v[1] - v[0]
            if w1 > 0 and v[2] > v[0] and v[3] > v[1] and v[4] > v[2] and v[4] >= v[1] - 0.08 * w1:
                best_score = 92.0
                best_match = {
                    **empty_res,
                    "score": 92.0,
                    "labels": {sub5[1]["idx"]: "(1)", sub5[2]["idx"]: "(2)", sub5[3]["idx"]: "(3)", sub5[4]["idx"]: "(4)"},
                    "wave_dir": "UP",
                    "wave_name": "多方 (4)浪整理中",
                    "anchor_pivot": sub5[4],
                    "invalidation_price": v[1],
                }
        else:
            w1 = v[0] - v[1]
            if w1 > 0 and v[2] < v[0] and v[3] < v[1] and v[4] < v[2] and v[4] <= v[1] + 0.08 * w1:
                best_score = 92.0
                best_match = {
                    **empty_res,
                    "score": 92.0,
                    "labels": {sub5[1]["idx"]: "(1)", sub5[2]["idx"]: "(2)", sub5[3]["idx"]: "(3)", sub5[4]["idx"]: "(4)"},
                    "wave_dir": "DOWN",
                    "wave_name": "空方 (4)浪整理中",
                    "anchor_pivot": sub5[4],
                    "invalidation_price": v[1],
                }

    # 4. 檢查 4 點結構：區分「前波大趨勢後的 (A)-(B) 修正尾（準備走 C 浪）」與「推動 (1)-(2)-(3)」
    if m >= 4:
        sub4 = pivots[m - 4 :]
        vp, v0, v1, v2 = [p["value"] for p in sub4]

        # 4a. 前波大跌 (vp -> v0) 後出現反彈 (A) + 回測 (B)：準備接反彈 (C) 浪或留意奔跑型 B 浪破底
        if sub4[0]["kind"] == "H" and v0 < vp and v1 > v0:
            prior_drop = vp - v0
            len_a = v1 - v0
            if prior_drop >= 1.45 * len_a:
                b_a = abs(v1 - v2) / len_a if len_a > 0 else 0.0
                if v0 <= v2 < v1 and 0.25 <= b_a <= 1.0 and live_price >= v0 and 90.5 > best_score:
                    best_score = 90.5
                    best_match = {
                        **empty_res,
                        "abc_type": "AB_DEVELOPING",
                        "score": 90.5,
                        "labels": {sub4[2]["idx"]: "(A)", sub4[3]["idx"]: "(B)"},
                        "wave_dir": "UP",
                        "wave_name": "反彈ABC (B)浪尾(擬接C浪)",
                        "setup_zone": "WAVEB_END",
                        "target_dir": "LONG",
                        "anchor_pivot": sub4[3],
                        "invalidation_price": v0,
                    }
                elif v2 < v0 and 1.0 < b_a <= 1.75 and 88.5 > best_score:
                    best_score = 88.5
                    best_match = {
                        **empty_res,
                        "abc_type": "RUNNING_B",
                        "score": 88.5,
                        "labels": {sub4[2]["idx"]: "(A)", sub4[3]["idx"]: "(B)破低"},
                        "label_styles": {sub4[2]["idx"]: "running", sub4[3]["idx"]: "running"},
                        "wave_dir": "DOWN",
                        "wave_name": "空方強勢 (B)浪破低(留意奔跑型C浪反彈)",
                        "anchor_pivot": sub4[3],
                    }

        # 4b. 前波大漲 (vp -> v0) 後出現拉回 (A) + 反彈 (B)：準備接下殺 (C) 浪或留意奔跑型 B 浪過高
        elif sub4[0]["kind"] == "L" and v0 > vp and v1 < v0:
            prior_rise = v0 - vp
            len_a = v0 - v1
            if prior_rise >= 1.45 * len_a:
                b_a = abs(v2 - v1) / len_a if len_a > 0 else 0.0
                if v1 < v2 <= v0 and 0.25 <= b_a <= 1.0 and live_price <= v0 and 90.5 > best_score:
                    best_score = 90.5
                    best_match = {
                        **empty_res,
                        "abc_type": "AB_DEVELOPING",
                        "score": 90.5,
                        "labels": {sub4[2]["idx"]: "(A)", sub4[3]["idx"]: "(B)"},
                        "wave_dir": "DOWN",
                        "wave_name": "拉回ABC (B)浪尾(擬接C浪)",
                        "setup_zone": "WAVEB_END",
                        "target_dir": "SHORT",
                        "anchor_pivot": sub4[3],
                        "invalidation_price": v0,
                    }
                elif v2 > v0 and 1.0 < b_a <= 1.75 and 88.5 > best_score:
                    best_score = 88.5
                    best_match = {
                        **empty_res,
                        "abc_type": "RUNNING_B",
                        "score": 88.5,
                        "labels": {sub4[2]["idx"]: "(A)", sub4[3]["idx"]: "(B)過高"},
                        "label_styles": {sub4[2]["idx"]: "running", sub4[3]["idx"]: "running"},
                        "wave_dir": "UP",
                        "wave_name": "多方強勢 (B)浪過高(留意奔跑型C浪回測)",
                        "anchor_pivot": sub4[3],
                    }

        # 4c. 推動 (1)-(2)-(3) 主升/主跌
        if 86.0 > best_score:
            if sub4[0]["kind"] == "L" and v0 > vp and v1 > vp and v2 > v0:
                best_score = 86.0
                best_match = {
                    **empty_res,
                    "score": 86.0,
                    "labels": {sub4[1]["idx"]: "(1)", sub4[2]["idx"]: "(2)", sub4[3]["idx"]: "(3)"},
                    "wave_dir": "UP",
                    "wave_name": "多方 (3)浪主升推進中",
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v1,
                }
            elif sub4[0]["kind"] == "H" and v0 < vp and v1 < vp and v2 < v0:
                best_score = 86.0
                best_match = {
                    **empty_res,
                    "score": 86.0,
                    "labels": {sub4[1]["idx"]: "(1)", sub4[2]["idx"]: "(2)", sub4[3]["idx"]: "(3)"},
                    "wave_dir": "DOWN",
                    "wave_name": "空方 (3)浪主跌推進中",
                    "anchor_pivot": sub4[3],
                    "invalidation_price": v1,
                }

    # 5. 檢查最新 3 點結構 (1)-(2) 回檔尾（準備接第 3 浪主升/主跌）
    if best_match is None or best_match["setup_zone"] is None:
        sub3 = pivots[m - 3 :]
        v = [p["value"] for p in sub3]
        if sub3[0]["kind"] == "L" and v[1] > v[0] and v[0] < v[2] < v[1]:
            w1 = v[1] - v[0]
            retrace = (v[1] - v[2]) / w1 if w1 > 0 else 0.0
            if 0.28 <= retrace <= 0.88 and v[0] < live_price < (v[1] + 0.1 * w1) and best_score < 90.0:
                best_match = {
                    **empty_res,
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
            if 0.28 <= retrace <= 0.88 and (v[1] - 0.1 * w1) < live_price < v[0] and best_score < 90.0:
                best_match = {
                    **empty_res,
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
        up_leg = pivots[-1]["value"] > pivots[-2]["value"]
        return {
            **empty_res,
            "wave_dir": "UP" if up_leg else "DOWN",
            "wave_name": "多方波段推進中" if up_leg else "空方波段推進中",
        }

    return best_match


def _augment_historical_abc_labels(
    recent_pivots: list[dict[str, Any]],
    active_labels: dict[int, str],
    active_styles: dict[int, str],
) -> tuple[dict[int, str], dict[int, str]]:
    """
    在目前畫面可見的近期轉折點中，額外標出已完成且不與當下浪位重疊的歷史 ABC / 奔跑型 ABC，
    方便使用者直接在圖上復盤辨識 ABC 波與奔跑型結構。
    """
    labels = dict(active_labels)
    styles = dict(active_styles)
    min_active_idx = min(labels.keys()) if labels else 10**9
    added_sets = 0

    k = len(recent_pivots) - 5
    while k >= 0 and added_sets < 1:
        window = recent_pivots[k : k + 5]
        # 僅標註位於當前活躍標記左側、不重疊的最近一組歷史 ABC / 奔跑型，維持畫面極簡不雜亂
        if window[4]["idx"] < min_active_idx and all(p["idx"] not in labels for p in window[2:]):
            matched = _match_abc_5pivots(window)
            if matched:
                labels.update(matched["labels"])
                styles.update(matched.get("label_styles") or {})
                min_active_idx = window[2]["idx"]
                added_sets += 1
                k -= 3
                continue
        k -= 1

    return labels, styles


def _find_5m_small_123(
    bars_5m: list[dict[str, Any]],
    pivots_5m: list[dict[str, Any]],
    target_dir: str,
    anchor_60m_time: Any,
    live_price: float,
) -> tuple[int, float | None, float | None, str]:
    """當 Step 1 成立時，檢查 5分K 是否走出小 1-2-3 結構。"""
    if not bars_5m or len(pivots_5m) < 2:
        return 1, None, None, "等待 5分K 走出小1-2止穩結構"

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
        p1 = next((p for p in after_p0 if p["kind"] == "H"), None)
        if p1 is None:
            return 1, None, p0["value"], f"5分K 初步止跌(守 {int(p0['value'])})，等待小1浪高點"

        p1_idx_in_after = after_p0.index(p1)
        p2 = next((p for p in after_p0[p1_idx_in_after + 1 :] if p["kind"] == "L"), None)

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

    high_candidates = [(i, p) for i, p in enumerate(recent_pivs) if p["kind"] == "H"]
    if not high_candidates:
        return 1, None, None, "等待 5分K 見頂打出第一高點"

    p0_pos, p0 = max(high_candidates, key=lambda x: x[1]["value"])
    if live_price >= p0["value"]:
        return 1, None, p0["value"], "5分K 持續創高中，等待止漲"

    after_p0 = recent_pivs[p0_pos + 1 :]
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
    max_pivots: int = 16,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """將近期波段轉折點轉為前端虛線折線與浪位標籤（奔跑型 ABC 以亮青色高亮顯示）。"""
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

    labels_map, styles_map = _augment_historical_abc_labels(
        recent,
        wave_info.get("labels") or {},
        wave_info.get("label_styles") or {},
    )

    markers: list[dict[str, Any]] = []
    for p in recent:
        lbl = labels_map.get(p["idx"])
        if not lbl:
            continue
        style = styles_map.get(p["idx"], "")
        if style == "running" or "奔跑" in lbl:
            color = "#22d3ee"  # 亮青色突顯奔跑型強勢 ABC
        elif lbl.startswith("(A)") or lbl.startswith("(B)") or lbl.startswith("(C)"):
            color = "#f59e0b"  # 琥珀金色標示一般 ABC 修正波
        else:
            color = "#c084fc"  # 亮紫色標示 (1)~(5) 推動浪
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
    """一次完成 1d / 60m / 5m 三週期波浪運算（含奔跑型 ABC）與跨週期 Step 1~3 進場順序評估。"""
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
    detail_msg = "60分K 未達三大轉折區（2浪尾／B浪尾／C浪尾・奔跑型），觀望等待"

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
        "h1_abc_type": info_60m.get("abc_type"),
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
            "tf_abc_type": info.get("abc_type"),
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
