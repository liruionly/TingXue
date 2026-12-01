/**
 * search.js —— 平台原生搜索
 *
 * 说明：洛雪 userApi 音源脚本只负责「把歌曲 ID 换成播放地址」(action=musicUrl)，
 * 搜索能力来自各音乐平台自己的接口。这里实现 MusicPlayer 侧需要的搜索，
 * 输出统一的歌曲结构，供后续交给音源脚本换取 musicUrl。
 */
'use strict';

const http = require('http');
const https = require('https');
const querystring = require('querystring');

// 平台显示名。**键序即下拉顺序**（用户 §2026-09-23："平台顺序调整一下：酷狗音乐、
// 网易云音乐、酷我音乐、腾讯音乐、聚合搜索"），而 `SEARCHERS` 的键序也照它排 ——
// 聚合搜索按 `Object.keys(SEARCHERS)` 拼接结果，于是"下拉顺序 == 聚合结果的平台顺序"。
const PLATFORM_NAMES = { kg: '酷狗音乐', wy: '网易云音乐', kw: '酷我音乐', tx: '腾讯音乐' };

function fetchText(url, headers, timeout) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return resolve({ err: 'bad-url' });
    }
    const mod = u.protocol === 'https:' ? https : http;
    const req = mod.get(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        headers: Object.assign({ 'User-Agent': 'Mozilla/5.0', Accept: '*/*' }, headers || {}),
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString('utf8') }));
      }
    );
    req.setTimeout(timeout || 12000, () => {
      req.destroy();
      resolve({ err: 'timeout' });
    });
    req.on('error', (e) => resolve({ err: e.code || e.message }));
  });
}

/**
 * 幂等 GET 的"一次重试"封装（2026-11-24 用户："酷我的歌单老是取不到"）。
 *
 * 为什么加：酷我接口偶发 `ENOTFOUND`/超时/空响应（同一路径上一秒还能取到），
 * 单次失败就让界面报"获取失败"，看起来就是"老是取不到"。这类瞬时错误重试一次
 * 基本都能恢复；只给 2xx 且非空正文算成功，4xx 不重试（参数错重试也没用）。
 */
async function fetchTextRetry(url, headers, tries, timeout) {
  const n = Math.max(1, Number(tries) || 2);
  let r = null;
  for (let i = 0; i < n; i++) {
    r = await fetchText(url, headers, timeout);
    if (!r.err && r.status >= 200 && r.status < 300 && r.text && r.text.trim()) return r;
    if (i < n - 1) await new Promise((ok) => setTimeout(ok, 200));
  }
  return r;
}

/** 酷我：接口返回的是单引号伪 JSON，这里按字段逐个抽取，避免解析歧义；pn 页码从 0 起 */
async function searchKw(keyword, limit, page) {
  const q = querystring.escape(keyword);
  const pn = Math.max(0, (page || 1) - 1);
  const r = await fetchText(
    `http://search.kuwo.cn/r.s?all=${q}&ft=music&itemset=web_2013&client=kt&pn=${pn}&rn=${limit}&rformat=json&encoding=utf8`
  );
  if (r.err) throw new Error('酷我搜索失败: ' + r.err);
  const t = r.text;
  const blocks = t.split(/\{'/).slice(1);
  const out = [];
  for (const b of blocks) {
    const pick = (k) => {
      const m = b.match(new RegExp(`'${k}':'([^']*)'`));
      return m ? m[1] : '';
    };
    const rid = pick('MUSICRID').replace(/[^\d]/g, '');
    // §2026-09-23（用户："能否搜索时取得时长"）：酷我这里的 `DURATION` 是**秒**
    // （实测 `'DURATION':'272'` 对应 04:32，与腾讯/酷狗同一首的 interval 一致）。
    // 原来的 `dur > 1000 ? dur : 0` 是按**毫秒**猜的 —— 于是每首正常歌（几百秒）
    // 都被判成 0，搜索结果里酷我永远没有时长。现在按秒 ×1000 转成毫秒。
    const durRaw = b.match(/'DURATION':'?(\d+)'?/);
    const durSec = durRaw ? Number(durRaw[1]) : 0;
    if (!rid) continue;
    out.push({
      platform: 'kw',
      id: rid,
      name: decodeEntities(pick('SONGNAME')),
      artist: decodeEntities(pick('ARTIST')),
      album: decodeEntities(pick('ALBUM')),
      duration: durSec > 0 ? durSec * 1000 : 0,
      qualitys: ['128k', '320k', 'flac'],
    });
  }
  return out;
}

/** 网易云：官方 web 搜索接口，offset 分页 */
async function searchWy(keyword, limit, page) {
  const q = querystring.escape(keyword);
  const offset = ((page || 1) - 1) * limit;
  const r = await fetchText(`http://music.163.com/api/search/get/web?s=${q}&type=1&limit=${limit}&offset=${offset}`, {
    Referer: 'http://music.163.com/',
    Cookie: 'appver=2.0.2',
  });
  if (r.err) throw new Error('网易云搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易云搜索返回异常');
  }
  const songs = (j.result && j.result.songs) || [];
  return songs.map((s) => ({
    platform: 'wy',
    id: String(s.id),
    name: s.name,
    artist: (s.artists || s.ar || []).map((a) => a.name).join('、'),
    album: (s.album && s.album.name) || '',
    duration: s.duration || s.dt || 0,
    qualitys: ['128k', '320k', 'flac'],
  }));
}

/**
 * §8.226（用户 2026-11-02："酷狗只能下载128K的，能不能增加可下载320K和无损的？"）：
 * 酷狗搜索返回里本来就带 `320hash/320filesize` 与 `sqhash/sqfilesize`，据此如实声明
 * 每首歌**有哪些档**。以前这里写死 `['128k']`，下载对话框就只给 128K 一个选项。
 *
 * 只按"有没有这条流的描述"判断（`hash` 或 `filesize` 任一 > 0）：拿不到就降级试用时
 * 由桥接的换源兜底，绝不会因为这个声明把下载搞失败。
 */
function kgQualitys(s) {
  const qs = ['128k'];
  if (!s) return qs;
  if (String(s['320hash'] || '').trim() || Number(s['320filesize']) > 0) qs.push('320k');
  if (String(s.sqhash || '').trim() || Number(s.sqfilesize) > 0) qs.push('flac');
  return qs;
}

/** 酷狗：移动端搜索接口，page 页码 */
async function searchKg(keyword, limit, page) {
  const q = querystring.escape(keyword);
  const r = await fetchText(
    `http://mobilecdn.kugou.com/api/v3/search/song?keyword=${q}&page=${page || 1}&pagesize=${limit}&showtype=1`
  );
  if (r.err) throw new Error('酷狗搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷狗搜索返回异常');
  }
  const info = (j.data && j.data.info) || [];
  return info.map((s) => ({
    platform: 'kg',
    id: s.hash,
    extra: { album_id: s.album_id, album_audio_id: s.album_audio_id },
    // §2026-09-21 封面：酷狗搜索自带 union_cover 模板（含 {size}），拼成 480 图
    cover: kgCover(s),
    name: s.songname,
    artist: s.singername,
    album: s.album_name || '',
    duration: (s.duration || 0) * 1000,
    qualitys: kgQualitys(s),
  }));
}

/** 酷狗封面：trans_param.union_cover 模板（{size} → 480）；取不到返回 '' */
function kgCover(s) {
  try {
    const tpl = (s.trans_param && s.trans_param.union_cover) || '';
    if (!tpl) return '';
    return tpl.replace('{size}', '480');
  } catch (e) {
    return '';
  }
}

/** 腾讯（QQ音乐）：c.y.qq.com client_search_cp，p 页码 */
async function searchTx(keyword, limit, page) {
  const q = querystring.escape(keyword);
  const r = await fetchText(
    `https://c.y.qq.com/soso/fcgi-bin/client_search_cp?p=${page || 1}&n=${limit}&w=${q}&format=json&cr=1&t=0`,
    { Referer: 'https://y.qq.com/', Cookie: 'uin=0' }
  );
  if (r.err) throw new Error('腾讯搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('腾讯搜索返回异常');
  }
  const list = (j.data && j.data.song && j.data.song.list) || [];
  return list.map((s) => ({
    platform: 'tx',
    id: s.songmid || '',
    extra: { album_id: s.albummid || '' },
    // §2026-09-21 封面：腾讯封面由 albummid 直接拼（洛雪同款模板，零额外请求）
    cover: s.albummid ? txCover(s.albummid) : '',
    name: s.songname || '',
    artist: (s.singer || []).map((a) => a.name || '').join('、'),
    album: s.albumname || '',
    duration: (s.interval || 0) * 1000,
    qualitys: ['128k', '320k', 'flac'],
  }));
}

// ---------------------------------------------------------------- 封面（§2026-09-21）
/** 腾讯封面：albummid → 500x500 图（与洛雪 tx/index.js::getPic 完全一致的模板） */
function txCover(albummid) {
  return `https://y.gtimg.cn/music/photo_new/T002R500x500M000${albummid}.jpg`;
}

/**
 * 平台原生封面 URL（洛雪同思路：搜索结果自带封面优先，其次按平台接口取）。
 * 顺序：① 搜索带来的 cover；② 腾讯按 albummid 拼；③ 网易查歌曲详情拿 album.picUrl。
 * 都拿不到返回 ''（由调用方退回音源 pic）。
 */
async function coverUrl(platform, id, opts) {
  const o = opts || {};
  if (o.cover && /^https?:\/\//i.test(o.cover)) return o.cover;
  if (platform === 'tx' && o.album_id) return txCover(o.album_id);
  if (platform === 'wy' && id) {
    try {
      const r = await fetchText(
        `http://music.163.com/api/song/detail?ids=[${encodeURIComponent(id)}]`,
        { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' });
      const j = JSON.parse(r.text);
      const s = ((j.songs || [])[0]) || {};
      const u = ((s.album || {}).picUrl) || '';
      if (u) return u + (u.includes('?') ? '&' : '?') + 'param=500y500';
    } catch (e) { /* 取不到就退回音源 */ }
  }
  // §8.258（用户 2026-11-08："封面下载又出问题了，一直出错"）：酷我没有原生
  // 封面字段（搜索结果/歌单行都不带 cover），只能走它的 albumcover 跳转接口。
  // 该接口返回**纯文本 URL**（不是图片），`rid` 必须用歌曲 id（MUSICRID 的数字），
  // 不是 ALBUMID —— 实测传 albumid 会返回一张 68 字节的占位图。
  if (platform === 'kw' && id) {
    try {
      const rid = String(id).replace(/[^\d]/g, '') || String(id);
      const r = await fetchText(
        `http://artistpicserver.kuwo.cn/pic.web?corp=kuwo&type=rid_pic`
        + `&pictype=500&size=500&rid=${encodeURIComponent(rid)}`);
      const u = String(r.text || '').trim();
      if (/^(https?:)?\/\//i.test(u)) return u.startsWith('//') ? 'http:' + u : u;
    } catch (e) { /* 取不到就退回音源 */ }
  }
  return '';
}

/** 咪咕：老接口（m.music.migu.cn scr_search_tag）已 301 失效，新 v3 接口需 sign 签名，
 *  暂不提供搜索器（音源支持 mg 时下拉不显示该平台，避免"能选不能搜"）。 */

function decodeEntities(s) {
  return String(s || '')
    // 酷我接口会把 & 输出成 \u0026，先还原 JS 转义
    .replace(/\\u([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16)))
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, ' ')
    .trim();
}

// 键序 = 平台顺序（用户 §2026-09-23）：酷狗 → 网易 → 酷我 → 腾讯。
// 聚合搜索（`searchMulti`）按这个键序拼接结果，所以改这里会同时改"聚合结果的平台顺序"。
const SEARCHERS = { kg: searchKg, wy: searchWy, kw: searchKw, tx: searchTx };

/**
 * 搜索歌曲
 * @param {'kw'|'wy'|'kg'|'tx'} platform
 * @param {string} keyword
 * @param {number} [limit=20]
 * @param {number} [page=1] 页码（从 1 起）
 */
async function search(platform, keyword, limit, page) {
  const fn = SEARCHERS[platform];
  if (!fn) throw new Error(`暂不支持搜索的平台: ${platform}（可选: ${Object.keys(SEARCHERS).join('/')}）`);
  const n = Math.min(Math.max(Number(limit) || 20, 1), 50);
  return fn(keyword, n, page || 1);
}

/**
 * §2026-09-23 **聚合搜索**（用户："洛雪还有个聚合，那是啥？"）。
 *
 * 结论来自精读洛雪源码（lx-music-desktop v2.12.6）——它不是平台、不提供内容，
 * 而是壳自己的一次"多搜几次再拼起来"：
 *   · `store/search/music/state.ts`：页签 = 所有**具备 `musicSearch`** 的平台，最后 `sources.push('all')`；
 *   · `store/search/music/action.ts::search()`：`sourceId == 'all'` 时 `Promise.all` 并发搜全部平台，
 *     单个平台 `.catch()` 成空结果（不让一个源拖垮整体）；
 *   · `setLists()`：按平台顺序拼接 → `deduplicationList()` 去重 → `handleSortList()` 重排。
 *
 * 两处**刻意与洛雪对齐**的细节：
 *   ① **去重是按平台内 `id`**（洛雪那个 `deduplicationList` 就是拿 `s.id` 进 Set）。
 *      各平台的 id 各自独立（酷我 songmid / 酷狗 hash / 腾讯 songmid / 网易 id），所以
 *      **跨平台的同一首歌会各留一条** —— 这正是"聚合列表里同一首歌有好几行"的由来，
 *      也是它"点歌速度快"的根本：这条链坏了，旁边就有别的平台的副本。
 *   ② **按平台顺序拼接**（`SEARCHERS` 的键序），与下拉里平台的排列一致。
 *
 * 与洛雪**有意不同**的一处：洛雪最后还会用自造的 `similar()` 模糊分降序重排
 * （`handleSortList`）。那个函数是它私有的、我们拿不到等价实现，硬凑一个只会让
 * 顺序变得难以解释 —— 所以这里只做**粗粒度分层**：曲名含关键词的排前面，
 * 同层内保持平台顺序（`Array.prototype.sort` 自 ES2019 起是稳定排序）。
 *
 * @returns {Promise<{songs: Array, byPlatform: Object}>}
 */
async function searchMulti(keyword, limit, page) {
  const n = Math.min(Math.max(Number(limit) || 20, 1), 50);
  const plats = Object.keys(SEARCHERS);
  const results = await Promise.all(
    plats.map((p) =>
      SEARCHERS[p](keyword, n, page || 1)
        .then((list) => ({ platform: p, list: list || [] }))
        .catch(() => ({ platform: p, list: [] }))     // 单平台失败 → 当空结果，不影响其它平台
    )
  );
  const byPlatform = {};
  const seen = new Set();
  const out = [];
  for (const r of results) {
    byPlatform[r.platform] = r.list.length;
    for (const s of r.list) {
      const key = `${r.platform}:${s.id}`;            // 平台内去重（跨平台保留 → 见上文①）
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(s);
    }
  }
  const kwLower = String(keyword || '').trim().toLowerCase();
  if (kwLower) {
    const hit = (s) => (String(s.name || '').toLowerCase().includes(kwLower) ? 1 : 0);
    out.sort((a, b) => hit(b) - hit(a));              // 稳定排序 → 同层保持平台顺序
  }
  return { songs: out, byPlatform };
}

// ================================================================ 榜单（§2026-09-23）
/**
 * 各平台榜单清单。**逐条对齐洛雪 v2.12.6 的 `leaderboard.js::boardList`**。
 *
 * 为什么用静态表而不是"动态拉榜单列表"：洛雪自己就把那几个接口注释掉了，我们实测
 * 确认了它的判断 —— 酷我 `qukudata`、腾讯 `fcg_myqq_toplist` 都返回 **0 条**。
 * 酷狗的 `v5/rank/list`（56 条）与网易的 `/api/toplist`（63 条）虽然还活着，但为了
 * 四个平台**同构**（界面左栏才能是同一套逻辑），这里一律用静态表。
 *
 * 表里每一条都在 §2026-09-23 逐张跑过：**160/161 张能取到歌**。唯一失效的是腾讯
 * 「有声榜」（topid=75，那是听书榜，本来就没有歌曲），已剔除。实测脚本
 * `tests/_tmp_board_check.py`；界面左栏按"最多 8 个汉字"留宽、更长的省略号 + 悬浮
 * 提示兜底（用户 §2026-09-23 第 1 条），所以长名字（如网易那条编辑推荐榜）照收。
 */
const CHARTS = {
  kw: [
    ['93', '飙升榜'], ['17', '新歌榜'], ['16', '热歌榜'], ['158', '抖音热歌榜'],
    ['292', '铃声榜'], ['284', '热评榜'], ['290', 'ACG新歌榜'], ['286', '台湾KKBOX榜'],
    ['279', '冬日暖心榜'], ['281', '巴士随身听榜'], ['255', 'KTV点唱榜'],
    ['280', '家务进行曲榜'], ['282', '熬夜修仙榜'], ['283', '枕边轻音乐榜'],
    ['278', '古风音乐榜'], ['264', 'Vlog音乐榜'], ['242', '电音榜'],
    ['187', '流行趋势榜'], ['204', '现场音乐榜'], ['186', 'ACG神曲榜'],
    ['185', '最强翻唱榜'], ['26', '经典怀旧榜'], ['104', '华语榜'], ['182', '粤语榜'],
    ['22', '欧美榜'], ['184', '韩语榜'], ['183', '日语榜'], ['145', '会员畅听榜'],
    ['153', '网红新歌榜'], ['64', '影视金曲榜'], ['176', 'DJ嗨歌榜'], ['106', '真声音'],
    ['12', 'Billboard榜'], ['49', 'iTunes音乐榜'], ['180', 'beatport电音榜'],
    ['13', '英国UK榜'], ['164', '百大DJ榜'], ['246', 'YouTube音乐排行榜'],
    ['265', '韩国Genie榜'], ['14', '韩国M-net榜'], ['8', '香港电台榜'],
    ['15', '日本公信榜'], ['151', '腾讯音乐人原创榜'],
  ],
  kg: [
    ['8888', 'TOP500'], ['6666', '飙升榜'], ['59703', '蜂鸟流行音乐榜'],
    ['52144', '抖音热歌榜'], ['52767', '快手热歌榜'], ['24971', 'DJ热歌榜'],
    ['23784', '网络红歌榜'], ['44412', '说唱先锋榜'], ['31308', '内地榜'],
    ['33160', '电音榜'], ['31313', '香港地区榜'], ['51341', '民谣榜'],
    ['54848', '台湾地区榜'], ['31310', '欧美榜'], ['33162', 'ACG新歌榜'],
    ['31311', '韩国榜'], ['31312', '日本榜'], ['49225', '80后热歌榜'],
    ['49223', '90后热歌榜'], ['49224', '00后热歌榜'], ['33165', '粤语金曲榜'],
    ['33166', '欧美金曲榜'], ['33163', '影视金曲榜'], ['51340', '伤感榜'],
    ['35811', '会员专享榜'], ['37361', '雷达榜'], ['21101', '分享榜'],
    ['46910', '综艺新歌榜'], ['30972', '酷狗音乐人原创榜'], ['60170', '闽南语榜'],
    ['65234', '儿歌榜'], ['4681', '美国BillBoard榜'], ['25028', 'Beatport电子舞曲榜'],
    ['4680', '英国单曲榜'], ['38623', '韩国Melon音乐榜'], ['42807', 'joox本地热歌榜'],
    ['36107', '小语种热歌榜'], ['4673', '日本公信榜'], ['46868', '日本SPACE SHOWER榜'],
    ['42808', 'KKBOX风云榜'], ['60171', '越南语榜'], ['60172', '泰语榜'],
    ['59895', 'R&B榜'], ['59896', '摇滚榜'], ['59897', '爵士榜'], ['59898', '乡村音乐榜'],
    ['59900', '纯音乐榜'], ['59899', '古典榜'], ['22603', '5sing音乐榜'],
    ['21335', '繁星音乐榜'], ['33161', '古风新歌榜'],
  ],
  wy: [
    ['19723756', '飙升榜'], ['3779629', '新歌榜'], ['2884035', '原创榜'],
    ['3778678', '热歌榜'], ['991319590', '说唱榜'], ['71384707', '古典榜'],
    ['1978921795', '电音榜'], ['5453912201', '黑胶VIP爱听榜'], ['71385702', 'ACG榜'],
    ['745956260', '韩语榜'], ['10520166', '国电榜'], ['180106', 'UK排行榜周榜'],
    ['60198', '美国Billboard榜'], ['3812895', 'Beatport全球电子舞曲榜'],
    ['21845217', 'KTV唛榜'], ['60131', '日本Oricon榜'], ['2809513713', '欧美热歌榜'],
    ['2809577409', '欧美新歌榜'], ['27135204', '法国 NRJ Vos Hits 周榜'],
    ['3001835560', 'ACG动画榜'], ['3001795926', 'ACG游戏榜'],
    ['3001890046', 'ACG VOCALOID榜'], ['3112516681', '中国新乡村音乐排行榜'],
    ['5059644681', '日语榜'], ['5059633707', '摇滚榜'], ['5059642708', '国风榜'],
    ['5338990334', '潜力爆款榜'], ['5059661515', '民谣榜'], ['6688069460', '听歌识曲榜'],
    ['6723173524', '网络热歌榜'], ['6732051320', '俄语榜'], ['6732014811', '越南语榜'],
    ['6886768100', '中文DJ榜'], ['6939992364', '俄罗斯top hit流行音乐榜'],
    ['7095271308', '泰语榜'], ['7356827205', 'BEAT排行榜'],
    ['7325478166', '编辑推荐榜VOL.44 天才女子摇滚乐队boygenius剖白卑微心迹'],
    ['7603212484', 'LOOK直播歌曲榜'], ['7775163417', '赏音榜'],
    ['7785123708', '黑胶VIP新歌榜'], ['7785066739', '黑胶VIP热歌榜'],
    ['7785091694', '黑胶VIP爱搜榜'],
  ],
  tx: [
    ['4', '流行指数榜'], ['26', '热歌榜'], ['27', '新歌榜'], ['62', '飙升榜'],
    ['58', '说唱榜'], ['57', '喜力电音榜'], ['28', '网络歌曲榜'], ['5', '内地榜'],
    ['3', '欧美榜'], ['59', '香港地区榜'], ['16', '韩国榜'], ['60', '抖快榜'],
    ['29', '影视金曲榜'], ['17', '日本榜'], ['52', '腾讯音乐人原创榜'],
    ['36', 'K歌金曲榜'], ['61', '台湾地区榜'], ['63', 'DJ舞曲榜'],
    ['64', '综艺新歌榜'], ['65', '国风热歌榜'], ['67', '听歌识曲榜'],
    ['72', '动漫音乐榜'], ['73', '游戏音乐榜'], ['131', '校园音乐人排行榜'],
    ['128', 'YouTube榜'],
  ],
};

/** 某平台的榜单清单（静态表，零网络请求） */
function chartBoards(platform) {
  const list = CHARTS[platform];
  if (!list) {
    throw new Error(`暂不支持榜单的平台: ${platform}（可选: ${Object.keys(CHARTS).join('/')}）`);
  }
  return list.map((it) => ({ id: String(it[0]), name: it[1] }));
}

/** POST JSON（腾讯榜单必须 POST，`fetchText` 只做 GET） */
function postJson(url, headers, body, timeout) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return resolve({ err: 'bad-url' });
    }
    const data = Buffer.from(JSON.stringify(body), 'utf8');
    const mod = u.protocol === 'https:' ? https : http;
    const req = mod.request(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        method: 'POST',
        headers: Object.assign({
          'User-Agent': 'Mozilla/5.0', Accept: '*/*',
          'Content-Type': 'application/json', 'Content-Length': data.length,
        }, headers || {}),
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString('utf8') }));
      }
    );
    req.setTimeout(timeout || 12000, () => {
      req.destroy();
      resolve({ err: 'timeout' });
    });
    req.on('error', (e) => resolve({ err: e.code || e.message }));
    req.end(data);
  });
}

/** 酷我榜单：老的免加密 `ksong.s`（洛雪已改走加密的 wbd.kuwo.cn，这条仍然活着） */
async function chartKw(boardId, limit, page) {
  const pn = Math.max(0, (page || 1) - 1);
  const r = await fetchText(
    `http://kbangserver.kuwo.cn/ksong.s?from=pc&fmt=json&pn=${pn}&rn=${limit}`
    + `&type=bang&data=content&id=${encodeURIComponent(boardId)}`
    + '&show_copyright_off=0&pcmp4=1&isbang=1'
  );
  if (r.err) throw new Error('酷我榜单失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷我榜单返回异常');
  }
  const list = j.musiclist || j.abslist || [];
  return list.map((s) => ({
    platform: 'kw',
    id: String(s.id),
    name: decodeEntities(s.name),
    artist: decodeEntities(s.artist),
    album: decodeEntities(s.album),
    // §2026-09-23 实测坑：这条接口里的 `duration` **不是时长**！
    // 热歌榜实测同一首《山风山风等等我》duration=55 而 song_duration=209，
    // 酷狗那边同曲 210s —— 真正的时长在 `song_duration`（秒）。
    // 与搜索那条 `DURATION`（也是秒，但字段名不同）是两回事，别串了。
    duration: (Number(s.song_duration) || 0) * 1000,
    qualitys: ['128k', '320k', 'flac'],
  }));
}

/** 酷狗榜单：`rank/song`（洛雪同款，无加密） */
async function chartKg(boardId, limit, page) {
  const r = await fetchText(
    'http://mobilecdnbj.kugou.com/api/v3/rank/song?version=9108&ranktype=1&plat=0'
    + `&pagesize=${limit}&area_code=1&page=${page || 1}`
    + `&rankid=${encodeURIComponent(boardId)}&with_res_tag=0&show_portrait_mv=1`
  );
  if (r.err) throw new Error('酷狗榜单失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷狗榜单返回异常');
  }
  const info = (j.data && j.data.info) || [];
  return info.map((s) => ({
    platform: 'kg',
    id: s.hash,
    extra: { album_id: s.album_id, album_audio_id: s.album_audio_id },
    cover: kgCover(s),
    name: s.songname,
    artist: (s.authors || []).map((a) => a.author_name || '').join('、'),
    album: s.album_name || s.remark || '',
    duration: (s.duration || 0) * 1000,
    qualitys: ['128k'],
  }));
}

/** 网易榜单：免加密的老 `/api/playlist/detail`（洛雪走的是加密 weapi/v3 + 批量详情） */
async function chartWy(boardId, limit) {
  const r = await fetchText(
    `http://music.163.com/api/playlist/detail?id=${encodeURIComponent(boardId)}`,
    { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' }
  );
  if (r.err) throw new Error('网易榜单失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易榜单返回异常');
  }
  // 这条老接口**不接受分页**：整张榜一次给全（热歌榜实测 200 首 / 612KB），
  // 所以只能在本地截前 limit 首。好处是零加密、零额外请求，且**每首自带时长**。
  const tracks = ((j.result || {}).tracks) || [];
  return tracks.slice(0, limit).map((s) => ({
    platform: 'wy',
    id: String(s.id),
    // 榜单接口本来就带 album.picUrl（不需要额外请求）；补尺寸参数要 500 方图
    cover: (s.album && s.album.picUrl)
      ? String(s.album.picUrl) + (String(s.album.picUrl).includes('?') ? '&' : '?') + 'param=500y500'
      : '',
    name: s.name,
    artist: (s.artists || s.ar || []).map((a) => a.name).join('、'),
    album: (s.album && s.album.name) || '',
    duration: s.duration || s.dt || 0,
    qualitys: ['128k', '320k', 'flac'],
  }));
}

/** 腾讯榜单：`musicu.fcg` POST JSON（洛雪同款，无加密） */
async function chartTx(boardId, limit) {
  const r = await postJson(
    'https://u.y.qq.com/cgi-bin/musicu.fcg',
    {
      'User-Agent': 'Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; WOW64; Trident/5.0)',
      Referer: 'https://y.qq.com/',
    },
    {
      toplist: {
        module: 'musicToplist.ToplistInfoServer', method: 'GetDetail',
        // period 留空 = 当前期（洛雪要先爬 HTML 取期号，那条我们不需要）
        param: { topid: parseInt(boardId, 10), num: limit, period: '' },
      },
      comm: { uin: 0, format: 'json', ct: 20, cv: 1859 },
    }
  );
  if (r.err) throw new Error('腾讯榜单失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('腾讯榜单返回异常');
  }
  const list = (((j.toplist || {}).data) || {}).songInfoList || [];
  return list.map((s) => ({
    platform: 'tx',
    id: s.mid || '',
    extra: { album_id: (s.album && s.album.mid) || '' },
    cover: (s.album && s.album.mid) ? txCover(s.album.mid) : '',
    name: s.title || '',
    artist: (s.singer || []).map((a) => a.name || '').join('、'),
    album: (s.album && s.album.name) || '',
    duration: (s.interval || 0) * 1000,
    qualitys: ['128k', '320k', 'flac'],
  }));
}

const CHARTERS = { kg: chartKg, wy: chartWy, kw: chartKw, tx: chartTx };

/**
 * 取某张榜的歌
 *
 * 输出结构与 `search()` **完全一致**（`id` 用的也是同一个字段：kw=songmid(rid) /
 * kg=hash / tx=songmid(mid) / wy=id），所以界面的行控件、点歌、收藏、下载全都
 * 原样复用 —— 这正是 `/url` 那边的 `ID_FIELD` 表能直接接上的原因。
 *
 * @param {'kw'|'wy'|'kg'|'tx'} platform
 * @param {string} boardId 榜单 id（见 `CHARTS`，就是各平台自己的 bangid/topid）
 * @param {number} [limit=30]
 * @param {number} [page=1]
 */
async function chart(platform, boardId, limit, page) {
  const fn = CHARTERS[platform];
  if (!fn) throw new Error(`暂不支持榜单的平台: ${platform}（可选: ${Object.keys(CHARTERS).join('/')}）`);
  if (boardId === undefined || boardId === null || boardId === '') {
    throw new Error('缺少榜单 id');
  }
  const n = Math.min(Math.max(Number(limit) || 30, 1), 100);
  return fn(String(boardId), n, page || 1);
}

// ================================================================ 歌单（§2026-09-23 第 3 轮）
/**
 * 歌单：**三层**结构（分类分组 → 歌单列表 → 歌单详情），比排行榜深一层。
 *
 * 界面上的落法（用户 §2026-09-23 第 3 轮）：
 *   左栏 = 平台下拉 + 歌单列表（带页码）；
 *   右栏顶部一行 = [`分类` 下拉][`子分类` 下拉][最新][最热]；
 *   右栏 = 该歌单的歌。
 * 所以这里对外只暴露三个函数：分组清单 / 歌单列表（可翻页）/ 歌单详情（可翻页）。
 *
 * **四个平台的三层接口今天全部可用，而且全部免加密**（洛雪用 weapi/linuxapi 是历史原因）。
 * 逐层实测数据见文档 §8.121.6；下面每处映射都标了实测结论与坑。
 */

/**
 * 各平台「排序」按钮：**逐条对齐洛雪 `musicSdk/<平台>/songList.js` 的 `sortList`**
 * （`id` 就是接口要的那个参数值，直接透传）。
 *
 * ⚠ 实测（§2026-09-23 第 4 轮）：
 *  · 酷狗 `t=` 取 5/6/7/3/8 五个值 → 与洛雪完全一致（推荐/最热/最新/热藏/飙升）；
 *  · 腾讯 `order=` **只有 5(最热) / 2(最新) 两个值能出结果**，其余值一律 `total=0`，
 *    而且**省略 `order` 与 `order=5` 返回完全一样** —— 所以腾讯**没有"推荐"这个排序**
 *    （洛雪的 tx sortList 也只有最热/最新两个）。这里照实给两个，不造一个点起来跟"最热"
 *    一模一样的假按钮。
 *  · 网易只有 `hot`（`new` 静默返回 0 条，洛雪也把它注释掉了）；
 *  · 酷我按洛雪是「最新、最热」。
 */
const PL_SORT_LIST = {
  kg: [{ id: '5', name: '推荐' }, { id: '6', name: '最热' }, { id: '7', name: '最新' },
       { id: '3', name: '热藏' }, { id: '8', name: '飙升' }],
  wy: [{ id: 'hot', name: '最热' }],
  kw: [{ id: 'new', name: '最新' }, { id: 'hot', name: '最热' }],
  tx: [{ id: '5', name: '最热' }, { id: '2', name: '最新' }],
};

/** 各平台"排序值"的兜底（界面没给就用列表里第一个） */
function plSortOf(platform, sort) {
  const list = PL_SORT_LIST[platform] || [];
  if (sort !== undefined && sort !== null && String(sort) !== '') return String(sort);
  return list.length ? list[0].id : '';
}

/** 列表页每页条数（各平台自己的上限不同，取一个都吃得下的值） */
const PL_PAGE_LIST = 30;
/** 歌单详情一次取多少首：酷我能真分页（`pn/rn`），其余三个平台一次给全 */
const PL_PAGE_SONG = 1000;

/** 统一的"热门推荐"伪分组：`id` 为空 = 不带分类参数（四个平台都支持"无标签"那条路） */
function recommendedGroup() {
  return { name: '热门推荐', list: [{ id: '', name: '热门歌单', key: '' }] };
}

function plCount(v) {
  const n = parseInt(v, 10);
  if (!Number.isFinite(n)) return 0;
  if (n > 100000000) return (n / 100000000).toFixed(1) + '亿';
  if (n > 10000) return (n / 10000).toFixed(1) + '万';
  return String(n);
}

// ------------------------------------------------------------------ 酷我
async function plTagsKw() {
  const r = await fetchTextRetry(
    'https://wapi.kuwo.cn/api/pc/classify/playlist/getTagList?cmd=rcm_keyword_playlist'
    + '&user=0&prod=kwplayer_pc_9.0.5.0&vipver=9.0.5.0&source=kwplayer_pc_9.0.5.0'
    + '&loginUid=0&loginSid=0&appUid=76039576'
  );
  if (r.err) throw new Error('酷我歌单分类失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷我歌单分类返回异常');
  }
  // 实测（§2026-09-23）：8 个组 = 专区/主题/心情/场景/年代/曲风流派/语言/有声系列；
  // 子标签带 `digest`，**决定取列表走哪条接口**：'43' → `er.s`，'10000' → `getTagPlayList`。
  // 所以 id 要把 digest 一起带上（形如 `211-43`），见 `plListKw`。
  const groups = [recommendedGroup()];
  for (const g of (j.data || [])) {
    const kids = (g.data || []).filter((x) => x && x.name).map((x) => ({
      id: `${x.id}-${x.digest || '10000'}`,
      name: decodeEntities(x.name),
    }));
    if (kids.length) groups.push({ name: decodeEntities(g.name), list: kids });
  }
  return groups;
}

/**
 * 歌单封面（§2026-11-07 第四轮：歌单页改成封面网格，四家字段名各不相同）。
 * 按候选键顺序取第一个非空；`//` 开头的协议相对地址补上 http:。
 */
function plCover(it, keys) {
  for (const k of keys) {
    const v = it && it[k];
    if (v) {
      const u = String(v);
      return u.startsWith('//') ? 'http:' + u : u;
    }
  }
  return '';
}

function plFilterKwList(raw) {
  return (raw || []).map((it) => ({
    id: String(it.id || ''),
    name: decodeEntities(it.name),
    author: decodeEntities(it.uname),
    cover: plCover(it, ['img', 'pic', 'cover']),
    // 实测：列表项里 `total` = 歌单里的歌曲数，`listencnt` = 播放量
    song_count: parseInt(it.total, 10) || 0,
    play_count: plCount(it.listencnt),
    digest: String(it.digest || '8'),
  })).filter((x) => x.id && x.name);
}

async function plListKw(tag, sort, page, limit) {
  const order = plSortOf('kw', sort) || 'hot';
  const pn = Math.max(1, page || 1);
  const n = limit || PL_PAGE_LIST;
  const [tid, ttype] = String(tag || '').split('-');
  const base = '&loginUid=0&loginSid=0&appUid=76039576';
  let url;
  if (!tag) {
    url = `https://wapi.kuwo.cn/api/pc/classify/playlist/getRcmPlayList?${base.slice(1)}`
      + `&pn=${pn}&rn=${n}&order=${order}`;
  } else if (ttype === '43') {
    // 实测：这条返回的**顶层是数组**（`[{name, list:[...]}, ...]`），要摊平后挑 songlist
    url = `https://mobileinterfaces.kuwo.cn/er.s?type=get_pc_qz_data&f=web&id=${tid}&prod=pc`;
  } else {
    url = `https://wapi.kuwo.cn/api/pc/classify/playlist/getTagPlayList?${base.slice(1)}`
      + `&pn=${pn}&id=${tid}&rn=${n}`;
  }
  const r = await fetchTextRetry(url);
  if (r.err) throw new Error('酷我歌单列表失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷我歌单列表返回异常');
  }
  if (ttype === '43' && tag) {
    // ⚠ 实测坑（2026-11-24 用户报"酷我的歌单老是取不到"）：`er.s` 的 `list` 里
    // **混着 songlist / album / artist / ad / list 五种条目**。以前把 album/list 也当
    // 歌单收下 —— 但它们的 id 不是歌单 id，拿去调 `pl.svc` 会返回 0 首，或者更糟：
    // 返回**别人的"默认列表"**（上千首不相干的歌），界面上就是"取不到歌"。
    // 歌单页只该收真正的 `songlist`；专区里的有声专辑等不是歌单，不在这里展示。
    // 接口正常时顶层一定是数组；返回 `{"result":"error"}` 说明该专区已下线
    // （实测「主题 / 轻音助眠」就是），明确报错比"这个分类下没有歌单"更好排查。
    if (!Array.isArray(j)) throw new Error('酷我该分类暂不可用（接口返回异常）');
    const out = [];
    for (const grp of j) {
      for (const it of (grp.list || [])) {
        if (it.type !== 'songlist') continue;
        out.push(...plFilterKwList([it]));
      }
    }
    return { total: out.length, page: 1, limit: out.length, list: out };
  }
  const d = j.data || {};
  return {
    total: parseInt(d.total, 10) || 0,
    page: parseInt(d.pn, 10) || pn,
    limit: parseInt(d.rn, 10) || n,
    list: plFilterKwList(d.data),
  };
}

async function plDetailKw(id, page) {
  const rn = PL_PAGE_SONG;
  const url = 'https://nplserver.kuwo.cn/pl.svc?op=getlistinfo'
    + `&pid=${encodeURIComponent(id)}&pn=${Math.max(0, (page || 1) - 1)}&rn=${rn}`
    + '&encode=utf8&keyset=pl2012&identity=kuwo&pcmp4=1&vipver=MUSIC_9.0.5.0_W1&newver=1';
  const r = await fetchTextRetry(url);
  if (r.err) throw new Error('酷我歌单详情失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷我歌单详情返回异常');
  }
  if (j.result !== 'ok') throw new Error('酷我歌单详情不可用（该歌单可能不是公开歌单）');
  // ⚠ 实测坑（§8.121.6）：**这条接口的 `duration` 是秒**
  // （《吻别》=302 → 05:02 ✓）；而**排行榜**那条 `ksong.s` 恰好相反 ——
  // 它的 `duration` 不是时长、`song_duration` 才是。同一平台两条接口两种口径。
  const songs = (j.musiclist || []).map((s) => ({
    platform: 'kw',
    id: String(s.id),
    name: decodeEntities(s.name),
    artist: decodeEntities(s.artist),
    album: decodeEntities(s.album),
    duration: (parseInt(s.duration, 10) || 0) * 1000,
    qualitys: ['128k', '320k', 'flac'],
  })).filter((x) => x.id);
  return {
    info: { name: decodeEntities(j.title), author: decodeEntities(j.uname), desc: decodeEntities(j.info) },
    total: parseInt(j.total, 10) || songs.length,
    page: (page || 1),
    limit: parseInt(j.rn, 10) || rn,
    songs,
  };
}

// ------------------------------------------------------------------ 酷狗
async function plTagsKg() {
  const r = await fetchText('http://www2.kugou.kugou.com/yueku/v9/special/getSpecial?is_smarty=1&');
  if (r.err) throw new Error('酷狗歌单分类失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷狗歌单分类返回异常');
  }
  // 实测：`data.tagids` 是**对象**（不是数组），键就是组名（主题/场景/年代/心情/语种/风格），
  // 值是 `{id, data:[{id, name, pname, parent_id}]}`。
  const groups = [recommendedGroup()];
  const ti = (j.data || {}).tagids || {};
  for (const name of Object.keys(ti)) {
    const kids = (ti[name].data || []).filter((x) => x && x.name)
      .map((x) => ({ id: String(x.id), name: decodeEntities(x.name) }));
    if (kids.length) groups.push({ name: decodeEntities(name), list: kids });
  }
  return groups;
}

async function plListKg(tag, sort, page, limit) {
  const t = plSortOf('kg', sort) || '5';
  const p = Math.max(1, page || 1);
  // 实测 2026-11-08：酷狗这条接口**默认只给 20 条**，但认 `pagesize`（36 → 36 条）。
  // 界面按视口算"整行整列"后传下来，就没有"最后一行只有两三个"的观感问题了。
  const n = limit || PL_PAGE_LIST;
  const url = tag
    ? `http://www2.kugou.kugou.com/yueku/v9/special/getSpecial?is_ajax=1&cdn=cdn&t=${t}&c=${tag}&p=${p}&pagesize=${n}`
    : `http://www2.kugou.kugou.com/yueku/v9/special/getSpecial?is_ajax=1&cdn=cdn&t=${t}&c=&p=${p}&pagesize=${n}`;
  const r = await fetchText(url);
  if (r.err) throw new Error('酷狗歌单列表失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷狗歌单列表返回异常');
  }
  const list = (j.special_db || []).map((it) => ({
    id: String(it.specialid || ''),
    name: decodeEntities(it.specialname),
    author: decodeEntities(it.nickname),
    cover: plCover(it, ['img', 'pic', 'cover']),
    // 实测：字段名是 `song_count`（不是 songcount）
    song_count: parseInt(it.song_count, 10) || 0,
    play_count: plCount(it.play_count),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return { total: 0, page: p, limit: n, list, noTotal: true };
}

async function plDetailKg(id) {
  // 实测：酷狗的"歌单详情"**不是 JSON 接口而是 HTML 页面**，靠正则抠 `global.data`。
  // 一次最多 9999 首、**不分页**（要分页必须走 `get_other_list_file`，那条要 signature）。
  const url = `http://www2.kugou.kugou.com/yueku/v9/special/single/${encodeURIComponent(id)}-5-9999.html`;
  const r = await fetchText(url);
  if (r.err) throw new Error('酷狗歌单详情失败: ' + r.err);
  const m = /global\.data = (\[[\s\S]+?\]);/.exec(r.text);
  if (!m) throw new Error('酷狗歌单详情解析失败（页面结构变了）');
  let arr;
  try {
    arr = JSON.parse(m[1]);
  } catch (e) {
    throw new Error('酷狗歌单详情 JSON 解析失败');
  }
  const mi = /global = \{[\s\S]+?name: "([^"]*)"[\s\S]+?pic: "([^"]*)"[\s\S]+?\};/.exec(r.text);
  const songs = (arr || []).map((s) => ({
    platform: 'kg',
    id: s.hash,
    extra: { album_id: s.album_id, album_audio_id: s.album_audio_id },
    cover: s.img ? String(s.img) : '',
    name: decodeEntities(s.songname),
    artist: (s.authors || []).map((a) => decodeEntities(a && a.author_name)).filter(Boolean).join('、')
      || decodeEntities(s.singername),
    album: decodeEntities(s.album_name),
    duration: (parseInt(s.duration, 10) || 0),   // 实测这条给的就是**毫秒**
    qualitys: ['128k', '320k', 'flac'],
  })).filter((x) => x.id);
  return {
    info: { name: mi ? decodeEntities(mi[1]) : '', author: '', desc: '' },
    total: songs.length, page: 1, limit: songs.length, songs, noPaging: true,
  };
}

// ------------------------------------------------------------------ 网易
async function plTagsWy() {
  const r = await fetchText('http://music.163.com/api/playlist/catalogue',
    { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' });
  if (r.err) throw new Error('网易歌单分类失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易歌单分类返回异常');
  }
  // 实测：`categories` = {分类序号 → 分类名}，`sub` = [{category: 序号, name: 标签名}]。
  // 取列表时用的是**标签名**（`cat=<name>`），所以这里的 id 直接放名字。
  const cats = j.categories || {};
  const groups = [recommendedGroup()];
  for (const key of Object.keys(cats)) {
    const kids = (j.sub || []).filter((s) => String(s.category) === String(key))
      .map((s) => ({ id: String(s.name), name: decodeEntities(s.name) }));
    if (kids.length) groups.push({ name: decodeEntities(cats[key]), list: kids });
  }
  return groups;
}

async function plListWy(tag, sort, page, limit) {
  const order = plSortOf('wy', sort) || 'hot';
  const limit2 = limit || PL_PAGE_LIST;
  const offset = limit2 * (Math.max(1, page || 1) - 1);
  const url = `http://music.163.com/api/playlist/list?cat=${encodeURIComponent(tag || '全部')}`
    + `&order=${order}&limit=${limit2}&offset=${offset}`;
  const r = await fetchText(url, { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' });
  if (r.err) throw new Error('网易歌单列表失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易歌单列表返回异常');
  }
  const list = (j.playlists || []).map((it) => ({
    id: String(it.id || ''),
    name: decodeEntities(it.name),
    author: decodeEntities((it.creator || {}).nickname),
    cover: plCover(it, ['coverImgUrl', 'img']),
    song_count: parseInt(it.trackCount, 10) || 0,
    play_count: plCount(it.playCount),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return { total: parseInt(j.total, 10) || 0, page: (page || 1), limit: limit2, list };
}

async function plDetailWy(id) {
  // 这条就是排行榜在用的同一条（免加密、带时长毫秒）；一次给整张。
  const r = await fetchText(`http://music.163.com/api/playlist/detail?id=${encodeURIComponent(id)}`,
    { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' });
  if (r.err) throw new Error('网易歌单详情失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易歌单详情返回异常');
  }
  const pl = j.result || {};
  const songs = (pl.tracks || []).map((s) => ({
    platform: 'wy',
    id: String(s.id),
    name: s.name,
    artist: (s.artists || s.ar || []).map((a) => a.name).join('、'),
    album: (s.album && s.album.name) || '',
    duration: s.duration || s.dt || 0,
    qualitys: ['128k', '320k', 'flac'],
  })).filter((x) => x.id && x.name);
  return {
    info: { name: pl.name || '', author: ((pl.creator || {}).nickname) || '', desc: pl.description || '' },
    total: songs.length, page: 1, limit: songs.length, songs, noPaging: true,
  };
}

// ------------------------------------------------------------------ 腾讯
async function txFcg(data) {
  // ⚠ 实测：`get_category_content`（按分类取歌单）**必须**带上下面这一整套参数，
  // 只写 `?format=json&platform=yqq.json&data=` 它会静默返回 `total_cnt: 0`。
  // 这套正是洛雪 `getListUrl` 里的形式，对 `get_playlist_by_tag` / 分类标签同样有效。
  const url = 'https://u.y.qq.com/cgi-bin/musicu.fcg?loginUin=0&hostUin=0&format=json'
    + '&inCharset=utf-8&outCharset=utf-8&notice=0&platform=wk_v15.json&needNewCode=0'
    + '&data=' + encodeURIComponent(JSON.stringify(data));
  const r = await fetchText(url, { Referer: 'https://y.qq.com/' });
  if (r.err) throw new Error('腾讯歌单接口失败: ' + r.err);
  try {
    return JSON.parse(r.text);
  } catch (e) {
    throw new Error('腾讯歌单接口返回异常');
  }
}

async function plTagsTx() {
  const j = await txFcg({
    tags: { method: 'get_all_categories', param: { qq: '' },
            module: 'playlist.PlaylistAllCategoriesServer' },
  });
  const vg = (((j.tags || {}).data) || {}).v_group || [];
  const groups = [recommendedGroup()];
  for (const g of vg) {
    const kids = (g.v_item || []).filter((x) => x && x.name)
      .map((x) => ({ id: String(x.id), name: decodeEntities(x.name) }));
    if (kids.length) groups.push({ name: decodeEntities(g.group_name), list: kids });
  }
  return groups;
}

async function plListTx(tag, sort, page, limit) {
  // ⚠ `order` 必须是**数字**：传字符串会被忽略、**静默退回默认排序**（= 最热），
  // 症状是"点最新跟点最热结果一模一样"。与 `get_category_content` 的 `titleid` 同一个坑。
  const order = parseInt(plSortOf('tx', sort) || '5', 10);
  const p = Math.max(1, page || 1);
  const n = limit || PL_PAGE_LIST;
  const data = tag
    ? { comm: { cv: 1602, ct: 20 },
        playlist: { method: 'get_category_content',
                    // ⚠ `titleid`/`category_id` 必须是**数字**：传字符串会静默返回 0 条
                    // （洛雪这边写的是 `id = parseInt(id)`，照抄它）。
                    param: { titleid: parseInt(tag, 10), caller: '0',
                             category_id: parseInt(tag, 10),
                             size: n, page: p - 1, use_page: 1 },
                    module: 'playlist.PlayListCategoryServer' } }
    : { comm: { cv: 1602, ct: 20 },
        playlist: { method: 'get_playlist_by_tag',
                    param: { id: 10000000, sin: n * (p - 1), size: n,
                             order, cur_page: p },
                    module: 'playlist.PlayListPlazaServer' } };
  const j = await txFcg(data);
  const d = ((j.playlist || {}).data) || {};
  let list = [];
  let total = 0;
  if (tag) {
    const c = d.content || {};
    total = parseInt(c.total_cnt, 10) || 0;
    list = (c.v_item || []).map((it) => {
      const b = it.basic || {};
      return { id: String(b.tid || ''), name: decodeEntities(b.title),
               author: decodeEntities((b.creator || {}).nick), song_count: 0,
               cover: plCover(b, ['cover_url_big', 'cover_url_medium', 'cover_url_small',
                                  'cover_url', 'cover', 'imgurl', 'pic']),
               play_count: plCount(b.play_cnt), digest: '8' };
    });
  } else {
    total = parseInt(d.total, 10) || 0;
    list = (d.v_playlist || []).map((it) => ({
      id: String(it.tid || ''), name: decodeEntities(it.title),
      author: decodeEntities((it.creator_info || {}).nick),
      cover: plCover(it, ['cover_url_big', 'cover_url_medium', 'cover_url_small',
                          'cover_url', 'cover', 'imgurl', 'pic']),
      song_count: (it.song_ids || []).length,
      play_count: plCount(it.access_num), digest: '8',
    }));
  }
  return { total, page: p, limit: n, list: list.filter((x) => x.id && x.name) };
}

async function plDetailTx(id) {
  // ⚠ 实测坑：lx 走的那条 GET `fcg_ucc_getcdinfo_byids_cp` 已经废了
  // （返回 `check privacy error!`，54 字节）—— **必须走这条 POST 备用接口**
  // （`uniform_get_Dissinfo`，免签名），一次给全（`song_num` 名义支持但不分页）。
  const r = await postJson('https://u.y.qq.com/cgi-bin/musicu.fcg',
    { Referer: 'https://y.qq.com/',
      'User-Agent': 'Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; WOW64; Trident/5.0)' },
    {
      comm: { cv: 4747474, ct: 24, format: 'json', inCharset: 'utf-8',
              outCharset: 'utf-8', platform: 'yqq.json', needNewCode: 1, uin: 0 },
      req_1: { module: 'music.srfDissInfo.aiDissInfo', method: 'uniform_get_Dissinfo',
               param: { disstid: parseInt(id, 10), userinfo: 1, tag: 1, orderlist: 1,
                        song_begin: 0, song_num: PL_PAGE_SONG, onlysonglist: 0, enc_host_uin: '' } },
    });
  if (r.err) throw new Error('腾讯歌单详情失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('腾讯歌单详情返回异常');
  }
  const d = ((j.req_1 || {}).data) || {};
  const di = d.dirinfo || {};
  const songs = (d.songlist || []).map((s) => ({
    platform: 'tx',
    id: s.mid || '',
    extra: { album_id: (s.album && s.album.mid) || '' },
    cover: (s.album && s.album.mid) ? txCover(s.album.mid) : '',
    name: s.name || '',
    artist: (s.singer || []).map((a) => a.name || '').join('、'),
    album: (s.album && s.album.name) || '',
    duration: (s.interval || 0) * 1000,
    qualitys: ['128k', '320k', 'flac'],
  })).filter((x) => x.id);
  return {
    info: { name: di.title || '', author: decodeEntities(di.nick), desc: decodeEntities(di.desc) },
    total: parseInt(d.total_song_num, 10) || songs.length,
    page: 1, limit: songs.length, songs, noPaging: true,
  };
}

// ------------------------------------------------------------------ 歌单搜索（§2026-09-23 第 4 轮）
/**
 * 歌单**搜索**：用户"在线音乐增加歌单搜索……与洛雪逻辑相同，请参照洛雪源代码实施"。
 *
 * 四个平台照样**全部免加密** —— 网易那条洛雪走的是 eapi（加密的 `/api/cloudsearch/pc`），
 * 我们换用老的 `/api/search/get/web?type=1000`（type=1000 = 歌单），效果一样且不用加密。
 * 返回结构刻意与 `playlists()` **完全一致** —— 界面上"歌单搜索结果"与"分类歌单列表"
 * 因此是同一个列表控件、同一套行渲染，点进去也都是同一个歌单详情。
 */

/** 酷我 `search.kuwo.cn/r.s` 返回的是**单引号伪 JSON**，照洛雪 `kw/util.js::objStr2JSON` 转 */
function kwObjStr2JSON(str) {
  return JSON.parse(String(str).replace(
    /('(?=(,\s*')))|('(?=:))|((?<=([:,]\s*))')|((?<={)')|('(?=}))/g, '"'));
}

async function plSearchKw(keyword, page, limit) {
  const url = 'https://search.kuwo.cn/r.s?all=' + encodeURIComponent(keyword)
    + `&pn=${Math.max(0, (page || 1) - 1)}&rn=${limit}`
    + '&rformat=json&encoding=utf8&ver=mbox&vipver=MUSIC_8.7.7.0_BCS37'
    + '&plat=pc&devid=28156413&ft=playlist&pay=0&needliveshow=0';
  const r = await fetchTextRetry(url);
  if (r.err) throw new Error('酷我歌单搜索失败: ' + r.err);
  let j;
  try {
    j = kwObjStr2JSON(r.text);
  } catch (e) {
    throw new Error('酷我歌单搜索返回异常');
  }
  const list = (j.abslist || []).map((it) => ({
    id: String(it.playlistid || ''),
    name: decodeEntities(it.name),
    author: decodeEntities(it.nickname),
    cover: plCover(it, ['pic', 'img', 'cover']),
    song_count: parseInt(it.songnum, 10) || 0,
    play_count: plCount(it.playcnt),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return { total: parseInt(j.TOTAL, 10) || list.length, page: page || 1, limit, list };
}

async function plSearchKg(keyword, page, limit) {
  const url = 'http://msearchretry.kugou.com/api/v3/search/special?keyword='
    + encodeURIComponent(keyword) + `&page=${page || 1}&pagesize=${limit}`
    + '&showtype=10&filter=0&version=7910&sver=2';
  const r = await fetchText(url);
  if (r.err) throw new Error('酷狗歌单搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('酷狗歌单搜索返回异常');
  }
  if (j.errcode !== 0) throw new Error('酷狗歌单搜索失败: errcode=' + j.errcode);
  const d = j.data || {};
  const list = (d.info || []).map((it) => ({
    id: String(it.specialid || ''),
    name: decodeEntities(it.specialname),
    author: decodeEntities(it.nickname),
    cover: plCover(it, ['imgurl', 'img', 'pic', 'cover']),
    song_count: parseInt(it.songcount, 10) || 0,
    play_count: plCount(it.playcount),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return { total: parseInt(d.total, 10) || list.length, page: page || 1, limit, list };
}

async function plSearchWy(keyword, page, limit) {
  const offset = limit * (Math.max(1, page || 1) - 1);
  // type=1000 = 歌单（洛雪走 eapi 的 `/api/cloudsearch/pc`，那条要加密）；
  // 这条老接口免加密，`result.playlists` 一样给 id/name/trackCount/playCount。
  const url = `http://music.163.com/api/search/get/web?s=${encodeURIComponent(keyword)}`
    + `&type=1000&limit=${limit}&offset=${offset}`;
  const r = await fetchText(url, { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' });
  if (r.err) throw new Error('网易歌单搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('网易歌单搜索返回异常');
  }
  const res = j.result || {};
  const list = (res.playlists || []).map((it) => ({
    id: String(it.id || ''),
    name: decodeEntities(it.name),
    author: decodeEntities((it.creator || {}).nickname),
    cover: plCover(it, ['coverImgUrl', 'img']),
    song_count: parseInt(it.trackCount, 10) || 0,
    play_count: plCount(it.playCount),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return {
    total: parseInt(res.playlistCount, 10) || list.length,
    page: page || 1, limit, list,
  };
}

async function plSearchTx(keyword, page, limit) {
  const url = 'http://c.y.qq.com/soso/fcgi-bin/client_music_search_songlist'
    + `?page_no=${Math.max(0, (page || 1) - 1)}&num_per_page=${limit}&format=json`
    + `&query=${encodeURIComponent(keyword)}&remoteplace=txt.yqq.playlist`
    + '&inCharset=utf8&outCharset=utf-8';
  const r = await fetchText(url, {
    Referer: 'http://y.qq.com/portal/search.html',
    'User-Agent': 'Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; WOW64; Trident/5.0)',
  });
  if (r.err) throw new Error('腾讯歌单搜索失败: ' + r.err);
  let j;
  try {
    j = JSON.parse(r.text);
  } catch (e) {
    throw new Error('腾讯歌单搜索返回异常');
  }
  if (j.code !== 0) throw new Error('腾讯歌单搜索失败: code=' + j.code);
  const d = j.data || {};
  const list = (d.list || []).map((it) => ({
    id: String(it.dissid || ''),
    name: decodeEntities(it.dissname),
    author: decodeEntities((it.creator || {}).name),
    cover: plCover(it, ['imgurl', 'cover', 'pic']),
    song_count: parseInt(it.song_count, 10) || 0,
    play_count: plCount(it.listennum),
    digest: '8',
  })).filter((x) => x.id && x.name);
  return { total: parseInt(d.sum, 10) || list.length, page: page || 1, limit, list };
}

const PL_SEARCHERS = { kg: plSearchKg, wy: plSearchWy, kw: plSearchKw, tx: plSearchTx };

/**
 * 搜歌单（结构与 `playlists()` 完全一致，所以界面能共用同一个列表）。
 *
 * @returns {Promise<{total, page, limit, list}>}
 */
async function playlistSearch(platform, keyword, page, limit) {
  const fn = PL_SEARCHERS[platform];
  if (!fn) {
    throw new Error(`暂不支持歌单搜索的平台: ${platform}（可选: ${Object.keys(PL_SEARCHERS).join('/')}）`);
  }
  const kw = String(keyword || '').trim();
  if (!kw) throw new Error('缺少搜索关键词');
  const n = Math.min(Math.max(Number(limit) || PL_PAGE_LIST, 1), 50);
  return fn(kw, page || 1, n);
}

// ------------------------------------------------------------------ 统一入口
const PL_TAGS = { kg: plTagsKg, wy: plTagsWy, kw: plTagsKw, tx: plTagsTx };
const PL_LISTS = { kg: plListKg, wy: plListWy, kw: plListKw, tx: plListTx };
const PL_DETAILS = { kg: plDetailKg, wy: plDetailWy, kw: plDetailKw, tx: plDetailTx };

/**
 * 某平台的歌单**分类分组**（两层：组名 + 组内标签），供界面那两个下拉用。
 * 每组都是 `{name, list: [{id, name}]}`；第一组固定是「热门推荐」（`id` 为空 = 不带分类）。
 *
 * `sorts` 是该平台真正支持的排序（见 `PL_SORT_LIST`）—— 界面按它决定画哪几个按钮
 * （网易那条老接口只有"最热"；腾讯只有"最热/最新"，没有"推荐"）。
 *
 * @returns {Promise<{groups: Array, sorts: string[]}>}
 */
async function playlistTags(platform) {
  const fn = PL_TAGS[platform];
  if (!fn) throw new Error(`暂不支持歌单的平台: ${platform}（可选: ${Object.keys(PL_TAGS).join('/')}）`);
  const groups = await fn();
  return { groups, sorts: PL_SORT_LIST[platform] || [] };
}

/**
 * 某个分类下的**歌单列表**（可翻页）。
 *
 * @param {string} group 组名（仅用于回显，取列表不看它）
 * @param {string} tag 组内标签 id（空串 = 热门推荐，走"无分类"那条路）
 * @param {'hot'|'new'} sort 排序
 * @param {number} [limit] 每页条数。界面按网格视口算"整行整列"后传下来
 *   （用户 2026-11-08："每页显示的数量希望能按窗口尺寸计算"）。
 *   四平台各自的上限实测都吃得下 100；酷狗原接口默认 20、其余 30，
 *   传 `pagesize` 后酷狗也能给任意条数。
 * @returns {Promise<{total, page, limit, list: Array}>}
 */
async function playlists(platform, group, tag, sort, page, limit) {
  const fn = PL_LISTS[platform];
  if (!fn) throw new Error(`暂不支持歌单的平台: ${platform}（可选: ${Object.keys(PL_LISTS).join('/')}）`);
  const n = Math.min(Math.max(Number(limit) || PL_PAGE_LIST, 1), 100);
  // `sort` 是**平台自己的取值**（见 `PL_SORT_LIST`），界面点哪个按钮就传哪个
  return fn(String(tag || ''), plSortOf(platform, sort), page || 1, n);
}

/**
 * **歌单详情**（歌）：结构与 `search()` / `chart()` **完全一致**
 * （id 仍是各平台取址认的那个字段），所以点歌/收藏/下载/歌词链路照样原样复用。
 *
 * @returns {Promise<{info, total, page, limit, songs: Array}>}
 */
async function playlistSongs(platform, id, page) {
  const fn = PL_DETAILS[platform];
  if (!fn) throw new Error(`暂不支持歌单的平台: ${platform}（可选: ${Object.keys(PL_DETAILS).join('/')}）`);
  if (!id) throw new Error('缺少歌单 id');
  return fn(String(id), page || 1);
}

module.exports = {
  search, searchMulti, chart, chartBoards,
  playlistTags, playlists, playlistSongs, playlistSearch,
  PLATFORM_NAMES, SEARCHERS, coverUrl, PL_SORT_LIST,
  // §8.250：「歌手」页的 artists.js 复用同一套带 Referer/Cookie 的 GET 封装
  fetchText,
  // §8.226：酷狗"这首歌有哪些档"判定，供探针单测
  kgQualitys,
};
