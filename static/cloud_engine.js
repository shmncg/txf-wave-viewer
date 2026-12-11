/**
 * 台指近全 雲端無伺服器引擎 (GitHub Pages / 靜態網址專用)
 * 結合 seed_history.json 多週歷史基底 + 鉅亨網 CORS 公開端點 (ws.api.cnyes.com) 即時全盤分K/日K與秒級報價，
 * 並於瀏覽器端完整執行 ATR(14) 動態波浪定位 (1-5 / A-B-C) 與 Step 1->2->3 進場順序判斷。
 */
(function () {
  const TW_OFFSET_SEC = 8 * 3600;
  const CNYES_5M_URL =
    'https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=5&symbol=TWF:TXF:FUTURES&quote=1';
  const CNYES_1D_URL = (nowTs, oldTs) =>
    `https://ws.api.cnyes.com/ws/api/v1/charting/history?resolution=D&symbol=TWF:TXF:FUTURES&from=${nowTs}&to=${oldTs}`;

  const ATR_MULT = { '1d': 1.5, '60m': 1.8, '5m': 2.0 };

  const cloudState = {
    candles: { '5m': [], '60m': [], '1d': [] },
    quote: null,
    waveByTf: null,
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
      weekday: dt.getUTCDay(), // 0=Sun..6=Sat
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

  function detectSessionLabel(isTradingFlag) {
    const nowSec = Math.floor(Date.now() / 1000);
    const p = twPartsFromEpoch(nowSec);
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
      // 對齊當日 13:45 (台灣時間)
      const utcMs = Date.UTC(p.year, p.month - 1, p.day, 13, 45, 0) - TW_OFFSET_SEC * 1000;
      return Math.floor(utcMs / 1000);
    }
    return (Math.floor(startTs / 3600) + 1) * 3600;
  }

  function calcTradingDayStrNow() {
    let ts = Math.floor(Date.now() / 1000);
    let p = twPartsFromEpoch(ts);
    if (p.hour >= 15) {
      ts += 86400;
      p = twPartsFromEpoch(ts);
    }
    while (p.weekday === 0 || p.weekday === 6) {
      ts += 86400;
      p = twPartsFromEpoch(ts);
    }
    return formatTwDate(ts);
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

  // ==================== 波浪定位與 Step 1->2->3 引擎 (JS 同步移植版) ====================

  function computeAtrSeries(bars, period = 14) {
    const n = bars.length;
    if (!n) return [];
    const trs = new Array(n);
    for (let i = 0; i < n; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      if (i === 0) {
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
      const floor = Math.max(10, Number(bars[i].close) * 0.0004);
      atrs[i] = Math.max(val, floor);
    }
    return atrs;
  }

  function extractSwings(bars, tf) {
    const n = bars.length;
    if (n < 5) return [];
    const mult = ATR_MULT[tf] || 1.8;
    const atrs = computeAtrSeries(bars, 14);
    const pivots = [];
    let dir = 0;
    let chIdx = 0;
    let ch = Number(bars[0].high);
    let clIdx = 0;
    let cl = Number(bars[0].low);

    for (let i = 1; i < n; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const thresh = mult * atrs[i];

      if (dir === 0) {
        if (h >= ch) { ch = h; chIdx = i; }
        if (l <= cl) { cl = l; clIdx = i; }
        if (h - cl >= thresh && i > clIdx) {
          pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: true, atr: atrs[clIdx] });
          dir = 1; ch = h; chIdx = i;
        } else if (ch - l >= thresh && i > chIdx) {
          pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: true, atr: atrs[chIdx] });
          dir = -1; cl = l; clIdx = i;
        }
      } else if (dir === 1) {
        if (h >= ch) {
          ch = h; chIdx = i;
        } else if (ch - l >= thresh && i > chIdx) {
          pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: true, atr: atrs[chIdx] });
          dir = -1; cl = l; clIdx = i;
        }
      } else {
        if (l <= cl) {
          cl = l; clIdx = i;
        } else if (h - cl >= thresh && i > clIdx) {
          pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: true, atr: atrs[clIdx] });
          dir = 1; ch = h; chIdx = i;
        }
      }
    }

    if (pivots.length) {
      const lastIdx = pivots.at(-1).idx;
      const lastAtr = atrs.at(-1);
      if (dir === 1 && chIdx > lastIdx) {
        pivots.push({ idx: chIdx, time: bars[chIdx].time, value: ch, kind: 'H', confirmed: false, atr: atrs[chIdx] });
        let tlIdx = chIdx, tl = ch;
        for (let j = chIdx + 1; j < n; j++) {
          if (bars[j].low < tl) { tl = bars[j].low; tlIdx = j; }
        }
        if (tlIdx > chIdx && ch - tl >= 0.85 * lastAtr) {
          pivots.at(-1).confirmed = true;
          pivots.push({ idx: tlIdx, time: bars[tlIdx].time, value: tl, kind: 'L', confirmed: false, atr: atrs[tlIdx] });
        }
      } else if (dir === -1 && clIdx > lastIdx) {
        pivots.push({ idx: clIdx, time: bars[clIdx].time, value: cl, kind: 'L', confirmed: false, atr: atrs[clIdx] });
        let thIdx = clIdx, th = cl;
        for (let j = clIdx + 1; j < n; j++) {
          if (bars[j].high > th) { th = bars[j].high; thIdx = j; }
        }
        if (thIdx > clIdx && th - cl >= 0.85 * lastAtr) {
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

  function classifyWaveStructure(pivots, livePrice) {
    const empty = {
      labels: {},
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
        best = {
          labels,
          wave_dir: imp.dir,
          wave_name: `${imp.dir === 'UP' ? '多方' : '空方'} (5)浪末段`,
          setup_zone: null,
          target_dir: null,
          anchor_pivot: sub[5],
        };
      } else if (post === 1 && imp.score + 10 > bestScore) {
        labels[sub[6].idx] = '(A)';
        bestScore = imp.score + 10;
        best = {
          labels,
          wave_dir: imp.dir === 'UP' ? 'DOWN' : 'UP',
          wave_name: `${imp.dir === 'UP' ? '空方修正' : '多方反彈'} (A)浪推進中`,
          setup_zone: null,
          target_dir: null,
          anchor_pivot: sub[6],
        };
      } else if (post === 2) {
        const pa = sub[6].value, pb = sub[7].value, lenA = Math.abs(p5 - pa);
        if (lenA <= 0) continue;
        const validB = imp.dir === 'UP' ? pb <= p5 + 0.04 * lenA : pb >= p5 - 0.04 * lenA;
        if (!validB) continue;
        const retB = Math.abs(pb - pa) / lenA;
        labels[sub[6].idx] = '(A)';
        labels[sub[7].idx] = '(B)';
        const inZone = retB >= 0.28 && retB <= 0.98 && (imp.dir === 'UP' ? livePrice <= p5 : livePrice >= p5);
        const tDir = imp.dir === 'UP' ? 'SHORT' : 'LONG';
        if (imp.score + 20 > bestScore) {
          bestScore = imp.score + 20;
          best = {
            labels,
            wave_dir: imp.dir === 'UP' ? 'DOWN' : 'UP',
            wave_name: inZone ? `${tDir === 'SHORT' ? '空方' : '多方'}修正 (B)浪尾` : '(B)浪整理中',
            setup_zone: inZone ? 'WAVEB_END' : null,
            target_dir: inZone ? tDir : null,
            anchor_pivot: sub[7],
          };
        }
      } else if (post === 3) {
        const pa = sub[6].value, pb = sub[7].value, pc = sub[8].value, lenA = Math.abs(p5 - pa);
        if (lenA <= 0) continue;
        const validB = imp.dir === 'UP' ? pb <= p5 + 0.04 * lenA : pb >= p5 - 0.04 * lenA;
        const validC = imp.dir === 'UP' ? pc < pb : pc > pb;
        if (!(validB && validC)) continue;
        const cRatio = Math.abs(pb - pc) / lenA;
        labels[sub[6].idx] = '(A)';
        labels[sub[7].idx] = '(B)';
        labels[sub[8].idx] = '(C)';
        const brokeA = imp.dir === 'UP' ? pc <= pa : pc >= pa;
        const inZone = (brokeA || cRatio >= 0.618) && cRatio <= 2.2;
        const tDir = imp.dir === 'UP' ? 'LONG' : 'SHORT';
        if (imp.score + 25 > bestScore) {
          bestScore = imp.score + 25;
          best = {
            labels,
            wave_dir: imp.dir,
            wave_name: inZone ? `ABC修正 (C)浪尾(擬翻${tDir === 'LONG' ? '多' : '空'})` : 'ABC修正 (C)浪推進中',
            setup_zone: inZone ? 'WAVEC_END' : null,
            target_dir: inZone ? tDir : null,
            anchor_pivot: sub[8],
          };
        }
      }
    }

    if (m >= 5 && 92 > bestScore) {
      const s = pivots.slice(m - 5);
      const v = s.map((p) => p.value);
      if (s[0].kind === 'L' && v[1] > v[0] && v[2] > v[0] && v[3] > v[1] && v[4] > v[2] && v[4] >= v[1] - 0.08 * (v[1] - v[0])) {
        bestScore = 92;
        best = {
          labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)', [s[4].idx]: '(4)' },
          wave_dir: 'UP',
          wave_name: '多方 (4)浪整理中',
          setup_zone: null,
          target_dir: null,
          anchor_pivot: s[4],
        };
      } else if (s[0].kind === 'H' && v[1] < v[0] && v[2] < v[0] && v[3] < v[1] && v[4] < v[2] && v[4] <= v[1] + 0.08 * (v[0] - v[1])) {
        bestScore = 92;
        best = {
          labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)', [s[4].idx]: '(4)' },
          wave_dir: 'DOWN',
          wave_name: '空方 (4)浪整理中',
          setup_zone: null,
          target_dir: null,
          anchor_pivot: s[4],
        };
      }
    }

    if (m >= 4 && 88 > bestScore) {
      const s = pivots.slice(m - 4);
      const v = s.map((p) => p.value);
      const prior = pivots.slice(Math.max(0, m - 9), m - 3).map((p) => p.value);
      if (s[0].kind === 'L' && v[1] > v[0] && v[2] > v[0] && v[3] > v[1]) {
        const r = (v[3] - v[2]) / (v[1] - v[0]);
        const isAbc = prior.length && Math.max(...prior) > v[3] && r >= 0.6 && r <= 1.65 && v[0] <= Math.min(...prior);
        bestScore = isAbc ? 88 : 86;
        best = isAbc
          ? {
              labels: { [s[1].idx]: '(A)', [s[2].idx]: '(B)', [s[3].idx]: '(C)' },
              wave_dir: 'DOWN',
              wave_name: '反彈ABC (C)浪尾(擬翻空)',
              setup_zone: 'WAVEC_END',
              target_dir: 'SHORT',
              anchor_pivot: s[3],
            }
          : {
              labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)' },
              wave_dir: 'UP',
              wave_name: '多方 (3)浪主升推進中',
              setup_zone: null,
              target_dir: null,
              anchor_pivot: s[3],
            };
      } else if (s[0].kind === 'H' && v[1] < v[0] && v[2] < v[0] && v[3] < v[1]) {
        const r = (v[2] - v[3]) / (v[0] - v[1]);
        const isAbc = prior.length && Math.min(...prior) < v[3] && r >= 0.6 && r <= 1.65 && v[0] >= Math.max(...prior);
        bestScore = isAbc ? 88 : 86;
        best = isAbc
          ? {
              labels: { [s[1].idx]: '(A)', [s[2].idx]: '(B)', [s[3].idx]: '(C)' },
              wave_dir: 'UP',
              wave_name: '拉回ABC (C)浪尾(擬翻多)',
              setup_zone: 'WAVEC_END',
              target_dir: 'LONG',
              anchor_pivot: s[3],
            }
          : {
              labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)', [s[3].idx]: '(3)' },
              wave_dir: 'DOWN',
              wave_name: '空方 (3)浪主跌推進中',
              setup_zone: null,
              target_dir: null,
              anchor_pivot: s[3],
            };
      }
    }

    if (!best || !best.setup_zone) {
      const s = pivots.slice(m - 3);
      const v = s.map((p) => p.value);
      if (s[0].kind === 'L' && v[1] > v[0] && v[0] < v[2] && v[2] < v[1]) {
        const w1 = v[1] - v[0];
        const ret = (v[1] - v[2]) / w1;
        if (ret >= 0.28 && ret <= 0.88 && livePrice > v[0] && livePrice < v[1] + 0.1 * w1 && bestScore < 95) {
          best = {
            labels: { [s[1].idx]: '(1)', [s[2].idx]: '(2)' },
            wave_dir: 'UP',
            wave_name: '多方 (2)浪尾(擬接3浪)',
            setup_zone: 'WAVE2_END',
            target_dir: 'LONG',
            anchor_pivot: s[2],
          };
        }
      } else if (s[0].kind === 'H' && v[1] < v[0] && v[1] < v[2] && v[2] < v[0]) {
        const w1 = v[0] - v[1];
        const ret = (v[2] - v[1]) / w1;
        if (ret >= 0.28 && ret <= 0.88 && livePrice < v[0] && livePrice > v[1] - 0.1 * w1 && bestScore < 95) {
          best = {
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

  function buildOverlays(pivots, info) {
    if (!pivots.length) return { confirmed_line: [], developing_line: [], markers: [] };
    const recent = pivots.slice(-15);
    const confirmed_line = recent.filter((p) => p.confirmed).map((p) => ({ time: p.time, value: p.value }));
    const developing_line =
      recent.length >= 2 && !recent.at(-1).confirmed
        ? [
            { time: recent.at(-2).time, value: recent.at(-2).value },
            { time: recent.at(-1).time, value: recent.at(-1).value },
          ]
        : [];
    const markers = [];
    for (const p of recent) {
      const lbl = info.labels[p.idx];
      if (!lbl) continue;
      const isCorr = lbl === '(A)' || lbl === '(B)' || lbl === '(C)';
      markers.push({
        time: p.time,
        position: p.kind === 'H' ? 'aboveBar' : 'belowBar',
        color: isCorr ? '#f59e0b' : '#c084fc',
        shape: 'circle',
        text: lbl,
      });
    }
    return { confirmed_line, developing_line, markers };
  }

  function analyzeAllTimeframes(candlesByTf, livePrice) {
    const b1d = candlesByTf['1d'] || [];
    const b60m = candlesByTf['60m'] || [];
    const b5m = candlesByTf['5m'] || [];
    const effPrice = livePrice || (b5m.length ? b5m.at(-1).close : 0);

    const p1d = extractSwings(b1d, '1d');
    const p60m = extractSwings(b60m, '60m');
    const p5m = extractSwings(b5m, '5m');

    const i1d = classifyWaveStructure(p1d, effPrice);
    const i60m = classifyWaveStructure(p60m, effPrice);
    const i5m = classifyWaveStructure(p5m, effPrice);

    const dayBias = i1d.wave_dir === 'UP' ? '日K偏多' : i1d.wave_dir === 'DOWN' ? '日K偏空' : '日K整理';
    let step = 0, trigger = null, stop = null;
    let detail = '60分K 未達三大轉折區（2浪尾／B浪尾／C浪尾），觀望等待';
    const dir = i60m.target_dir;

    if (i60m.setup_zone && (dir === 'LONG' || dir === 'SHORT')) {
      const res = find5mSmall123(b5m, p5m, dir, i60m.anchor_pivot ? i60m.anchor_pivot.time : 0, effPrice);
      step = res.step;
      trigger = res.trigger;
      stop = res.stop;
      detail = res.detail;
    }

    const entry_plan = {
      day_bias: dayBias,
      day_wave: i1d.wave_name,
      h1_wave: i60m.wave_name,
      setup_zone: i60m.setup_zone,
      step,
      direction: dir,
      trigger_price: trigger,
      stop_price: step >= 2 ? stop : null,
      detail,
    };

    const out = {};
    for (const [tf, pivs, info] of [
      ['1d', p1d, i1d],
      ['60m', p60m, i60m],
      ['5m', p5m, i5m],
    ]) {
      out[tf] = {
        ...buildOverlays(pivs, info),
        tf_wave_name: info.wave_name,
        entry_plan,
      };
    }
    return out;
  }

  // ==================== 資料同步與每 2.5 秒即時輪詢 ====================

  async function loadSeedBaseline() {
    try {
      const resp = await fetch('./seed_history.json', { cache: 'no-cache', signal: AbortSignal.timeout(8000) });
      if (!resp.ok) return;
      const seed = await resp.json();
      if (seed && seed.candles) {
        cloudState.candles['5m'] = seed.candles['5m'] || [];
        cloudState.candles['60m'] = seed.candles['60m'] || [];
        cloudState.candles['1d'] = seed.candles['1d'] || [];
      }
    } catch (_) {
      // 若無 seed 檔則完全依賴線上即時端點
    }
  }

  async function syncDailyFromCnyes() {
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
      cloudState.candles['1d'] = mergeBarsByTime(cloudState.candles['1d'], daily);
    }
  }

  async function pollLiveCnyes() {
    const resp = await fetch(`${CNYES_5M_URL}&_=${Date.now()}`, { signal: AbortSignal.timeout(7000) });
    if (!resp.ok) return;
    const json = await resp.json();
    const d = (json && json.data) || {};
    const t = d.t || [];
    const q = d.quote || {};

    // 1. 解析當日全盤 5分K (cnyes 時間戳為起始時間，+300 秒對齊結束時間) 並即時合成當日 60分K
    const incoming5m = [];
    const bucket60m = new Map();

    // cnyes 回傳陣列為由新到舊，反轉為時間由舊到新處理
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
      if (!b60) {
        bucket60m.set(end60m, { ...bar5, time: end60m });
      } else {
        b60.high = Math.max(b60.high, bar5.high);
        b60.low = Math.min(b60.low, bar5.low);
        b60.close = bar5.close;
        b60.volume += bar5.volume;
      }
    }

    if (incoming5m.length) {
      cloudState.candles['5m'] = mergeBarsByTime(cloudState.candles['5m'], incoming5m);
      cloudState.candles['60m'] = mergeBarsByTime(cloudState.candles['60m'], [...bucket60m.values()]);
    }

    // 2. 套用最新即時報價至頂部報價列與最右側當根 K 棒
    const livePrice = Number(q['6'] || (incoming5m.length ? incoming5m.at(-1).close : 0));
    const refPrice = Number(q['21'] || livePrice);
    const change = Number(q['11'] != null ? q['11'] : (livePrice - refPrice).toFixed(2));
    const pct = Number(q['56'] != null ? q['56'] : refPrice ? ((change / refPrice) * 100).toFixed(2) : 0);
    const sess = detectSessionLabel(Boolean(q.isTrading));
    const openPrice = incoming5m.length ? incoming5m[0].open : livePrice;

    if (livePrice > 0) {
      for (const tf of ['5m', '60m', '1d']) {
        const arr = cloudState.candles[tf];
        if (!arr.length) continue;
        const last = arr.at(-1);
        if (tf === '1d') {
          const td = calcTradingDayStrNow();
          if (last.time < td && sess.is_trading) {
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

    cloudState.quote = {
      symbol: '台指近全',
      contract: '近月連續(雲端)',
      price: livePrice,
      change,
      pct,
      open: openPrice,
      high: Number(q['12'] || livePrice),
      low: Number(q['13'] || livePrice),
      ref_price: refPrice,
      volume: Math.round(Number(q['800001'] || 0)),
      session: sess.session,
      is_trading: sess.is_trading,
      updated_at: formatTwClockNow(),
    };

    cloudState.waveByTf = analyzeAllTimeframes(cloudState.candles, livePrice);

    if (cloudState.onTickCallback) {
      cloudState.onTickCallback({
        quote: cloudState.quote,
        bars: {
          '5m': cloudState.candles['5m'].at(-1) || null,
          '60m': cloudState.candles['60m'].at(-1) || null,
          '1d': cloudState.candles['1d'].at(-1) || null,
        },
        wave_by_tf: cloudState.waveByTf,
      });
    }
  }

  async function initCloudEngine(onTick) {
    cloudState.onTickCallback = onTick;
    if (!cloudState.initialized) {
      cloudState.initialized = true;
      await loadSeedBaseline();
      await Promise.allSettled([syncDailyFromCnyes(), pollLiveCnyes()]);
      const scheduleNext = () => {
        const interval = cloudState.quote && cloudState.quote.is_trading ? 2500 : 12000;
        cloudState.pollTimer = setTimeout(async () => {
          try {
            await pollLiveCnyes();
          } catch (_) {}
          scheduleNext();
        }, interval);
      };
      scheduleNext();
      setInterval(() => {
        syncDailyFromCnyes().catch(() => {});
      }, 180000);
    }
  }

  function getTimeframePayload(tf) {
    return {
      tf,
      quote: cloudState.quote,
      candles: cloudState.candles[tf] || [],
      wave_overlays: cloudState.waveByTf ? cloudState.waveByTf[tf] : null,
    };
  }

  window.CloudEngine = {
    init: initCloudEngine,
    getPayload: getTimeframePayload,
    isActive: () => cloudState.initialized,
  };
})();
