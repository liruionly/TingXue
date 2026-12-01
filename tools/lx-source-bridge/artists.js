/**
 * artists.js —— 「歌手」选项卡的数据来源（§8.250）。
 *
 * 用户（2026-11-07）："『歌手』选项卡其实最终是按『歌手』搜索歌曲……完全可以一次把歌手
 * 在线缓存到本地，每次打开软件联网时更新一次就行。"
 *
 * 做四件事：
 *   · `artistList(platform, initial)`    —— 按拼音首字母取一批歌手（含头像），用于建本地缓存；
 *   · `artistSearch(kw, limit, platform)`—— 关键词搜歌手（wy/tx/kg/kw 四家，头像刷新轮换要用）；
 *   · `artistSongs(platform, id, ...)`   —— **按歌手 id 直接取该歌手的热歌列表**（用户 2026-11-07
 *                                           "每个歌手是否有固定的歌曲列表可以直接取" → 有，不用按名字搜歌）；
 *   · `kgQualitys` 复用 `search.js` 的那份判定，避免两份口径。
 *
 * 实测（2026-11-07）：
 *   网易 artist/list 200（带 picUrl）、网易 type=100 200、QQ SingerListIndex 200（单页 80、
 *   带 singer_pic）、酷狗 singer/list 200（imgurl 含 {size} 占位）；**酷我 artistList 返回 0 条**
 *   （缺 csrf），故不进歌手库；但酷我 `search.kuwo.cn/r.s?ft=artist` 可用（含头像），
 *   只用于"刷新头像时换平台取"。
 *
 *   歌手热歌（都是"按 id 直取"，不是按名字搜歌）：
 *     · 网易 `music.163.com/api/artist/{id}` → hotSongs（固定 50 首）
 *     · 腾讯 `music.web_singer_info_svr/get_singer_detail_info` → songlist（可翻页）
 *     · 酷狗 `mobilecdn.kugou.com/api/v3/singer/song?singerid=` → data.info（可翻页）
 *       ⚠ 注意是 **song 单数**；`songs` 那个路径返回 "Access Deny"（实测）。
 */
'use strict';

const { fetchText, kgQualitys } = require('./search');

// 平台键：wy = 网易云，tx = 腾讯，kg = 酷狗，kw = 酷我；
// 与 `PLATFORM_NAMES` 的键一致，方便 UI 复用配色/名称。
const PLATFORM_NAMES = { wy: '网易云音乐', tx: '腾讯音乐', kg: '酷狗音乐', kw: '酷我音乐' };

/** 头像"刷新"的轮换顺序（用户 2026-11-07：酷狗 → 网易云 → 腾讯 → 酷我 → 回到酷狗） */
const COVER_PLATFORMS = ['kg', 'wy', 'tx', 'kw'];

/** 首字母 → 网易 `initial` 参数（'#' 用 0） */
function wyInitial(initial) {
  const s = String(initial || 'A').toUpperCase();
  if (s === '#' || s === '0') return 0;
  const c = s.charCodeAt(0);
  return c >= 65 && c <= 90 ? c : 0;
}

/** 首字母 → QQ `index` 参数（A=1 … Z=26，'#'=27） */
function txIndex(initial) {
  const s = String(initial || 'A').toUpperCase();
  if (s === '#' || s === '0') return 27;
  const c = s.charCodeAt(0);
  return c >= 65 && c <= 90 ? c - 64 : 27;
}

/** 统一成 UI 认的结构：`{name, cover, platform, id, songCount}` */
function normWy(a) {
  return {
    name: String(a.name || ''),
    cover: String(a.picUrl || a.img1v1Url || ''),
    platform: 'wy',
    id: String(a.id || ''),
    songCount: Number(a.musicSize || a.albumSize || 0) || 0,
  };
}

/**
 * 网易：按首字母的歌手列表。
 * `limit` 网易支持 1~100；`page` 从 1 起。
 */
async function wyList(initial, limit, page) {
  const offset = (Math.max(1, page || 1) - 1) * limit;
  const url = `https://music.163.com/api/artist/list?initial=${wyInitial(initial)}` +
              `&limit=${limit}&offset=${offset}`;
  const r = await fetchText(url, {
    Referer: 'https://music.163.com/',
    Cookie: 'appver=2.0.2',
  }, 10000);
  if (!r.text) throw new Error('网易歌手列表请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const arr = Array.isArray(j.artists) ? j.artists : [];
  return { total: j.more ? -1 : offset + arr.length, list: arr.map(normWy) };
}

/**
 * 网易：关键词搜歌手（type=100）。
 *
 * §2026-11-07：原来用的 `/api/search/get/web` 现在对服务端请求**一律**回
 * `{"code":405,"msg":"操作频繁，请稍候再试"}`（换 UA/Cookie/Referer 都一样，见
 * `_probe_wy_search.js` 的对比：老接口 `/api/search/get` 与 `/api/cloudsearch/pc`
 * 都正常）。所以这里改用老接口 —— 返回结构仍是 `result.artists / result.artistCount`，
 * 下游不用动。
 */
async function wySearch(keyword, limit) {
  const url = 'https://music.163.com/api/search/get?csrf_token=' +
              `&s=${encodeURIComponent(keyword)}&type=100&offset=0&total=true&limit=${limit}`;
  const r = await fetchText(url, {
    Referer: 'https://music.163.com/',
    Cookie: 'appver=2.0.2',
  }, 10000);
  if (!r.text) throw new Error('网易歌手搜索请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const arr = ((j.result || {}).artists) || [];
  return { total: ((j.result || {}).artistCount) || arr.length, list: arr.map(normWy) };
}

/** QQ：按首字母的歌手列表（单页固定 80，`page` 从 1 起） */
async function txList(initial, limit, page) {
  const payload = {
    comm: { ct: 24, cv: 0 },
    req_1: {
      module: 'music.musichallSinger.SingerList',
      method: 'GetSingerListIndex',
      param: {
        area: -100, sex: -100, genre: -100,
        index: txIndex(initial), sin: 0, cur_page: Math.max(1, page || 1),
      },
    },
  };
  const url = 'https://u.y.qq.com/cgi-bin/musicu.fcg?data=' +
              encodeURIComponent(JSON.stringify(payload));
  const r = await fetchText(url, { Referer: 'https://y.qq.com/' }, 10000);
  if (!r.text) throw new Error('QQ 歌手列表请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const d = ((j.req_1 || {}).data) || {};
  const arr = Array.isArray(d.singerlist) ? d.singerlist : [];
  return {
    total: Number(d.total || 0) || arr.length,
    list: arr.slice(0, limit).map((s) => ({
      name: String(s.singer_name || ''),
      cover: String(s.singer_pic || ''),
      platform: 'tx',
      id: String(s.singer_mid || ''),
      songCount: Number(s.musicSize || s.songNum || 0) || 0,
    })),
  };
}

const LISTERS = { wy: wyList, tx: txList };

/**
 * 按首字母取歌手列表。
 * @returns {Promise<{platform, initial, total, list: Array}>}
 */
async function artistList(platform, initial, limit, page) {
  const key = LISTERS[platform] ? platform : 'wy';
  const n = Math.min(100, Math.max(1, Number(limit) || 80));
  const data = await LISTERS[key](initial, n, page || 1);
  return Object.assign({ platform: key, initial: String(initial || 'A').toUpperCase() }, data);
}

/**
 * 腾讯：关键词搜歌手。
 * 走 smartbox（联想框）：`data.singer.itemlist` 里直接带 `mid` 与 `pic`，
 * 比 `SingerSearch` 稳（后者实测解析不到名字）。
 */
async function txSearch(keyword, limit) {
  const url = 'https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?key=' +
              encodeURIComponent(keyword) + '&format=json';
  const r = await fetchText(url, { Referer: 'https://y.qq.com/' }, 10000);
  if (!r.text) throw new Error('腾讯歌手搜索请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const arr = ((((j.data || {}).singer) || {}).itemlist) || [];
  return {
    total: arr.length,
    list: arr.slice(0, limit).map((s) => ({
      name: String(s.name || ''),
      cover: String(s.pic || '').replace('150x150', '300x300'),
      platform: 'tx',
      id: String(s.mid || ''),
      songCount: 0,
    })),
  };
}

/** 酷狗：singerid → 头像 URL（`imgurl` 里的 `{size}` 换成 240）。取不到返回 '' */
async function kgAvatar(singerid) {
  try {
    const r = await fetchText(
      `http://mobilecdn.kugou.com/api/v3/singer/info?singerid=${encodeURIComponent(singerid)}`,
      {}, 8000);
    if (!r.text) return '';
    const u = String(((JSON.parse(r.text).data) || {}).imgurl || '');
    return u ? u.replace('{size}', '240') : '';
  } catch (e) {
    return '';
  }
}

/**
 * 酷狗：关键词搜歌手。
 * ② 搜索结果只有 `singerid`/`singername`（没有头像）→ 对前 `avatarLimit` 个再查一次
 *    `singer/info` 拿 `imgurl`。头像只用于"换平台刷一张"的场景，所以只补前几个，
 *    不把整页都补一遍（每个多一次请求）。
 */
async function kgSearch(keyword, limit) {
  const url = 'http://mobilecdn.kugou.com/api/v3/search/singer?keyword=' +
              encodeURIComponent(keyword) + '&page=1&pagesize=' + limit;
  const r = await fetchText(url, {}, 10000);
  if (!r.text) throw new Error('酷狗歌手搜索请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const arr = Array.isArray(j.data) ? j.data : (((j.data || {}).info) || []);
  const out = [];
  for (const s of arr.slice(0, Math.min(limit, 3))) {
    out.push({
      name: String(s.singername || ''),
      cover: await kgAvatar(s.singerid),
      platform: 'kg',
      id: String(s.singerid || ''),
      songCount: 0,
    });
  }
  return { total: arr.length, list: out };
}

/**
 * 酷我：关键词搜歌手。
 * 这个接口回的是**单引号对象字面量**（不是 JSON），所以按 `{'` 切块、再逐字段正则抠
 * （与 `search.js` 里酷我搜索同一套办法）。头像 = 顶层 `BASEPICPATH` + 条目 `PICPATH`。
 */
async function kwSearch(keyword, limit) {
  const url = 'http://search.kuwo.cn/r.s?all=' + encodeURIComponent(keyword) +
              '&ft=artist&rn=' + limit + '&pn=0&rformat=json&encoding=utf8';
  const r = await fetchText(url, { Referer: 'http://www.kuwo.cn/' }, 10000);
  if (!r.text) throw new Error('酷我歌手搜索请求失败: ' + (r.err || r.status));
  const text = String(r.text);
  const base = (text.match(/'BASEPICPATH':'([^']*)'/) || [])[1] || '';
  const out = [];
  for (const b of text.split(/\{'/).slice(1)) {
    const pick = (k) => {
      const m = b.match(new RegExp(`'${k}':'([^']*)'`));
      return m ? m[1] : '';
    };
    const id = pick('ARTISTID');
    if (!id) continue;
    const pic = pick('PICPATH') || pick('ARTISTPIC');
    out.push({
      name: String(pick('ARTIST')).replace(/&nbsp;/g, ' ').trim(),
      cover: pic ? base + pic : '',
      platform: 'kw',
      id,
      songCount: Number(pick('SONGNUM')) || 0,
    });
    if (out.length >= limit) break;
  }
  return { total: out.length, list: out };
}

const SEARCHERS = { wy: wySearch, tx: txSearch, kg: kgSearch, kw: kwSearch };

/**
 * 关键词搜歌手（可按平台）。
 * @param {string} keyword
 * @param {number} limit
 * @param {string} platform wy | tx | kg | kw（默认 wy —— 其余平台只为"刷新头像换源"服务）
 * @returns {Promise<{total, list: Array}>}
 */
async function artistSearch(keyword, limit, platform) {
  const kw = String(keyword || '').trim();
  if (!kw) return { total: 0, list: [] };
  const key = SEARCHERS[String(platform || 'wy').toLowerCase()] ? String(platform || 'wy').toLowerCase() : 'wy';
  return SEARCHERS[key](kw, Math.min(50, Math.max(1, Number(limit) || 20)));
}

// ---------------------------------------------------------------- 歌手热歌（按 id 直取）

/** 网易热歌：`hotSongs`，固定 50 首（接口没有分页参数） */
async function wyArtistSongs(id, page, limit) {
  const url = `http://music.163.com/api/artist/${encodeURIComponent(id)}`;
  const r = await fetchText(url, { Referer: 'http://music.163.com/', Cookie: 'appver=2.0.2' }, 12000);
  if (!r.text) throw new Error('网易歌手歌曲请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const arr = Array.isArray(j.hotSongs) ? j.hotSongs : [];
  return {
    total: arr.length,
    page: 1,
    list: arr.map((s) => ({
      platform: 'wy',
      id: String(s.id),
      name: s.name,
      artist: (s.artists || s.ar || []).map((a) => a.name).join('、'),
      album: (s.album && s.album.name) || '',
      cover: ((s.album || {}).picUrl || ''),
      duration: s.duration || s.dt || 0,
      qualitys: ['128k', '320k', 'flac'],
    })),
  };
}

/** 腾讯热歌：`get_singer_detail_info`（sort=5 按热度；`sin/size` 翻页） */
async function txArtistSongs(id, page, limit) {
  const payload = {
    comm: { ct: 24, cv: 0 },
    req_1: {
      module: 'music.web_singer_info_svr',
      method: 'get_singer_detail_info',
      param: {
        sort: 5,
        singermid: String(id),
        sin: (Math.max(1, page || 1) - 1) * limit,
        size: limit,
      },
    },
  };
  const url = 'https://u.y.qq.com/cgi-bin/musicu.fcg?data=' +
              encodeURIComponent(JSON.stringify(payload));
  const r = await fetchText(url, { Referer: 'https://y.qq.com/' }, 12000);
  if (!r.text) throw new Error('QQ 歌手歌曲请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const d = ((j.req_1 || {}).data) || {};
  const arr = Array.isArray(d.songlist) ? d.songlist : [];
  return {
    total: Number(d.total_song_num || arr.length) || arr.length,
    page: page || 1,
    list: arr.map((s) => ({
      platform: 'tx',
      id: String(s.mid || ''),
      extra: { album_id: ((s.album || {}).mid) || '' },
      cover: (s.album && s.album.mid)
        ? `https://y.gtimg.cn/music/photo_new/T002R500x500M000${s.album.mid}.jpg` : '',
      name: s.name || s.title || '',
      artist: (s.singer || []).map((a) => a.name || '').join('、'),
      album: (s.album && s.album.name) || '',
      duration: (s.interval || 0) * 1000,
      qualitys: ['128k', '320k', 'flac'],
    })),
  };
}

/** 酷狗热歌：`singer/song`（注意是单数 song）；返回结构与搜索一致，但歌名在 `filename` 里 */
async function kgArtistSongs(id, page, limit) {
  const url = 'http://mobilecdn.kugou.com/api/v3/singer/song?singerid=' +
              encodeURIComponent(id) + '&page=' + (page || 1) + '&pagesize=' + limit;
  const r = await fetchText(url, {}, 12000);
  if (!r.text) throw new Error('酷狗歌手歌曲请求失败: ' + (r.err || r.status));
  const j = JSON.parse(r.text);
  const d = j.data || {};
  const info = Array.isArray(d.info) ? d.info : [];
  return {
    total: Number(d.total || info.length) || info.length,
    page: page || 1,
    list: info.map((s) => {
      // 这个接口没有 songname/singername，只有 `filename`："歌手 - 歌名"
      const fn = String(s.filename || '');
      const cut = fn.indexOf(' - ');
      const artist = cut > 0 ? fn.slice(0, cut).trim() : '';
      const name = cut > 0 ? fn.slice(cut + 3).trim() : fn.trim();
      const tpl = (((s.trans_param || {}).union_cover) || '');
      return {
        platform: 'kg',
        id: s.hash,
        extra: { album_id: s.album_id, album_audio_id: s.album_audio_id },
        cover: tpl ? tpl.replace('{size}', '480') : '',
        name,
        artist,
        album: s.album_name || '',
        duration: (s.duration || 0) * 1000,
        qualitys: kgQualitys(s),
      };
    }),
  };
}

const SONG_GETTERS = { wy: wyArtistSongs, tx: txArtistSongs, kg: kgArtistSongs };

/**
 * 按歌手 id 直接取热歌（用户 2026-11-07 的问题：有固定列表，不用按名字搜）。
 * @returns {Promise<{platform, page, total, list: Array}>}
 */
async function artistSongs(platform, id, page, limit) {
  const key = SONG_GETTERS[String(platform || 'wy').toLowerCase()] ? String(platform || 'wy').toLowerCase() : 'wy';
  const n = Math.min(200, Math.max(1, Number(limit) || 100));
  if (!id) return { platform: key, page: 1, total: 0, list: [] };
  const data = await SONG_GETTERS[key](id, page || 1, n);
  return Object.assign({ platform: key }, data);
}

module.exports = { artistList, artistSearch, artistSongs, PLATFORM_NAMES, COVER_PLATFORMS };
