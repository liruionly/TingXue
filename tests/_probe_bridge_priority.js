/**
 * 桥接服务"音源优先级"单元探针（node，无网络、不起服务）。
 *
 * 断言三件事（§2026-09-23）：
 *   1. 「秒连加分」：同一平台上，成功耗时短的音源排前面；
 *   2. **按 (平台 × 音源) 分别记账**：A 在酷我上快、B 在网易上快 → 两个平台的排序各自成立，
 *      互不影响（这是用户明确指出的点：各源对各平台的支持与速度不同，不能一个全局排名）；
 *   3. 「失败冷却」同样按平台记账；preferred 仍然无条件最前。
 *   4. numEnv 对非法/越界环境变量的兜底（原来 NaN 会导致"一个 worker 都不起"）。
 *   5. §8.180：`order` 的**动作维度**（url/lyric/pic 各排各的）—— 旧格式迁移要**幂等**、
 *      `manualRank`/`effCost` 按动作独立、快照的 `byAction` 三套齐全且 `platforms` 向后兼容。
 *
 * 运行：<内置 node> tests\_probe_bridge_priority.js
 */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');

process.env.LX_ANTI_PIRACY_HEAD = '0';   // 关掉 HEAD 探测，免得对着假地址做真实网络请求
process.env.LX_BRIDGE_LOG = '0';         // 安静跑，不往 stderr 刷诊断行
delete process.env.LX_SAMEURL_STRIKES;   // 用**默认**阈值（3），别被外部环境变量带偏
// ⚠ 人工优先级配置指向**临时文件**：不覆盖的话，探针会写到用户真实的
// `tools/lx-source-bridge/sources/_priority.json` 上，把他的手动顺序改掉。
const TMP_PRIO = path.join(os.tmpdir(), `tx_probe_priority_${process.pid}.json`);
process.env.LX_PRIORITY_FILE = TMP_PRIO;

const SERVER = path.join(__dirname, '..', 'tools', 'lx-source-bridge', 'server.js');
const S = require(SERVER);

const PASS = [], FAIL = [];
function ck(cond, msg) {
  (cond ? PASS : FAIL).push(msg);
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 假音源：只实现 resolveUrl/resolveLyric 需要的最小接口；call 固定延迟后返回假直链 */
function mk(name, ms, platforms = ['kw', 'wy']) {
  const sources = {};
  for (const p of platforms) sources[p] = { qualitys: ['128k'] };
  return {
    name,
    file: name + '.js',
    ok: true,
    sources,
    host: {
      call: async () => {
        await sleep(ms);
        return 'http://fake.local/' + name + '.mp3';
      },
    },
  };
}

const order = (arr) => arr.map((s) => s.name).join(',');

console.log('='.repeat(78));
console.log('桥接音源优先级探针');
console.log('='.repeat(78));

// ---------------------------------------------- A 「秒连加分」：同一平台内按耗时升序
console.log('\n[A] 秒连加分（同平台按耗时升序）');
S._srcLatency.clear();
S._cooldownUntil.clear();
S.noteLatency('url', 'kw', 'fast', 100);
S.noteLatency('url', 'kw', 'slow', 3000);
{
  const fast = mk('fast', 1), slow = mk('slow', 1), unknown = mk('unknown', 1);
  const list = [unknown, slow, fast];
  S.sortBySpeed(list, 'url', 'kw', '', Date.now());
  ck(order(list) === 'fast,unknown,slow',
    `A1. kw 上：快源 → 无记录(中性先验 1500ms) → 慢源（实际 ${order(list)}）`);
}
{
  const fast = mk('fast', 1), slow = mk('slow', 1), unknown = mk('unknown', 1);
  const list = [unknown, slow, fast];
  S.sortBySpeed(list, 'url', 'wy', '', Date.now());
  ck(order(list) === 'unknown,slow,fast',
    `A2. wy 上无记录 → 彼此相等，保持原顺序，不受 kw 排名影响（实际 ${order(list)}）`);
}
{
  // 中性先验的意义：已知很慢的源会被排到"还没记录"的新源之后，新导入的源仍有出头机会
  const slow = mk('slow', 1), fresh = mk('fresh', 1);
  const list = [slow, fresh];
  S.sortBySpeed(list, 'url', 'kw', '', Date.now());
  ck(order(list) === 'fresh,slow',
    `A3. 已知慢源(3000ms) 排在无记录的新源之后（实际 ${order(list)}）`);
}

// ---------------------------------------------- B 平台隔离：同一音源在两个平台上的名次可以相反
console.log('\n[B] 按 (平台 × 音源) 分别记账：两平台名次互不影响');
S._srcLatency.clear();
S._cooldownUntil.clear();
S.noteLatency('url', 'kw', 'alpha', 80);    // alpha 在酷我上快
S.noteLatency('url', 'wy', 'beta', 80);     // beta 在网易上快
{
  const alpha = mk('alpha', 1), beta = mk('beta', 1);
  const kw = [beta, alpha];
  S.sortBySpeed(kw, 'url', 'kw', '', Date.now());
  ck(order(kw) === 'alpha,beta', `B1. kw：alpha(80ms) 在 beta 之前（实际 ${order(kw)}）`);
}
{
  const alpha = mk('alpha', 1), beta = mk('beta', 1);
  const wy = [beta, alpha];
  S.sortBySpeed(wy, 'url', 'wy', '', Date.now());
  ck(order(wy) === 'beta,alpha', `B2. wy：beta(80ms) 在 alpha 之前（实际 ${order(wy)}）`);
}

// ---------------------------------------------- C 失败冷却同样按平台记账
console.log('\n[C] 失败冷却按平台记账');
S._srcLatency.clear();
S._cooldownUntil.clear();
S._cooldownUntil.set(S.cdKey('url', 'kw', 's1'), Date.now() + 60000);   // 只在酷我上冷却
{
  const s1 = mk('s1', 1), s2 = mk('s2', 1);
  const kw = [s1, s2];
  S.sortBySpeed(kw, 'url', 'kw', '', Date.now());
  ck(order(kw) === 's2,s1', `C1. kw：s1 冷却中 → 垫底（实际 ${order(kw)}）`);
}
{
  const s1 = mk('s1', 1), s2 = mk('s2', 1);
  const wy = [s1, s2];
  S.sortBySpeed(wy, 'url', 'wy', '', Date.now());
  ck(order(wy) === 's1,s2', `C2. wy：s1 未冷却 → 不受 kw 冷却牵连（实际 ${order(wy)}）`);
}

// ---------------------------------------------- D preferred 无条件最前（冷却也压不住）
console.log('\n[D] preferred 无条件最前');
S._srcLatency.clear();
S._cooldownUntil.clear();
S._cooldownUntil.set(S.cdKey('url', 'kw', 's1'), Date.now() + 60000);
S._srcLatency.set(S.latKey('url', 'kw', 's1'), 9999);
{
  const s1 = mk('s1', 1), s2 = mk('s2', 1);
  const kw = [s2, s1];
  S.sortBySpeed(kw, 'url', 'kw', 's1', Date.now());
  ck(order(kw) === 's1,s2', `D1. preferred=s1（虽在冷却且最慢）仍在最前（实际 ${order(kw)}）`);
}

// ---------------------------------------------- E 真实走一遍 resolveUrl
console.log('\n[E] resolveUrl 端到端：排序生效并记下耗时');
(async () => {
  S._srcLatency.clear();
  S._cooldownUntil.clear();
  const slow = mk('slow', 300), mid = mk('mid', 120), quick = mk('quick', 20);
  const info = S.buildMusicInfo('kw', '1', { name: 'x' });

  // E1：冷启动（无任何记录）→ 候选彼此相等，按传入顺序试，首个成功者胜出
  const r0 = await S.resolveUrl([slow, mid, quick], 'kw', info, '128k', '', []);
  ck(r0.viaSource === 'slow',
    `E1. 冷启动无记录时按候选顺序试，首个成功者胜出（实际 ${r0.viaSource}）`);
  ck(S.latencyOf('url', 'kw', 'slow') < S.LATENCY_PRIOR_MS,
    `E2. 成功后写入了本平台耗时记录（${S.latencyOf('url', 'kw', 'slow')}ms）`);
  ck(S.latencyOf('url', 'wy', 'slow') === S.LATENCY_PRIOR_MS,
    'E3. 耗时**只**记在本平台（wy 上仍无记录 → 中性先验）');

  // E4：有了"quick/mid 更快"的记录后，优先试最快的那个
  S.noteLatency('url', 'kw', 'quick', 30);
  S.noteLatency('url', 'kw', 'mid', 200);
  const r1 = await S.resolveUrl([slow, mid, quick], 'kw', info, '128k', '', []);
  ck(r1.viaSource === 'quick',
    `E4. 有记录后优先命中"秒连"的 quick（实际 ${r1.viaSource}）`);

  // 失败源被记冷却，且只记在本平台
  S._srcLatency.clear();
  S._cooldownUntil.clear();
  const bad = mk('bad', 1);
  bad.host.call = async () => { throw new Error('boom'); };
  const good = mk('good', 1);
  const r2 = await S.resolveUrl([bad, good], 'kw', info, '128k', '', []);
  ck(r2.viaSource === 'good', `E5. 失败源被跳过、落到可用源（实际 ${r2.viaSource}）`);
  ck((S._cooldownUntil.get(S.cdKey('url', 'kw', 'bad')) || 0) > Date.now(),
    'E6. 失败源在**本平台(kw)** 记了冷却');
  ck(!S._cooldownUntil.has(S.cdKey('url', 'wy', 'bad')),
    'E7. 同一失败源在 **wy** 上没有冷却（失败也是按平台记账的）');

  // -------------------------------------------- F numEnv 兜底
  console.log('\n[F] numEnv：非法/越界环境变量兜底');
  delete process.env.PROBE_UNSET;
  ck(S.numEnv('PROBE_UNSET', 4, 1, 4) === 4, 'F1. 未设置 → 用默认值 4');
  process.env.PROBE_BAD = 'abc';
  ck(S.numEnv('PROBE_BAD', 4, 1, 4) === 4,
    'F2. 非数字 "abc" → 回落默认（原来会得到 NaN，导致一个加载 worker 都不起）');
  process.env.PROBE_BIG = '999';
  ck(S.numEnv('PROBE_BIG', 4, 1, 4) === 4, 'F3. 越界 999 → 夹到上限 4');
  process.env.PROBE_ZERO = '0';
  ck(S.numEnv('PROBE_ZERO', 4, 1, 4) === 4, 'F4. 0 → 回落默认');
  process.env.PROBE_OK = '2';
  ck(S.numEnv('PROBE_OK', 4, 1, 4) === 2, 'F5. 合法值 2 → 原样采用');
  process.env.PROBE_FRAC = '0.4';
  ck(S.numEnv('PROBE_FRAC', 0.4, 0.05, 1) === 0.4, 'F6. 小数（耗时平滑系数）可用');

  // -------------------------------------------- G 人工顺序 = 加权，不是硬覆盖
  console.log('\n[G] 人工优先级：手动顺序是「加权」不是硬覆盖（用户口径）');
  const gA = mk('A', 300), gB = mk('B', 300), gC = mk('C', 300);
  S._prio.order = {}; S._prio.disabled = {}; S._prio.flags = {};
  S._srcLatency.clear(); S._cooldownUntil.clear();
  S.noteLatency('url', 'kw', 'A', 300);
  S.noteLatency('url', 'kw', 'B', 300);
  S.noteLatency('url', 'kw', 'C', 300);
  // §8.180：人工顺序改成 `{动作: {平台: […]}}` 了（本段验的是**取址**那张表）
  S._prio.order = { url: { kw: ['C', 'B', 'A'] } };  // 用户手动排：C 第一
  const g1 = [gA, gB, gC];
  S.sortBySpeed(g1, 'url', 'kw', '', Date.now());
  ck(order(g1) === 'C,B,A', `G1. 耗时相近 → 完全按手动顺序（${order(g1)}）`);
  ck(S.effCost('url', 'kw', 'C') < S.latencyOf('url', 'kw', 'C'),
    'G2. 加权作用在"有效耗时"上（第 1 名比实测耗时小）');
  S.noteLatency('url', 'kw', 'C', 5000);            // 用户排第一的那个源变慢了
  const g2 = [gA, gB, gC];
  S.sortBySpeed(g2, 'url', 'kw', '', Date.now());
  ck(order(g2) === 'B,A,C',
    `G3. 它明显变慢后自动被换到队尾（用户："延迟大了可以自动用其他的替换"）：${order(g2)}`);
  S._prio.order = {};
  S._srcLatency.clear();

  // -------------------------------------------- H 按平台禁用
  console.log('\n[H] 按平台禁用：该平台连兜底都不参与，别的平台不受影响');
  const hBad = mk('bad', 1), hGood = mk('good', 50);
  S._prio.order = {}; S._prio.flags = {}; S._prio.disabled = { kw: ['bad'] };
  S._srcLatency.clear(); S._cooldownUntil.clear();
  const hInfo = S.buildMusicInfo('kw', '123', { name: 'x' });
  const h1 = await S.resolveUrl([hBad, hGood], 'kw', hInfo, '128k', '', []);
  ck(h1.viaSource === 'good', `H1. kw 上不尝试被禁用的源（命中 ${h1.viaSource}）`);
  const h2 = await S.resolveUrl([hBad, hGood], 'wy', hInfo, '128k', '', []);
  ck(h2.viaSource === 'bad',
    `H2. wy 不受影响（禁用是**按平台**记的，快源照常命中 ${h2.viaSource}）`);
  let hErr = null;
  try { await S.resolveUrl([hBad], 'kw', hInfo, '128k', '', []); } catch (e) { hErr = e.message; }
  ck(!!hErr && /没有可用音源/.test(hErr),
    `H3. 该平台全被禁用时明确报"没有可用音源"（不是静默失败）：${hErr}`);
  S._prio.disabled = {};

  // -------------------------------------------- I 标红垫底、不受加权抬升
  console.log('\n[I] 标红（同址源）：永远垫底，且不受手动加权抬升');
  const iA = mk('A', 300), iB = mk('B', 300), iC = mk('C', 300);
  S._prio.order = { url: { kw: ['C', 'B', 'A'] } };  // 就算用户把标红的 C 排第一
  S._prio.flags = { 'kw\u0000C': { ids: ['1', '2', '3'], hits: 3, ts: Date.now() } };
  const i1 = [iA, iB, iC];
  S.sortBySpeed(i1, 'url', 'kw', '', Date.now());
  ck(order(i1) === 'B,A,C', `I1. 标红源垫底（用户把它排第一也没用）：${order(i1)}`);
  S._prio.flags = {};
  const i2 = [iA, iB, iC];
  S.sortBySpeed(i2, 'url', 'kw', '', Date.now());
  ck(order(i2) === 'C,B,A', `I2. 反向验证：去掉标红后手动顺序立刻生效（${order(i2)}）`);

  // -------------------------------------------- J 同址检测
  console.log('\n[J] 同址检测：同源 + 不同歌曲 + 同一条直链');
  S._prio.flags = {}; S._sameUrlSeen.clear();
  if (fs.existsSync(TMP_PRIO)) fs.unlinkSync(TMP_PRIO);
  const SAME = 'http://same.local/hit.mp3';
  S.checkSameUrl('kw', 'X', 'id1', SAME);
  ck(!S.isSrcFlagged('kw', 'X'), 'J1. 第 1 首不标（"不同歌曲"至少要够阈值）');
  S.checkSameUrl('kw', 'X', 'id1', SAME);
  ck(!S.isSrcFlagged('kw', 'X'), 'J2. 同一首歌重复解析不算（不是"不同歌曲同链"）');
  S.checkSameUrl('kw', 'X', 'id2', SAME);
  ck(!S.isSrcFlagged('kw', 'X'),
     `J3. 第 2 首仍不标（阈值 SAMEURL_STRIKES=${S.SAMEURL_STRIKES}，用户从 2 调到 3）`);
  S.checkSameUrl('kw', 'X', 'id3', SAME);
  ck(S.isSrcFlagged('kw', 'X'), 'J3b. 第 3 首**不同的歌**仍是同一条直链 → 标红');
  ck(fs.existsSync(TMP_PRIO), 'J4. 标红结论落盘（跨会话保留，不是只在内存里）');
  const jFile = JSON.parse(fs.readFileSync(TMP_PRIO, 'utf8'));
  ck(!!(jFile.flags && jFile.flags['kw\u0000X']),
    'J5. 落盘内容里有这条标红记录（含歌曲 ID 清单）');
  S.checkSameUrl('kw', 'Y', 'a', SAME);
  S.checkSameUrl('kw', 'Y', 'b', 'http://other.local/z.mp3');
  S.checkSameUrl('kw', 'Y', 'c', 'http://other.local/z.mp3');
  ck(!S.isSrcFlagged('kw', 'Y'),
    'J6. 直链中途变了 → 计数重来，不标（判据是"同一条链"，避免误伤正常的换链行为）');
  S._prio.flags = {};
  S.loadPriority();
  ck(S.isSrcFlagged('kw', 'X'), 'J7. loadPriority 能读回来（重启后依然垫底）');
  ck(!S.isSrcFlagged('kw', 'Y'), 'J8. 没标红的不会被"顺带"标上');

  // -------------------------------------------- K tryOneSource（取址/检测共用的一步）
  console.log('\n[K] tryOneSource：成功才记耗时；失败/非法不碰冷却表');
  S._srcLatency.clear(); S._cooldownUntil.clear();
  const k1 = await S.tryOneSource(mk('S1', 20), 'kw', hInfo, '128k', 5000);
  ck(k1.ok && String(k1.url).includes('S1') && k1.costMs >= 0,
    `K1. 成功返回直链与耗时（${k1.url}，${k1.costMs}ms）`);
  ck(S._srcLatency.has(S.latKey('url', 'kw', 'S1')), 'K2. 成功 → 记本平台耗时（秒连加分的依据）');
  const kBad = mk('S2', 1);
  kBad.host.call = async () => { throw new Error('boom'); };
  const k2 = await S.tryOneSource(kBad, 'kw', hInfo, '128k', 5000);
  ck(!k2.ok && k2.reason === 'error', `K3. 抛异常 → {ok:false, reason:'error'}（${k2.error}）`);
  ck(!S._cooldownUntil.has(S.cdKey('url', 'kw', 'S2')),
    'K4. **不记冷却** —— 冷却归调用方决定（"检测"试一下不该把源打死）');
  const kBad2 = mk('S3', 1);
  kBad2.host.call = async () => 'not-a-url';
  const k3 = await S.tryOneSource(kBad2, 'kw', hInfo, '128k', 5000);
  ck(!k3.ok && k3.reason === 'illegal', "K5. 非 http 链接 → reason 'illegal'");
  const kNoQ = mk('S4', 1, ['kw']);
  kNoQ.sources.kw.qualitys = [];
  const k4 = await S.tryOneSource(kNoQ, 'kw', hInfo, '128k', 5000);
  ck(!k4.ok && k4.reason === 'noquality', "K6. 该平台无可用音质 → reason 'noquality'");

  // -------------------------------------------- L 快照形状
  console.log('\n[L] /priority 快照的形状');
  const snap = S.prioritySnapshot();
  ck(snap.ok === true && !!snap.platforms && !!snap.env, 'L1. 有 ok / platforms / env');
  ck(['kw', 'wy', 'tx', 'kg'].every((p) => snap.platforms[p]
    && Array.isArray(snap.platforms[p].rows) && typeof snap.platforms[p].label === 'string'),
    'L2. 四个平台都在、rows 是数组、带中文标签');
  ck(snap.env.manualBonusMs > 0 && snap.env.sameUrlStrikes === 3,
    `L3. env 带上加权参数（bonus=${snap.env.manualBonusMs}ms、`
    + `标红阈值=${snap.env.sameUrlStrikes}（用户定的默认 3）、冷却=${snap.env.cooldownMs}ms）`);

  // -------------------------------------------- M 同址检测必须**走真实链路**
  // 这一段是补的回归：曾经有个致命 bug —— `tryOneSource` 里取的是 `musicInfo.id`，
  // 而 ID_FIELD 里只有 wy 的字段叫 id（kw/tx=songmid、kg=hash、mg=copyrightId），
  // 于是**除网易云外**的同址检测恒被跳过。老用例 [J] 是**直接**调 `checkSameUrl`，
  // 恰好绕过了"取 ID"这一步，所以测试全绿、线上全瞎。
  // 这里**只经 resolveUrl**（真实入口），四个平台各验一遍。
  console.log('\n[M] 同址检测走真实链路（按 ID_FIELD 取平台专属 ID）');
  for (const pl of ['kw', 'tx', 'kg', 'wy']) {
    S._prio.flags = {}; S._sameUrlSeen.clear();
    S._srcLatency.clear(); S._cooldownUntil.clear();
    if (fs.existsSync(TMP_PRIO)) fs.unlinkSync(TMP_PRIO);
    // 假源：对任何歌曲都返回同一条直链（正是"毒链"的样子）
    const poison = mk(`poison-${pl}`, 1, [pl]);
    // 第 1、2 首：不足阈值（默认 3）→ 不该标红
    await S.resolveUrl([poison], pl, S.buildMusicInfo(pl, 'SONG-A', { name: 'a' }),
      '128k', '', []);
    ck(!S.isSrcFlagged(pl, poison.name),
      `M-${pl}1. 第 1 首不标红（ID 取自 ID_FIELD.${pl}=${S.ID_FIELD[pl]}）`);
    await S.resolveUrl([poison], pl, S.buildMusicInfo(pl, 'SONG-B', { name: 'b' }),
      '128k', '', []);
    ck(!S.isSrcFlagged(pl, poison.name),
      `M-${pl}2. 第 2 首仍不标红（阈值 ${S.SAMEURL_STRIKES} 首，用户从 2 调到 3）`);
    // 第 3 首：够阈值 → 必须标红（**这一条正是线上失效的那条**）
    await S.resolveUrl([poison], pl, S.buildMusicInfo(pl, 'SONG-C', { name: 'c' }),
      '128k', '', []);
    ck(S.isSrcFlagged(pl, poison.name),
      `M-${pl}3. 第 3 首不同歌仍同链 → 标红（这正是线上失效的那条）`);
  }
  // 标红后：同平台该源垫底（但有 preferred 时除外，这里不加 preferred）
  S._prio.flags = {}; S._sameUrlSeen.clear();
  S._prio.flags['kw\u0000P'] = { ids: ['a', 'b', 'c'], hits: 3, ts: Date.now() };
  S._srcLatency.clear(); S._cooldownUntil.clear();
  S.noteLatency('url', 'kw', 'P', 50);            // 让 P 在"速度"上最快
  const cleanS = mk('CLEAN', 1, ['kw']);
  const flaggedS = mk('P', 1, ['kw']);
  const mm = [cleanS, flaggedS];
  S.sortBySpeed(mm, 'url', 'kw', '', Date.now());
  ck(order(mm) === 'CLEAN,P',
    `M5. 标红项即便最快也垫底（实际 ${order(mm)}）`);

  // ============================================ §8.136③（用户 2026-09-24）坏链表
  console.log('\n[N] 坏链表：连续失败够 5 次 → 第一轮不试，全败才补上（第二轮）+ 成功即恢复');

  /** 假音源（歌词用）：`ok` 决定它"能不能连上"。 */
  function mkL(name, { ok = true, ms = 1, lrc = true } = {}) {
    return {
      name,
      file: name + '.js',
      ok: true,
      sources: { kw: { qualitys: ['128k'], actions: ['lyric'] } },
      host: {
        call: async () => {
          await sleep(ms);
          if (!ok) throw new Error('fake timeout');
          return { lyric: lrc ? '[00:01.00]假歌词' : '纯文本没有时间轴' };
        },
      },
    };
  }
  const failTimes = (scope, pl, name, n) => { for (let i = 0; i < n; i++) S.noteSrcFail(scope, pl, name); };

  ck(S.BAD_STRIKES === 5, `N1. 阈值 = 5（用户把"随口说的 10"收到 5），实际 ${S.BAD_STRIKES}`);

  // §2026-09-25（改造一）：坏链账本按动作记账，本节用**取址(url)**维度（快照展示的也是 url 口径）
  S._prio.bad = {};
  failTimes('url', 'kw', 'B1', 4);
  ck(!S.isSrcBad('url', 'kw', 'B1') && Number(S._prio.bad['url\u0000kw\u0000B1'].fails) === 4,
    `N2. 失败 4 次**还没**进坏链（fails=${S._prio.bad['url\u0000kw\u0000B1'].fails}）`);
  failTimes('url', 'kw', 'B1', 1);
  ck(S.isSrcBad('url', 'kw', 'B1'), 'N3. 第 5 次失败 → 进坏链');
  // 快照的行里也必须带上坏链状态（界面要显示"连续失败 N 次 → 第一轮不试"）。
  // `prioritySnapshot` 只列**真实加载到的**音源，所以这里临时塞一个假音源进去。
  S._sources.push({ name: 'B1', ok: true, sources: { kw: { qualitys: ['128k'] } } });
  const _snap = S.prioritySnapshot();
  const rowB1 = _snap.platforms.kw.rows.find((r) => r.name === 'B1') || {};
  ck(_snap.env.badStrikes === 5 && rowB1.bad === true && Number(rowB1.fails) === 5,
    `N4. 快照 env 与行都带上坏链状态（badStrikes=${_snap.env.badStrikes} / bad=${rowB1.bad} / fails=${rowB1.fails}）`);
  S._sources.pop();

  S.noteSrcOk('url', 'kw', 'B1');
  ck(!S.isSrcBad('url', 'kw', 'B1') && !S._prio.bad['url\u0000kw\u0000B1'],
    'N5. 成功 1 次 → **立刻移出**坏链表（账本条目也删掉）');
  S.noteSrcOk('url', 'kw', '从没记过的源');
  ck(!S._prio.bad['url\u0000kw\u0000从没记过的源'],
    'N5b. 对没账目的源 noteSrcOk 是 no-op（不无中生有）');

  S._prio.bad = {};
  failTimes('url', 'kw', 'B', 5);
  const _sp = S.splitByBad('url', 'kw', [{ name: 'A' }, { name: 'B' }, { name: 'C' }]);
  ck(order(_sp.good) === 'A,C' && order(_sp.bad) === 'B',
    `N6. splitByBad 分两堆且**保持原顺序**（活跃 ${order(_sp.good)} / 坏链 ${order(_sp.bad)}）`);

  // N7（走**真实** resolveLyric）：坏链哪怕排第一，也要等活跃源全败后才被试 —— 两轮次的核心证据
  S._prio.bad = {};
  failTimes('lyric', 'kw', 'FAST-BAD', 5);
  S.noteLatency('lyric', 'kw', 'FAST-BAD', 10);      // 它最快 → 平铺排序时它会排第一
  const _r7 = await S.resolveLyric([mkL('FAST-BAD'), mkL('GOOD', { ok: false })],
                                   'kw', { id: 'x' }, '');
  const _ord7 = (_r7.tried || []).map((t) => t.source);
  ck(_ord7[0] === 'GOOD' && _r7.viaSource === 'FAST-BAD',
    `N7. 坏链虽**最快**，仍先试活跃源、全败后才补它（tried=${JSON.stringify(_ord7)}，命中 ${_r7.viaSource}）`);
  ck(!S.isSrcBad('lyric', 'kw', 'FAST-BAD'),
    'N7b. 它这次成功了 → **立刻恢复**（用户："手动搜索如果坏链搜索成功了，也应加入正常列表"）');

  // N8：第一轮就成功 → 坏链**一次都不试**
  S._prio.bad = {};
  failTimes('lyric', 'kw', 'BAD2', 5);
  S.noteLatency('lyric', 'kw', 'BAD2', 10);
  const _r8 = await S.resolveLyric([mkL('BAD2'), mkL('GOOD2')], 'kw', { id: 'x' }, '');
  const _ord8 = (_r8.tried || []).map((t) => t.source);
  ck(_r8.viaSource === 'GOOD2' && !_ord8.includes('BAD2'),
    `N8. 第一轮成功 → 坏链**一次都没试**（命中 ${_r8.viaSource}，tried=${JSON.stringify(_ord8)}）`);

  // N9：真实链路的失败**自动**进账本（不是只有手动调 noteSrcFail 才算）
  S._prio.bad = {};
  await S.resolveLyric([mkL('F9', { ok: false })], 'kw', { id: 'x' }, '');
  const _e9 = S._prio.bad['lyric\u0000kw\u0000F9'] || {};
  ck(Number(_e9.fails || 0) === 1,
    `N9. 真实取词失败 → 自动记账（fails=${_e9.fails}）`);

  // N10/N11：§8.140「清理坏链接记录」按钮的后端 —— 按平台清 / 传 'all' 全清
  S._prio.bad = {};
  failTimes('url', 'kw', 'RB1', 5);
  failTimes('url', 'wy', 'RB2', 5);
  S.clearBad('kw');
  ck(!S.isSrcBad('url', 'kw', 'RB1') && S.isSrcBad('url', 'wy', 'RB2'),
    'N10. `clearBad(平台)` 只清该平台（kw 清了、wy 还在）');
  failTimes('url', 'kw', 'RB1', 5);
  S.clearBad('all');
  ck(Object.keys(S._prio.bad).length === 0,
    `N11. \`clearBad('all')\` 全清（剩 ${Object.keys(S._prio.bad).length} 条）`);

  // ============================================ §2026-09-25（改造一/二）动作维度 + 全量模式
  console.log('\n[O] 动作维度隔离 / 旧键迁移幂等 / /lyric 全量模式');

  // O1 动作隔离：取址(url) 失败**不再**误伤取词(lyric) —— 这正是改造一修掉的真 bug；反向亦然。
  S._prio.bad = {};
  failTimes('url', 'kw', 's1', S.BAD_STRIKES);
  ck(S.isSrcBad('url', 'kw', 's1') === true && S.isSrcBad('lyric', 'kw', 's1') === false,
    'O1a. 取址连败进坏链，但**取词不受牵连**（同源同名、动作维度隔离）');
  failTimes('lyric', 'kw', 's2', S.BAD_STRIKES);
  ck(S.isSrcBad('lyric', 'kw', 's2') === true && S.isSrcBad('url', 'kw', 's2') === false,
    'O1b. 反向亦然：取词坏链不会把取址也判坏');
  ck(!!S._prio.bad['url\u0000kw\u0000s1'] && !!S._prio.bad['lyric\u0000kw\u0000s2'],
    'O1c. 账本键是「动作\\u0000平台\\u0000源」三段式（不再是旧的「平台\\u0000源」）');

  // O2 旧键迁移幂等：把含旧键 bad 的账本走一遍**真实加载路径**（loadPriority 读 TMP_PRIO）。
  const _oldTs = Date.now() - 12345;
  fs.writeFileSync(TMP_PRIO, JSON.stringify({ bad: { 'kw\u0000OLD': { fails: 7, ts: _oldTs } } }), 'utf8');
  S.loadPriority();
  ck(!!S._prio.bad['url\u0000kw\u0000OLD'] && !S._prio.bad['kw\u0000OLD'],
    'O2a. 旧键 `kw\\u0000OLD` 加载后迁成 `url\\u0000kw\\u0000OLD`');
  ck(Number(S._prio.bad['url\u0000kw\u0000OLD'].fails) === 7
    && Number(S._prio.bad['url\u0000kw\u0000OLD'].ts) === _oldTs,
    `O2b. 迁移不丢字段（fails=${S._prio.bad['url\u0000kw\u0000OLD'].fails}、ts 原样保留）`);
  S.savePriority();
  S.loadPriority();
  ck(!Object.keys(S._prio.bad).some((k) => k.startsWith('url\u0000url\u0000')),
    'O2c. 再次保存→加载**不出现双前缀** `url\\u0000url\\u0000…`（幂等）');
  ck(Number((S._prio.bad['url\u0000kw\u0000OLD'] || {}).fails) === 7,
    'O2d. 二次加载 fails 未被重复累加（仍是 7）');
  const _mig1 = S.migrateBadLedger({
    'kw\u0000X': { fails: 2, ts: 5 },          // 旧键 → 加 url 前缀
    'lyric\u0000kw\u0000Y': { fails: 3, ts: 6 }, // 新键 → 原样保留
  });
  const _mig2 = S.migrateBadLedger(_mig1);
  ck(JSON.stringify(_mig1) === JSON.stringify(_mig2)
    && !!_mig1['url\u0000kw\u0000X'] && !!_mig1['lyric\u0000kw\u0000Y'],
    'O2e. migrateBadLedger 幂等：旧键加前缀、已带动作的键原样保留，二次迁移不再变');

  // O3 /lyric 全量模式。说明：`full:true` 是 **HTTP 层**在返回体上加的（见 server.js 的
  // `if (full) out.full = true`），`resolveLyric` 的返回体本身不带该字段；离线探针不便起服务
  // 驱动 `/lyric` 路由，故按任务允许的退路**直接驱动 resolveLyric / sortBySpeed** 验 full 行为。
  S._prio.bad = {}; S._prio.flags = {};
  const _cap = S.LYRIC_MAX_SOURCES;
  const _many = [];
  for (let i = 0; i < _cap; i++) _many.push(mkL('cap-' + i, { ok: false }));
  _many.push(mkL('cap-late'));                      // 第 _cap+1 个源才连通
  S._srcLatency.clear(); S._cooldownUntil.clear();
  const _rNon = await S.resolveLyric(_many, 'kw', { id: 'x' }, '', false);
  ck(!_rNon.viaSource && (_rNon.tried || []).length === _cap,
    `O3a. 非 full：只试 LYRIC_MAX_SOURCES=${_cap} 个源，第 ${_cap + 1} 个没轮到（tried=${(_rNon.tried || []).length}）`);
  S._prio.bad = {};
  S._srcLatency.clear(); S._cooldownUntil.clear();
  const _rFull = await S.resolveLyric(_many, 'kw', { id: 'x' }, '', true);
  ck(_rFull.viaSource === 'cap-late',
    `O3b. full：放开源数上限 → 命中第 ${_cap + 1} 个源（${_rFull.viaSource}）`);
  ck(!('full' in _rNon) && !('full' in _rFull),
    'O3c. 上述返回体都不带 full 字段 —— 印证 `full:true` 由 HTTP 层标注（离线探针只验到内部函数）');

  // O3d/O3e：full 跳过**明确坏链**，但**不因冷却剔除**正常源。
  S._prio.bad = {};
  failTimes('lyric', 'kw', 'explicitBad', S.BAD_STRIKES);
  S._srcLatency.clear(); S._cooldownUntil.clear();
  S.noteLatency('lyric', 'kw', 'explicitBad', 1);  // 最快 → 若没被跳过会排第一
  S.noteLatency('lyric', 'kw', 'cooledGood', 9999);
  S._cooldownUntil.set(S.cdKey('lyric', 'kw', 'cooledGood'), Date.now() + 60000);
  const _rSkip = await S.resolveLyric([mkL('explicitBad'), mkL('cooledGood')],
    'kw', { id: 'x' }, '', true);
  ck(_rSkip.viaSource === 'cooledGood',
    `O3d. full：冷却中的正常源**仍被试到**（不被冷却剔除），命中 ${_rSkip.viaSource}`);
  ck(!(_rSkip.tried || []).some((t) => t.source === 'explicitBad'),
    'O3e. full：明确坏链（连败 ≥ BAD_STRIKES）一次都没被试');

  // O3f/O3g：full 用的 `ignoreCooldown=true` 排序开关（对照非 full）。
  S._prio.bad = {}; S._prio.flags = {};
  S._srcLatency.clear(); S._cooldownUntil.clear();
  S.noteLatency('lyric', 'kw', 'C1', 10);          // C1 最快
  S._cooldownUntil.set(S.cdKey('lyric', 'kw', 'C1'), Date.now() + 60000);
  {
    const a = [mk('C2', 1, ['kw']), mk('C1', 1, ['kw'])];
    S.sortBySpeed(a, 'lyric', 'kw', '', Date.now(), null, true);
    ck(order(a) === 'C1,C2',
      `O3f. full 排序 ignoreCooldown=true → 最快的 C1 不被冷却垫底（${order(a)}）`);
  }
  {
    const a = [mk('C2', 1, ['kw']), mk('C1', 1, ['kw'])];
    S.sortBySpeed(a, 'lyric', 'kw', '', Date.now());
    ck(order(a) === 'C2,C1',
      `O3g. 非 full（默认）→ 冷却中的 C1 垫底，作对照（${order(a)}）`);
  }

  // ================================================================ [P] §8.180
  // 「音源优先级管理」加「歌词源」「封面源」页签 ⇒ 人工顺序也**按动作分开排**。
  console.log('\n[P] §8.180 order 的动作维度（url / lyric / pic 各排各的）');

  // P1~P4：旧格式迁移（判别 / 幂等 / 混装）
  {
    const old = { kw: ['A', 'B'], wy: ['B', 'A'] };
    const m1 = S.migrateOrder(old);
    ck(JSON.stringify(m1) === JSON.stringify({ url: { kw: ['A', 'B'], wy: ['B', 'A'] } }),
      `P1. 旧 \`{平台:[…]}\` → \`{url:{平台:[…]}}\`（${JSON.stringify(m1)}）`);
    ck(JSON.stringify(S.migrateOrder(m1)) === JSON.stringify(m1),
      'P2. ★ **幂等**：迁过的再迁一次不变（判别靠"顶层键不是动作名"）');
    const m2 = S.migrateOrder({ lyric: { kw: ['L1'] }, kg: ['K1'] });
    ck(JSON.stringify(m2.lyric) === JSON.stringify({ kw: ['L1'] })
       && !!m2.url && m2.url.kg[0] === 'K1',
      `P3. 混装（新格式 + 旧格式）两种都保住（${JSON.stringify(m2)}）`);
    ck(Object.keys(S.migrateOrder({ kw: ['A'] })).join(',') === 'url',
      'P4. 只有旧格式时**不会凭空生出** lyric/pic 空壳（否则 UI 会误判"手动模式"）');
  }

  // P5~P7：manualRank / effCost 按动作独立
  {
    S._prio.order = { url: { kw: ['A', 'B'] }, lyric: { kw: ['B', 'A'] } };
    ck(S.manualRank('url', 'kw', 'A') === 0 && S.manualRank('lyric', 'kw', 'A') === 1,
      'P5. ★ `manualRank` 按动作独立（url 里 A 排第 1、lyric 里 A 排第 2）');
    ck(S.manualRank('pic', 'kw', 'A') === null, 'P6. 没排过的动作 → null（不串味）');
    S._srcLatency.clear();
    for (const sc of ['url', 'lyric']) {
      S.noteLatency(sc, 'kw', 'A', 100); S.noteLatency(sc, 'kw', 'B', 100);
    }
    const cu = S.effCost('url', 'kw', 'A'), cl = S.effCost('lyric', 'kw', 'A');
    ck(cu < cl, `P7. ★ \`effCost\` 的手动加权**只在本动作生效**（url A=${cu} < lyric A=${cl}）`);
    S._srcLatency.clear();
    S._prio.order = {};
  }

  // P8~P12：快照 byAction（+ 向后兼容 + declares）
  {
    S._prio.order = { lyric: { kw: ['A'] } };
    S._prio.bad = {}; S._prio.flags = {}; S._prio.disabled = {};
    S._sources.length = 0;
    S._sources.push({ name: 'A', ok: true, file: 'A.js',
      sources: { kw: { qualitys: ['128k'], actions: ['lyric'] } } });
    S._sources.push({ name: 'B', ok: true, file: 'B.js',
      sources: { kw: { qualitys: ['128k'], actions: ['url'] } } });
    const snap = S.prioritySnapshot();
    ck(!!snap.byAction && !!snap.byAction.url && !!snap.byAction.lyric && !!snap.byAction.pic,
      'P8. ★ 快照多了 `byAction`（url / lyric / pic 三套）');
    ck(snap.platforms === snap.byAction.url,
      'P9. ★ **向后兼容**：顶层 `platforms` 就是 `byAction.url`（老消费者口径不变）');
    const lr = snap.byAction.lyric.kw, ur = snap.byAction.url.kw;
    ck(lr.manual === true && ur.manual === false,
      `P10. ★ 「手动模式」判据按动作分开（lyric.manual=${lr.manual}、url.manual=${ur.manual}）`);
    ck(lr.rows.length && lr.rows[0].name === 'A',
      `P11. ★ 歌词页把手动排过的 A 放第一（${lr.rows.map((r) => r.name).join(',')}）`);
    const dA = lr.rows.find((r) => r.name === 'A') || {};
    const dB = lr.rows.find((r) => r.name === 'B') || {};
    ck(dA.declares === true && dB.declares === false,
      `P12. ★ \`declares\` 如实反映"该源声明支持这个动作"（A=${dA.declares} B=${dB.declares}）`);
    S._sources.length = 0;
    S._prio.order = {}; S._prio.disabled = {}; S._prio.flags = {};
  }

  // Q1~Q4：探针/初评选歌跳过"测试音乐/试听片段"（几秒的那种）
  {
    const short = { id: 's', name: '测试音乐', duration: 5000 };
    const full = { id: 'f', name: '正常歌', duration: 240000 };
    const unknown = { id: 'u', name: '时长未知', duration: 0 };
    ck(S.pickProbeSong([short, full]) === full,
      'Q1. ★ 跳过几秒的测试音乐，选正常时长');
    ck(S.pickProbeSong([short, unknown]) === unknown,
      'Q2. 没有正常时长时优先选「时长未知」，不选已知短歌');
    ck(S.pickProbeSong([short]) === short,
      'Q3. 整页都是短歌 → 退回第一条（不至于没有探针歌）');
    ck(S.pickProbeSong([]) === null, 'Q4. 空列表 → null');
  }

  S._prio.bad = {};        // 收尾：别把 [N]/[O] 的状态留给以后
  S._prio.ts = 0;
  try { fs.unlinkSync(TMP_PRIO); } catch (e) { /* 清掉临时配置 */ }

  console.log('\n' + '='.repeat(78));
  console.log(`结果：PASS ${PASS.length} / 共 ${PASS.length + FAIL.length}`);
  for (const f of FAIL) console.log('  ✗ ' + f);
  console.log('='.repeat(78));
  process.exit(FAIL.length ? 1 : 0);
})();
