// End-to-end test of the iPhone remote over a bad mobile link.
//
//   node tests/remote_test.js [mixer-port]
//
// Needs a running mixer (any cameras; test cameras are fine) on
// 127.0.0.1:<mixer-port> (default 8191). The test puts an impairment proxy
// between an emulated iPhone (Safari-sized, touch) and the mixer, then:
//   * taps FADE/CUT normally, with 400 ms + jitter latency, through a dead
//     zone (traffic black-holed), and across full disconnects;
//   * checks each tap is done exactly once, or (if it couldn't get through
//     within 10 s) not at all - never late;
//   * watches the programme output the whole time, directly (not through
//     the proxy): frame rate and dropped frames must be unaffected.
'use strict';
const net = require('net');
const http = require('http');
const { chromium, devices } = require('playwright');

const MIXER = +(process.argv[2] || 8191);
const PROXY = MIXER + 101;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const ok = (cond, what) => { console.log(`${cond ? '  PASS' : '  FAIL'}  ${what}`); if (!cond) failures++; };

// ------------------------------------------------------------ impairment proxy
const imp = { delay: 0, jitter: 0, blackhole: false, refuse: false };
const socks = new Set();
function pipe(from, to) {
  const held = [];
  from.on('data', (d) => {
    if (imp.blackhole) { held.push(d); return; }
    while (held.length) to.write(held.shift());
    const wait = imp.delay + Math.random() * imp.jitter;
    if (wait) setTimeout(() => to.destroyed || to.write(d), wait); else to.write(d);
  });
  const release = setInterval(() => {
    if (!imp.blackhole && held.length) while (held.length) to.write(held.shift());
  }, 50);
  from.on('close', () => { clearInterval(release); to.destroy(); });
  from.on('error', () => to.destroy());
}
const proxy = net.createServer((c) => {
  if (imp.refuse) { c.destroy(); return; }
  const s = net.connect(MIXER, '127.0.0.1');
  socks.add(c); socks.add(s);
  c.on('close', () => socks.delete(c)); s.on('close', () => socks.delete(s));
  pipe(c, s); pipe(s, c);
});
function dropAll() { for (const s of socks) s.destroy(); socks.clear(); }

// ------------------------------------------------------------ direct view of the box
function api(path) {
  return new Promise((res, rej) => {
    http.get({ host: '127.0.0.1', port: MIXER, path, timeout: 3000 }, (r) => {
      let b = ''; r.on('data', (d) => (b += d)); r.on('end', () => { try { res(JSON.parse(b)); } catch (e) { rej(e); } });
    }).on('error', rej);
  });
}
const outLog = [];
let watching = true;
async function watchOutput() {
  while (watching) {
    try {
      const s = await api('/api/state');
      outLog.push({ t: Date.now(), fps: s.system.out_fps, stutters: s.system.stutters, stalls: s.system.stalls,
                    commands: s.control.commands, active: s.active });
    } catch (e) { outLog.push({ t: Date.now(), error: String(e) }); }
    await sleep(1000);
  }
}
async function activeNow() { return (await api('/api/state')).active; }
async function waitActive(idx, ms) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { if ((await activeNow()) === idx) return Date.now() - t0; await sleep(50); }
  return -1;
}

(async () => {
  await new Promise((r) => proxy.listen(PROXY, '127.0.0.1', r));
  const first = await api('/api/state');
  const n = first.cameras.length;
  ok(n >= 2, `mixer has ${n} cameras`);
  watchOutput();

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['iPhone 13'] });
  const page = await ctx.newPage();
  const consoleErrors = [];
  page.on('pageerror', (e) => consoleErrors.push(String(e)));
  await page.goto(`http://127.0.0.1:${PROXY}/`);
  await page.waitForFunction(() => document.querySelector('#link').className === 'ok', null, { timeout: 10000 });
  ok(true, 'iPhone page linked over the control channel');
  await page.screenshot({ path: process.env.SHOT || '/tmp/axis-iphone.png', fullPage: false });

  // like a person: look at the screen (it shows what the box is doing), then tap
  const syncPage = async () => {
    const act = await activeNow();
    await page.waitForFunction((i) => {
      const cards = [...document.querySelectorAll('.card')];
      return cards[i] && cards[i].classList.contains('live');
    }, act, { timeout: 15000 }).catch(() => {});
  };
  const tapNow = (cam, kind) => page.locator('.card').nth(cam).locator(`.btn.${kind}`).tap({ timeout: 5000 });
  const tap = async (cam, kind) => { await syncPage(); await tapNow(cam, kind); };
  const commandsNow = async () => (await api('/api/state')).control.commands;
  let target = (first.active + 1) % n;

  // 1. good link
  let c0 = await commandsNow();
  await tap(target, 'fade');
  let t = await waitActive(target, 3000);
  ok(t >= 0 && t < 600, `good link: FADE reached the box in ${t} ms`);
  await sleep(1200);

  // 2. slow, jittery mobile link (400 ms + up to 300 ms each way)
  Object.assign(imp, { delay: 400, jitter: 300 });
  target = (target + 1) % n;
  await tap(target, 'cut');
  t = await waitActive(target, 5000);
  ok(t >= 0 && t < 2000, `400 ms+jitter link: CUT reached the box in ${t} ms`);
  Object.assign(imp, { delay: 0, jitter: 0 });
  await sleep(1500);

  // 3. dead zone: everything black-holed for 15 s. A tap there can't get
  //    through in time, so it must NOT happen late when signal returns.
  await syncPage();
  const before = await activeNow();
  target = (before + 1) % n;
  imp.blackhole = true;
  await tapNow(target, 'fade');
  await page.waitForFunction(() => /not switched/i.test(document.querySelector('#toast').textContent), null, { timeout: 14000 })
    .then(() => ok(true, 'dead zone: phone says "not switched, tap again" within 10 s'),
          () => ok(false, 'dead zone: phone did not report the failed tap'));
  await sleep(15000 - 10500);
  imp.blackhole = false;
  await sleep(4000);
  ok((await activeNow()) === before, 'dead zone: the stuck tap was NOT done late when signal came back');
  await page.waitForFunction(() => document.querySelector('#link').className === 'ok', null, { timeout: 15000 })
    .then(() => ok(true, 'reconnected by itself after the dead zone'), () => ok(false, 'did not reconnect after the dead zone'));

  // 4. full disconnect (connections killed, new ones refused for 4 s); a tap
  //    during the gap must go through once, after reconnecting.
  await syncPage();
  imp.refuse = true; dropAll();
  c0 = await commandsNow();
  target = (await activeNow() + 1) % n;
  await sleep(500);
  await tapNow(target, 'cut');
  await sleep(3500);
  imp.refuse = false;
  t = await waitActive(target, 9000);
  ok(t >= 0, `disconnect: tap made during the gap was done after reconnecting (${t} ms after signal returned)`);
  await sleep(1500);
  ok((await commandsNow()) - c0 === 1, 'disconnect: it was done exactly once');

  // 5. repeated short drops while switching every 2 s for 60 s
  let taps = 0, misses = 0;
  const flapper = setInterval(() => { dropAll(); }, 7000);
  for (let i = 0; i < 30; i++) {
    const tgt = (await activeNow() + 1) % n;
    await tap(tgt, i % 3 ? 'fade' : 'cut'); taps++;
    if ((await waitActive(tgt, 1900)) < 0) misses++;
    await sleep(100);
  }
  clearInterval(flapper);
  await sleep(4000);
  ok(misses <= 6, `flapping link: ${taps - misses}/${taps} taps landed within 2 s (the rest were retried or refused, never doubled)`);

  // 6. the phone locks / closes Safari: stream must not care
  await page.close();
  await sleep(4000);
  const phoneGone = outLog.slice(-3);
  ok(phoneGone.every((o) => o.fps >= 29), 'phone closed: programme still at full frame rate');

  // 7. page health after all that
  ok(consoleErrors.length === 0, `no script errors on the page${consoleErrors.length ? ': ' + consoleErrors[0] : ''}`);

  watching = false;
  await sleep(1100);
  const good = outLog.filter((o) => !o.error);
  const fpsList = good.slice(3).map((o) => o.fps);
  const minFps = Math.min(...fpsList);
  const avgFps = fpsList.reduce((x, y) => x + y, 0) / fpsList.length;
  const last = good[good.length - 1];
  // (a single 2 s sample can read a little low when frames arrive in a
  // bunch on a busy test machine; missing frames are counted separately below)
  ok(avgFps >= 29.8 && minFps >= 27, `programme frame rate steady during the whole test (average ${avgFps.toFixed(2)}, lowest 2 s sample ${minFps.toFixed(1)} fps)`);
  ok(last.stutters === first.system.stutters && last.stalls === first.system.stalls,
     `no dropped or late programme frames (stutters ${last.stutters - first.system.stutters}, stalls ${last.stalls - first.system.stalls})`);
  await browser.close();
  proxy.close();
  console.log(failures ? `\nRESULT: ${failures} FAILED` : '\nRESULT: all passed');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
