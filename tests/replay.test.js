// node --test tests/replay.test.js (Node 20+ and Python 3.10+)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
global.window = {};
require('../static/cloud_engine.js');
require('../static/replay.js');
const R = window.WaveReplay;
const seed = require('../static/seed_history.json');
const at = t => R.parse('2026-12-11T' + t);
// 來自 d045d4e 的兩個純日盤，獨立於會定期更新的 seed。只鎖定這段 5 分 K 的改判案例。
const session = R.create({
  generated_at: '2026-12-12T07:18:02+08:00',
  modes: { full: { '5m': require('./day-20261210-11.json') }, day: {} },
}, 'day', Infinity);
const i = session.indexAt(at('10:00'));

test('12/11 09:55 → 10:00 → 10:15 → close; rewind and compare', async () => {
  const start = session.at(i);
  const get = f => R.snapshot(f, '5m', 'standard');
  const fifth = f => get(f).turns.findLast(p => p.label === '(5)');
  assert.equal(fifth(session.at(i-1)).state, 'developing');
  assert.equal(fifth(start).state, 'tentative');
  assert.equal(fifth(start).time, at('09:55'));
  assert.equal(get(start).turns.at(-1).label, '(A)');
  assert.equal(fifth(session.at(i+3)).time, at('10:15'));
  const end = session.dayEnd(i);
  assert.equal(fifth(session.at(end)).value, 36554);
  assert.equal(fifth(session.at(end)).time, at('10:35'));
  const result = await R.compare(session, i, end, '5m', 'standard', () => true);
  assert.equal(result.tracked[0].after.value - result.tracked[0].before.value, -126);
  assert.equal(result.tracked[1].until, at('10:15'));
  assert.equal(result.history.flatMap(h => h.events).filter(e => e.type === '進場').length, 0);
  const events = result.history.find(b => b.time === at('10:15')).events;
  assert.ok(events.some(e => e.type === '撤銷' && e.before.label === '(A)'));
  assert.ok(events.some(e => e.type === '移動' && e.before.value === 36680 && e.after.value === 36661));
  assert.deepEqual(session.at(i), start);
});

test('background reclassification is distinct from a change to entry conditions', () => {
  const a = { turns: [], plan: { step: 0, h1_wave: 'A' } };
  const b = { turns: [], plan: { step: 0, h1_wave: 'B' } };
  assert.equal(R.changes(a, b)[0].type, '背景');
  assert.equal(R.changes(b, { turns: [], plan: { step: 1 } })[0].type, '進場');
});

test('a reversal on an open higher-timeframe bar cannot be formally confirmed', () => {
  const bars = [30000, 30100, 30200, 30300, 29900].map((close, j) => ({
    time: j * 3600, high: close + 5, low: close - 5, close, open: close, partial: j === 4,
  }));
  const high = () => window.CloudEngine.analysis.analyzeAllTimeframes({'60m':bars},29900)['60m'].turns.at(-2);
  assert.equal(high().state, 'tentative');
  bars.at(-1).partial = false;
  assert.equal(high().state, 'confirmed');
  assert.equal(high().confirmed_at, 4 * 3600);
});

function fixture() {
  const bars = [];
  // A Friday night, past midnight, then the next Monday day session.
  for (const [first, n] of [['2026-12-04T15:05',168], ['2026-12-07T08:50',60]]) {
    for (let j=0; j<n; j++) {
      const open = 30000 + Math.round(130 * Math.sin(j/4));
      bars.push({ time: R.parse(first)+300*j, open, high: open+20, low: open-10, close: open+10, volume: 3 });
    }
  }
  const future = { ...bars.at(-1), high: 90000 };
  const history = { '60m': [future], '1d': [{ ...future, time: '2026-12-07' }] };
  return { generated_at:'2026-12-07T13:45:00+08:00', modes:{full:{...history,'5m':bars},day:history} };
}

for (const mode of ['day','full']) {
  test(mode + ' never reads future candles, including the unfinished higher timeframes', () => {
    const data = fixture();
    const cut = R.parse('2026-12-07T10:15');
    const s = R.create(data, mode, Infinity);
    const idx = s.indexAt(cut+120);
    const f = s.at(idx);
    assert.equal(f.time, cut);
    assert.equal(f.candles['60m'].at(-1).volume,9);
    assert.equal(f.candles['60m'].at(-1).time, R.parse('2026-12-07T11:00'));
    assert.equal(f.candles['1d'].at(-1).time, '2026-12-07');
    assert.equal(f.quote.volume, 3*(mode === 'full' ? 186 : 18));
    assert.equal(f.candles['1d'].at(-1).partial, true);
    assert.equal(f.candles['60m'].at(-1).partial, true);
    assert.equal(s.at(s.dayEnd(idx)).candles['1d'].at(-1).partial, false);
    assert.equal(s.indexAt(s.five[0].time - 1), -1);
    assert.equal(s.at(idx-3).candles['60m'].at(-1).partial, false);
    for (const b of data.modes.full['5m']) if (b.time > cut) b.high = 1e6;
    data.modes.full['1d'][0].high = 1e7;
    data.modes.full['60m'][0].high = 1e8;
    assert.deepEqual(R.create(data, mode, Infinity).at(idx), f);
    data.modes.full['5m'] = data.modes.full['5m'].filter(b => b.time <= cut);
    assert.deepEqual(R.create(data, mode, Infinity).at(idx), f);
  });
}

test('skip missing bars, flag gaps, cap replay at generation time and clock', () => {
  const data = fixture();
  const limit = R.parse('2026-12-07T10:15');
  data.modes.full['5m'] = data.modes.full['5m'].filter(b => b.time !== limit-300);
  const s = R.create(data,'day',limit);
  assert.equal(s.five.at(-1).time,limit);
  assert.equal(s.five[s.indexAt(limit-60)].time,limit-600);
  assert.ok(s.at(s.five.length-1).warnings.some(w => w.includes('缺棒')));
  data.generated_at = '2026-12-07T10:15:00+08:00';
  assert.equal(R.create(data,'day',Infinity).five.at(-1).time,limit);
});

test('local Python and web JavaScript agree for both markets, all timeframes and both granularities', () => {
  for (const mode of ['day','full']) {
    const s = R.create(seed,mode,Infinity);
    const last = s.five.length - 1;
    const frames = [last-45, last-42, last-38, last].map(j => s.at(j));
    const proc = spawnSync('python', ['-B','-c', [
      'import json,sys,wave_analyzer as w',
      'print(json.dumps([w.analyze_all_timeframes(b, b["5m"][-1]["close"]) for b in json.load(sys.stdin)]))'
    ].join('\n')], {cwd:root, input:JSON.stringify(frames.map(f=>f.candles)), encoding:'utf8', maxBuffer:8e6});
    assert.equal(proc.status,0,proc.stderr);
    const actual = JSON.parse(proc.stdout);
    for (const [j,f] of frames.entries()) {
      for (const tf of ['5m','60m','1d']) for (const gran of ['standard','fine']) {
        const js = f.waves[tf].granularities[gran];
        const py = actual[j][tf].granularities[gran];
        for (const field of ['turns','markers','tf_wave_name','entry_plan']) {
          assert.deepEqual(js[field], py[field], [mode,j,tf,gran,field].join(' '));
        }
      }
    }
  }
});
