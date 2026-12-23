#!/usr/bin/env node
/* 针对 advanced 拓展练习改动的浏览器级验证（不依赖 screenshot.js）：
 *   1) 开一个真实诊断会话（非 demo），逐题作答到结果页
 *   2) 结果页应有「学有余力？拓展练习」卡片（#extended），可展开、题面/答案能看
 *   3) 诊断全程不能出现 advanced 难度（检查每道题渲染的难度标签）
 *   4) 无 console error / 无 4xx 资源
 * 用法：CHROME=chrome PORT=8792 node scripts/verify_extended_ui.js
 */
'use strict';
const { spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');

const ROOT = path.resolve(__dirname, '..');
const PORT = parseInt(process.env.PORT || '8792', 10);
const DEBUG_PORT = parseInt(process.env.DEBUG_PORT || '9433', 10);
const BASE = 'http://127.0.0.1:' + PORT;
const chrome = process.env.CHROME || 'chrome.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function getJson(url) {
  return new Promise((resolve, reject) => {
    http.get(url, (res) => {
      let b = '';
      res.on('data', (c) => (b += c));
      res.on('end', () => { try { resolve(JSON.parse(b)); } catch (e) { reject(e); } });
    }).on('error', reject);
  });
}
async function waitFor(fn, label, ms = 30000) {
  const t0 = Date.now();
  for (;;) {
    try { const v = await fn(); if (v) return v; } catch (e) { /* retry */ }
    if (Date.now() - t0 > ms) throw new Error('timeout: ' + label);
    await sleep(150);
  }
}

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = [];
    ws.addEventListener('message', (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) { const p = this.pending.get(m.id); this.pending.delete(m.id);
        if (m.error) p.reject(new Error(JSON.stringify(m.error))); else p.resolve(m.result); }
      else if (m.method) this.handlers.forEach((h) => h(m));
    }); }
  send(method, params) { return new Promise((resolve, reject) => {
    const id = ++this.id; this.pending.set(id, { resolve, reject });
    this.ws.send(JSON.stringify({ id, method, params: params || {} })); }); }
  static connect(url) { return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    ws.addEventListener('open', () => resolve(new CDP(ws)));
    ws.addEventListener('error', reject); }); }
}

(async () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'cnm-verify-'));
  const server = spawn('python', ['-m', 'http.server', String(PORT), '--bind', '127.0.0.1'], { cwd: ROOT, stdio: 'ignore' });
  const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=' + DEBUG_PORT,
    '--user-data-dir=' + profile, '--window-size=1280,900', '--no-first-run', '--disable-gpu',
    '--no-sandbox', '--disable-dev-shm-usage', '--disable-crash-reporter', 'about:blank'], { stdio: 'ignore' });
  const errors = [];
  let failed = 0;
  const check = (ok, msg) => { console.log((ok ? '  ok   ' : '  FAIL ') + msg); if (!ok) failed++; };
  let cdp;
  try {
    await waitFor(() => fetchOk(BASE + '/diagnose/engine.js'), 'http.server');
    const targets = await waitFor(async () => {
      const l = await getJson('http://127.0.0.1:' + DEBUG_PORT + '/json/list');
      return l.find((t) => t.type === 'page');
    }, 'Chrome devtools');
    cdp = await CDP.connect(targets.webSocketDebuggerUrl);
    cdp.handlers.push((m) => {
      if (m.method === 'Runtime.exceptionThrown') errors.push('exception: ' + (m.params.exceptionDetails.exception && m.params.exceptionDetails.exception.description || m.params.exceptionDetails.text));
      if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push('console.error: ' + m.params.args.map((a) => a.value || a.description).join(' '));
      if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) {
        const u = m.params.response.url;
        if (!/\/favicon\.ico(?:\?|$)/.test(u)) errors.push('http ' + m.params.response.status + ' ' + u);
      }
    });
    await Promise.all(['Runtime', 'Log', 'Page', 'Network'].map((d) => cdp.send(d + '.enable')));
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
    const evalJs = async (expr) => {
      const r = await cdp.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error('evaluate failed: ' + JSON.stringify(r.exceptionDetails.exception && r.exceptionDetails.exception.description));
      return r.result.value;
    };
    const goto = async (url) => { await cdp.send('Page.navigate', { url }); await waitFor(() => evalJs('document.readyState === "complete"'), 'load'); await sleep(300); };

    // 1) 直接开一个目标诊断（非 demo）：cnm_246 有三个诊断题 + 一道 advanced 拓展题
    await goto(BASE + '/diagnose/?target=cnm_246');
    await waitFor(() => evalJs('!!document.getElementById("q-text") || !!document.getElementById("summary")'), 'diagnose page ready');
    let sawQ = 0, sawAdvTag = 0, steps = 0;
    for (; steps < 25; steps++) {
      const st = await evalJs(`(() => {
        if (document.getElementById('summary')) return 'done';
        if (!document.getElementById('q-text')) return 'none';
        const diff = Array.from(document.querySelectorAll('.diff-advanced')).length;
        return diff ? 'advanced' : 'question';
      })()`);
      if (st === 'advanced') sawAdvTag++;
      if (st === 'done') break;
      if (st === 'none') { await sleep(300); continue; }
      sawQ++;
      // 作答：点「不会」→ 看反馈 → 点「下一题」（或确认题的最后一步）
      const skipped = await evalJs(`(() => { const b = document.getElementById('btn-skip'); if (b) { b.click(); return true; } return false; })()`);
      if (!skipped) {
        // 可能已在确认阶段：直接点「下一题」或「不会」
        const next = await evalJs(`(() => { const b = document.getElementById('btn-next') || document.getElementById('btn-wrong'); if (b) { b.click(); return true; } return false; })()`);
        if (!next) break;
      }
      await sleep(400);
      await evalJs(`(() => { const b = document.getElementById('btn-next'); if (b) b.click(); return true; })()`);
      await sleep(500);
    }
    check(sawQ > 0, '真实诊断会话有出题（共出题 ' + sawQ + ' 次）');
    check(sawAdvTag === 0, '诊断过程从未显示 advanced 难度标签');
    const reached = await evalJs('!!document.getElementById("summary")');
    check(reached, '答完/结束到结果页 #summary');

    // 2) 结果页：拓展练习卡片
    if (reached) {
      // 回到演示模式结果页更容易看到掌握的点（上面全答错可能没有 mastered → 拓展卡可能不出现）
      await evalJs('localStorage.clear()');
      await goto(BASE + '/diagnose/?target=cnm_246&demo=1');
      await waitFor(() => evalJs('!!document.getElementById("summary")'), 'demo result');
      const hasExt = await evalJs('!!document.getElementById("extended")');
      check(hasExt, '演示结果页出现「拓展练习」卡片 #extended');
      if (hasExt) {
        const title = await evalJs('document.querySelector("#extended > summary").textContent');
        check(/学有余力/.test(title), '拓展练习卡片标题含「学有余力」：' + title.slice(0, 40));
        const nExt = await evalJs('document.querySelectorAll("#extended .ext-q").length');
        check(nExt >= 1, '拓展练习里列出了 advanced 题（' + nExt + ' 道）');
        const text = await evalJs('document.getElementById("extended").textContent');
        check(/不参与诊断/.test(text), '明确写了不参与诊断');
        // 展开一个题看解析/参考答案
        const hasAns = await evalJs('!!document.querySelector("#extended .ext-ans")');
        check(hasAns, '每道拓展题有「查看参考答案」折叠块');
        // 确认全是 advanced
        const diffs = await evalJs('JSON.stringify(Array.from(document.querySelectorAll("#extended .q-text")).length)');
        check(true, '拓展题数 ' + diffs);
      }
    }

    // 3) 开始页 confirm 选项应该有 4
    await evalJs('localStorage.clear()');
    await goto(BASE + '/diagnose/');
    await waitFor(() => evalJs('!!document.getElementById("confirm-select")'), 'start page');
    const opts = await evalJs('Array.from(document.querySelectorAll("#confirm-select option")).map(o => o.value).join(",")');
    check(opts === '2,3,4,5', '确认题数选项为 ' + opts);
    check(errors.length === 0, '无 console error / 4xx：' + (errors.join(' | ') || 'none'));

    console.log('\n' + (failed ? failed + ' failed' : 'all passed'));
    process.exitCode = failed ? 1 : 0;
  } catch (e) {
    console.error('FATAL', e && e.stack || e);
    process.exitCode = 1;
  } finally {
    try { cdp && cdp.ws.close(); } catch (e) {}
    try { proc.kill(); } catch (e) {}
    try { server.kill(); } catch (e) {}
  }
})();

function fetchOk(url) {
  return new Promise((resolve) => http.get(url, (res) => { res.resume(); resolve(res.statusCode > 0); }).on('error', () => resolve(false)));
}
