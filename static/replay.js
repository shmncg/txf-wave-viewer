// 歷史重算。只接收固定資料版本，不讀取報價、WebSocket 或即時圖表。
(function () {
  'use strict';
  const { analyzeAllTimeframes, isDaySessionBar, calc60mEndTsFrom5mStart, tradingDay } = window.CloudEngine.analysis;
  const stamp = t => new Date((t + 28800) * 1000).toISOString().slice(0, 16);
  const parse = value => Date.parse(value + '+08:00') / 1000;
  const clock = t => stamp(t).slice(11);
  const date = t => stamp(t).slice(0, 10);
  const minute = t => ((t + 28800) % 86400) / 60;
  const version = 'replay-20261212-1';

  // 回傳最後一根已收的 5 分 K。-1 表示早於資料範圍，絕不跳到未來。
  function indexAt(bars, time) {
    let lo = 0, hi = bars.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (bars[mid].time <= time) lo = mid + 1;
      else hi = mid;
    }
    return lo - 1;
  }

  function combine(prev, bar, time, partial) {
    if (!prev || prev.time !== time) return { ...bar, time, partial };
    return {
      time, partial, open: prev.open, high: Math.max(prev.high, bar.high),
      low: Math.min(prev.low, bar.low), close: bar.close, volume: prev.volume + bar.volume,
    };
  }

  function validBar(b) {
    return [b.open, b.high, b.low, b.close, b.volume].every(Number.isFinite)
      && b.low <= Math.min(b.open, b.close) && b.high >= Math.max(b.open, b.close);
  }

  function missingBefore(prev, t, mode) {
    const m = minute(t);
    if (m === 530) return mode === 'full' ? !prev || minute(prev) !== 300 : prev && minute(prev) !== 825;
    if (m === 905) return prev && minute(prev) !== 825;
    return !prev || t - prev !== 300;
  }

  function create(seed, mode, now = Date.now() / 1000) {
    const { full, day } = seed.modes;
    const cut = Math.min(now, Date.parse(seed.generated_at) / 1000);
    const source = mode === 'day' ? (day || {}) : full;
    const five = (source?.['5m']?.length ? source : full)['5m'].filter(b =>
      b.time <= cut && Number.isInteger(b.time) && b.time % 300 === 0 && validBar(b)
      && (isDaySessionBar(b.time) || (mode === 'full' && (minute(b.time) > 900 || minute(b.time) <= 300))));
    if (!five.length) throw new Error('歷史檔沒有可用的已收 5 分 K');
    const dayKey = t => tradingDay(t, mode === 'full');
    const hourKey = t => calc60mEndTsFrom5mStart(t - 300);
    // 僅在 5 分 K 起點之前借用已完成的大週期資料作為暖機歷史。
    const hours = (source['60m'] || full['60m'] || []).filter(b =>
      b.time < hourKey(five[0].time) && (mode === 'full' || isDaySessionBar(b.time)));
    const days = (source['1d'] || []).filter(b => b.time < dayKey(five[0].time));
    const endOfDay = new Map();
    let gap = null;
    // 每個時點只保存當時已累積的部分棒。後續交易不能回寫較早的版本。
    const frames = five.map((bar, i) => {
      const t = bar.time, h = hourKey(t), d = dayKey(t);
      const prev = five[i - 1]?.time;
      if (prev >= t) throw new Error('歷史時間重複或順序錯誤');
      if (days.at(-1)?.time !== d) gap = null;
      if (missingBefore(prev, t, mode)) gap = t;
      const hour = combine(hours.at(-1), bar, h, h > t);
      const daily = combine(days.at(-1), bar, d, minute(t) !== 825);
      if (hours.at(-1)?.time === h) hours.pop();
      if (days.at(-1)?.time === d) days.pop();
      const frame = { hour, daily, nHours: hours.length, nDays: days.length, gap };
      hours.push(hour);
      days.push(daily);
      endOfDay.set(d, i);
      return frame;
    });

    function at(i) {
      const f = frames[i];
      if (!f) throw new RangeError('請選擇資料範圍內的時間');
      const t = five[i].time;
      const candles = {
        '5m': five.slice(0, i + 1),
        '60m': [...hours.slice(0, f.nHours), f.hour],
        '1d': [...days.slice(0, f.nDays), f.daily],
      };
      const { close: price, open, high, low, volume } = f.daily;
      const ref = days[f.nDays - 1]?.close;
      const change = ref ? price - ref : null;
      const quote = {
        contract: '歷史重算', session: '回放中', is_trading: false, price, open, high, low, volume,
        ref_price: ref, change, pct: ref ? change * 100 / ref : null, updated_at: clock(t),
      };
      const warnings = [];
      if (f.gap) warnings.push(stamp(f.gap).slice(5).replace('T', ' ') + ' 前有缺棒，資料不完整');
      if (i < 19 || f.nHours < 19 || f.nDays < 19) warnings.push('歷史較短，部分指標尚未形成');
      return { time: t, candles, quote, warnings, waves: analyzeAllTimeframes(candles, price) };
    }

    return {
      five, at, endOfDay, dayKey, mode, generatedAt: seed.generated_at,
      indexAt: t => indexAt(five, t),
      // 日 K 點選依交易日對應最後可用的 5 分 K。
      dayEnd: i => endOfDay.get(frames[i].daily.time),
    };
  }

  function snapshot(frame, tf, gran) {
    const pack = frame.waves[tf].granularities[gran];
    const labels = new Map(pack.markers.map(m => [m.time, m.text]));
    const turns = pack.turns.map(p => ({ ...p, label: labels.get(p.time) || '' }));
    const { step, direction, trigger_price, stop_price, setup_zone, h1_wave, detail } = pack.entry_plan;
    return {
      time: frame.time, price: frame.quote.price, wave: pack.tf_wave_name, turns,
      plan: { step, direction, trigger_price, stop_price, setup_zone, h1_wave, detail },
      warnings: frame.warnings,
    };
  }

  function changes(a, b) {
    const events = [];
    const same = (p, q) => p.time === q.time && p.kind === q.kind;
    const added = b.turns.filter(q => !a.turns.some(p => same(p, q)));
    for (const p of a.turns) {
      const q = b.turns.find(v => same(p, v));
      if (!q) {
        // 僅把連續兩次計算中相同方向、相同浪名的未定極值配對。
        if (b.turns.length && p.time < b.turns[0].time && p.state === 'confirmed') {
          events.push({ type: '移出範圍', before: p });
          continue;
        }
        const j = added.findIndex(v => p.state !== 'confirmed' && v.kind === p.kind && v.label === p.label);
        if (j !== -1) events.push({ type: '移動', before: p, after: added.splice(j, 1)[0] });
        else events.push({ type: '撤銷', before: p });
      } else {
        if (p.label !== q.label) events.push({ type: !p.label ? '加標' : !q.label ? '撤標' : '改標', before: p, after: q });
        if (p.value !== q.value) events.push({ type: '更新極值', before: p, after: q });
        if (p.state !== q.state) events.push({ type: '確認變化', before: p, after: q });
      }
    }
    for (const after of added) {
      const reappeared = a.turns.length && after.time < a.turns[0].time && after.state === 'confirmed';
      events.push({ type: reappeared ? '移入範圍' : '新增', after });
    }
    if (a.wave !== b.wave) events.push({ type: '浪位', before: a.wave, after: b.wave });
    if (JSON.stringify(a.plan) !== JSON.stringify(b.plan)) {
      const signal = ['step', 'direction', 'setup_zone', 'trigger_price', 'stop_price']
        .some(key => a.plan[key] !== b.plan[key]);
      events.push({ type: signal ? '進場' : '背景', before: a.plan, after: b.plan });
    }
    return events;
  }

  // 只沿著連續紀錄追蹤原本的浪。遇到撤銷或移出範圍就停止，避免把後來同名的浪誤配。
  function traceTurns(start, history) {
    return start.turns.slice(-2).map(before => {
      let after = before;
      for (const { time, events } of history) {
        const event = events.find(e => e.before?.time === after.time && e.before.kind === after.kind);
        if (!event) continue;
        if (!event.after) return { before, until: time, reason: event.type };
        after = event.after;
      }
      return { before, after };
    });
  }

  // 逐根重建比較區間，避免只比兩個端點而遺漏期間短暫出現的訊號。
  async function compare(session, first, last, tf, gran, onProgress = () => true) {
    const start = snapshot(session.at(first), tf, gran);
    let prev = start, yielded = performance.now();
    const history = [], warnings = new Set(start.warnings);
    for (let i = first + 1; i <= last; i++) {
      if (performance.now() - yielded > 40) {
        await new Promise(resolve => setTimeout(resolve, 0));
        if (!onProgress(i - first, last - first)) return null;
        yielded = performance.now();
      }
      const next = snapshot(session.at(i), tf, gran);
      next.warnings.forEach(w => warnings.add(w));
      const events = changes(prev, next);
      if (events.length) history.push({ time: next.time, events });
      prev = next;
    }
    return {
      version, generatedAt: session.generatedAt, mode: session.mode, tf, gran,
      start, end: prev, history, tracked: traceTurns(start, history), warnings: [...warnings],
    };
  }

  window.WaveReplay = { create, compare, snapshot, changes, stamp, parse, clock, date };
})();
