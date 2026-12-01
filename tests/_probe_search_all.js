/**
 * 「聚合搜索」单元探针（node，**无网络、不起服务**）—— §2026-09-23 用户："洛雪还有个聚合，那是啥？"
 *
 * 断言的是 `search.js::searchMulti()` 的合并规则（与洛雪 lx-music-desktop v2.12.6 对齐）：
 *   1. **按平台顺序拼接**（`SEARCHERS` 的键序 = 下拉里平台的排列）；
 *   2. **平台内按 id 去重、跨平台保留** —— 这是"同一首歌好几行"的由来，也正是它点歌快的根本；
 *   3. **单平台失败不影响其它平台**（洛雪那边也是 `.catch()` 成空结果）；
 *   4. `byPlatform` 如实回报各平台各贡献了几条；
 *   5. **相关性分层**：曲名含关键词的排前面，同层内保持平台顺序（稳定排序）。
 *
 * ⚠ 打桩方式：`SEARCHERS` 是模块级常量对象，`searchMulti` 闭包读的就是它 ——
 * 所以直接替换它的**属性**即可生效（不需要动网络）；跑完必须还原（本仓库约定）。
 *
 * 运行：<内置 node> tests\_probe_search_all.js
 */
'use strict';

process.env.LX_ANTI_PIRACY_HEAD = '0';
process.env.LX_BRIDGE_LOG = '0';

const path = require('path');
const SEARCH = path.join(__dirname, '..', 'tools', 'lx-source-bridge', 'search.js');
const sv = require(SEARCH);
const { searchMulti, search, SEARCHERS } = sv;

const PASS = [], FAIL = [];
function ck(cond, msg, extra = '') {
  (cond ? PASS : FAIL).push(msg);
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg + (cond || !extra ? '' : `  [${extra}]`));
}

const song = (platform, id, name, artist = '某歌手') => ({
  platform, id: String(id), name, artist, album: '', duration: 200000,
  qualitys: ['320k'],
});

const names = (list) => list.map((s) => `${s.platform}:${s.name}`).join(' | ');

console.log('='.repeat(78));
console.log(`聚合搜索探针  node ${process.version}`);
console.log(`平台顺序（SEARCHERS 键序）：${Object.keys(SEARCHERS).join(' / ')}`);
console.log('='.repeat(78));

const ORIG = {};
for (const k of Object.keys(SEARCHERS)) ORIG[k] = SEARCHERS[k];

function stub(map) {
  // 未列出的平台 → 返回空（而不是走真网络）
  for (const k of Object.keys(SEARCHERS)) {
    const v = map[k];
    // 统一包成 async：这样传同步数组或 async 函数都行，且抛错会变成 rejected promise
    SEARCHERS[k] = async () => (typeof v === 'function' ? await v() : (Array.isArray(v) ? v : []));
  }
}

(async () => {
  // ---------------------------------------------------------------- A 合并顺序
  console.log('\n[A] 按平台顺序拼接（不是按返回快慢）');
  stub({
    kw: [song('kw', 1, '笑纳'), song('kw', 2, '笑纳 (DJ版)')],
    wy: [song('wy', 11, '笑纳')],
    kg: [song('kg', 21, '笑纳')],
    tx: [song('tx', 31, '笑纳')],
  });
  let r = await searchMulti('笑纳', 30, 1);
  ck(r.songs.length === 5, `A1. 四条链共 5 条都在（${r.songs.length}）`);
  // 平台顺序由 `SEARCHERS` 键序决定（§2026-09-23 第 2 轮改成 酷狗→网易→酷我→腾讯）
  ck(r.songs.map((s) => s.platform).join(',') === 'kg,wy,kw,kw,tx',
     `A2. 顺序 = SEARCHERS 键序（${r.songs.map((s) => s.platform).join(',')}）`);
  ck(names(r.songs).includes('kw:笑纳 | kw:笑纳 (DJ版)'),
     `A3. 同一平台内的多条保持原顺序（${names(r.songs)}）`);
  ck(r.byPlatform.kw === 2 && r.byPlatform.wy === 1
     && r.byPlatform.kg === 1 && r.byPlatform.tx === 1,
     `A4. byPlatform 如实回报（${JSON.stringify(r.byPlatform)}）`);

  // ---------------------------------------------------------------- B 去重规则
  console.log('\n[B] 平台内按 id 去重 / 跨平台保留');
  stub({
    kw: [song('kw', 7, '笑纳'), song('kw', 7, '笑纳（重复 id，来自同一平台）')],
    wy: [song('wy', 7, '笑纳')],       // ← 与 kw 的 id 相同，但是另一个平台
  });
  r = await searchMulti('笑纳', 30, 1);
  ck(r.songs.length === 2, `B1. 平台内重复 id 被去掉、跨平台同 id 保留（${r.songs.length} 条）`);
  ck(r.songs[0].name === '笑纳', `B2. 平台内去重留的是**先出现**的那条（${r.songs[0].name}）`);
  ck(r.songs.map((s) => s.platform).sort().join(',') === 'kw,wy',
     `B3. 跨平台那份没被误杀（${r.songs.map((s) => s.platform).join(',')}）`);

  // ---------------------------------------------------------------- C 单平台失败
  console.log('\n[C] 单平台失败不拖垮整体');
  stub({
    kw: async () => { throw new Error('酷我搜索失败: timeout'); },
    wy: [song('wy', 11, '笑纳')],
    kg: async () => { throw new Error('酷狗搜索失败'); },
    tx: [song('tx', 31, '笑纳')],
  });
  r = await searchMulti('笑纳', 30, 1);
  ck(r.songs.length === 2, `C1. 两个平台抛错，另两个的结果照样回来（${r.songs.length} 条）`);
  ck(r.songs.map((s) => s.platform).join(',') === 'wy,tx',
     `C2. 只剩成功的平台（${r.songs.map((s) => s.platform).join(',')}）`);
  ck(r.byPlatform.kw === 0 && r.byPlatform.kg === 0,
     `C3. 失败平台在 byPlatform 里记 0（${JSON.stringify(r.byPlatform)}）`);

  // ---------------------------------------------------------------- D 相关性分层
  console.log('\n[D] 曲名含关键词的排前面（粗粒度分层）');
  stub({
    kw: [song('kw', 1, '无关歌 A'), song('kw', 2, '笑纳')],
    wy: [song('wy', 11, '笑纳')],
    kg: [song('kg', 21, '无关歌 B')],
    tx: [],
  });
  r = await searchMulti('笑纳', 30, 1);
  const got = names(r.songs);
  ck(r.songs.slice(0, 2).every((s) => s.name === '笑纳'),
     `D1. 含关键词的两条排最前（${got}）`);
  ck(r.songs.slice(2).every((s) => s.name.startsWith('无关歌')),
     `D2. 不含关键词的沉到后面（${got}）`);
  ck(r.songs[0].platform === 'wy' && r.songs[1].platform === 'kw',
     `D3. 同层内保持平台顺序（${r.songs.map((s) => s.platform).join(',')}）`);

  // ---------------------------------------------------------------- E 空关键词 / 参数
  console.log('\n[E] 边界');
  stub({ kw: [song('kw', 1, '笑纳')] });
  r = await searchMulti('', 30, 1);
  ck(r.songs.length === 1, 'E1. 空关键词不做相关性分层，但结果照样合并（不抛）');
  r = await searchMulti('笑纳', 999, 1);        // 上限 50，不应抛
  ck(r.songs.length === 1, 'E2. 超大 limit 被夹到 50 且不抛');

  // ---------------------------------------------------------------- F 单平台搜索未受影响
  console.log('\n[F] 回归：单平台路径没被改坏');
  const marker = song('kw', 1, '笑纳');
  stub({ kw: () => [marker], wy: [], kg: [], tx: [] });
  const one = await search('kw', '笑纳', 30, 1);
  ck(Array.isArray(one) && one.length === 1 && one[0] === marker,
     'F1. `search(平台)` 仍返回**数组**（老调用方拿到的形状没变）');
  let threw = false;
  try { await search('all', '笑纳', 30, 1); } catch (e) { threw = true; }
  ck(threw, 'F2. `search("all")` 会抛 —— 所以 server 必须显式分支到 searchMulti（守接线）');
  const src = require('fs').readFileSync(SEARCH, 'utf8');
  // 断言"运行时真的导出了"，而不是源码那句字面量（排版一动就假失败）
  ck(typeof searchMulti === 'function' && typeof search === 'function'
     && src.includes('async function searchMulti'),
     'F3. `searchMulti` 已导出（server 侧靠它接聚合）');
  const srv = require('fs').readFileSync(
    path.join(__dirname, '..', 'tools', 'lx-source-bridge', 'server.js'), 'utf8');
  ck(srv.includes("if (platform === 'all')") && srv.includes('searchMulti(kw, limit, page)'),
     "F4. `/search` 路由里 `platform === 'all'` 分支到了 searchMulti");

  // ---------------------------------------------------------------- 收尾
  for (const k of Object.keys(ORIG)) SEARCHERS[k] = ORIG[k];
  console.log('\n' + '='.repeat(78));
  console.log(`通过 ${PASS.length} / 失败 ${FAIL.length}`);
  for (const m of FAIL) console.log('  FAIL  ' + m);
  console.log('='.repeat(78));
  process.exit(FAIL.length ? 1 : 0);
})();
