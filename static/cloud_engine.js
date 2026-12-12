/**
 * 台指近全 (full) / 台指近・純日盤 (day) 雙版本雲端無伺服器引擎 (GitHub Pages / 靜態網址專用)
 * - 台指近全：整合 seed_history + 鉅亨網 CORS 端點全盤分K/日K與秒級報價
 * - 台指近(純日盤)：嚴格過濾 08:45~13:45 一般交易時段分K + FinMind CORS 官方純日盤日K（保留 08:45 跳空缺口，夜盤時段鎖定日盤收盤不跳動）
 */
(function () {
  const TW_OFFSET_SEC = 8 * 3600;
  const CNYES_5M_URL =
    'https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=5&symbol=TWF:TXF:FUTURES&quote=1';
  const CNYES_1D_URL = (nowTs, oldTs) =>
    `https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=D&symbol=TWF:TXF:FUTURES&from=${nowTs}&to=${oldTs}`;
  const FINMIND_DAY_1D_URL = (startDate) =>
    `https://api.finmindtrade.com/api/v4/data?dataset=TaiwanFuturesDaily&data_id=TX&start_date=${encodeURIComponent(startDate)}`;

  const ATR_MULT_BY_GRAN = {
    standard: { '1d': 1.5, '60m': 1.8, '5m': 2.0 },
    fine: { '1d': 0.85, '60m': 1.0, '5m': 1.1 },
  };
  const EXPECTED_BAR_SEC = { '5m': 300, '60m': 3600 };

  const cloudState = {
    candles: {
      full: { '5m': [], '60m': [], '1d': [] },
      day: { '5m': [], '60m': [], '1d': [] },
    },
    quotes: { full: null, day: null },
    waveByMode: { full: null, day: null },
    initialized: false,
    pollTimer: null,
    onTickCallback: null,
  };

  function twPartsFromEpoch(tsSec) {
    const dt = new Date((Number(tsSec) + TW_OFFSET_SEC) * 1000);
    return {
      year: dt.getUTCFullYear(),
      month: dt.getUTCMonth() + 1,
      day: dt.getUTCDate(),
      weekday: dt.getUTCDay(),
      hour: dt.getUTCHours(),
      minute: dt.getUTCMinutes(),
      second: dt.getUTCSeconds(),
    };
  }

  function formatTwDate(tsSec) {
    const p = twPartsFromEpoch(tsSec);
    return `${p.year}-${String(p.month).padStart(2, '0')}-${String(p.day).padStart(2, '0')}`;
  }

  function formatTwClockNow() {
    const nowSec = Math.floor(Date.now() / 1000);
    const p = twPartsFromEpoch(nowSec);
    return `${String(p.hour).padStart(2, '0')}:${String(p.minute).padStart(2, '0')}:${String(p.second).padStart(2, '0')}`;
  }

  function isDaySessionBar(endTsSec) {
    const p = twPartsFromEpoch(endTsSec);
    if (p.weekday === 0 || p.weekday === 6) return false;
    const hhmm = p.hour * 100 + p.minute;
    return hhmm > 845 && hhmm <= 1345;
  }

  function isDaySessionNow() {
    const p = twPartsFromEpoch(Math.floor(Date.now() / 1000));
    if (p.weekday < 1 || p.weekday > 5) return false;
    const hhmm = p.hour * 100 + p.minute;
    return hhmm >= 845 && hhmm <= 1345;
  }

  function detectFullSessionLabel(isTradingFlag) {
    const p = twPartsFromEpoch(Math.floor(Date.now() / 1000));
    const hhmm = p.hour * 100 + p.minute;
    const isWeekday = p.weekday >= 1 && p.weekday <= 5;

    if (isWeekday && hhmm >= 845 && hhmm <= 1345) {
      return { session: '日盤交易中', is_trading: true };
    }
    if ((isWeekday && hhmm >= 1500) || (p.weekday >= 2 && p.weekday <= 6 && hhmm <= 500)) {
      return { session: '夜盤交易中', is_trading: true };
    }
    if (isTradingFlag) {
      return { session: '交易中', is_trading: true };
    }
    return { session: '休市', is_trading: false };
  }

  function calc60mEndTsFrom5mStart(startTs) {
    const p = twPartsFromEpoch(startTs);
    const hhmm = p.hour * 100 + p.minute;
    if (hhmm >= 1300 && hhmm < 1345) {
      const utcMs = Date.UTC(p.year, p.month - 1, p.day, 13, 45, 0) - TW_OFFSET_SEC * 1000;
      return Math.floor(utcMs / 1000);
    }
    return (Math.floor(startTs / 3600) + 1) * 3600;
  }

  function tradingDay(ts, includeNight = true) {
    let p = twPartsFromEpoch(ts);
    if (includeNight && p.hour >= 15) {
      ts += 86400;
      p = twPartsFromEpoch(ts);
    }
    while (p.weekday === 0 || p.weekday === 6) {
      ts += 86400;
      p = twPartsFromEpoch(ts);
    }
    return formatTwDate(ts);
  }

  function calcTradingDayStrNow(includeNight = true) {
    return tradingDay(Math.floor(Date.now() / 1000), includeNight);
  }

  function mergeBarsByTime(baseBars, incomingBars) {
    const map = new Map();
    for (const b of baseBars || []) map.set(b.time, { ...b });
    for (const b of incomingBars || []) {
      const prev = map.get(b.time);
      if (!prev) {
        map.set(b.time, { ...b });
      } else {
        map.set(b.time, {
          time: b.time,
          open: b.open,
          high: Math.max(prev.high, b.high),
          low: Math.min(prev.low, b.low),
          close: b.close,
          volume: Math.max(prev.volume, b.volume),
        });
      }
    }
    return [...map.values()].toSorted((a, b) =>
      typeof a.time === 'string' ? a.time.localeCompare(b.time) : a.time - b.time
    );
  }

  // ==================== 波浪定位 (1-5 / 四大 ABC 含奔跑型) 與 Step 1->2->3 引擎 ====================

  function computeAtrSeries(bars, period = 14, tf = '5m') {
    const n = bars.length;
    if (!n) return [];
    const expectedSec = EXPECTED_BAR_SEC[tf];
    const trs = new Array(n);
    for (let i = 0; i < n; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const isGap =
        i > 0 &&
        expectedSec &&
        typeof bars[i].time === 'number' &&
        typeof bars[i - 1].time === 'number' &&
        bars[i].time - bars[i - 1].time > expectedSec * 1.5;
      if (i === 0 || isGap) {
        trs[i] = h - l;
      } else {
        const pc = Number(bars[i - 1].close);
        trs[i] = Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc));
      }
    }
    const atrs = new Array(n);
    let sum = 0;
    for (let i = 0; i < n; i++) {
      let val;
      if (i < period) {
        sum += trs[i];
        val = sum / (i + 1);
      } else {
        val = (atrs[i - 1] * (period - 1) + trs[i]) / period;
      }
      atrs[i] = Math.max(val, Math.max(10, Number(bars[i].close) * 0.0004));
    }
    return atrs;
  }

  function extractSwings(bars, tf, granularity = 'standard') {
    const n = bars.length;
    if (n < 5) return [];
    const multMap = ATR_MULT_BY_GRAN[granularity] || ATR_MULT_BY_GRAN.standard;
    const mult = multMap[tf] || 1.8;
    const atrs = computeAtrSeries(bars, 14, tf);
    const pivots = [];
    let dir = 0;
    let chIdx = 0, ch = Number(bars[0].high);
    let clIdx = 0, cl = Number(bars[0].low);

    for (let i = 1; i < n; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const thresh = mult * atrs[i];

      if (dir === 0) {
        if (h >= ch) { ch = h; chIdx = i; }
        if (l <= cl) { cl = l; clIdx = i; }
        if (h - cl >= thresh && i > clIdx) {
          pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: true, atr: atrs[clIdx], confirmed_at: bars[i].partial ? null : bars[i].time });
          dir = 1; ch = h; chIdx = i;
        } else if (ch - l >= thresh && i > chIdx) {
          pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: true, atr: atrs[chIdx], confirmed_at: bars[i].partial ? null : bars[i].time });
          dir = -1; cl = l; clIdx = i;
        }
      } else if (dir === 1) {
        if (h >= ch) { ch = h; chIdx = i; }
        else if (ch - l >= thresh && i > chIdx) {
          pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: true, atr: atrs[chIdx], confirmed_at: bars[i].partial ? null : bars[i].time });
          dir = -1; cl = l; clIdx = i;
        }
      } else {
        if (l <= cl) { cl = l; clIdx = i; }
        else if (h - cl >= thresh && i > clIdx) {
          pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: true, atr: atrs[clIdx], confirmed_at: bars[i].partial ? null : bars[i].time });
          dir = 1; ch = h; chIdx = i;
        }
      }
    }

    if (pivots.length) {
      const lastIdx = pivots.at(-1).idx;
      const lastAtr = atrs.at(-1);
      const tailFactor = Math.min(0.85, mult * 0.6);
      if (dir === 1 && chIdx > lastIdx) {
        pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: false, atr: atrs[chIdx] });
        let tlIdx = chIdx, tl = ch;
        for (let j = chIdx + 1; j < n; j++) {
          if (bars[j].low < tl) { tl = bars[j].low; tlIdx = j; }
        }
        if (tlIdx > chIdx && ch - tl >= tailFactor * lastAtr) {
          pivots.at(-1).confirmed = true;
          pivots.push({ idx: tlIdx, time: bars[tlIdx].time, value: tl, kind: 'L', confirmed: false, atr: atrs[tlIdx] });
        }
      } else if (dir === -1 && clIdx > lastIdx) {
        pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: false, atr: atrs[clIdx] });
        let thIdx = clIdx, th = cl;
        for (let j = clIdx + 1; j < n; j++) {
          if (bars[j].high > th) { th = bars[j].high; thIdx = j; }
        }
        if (thIdx > clIdx && th - cl >= tailFactor * lastAtr) {
          pivots.at(-1).confirmed = true;
          pivots.push({ idx: thIdx, time: bars[thIdx].time, value: th, kind: 'H', confirmed: false, atr: atrs[thIdx] });
        }
      }
    }
    return pivots;
  }

  function checkImpulse5(pts) {
    if (pts.length !== 6) return { ok: false, dir: '', score: 0 };
    const v = pts.map((p) => p.value);
    if (pts[0].kind === 'L') {
      const w1 = v[1] - v[0], w3 = v[3] - v[2], w5 = v[5] - v[4];
      if (w1 <= 0 || w3 <= 0 || w5 <= 0) return { ok: false, dir: '', score: 0 };
      if (!(v[2] > v[0] && v[3] > v[1] && v[4] > v[2] && v[5] >= v[3] - 0.1 * w3)) return { ok: false, dir: '', score: 0 };
      if (w3 < w1 && w3 < w5) return { ok: false, dir: '', score: 0 };
      if (v[4] < v[1] - 0.08 * w1) return { ok: false, dir: '', score: 0 };
      return { ok: true, dir: 'UP', score: 100 + (v[4] >= v[1] ? 20 : 5) + (w3 >= w1 ? 15 : 5) };
    }
    const w1 = v[0] - v[1], w3 = v[2] - v[3], w5 = v[4] - v[5];
    if (w1 <= 0 || w3 <= 0 || w5 <= 0) return { ok: false, dir: '', score: 0 };
    if (!(v[2] < v[0] && v[3] < v[1] && v[4] < v[2] && v[5] <= v[3] + 0.1 * w3)) return { ok: false, dir: '', score: 0 };
    if (w3 < w1 && w3 < w5) return { ok: false, dir: '', score: 0 };
    if (v[4] > v[1] + 0.08 * w1) return { ok: false, dir: '', score: 0 };
    return { ok: true, dir: 'DOWN', score: 100 + (v[4] <= v[1] ? 20 : 5) + (w3 >= w1 ? 15 : 5) };
  }

  function matchAbc5Pivots(sub5) {
    if (sub5.length !== 5) return null;
    const [pPrev, p0, pa, pb, pc] = sub5;
    const vp = pPrev.value, v0 = p0.value, va = pa.value, vb = pb.value, vc = pc.value;

    if (pPrev.kind === 'L' && p0.kind === 'H') {
      const priorRise = v0 - vp, lenA = v0 - va, lenB = vb - va, lenC = vb - vc;
      if (priorRise <= 0 || lenA <= 0 || lenB <= 0 || lenC <= 0) return null;
      if (va <= vp || vc <= vp || priorRise < 1.1 * lenA) return null;
      const bA = lenB / lenA, cA = lenC / lenA, cB = lenC / lenB;

      if (bA >= 1.005 && bA <= 1.95 && vc > va && cB >= 0.30 && vc <= v0 + 0.25 * lenA) {
        return {
          abc_type: 'RUNNING',
          score: 96,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)過高', [pc.idx]: pc.confirmed_at == null ? '(C)候選' : '(C)奔跑' },
          label_styles: { [pa.idx]: 'running', [pb.idx]: 'running', [pc.idx]: 'running' },
          wave_dir: 'UP',
          wave_name: '疑似多方奔跑型 ABC・C 浪下跌',
          setup_zone: 'WAVEC_RUNNING_END',
          target_dir: 'LONG',
          anchor_pivot: pc,
          invalidation_price: va,
        };
      }
      if (bA >= 1.005 && bA <= 1.75 && vc <= va && cA >= 0.85 && cA <= 2.25) {
        return {
          abc_type: 'EXPANDED',
          score: 91,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)穿頭', [pc.idx]: '(C)擴張' },
          label_styles: {},
          wave_dir: 'UP',
          wave_name: '擴張型ABC (C)浪尾(破底擬翻多)',
          setup_zone: 'WAVEC_END',
          target_dir: 'LONG',
          anchor_pivot: pc,
          invalidation_price: vc,
        };
      }
      if (bA >= 0.85 && bA < 1.005 && cA >= 0.70 && cA <= 1.35) {
        return {
          abc_type: 'FLAT',
          score: 89.5,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)', [pc.idx]: '(C)平台' },
          label_styles: {},
          wave_dir: 'UP',
          wave_name: '平台型ABC (C)浪尾(支撐擬多)',
          setup_zone: 'WAVEC_END',
          target_dir: 'LONG',
          anchor_pivot: pc,
          invalidation_price: Math.min(va, vc),
        };
      }
      if (bA >= 0.25 && bA < 0.85 && vc <= va + 0.05 * lenA && cA >= 0.60 && cA <= 2.10) {
        return {
          abc_type: 'ZIGZAG',
          score: 89,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)', [pc.idx]: '(C)' },
          label_styles: {},
          wave_dir: 'UP',
          wave_name: '鋸齒型ABC (C)浪尾(修正滿足擬多)',
          setup_zone: 'WAVEC_END',
          target_dir: 'LONG',
          anchor_pivot: pc,
          invalidation_price: vc,
        };
      }
    }

    if (pPrev.kind === 'H' && p0.kind === 'L') {
      const priorDrop = vp - v0, lenA = va - v0, lenB = va - vb, lenC = vc - vb;
      if (priorDrop <= 0 || lenA <= 0 || lenB <= 0 || lenC <= 0) return null;
      if (va >= vp || vc >= vp || priorDrop < 1.1 * lenA) return null;
      const bA = lenB / lenA, cA = lenC / lenA, cB = lenC / lenB;

      if (bA >= 1.005 && bA <= 1.95 && vc < va && cB >= 0.30 && vc >= v0 - 0.25 * lenA) {
        return {
          abc_type: 'RUNNING',
          score: 96,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)破低', [pc.idx]: pc.confirmed_at == null ? '(C)候選' : '(C)奔跑' },
          label_styles: { [pa.idx]: 'running', [pb.idx]: 'running', [pc.idx]: 'running' },
          wave_dir: 'DOWN',
          wave_name: '疑似空方奔跑型 ABC・C 浪上漲',
          setup_zone: 'WAVEC_RUNNING_END',
          target_dir: 'SHORT',
          anchor_pivot: pc,
          invalidation_price: va,
        };
      }
      if (bA >= 1.005 && bA <= 1.75 && vc >= va && cA >= 0.85 && cA <= 2.25) {
        return {
          abc_type: 'EXPANDED',
          score: 91,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)破底', [pc.idx]: '(C)擴張' },
          label_styles: {},
          wave_dir: 'DOWN',
          wave_name: '擴張型ABC (C)浪尾(穿頭擬翻空)',
          setup_zone: 'WAVEC_END',
          target_dir: 'SHORT',
          anchor_pivot: pc,
          invalidation_price: vc,
        };
      }
      if (bA >= 0.85 && bA < 1.005 && cA >= 0.70 && cA <= 1.35) {
        return {
          abc_type: 'FLAT',
          score: 89.5,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)', [pc.idx]: '(C)平台' },
          label_styles: {},
          wave_dir: 'DOWN',
          wave_name: '平台型ABC (C)浪尾(遇壓擬空)',
          setup_zone: 'WAVEC_END',
          target_dir: 'SHORT',
          anchor_pivot: pc,
          invalidation_price: Math.max(va, vc),
        };
      }
      if (bA >= 0.25 && bA < 0.85 && vc >= va - 0.05 * lenA && cA >= 0.60 && cA <= 2.10) {
        return {
          abc_type: 'ZIGZAG',
          score: 89,
          labels: { [pa.idx]: '(A)', [pb.idx]: '(B)', [pc.idx]: '(C)' },
          label_styles: {},
          wave_dir: 'DOWN',
          wave_name: '鋸齒型ABC (C)浪尾(反彈滿足擬空)',
          setup_zone: 'WAVEC_END',
          target_dir: 'SHORT',
          anchor_pivot: pc,
          invalidation_price: vc,
        };
      }
    }
    return null;
  }

  function classifyWaveStructure(pivots, livePrice) {
    const empty = {
      labels: {},
      label_styles: {},
      abc_type: null,
      wave_dir: 'NEUTRAL',
      wave_name: '盤整結構建立中',
      setup_zone: null,
      target_dir: null,
      anchor_pivot: null,
      invalidation_price: null,
    };
    const m = pivots.length;
    if (m < 3) return empty;

    let best = null;
    let bestScore = -1;

    for (const post of [3, 2, 1, 0]) {
      const need = 6 + post;
      if (m < need) continue;
      const sub = pivots.slice(m - need);
      const imp = checkImpulse5(sub.slice(0, 6));
      if (!imp.ok) continue;

      const p5 = sub[5].value;
      const labels = {
        [sub[1].idx]: '(1)',
        [sub[2].idx]: '(2)',
        [sub[3].idx]: '(3)',
        [sub[4].idx]: '(4)',
        [sub[5].idx]: '(5)',
      };

      if (post === 0 && imp.score > bestScore) {
        bestScore = imp.score;
        best = { ...empty, labels, wave_dir: imp.dir, wave_name: `${imp.dir === 'UP' ? '多方' : '空方'} (5)浪末段`, anchor_pivot: sub[5] };
      } else if (post === 1 && imp.score + 10 > bestScore) {
        labels[sub[6].idx] = '(A)';
        bestScore = imp.score + 10;
        best = {
          ...empty,
          labels,
          wave_dir: imp.dir === 'UP' ? 'DOWN' : 'UP',
          wave_name: `${imp.dir === 'UP' ? '拉回修正' : '反彈修正'} (A)浪推進中`,
          anchor_pivot: sub[6],
        };
      } else if (post === 2) {
        const pa = sub[6].value, pb = sub[7].value, lenA = Math.abs(p5 - pa);
        if (lenA <= 0) continue;
        const bA = Math.abs(pb - pa) / lenA;
        if (bA > 1.85) continue;
        const bOvershoot = imp.dir === 'UP' ? pb > p5 : pb < p5;
        labels[sub[6].idx] = '(A)';
        labels[sub[7].idx] = bOvershoot ? (imp.dir === 'UP' ? '(B)過高' : '(B)破低') : '(B)';
        const inZone = bA >= 0.28 && bA <= 1.02 && (imp.dir === 'UP' ? livePrice <= p5 : livePrice >= p5);
        const tDir = imp.dir === 'UP' ? 'SHORT' : 'LONG';
        const wName = bOvershoot
          ? `強勢${imp.dir === 'UP' ? '過高' : '破低'} (B)浪(留意奔跑型C浪)`
          : inZone
          ? `${imp.dir === 'UP' ? '拉回' : '反彈'} (B)浪尾(擬接C浪)`
          : '(B)浪整理中';
        if (imp.score + 20 > bestScore) {
          bestScore = imp.score + 20;
          best = {
            ...empty,
            labels,
            wave_dir: imp.dir === 'UP' ? 'DOWN' : 'UP',
            wave_name: wName,
            setup_zone: inZone ? 'WAVEB_END' : null,
            target_dir: inZone ? tDir : null,
            anchor_pivot: sub[7],
          };
        }
      } else if (post === 3) {
        const abc = matchAbc5Pivots(sub.slice(4, 9));
        if (abc && imp.score + 30 > bestScore) {
          bestScore = imp.score + 30;
          best = { ...empty, ...abc, labels: { ...labels, ...abc.labels } };
        }
      }
    }

    if (m >= 5) {
      const abc5 = matchAbc5Pivots(pivots.slice(m - 5));
      if (abc5 && abc5.score > bestScore) {
        bestScore = abc5.score;
        best = { ...empty, ...abc5 };
      }
    }

    if (m >= 5 && 92 > bestScore) {
      const s = pivots.slice(m - 5);
      const v = s.map((p) => p.value);
      if (s[0].kind === 'L' && v[1] > v[0] && v[2] > v[0] && v[3] > v[1] && v[4] > v[2] && v[4] >= v[1] - 0.08 * (v[1] - v[0])) {
        bestScore = 92;
        best = {
          ...empty,
          labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)', [s[4].idx]: '(4)' },
          wave_dir: 'UP',
          wave_name: '多方 (4)浪整理中',
          anchor_pivot: s[4],
        };
      } else if (s[0].kind === 'H' && v[1] < v[0] && v[2] < v[0] && v[3] < v[1] && v[4] < v[2] && v[4] <= v[1] + 0.08 * (v[0] - v[1])) {
        bestScore = 92;
        best = {
          ...empty,
          labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)', [s[4].idx]: '(4)' },
          wave_dir: 'DOWN',
          wave_name: '空方 (4)浪整理中',
          anchor_pivot: s[4],
        };
      }
    }

    if (m >= 4) {
      const sub4 = pivots.slice(m - 4);
      const [vp, v0, v1, v2] = sub4.map((p) => p.value);

      if (sub4[0].kind === 'H' && v0 < vp && v1 > v0) {
        const priorDrop = vp - v0, lenA = v1 - v0;
        if (priorDrop >= 1.45 * lenA) {
          const bA = lenA > 0 ? Math.abs(v1 - v2) / lenA : 0;
          if (v0 <= v2 && v2 < v1 && bA >= 0.25 && bA <= 1.0 && livePrice >= v0 && 90.5 > bestScore) {
            bestScore = 90.5;
            best = {
              ...empty,
              abc_type: 'AB_DEVELOPING',
              labels: { [sub4[2].idx]: '(A)', [sub4[3].idx]: '(B)' },
              wave_dir: 'UP',
              wave_name: '反彈ABC (B)浪尾(擬接C浪)',
              setup_zone: 'WAVEB_END',
              target_dir: 'LONG',
              anchor_pivot: sub4[3],
            };
          } else if (v2 < v0 && bA > 1.0 && bA <= 1.75 && 88.5 > bestScore) {
            bestScore = 88.5;
            best = {
              ...empty,
              abc_type: 'RUNNING_B',
              labels: { [sub4[2].idx]: '(A)', [sub4[3].idx]: '(B)破低' },
              label_styles: { [sub4[2].idx]: 'running', [sub4[3].idx]: 'running' },
              wave_dir: 'DOWN',
              wave_name: '空方強勢 (B)浪破低(留意奔跑型C浪反彈)',
              anchor_pivot: sub4[3],
            };
          }
        }
      } else if (sub4[0].kind === 'L' && v0 > vp && v1 < v0) {
        const priorRise = v0 - vp, lenA = v0 - v1;
        if (priorRise >= 1.45 * lenA) {
          const bA = lenA > 0 ? Math.abs(v2 - v1) / lenA : 0;
          if (v1 < v2 && v2 <= v0 && bA >= 0.25 && bA <= 1.0 && livePrice <= v0 && 90.5 > bestScore) {
            bestScore = 90.5;
            best = {
              ...empty,
              abc_type: 'AB_DEVELOPING',
              labels: { [sub4[2].idx]: '(A)', [sub4[3].idx]: '(B)' },
              wave_dir: 'DOWN',
              wave_name: '拉回ABC (B)浪尾(擬接C浪)',
              setup_zone: 'WAVEB_END',
              target_dir: 'SHORT',
              anchor_pivot: sub4[3],
            };
          } else if (v2 > v0 && bA > 1.0 && bA <= 1.75 && 88.5 > bestScore) {
            bestScore = 88.5;
            best = {
              ...empty,
              abc_type: 'RUNNING_B',
              labels: { [sub4[2].idx]: '(A)', [sub4[3].idx]: '(B)過高' },
              label_styles: { [sub4[2].idx]: 'running', [sub4[3].idx]: 'running' },
              wave_dir: 'UP',
              wave_name: '多方強勢 (B)浪過高(留意奔跑型C浪回測)',
              anchor_pivot: sub4[3],
            };
          }
        }
      }

      if (86 > bestScore) {
        if (sub4[0].kind === 'L' && v0 > vp && v1 > vp && v2 > v0) {
          bestScore = 86;
          best = {
            ...empty,
            labels: { [sub4[1].idx]: '(1)', [sub4[2].idx]: '(2)', [sub4[3].idx]: '(3)' },
            wave_dir: 'UP',
            wave_name: '多方 (3)浪主升推進中',
            anchor_pivot: sub4[3],
          };
        } else if (sub4[0].kind === 'H' && v0 < vp && v1 < vp && v2 < v0) {
          bestScore = 86;
          best = {
            ...empty,
            labels: { [sub4[1].idx]: '(1)', [sub4[2].idx]: '(2)', [sub4[3].idx]: '(3)' },
            wave_dir: 'DOWN',
            wave_name: '空方 (3)浪主跌推進中',
            anchor_pivot: sub4[3],
          };
        }
      }
    }

    if (!best || !best.setup_zone) {
      const s = pivots.slice(m - 3);
      const v = s.map((p) => p.value);
      if (s[0].kind === 'L' && v[1] > v[0] && v[0] < v[2] && v[2] < v[1]) {
        const w1 = v[1] - v[0], ret = (v[1] - v[2]) / w1;
        if (ret >= 0.28 && ret <= 0.88 && livePrice > v[0] && livePrice < v[1] + 0.1 * w1 && bestScore < 90) {
          best = {
            ...empty,
            labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)' },
            wave_dir: 'UP',
            wave_name: '多方 (2)浪尾(擬接3浪)',
            setup_zone: 'WAVE2_END',
            target_dir: 'LONG',
            anchor_pivot: s[2],
          };
        }
      } else if (s[0].kind === 'H' && v[1] < v[0] && v[1] < v[2] && v[2] < v[0]) {
        const w1 = v[0] - v[1], ret = (v[2] - v[1]) / w1;
        if (ret >= 0.28 && ret <= 0.88 && livePrice < v[0] && livePrice > v[1] - 0.1 * w1 && bestScore < 90) {
          best = {
            ...empty,
            labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)' },
            wave_dir: 'DOWN',
            wave_name: '空方 (2)浪尾(擬接3浪)',
            setup_zone: 'WAVE2_END',
            target_dir: 'SHORT',
            anchor_pivot: s[2],
          };
        }
      }
    }

    if (!best) {
      const up = pivots.at(-1).value > pivots.at(-2).value;
      return { ...empty, wave_dir: up ? 'UP' : 'DOWN', wave_name: up ? '多方波段推進中' : '空方波段推進中' };
    }
    return best;
  }

  function formatLabelForGranularity(lbl, granularity) {
    if (granularity !== 'fine') return lbl;
    const map = [
      ['(1)', '小1'], ['(2)', '小2'], ['(3)', '小3'], ['(4)', '小4'], ['(5)', '小5'],
      ['(A)', '小A'], ['(B)', '小B'], ['(C)', '小C'],
    ];
    for (const [src, dst] of map) {
      if (lbl.startsWith(src)) return dst + lbl.slice(src.length);
    }
    return lbl;
  }

  function augmentHistoricalLabels(recentPivots, activeLabels, activeStyles, maxExtraSets = 1) {
    const labels = { ...activeLabels };
    const styles = { ...activeStyles };
    const keys = Object.keys(labels).map(Number);
    const minActiveIdx = keys.length ? Math.min(...keys) : 1e9;
    const candidates = [];
    const m = recentPivots.length;

    for (let endPos = 5; endPos < m; endPos++) {
      const win6 = recentPivots.slice(endPos - 5, endPos + 1);
      if (win6[5].idx >= minActiveIdx) continue;
      const imp = checkImpulse5(win6);
      if (imp.ok) {
        const lbls = {};
        for (let i = 1; i <= 5; i++) lbls[win6[i].idx] = `(${i})`;
        candidates.push({
          score: imp.score + endPos * 0.01,
          startPos: endPos - 4,
          endPos,
          labels: lbls,
          styles: {},
        });
      }
    }

    for (let endPos = 4; endPos < m; endPos++) {
      const win5 = recentPivots.slice(endPos - 4, endPos + 1);
      if (win5[4].idx >= minActiveIdx) continue;
      const matched = matchAbc5Pivots(win5);
      if (matched) {
        candidates.push({
          score: matched.score + endPos * 0.01,
          startPos: endPos - 2,
          endPos,
          labels: matched.labels,
          styles: matched.label_styles || {},
        });
      }
    }

    candidates.sort((a, b) => b.score - a.score);
    const used = new Set();
    let added = 0;
    for (const cand of candidates) {
      if (added >= maxExtraSets) break;
      let conflict = false;
      for (let pos = cand.startPos; pos <= cand.endPos; pos++) {
        if (used.has(pos) || recentPivots[pos].idx in labels) {
          conflict = true;
          break;
        }
      }
      if (conflict) continue;
      Object.assign(labels, cand.labels);
      Object.assign(styles, cand.styles);
      for (let pos = cand.startPos; pos <= cand.endPos; pos++) used.add(pos);
      added++;
    }
    return { labels, styles };
  }

  function detectSubwaveExhaustion(pivsStd, pivsFine) {
    if (pivsStd.length < 2 || pivsFine.length < 3) return null;
    const motherStart = pivsStd.at(-2);
    const motherEnd = pivsStd.at(-1);
    const legDir = motherEnd.value > motherStart.value ? 'UP' : 'DOWN';

    let subPivs = pivsFine.filter((p) => p.idx >= motherStart.idx);
    if (!subPivs.length) return null;
    if (subPivs[0].idx > motherStart.idx && subPivs[0].kind !== motherStart.kind) {
      subPivs = [motherStart, ...subPivs];
    }

    if (subPivs.length >= 6) {
      const starts = [subPivs.length - 6, 0];
      for (const si of starts) {
        if (si < 0) continue;
        const win6 = subPivs.slice(si, si + 6);
        const imp = checkImpulse5(win6);
        if (imp.ok && imp.dir === legDir) {
          return { count: 5, exhausted: true, label: '⚠ 內含5小波(5-5末・防反轉)' };
        }
      }
    }

    const m = subPivs.length;
    const v = subPivs.map((p) => p.value);
    if (m === 5) {
      const upOk = legDir === 'UP' && subPivs[0].kind === 'L' && v[1] > v[0] && v[2] > v[0] && v[3] > v[1] && v[4] > v[2];
      const dnOk = legDir === 'DOWN' && subPivs[0].kind === 'H' && v[1] < v[0] && v[2] < v[0] && v[3] < v[1] && v[4] < v[2];
      if (upOk || dnOk) return { count: 4, exhausted: false, label: '子浪: 小4整理(待第5小波)' };
    }
    if (m === 4) {
      const upOk = legDir === 'UP' && subPivs[0].kind === 'L' && v[1] > v[0] && v[2] > v[0] && v[3] > v[1];
      const dnOk = legDir === 'DOWN' && subPivs[0].kind === 'H' && v[1] < v[0] && v[2] < v[0] && v[3] < v[1];
      if (upOk || dnOk) return { count: 3, exhausted: false, label: '子浪: 小3主段推進' };
    }
    if (m === 3) {
      const upOk = legDir === 'UP' && subPivs[0].kind === 'L' && v[1] > v[0] && v[0] < v[2] && v[2] < v[1];
      const dnOk = legDir === 'DOWN' && subPivs[0].kind === 'H' && v[1] < v[0] && v[1] < v[2] && v[2] < v[0];
      if (upOk || dnOk) return { count: 2, exhausted: false, label: '子浪: 小1-2啟動' };
    }
    return null;
  }

  function find5mSmall123(bars5m, pivs5m, targetDir, anchorTime, livePrice) {
    if (!bars5m.length || pivs5m.length < 2) {
      return { step: 1, trigger: null, stop: null, detail: '等待 5分K 走出小1-2止穩結構' };
    }
    const minT = typeof anchorTime === 'number' ? anchorTime - 4500 : 0;
    let recent = pivs5m.filter((p) => typeof p.time === 'number' && p.time >= minT);
    if (recent.length < 2) recent = pivs5m.slice(-5);
    const atrs = computeAtrSeries(bars5m, 14);
    const curAtr = atrs.at(-1) || 25;

    if (targetDir === 'LONG') {
      const lows = recent.map((p, i) => [i, p]).filter(([, p]) => p.kind === 'L');
      if (!lows.length) return { step: 1, trigger: null, stop: null, detail: '等待 5分K 落底打出第一隻腳' };
      const [p0Pos, p0] = lows.reduce((a, b) => (b[1].value < a[1].value ? b : a));
      if (livePrice <= p0.value) return { step: 1, trigger: null, stop: p0.value, detail: '5分K 持續探底中，等待止跌' };
      const after = recent.slice(p0Pos + 1);
      const p1 = after.find((p) => p.kind === 'H');
      if (!p1) return { step: 1, trigger: null, stop: p0.value, detail: `5分K 初步止跌(守 ${Math.round(p0.value)})，等待小1浪高點` };
      const p2 = after.slice(after.indexOf(p1) + 1).find((p) => p.kind === 'L');
      let hasPullback = Boolean(p2 && p2.value > p0.value);
      if (!hasPullback && p1.idx < bars5m.length - 1) {
        const postLow = Math.min(...bars5m.slice(p1.idx + 1).map((b) => b.low));
        if (postLow > p0.value && postLow <= p1.value - 0.6 * curAtr) hasPullback = true;
      }
      if (!hasPullback) {
        return { step: 1, trigger: null, stop: p0.value, detail: `5分K 小1浪上攻中，等待小2浪回測不破 ${Math.round(p0.value)}` };
      }
      if (livePrice >= p1.value) {
        return { step: 3, trigger: p1.value, stop: p0.value, detail: `突破 5分K 小1浪高 ${Math.round(p1.value)}，多單進場觸發！` };
      }
      return { step: 2, trigger: p1.value, stop: p0.value, detail: `5分K 小1-2完成，突破 ${Math.round(p1.value)} 觸發做多` };
    }

    const highs = recent.map((p, i) => [i, p]).filter(([, p]) => p.kind === 'H');
    if (!highs.length) return { step: 1, trigger: null, stop: null, detail: '等待 5分K 見頂打出第一高點' };
    const [p0Pos, p0] = highs.reduce((a, b) => (b[1].value > a[1].value ? b : a));
    if (livePrice >= p0.value) return { step: 1, trigger: null, stop: p0.value, detail: '5分K 持續創高中，等待止漲' };
    const after = recent.slice(p0Pos + 1);
    const p1 = after.find((p) => p.kind === 'L');
    if (!p1) return { step: 1, trigger: null, stop: p0.value, detail: `5分K 初步遇壓(守 ${Math.round(p0.value)})，等待小1浪低點` };
    const p2 = after.slice(after.indexOf(p1) + 1).find((p) => p.kind === 'H');
    let hasBounce = Boolean(p2 && p2.value < p0.value);
    if (!hasBounce && p1.idx < bars5m.length - 1) {
      const postHigh = Math.max(...bars5m.slice(p1.idx + 1).map((b) => b.high));
      if (postHigh < p0.value && postHigh >= p1.value + 0.6 * curAtr) hasBounce = true;
    }
    if (!hasBounce) {
      return { step: 1, trigger: null, stop: p0.value, detail: `5分K 小1浪回落中，等待小2浪反彈不過 ${Math.round(p0.value)}` };
    }
    if (livePrice <= p1.value) {
      return { step: 3, trigger: p1.value, stop: p0.value, detail: `跌破 5分K 小1浪低 ${Math.round(p1.value)}，空單進場觸發！` };
    }
    return { step: 2, trigger: p1.value, stop: p0.value, detail: `5分K 小1-2完成，跌破 ${Math.round(p1.value)} 觸發做空` };
  }

  function turnState(p) {
    return !p.confirmed ? 'developing' : p.confirmed_at == null ? 'tentative' : 'confirmed';
  }

  function buildOverlays(pivots, info, granularity = 'standard') {
    if (!pivots.length) return { confirmed_line: [], developing_line: [], markers: [], turns: [] };
    const maxPivots = granularity === 'fine' ? 32 : 16;
    const maxExtraSets = granularity === 'fine' ? 3 : 1;
    const recent = pivots.slice(-maxPivots);
    const confirmed_line = recent.filter((p) => p.confirmed).map((p) => ({ time: p.time, value: p.value }));
    const developing_line =
      recent.length >= 2 && !recent.at(-1).confirmed
        ? [
            { time: recent.at(-2).time, value: recent.at(-2).value },
            { time: recent.at(-1).time, value: recent.at(-1).value },
          ]
        : [];
    const { labels, styles } = augmentHistoricalLabels(
      recent,
      info.labels || {},
      info.label_styles || {},
      maxExtraSets
    );
    const markers = [];
    for (const p of recent) {
      const rawLbl = labels[p.idx];
      if (!rawLbl) continue;
      const lbl = formatLabelForGranularity(rawLbl, granularity);
      const st = styles[p.idx] || '';
      let color = granularity === 'fine' ? '#38bdf8' : '#c084fc';
      if (st === 'running' || lbl.includes('奔跑')) color = '#22d3ee';
      else if (rawLbl.startsWith('(A)') || rawLbl.startsWith('(B)') || rawLbl.startsWith('(C)')) color = '#f59e0b';
      markers.push({
        time: p.time,
        position: p.kind === 'H' ? 'aboveBar' : 'belowBar',
        color,
        shape: 'circle',
        text: lbl,
      });
    }
    // confirmed 保留原折線定義。末端較寬鬆的反向門檻及未收棒都只能暫時確認。
    const turns = recent.map(p => ({
      time: p.time, value: p.value, kind: p.kind, confirmed_at: p.confirmed_at ?? null,
      state: turnState(p),
    }));
    return { confirmed_line, developing_line, markers, turns };
  }

  // 與圖表一樣，包含最新日棒。均線方向不參與進場判斷。
  function dailyBias(bars) {
    if (bars.length < 20) return '日K資料不足';
    const closes = bars.slice(-20).map(b => Number(b.close));
    const mean = arr => arr.reduce((sum, v) => sum + v, 0) / arr.length;
    const ma5 = mean(closes.slice(-5)), ma20 = mean(closes);
    if (closes.at(-1) > ma5 && ma5 > ma20) return '日K偏多';
    if (closes.at(-1) < ma5 && ma5 < ma20) return '日K偏空';
    return '日K整理';
  }

  // 標準 60 分 K 的轉折須唯一對齊同交易日的同一極值，不合併小波。
  function abcSegments(daily, hourly) {
    const indices = daily.slice(-4).map(d => {
      const hits = [];
      hourly.forEach((p, i) => {
        if (p.kind === d.kind && p.value === d.value && tradingDay(p.time) === d.time) hits.push(i);
      });
      return hits.length === 1 ? hits[0] : null;
    });
    const segments = indices.slice(1).map((b, i) => {
      const a = indices[i];
      if (a == null || b == null || a >= b) return null;
      const lo = Math.min(hourly[a].value, hourly[b].value);
      const hi = Math.max(hourly[a].value, hourly[b].value);
      return hourly.slice(a, b + 1).every(p => p.value >= lo && p.value <= hi) ? b - a : null;
    });
    const c_impulse = segments[2] === 5 && checkImpulse5(hourly.slice(indices[2], indices[3] + 1)).ok;
    return { segments, c_impulse };
  }

  function dailyWave(info) {
    const name = { EXPANDED: '擴張型', ZIGZAG: '鋸齒型', FLAT: '平台型' }[info.abc_type];
    if (!name) return info;
    const c = info.anchor_pivot;
    const move = c.kind === 'L' ? '下跌' : '上漲';
    return { ...info, wave_name: `疑似${name} ABC・C 浪${move}`,
      labels: { ...info.labels, [c.idx]: '(C)候選' } };
  }

  function dailyCStatus(daily, hourly, info) {
    const zones = ['WAVEC_RUNNING_END', 'WAVEC_END'];
    const current = zones.includes(info.setup_zone);
    if (!current) {
      if (daily.length < 6) return null;
      daily = daily.slice(0, -1);
      info = classifyWaveStructure(daily, daily.at(-1).value);
      if (!zones.includes(info.setup_zone)) return null;
    }
    const c = daily.at(-1);
    return {
      current,
      state: turnState(c),
      direction: c.kind === 'L' ? 'DOWN' : 'UP',
      invalidation_price: current && info.abc_type === 'RUNNING' ? info.invalidation_price : null,
      ...(current ? abcSegments(daily, hourly) : {}),
    };
  }

  function analyzeAllTimeframes(candlesByTf, livePrice) {
    const b1d = (candlesByTf['1d'] || []).slice();
    if (b1d.length && !('partial' in b1d.at(-1))) {
      b1d[b1d.length - 1] = { ...b1d.at(-1), partial: true };
    }
    const b60m = candlesByTf['60m'] || [];
    const b5m = candlesByTf['5m'] || [];
    const effPrice = livePrice || (b5m.length ? b5m.at(-1).close : 0);

    const pivsStd = {
      '1d': extractSwings(b1d, '1d', 'standard'),
      '60m': extractSwings(b60m, '60m', 'standard'),
      '5m': extractSwings(b5m, '5m', 'standard'),
    };
    const pivsFine = {
      '1d': extractSwings(b1d, '1d', 'fine'),
      '60m': extractSwings(b60m, '60m', 'fine'),
      '5m': extractSwings(b5m, '5m', 'fine'),
    };

    const infoStd = {
      '1d': dailyWave(classifyWaveStructure(pivsStd['1d'], effPrice)),
      '60m': classifyWaveStructure(pivsStd['60m'], effPrice),
      '5m': classifyWaveStructure(pivsStd['5m'], effPrice),
    };
    const infoFine = {
      '1d': dailyWave(classifyWaveStructure(pivsFine['1d'], effPrice)),
      '60m': classifyWaveStructure(pivsFine['60m'], effPrice),
      '5m': classifyWaveStructure(pivsFine['5m'], effPrice),
    };

    const i1d = infoStd['1d'];
    const i60m = infoStd['60m'];
    let step = 0, trigger = null, stop = null;
    let detail = '60分K 未達三大轉折區（2浪尾／B浪尾／C浪尾・奔跑型），觀望等待';
    const dir = i60m.target_dir;

    if (i60m.setup_zone && (dir === 'LONG' || dir === 'SHORT')) {
      const res = find5mSmall123(b5m, pivsStd['5m'], dir, i60m.anchor_pivot ? i60m.anchor_pivot.time : 0, effPrice);
      step = res.step;
      trigger = res.trigger;
      stop = res.stop;
      detail = res.detail;
    }

    const entry_plan = {
      day_bias: dailyBias(b1d),
      day_c: dailyCStatus(pivsStd['1d'], pivsStd['60m'], i1d),
      day_wave: i1d.wave_name,
      h1_wave: i60m.wave_name,
      h1_abc_type: i60m.abc_type,
      setup_zone: i60m.setup_zone,
      step,
      direction: dir,
      trigger_price: trigger,
      stop_price: step >= 2 ? stop : null,
      detail,
    };

    const out = {};
    for (const tf of ['1d', '60m', '5m']) {
      const subNote = detectSubwaveExhaustion(pivsStd[tf], pivsFine[tf]);
      const stdPack = {
        ...buildOverlays(pivsStd[tf], infoStd[tf], 'standard'),
        tf_wave_name: infoStd[tf].wave_name,
        tf_abc_type: infoStd[tf].abc_type,
        subwave_note: subNote,
        entry_plan,
      };
      const finePack = {
        ...buildOverlays(pivsFine[tf], infoFine[tf], 'fine'),
        tf_wave_name: `精細子浪: ${infoFine[tf].wave_name}`,
        tf_abc_type: infoFine[tf].abc_type,
        subwave_note: subNote,
        entry_plan,
      };
      out[tf] = {
        ...stdPack,
        granularities: { standard: stdPack, fine: finePack },
      };
    }
    return out;
  }

  // ==================== 資料同步與每 2.5 秒即時輪詢 ====================

  function refreshDayClosedQuoteFromBars() {
    if (isDaySessionNow()) return;
    const d1 = cloudState.candles.day['1d'];
    if (!d1.length) return;
    const last = d1.at(-1);
    const prev = d1.length >= 2 ? d1.at(-2) : last;
    const diff = Number((last.close - prev.close).toFixed(2));
    const pct = prev.close ? Number(((diff / prev.close) * 100).toFixed(2)) : 0;
    cloudState.quotes.day = {
      symbol: '台指近',
      contract: '近月日盤(雲端)',
      price: last.close,
      change: diff,
      pct,
      open: last.open,
      high: last.high,
      low: last.low,
      ref_price: prev.close,
      volume: last.volume,
      session: '日盤已收盤',
      is_trading: false,
      updated_at: '13:45:00',
    };
  }

  async function loadSeedBaseline() {
    try {
      const resp = await fetch(`./seed_history.json?v=${Math.floor(Date.now() / 60000)}`, {
        cache: 'no-store',
        signal: AbortSignal.timeout(10000),
      });
      if (!resp.ok) return;
      const seed = await resp.json();
      if (seed && seed.modes) {
        const f5 = seed.modes.full['5m'] || [];
        const f60 = seed.modes.full['60m'] || [];
        cloudState.candles.full['5m'] = f5;
        cloudState.candles.full['60m'] = f60;
        cloudState.candles.full['1d'] = seed.modes.full['1d'] || [];
        cloudState.candles.day['5m'] =
          seed.modes.day && seed.modes.day['5m'] && seed.modes.day['5m'].length
            ? seed.modes.day['5m']
            : f5.filter((b) => isDaySessionBar(b.time));
        cloudState.candles.day['60m'] =
          seed.modes.day && seed.modes.day['60m'] && seed.modes.day['60m'].length
            ? seed.modes.day['60m']
            : f60.filter((b) => isDaySessionBar(b.time));
        cloudState.candles.day['1d'] = (seed.modes.day && seed.modes.day['1d']) || [];
      } else if (seed && seed.candles) {
        const f5 = seed.candles['5m'] || [];
        const f60 = seed.candles['60m'] || [];
        cloudState.candles.full['5m'] = f5;
        cloudState.candles.full['60m'] = f60;
        cloudState.candles.full['1d'] = seed.candles['1d'] || [];
        cloudState.candles.day['5m'] = f5.filter((b) => isDaySessionBar(b.time));
        cloudState.candles.day['60m'] = f60.filter((b) => isDaySessionBar(b.time));
      }
      refreshDayClosedQuoteFromBars();
    } catch (_) {}
  }

  async function syncFullDailyFromCnyes() {
    const nowTs = Math.floor(Date.now() / 1000) + 86400 * 5;
    const oldTs = nowTs - 86400 * 730;
    const resp = await fetch(CNYES_1D_URL(nowTs, oldTs), { signal: AbortSignal.timeout(8000) });
    if (!resp.ok) return;
    const json = await resp.json();
    const d = (json && json.data) || {};
    const t = d.t || [];
    const daily = [];
    for (let i = 0; i < t.length; i++) {
      if (d.c[i] == null) continue;
      daily.push({
        time: formatTwDate(t[i]),
        open: Number(d.o[i]),
        high: Number(d.h[i]),
        low: Number(d.l[i]),
        close: Number(d.c[i]),
        volume: Math.round(Number(d.v[i] || 0)),
      });
    }
    if (daily.length) {
      cloudState.candles.full['1d'] = mergeBarsByTime(cloudState.candles.full['1d'], daily);
    }
  }

  async function syncDayOnlyDailyFromFinMind() {
    const startSec = Math.floor(Date.now() / 1000) - 86400 * 730;
    const startDate = formatTwDate(startSec);
    const resp = await fetch(FINMIND_DAY_1D_URL(startDate), { signal: AbortSignal.timeout(10000) });
    if (!resp.ok) return;
    const json = await resp.json();
    const rows = (json && json.data) || [];
    const byDate = new Map();
    for (const r of rows) {
      if (r.trading_session !== 'position') continue;
      const cd = String(r.contract_date || '').trim();
      if (cd.length !== 6 || !/^\d{6}$/.test(cd)) continue;
      const cVal = Number(r.close || 0);
      const oVal = Number(r.open || 0);
      if (cVal <= 0 || oVal <= 0) continue;
      const dStr = String(r.date || '').trim();
      const prev = byDate.get(dStr);
      if (!prev || cd < prev.cd) {
        byDate.set(dStr, {
          cd,
          bar: {
            time: dStr,
            open: oVal,
            high: Number(r.max || cVal),
            low: Number(r.min || cVal),
            close: cVal,
            volume: Math.round(Number(r.volume || 0)),
          },
        });
      }
    }
    const dayBars = [...byDate.values()].map((x) => x.bar).toSorted((a, b) => a.time.localeCompare(b.time));
    if (dayBars.length) {
      cloudState.candles.day['1d'] = mergeBarsByTime(cloudState.candles.day['1d'], dayBars);
      refreshDayClosedQuoteFromBars();
    }
  }

  async function pollLiveCnyes() {
    const resp = await fetch(`${CNYES_5M_URL}&_=${Date.now()}`, { signal: AbortSignal.timeout(7000) });
    if (!resp.ok) return;
    const json = await resp.json();
    const d = (json && json.data) || {};
    const t = d.t || [];
    const q = d.quote || {};

    const incoming5m = [];
    const bucket60m = new Map();
    const dayIncoming5m = [];
    const dayBucket60m = new Map();

    for (let i = t.length - 1; i >= 0; i--) {
      if (d.c[i] == null) continue;
      const startTs = Number(t[i]);
      const end5m = startTs + 300;
      const bar5 = {
        time: end5m,
        open: Number(d.o[i]),
        high: Number(d.h[i]),
        low: Number(d.l[i]),
        close: Number(d.c[i]),
        volume: Math.round(Number(d.v[i] || 0)),
      };
      incoming5m.push(bar5);

      const end60m = calc60mEndTsFrom5mStart(startTs);
      const b60 = bucket60m.get(end60m);
      if (!b60) bucket60m.set(end60m, { ...bar5, time: end60m });
      else {
        b60.high = Math.max(b60.high, bar5.high);
        b60.low = Math.min(b60.low, bar5.low);
        b60.close = bar5.close;
        b60.volume += bar5.volume;
      }

      if (isDaySessionBar(end5m)) {
        dayIncoming5m.push(bar5);
        const db60 = dayBucket60m.get(end60m);
        if (!db60) dayBucket60m.set(end60m, { ...bar5, time: end60m });
        else {
          db60.high = Math.max(db60.high, bar5.high);
          db60.low = Math.min(db60.low, bar5.low);
          db60.close = bar5.close;
          db60.volume += bar5.volume;
        }
      }
    }

    if (incoming5m.length) {
      cloudState.candles.full['5m'] = mergeBarsByTime(cloudState.candles.full['5m'], incoming5m);
      cloudState.candles.full['60m'] = mergeBarsByTime(cloudState.candles.full['60m'], [...bucket60m.values()]);
    }
    if (dayIncoming5m.length) {
      cloudState.candles.day['5m'] = mergeBarsByTime(cloudState.candles.day['5m'], dayIncoming5m);
      cloudState.candles.day['60m'] = mergeBarsByTime(cloudState.candles.day['60m'], [...dayBucket60m.values()]);
    }

    const livePrice = Number(q['6'] || (incoming5m.length ? incoming5m.at(-1).close : 0));
    const refPrice = Number(q['21'] || livePrice);
    const change = Number(q['11'] != null ? q['11'] : (livePrice - refPrice).toFixed(2));
    const pct = Number(q['56'] != null ? q['56'] : refPrice ? ((change / refPrice) * 100).toFixed(2) : 0);
    const sessFull = detectFullSessionLabel(Boolean(q.isTrading));
    const openPrice = incoming5m.length ? incoming5m[0].open : livePrice;

    if (livePrice > 0) {
      for (const tf of ['5m', '60m', '1d']) {
        const arr = cloudState.candles.full[tf];
        if (!arr.length) continue;
        const last = arr.at(-1);
        if (tf === '1d') {
          const td = calcTradingDayStrNow(true);
          if (last.time < td && sessFull.is_trading) {
            arr.push({ time: td, open: livePrice, high: livePrice, low: livePrice, close: livePrice, volume: Number(q['800001'] || 0) });
          } else {
            last.close = livePrice;
            last.high = Math.max(last.high, livePrice);
            last.low = Math.min(last.low, livePrice);
          }
        } else {
          last.close = livePrice;
          last.high = Math.max(last.high, livePrice);
          last.low = Math.min(last.low, livePrice);
        }
      }
    }

    cloudState.quotes.full = {
      symbol: '台指近全',
      contract: '近月全盤(雲端)',
      price: livePrice,
      change,
      pct,
      open: openPrice,
      high: Number(q['12'] || livePrice),
      low: Number(q['13'] || livePrice),
      ref_price: refPrice,
      volume: Math.round(Number(q['800001'] || 0)),
      session: sessFull.session,
      is_trading: sessFull.is_trading,
      updated_at: formatTwClockNow(),
    };

    // 純日盤 (day) 即時處理：僅在 08:45~13:45 日盤時段內即時跳動，夜盤時段維持日盤收盤
    if (isDaySessionNow() && livePrice > 0) {
      const dayOpen = dayIncoming5m.length ? dayIncoming5m[0].open : livePrice;
      const dayHigh = dayIncoming5m.length ? Math.max(livePrice, ...dayIncoming5m.map((b) => b.high)) : livePrice;
      const dayLow = dayIncoming5m.length ? Math.min(livePrice, ...dayIncoming5m.map((b) => b.low)) : livePrice;
      const dayVol = dayIncoming5m.reduce((acc, b) => acc + b.volume, 0);

      for (const tf of ['5m', '60m', '1d']) {
        const arr = cloudState.candles.day[tf];
        if (!arr.length) continue;
        const last = arr.at(-1);
        if (tf === '1d') {
          const tdDay = calcTradingDayStrNow(false);
          if (last.time < tdDay) {
            arr.push({ time: tdDay, open: dayOpen, high: dayHigh, low: dayLow, close: livePrice, volume: dayVol });
          } else {
            last.close = livePrice;
            last.high = Math.max(last.high, dayHigh);
            last.low = Math.min(last.low, dayLow);
            last.volume = Math.max(last.volume, dayVol);
          }
        } else {
          last.close = livePrice;
          last.high = Math.max(last.high, livePrice);
          last.low = Math.min(last.low, livePrice);
        }
      }

      cloudState.quotes.day = {
        symbol: '台指近',
        contract: '近月日盤(雲端)',
        price: livePrice,
        change,
        pct,
        open: dayOpen,
        high: dayHigh,
        low: dayLow,
        ref_price: refPrice,
        volume: dayVol,
        session: '日盤交易中',
        is_trading: true,
        updated_at: formatTwClockNow(),
      };
    } else {
      refreshDayClosedQuoteFromBars();
    }

    cloudState.waveByMode.full = analyzeAllTimeframes(cloudState.candles.full, cloudState.quotes.full.price);
    const dayPrice = cloudState.quotes.day ? cloudState.quotes.day.price : 0;
    cloudState.waveByMode.day = analyzeAllTimeframes(cloudState.candles.day, dayPrice);

    if (cloudState.onTickCallback) {
      const modesPayload = {};
      for (const m of ['full', 'day']) {
        modesPayload[m] = {
          quote: cloudState.quotes[m],
          bars: {
            '5m': cloudState.candles[m]['5m'].at(-1) || null,
            '60m': cloudState.candles[m]['60m'].at(-1) || null,
            '1d': cloudState.candles[m]['1d'].at(-1) || null,
          },
          wave_by_tf: cloudState.waveByMode[m],
        };
      }
      cloudState.onTickCallback({
        type: 'tick',
        modes: modesPayload,
        ...modesPayload.full,
      });
    }
  }

  async function initCloudEngine(onTick) {
    cloudState.onTickCallback = onTick;
    if (!cloudState.initialized) {
      cloudState.initialized = true;
      await loadSeedBaseline();
      await Promise.allSettled([syncFullDailyFromCnyes(), syncDayOnlyDailyFromFinMind(), pollLiveCnyes()]);
      const scheduleNext = () => {
        const interval = cloudState.quotes.full && cloudState.quotes.full.is_trading ? 2500 : 12000;
        cloudState.pollTimer = setTimeout(async () => {
          try {
            await pollLiveCnyes();
          } catch (_) {}
          scheduleNext();
        }, interval);
      };
      scheduleNext();
      setInterval(() => {
        syncFullDailyFromCnyes().catch(() => {});
        syncDayOnlyDailyFromFinMind().catch(() => {});
      }, 180000);
    }
  }

  function getTimeframePayload(tf, mode = 'full') {
    const m = mode === 'day' ? 'day' : 'full';
    return {
      mode: m,
      tf,
      quote: cloudState.quotes[m],
      candles: cloudState.candles[m][tf] || [],
      wave_overlays: cloudState.waveByMode[m] ? cloudState.waveByMode[m][tf] : null,
    };
  }

  window.CloudEngine = {
    // 回放只使用無副作用的運算，不讀取即時行情狀態。
    analysis: Object.freeze({ analyzeAllTimeframes, isDaySessionBar, calc60mEndTsFrom5mStart, tradingDay }),
    init: initCloudEngine,
    getPayload: getTimeframePayload,
    isActive: () => cloudState.initialized,
  };
})();
