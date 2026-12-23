#!/usr/bin/env node
/* 诊断引擎的无头模拟器：被 scripts/train/simulate.py 调用，也可单独运行。
 *
 *   node scripts/train/engine_runner.js < payload.json
 *
 * 合成学习者模型：
 *   theta_i = base + propagation(先修 theta 的加权均值) + noise
 *   P(correct | topic i, difficulty d) = sigmoid(slope * (theta_i - b_d))
 *   学生"不会"当且仅当 theta_i < cut —— 这是真值(ground truth)，用来对照引擎的诊断结果。
 *
 * 输出：
 *   metrics.recall_weak      真不会的点中被判 weak/shaky 的比例
 *   metrics.precision_weak   被判 weak 的点中真不会的比例
 *   metrics.avg_questions    每个会话平均题量
 *   metrics.root_hit_rate    薄弱根因落在真低能力祖先上的比例
 *   metrics.untested_topic_share  从未被任何会话问到的知识点占比（图/题库盲区）
 *   worst_topics             漏诊率最高的知识点（题库需要补难题 / 需要重新标定难度）
 *   blind_topics             从未被问到的知识点
 */
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const E = require(path.join(ROOT, 'diagnose', 'engine.js'));

function readJson(rel) {
  return JSON.parse(fs.readFileSync(path.join(ROOT, rel), 'utf8'));
}

/* ------------------------------------------------------- 确定性随机源 */
function mulberry32(a) {
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function gauss(rnd) { // Box-Muller
  let u = 0, v = 0;
  while (u === 0) u = rnd();
  while (v === 0) v = rnd();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}
const sigmoid = (x) => 1 / (1 + Math.exp(-x));

/* ------------------------------------------------------- 拓扑序与能力 */
function topoOrder(graph) {
  const ids = graph.topics.map((t) => t.id);
  const indeg = new Map(ids.map((id) => [id, 0]));
  const down = new Map(ids.map((id) => [id, []])); // prereq -> dependents
  for (const id of ids) {
    for (const p of (graph.prereqs[id] || [])) {
      const pid = p.id;
      if (!indeg.has(pid)) continue;
      indeg.set(id, indeg.get(id) + 1);
      down.get(pid).push(id);
    }
  }
  const q = ids.filter((id) => indeg.get(id) === 0);
  const out = [];
  while (q.length) {
    const id = q.shift();
    out.push(id);
    for (const nx of down.get(id)) {
      indeg.set(nx, indeg.get(nx) - 1);
      if (indeg.get(nx) === 0) q.push(nx);
    }
  }
  // 环（不应存在，validate 会拦）：把剩下的追加
  const seen = new Set(out);
  for (const id of ids) if (!seen.has(id)) out.push(id);
  return out;
}

function sampleTheta(graph, order, rnd, cfg) {
  const theta = new Map();
  for (const id of order) {
    const ps = (graph.prereqs[id] || []).map((p) => p.id).filter((pid) => theta.has(pid));
    // 先修传递：本点基线随先修平均水平上升，但权重 <1 留出独立失败的空间
    const prop = ps.length
      ? cfg.propWeight * (ps.reduce((s, pid) => s + theta.get(pid), 0) / ps.length)
      : 0;
    const hardBonus = ps.length ? 0 : cfg.orphanBase;
    theta.set(id, cfg.base + prop + hardBonus + cfg.thetaSd * gauss(rnd));
  }
  return theta;
}

/* 题目难度位：优先用题目自带 difficulty，缺失回落到 basic */
const B = { basic: -0.45, standard: 0.25, advanced: 1.0 };

function main() {
  // 配置来源优先级：--config <file> > --key=value / --key value > stdin JSON
  const argv = process.argv.slice(2);
  let cliCfg = null;
  if (argv.length) {
    cliCfg = {};
    for (let i = 0; i < argv.length; i++) {
      const a = argv[i];
      if (!a.startsWith('--')) continue;
      const eq = a.indexOf('=');
      let k, v;
      if (eq >= 0) { k = a.slice(2, eq); v = a.slice(eq + 1); }
      else { k = a.slice(2); v = argv[i + 1]; i++; }
      if (k === 'config') { cliCfg = Object.assign(cliCfg, JSON.parse(require('fs').readFileSync(v, 'utf8').replace(/^\uFEFF/, ''))); continue; }
      const num = Number(v);
      cliCfg[k] = v !== undefined && !Number.isNaN(num) && v !== '' ? num : (v === 'true' ? true : v === 'false' ? false : v);
    }
  }
  let raw = '';
  if (cliCfg) { run(cliCfg); return; }
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (c) => (raw += c));
  process.stdin.on('end', () => run(null));
  function run(cli) {
    const cfg = cli || (raw.trim() ? JSON.parse(raw.replace(/^\uFEFF/, '')) : {});
    const trials = cfg.trials || 200;
    const seed = cfg.seed || 7;
    const slope = cfg.slope || 2.2;
    const cut = cfg.difficultyCut === undefined ? 0.62 : cfg.difficultyCut;

    const topics = readJson('data/topics.json');
    const deps = readJson('data/dependencies.json');
    const questions = readJson('data/questions.json');

    let list = Array.isArray(topics) ? topics : topics.topics || Object.values(topics);
    if (cfg.subject) list = list.filter((t) => (t.subject || 'math') === cfg.subject);
    if (cfg.grade) {
      const g = Number(cfg.grade);
      if (!Number.isNaN(g)) list = list.filter((t) => t.grade === g);
    }
    list = list.filter((t) => !t.external);
    const keep = new Set(list.map((t) => t.id));
    const depList = deps.filter((d) => keep.has(d.topicId) && keep.has(d.prerequisiteId));

    const graph = E.buildGraph(list, depList, questions);
    // --addAdvanced N：给每个知识点合成 N 道 advanced 题，用来评估"补难题"值不值得做。
    // 合成的题只影响 pickQuestion 的难度分层选择，不代表真实题目质量。
    if (cfg.addAdvanced) {
      for (const t of list) {
        const bank = graph.bank[t.id];
        if (!bank || !bank.length) continue;
        for (let i = 0; i < cfg.addAdvanced; i++) {
          bank.push({ id: t.id + '_synth_adv_' + i, topicId: t.id,
                      difficulty: 'advanced', type: 'numeric', prompt: 'x?', answer: '1' });
        }
      }
    }
    const order = topoOrder(graph);
    const ids = order.filter((id) => keep.has(id));
    if (!ids.length) { console.log(JSON.stringify({ error: 'no topics matched filter' })); return; }

    const rnd = mulberry32(seed);
    const asked = new Map(ids.map((id) => [id, 0]));
    // 跨会话并集：度量"有多少知识点在任何诊断里可能被问到"（图/题库可达性）
    const everAsked = new Set();
    // 逐会话统计：只在"该点被问到"的会话里计真值，否则祖先/未测点会把 recall 稀释到无意义
    const stat = new Map(ids.map((id) => [id, { n: 0, fail: 0, flagged: 0, miss: 0 }]));
    let totalQuestions = 0, sessions = 0;
    let rootHits = 0, rootTotal = 0;
    // 实际被出到的题目难度分布：用来判断"补某类题"是否真会被引擎选中
    const served = {};

    for (let trial = 0; trial < trials; trial++) {
      // 每轮抽一个学生，然后随机挑 1~4 个目标知识点做诊断
      const theta = sampleTheta(graph, order, rnd, {
        base: cfg.base === undefined ? 0.9 : cfg.base,
        // propWeight：先修能力对本点的传导强度。1 表示"前置会了这点必会"，
        // 0 表示各点独立——用来检验指标变化是否只是模型假设造成的伪影。
        propWeight: cfg.propWeight === undefined ? 0.55 : cfg.propWeight,
        orphanBase: cfg.orphanBase === undefined ? 0.35 : cfg.orphanBase,
        thetaSd: cfg.thetaSd === undefined ? 0.9 : cfg.thetaSd,
      });
      const knows = (id) => (theta.get(id) === undefined ? true : theta.get(id) >= cut);

      // --scope "cnm_h001-cnm_h015" / "a,b,c"：只在指定范围内取目标。
      // 全库随机下，改动的章节几乎抽不到，根因分母每会话才 ~2 个，噪声会盖过信号。
      let poolAll = ids;
      if (cfg.scope) {
        const pick = new Set();
        for (const part of String(cfg.scope).split(',')) {
          const m = part.trim().match(/^(.+)-(.+)$/);
          if (m && graph.byId[m[1]] && graph.byId[m[2]]) {
            const i1 = ids.indexOf(m[1]), i2 = ids.indexOf(m[2]);
            if (i1 >= 0 && i2 >= 0) for (let i = Math.min(i1, i2); i <= Math.max(i1, i2); i++) pick.add(ids[i]);
          } else if (graph.byId[part.trim()]) pick.add(part.trim());
        }
        if (pick.size) poolAll = ids.filter((id) => pick.has(id));
      }

      const nTargets = 1 + Math.floor(rnd() * 4);
      const targets = [];
      // 目标偏向叶子节点：真实用户从"当前在学的册/章"进入诊断，而不是随机挑根节点。
      // 只有从叶子出发回溯才真正发生，这才是产品实际会走到的路径。
      const leaves = poolAll.filter((id) => !(graph.dependents[id] || []).length);
      const pool = leaves.length >= 8 ? leaves : poolAll;
      for (let i = 0; i < nTargets; i++) targets.push(pool[Math.floor(rnd() * pool.length)]);

      let session = E.createSession(graph, targets, { seed: Math.floor(rnd() * 1e9), confirm: cfg.confirm });
      let guard = 0;
      while (guard++ < 400) {
        const item = E.nextItem(graph, session);
        if (!item) break;
        const id = item.topicId;
        asked.set(id, (asked.get(id) || 0) + 1);
        everAsked.add(id);
        const q = item.question || {};
        served[q.difficulty] = (served[q.difficulty] || 0) + 1;
        const b = B[q.difficulty] === undefined ? B.standard : B[q.difficulty];
        const t = theta.has(id) ? theta.get(id) : 0;
        const pCorrect = sigmoid(slope * (t - b));
        const verdict = rnd() < pCorrect ? 'correct' : 'wrong';
        session = E.applyAnswer(graph, session, id, verdict, { text: '' });
        totalQuestions++;
      }
      sessions++;

      const summary = E.summarize(graph, session);
      const weakIds = (summary.weak || []).slice();
      const shakyIds = (summary.shaky || []).slice();
      const flaggedSet = new Set([].concat(weakIds, shakyIds));

      // asked 此时是"本会话内该点被问到的次数"，先用于归因再清零
      for (const id of ids) {
        const nAsked = asked.get(id) || 0;
        if (!nAsked) continue;
        const s = stat.get(id);
        s.n++;
        if (!knows(id)) {
          s.fail++;
          if (flaggedSet.has(id)) s.flagged++; else s.miss++;
        } else if (flaggedSet.has(id)) {
          s.falsePos = (s.falsePos || 0) + 1;
        }
      }
      asked.forEach((v, k) => asked.set(k, 0));
      // 根因质量：每个 weak 根因应当确实是该学生不会的点
      for (const id of new Set(weakIds)) {
        rootTotal++;
        if (!knows(id)) rootHits++;
      }
    }

    const sum = (m) => Array.from(m.values()).reduce((a, b) => a + b, 0);
    let nFail = 0, nFlaggedOnFail = 0, nFlagged = 0, nFP = 0;
    for (const s of stat.values()) {
      nFail += s.fail;
      nFlaggedOnFail += s.flagged;
      nFlagged += s.flagged + (s.falsePos || 0);
      nFP += s.falsePos || 0;
    }

    const worst = ids
      .map((id) => {
        const s = stat.get(id);
        return { id, name: graph.byId[id].name, n: s.fail,
                 miss_rate: s.fail ? s.miss / s.fail : 0 };
      })
      .filter((x) => x.n >= Math.max(3, trials * 0.02))
      .sort((a, b) => b.miss_rate - a.miss_rate);

    const blind = ids
      .filter((id) => !everAsked.has(id))
      .map((id) => ({ id, name: graph.byId[id].name }));

    const report = JSON.stringify({
      config: cfg,
      metrics: {
        topics: ids.length,
        sessions,
        avg_questions: totalQuestions / sessions,
        recall_weak: nFail ? nFlaggedOnFail / nFail : null,
        precision_weak: nFlagged ? (nFlagged - nFP) / nFlagged : null,
        avg_questions_per_target: totalQuestions / (sessions * 2.5),
        root_hit_rate: rootTotal ? rootHits / rootTotal : null,
        root_total: rootTotal,
        root_hits: rootHits,
        untested_topic_share: ids.length ? blind.length / ids.length : null,
        advanced_share: totalQuestions ? (served.advanced || 0) / totalQuestions : null,
        served_difficulties: served,
        orphan_rate: ids.length
          ? ids.filter((id) => !(graph.prereqs[id] || []).length).length / ids.length
          : null,
      },
      worst_topics: worst.slice(0, 40),
      blind_topics: blind.slice(0, 200),
    }, null, cfg.out ? 1 : 0);
    // --out 让脚本自己写 UTF-8 文件：PowerShell 的 > 重定向会写成 UTF-16，下游读不了
    if (cfg.out) {
      require('fs').writeFileSync(cfg.out, report, 'utf8');
      console.log('written: ' + cfg.out);
    } else {
      console.log(report);
    }
  }
}

main();
