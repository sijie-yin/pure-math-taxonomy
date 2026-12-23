#!/usr/bin/env node
/* 快速验证：confirm=5 时开始会话会显示「实际按 4 题判掌握」的提示 */
'use strict';
const { spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const ROOT = path.resolve(__dirname, '..');
const PORT = parseInt(process.env.PORT || '8793', 10);
const DEBUG_PORT = parseInt(process.env.DEBUG_PORT || '9434', 10);
const BASE = 'http://127.0.0.1:' + PORT;
const chrome = process.env.CHROME || 'chrome.exe';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function getJson(url) { return new Promise((resolve, reject) => { http.get(url, (res) => { let b = ''; res.on('data', (c) => (b += c)); res.on('end', () => { try { resolve(JSON.parse(b)); } catch (e) { reject(e); } }); }).on('error', reject); }); }
async function waitFor(fn, label, ms = 30000) { const t0 = Date.now(); for (;;) { try { const v = await fn(); if (v) return v; } catch (e) {} if (Date.now() - t0 > ms) throw new Error('timeout: ' + label); await sleep(150); } }
function fetchOk(url) { return new Promise((resolve) => http.get(url, (res) => { res.resume(); resolve(res.statusCode > 0); }).on('error', () => resolve(false))); }

(async () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'cnm-conf-'));
  const server = spawn('python', ['-m', 'http.server', String(PORT), '--bind', '127.0.0.1'], { cwd: ROOT, stdio: 'ignore' });
  const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=' + DEBUG_PORT, '--user-data-dir=' + profile, '--window-size=1280,900', '--no-first-run', '--disable-gpu', '--no-sandbox', '--disable-crash-reporter', 'about:blank'], { stdio: 'ignore' });
  let failed = 0; const check = (ok, msg) => { console.log((ok ? '  ok   ' : '  FAIL ') + msg); if (!ok) failed++; };
  try {
    await waitFor(() => fetchOk(BASE + '/diagnose/engine.js'), 'server');
    const targets = await waitFor(async () => (await getJson('http://127.0.0.1:' + DEBUG_PORT + '/json/list')).find((t) => t.type === 'page'), 'chrome');
    const ws = new WebSocket(targets.webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
    let id = 0; const pending = new Map();
    ws.addEventListener('message', (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } });
    const send = (method, params) => new Promise((res, rej) => { const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params: params || {} })); });
    await Promise.all(['Runtime', 'Page'].map((d) => send(d + '.enable')));
    const evalJs = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); if (r.exceptionDetails) throw new Error('eval fail ' + JSON.stringify(r.exceptionDetails)); return r.result.value; };
    await send('Page.navigate', { url: BASE + '/diagnose/' });
    await waitFor(() => evalJs('!!document.getElementById("confirm-select")'), 'start');
    // 设置 confirm=5 并开始诊断
    await evalJs(`(() => { const s = document.getElementById('confirm-select'); s.value = '5'; s.dispatchEvent(new Event('change')); return true; })()`);
    await sleep(400);
    await send('Page.navigate', { url: BASE + '/diagnose/?target=cnm_246' });
    await waitFor(() => evalJs('!!document.getElementById("q-text")'), 'question');
    const notice = await evalJs('document.querySelector(".card") ? document.querySelector(".card").textContent : ""');
    check(/实际按连续答对 3 题判掌握/.test(notice), 'confirm=5 提示实际按 3 题（cnm_246 只有 3 道诊断题）：' + (notice.match(/[^。]*实际[^。]*/) || [''])[0].slice(0, 60));
    // 检查每题标签显示 1 / 4
    const tagText = await evalJs('Array.from(document.querySelectorAll(".tag")).map(t => t.textContent).join("|")');
    check(/本知识点第 1 \/ 3 题/.test(tagText), '题目卡显示 1 / 3：' + tagText.slice(0, 80));
    check(failed === 0, 'all checks');
    ws.close();
  } catch (e) { console.error('FATAL', e && e.stack || e); failed++; }
  finally { try { proc.kill(); } catch (e) {} try { server.kill(); } catch (e) {} }
  process.exitCode = failed ? 1 : 0;
})();
