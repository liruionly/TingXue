/**
 * 「歌单」单元探针（node）—— §2026-09-23 第 3 轮 用户："再来看看歌单怎么实现……先评估吧"。
 *
 * 离线部分（默认跑）：导出/路由接线、`playlistTags/playlists/playlistSongs` 的派发守门、
 *   "热门推荐"伪分组在第一位、id 字段口径与 `/url` 一致（决定点歌链路能否复用）。
 * 联网部分（`LX_PL_LIVE=1`）：逐平台跑完整三层 —— 分类分组 → 歌单列表（含翻页）→ 歌单详情。
 *
 * 运行：<内置 node> tests\_probe_playlist.js
 *       $env:LX_PL_LIVE=1; node tests\_probe_playlist.js
 */
'use strict';

process.env.LX_ANTI_PIRACY_HEAD = '0';
process.env.LX_BRIDGE_LOG = '0';

const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
const SEARCH = path.join(ROOT, 'tools', 'lx-source-bridge', 'search.js');
const SERVER = path.join(ROOT, 'tools', 'lx-source-bridge', 'server.js');
const sv = require(SEARCH);
const { playlistTags, playlists, playlistSongs, playlistSearch } = sv;

const PASS = [], FAIL = [];
function ck(cond, msg, extra = '') {
  (cond ? PASS : FAIL).push(msg);
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg + (cond || !extra ? '' : `  [${extra}]`));
}

const LIVE = process.env.LX_PL_LIVE === '1';
const PLATS = ['kg', 'wy', 'kw', 'tx'];

console.log('='.repeat(86));
console.log(`歌单探针  node ${process.version}${LIVE ? '  (含联网，逐平台跑三层)' : '  (离线)'}`);
console.log('='.repeat(86));

(async () => {
  const src = fs.readFileSync(SEARCH, 'utf8');
  const srv = fs.readFileSync(SERVER, 'utf8');

  // ---------------------------------------------------------------- A 接线
  console.log('\n[A] 接线：导出 / 路由 / require');
  ck(/module\.exports = \{[\s\S]*playlistTags[\s\S]*playlists[\s\S]*playlistSongs/.test(src),
     'A1. `playlistTags` / `playlists` / `playlistSongs` 三个都已导出');
  ck(/const \{ search, searchMulti, chart, chartBoards,\s*\n\s*playlistTags, playlists, playlistSongs, playlistSearch,/.test(srv),
     'A2. server.js 已 require 这四个函数');
  for (const r of ['/pl-tags', '/playlists', '/pl-search', '/playlist']) {
    ck(srv.includes(`if (p === '${r}')`), `A3. 有 \`${r}\` 路由`);
  }
  ck(srv.includes('await playlistTags(platform)') && srv.includes('await playlists(platform'),
     'A4. 路由里真的调到了搜索层（不是占位）');
  ck(srv.includes('await playlistSongs(platform, id'), 'A5. `/playlist` 走 playlistSongs');
  ck(/module\.exports = \{[\s\S]*playlistSearch/.test(src) && sv.playlistSearch instanceof Function,
     'A6. `playlistSearch` 已导出且是可调用函数');
  ck(sv.PL_SORT_LIST && typeof sv.PL_SORT_LIST === 'object',
     'A7. 排序表 `PL_SORT_LIST` 对外可见（界面/测试都读它，别各写一份）');

  // ---------------------------------------------------------------- B 派发守门
  console.log('\n[B] 派发与参数守门');
  for (const bad of ['mg', 'all', 'xm', '']) {
    let threw = false;
    try { await playlistTags(bad); } catch (e) { threw = true; }
    ck(threw, `B-${bad || '(空)'}. 不支持的平台 "${bad}" 会抛（不能静默返回空）`);
  }
  let threw = false;
  try { await playlistSongs('kw', '', 1); } catch (e) { threw = true; }
  ck(threw, 'B-noId. 缺歌单 id 会抛');
  threw = false;
  try { await playlistSongs('kw', null, 1); } catch (e) { threw = true; }
  ck(threw, 'B-null. 歌单 id 为 null 会抛');
  // 未知平台的 playlistSongs 也要抛（不能返回空数组）
  threw = false;
  try { await playlistSongs('mg', '123', 1); } catch (e) { threw = true; }
  ck(threw, 'B-plat. 不支持的平台取歌单详情会抛');
  // 歌单搜索：空关键词 / 不支持的平台都要抛（别静默返回空列表）
  threw = false;
  try { await playlistSearch('kg', '   ', 1); } catch (e) { threw = true; }
  ck(threw, 'B-plsearch-kw. 歌单搜索空关键词会抛');
  threw = false;
  try { await playlistSearch('mg', '周杰伦', 1); } catch (e) { threw = true; }
  ck(threw, 'B-plsearch-plat. 不支持的平台搜歌单会抛');

  // ---------------------------------------------------------------- C 源码口径
  console.log('\n[C] 源码口径（实测结论是否落进代码里）');
  ck(/const PL_TAGS = \{ kg: plTagsKg, wy: plTagsWy, kw: plTagsKw, tx: plTagsTx \}/.test(src),
     'C1. 四平台各自有"分类分组"实现');
  ck(/const PL_LISTS = \{ kg: plListKg, wy: plListWy, kw: plListKw, tx: plListTx \}/.test(src),
     'C2. 四平台各自有"歌单列表"实现');
  ck(/const PL_DETAILS = \{ kg: plDetailKg, wy: plDetailWy, kw: plDetailKw, tx: plDetailTx \}/.test(src),
     'C3. 四平台各自有"歌单详情"实现');
  ck(/function recommendedGroup\(\)/.test(src) && /groups = \[recommendedGroup\(\)\]/.test(src),
     'C4. 每个平台的第一个分组都是「热门推荐」（= 不带分类，切进去就有内容）');
  // 三个实测坑必须留在代码里（注释 + 实现）
  ck(/duration: \(parseInt\(s\.duration, 10\) \|\| 0\) \* 1000/.test(src)
     && /Number\(s\.song_duration\)/.test(src),
     'C5. 酷我两条接口两种口径都留在代码里：**歌单详情**用 `duration`(秒×1000)、'
     + '**排行榜**用 `song_duration`');
  ck(/global\\\.data = /.test(src) || src.includes('global\\.data = '),
     'C6. 酷狗详情走 HTML 正则抠 `global.data`');
  ck(/uniform_get_Dissinfo/.test(src) && /music\.srfDissInfo\.aiDissInfo/.test(src),
     'C7. 腾讯详情走 **POST 备用接口**（lx 那条 GET 已废）');
  ck(/postJson\('https:\/\/u\.y\.qq\.com\/cgi-bin\/musicu\.fcg'/.test(src),
     'C8. 腾讯详情确实用了 POST');
  // 各平台排序取值：**直接读运行时表**（不再绑源码字面量，见坑 26）
  const SORTS = sv.PL_SORT_LIST || {};
  const ids = (p) => (SORTS[p] || []).map((x) => String(x.id));
  const names = (p) => (SORTS[p] || []).map((x) => String(x.name));
  ck(ids('kg').join(',') === '5,6,7,3,8'
     && names('kg').join(',') === '推荐,最热,最新,热藏,飙升',
     `C9a. 酷狗实测 5 个排序（${names('kg').join('/')} → ${ids('kg').join('/')}）`);
  ck(ids('tx').join(',') === '5,2' && names('tx').join(',') === '最热,最新',
     `C9b. 腾讯实测只有 2 个（${names('tx').join('/')} → ${ids('tx').join('/')}）—— 原报告要的"推荐"实测不成立`);
  ck(ids('wy').join(',') === 'hot' && ids('kw').join(',') === 'new,hot',
     `C9c. 网易只有"最热"、酷我"最新/最热"（${ids('wy').join('/')} | ${ids('kw').join('/')}）`);

  // ---------------------------------------------------------------- D id 口径
  console.log('\n[D] 详情里的歌曲 id 必须与 /url 认的字段一致（否则点歌全线失败）');
  const IDF = (srv.match(/const ID_FIELD = \{([^}]*)\}/) || [])[1] || '';
  ck(/kw:\s*'songmid'/.test(IDF) && /tx:\s*'songmid'/.test(IDF)
     && /kg:\s*'hash'/.test(IDF) && /wy:\s*'id'/.test(IDF),
     `D1. ID_FIELD 就位（${IDF.replace(/\s+/g, ' ').trim()}）`);
  ck(/async function plDetailKw[\s\S]*?id: String\(s\.id\)/.test(src), 'D2. 酷我详情 id ← s.id');
  ck(/async function plDetailKg[\s\S]*?id: s\.hash/.test(src), 'D3. 酷狗详情 id ← s.hash');
  ck(/async function plDetailWy[\s\S]*?id: String\(s\.id\)/.test(src), 'D4. 网易详情 id ← s.id');
  ck(/async function plDetailTx[\s\S]*?id: s\.mid/.test(src), 'D5. 腾讯详情 id ← s.mid（= songmid）');

  // ---------------------------------------------------------------- E 联网
  if (LIVE) {
    console.log('\n[E] 联网：逐平台跑完整三层');
    for (const p of PLATS) {
      let res = null;
      let err = '';
      try {
        res = await playlistTags(p);
      } catch (e) { err = e.message; }
      const groups = (res && res.groups) || [];
      const sorts = (res && res.sorts) || [];
      const gNames = groups.map((g) => g.name);
      // 第 4 轮起 `sorts` 是**平台原生取值表** `[{id,name}]`，界面点哪个人传哪个；
      // 探针也照此取，别再传 'hot'/'new'（酷狗会当作 t=hot 直接空）。
      const sIds = sorts.map((x) => String(x.id));
      const pick = (nm) => (sorts.find((x) => x.name === nm) || sorts[0] || {}).id || '';
      const sortNew = pick('最新');
      const sortHot = pick('最热');
      ck(groups.length >= 2 && groups[0].name === '热门推荐',
         `E-${p}.1 分类分组：${groups.length} 组 ${JSON.stringify(gNames.slice(0, 6))}`
         + (err ? `  ${err}` : ''));
      ck(sorts.length > 0, `E-${p}.1b 支持的排序 = ${JSON.stringify(sorts)}`);
      if (p === 'wy') {
        ck(sIds.join() === 'hot',
           'E-wy.1c **网易没有「最新」**（老接口 order=new 静默返回 0 条），界面要隐藏它');
      }
      if (p === 'tx') {
        ck(sIds.join() === '5,2',
           'E-tx.1c **腾讯只有最热/最新**（order=5/2），没有"推荐"——省略 order 等价于 5');
      }
      if (p === 'kg') {
        ck(sIds.join() === '5,6,7,3,8',
           'E-kg.1c **酷狗 5 个排序**：推荐/最热/最新/热藏/飙升 → t=5/6/7/3/8');
      }
      if (!groups.length) continue;
      const kids = groups.slice(1).reduce((n, g) => n + g.list.length, 0);
      ck(kids >= 5, `E-${p}.2 子标签合计 ${kids} 个`);
      const g1 = groups[1];
      ck(!!(g1 && g1.list.length), `E-${p}.3 第二组「${g1 ? g1.name : '?'}」首项 = `
        + `${g1 && g1.list[0] ? g1.list[0].name : '?'}（id=${g1 && g1.list[0] ? g1.list[0].id : '?'}）`);

      // ① 热门推荐（无分类）—— 这条四平台都能翻页
      let r1 = null;
      err = '';
      try {
        r1 = await playlists(p, '热门推荐', '', sortHot, 1);
      } catch (e) { err = e.message; }
      const l1 = (r1 && r1.list) || [];
      ck(l1.length > 0, `E-${p}.4 热门推荐列表 ${l1.length} 个（total=${r1 ? r1.total : '?'}）`
         + (err ? `  ${err}` : `  例：${l1[0] ? `${l1[0].name}（${l1[0].song_count} 首）` : ''}`));
      ck(l1.every((x) => x.id && x.name), `E-${p}.5 列表项都带 id/name`);
      if (l1.length) {
        let l1b = [];
        try {
          const rb = await playlists(p, '热门推荐', '', sortHot, 2);
          l1b = (rb && rb.list) || [];
        } catch (e) { /* 下面断言会体现 */ }
        ck(l1b.length > 0 && l1b.map((x) => x.id).join() !== l1.map((x) => x.id).join(),
           `E-${p}.6 「热门推荐」第 2 页与第 1 页**不同**（${l1b.length} 个）`);
      }

      // ② 按分类 + 换排序
      let r2 = null;
      err = '';
      try {
        r2 = await playlists(p, g1.name, g1.list[0].id, sortNew, 1);
      } catch (e) { err = e.message; }
      const l2 = (r2 && r2.list) || [];
      ck(l2.length > 0, `E-${p}.7 按分类「${g1.name}/${g1.list[0].name}」列出 ${l2.length} 个`
         + (err ? `  ${err}` : `（total=${r2 ? r2.total : '?'}）`));
      const same = l1.length && l2.length
        && l1.map((x) => x.id).join() === l2.map((x) => x.id).join();
      ck(!same, `E-${p}.8 换分类后列表**确实不同**（不是把上一页又给了一遍）`);

      // ③ 详情（用热门推荐第 1 个歌单）
      let d = null;
      err = '';
      try {
        d = await playlistSongs(p, l1[0] ? l1[0].id : '', 1);
      } catch (e) { err = e.message; }
      const songs = (d && d.songs) || [];
      const withDur = songs.filter((x) => x.duration > 0).length;
      ck(songs.length > 0, `E-${p}.9 详情取到 ${songs.length} 首（歌单名 `
         + `${d ? JSON.stringify(d.info.name) : '?'}）` + (err ? `  ${err}` : ''));
      ck(songs.length > 0 && songs.every((x) => x.id), `E-${p}.10 每首都有 id`);
      ck(songs.length > 0 && withDur === songs.length, `E-${p}.11 每首都有时长（${withDur}/${songs.length}）`);
      ck(songs.length > 0 && songs.every((x) => x.platform === p), `E-${p}.12 platform 字段正确`);
      if (songs.length) {
        console.log(`      → ${songs[0].name} - ${songs[0].artist}`
          + `  id=${songs[0].id}  ${Math.round(songs[0].duration / 1000)}s`);
      }

      // ④ 歌单搜索（第 4 轮新增）：搜"周杰伦"，再钻取第一条
      let sr = null;
      err = '';
      try {
        sr = await playlistSearch(p, '周杰伦', 1, 30);
      } catch (e) { err = e.message; }
      const sl = (sr && sr.list) || [];
      ck(sl.length > 0, `E-${p}.13 搜歌单「周杰伦」命中 ${sl.length} 个`
         + (err ? `  ${err}` : `  例：${sl[0] ? `${sl[0].name}（${sl[0].song_count} 首）` : ''}`));
      ck(sl.every((x) => x.id && x.name), `E-${p}.14 歌单搜索结果项都带 id/name`);
      if (sl.length) {
        let sd = null;
        err = '';
        try {
          sd = await playlistSongs(p, sl[0].id, 1);
        } catch (e) { err = e.message; }
        const ss = (sd && sd.songs) || [];
        ck(ss.length > 0, `E-${p}.15 钻取搜到的歌单 → ${ss.length} 首`
           + (err ? `  ${err}` : `（《${sd.info.name}》）`));
      }
    }
  } else {
    console.log('\n[E] 联网部分已跳过（设 LX_PL_LIVE=1 开启）');
  }

  console.log('\n' + '='.repeat(86));
  console.log(`通过 ${PASS.length} / 失败 ${FAIL.length}`);
  for (const m of FAIL) console.log('  FAIL  ' + m);
  console.log('='.repeat(86));
  process.exit(FAIL.length ? 1 : 0);
})();
