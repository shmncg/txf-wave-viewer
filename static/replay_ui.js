// 回放控制與比較報告。日期輸入固定解讀為台北時間，不依賴瀏覽器所在時區。
window.createReplayUI = function ({ chart, formatChartTime, apiBase, view, refresh }) {
  const R = window.WaveReplay;
  const $ = id => document.getElementById('rp-' + id);
  const toggle = document.getElementById('replay-toggle');
  const bar = document.getElementById('replay-bar');
  const sessions = {};
  const stateName = { developing: '發展中', tentative: '暫時確認', confirmed: '正式確認' };
  const tfName = { '5m': '5 分 K', '60m': '60 分 K', '1d': '日 K' };
  const fullTime = t => R.stamp(t).replace('T', ' ');
  const short = t => typeof t === 'string' ? t.slice(5) : fullTime(t).slice(5);
  const number = n => n.toLocaleString('en-US');
  const session = () => sessions[view().mode];
  let cursor = null, index = -1, frame = null, timer = null;
  let opening = 0, reviewId = 0, report = null, dragging = 0;

  function note(text, warning = false) {
    $('note').textContent = text;
    $('note').dataset.warning = String(warning);
  }

  function setPaused() {
    clearInterval(timer);
    timer = null;
    $('play').textContent = '播放';
  }

  function play() {
    if (timer) return setPaused();
    if ($('next').disabled || !frame) return;
    $('play').textContent = '暫停';
    timer = setInterval(() => move(index + 1), 1000 / Number($('speed').value));
  }

  function updateTurns() {
    if (!frame) return;
    const { tf, gran, showWave } = view();
    const s = R.snapshot(frame, tf, gran);
    const turns = s.turns.slice(-2);
    $('turns').hidden = !showWave;
    $('turns').textContent = turns.map(p =>
      (p.label || (p.kind === 'H' ? '高點' : '低點')) + ' ' +
      (typeof p.time === 'string' || R.date(p.time) !== R.date(frame.time) ? short(p.time) : R.clock(p.time)) +
      ' ' + stateName[p.state]).join('  →  ') || '等待轉折';
    $('turns').title = turns.map(p => turnText(p) + (p.confirmed_at ? '，確認棒 ' + short(p.confirmed_at) : '')).join('\n');
  }

  function setLimits() {
    const s = session();
    $('time').min = R.stamp(s.five[0].time);
    $('time').max = R.stamp(s.five.at(-1).time);
    $('slider').max = s.five.length - 1;
    $('time').title = '可回放 ' + fullTime(s.five[0].time) + ' 至 ' + fullTime(s.five.at(-1).time);
  }

  function prepare() {
    const s = session();
    setLimits();
    const last = s.five.at(-1).time;
    const morning = R.parse(R.date(last) + 'T10:00');
    const start = s.indexAt(Math.min(last, morning));
    $('time').value = R.stamp(s.five[Math.max(0, start)].time);
    note('點圖上的 K 棒或輸入時間開始。' + $('time').title);
  }

  async function open() {
    const id = ++opening;
    bar.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
    toggle.querySelector('span').textContent = '取消';
    $('go').disabled = true;
    note('載入歷史資料…');
    try {
      const response = await fetch(apiBase ? apiBase + '/seed_history.json' : './seed_history.json', {
        cache: 'no-store', signal: AbortSignal.timeout(12000),
      });
      if (!response.ok) throw new Error('讀取歷史檔失敗');
      const seed = await response.json();
      if (id !== opening) return;
      sessions.full = R.create(seed, 'full');
      sessions.day = R.create(seed, 'day');
      prepare();
      $('go').disabled = false;
    } catch (e) {
      if (id === opening) note('無法載入歷史資料，請取消後重試。' + (apiBase ? '請確認本機伺服器已啟動。' : e.message), true);
    }
  }

  function leave() {
    ++opening;
    setPaused();
    cancelAnimationFrame(dragging);
    const reset = frame !== null;
    cursor = frame = null;
    delete sessions.full;
    delete sessions.day;
    bar.hidden = $('transport').hidden = $('position').hidden = $('compare').hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
    toggle.querySelector('span').textContent = '回放';
    $('go').textContent = '開始回放';
    refresh(reset);
  }

  function move(i, requested = null) {
    const b = session()?.five[i];
    if (!b) return setPaused();
    cursor = requested ?? b.time;
    refresh();
  }

  function seek(t) {
    setPaused();
    const s = session();
    if (!s || !Number.isFinite(t)) return;
    const i = s.indexAt(t);
    if (i < 0) return note('超出 5 分 K 歷史範圍。' + $('time').title, true);
    move(i, t);
  }

  // 同一游標套用至另一市場。夜盤轉日盤時停在上一根日盤，切回全盤仍保留原時點。
  function allowMode(mode) {
    if (bar.hidden || !sessions[mode]) return true;
    setPaused();
    if (cursor !== null && sessions[mode].indexAt(cursor) < 0) {
      note('此時點尚無該市場的已收 5 分 K', true);
      return false;
    }
    return true;
  }

  function payload() {
    const { mode, tf } = view();
    const s = session();
    setLimits();
    index = s.indexAt(cursor);
    frame = s.at(index);
    const t = frame.time;
    $('time').value = R.stamp(t);
    $('slider').value = index;
    $('slider').setAttribute('aria-valuetext', fullTime(t));
    $('go').textContent = '跳轉';
    toggle.querySelector('span').textContent = '回即時';
    $('transport').hidden = $('position').hidden = $('compare').hidden = false;
    $('now').textContent = fullTime(t);
    $('prev').disabled = index === 0;
    $('next').disabled = $('play').disabled = index === s.five.length - 1;
    if ($('next').disabled) setPaused();
    $('compare').disabled = s.five.length < 2;
    const messages = frame.warnings.slice();
    if (t !== cursor) messages.push('已取 ' + fullTime(cursor) + ' 前最後一根已收棒');
    if (frame.candles[tf].at(-1).partial) messages.push(tfName[tf] + ' 形成中');
    if ($('next').disabled) messages.push('已到歷史資料末端');
    note(messages.join(' · ') || '歷史重算 · 點 K 棒可回到該時點', Boolean(frame.warnings.length || t !== cursor));
    updateTurns();
    return { mode, tf, candles: frame.candles[tf], quote: frame.quote, wave_overlays: frame.waves[tf] };
  }

  toggle.onclick = () => bar.hidden ? open() : leave();
  $('seek').onsubmit = e => { e.preventDefault(); seek(R.parse($('time').value)); };
  $('time').onfocus = setPaused;
  $('prev').onclick = () => { setPaused(); move(index - 1); };
  $('next').onclick = () => { setPaused(); move(index + 1); };
  $('play').onclick = play;
  $('speed').onchange = () => { if (timer) { setPaused(); play(); } };
  $('slider').oninput = () => {
    setPaused();
    cancelAnimationFrame(dragging);
    dragging = requestAnimationFrame(() => move(Number($('slider').value)));
  };
  chart.subscribeClick(({ time }) => {
    if (bar.hidden || $('go').disabled || !time || $('review').open) return;
    const s = session();
    if (view().tf === '1d') {
      const i = s.endOfDay.get(formatChartTime(time));
      if (i === undefined) return note('該交易日沒有可回放的 5 分 K。' + $('time').title, true);
      // 點到仍在形成的大週期棒時，不能揭露其餘資料。
      seek(Math.min(s.five[i].time, cursor ?? Infinity));
    } else {
      seek(Math.min(Number(time) - 28800, cursor ?? Infinity));
    }
  });
  document.addEventListener('keydown', e => {
    if (!frame || $('review').open || e.altKey || e.ctrlKey || e.metaKey || e.target.matches('input,select,textarea')) return;
    if (e.key === 'ArrowLeft') $('prev').click();
    else if (e.key === 'ArrowRight') $('next').click();
    else if (e.key === ' ' && !e.target.matches('button')) play();
    else return;
    e.preventDefault();
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) setPaused(); });

  function turnText(p) {
    return (p.label || (p.kind === 'H' ? '高點' : '低點')) + ' ' + short(p.time) +
      ' · ' + number(p.value) + ' ' + stateName[p.state];
  }

  function planText(p) {
    const dir = p.direction === 'LONG' ? ' 多' : p.direction === 'SHORT' ? ' 空' : '';
    return (p.step ? 'Step ' + p.step + dir : '觀望') +
      (p.trigger_price ? '　觸發 ' + number(p.trigger_price) : '') +
      (p.stop_price ? '　防守 ' + number(p.stop_price) : '') + '\n60分 K · ' + p.h1_wave + (p.step ? '\n' + p.detail : '');
  }

  function describe({ type, before, after }) {
    if (type === '浪位') return before + ' → ' + after;
    if (type === '進場') return planText(before) + '\n→ ' + planText(after);
    if (type === '背景') return before.h1_wave !== after.h1_wave
      ? '60 分 K 改判 · ' + before.h1_wave + ' → ' + after.h1_wave + '（進場狀態未變）'
      : after.detail;
    let text = type + '　' + [before, after].filter(Boolean).map(turnText).join(' → ');
    if (type === '移動' || type === '更新極值') {
      const diff = after.value - before.value;
      text += '（' + (diff > 0 ? '+' : '') + number(diff) + ' 點）';
    }
    return text;
  }

  function summarize({ before, after, until, reason }) {
    const name = p => p.label || (p.kind === 'H' ? '高點' : '低點');
    const when = t => typeof t !== 'string' && typeof before.time !== 'string' &&
      R.date(t) === R.date(before.time) ? R.clock(t) : short(t);
    const origin = name(before) + ' ' + when(before.time);
    if (!after) return origin + ' 於 ' + when(until) + ' ' + reason;
    const diff = after.value - before.value;
    const minutes = (after.time - before.time) / 60;
    const changes = [];
    if (minutes) changes.push((minutes > 0 ? '延後 ' : '提前 ') + Math.abs(minutes) + ' 分鐘');
    if (diff) changes.push((diff > 0 ? '上移 ' : '下移 ') + number(Math.abs(diff)) + ' 點');
    if (after.label !== before.label) changes.push('改為' + name(after));
    if (!changes.length) return origin + ' 位置未變';
    return origin + ' → ' + when(after.time) + '（' + changes.join('，') + '）';
  }

  function showReport(result) {
    const table = document.createElement('table');
    const head = table.createTHead().insertRow();
    for (const name of ['判斷時間', '本圖浪位與轉折', '進場訊號 · 標準']) {
      const th = document.createElement('th');
      th.textContent = name;
      head.append(th);
    }
    const body = table.createTBody();
    function row(t, title, wave, entry) {
      const tr = body.insertRow();
      const jump = document.createElement('button');
      jump.textContent = short(t);
      jump.title = '回放到 ' + fullTime(t);
      jump.onclick = () => { $('review').close(); seek(t); };
      const cell = tr.insertCell();
      if (title) cell.append(title + '\n');
      cell.append(jump);
      tr.insertCell().textContent = wave;
      tr.insertCell().textContent = entry;
    }
    const signals = result.history.flatMap(b => b.events.filter(e => e.type === '進場'));
    const triggers = signals.filter(e => e.after.step === 3 && e.before.step !== 3);
    const summary = body.insertRow();
    summary.insertCell().textContent = '區間變化';
    summary.insertCell().textContent = result.tracked.map(summarize).join('\n') || '等待轉折';
    summary.insertCell().textContent = signals.length
      ? '進場狀態或價位變動 ' + signals.length + ' 次，進入 Step 3 共 ' + triggers.length + ' 次'
      : result.start.plan.step ? '維持 Step ' + result.start.plan.step : '全程觀望，未觸發進場';
    for (const s of [result.start, result.end]) {
      row(s.time, (s === result.start ? '起點' : '終點') + ' · ' + number(s.price),
        [s.wave, ...s.turns.slice(-3).map(turnText)].join('\n'), planText(s.plan));
    }
    for (const { time, events } of result.history) {
      const waves = events.filter(e => !['進場', '背景', '移出範圍', '移入範圍'].includes(e.type));
      const entries = events.filter(e => ['進場', '背景'].includes(e.type));
      if (waves.length || entries.length) row(time, '', waves.map(describe).join('\n'), entries.map(describe).join('\n'));
    }
    $('report').replaceChildren(table);
    $('result').textContent = '僅比較已收 5 分 K，點選時間可回放。' +
      (result.warnings.length ? '　注意：' + result.warnings.join('、') : '') +
      '　歷史重算，資料版本 ' + fullTime(Date.parse(result.generatedAt) / 1000);
    $('download').disabled = false;
  }

  async function runReview() {
    const id = ++reviewId;
    const { tf, gran } = view();
    const s = session();
    const to = s.indexAt(R.parse($('end').value));
    report = null;
    $('download').disabled = true;
    $('report').replaceChildren();
    if (to < 0 || to === index) {
      $('result').textContent = '請選擇另一根已收的 5 分 K。';
      return;
    }
    $('end').value = R.stamp(s.five[to].time);
    $('result').textContent = '正在逐根重算…';
    const result = await R.compare(s, Math.min(index, to), Math.max(index, to), tf, gran, (i, total) => {
      if (id !== reviewId) return false;
      $('result').textContent = '逐根重算 ' + i + ' / ' + total;
      return true;
    });
    if (id !== reviewId || !result) return;
    report = result;
    showReport(result);
  }

  $('compare').onclick = () => {
    setPaused();
    const { mode, tf, gran } = view();
    const s = session();
    $('context').textContent = [mode === 'full' ? '台指近全' : '台指近', tfName[tf], gran === 'fine' ? '精細' : '標準'].join(' ／ ');
    $('from').textContent = '目前 ' + fullTime(frame.time);
    $('end').min = $('time').min;
    $('end').max = $('time').max;
    const end = s.dayEnd(index);
    $('end').value = R.stamp(s.five[end > index ? end : index > 0 ? index - 1 : 1].time);
    $('review').showModal();
    runReview();
  };
  $('end-form').onsubmit = e => { e.preventDefault(); runReview(); };
  $('close').onclick = () => $('review').close();
  $('review').onclose = () => {
    ++reviewId;
    report = null;
    $('report').replaceChildren();
  };
  $('download').onclick = () => {
    if (!report) return;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
    link.download = ['waves', report.mode, report.tf, report.gran, report.start.time, report.end.time].join('-') + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  return {
    busy: () => !bar.hidden, active: () => cursor !== null, payload, allowMode, updateTurns,
    prepareSelection: () => { if (!bar.hidden && session() && !frame) prepare(); },
  };
};
