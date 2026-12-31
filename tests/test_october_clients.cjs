// Real Flask/test_client payload regression. No Web or Scriptable source edits.
// BUS_BASE_URL=http://127.0.0.1:5013 node tests/test_october_clients.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '..');
const output = path.join(root, 'monitor/generated/october-update-20261013');
const fixtures = JSON.parse(fs.readFileSync(process.env.BUS_CLIENT_FIXTURES || path.join(output, 'api-fixtures.json'), 'utf8'));
const byLabel = new Map(fixtures.cases.map(item => [item.label, item]));
const baseURL = process.env.BUS_BASE_URL || fixtures.base_url;
const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
  ? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' : undefined);
const directions = ['to_uni', 'to_station', 'to_nakahashi'];
const protectedFiles = ['templates/index.html', ...directions.map(dir => `Scriptable_Scripts/bus_${dir}.js`)];
const digest = file => crypto.createHash('sha256').update(fs.readFileSync(path.join(root, file))).digest('hex');
assert.equal(digest('schedule.json'), fixtures.schedule_sha256, 'stale schedule fixture; run tests/build_october_client_fixtures.py');
assert.equal(digest('bus.db'), fixtures.database_sha256, 'stale DB fixture; run tests/build_october_client_fixtures.py');
const protectedBefore = Object.fromEntries(protectedFiles.map(file => [file, digest(file)]));
const additions = [
  ['to_station', '07:25', '08:15', '(49) 泉野・金沢駅行', 'B'],
  ['to_uni', '16:53', '17:31', '(49) 相木町・千代野ニュータウン行', 'A'],
  ['to_uni', '19:46', '20:13', '(33) 寺地・南部車庫行', 'C'],
  ['to_uni', '20:21', '20:47', '(33) 寺地・山島台四丁目行', 'C'],
  ['to_uni', '20:41', '21:11', '(39) 泉野', 'A'],
  ['to_uni', '21:31', '21:56', '(33) 寺地・南部車庫行', 'C'],
  ['to_uni', '22:11', '22:36', '(33) 寺地・南部車庫行', 'C'],
];
const getCase = label => {
  assert.ok(byLabel.has(label), `missing real API fixture: ${label}`);
  return byLabel.get(label);
};
const times = bus => `${bus.time} 発 → ${bus.arrival_time} 着`;
const remaining = value => value <= 1 ? 'まもなく' : value < 60 ? `あと${value}分`
  : `あと${Math.floor(value / 60)}時間${value % 60 ? `${value % 60}分` : ''}`;
const dateLabel = value => value.days_ahead === 1 ? '明日'
  : `${Number(value.date.slice(5, 7))}/${Number(value.date.slice(8, 10))}`;

async function assertNoOverflow(page) {
  assert.deepEqual(await page.evaluate(() => {
    const bad = [];
    if (document.documentElement.scrollWidth > innerWidth) bad.push('document');
    for (const item of document.querySelectorAll('.departure-time,.following-time,.timetable-time,.timetable-details')) {
      if (item.getClientRects().length && item.scrollWidth > item.clientWidth + 1) bad.push(item.className);
    }
    return bad;
  }), []);
}

async function runScriptable(direction, family, refresh, payload) {
  const texts = [], requests = [], links = [];
  let completed = 0, closed = 0, presented = 0, widget;
  class Stack {
    addText(value) {
      texts.push(value);
      const item = {};
      Object.defineProperty(item, 'url', { set: url => links.push(url) });
      return item;
    }
    addStack() { return new Stack(); }
    addSpacer() {}
    centerAlignContent() {}
    setPadding() {}
    async presentSmall() { presented++; }
    async presentMedium() { presented++; }
    async presentLarge() { presented++; }
  }
  const sandbox = { console: { error: error => { throw error; } }, Date,
    config: { widgetFamily: family, runsInApp: refresh }, args: { queryParameters: refresh ? { action: 'refresh' } : {} },
    ListWidget: Stack, Color: class {}, Font: { boldSystemFont: () => ({}), systemFont: () => ({}) },
    Request: class {
      constructor(url) { requests.push(url); this.response = { statusCode: 200 }; }
      async loadString() { assert.equal(this.timeoutInterval, 30); return JSON.stringify(payload); }
    },
    Script: { name: () => `bus_${direction}`, setWidget: value => { widget = value; }, complete: () => { completed++; } },
    App: { close: () => { closed++; } }
  };
  const code = fs.readFileSync(path.join(root, 'Scriptable_Scripts', `bus_${direction}.js`), 'utf8');
  await new vm.Script(`(async () => {${code}\n})()`).runInNewContext(sandbox);
  assert.equal(completed, 1);
  assert.equal(closed, refresh ? 1 : 0);
  assert.equal(presented, 0);
  assert.equal(requests.length, 1);
  assert.equal(new URL(requests[0]).searchParams.get('dir'), direction);
  assert.ok(widget.refreshAfterDate instanceof Date);
  assert.ok(widget.refreshAfterDate.getTime() >= Date.now() + 299000);
  if (family !== 'small') assert.ok(links.some(url => url.includes('&action=refresh')));
  if (payload.status === 'success') {
    const shown = payload.buses.slice(0, { small: 1, medium: 2, large: 3 }[family]);
    assert.deepEqual(texts.filter(value => /^\d{2}:\d{2}$/.test(value)), shown.map(bus => bus.time));
    for (const bus of shown) {
      assert.ok(texts.includes(`${bus.line_number}系統`));
      assert.ok(texts.includes(remaining(bus.minutes_until)));
    }
    if (shown.length > 1) assert.ok(texts.includes('次々'));
    if (shown.length > 2) assert.ok(texts.includes('3本目'));
  } else {
    assert.ok(texts.includes('本日の運行は終了しました'));
    assert.ok(texts.includes(`${dateLabel(payload.next_service)} ${payload.next_service.bus.time}`));
    if (family !== 'small') assert.ok(texts.some(value => value.includes(payload.next_service.day_type === 'weekday' ? '平日' : '土日祝')));
  }
  return texts;
}

function withoutArrivals(value) {
  if (Array.isArray(value)) return value.map(withoutArrivals);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value)
    .filter(([key]) => key !== 'arrival_time').map(([key, child]) => [key, withoutArrivals(child)]));
  return value;
}

(async () => {
  const addedCases = fixtures.cases.filter(item => /^added-\d+$/.test(item.label));
  assert.equal(addedCases.length, 7);
  assert.deepEqual(addedCases.map(item => [item.direction, ...['time', 'arrival_time', 'line', 'stop'].map(key => item.payload.buses[0][key])]).sort(), additions.slice().sort());
  for (const item of addedCases) assert.equal(item.payload.buses[0].minutes_until, 1);
  const expectedCounts = { to_uni: [54, 35], to_station: [51, 32], to_nakahashi: [24, 18] };
  let total = 0;
  for (const direction of directions) for (const [index, day] of ['weekday', 'saturday'].entries()) {
    const table = getCase(`${day}-timetable-${direction}`).payload;
    assert.equal(table.buses.length, expectedCounts[direction][index]);
    assert.ok(table.buses.every(bus => /^\d{2}:\d{2}$/.test(bus.arrival_time)));
    total += table.buses.length;
  }
  assert.equal(total, 214);
  const scriptableCases = [...addedCases,
    ...directions.flatMap(dir => [getCase(`weekday-next-${dir}`), getCase(`end-weekday-to-weekend-${dir}`), getCase(`end-weekend-to-weekday-${dir}`)])];
  let scriptableExecutions = 0;
  for (const item of scriptableCases) for (const family of ['small', 'medium', 'large']) for (const refresh of [false, true]) {
    assert.deepEqual(await runScriptable(item.direction, family, refresh, item.payload),
      await runScriptable(item.direction, family, refresh, withoutArrivals(item.payload)));
    scriptableExecutions += 2;
  }

  const browser = await chromium.launch({ headless: true, executablePath: chrome });
  let browserCases = 0;
  const screenshots = [];
  try {
    for (const width of [320, 390, 1280]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ viewport: { width, height: 900 }, colorScheme, timezoneId: 'Asia/Tokyo' });
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      let responses = Object.fromEntries(directions.map(dir => [dir, {
        next: getCase(`weekday-next-${dir}`).payload, table: getCase(`weekday-timetable-${dir}`).payload
      }]));
      await page.route('**/api/**', route => {
        const url = new URL(route.request().url());
        const response = responses[url.searchParams.get('dir')];
        return route.fulfill({ json: url.pathname.endsWith('timetable') ? response.table : response.next });
      });
      await page.goto(baseURL);
      await page.waitForFunction(() => !document.querySelector('#refresh-button').disabled);
      async function show(direction, next, table) {
        if (await page.locator('#timetable-toggle').getAttribute('aria-expanded') === 'true') await page.locator('#timetable-close').click();
        responses[direction] = { next, table };
        if (await page.locator(`[data-direction="${direction}"]`).getAttribute('aria-pressed') === 'true') await page.locator('#refresh-button').click();
        else await page.locator(`[data-direction="${direction}"]`).click();
        const selector = next.status === 'success' ? '#next-time' : '#next-service-time';
        const expected = times(next.status === 'success' ? next.buses[0] : next.next_service.bus);
        await page.waitForFunction(({ selector, expected }) => document.querySelector(selector).textContent === expected, { selector, expected });
        await page.waitForFunction(() => !document.querySelector('#refresh-button').disabled);
        assert.equal(await page.locator('#route-to').textContent(), next.direction_detail.to);
        if (next.status === 'success') {
          assert.equal(await page.locator('#next-line').textContent(), `${next.buses[0].line_number}系統`);
          assert.equal(await page.locator('#next-remaining').textContent(), remaining(next.buses[0].minutes_until));
          assert.deepEqual(await page.locator('.following-time').allTextContents(), next.buses.slice(1).map(times));
        } else {
          assert.ok(await page.locator('#next-service-preview').isVisible());
          assert.equal(await page.locator('#next-service-date').textContent(), dateLabel(next.next_service));
        }
        await page.locator('#timetable-toggle').click();
        await page.waitForFunction(count => document.querySelectorAll('.timetable-item').length === count, table.buses.length);
        assert.deepEqual(await page.locator('.timetable-time').allTextContents(), table.buses.map(times));
        assert.deepEqual(await page.locator('.timetable-line').allTextContents(), table.buses.map(bus => bus.line));
        assert.equal(await page.locator('.timetable-item.is-past').count(), table.buses.filter(bus => bus.time <= table.current_time).length);
        assert.ok((await page.locator('#timetable-meta').textContent()).includes(table.day_type === 'weekday' ? '平日' : '土日祝'));
        await assertNoOverflow(page);
        browserCases++;
      }
      for (const day of ['weekday', 'saturday', 'sunday', 'holiday']) for (const direction of directions) {
        await show(direction, getCase(`${day}-next-${direction}`).payload, getCase(`${day}-timetable-${direction}`).payload);
      }
      for (const item of addedCases) {
        const table = getCase(item.label.replace('added-', 'added-timetable-')).payload;
        await show(item.direction, item.payload, table);
        assert.equal(await page.locator('.timetable-item.is-next[aria-current=true]').count(), 1);
        assert.equal(await page.locator('.timetable-item.is-next .timetable-time').first().textContent(), times(item.payload.buses[0]));
        if (width === 390 && ['07:25', '16:53', '20:41'].includes(item.payload.buses[0].time)) {
          const filename = `web-${width}-${colorScheme}-${item.direction}-${item.payload.buses[0].time.replace(':', '')}.png`;
          await page.screenshot({ path: path.join(output, filename), fullPage: true });
          screenshots.push(filename);
        }
      }
      for (const transition of ['weekday-to-weekend', 'weekend-to-weekday', 'before-holiday', 'after-holiday']) for (const direction of directions) {
        const item = getCase(`end-${transition}-${direction}`);
        const table = getCase(`end-${transition}-timetable-${direction}`);
        assert.equal(table.instant_jst, item.instant_jst);
        await show(direction, item.payload, table.payload);
        assert.equal(await page.locator('.timetable-item.is-past').count(), table.payload.buses.length);
        assert.equal(await page.locator('.timetable-item.is-next').count(), 0);
        if (width === 390 && direction === 'to_station' && transition === 'weekday-to-weekend') {
          const filename = `web-${width}-${colorScheme}-next-service.png`;
          await page.screenshot({ path: path.join(output, filename), fullPage: true });
          screenshots.push(filename);
        }
      }
      assert.deepEqual(errors, []);
      await context.close();
    }
    const page = await browser.newPage();
    await page.goto(baseURL);
    for (const endpoint of ['/healthz', ...directions.flatMap(dir => [`/api/next_bus?dir=${dir}`, `/api/timetable?dir=${dir}`]),
      '/static/manifest.webmanifest', '/static/app-icon-192.png', '/static/app-icon-512.png', '/static/apple-touch-icon.png']) {
      assert.equal((await page.request.get(baseURL + endpoint)).status(), 200, endpoint);
    }
    const manifest = await (await page.request.get(baseURL + '/static/manifest.webmanifest')).json();
    assert.equal(manifest.display, 'standalone');
    assert.ok(await page.locator('meta[name=apple-mobile-web-app-capable]').getAttribute('content') === 'yes');
    assert.deepEqual(Object.fromEntries(protectedFiles.map(file => [file, digest(file)])), protectedBefore);
    const result = { passed: true, fixture_source: 'real local Flask test_client with JST clock patch and updated bus.db',
      browser_cases: browserCases, viewports: [320, 390, 1280], themes: ['light', 'dark'], added_buses_checked: 7,
      scriptable_executions: scriptableExecutions, scriptable_fixture_cases: scriptableCases.length,
      screenshots, real_local_api_asset_smoke: true, protected_source_sha256: protectedBefore,
      limitations: ['Scriptable uses an API stub, not native iOS rendering', 'PWA install and iPhone safe-area behavior need physical device confirmation'] };
    fs.writeFileSync(path.join(output, 'october-client-results.json'), JSON.stringify(result, null, 2) + '\n');
    console.log(JSON.stringify(result, null, 2));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
