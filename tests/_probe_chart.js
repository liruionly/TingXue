/**
 * 「榜单」单元探针（node）—— §2026-09-23 用户："各平台的榜单可以做吗？洛雪有这个功能。"
 *
 * 离线部分（本文件默认跑）：
 *   [A] `chartBoards()` 四平台静态表：非空、id 唯一、都是字符串、条数与洛雪对齐；
 *   [B] `chart()` 的派发与参数守门（未知平台 / 缺榜单 id 必须抛，不能静默返回空）；
 *   [C] `search.js` / `server.js` 的接线（导出、路由、require）；
 *   [D] **id 字段口径**：榜单里 `id` 用的必须是各平台 `/url` 认的那个字段
 *       （kw/tx=songmid、kg=hash、wy=id）——否则点歌会全线失败。
 *
 * 联网部分（`LX_CHART_LIVE=1` 才跑，逐平台取一张真榜）：
 *   [E] 四平台各取一张榜，断言有歌、id 非空、时长可用（毫秒）。
 *
 * 运行：<内置 node> tests\_probe_chart.js          （离线）
 *       $env:LX_CHART_LIVE=1; node tests\_probe_chart.js   （含联网）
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
const { chart, chartBoards } = sv;

const PASS = [], FAIL = [];
function ck(cond, msg, extra = '') {
  (cond ? PASS : FAIL).push(msg);
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg + (cond || !extra ? '' : `  [${extra}]`));
}

const LIVE = process.env.LX_CHART_LIVE === '1';

console.log('='.repeat(80));
console.log(`榜单探针  node ${process.version}${LIVE ? '  (含联网)' : '  (离线)'}`);
console.log('='.repeat(80));

(async () => {
  const src = fs.readFileSync(SEARCH, 'utf8');
  const srv = fs.readFileSync(SERVER, 'utf8');

  // ---------------------------------------------------------------- A 静态表
  console.log('\n[A] 四平台榜单清单（静态表，零网络）');
  const counts = {};
  for (const p of ['kw', 'wy', 'kg', 'tx']) {
    const boards = chartBoards(p);
    counts[p] = boards.length;
    const ids = boards.map((b) => b.id);
    const names = boards.map((b) => b.name);
    ck(boards.length > 0, `A-${p}. 清单非空（${boards.length} 张）`);
    ck(new Set(ids).size === ids.length, `A-${p}. id 不重复（${new Set(ids).size}）`);
    ck(ids.every((x) => typeof x === 'string' && x.length > 0),
       `A-${p}. id 全是非空字符串`);
    ck(names.every((x) => typeof x === 'string' && x.length > 0),
       `A-${p}. 名字全非空（最长 ${Math.max(...names.map((n) => n.length))} 字）`);
    ck(boards.every((b) => Object.keys(b).sort().join(',') === 'id,name'),
       `A-${p}. 每项只含 {id,name}（界面左栏就是这两个字段）`);
  }
  console.log(`    kw ${counts.kw} / wy ${counts.wy} / kg ${counts.kg} / tx ${counts.tx}`);
  ck(counts.kw >= 40 && counts.wy >= 40 && counts.kg >= 50 && counts.tx >= 24,
     `A-all. 条数与洛雪 boardList 对齐（剔除腾讯「有声榜」后 tx=25）`);

  // 左栏按"最多 8 个汉字"留宽 —— 长名字必须有，否则"省略号 + 悬浮提示"这套就没意义
  const all = ['kw', 'wy', 'kg', 'tx'].flatMap((p) => chartBoards(p).map((b) => b.name));
  const longOnes = all.filter((n) => n.length > 8);
  ck(longOnes.length > 0 && longOnes.length < all.length * 0.15,
     `A-long. 超过 8 字的是少数（${longOnes.length}/${all.length}）：`
     + `${longOnes.slice(0, 2).join(' / ')}…`);

  // 腾讯「有声榜」(topid=75) 实测无歌曲 → 必须已剔除
  ck(!chartBoards('tx').some((b) => b.id === '75'),
     'A-dead. 腾讯「有声榜」已剔除（实测 0 首歌）');

  // ---------------------------------------------------------------- B 派发守门
  console.log('\n[B] chart() 派发与参数守门');
  for (const bad of ['mg', 'all', 'xm', '']) {
    let threw = false;
    try { await chart(bad, '16', 30, 1); } catch (e) { threw = true; }
    ck(threw, `B-${bad || '(空)'}. 不支持/非平台的 "${bad}" 会抛（不能静默返回空）`);
  }
  let threw = false;
  try { await chart('kw', '', 30, 1); } catch (e) { threw = true; }
  ck(threw, 'B-noBoard. 缺榜单 id 会抛');
  threw = false;
  try { await chart('kw', null, 30, 1); } catch (e) { threw = true; }
  ck(threw, 'B-null. 榜单 id 为 null 会抛');
  // 只断言"四个都在"、不管字面顺序 —— 平台顺序是用户会调的东西（§2026-09-23 第 2 轮
  // 就调过一次：酷狗 → 网易 → 酷我 → 腾讯），写死顺序会让这条断言假失败。
  const _ch = (src.match(/const CHARTERS = \{([^}]*)\}/) || [])[1] || '';
  ck(['chartKw', 'chartWy', 'chartKg', 'chartTx'].every((n) => _ch.includes(n)),
     `B-dispatch. 四平台各自有取歌实现（不是只挂了一个）：${_ch.trim()}`);

  // ---------------------------------------------------------------- C 接线
  console.log('\n[C] 接线：导出 / 路由 / require');
  // 断言"真的导出/真的 require 了"，而不是源码里那句字面量（排版一动就假失败）
  ck(typeof sv.chart === 'function' && typeof sv.chartBoards === 'function',
     'C1. `chart` 与 `chartBoards` 都真的导出（运行时是函数）');
  const _req = (srv.match(/const \{([\s\S]*?)\} = require\('\.\/search'\)/) || [])[1] || '';
  ck(/\bchart\b/.test(_req) && /\bchartBoards\b/.test(_req),
     `C2. server.js 已 require 这两个函数（${_req.replace(/\s+/g, ' ').trim()}）`);
  ck(srv.includes("if (p === '/charts')") && srv.includes('chartBoards(platform)'),
     "C3. 有 `/charts` 路由（填左栏，零网络）");
  ck(srv.includes("if (p === '/chart')") && srv.includes('await chart(platform, board'),
     'C4. 有 `/chart` 路由（选中榜单后取歌）');
  ck(srv.includes('boardName'), 'C5. `/chart` 把榜单名一并回填（界面标题要用）');

  // ---------------------------------------------------------------- D id 字段口径
  console.log('\n[D] id 字段口径：必须与 /url 认的字段一致（否则点歌全线失败）');
  const IDF = (srv.match(/const ID_FIELD = \{([^}]*)\}/) || [])[1] || '';
  ck(/kw:\s*'songmid'/.test(IDF) && /tx:\s*'songmid'/.test(IDF)
     && /kg:\s*'hash'/.test(IDF) && /wy:\s*'id'/.test(IDF),
     `D1. ID_FIELD 表就位（${IDF.replace(/\s+/g, ' ').trim()}）`);
  // 各平台榜单映射里 `id:` 的来源字段
  ck(/async function chartKw[\s\S]*?id: String\(s\.id\)/.test(src),
     'D2. 酷我榜单 id ← s.id（酷我的 songmid 就是它自己的 rid）');
  ck(/async function chartKg[\s\S]*?id: s\.hash/.test(src),
     'D3. 酷狗榜单 id ← s.hash');
  ck(/async function chartWy[\s\S]*?id: String\(s\.id\)/.test(src),
     'D4. 网易榜单 id ← s.id');
  ck(/async function chartTx[\s\S]*?id: s\.mid/.test(src),
     'D5. 腾讯榜单 id ← s.mid（= songmid）');
  // 酷我榜单的时长坑：`duration` 不是时长，`song_duration` 才是
  ck(/async function chartKw[\s\S]*?Number\(s\.song_duration\)/.test(src),
     'D6. 酷我榜单取时长用 `song_duration`（该接口的 `duration` 实测不是时长）');
  ck(!/async function chartKw[\s\S]{0,900}?duration: \(Number\(s\.duration\)/.test(src),
     'D7. 酷我榜单没有误用 `duration` 当长度');

  // ---------------------------------------------------------------- E 联网
  if (LIVE) {
    console.log('\n[E] 联网：四平台各取一张真榜');
    const probe = { kw: '16', wy: '3778678', kg: '8888', tx: '26' };
    for (const p of Object.keys(probe)) {
      let songs = null, err = '';
      try {
        songs = await chart(p, probe[p], 5, 1);
      } catch (e) { err = e.message; }
      const ok = Array.isArray(songs) && songs.length > 0;
      const withId = ok ? songs.filter((s) => s.id && String(s.id).length > 0).length : 0;
      const withDur = ok ? songs.filter((s) => s.duration > 0).length : 0;
      console.log(`    ${p} board=${probe[p]} → ${ok ? songs.length : 0} 首` +
        (ok ? `  例：${songs[0].name} - ${songs[0].artist}`
                + `  id=${songs[0].id}  ${Math.round(songs[0].duration / 1000)}s` : `  ${err}`));
      ck(ok, `E-${p}. 取到歌`);
      ck(ok && withId === songs.length, `E-${p}. 每首都有 id（${withId}/${ok ? songs.length : 0}）`);
      ck(ok && withDur === songs.length, `E-${p}. 每首都有时长（${withDur}/${ok ? songs.length : 0}）`);
      ck(ok && songs.every((s) => s.platform === p), `E-${p}. platform 字段正确`);
    }
  } else {
    console.log('\n[E] 联网部分已跳过（设 LX_CHART_LIVE=1 开启）');
  }

  console.log('\n' + '='.repeat(80));
  console.log(`通过 ${PASS.length} / 失败 ${FAIL.length}`);
  for (const m of FAIL) console.log('  FAIL  ' + m);
  console.log('='.repeat(80));
  process.exit(FAIL.length ? 1 : 0);
})();
