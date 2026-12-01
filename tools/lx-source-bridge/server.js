/**
 * server.js —— MusicPlayer 外部音源桥接服务（洛雪 userApi 生态）
 *
 * 两种用法：
 *   1) 命令行：node server.js search kw 周杰伦
 *              node server.js url kw 400283071 [128k]
 *              node server.js sources
 *   2) HTTP 服务：node server.js --serve [port]
 *        GET  /health
 *        GET  /sources
 *        POST /reload               热重载 sources/ 目录（新增/更新/删除立即生效）
 *        GET  /search?platform=kw&q=周杰伦&limit=20
 *        GET  /url?platform=kw&id=400283071&quality=128k[&source=monster][&exclude=源A,源B]
 *        POST /scan                 重新加载音源并回报每项可用性（"扫描音源"按钮用；并发执行）
 *        POST /warmup               每个音源 × 每个平台各探一次，留下"初步排序"（并入盘）
 *        GET  /clear-cooldown       清失败源冷却 + 清取址限流桶
 *        GET  /clear-ratelimit      仅清取址限流桶
 *
 * 诊断日志（§2026-09-23 项①）：本进程的诊断信息走 **stderr**（见 blog()），由 Python 侧
 * 重定向到日志文件（`core/lx_bridge.py::bridge_log_path`）。因为程序打包后无控制台，
 * 若沿用 DEVNULL 则"node 异常退出/音源脚本报错"在磁盘上不留任何痕迹。设 `LX_BRIDGE_LOG=0`
 * 可关闭。
 *
 * 取址限流（§项 H）：/url 按"单位时间次数"限流（单曲桶 + 全局桶，令牌桶），超限返回 429
 * 且**不触达上游音源**——防止把公共音源打成反爬（实测连取约 40 次后多数源 timeout/ENOTFOUND）。
 *
 * §2026-09-25 改造一：**坏链 / 耗时账本加「动作」维度**。此前 `bad`（坏链）与 latency 共用
 * `平台\u0000音源` 一套键，而取址（resolveUrl）与取词（resolveLyric）**都**调 noteSrcFail/
 * noteSrcOk —— 于是"取地址失败"会把同一个源的"取词"也一起打成坏链（取词第一轮直接跳过它），
 * 这是要修的真 bug。现键改为 `动作\u0000平台\u0000音源`（动作 = url / lyric / pic），
 * 各链路各记各的账；旧键在 loadPriority 里迁成 `url\u0000…`（历史上主要由取址链路写入）。
 *
 * §2026-09-25 改造二：**「/lyric」支持 `full=1` 全量模式**（后台纠错用的较全面扫描）：
 * 放开源数上限、换独立总预算 `LX_LYRIC_FULL_BUDGET_MS`、忽略冷却与未实测的垫底、单轮跑完，
 * 但仍跳过 `isSrcBad("lyric", …)` 的明确坏链。非 full 模式行为保持不变。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const http = require('http');
const https = require('https');
const { loadSource } = require('./lx_host');
const { search, searchMulti, chart, chartBoards,
        playlistTags, playlists, playlistSongs, playlistSearch,
        PLATFORM_NAMES, coverUrl } = require('./search');
// §8.250：「歌手」选项卡 —— 按首字母取歌手 / 关键词搜歌手 / 按歌手 id 取热歌
// （只加新路由，不动老路由）
const { artistList, artistSearch, artistSongs } = require('./artists');

const SOURCE_DIR = path.join(__dirname, 'sources');
const SOURCES_CONFIG = path.join(SOURCE_DIR, 'config.json');
// §2026-09-23「初次进入的初步排序」落盘文件：{ts, rank:{...}, latency:{key:ms}, failed:[key]}
// 放在 sources/ 下（loadAllSources 只认 *.js，不会被当成音源脚本）
const RANK_FILE = path.join(SOURCE_DIR, '_rank.json');
// 防盗提示音判定：酷我等平台对 VIP 歌曲的免费解析常返回几秒试听片段
// （实测酷我防盗音约 181KB），小于该值视为"疑似防盗音/试听片段"而非完整歌曲
const ANTI_PIRACY_MIN_BYTES = 300 * 1024;

// ------------------------------------------------ §2026-09-23 参数解析 / 诊断（项①④）
/** 数值型环境变量解析：非法/非正数回落默认值，并 clamp 到 [min, max]。
 *
 * §2026-09-23（项④）：原来一律写 `Number(process.env.X || 默认)`。用户若把环境变量写成
 * 非数字（如 `LX_LOAD_CONCURRENCY=abc`），拿到的是 NaN，而 `Math.min(NaN, n)` 仍是 NaN，
 * 于是 `Array.from({length: NaN})` 得到**空数组** → 一个加载 worker 都不起、音源一个都
 * 加载不出来，表现为"所有音源都连不上"，**且磁盘上没有任何报错**（正是本次要治的"静默"）。
 * 现在统一走本函数：非法值回落默认，越界值夹到边界（写大了也不能一次把 CPU/内存打满）。
 */
function numEnv(name, def, min = 1, max = Number.MAX_SAFE_INTEGER) {
  const raw = Number(process.env[name]);
  let v = Number.isFinite(raw) && raw > 0 ? raw : def;
  if (v < min) v = min;
  if (v > max) v = max;
  return v;
}

/** 桥接服务诊断日志（写 stderr）。
 *
 * §2026-09-23（项①）：Python 侧原来把子进程 stdout/stderr 都设成 DEVNULL —— node 异常退出
 * （实测 exit code 1）或某个音源脚本启动即报错时，**磁盘上毫无痕迹**，"扫描音源失败"
 * 只能靠反复试来猜。现在 Python 侧把 stderr 重定向到日志文件（见
 * `core/lx_bridge.py::bridge_log_path`），本函数就负责往那里写。只记录"每次解析一行"
 * 这种低频事件，不做逐帧/热路径输出。
 */
const BRIDGE_LOG = process.env.LX_BRIDGE_LOG !== '0';
function blog(msg) {
  if (!BRIDGE_LOG) return;
  try {
    process.stderr.write(`[${new Date().toISOString()}] ${msg}\n`);
  } catch (e) { /* 日志写失败绝不能反过来影响取址 */ }
}

// ------------------------------------------------ §2026-09-19 取址超时/预算（项 B）
// 原实现每源 15s + 防盗音 HEAD 8s 且**无总预算**：单个候选源最坏 23s，客户端 30s
// 只够试 1~2 个源，后面的可用源根本没轮上就直接失败（"全部连接不上"的直接成因）。
// 现引入"总预算 + 每源短超时 + HEAD 短超时"，到点即返回已试明细（客户端可展示原因）。
const RESOLVE_BUDGET_MS = numEnv('LX_RESOLVE_BUDGET_MS', 9000, 1000, 120000);
const PER_SOURCE_MS = numEnv('LX_PER_SOURCE_MS', 5000, 300, 60000);
const HEAD_TIMEOUT_MS = numEnv('LX_HEAD_TIMEOUT_MS', 2500, 200, 30000);
// 防盗音 HEAD 校验开关：默认开（保护"点开只有几秒试听"的体验）；关掉可再省每次 2.5s
const ANTI_PIRACY_HEAD = process.env.LX_ANTI_PIRACY_HEAD !== '0';
// §8.224 起播前媒体前缀探测（借鉴 fnos_music_ext `probe_url`）：取址成功后 GET 前 4KB，
//   · 命中音频魔数（fLaC/OggS/RIFF/mp4/ID3/frame sync…）→ 放行；
//   · 返回 text/html、json、xml 或压缩内容 → 判废（HTML 登录页/接口报错/防盗链）；
//   · 顺带从 Content-Range/Content-Length 拿到**总大小**，替代原来的 HEAD 防盗音探测
//     （少一次请求）；探测超时、403/404 等**不拦截**（宁可放行，也不能因探测问题误杀）。
const PREFIX_PROBE = process.env.LX_PREFIX_PROBE !== '0';
const PREFIX_PROBE_MS = numEnv('LX_PREFIX_PROBE_MS', 2500, 200, 30000);
const PREFIX_PROBE_BYTES = 4096;
const PREFIX_REDIRECT_HOPS = 3;
// 失败源冷却：某音源**在某平台上**解析失败后，短期内不再优先尝试它（避免每次都被同一个坏源拖慢）
const SOURCE_COOLDOWN_MS = numEnv('LX_SOURCE_COOLDOWN_MS', 300000, 1000, 86400000);
// 音源脚本加载并发度（原为纯串行，18 个脚本冷启动很慢；并发 4 明显加快且不抢爆 CPU）
const LOAD_CONCURRENCY = numEnv('LX_LOAD_CONCURRENCY', 4, 1, 4);
// §2026-09-23（项②）「扫描音源」/scan 的并发度：扫描是用户主动发起、且会一次重载全部
// 已勾选音源的重操作，上限同样夹到 4，避免与后台加载叠加把机器打满
const SCAN_CONCURRENCY = numEnv('LX_SCAN_CONCURRENCY', 4, 1, 4);

// §2026-09-23（用户）「初次进入先扫一遍，留个初步排序」：把每个音源在每个平台**各探一次**，
// 把结果写进「秒连加分」的耗时表（并落盘，见 RANK_FILE），这样第一次点播就不是盲试。
const WARMUP_PLATFORMS = (process.env.LX_WARMUP_PLATFORMS || 'kw,wy,tx,kg')
  .split(',').map((s) => s.trim()).filter(Boolean);
const WARMUP_CONCURRENCY = numEnv('LX_WARMUP_CONCURRENCY', 4, 1, 8);
const WARMUP_PER_TRY_MS = numEnv('LX_WARMUP_PER_TRY_MS', 6000, 500, 60000);
// 初评用哪首歌：平台原生搜索拿 id，与音源无关，选个稳定的常见歌名即可
const WARMUP_KEYWORD = process.env.LX_WARMUP_KEYWORD || '爱情主演';
// 探针/初评选歌**跳过"测试音乐/试听片段"（几秒的那种）**：优先时长 >= 60s 的候选；
// 没有就先选时长未知的（至少不是已知短歌）；整页都短才退回第一条。
const PROBE_MIN_DURATION_MS = numEnv('LX_PROBE_MIN_DURATION_MS', 60000, 1000, 600000);

function pickProbeSong(list) {
  const arr = Array.isArray(list) ? list : [];
  if (!arr.length) return null;
  const full = arr.find((x) => Number(x && x.duration) >= PROBE_MIN_DURATION_MS);
  if (full) return full;
  const unknown = arr.find((x) => !(Number(x && x.duration) > 0));
  return unknown || arr[0];
}

// ------------------------------------------------ §2026-09-19 取址限流（项 H）
// 起因（如实）：调试期用探针对同一首歌连取约 40 次，随后多数源开始 timeout / ENOTFOUND
// —— 这是**音源侧的反爬限流**，表现就是用户反馈的"有时全部连接不上"。
//
// 额度按用户口径定（2026-09-19 反馈"点播 1 次 / 换源 8 次有点少，我源就有十几个"）：
//   · 一次点播最多 1（首取）+ 20（换源）= 21 次取址（换源上限见 ui_online_music `_fo_max`）
//   · 单曲桶突发 24 ≈ "4 次点播 + 20 次换源" 的额度，之后每 2s 恢复 1 次（约 30 次/分钟）
//   · 全局桶突发 96（约合 4 首歌的额度），之后每 1s 恢复 1 次（约 60 次/分钟）
// 注意这是**令牌桶**而非硬计数：突发额度用尽后按回填速率继续放行，所以"20 步换源"这种
// 一次性集中取址不会被误伤，真正被挡住的是"持续高频"（正是打爆音源的形态）。
const RL_ENABLED = process.env.LX_RATE_LIMIT !== '0';
const RL_SONG_CAP = numEnv('LX_RL_SONG_CAP', 24, 1, 10000);
const RL_SONG_REFILL_MS = numEnv('LX_RL_SONG_REFILL_MS', 2000, 10, 600000);
const RL_GLOBAL_CAP = numEnv('LX_RL_GLOBAL_CAP', 96, 1, 100000);
const RL_GLOBAL_REFILL_MS = numEnv('LX_RL_GLOBAL_REFILL_MS', 1000, 10, 600000);
// 桶表上限：按 (平台,id) 建桶，长期运行会积累；超过就淘汰最久未用的，防止内存缓慢增长
const RL_MAX_BUCKETS = numEnv('LX_RL_MAX_BUCKETS', 500, 16, 100000);

// ------------------------------------------------ §2026-09-19 歌词（项 O）
// 下载歌曲时顺带取歌词存成同名 .lrc（为后续字幕功能备料）。与取址的区别：
//   · 歌词**不是播放的必要条件** → 拿不到就返回空歌词，不抛错、不进失败源冷却；
//   · 因此也**不占用取址限流额度**（下载是低频操作，另有单次预算约束）。
const LYRIC_BUDGET_MS = numEnv('LX_LYRIC_BUDGET_MS', 7000, 1000, 120000);
const LYRIC_PER_SOURCE_MS = numEnv('LX_LYRIC_PER_SOURCE_MS', 4000, 300, 60000);
// 6 个起：不支持 lyric 的源基本"秒回空"，多试几个几乎不额外耗时，
// 但能显著提高"某个源恰好有这个歌词"的命中率（见 resolveLyric 的候选口径说明）。
const LYRIC_MAX_SOURCES = numEnv('LX_LYRIC_MAX_SOURCES', 6, 1, 64);
// §2026-09-25 改造二：`/lyric?full=1`（后台纠错用的较全面扫描）的**独立总预算**。
// 全量模式不再受 LYRIC_MAX_SOURCES(6) 限制、要跑遍全部已加载源，7s 明显不够 → 单独放宽到 30s
// （单源超时仍沿用 LYRIC_PER_SOURCE_MS，避免某个坏源独吞整段预算）。
const LYRIC_FULL_BUDGET_MS = numEnv('LX_LYRIC_FULL_BUDGET_MS', 30000, 1000, 300000);
// 洛雪 existTimeExp：判断歌词是否带时间轴（无时间轴 = 对字幕无用）
const LYRIC_EXIST_TIME_RE = /\[\d{1,2}:.*\d{1,4}\]/;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));


// 音源启用配置（sources/config.json，{disabled:[...]}）：未勾选（停用）的音源
// 不会被加载、搜索或取地址，由 /set-source 动态维护，热生效无需重启
let _sourceConfig = { disabled: [] };

function loadSourceConfig() {
  try {
    if (fs.existsSync(SOURCES_CONFIG)) {
      const cfg = JSON.parse(fs.readFileSync(SOURCES_CONFIG, 'utf8'));
      if (Array.isArray(cfg.disabled)) {
        _sourceConfig.disabled = cfg.disabled.filter((x) => typeof x === 'string');
      }
    }
  } catch (e) { /* 配置损坏/缺失时用默认（全部启用） */ }
  return _sourceConfig;
}

function saveSourceConfig() {
  try {
    fs.writeFileSync(SOURCES_CONFIG, JSON.stringify(_sourceConfig, null, 2), 'utf8');
    return true;
  } catch (e) {
    return false;
  }
}

function isSourceEnabled(file) {
  return !_sourceConfig.disabled.includes(file);
}

// 音源脚本内部常有未捕获的 Promise 拒绝（真实洛雪由渲染进程兜住），这里同样兜住。
// §2026-09-23（项①）：额外写进诊断日志 —— 这类"静默异常"正是 node 进程莫名退出
// （exit code 1、无任何输出）的头号嫌疑，不留痕迹就永远是猜。
const ghost = [];
process.on('unhandledRejection', (e) => {
  const m = String((e && e.message) || e);
  ghost.push(m);
  blog('[unhandledRejection] ' + m);
});
process.on('uncaughtException', (e) => {
  const m = 'uncaught: ' + String((e && e.message) || e);
  ghost.push(m);
  blog(m);
});

// ---------------------------------------------------------------- 音源加载

function readMeta(code, fallbackName) {
  const name = (code.match(/@name\s+([^\n*]+)/) || [, fallbackName])[1].trim();
  const version = (code.match(/@version\s+([^\n*]+)/) || [, '1'])[1].trim();
  const description = (code.match(/@description\s+([^\n*]+)/) || [, 'lx user api source'])[1].trim();
  const author = (code.match(/@author\s+([^\n*]+)/) || [, 'unknown'])[1].trim();
  const homepage = (code.match(/@homepage\s+([^\n*]+)/) || [, 'https://lx-music.com'])[1].trim();
  return { name, version, description, author, homepage };
}

/** 加载 sources/ 目录下全部音源脚本。未勾选（停用）的音源不执行脚本，
 *  只读取元数据生成 stub（ok:false），保证它们仍显示在列表中、可随时重新勾选 */
async function loadAllSources() {
  if (!fs.existsSync(SOURCE_DIR)) return [];
  const files = fs.readdirSync(SOURCE_DIR).filter((f) => f.toLowerCase().endsWith('.js'));
  // §2026-09-19（项 E）：按 LOAD_CONCURRENCY 并发加载（原为纯串行 await，18 个脚本
  // 冷启动要等很久，期间 /search、/url 只能空等）；结果按原文件顺序回填，保持稳定顺序。
  const slots = new Array(files.length);
  let next = 0;
  async function worker() {
    for (;;) {
      const i = next++;
      if (i >= files.length) return;
      const f = files[i];
      if (!isSourceEnabled(f)) {
        let meta;
        try {
          const code = fs.readFileSync(path.join(SOURCE_DIR, f), 'utf8');
          meta = readMeta(code, path.basename(f, '.js'));
        } catch (e) {
          meta = { name: path.basename(f, '.js') };
        }
        slots[i] = { file: f, name: meta.name, ok: false, sources: null, note: '已停用（未勾选）' };
        continue;
      }
      try {
        slots[i] = await loadOneFile(f);
        if (!slots[i].ok) blog(`[load] 不可用 ${f}: ${slots[i].note}`);
      } catch (e) {
        const note = '加载异常: ' + String((e && e.message) || e).slice(0, 80);
        slots[i] = { file: f, name: path.basename(f, '.js'), ok: false, note };
        blog(`[load] 异常 ${f}: ${note}`);
      }
    }
  }
  const n = Math.max(1, Math.min(LOAD_CONCURRENCY, files.length));
  await Promise.all(Array.from({ length: n }, () => worker()));
  return slots.filter(Boolean);
}

/** 加载单个音源脚本文件（供 /set-source 启用/停用后热替换） */
async function loadOneFile(file) {
  const code = fs.readFileSync(path.join(SOURCE_DIR, file), 'utf8');
  const meta = readMeta(code, path.basename(file, '.js'));
  ghost.length = 0;
  // 大音源（如六音 1.4MB 加密脚本）加载/初始化可能很慢，race 兜底超时
  const host = await Promise.race([
    Promise.resolve().then(() => loadSource(Object.assign({ script: code }, meta), { verbose: false, timeout: 30000 })),
    new Promise((_, rj) => setTimeout(() => rj(new Error('加载超时(>35s)')), 35000)),
  ]);
  for (let i = 0; i < 40 && !host.sources; i++) await sleep(150);
  const ok = !!host.sources;
  return {
    file,
    name: meta.name,
    ok,
    host,
    sources: host.sources,
    note: ok ? '' : ((host.errors[0] && host.errors[0].message) || ghost[0] || 'no-inited'),
  };
}

/** 音源条目 → HTTP 对外 JSON 形状 */
function sourcePublic(s) {
  return {
    name: s.name,
    file: s.file,
    ok: s.ok,
    enabled: isSourceEnabled(s.file),
    platforms: s.sources ? Object.keys(s.sources) : null,
    qualitys: s.sources
      ? Object.fromEntries(Object.entries(s.sources).map(([k, v]) => [k, v.qualitys || []]))
      : null,
    note: s.note,
  };
}

// ------------------------------------------------------- 初次进入的"初步排序"（warmup）
// §2026-09-23（用户）："初次进入软件时，把各个源在各个平台扫描一次，留个初步的排序。"
//
// 为什么值得做：排序用的"秒连加分"在第一次点播前是空的（谁都没记录 → 只能按候选原顺序
// 盲试），坏源/慢源要等被踩过一遍才沉下去。初评把 (音源 × 平台) 各探一次，先填好这张表。
//
// 三个必须守住的点：
//   · **只跑一次**：结果落盘到 RANK_FILE，下次启动直接读回（否则每次启动白扫 1~2 分钟）；
//   · **不占用取址限流**：这里直连各音源（不走 /url），所以 §项 H 那套令牌桶不受影响；
//   · **只采信"正面证据"**：探针每个平台只用了**一首**歌，所以"探不通"基本等于
//     "这个源解析不了这首歌"，而不是"这个源在该平台不行" —— 实测 64 个组合里 50 个探不通，
//     真拿它记冷却会大面积误伤。所以**成功才记耗时（排序依据），失败只记进清单供查看**。
let _rank = null;      // 最近一次初评的摘要（供 /sources 展示）
let _warmupRunning = false;   // 初评是否正在后台跑（避免重复点火）

/** 读回落盘的排序；启动时调用（没跑过初评就什么都没有）。 */
function loadRank() {
  try {
    if (!fs.existsSync(RANK_FILE)) return null;
    const j = JSON.parse(fs.readFileSync(RANK_FILE, 'utf8'));
    for (const [k, ms] of Object.entries(j.latency || {})) {
      if (typeof ms === 'number' && ms > 0) _srcLatency.set(k, ms);
    }
    _rank = j.rank || null;
    blog(`[warmup] 读回上次的初步排序：${Object.keys(j.latency || {}).length} 条耗时记录`);
    return _rank;
  } catch (e) {
    blog('[warmup] 读排序失败: ' + (e && e.message));
    return null;
  }
}

/** 把当前排序（耗时表 + 探不通清单）落盘。 */
function saveRank(failedKeys) {
  try {
    const latency = Object.fromEntries(_srcLatency.entries());
    fs.writeFileSync(RANK_FILE, JSON.stringify({
      ts: Date.now(), rank: _rank, latency,
      failed: failedKeys || (_rank && _rank.failedKeys) || [],
    }, null, 2), 'utf8');
    return true;
  } catch (e) {
    blog('[warmup] 排序落盘失败: ' + (e && e.message));
    return false;
  }
}

// ------------------------------------------------ §2026-09-23（用户）人工优先级管理 + 同址检测
//
// 起因（用户报，很重要）：某音源"连通性很好"，但对**任何**歌曲都返回**同一条直链** ——
// 三道校验（URL 合法 / 防盗音体积 / 抗盗 HEAD）全都过，于是成功 → 记耗时（很快）→
// preferred 变成它 →「秒连加分」把它扶到第一位 → **点哪首歌都播同一首**。
// 更糟的是客户端 `lx_url_cache` 按**歌曲 ID 逐条**缓存，毒直链会被写进每一首歌的缓存里。
//
// 两道防线：
//   ① 自动「同址检测」：同一个源、**不同歌曲 ID** 却返回**同一条直链** ≥ `SAMEURL_STRIKES` 次
//      （默认 **3** 首，用户 §2026-09-23 从 2 调到 3：2 首太敏感）→ **标红**，
//      排序垫底（用户口径："降级 + 标红，**不自动禁用**"，仍保留兜底机会）。
//      ⚠ 判据必须锁在"同源 × 不同曲"上：**跨音源**同链是**正常**的 —— 洛雪文档里就写着
//      "实测酷我系 13 个源都返回同一个 `*-lv.kuwo.cn/...mp3`"，按 URL 去重会大面积误伤。
//   ② 人工「优先级管理」：用户自己排的顺序。但按用户口径**"手动只做加权"** ——
//      "以后失效或者延迟大了可以自动用其他的替换，除了标红的"：所以手动名次折算成
//      一个**有限**的加权（不是硬覆盖），某个源冷却/明显变慢时自动仍会换别人；
//      而**标红的源不受加权抬升**，永远垫底。
// 落盘位置：默认在音源目录里（跟着音源目录走，换机器/换目录都不会串），
// 但允许用 `LX_PRIORITY_FILE` 覆盖 —— 探针/回归测试必须用它指向临时文件，
// 否则会写到用户**真实**的优先级配置上。
const PRIORITY_FILE = process.env.LX_PRIORITY_FILE || path.join(SOURCE_DIR, '_priority.json');
const MANUAL_BONUS_MS = numEnv('LX_MANUAL_BONUS_MS', 900, 0, 60000);  // 排第 1 名拿到的加权（虚拟耗时减免）
const MANUAL_STEP_MS = numEnv('LX_MANUAL_STEP_MS', 250, 0, 60000);    // 每往下一名少减多少
// §2026-09-23（用户）：默认从 2 首提到 **3 首** —— 2 首"太敏感"（偶发一次同链就标红，
// 而有些源在特定时段会短暂回错地址）。3 首仍能在"点哪首都是同一首"的毒链上很快触发。
const SAMEURL_STRIKES = numEnv('LX_SAMEURL_STRIKES', 3, 1, 10);       // 命中几首不同歌算"同址"
// §8.136③（用户 2026-09-24）：**坏链表**。连续失败够 `BAD_STRIKES` 次就标为"坏链"，
// 自动流程**第一轮不试它**；只有第一轮全军覆没才把坏链补上再走一遍（第二轮）。
// 任一成功**立刻恢复**（用户："成功 1 次恢复"）。阈值用户把"随口说的 10"收到 **5**。
// ⚠ 刻意**不做永久剔除** —— 源会自愈，硬排除会让可用源越来越少（用户原话也是"压到最低"，
//   不是"删掉"）。手动搜索**不受影响**：它照旧能试到坏链，而且**它的成功/失败同样记账**
//   （用户补充："手动搜索如果坏链搜索成功了，也应加入正常列表；反之也要加入计数"）。
const BAD_STRIKES = numEnv('LX_BAD_STRIKES', 5, 1, 100);

// 结构：{ order: {动作: {平台: [音源名…]}}, disabled: {平台: [音源名…]},
//         flags: {"平台\u0000源": {...}}, bad: {"动作\u0000平台\u0000源": {fails, ts}},
//         probe: {平台: {id, name}}, ts }
// §2026-09-25（改造一）：bad 的键加了「动作」前缀（url/lyric/pic），见下方 badKey 的说明。
// §8.180（用户）：`order` 也加了「动作」维度 —— 旧的 `{平台: […]}` 形状在 migrateOrder 里迁成
//   `{url: {平台: […]}}`（历史上界面只排过"取址"，所以一律归 url）；`disabled` 与 `flags`
//   **刻意保持按平台**：它们是"这个源我不用了 / 这个源标红"的**源级**属性，不该按动作分裂
//   （否则同一个源在三个页签里会出现三种禁用状态，用户会疯）。
let _prio = { order: {}, disabled: {}, flags: {}, bad: {}, probe: {}, ts: 0 };
const _sameUrlSeen = new Map();   // "平台\u0000源" → {url, ids:Set}（同址计数，只在内存）

const prioKey = (platform, name) => `${platform}\u0000${name}`;

// §2026-09-25（改造一）**坏链账本加「动作」维度** —— 修一个真 bug：
// 取址（resolveUrl）与取词（resolveLyric）原来**共用** prioKey(平台, 音源)，任一侧失败都会
// 记到同一个键。后果：某个源"取地址失败、但取词正常"时，取词链路也会把它当坏链（第一轮
// 直接跳过），白白丢掉本可取到歌词的源。现在键改成 `动作\u0000平台\u0000音源`，各链路各记
// 各的账；`_priority.json` 里的旧键（`平台\u0000音源`，历史上主要由取址链路写入）在
// loadPriority 里迁成 `url\u0000平台\u0000音源`（见 migrateBadLedger）。
const SRC_ACTIONS = new Set(['url', 'lyric', 'pic']);
const badKey = (scope, platform, name) => `${scope}\u0000${platform}\u0000${name}`;

/** §2026-09-25（改造一）：把 `_priority.json` 里读到的**旧坏链键**迁到带动作维度的新格式。
 *
 * 旧格式是 `平台\u0000音源`（无动作前缀）；历史上坏链几乎只由取址链路写入，所以一律迁成
 * `url\u0000平台\u0000音源`。判别很稳：**只有第一个 `\u0000` 前的片段不是已知动作**
 * （url/lyric/pic）时才算旧键 —— 旧键该片段是平台码（kw/wy/tx/kg/mg），不可能与动作同名。
 * 幂等：迁完的键首段是动作，再次加载不会被二次加前缀；同键冲突时合并（fails 相加、ts 取新），
 * 且逐字段保留，不丢任何字段。
 */
function migrateBadLedger(raw) {
  const out = {};
  for (const [k, v] of Object.entries(raw || {})) {
    const parts = String(k).split('\u0000');
    const isNew = parts.length === 3 && SRC_ACTIONS.has(parts[0]);
    const nk = isNew ? String(k) : `url\u0000${k}`;
    const e = (v && typeof v === 'object') ? v : { fails: Number(v) || 0, ts: 0 };
    const cur = out[nk];
    if (cur) {
      cur.fails = Number(cur.fails || 0) + Number(e.fails || 0);
      cur.ts = Math.max(Number(cur.ts || 0), Number(e.ts || 0));
      for (const [f, val] of Object.entries(e)) if (!(f in cur)) cur[f] = val;
    } else {
      out[nk] = Object.assign({}, e);
    }
  }
  return out;
}

/** §8.180（用户）：把 `_priority.json` 里**旧版**的 `order` 迁到"动作 × 平台"的新形状。
 *
 * 旧形状：`{平台: [音源名…]}`（顶层键是平台码）
 * 新形状：`{动作: {平台: [音源名…]}}`（顶层键是 url / lyric / pic）
 *
 * 判别与 `migrateBadLedger` 同一招：**顶层键不是已知动作名**就是旧格式；
 * 旧键是平台码（kw/wy/tx/kg/mg），不可能与动作同名 ⇒ 判别很稳、且**幂等**
 * （迁完顶层键都是动作，再次加载不会二次处理）。
 * 旧顺序原本就是"取址"的序（从前界面只有那一页），所以一律归到 `url` 下。
 */
function migrateOrder(raw) {
  const out = {};
  for (const [k, v] of Object.entries(raw || {})) {
    if (SRC_ACTIONS.has(k)) {
      // 新格式：k 是动作、v 是 {平台: [源名…]}（非对象就给个空壳，绝不让它变成数组下标）
      out[k] = (v && typeof v === 'object' && !Array.isArray(v)) ? Object.assign({}, v) : {};
    } else if (Array.isArray(v)) {
      // 旧格式：k 是平台码、v 是 [源名…] → 迁到 url
      if (!out.url) out.url = {};
      out.url[k] = v.slice();
    }
  }
  return out;
}

/** 读回人工优先级（没改过就什么都没有；坏文件不影响启动）。 */
function loadPriority() {
  try {
    if (!fs.existsSync(PRIORITY_FILE)) return _prio;
    const j = JSON.parse(fs.readFileSync(PRIORITY_FILE, 'utf8'));
    // 注意：**原地改** `_prio` 而不是整个换掉 —— 模块导出的就是这个对象，
    // 换掉会让 `module.exports._prio`（探针用）指向旧对象，测试立刻假过。
    _prio.order = migrateOrder(j.order);   // §8.180：旧 `{平台:[…]}` → `{url:{平台:[…]}}`
    _prio.disabled = j.disabled || {};
    _prio.flags = j.flags || {};
    _prio.bad = migrateBadLedger(j.bad);   // §2026-09-25：旧键迁成 `url\u0000平台\u0000源`
    _prio.probe = j.probe || {};
    _prio.ts = j.ts || 0;
    const _nOrd = Object.keys(_prio.order).reduce(
      (n, s) => n + Object.keys(_prio.order[s] || {}).length, 0);
    blog(`[priority] 读回人工优先级：${_nOrd} 条手动顺序（动作×平台）、`
      + `${Object.keys(_prio.flags).length} 个源标红、`
      + `${Object.keys(_prio.bad).length} 个源在坏链账本里`);
  } catch (e) {
    blog('[priority] 读回失败（忽略）: ' + (e && e.message));
  }
  return _prio;
}

function savePriority() {
  try {
    _prio.ts = Date.now();
    fs.writeFileSync(PRIORITY_FILE, JSON.stringify(_prio, null, 2), 'utf8');
    return true;
  } catch (e) {
    blog('[priority] 落盘失败: ' + (e && e.message));
    return false;
  }
}

/** 手动名次（0 起）或 null（没手动排过）。
 *
 * §8.180（用户）：**人工顺序也要按动作分开排** —— 用户："在「音源优先级管理」里加入
 * 「歌词源」和「封面源」选项卡，把这两项也加入进来。"
 * 于是 `order` 从 `{平台: [源名…]}` 改成 `{动作: {平台: [源名…]}}`（旧格式见 migrateOrder）。
 * 读法同样"取址那套键名可能不存在" ⇒ 一律 `(_prio.order[scope] || {})[platform] || []`。
 */
function manualRank(scope, platform, name) {
  const ord = (_prio.order[scope] || {})[platform] || [];
  const i = ord.indexOf(name);
  return i < 0 ? null : i;
}

const isSrcDisabled = (platform, name) => (_prio.disabled[platform] || []).includes(name);
const isSrcFlagged = (platform, name) => !!_prio.flags[prioKey(platform, name)];

/** 有效耗时（排序用，越小越先）= 实测/先验耗时 − 手动加权。手动顺序是**加权不是硬覆盖**。 */
function effCost(scope, platform, name) {
  let c = latencyOf(scope, platform, name);
  const r = manualRank(scope, platform, name);
  if (r !== null) c -= Math.max(0, MANUAL_BONUS_MS - r * MANUAL_STEP_MS);
  return c;
}

// ------------------------------------------------ §8.136③ 坏链表（两轮次）
let _badPersistTimer = null;

/** 失败计数是高频事件：合并成 3 秒写一次；**状态变化**（进/出坏链）才立刻写盘。 */
function _persistBadSoon() {
  if (_badPersistTimer) return;
  _badPersistTimer = setTimeout(() => { _badPersistTimer = null; savePriority(); }, 3000);
}

/** 该源在**某动作**上是不是"坏链"（连续失败已够 `BAD_STRIKES`）。
 *  §2026-09-25（改造一）：必须带上动作（url/lyric），否则"取址失败"会误伤取词。 */
function isSrcBad(scope, platform, name) {
  const e = _prio.bad[badKey(scope, platform, name)];
  return !!(e && Number(e.fails || 0) >= BAD_STRIKES);
}

/** 记账：失败 +1。够阈值那一刻**立刻落盘**（状态变化是关键时刻），平时合并写。 */
function noteSrcFail(scope, platform, name) {
  if (!platform || !name) return;
  const k = badKey(scope, platform, name);
  const wasBad = isSrcBad(scope, platform, name);
  const e = _prio.bad[k] || { fails: 0, ts: 0 };
  e.fails = Number(e.fails || 0) + 1;
  e.ts = Date.now();
  _prio.bad[k] = e;
  if (!wasBad && e.fails >= BAD_STRIKES) {
    savePriority();
    blog(`[bad] ${scope}:${platform} ${name} 连续失败 ${e.fails} 次 → 进坏链表（第一轮不再试它）`);
  } else {
    _persistBadSoon();
  }
}

/** 记账：成功 → **立刻恢复**（用户："成功 1 次恢复"）。手动搜索同样走这里。 */
function noteSrcOk(scope, platform, name) {
  if (!platform || !name) return;
  const k = badKey(scope, platform, name);
  if (!_prio.bad[k]) return;
  const wasBad = isSrcBad(scope, platform, name);
  delete _prio.bad[k];
  if (wasBad) {
    savePriority();
    blog(`[bad] ${scope}:${platform} ${name} 成功一次 → 移出坏链表`);
  } else {
    _persistBadSoon();
  }
}

/** 把（已排好序的）候选按"活跃表 / 坏链表"分开，**保持原顺序** —— 供两轮次使用。
 *  §2026-09-25（改造一）：按**当前动作**的账本分流（取词的坏链不再被取址的账本牵连）。 */
function splitByBad(scope, platform, all) {
  const good = [];
  const bad = [];
  for (const s of all) (isSrcBad(scope, platform, s.name) ? bad : good).push(s);
  return { good, bad };
}

/**
 * 清空坏链表（§8.140 用户："增加一个清理按钮"）。`platform === 'all'` 清全部。
 * 抽成独立函数是为了能被探针**单元级**验证（HTTP 处理函数没法离线调用）。
 * §2026-09-25（改造一）：键变成 `动作\u0000平台\u0000音源`，平台码在第 2 段（兼容旧两段键）。
 */
function clearBad(platform) {
  if (platform === 'all') {
    _prio.bad = {};
    return;
  }
  for (const k of Object.keys(_prio.bad)) {
    const parts = String(k).split('\u0000');
    const pl = parts.length >= 3 ? parts[1] : parts[0];
    if (pl === platform) delete _prio.bad[k];
  }
}

/**
 * 同址检测：同一个源、**不同歌曲 ID** 却返回同一条直链 → 累计不同的歌；够 SAMEURL_STRIKES 首
 * 就把它标红（写进 `_priority.json`，跨会话保留）→ 排序垫底、且不受手动加权抬升。
 * 直链一变就重新计数（源恢复正常会自动脱离标红之外的计数）。
 */
function checkSameUrl(platform, name, id, url) {
  const k = prioKey(platform, name);
  let st = _sameUrlSeen.get(k);
  if (!st || st.url !== url) st = { url, ids: new Set() };
  st.ids.add(String(id));
  _sameUrlSeen.set(k, st);
  if (st.ids.size >= SAMEURL_STRIKES) {
    const already = !!_prio.flags[k];
    _prio.flags[k] = { ids: [...st.ids], hits: st.ids.size, ts: Date.now() };
    if (!already) {
      savePriority();
      blog(`[priority] ${platform}·${name} **标红**：${st.ids.size} 首不同歌曲`
        + `返回同一条直链 → 排序垫底（未自动禁用，可在「优先级管理」里禁用）`);
    }
  }
}

/**
 * 每个平台固定的"探针歌"：与初评同一首（平台**原生搜索** WARMUP_KEYWORD 的第一条），
 * 并且**落盘复用** —— 这样"同一个源在今天/明天检测"用的是同一首歌，结果才能横向比。
 */
async function probeTargetFor(platform) {
  const hit = _prio.probe && _prio.probe[platform];
  // 命中缓存：旧版本落盘的没有 duration → 重挑一次；明确 <60s 的"测试音乐"也重挑。
  if (hit && hit.id && Number(hit.duration) >= PROBE_MIN_DURATION_MS) return hit;
  try {
    const list = await search(platform, WARMUP_KEYWORD, 8, 1);
    const s = pickProbeSong(list);
    const t = s ? { id: String(s.id), name: s.name,
                    duration: Number(s.duration) || 0 } : null;
    if (t) { _prio.probe[platform] = t; savePriority(); }
    return t || (hit && hit.id ? hit : null);
  } catch (e) {
    blog(`[priority] 探针歌搜索失败（${platform}）: ` + (e && e.message));
    return hit && hit.id ? hit : null;
  }
}

/** 「优先级管理」对话框要的全部数据：每平台按**生效顺序**排好的行 + 各自的记账状态。
 *
 * §8.180（用户）：现在**按动作各出一套**（取址 url / 歌词 lyric / 封面 pic），放进 `byAction`；
 * 同时保留顶层 `platforms` = `byAction.url` —— **老消费者（与老探针）拿到的还是取址口径**，
 * 不会因为我加了两个页签而行为突变。
 */
function prioritySnapshot() {
  const now = Date.now();
  const byAction = {};
  for (const scope of SRC_ACTIONS) byAction[scope] = {};
  for (const p of Object.keys(PLATFORM_NAMES)) {
    for (const scope of SRC_ACTIONS) {
      const rows = _sources
        .filter((s) => s.ok && s.sources && s.sources[p])
        .map((s) => {
          const lk = latKey(scope, p, s.name);
          const acts = (s.sources[p] || {}).actions;
          return {
            name: s.name,
            manualRank: manualRank(scope, p, s.name),
            disabled: isSrcDisabled(p, s.name),
            flagged: isSrcFlagged(p, s.name),
            flagInfo: _prio.flags[prioKey(p, s.name)] || null,
            // §8.136③：坏链表状态（界面可显示"连续失败 N 次 → 第一轮不试"）
            // §8.180：按**本动作**的账本（url/lyric/pic 各记各的）
            bad: isSrcBad(scope, p, s.name),
            fails: Number((_prio.bad[badKey(scope, p, s.name)] || {}).fails || 0),
            latencyMs: _srcLatency.has(lk) ? _srcLatency.get(lk) : null,
            cooledMs: Math.max(0, (_cooldownUntil.get(cdKey(scope, p, s.name)) || 0) - now),
            qualitys: (s.sources[p].qualitys || []).slice(0, 4),
            // §8.180：该源**声明**支持这个动作吗 —— 界面要能区分
            // "没声明"（大概率白试）与"声明了但还没排上"，不然用户没法判断该不该动它
            declares: Array.isArray(acts) && acts.includes(scope),
          };
        });
      // 用**与实链路完全同一口径**排序 → 界面显示的就是"实际生效顺序"，不做第二套算法
      sortBySpeed(rows, scope, p, '', now);
      const ord = (_prio.order[scope] || {})[p] || [];
      // §2026-09-23（用户）：界面要用右上角绿/红字显示"自动模式 / 手动模式"，
      // 判据就是"这个动作 × 这个平台有没有手动顺序"（有 → 加权生效 = 手动管理）。
      byAction[scope][p] = { label: PLATFORM_NAMES[p] || p, rows, manual: !!ord.length };
    }
  }
  return {
    ok: true, ts: _prio.ts || 0,
    platforms: byAction.url,        // 向后兼容：老消费者拿到的仍是**取址**口径
    byAction,                       // §8.180：动作 → 平台 → {label, rows, manual}
    probe: _prio.probe || {},
    env: { manualBonusMs: MANUAL_BONUS_MS, manualStepMs: MANUAL_STEP_MS,
           sameUrlStrikes: SAMEURL_STRIKES, cooldownMs: SOURCE_COOLDOWN_MS,
           badStrikes: BAD_STRIKES },   // §8.136③：连续失败几次进坏链
  };
}

/** 初评：每个音源 × 每个平台各探一次，**成功记耗时**、失败只进清单。返回摘要。 */
async function warmupSources(platforms) {
  // 由 /warmup 后台调用（客户端已立即返回），所以这里自己等音源加载完
  await waitSourcesLoaded();
  const plats = (Array.isArray(platforms) && platforms.length ? platforms : WARMUP_PLATFORMS)
    .filter((p) => typeof p === 'string' && PLATFORM_NAMES[p]);
  // 每个平台先用**平台原生搜索**拿一首真歌（与音源无关），当作探针目标。
  // 只用一首是有意的：不同源测不同的歌，耗时就没法横向比，排序也就没意义了。
  const targets = {};
  for (const p of plats) {
    try {
      const list = await search(p, WARMUP_KEYWORD, 8, 1);
      const s = pickProbeSong(list);
      targets[p] = s ? { id: s.id, name: s.name } : null;
    } catch (e) {
      targets[p] = null;
    }
  }
  const cands = _sources.filter((s) => s.ok && s.sources);
  const tasks = [];
  for (const s of cands) {
    for (const p of plats) {
      if (s.sources[p] && targets[p]) tasks.push({ s, p });
    }
  }
  blog(`[warmup] 开始：${cands.length} 个音源 × ${plats.length} 平台 = ${tasks.length} 个组合`
    + `（并发 ${WARMUP_CONCURRENCY}，单次上限 ${WARMUP_PER_TRY_MS}ms）`);
  let okN = 0, next = 0;
  const failedKeys = [];
  async function worker() {
    for (;;) {
      const i = next++;
      if (i >= tasks.length) return;
      const { s, p } = tasks[i];
      const qs = (s.sources[p].qualitys || []);
      const info = buildMusicInfo(p, targets[p].id, { name: targets[p].name });
      const t0 = Date.now();
      try {
        const url = await Promise.race([
          s.host.call(p, 'musicUrl', { musicInfo: info, type: qs[0] }),
          new Promise((_, rj) => setTimeout(() => rj(new Error('warmup-timeout')), WARMUP_PER_TRY_MS)),
        ]);
        if (typeof url === 'string' && /^https?:/.test(url)) {
          noteLatency('url', p, s.name, Date.now() - t0);   // 唯一写进排序的东西
          okN++;
        } else {
          failedKeys.push(`${p}·${s.name}`);
        }
      } catch (e) {
        failedKeys.push(`${p}·${s.name}`);
      }
      await sleep(0);   // 让出事件循环，避免 64 个任务把单线程 CPU 顶满
    }
  }
  const n = Math.max(1, Math.min(WARMUP_CONCURRENCY, Math.max(1, tasks.length)));
  await Promise.all(Array.from({ length: n }, () => worker()));
  _rank = { ts: Date.now(), platforms: plats, combos: tasks.length,
            ok: okN, fail: failedKeys.length, failedKeys };
  saveRank(failedKeys);
  blog(`[warmup] 完成：${tasks.length} 个组合，取到地址 ${okN}，没探到 ${failedKeys.length}`
    + '（失败只入清单、不记冷却，见上方说明）；已落盘');
  return _rank;
}

// ------------------------------------------------------- 歌曲 ID -> musicInfo

// 模块级当前已加载音源（服务模式）：`/reload` 热重载时整体替换，无需重启程序
let _sources = [];
let _loading = false;
let _loadingPromise = null;
// §2026-09-19（项 D）失败源冷却表：{key → 冷却截止时间戳}。
// 解析失败的源在冷却期内排到队尾（仍保留兜底机会），避免每次点播都被同一个坏源先拖一遍。
//
// §2026-09-23（用户）：**必须按 (平台 × 音源) 记账，不能"一个音源一个全局排名"** ——
// 同一个音源对不同平台的支持与速度并不相同（有的只支持酷我，有的网易快、腾讯慢）。
// 若用全局一把梭，在酷我上拖后腿的源会把它在网易上本来很好的优先位一起拖掉。
//
// §2026-09-25（改造一）：键与坏链/耗时账本**对齐**成 `动作\u0000平台\u0000音源`，但
// **只有取址（url）链路写冷却**（见 resolveUrl），所以运行时实际只会出现 `url\u0000…`；
// sortBySpeed 读冷却时按传入的动作读（取词/取封面读自己的键 → 天然读不到冷却，不参与垫底）。
const cdKey = (scope, platform, name) => `${scope}\u0000${platform}\u0000${name}`;
const _cooldownUntil = new Map();

// §2026-09-23「秒连加分」：记录音源在**某平台某动作**上的成功耗时（指数滑动平均，单位 ms）。
// 排序时同组内按耗时升序 —— 快的先试、慢的往后排。它与"失败冷却"互补：
// 冷却治"坏源"（连不上），耗时治"慢源"（连得上但拖时间）。
// 记账维度同样是 (动作 × 平台 × 音源)：取址 / 歌词 / 封面是三次不同的网络请求，
// 速度互不代表，混在一起会互相污染。
//
// 无记录者用**中性先验** LATENCY_PRIOR_MS 参与比较，而不是简单地"排最后"：
//   · 排最后 = 新导入的源永远轮不上（旧源哪怕很慢也一直占着前排），与"体验优先"相悖；
//   · 用中性先验后：比先验快的已知源排前、比先验慢的已知源排到未知源之后，
//     而"全是未知"时彼此相等 → 保持候选原有顺序（稳定排序），行为可预期。
const LATENCY_ALPHA = numEnv('LX_SOURCE_LATENCY_ALPHA', 0.4, 0.05, 1);
const LATENCY_PRIOR_MS = numEnv('LX_SOURCE_LATENCY_PRIOR_MS', 1500, 0, 60000);
const _srcLatency = new Map();
const latKey = (scope, platform, name) => `${scope}\u0000${platform}\u0000${name}`;

function noteLatency(scope, platform, name, ms) {
  const k = latKey(scope, platform, name);
  const prev = _srcLatency.get(k);
  _srcLatency.set(k, prev == null ? ms
    : Math.round(prev * (1 - LATENCY_ALPHA) + ms * LATENCY_ALPHA));
}

function latencyOf(scope, platform, name) {
  const v = _srcLatency.get(latKey(scope, platform, name));
  return v == null ? LATENCY_PRIOR_MS : v;
}

/** 内部键 → 人类可读标签。内部键形如 `动作\u0000平台\u0000音源`，
 *  `withScope=false` 时输出 `平台·音源`（冷却），`true` 时输出 `动作:平台·音源`（耗时）。 */
function labelOf(k, withScope) {
  const parts = String(k).split('\u0000');
  if (parts.length !== 3) return String(k);
  return withScope ? `${parts[0]}:${parts[1]}·${parts[2]}` : `${parts[1]}·${parts[2]}`;
}

/** 候选音源排序（取址/歌词/封面共用口径）：
 *   0) `leadTier`（可选，如歌词的"声明了 lyric 的源优先"）先定序；
 *   1) **标红**（同址源）垫底 —— 且**不受手动加权抬升**（用户口径"除了标红的"）；
 *   2) preferred（该平台最近成功的源，Python 侧从 URL 缓存带过来）最前；
 *   3) 该平台上冷却中的源垫底（仍保留兜底机会，不剔除）；`ignoreCooldown=true` 时**跳过本步**
 *      （`/lyric?full=1` 全量模式用：冷却与未实测都不该让源被垫底/排除）；
 *   4) 同组内按**有效耗时**升序 = 实测耗时（无记录用中性先验）**减去手动加权**
 *      （见 effCost：手动第 1 名 −MANUAL_BONUS_MS，每往下一名少 MANUAL_STEP_MS）。
 *      ⇒ 手动顺序是**加权不是硬覆盖**：某个源失效（冷却）或明显变慢时，自动仍会换别人。
 * 第 2/3/4 步都**只看本平台**的记账（见 cdKey / latKey），冷却按 `scope` 动作分别读。
 */
function sortBySpeed(all, scope, platform, preferred, now, leadTier, ignoreCooldown) {
  all.sort((a, b) => {
    if (leadTier) {
      const l = leadTier(a, b);
      if (l !== 0) return l;
    }
    const fa = isSrcFlagged(platform, a.name) ? 1 : 0;
    const fb = isSrcFlagged(platform, b.name) ? 1 : 0;
    if (fa !== fb) return fa - fb;
    const pa = a.name === preferred ? 0 : 1;
    const pb = b.name === preferred ? 0 : 1;
    if (pa !== pb) return pa - pb;
    if (!ignoreCooldown) {
      const za = ((_cooldownUntil.get(cdKey(scope, platform, a.name)) || 0) > now) ? 1 : 0;
      const zb = ((_cooldownUntil.get(cdKey(scope, platform, b.name)) || 0) > now) ? 1 : 0;
      if (za !== zb) return za - zb;
    }
    return effCost(scope, platform, a.name) - effCost(scope, platform, b.name);
  });
}

// ------------------------------------------------ §2026-09-19 取址限流实现（项 H）
// 令牌桶表：key → {tokens, ts}。ts 是"上次结算时刻"，回填时按整份时间片推进 ts
// （保留余数，避免每次结算都重置计时导致慢速回填被无限推后）。
const _rlBuckets = new Map();

/** 结算并读取桶状态（**不消耗**）；调用方确认两个桶都有余量后再统一扣减 */
function _rlProbe(key, cap, refillMs) {
  const now = Date.now();
  let b = _rlBuckets.get(key);
  if (!b) {
    b = { tokens: cap, ts: now };
    _rlBuckets.set(key, b);
  }
  const gained = Math.floor((now - b.ts) / refillMs);
  if (gained > 0) {
    b.tokens = Math.min(cap, b.tokens + gained);
    b.ts += gained * refillMs;
  }
  const waitMs = Math.max(0, refillMs - (now - b.ts));
  return { bucket: b, ok: b.tokens > 0, waitMs };
}

/** 桶表清理：超过上限时按 ts 淘汰最久未使用的一半（长期运行不缓慢涨内存） */
function _rlPrune() {
  if (_rlBuckets.size <= RL_MAX_BUCKETS) return;
  const entries = [..._rlBuckets.entries()].sort((a, b) => a[1].ts - b[1].ts);
  const drop = Math.floor(entries.length / 2);
  for (let i = 0; i < drop; i++) _rlBuckets.delete(entries[i][0]);
}

/**
 * 取址限流检查：单曲桶 + 全局桶**都过关才扣减**（避免只过了一个桶却被扣掉）
 * 返回 {ok:true} 或 {ok:false, scope, retryAfterS}
 */
function checkResolveRate(platform, id) {
  if (!RL_ENABLED) return { ok: true };
  _rlPrune();
  const g = _rlProbe('__global__', RL_GLOBAL_CAP, RL_GLOBAL_REFILL_MS);
  const s = _rlProbe(`song:${platform}:${id}`, RL_SONG_CAP, RL_SONG_REFILL_MS);
  if (!s.ok || !g.ok) {
    const scope = !s.ok ? 'song' : 'global';
    const waitMs = Math.max(s.ok ? 0 : s.waitMs, g.ok ? 0 : g.waitMs);
    return { ok: false, scope, retryAfterS: Math.max(1, Math.ceil(waitMs / 1000)) };
  }
  g.bucket.tokens -= 1;
  s.bucket.tokens -= 1;
  return { ok: true };
}

/** 清空限流桶（供「刷新音源」等显式用户操作重置，正常不需调用） */
function clearResolveRate() {
  _rlBuckets.clear();
}

/** 限流状态快照（诊断用）：全局剩余额度 + 当前跟踪的单曲桶数量 */
function rateLimitState() {
  const g = _rlProbe('__global__', RL_GLOBAL_CAP, RL_GLOBAL_REFILL_MS);
  return {
    enabled: RL_ENABLED,
    globalRemaining: g.bucket.tokens,
    globalCap: RL_GLOBAL_CAP,
    songCap: RL_SONG_CAP,
    songRefillMs: RL_SONG_REFILL_MS,
    globalRefillMs: RL_GLOBAL_REFILL_MS,
    trackedSongs: Math.max(0, _rlBuckets.size - 1),
  };
}

/** 等待音源加载/热重载完成（保证 /search、/url 等在加载中不被空候选 502） */
async function waitSourcesLoaded() {
  if (_loadingPromise) {
    try { await _loadingPromise; } catch (e) { /* 加载失败也已结束 */ }
  }
}

const ID_FIELD = { kw: 'songmid', tx: 'songmid', wy: 'id', kg: 'hash', mg: 'copyrightId' };

function buildMusicInfo(platform, id, extra) {
  const field = ID_FIELD[platform];
  if (!field) throw new Error('未知平台: ' + platform);
  const info = { name: 'unknown' };
  info[field] = String(id);
  Object.assign(info, extra || {});
  return info;
}

/** 读取请求体（POST） */
function readBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', () => resolve(''));
  });
}

/** HEAD 探测音频实际大小（字节）；探测失败返回 null（不拦截） */
function headContentLength(url, timeoutMs = 8000) {
  return new Promise((resolve) => {
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return resolve(null);
    }
    const mod = u.protocol === 'https:' ? https : http;
    const req = mod.request(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        method: 'HEAD',
        headers: { 'User-Agent': 'Mozilla/5.0', 'Referer': 'http://www.kuwo.cn/' },
      },
      (res) => {
        res.resume();
        const len = parseInt(String(res.headers['content-length'] || '0'), 10);
        resolve(Number.isFinite(len) && len > 0 ? len : null);
      }
    );
    req.setTimeout(timeoutMs, () => { req.destroy(); resolve(null); });
    req.on('error', () => resolve(null));
    req.end();
  });
}

/** §8.224 音频头魔数识别（只看前 4KB）；识别不了返回 '' */
function sniffAudioPrefix(buf) {
  if (!buf || buf.length < 4) return '';
  const tag = (off, s) => buf.slice(off, off + s.length).toString('latin1') === s;
  if (tag(0, 'fLaC')) return 'flac';
  if (tag(0, 'OggS')) return 'ogg';
  if (tag(0, 'RIFF') && tag(8, 'WAVE')) return 'wav';
  if (tag(0, 'FORM') && tag(8, 'AIFF')) return 'aiff';
  if (tag(0, 'ADIF') || tag(0, 'ADTS')) return 'aac';
  if (tag(0, 'MAC ')) return 'ape';
  if (tag(0, 'DSD ')) return 'dsf';
  if (tag(0, 'FRM8')) return 'dff';
  if (tag(4, 'ftyp')) return 'm4a';
  if (buf[0] === 0x30 && buf[1] === 0x26 && buf[2] === 0xB2 && buf[3] === 0x75) return 'wma';
  if (tag(0, 'ID3')) {
    // 跳过 ID3v2 头（长度是 syncsafe 整数），看标签后的真实音频头
    let off = 10;
    if (buf.length >= 10) {
      off += ((buf[6] & 0x7f) << 21) | ((buf[7] & 0x7f) << 14)
        | ((buf[8] & 0x7f) << 7) | (buf[9] & 0x7f);
    }
    if (off + 4 <= buf.length) {
      const inner = sniffAudioPrefix(buf.slice(off));
      if (inner) return inner;
    }
    return 'id3';   // 已带 ID3 标签（后面多半是 mp3/aac），前缀里看不到帧头
  }
  // MPEG 帧同步（mp3/aac）：允许前面有少量填充
  for (let i = 0; i + 1 < buf.length && i < 64; i++) {
    if (buf[i] === 0xff && (buf[i + 1] & 0xe0) === 0xe0) return 'mpeg';
  }
  return '';
}

/** Content-Type 是否**明确**不是音频（只认网页/接口类型；空/octet-stream 不算） */
function isNonAudioContentType(ct) {
  const t = String(ct || '').toLowerCase().split(';')[0].trim();
  if (!t) return false;
  if (t.indexOf('text/') === 0) return true;
  return ['application/json', 'application/xml', 'application/xhtml+xml',
    'application/javascript', 'application/problem+json',
    'application/problem+xml'].indexOf(t) >= 0;
}

/** §8.224 取前 4KB 做媒体前缀探测
 *
 * 返回 {ok, note, total, kind}：
 *   · `ok:false` 只在拿到**明确不是音频**的证据时（网页/接口/压缩内容）→ 调用方判废；
 *   · 传输失败/超时/4xx/识别不了魔数 → `ok:true` 但不拦截（避免误杀可用直链）。
 * `total` 是 Content-Range 或 Content-Length 给出的**完整文件大小**（KB 防盗音判据用它）。
 */
function probeAudioPrefix(url, timeoutMs = PREFIX_PROBE_MS) {
  return new Promise((resolve) => {
    const deadline = Date.now() + Math.max(200, Number(timeoutMs) || PREFIX_PROBE_MS);
    let settled = false;
    let currentReq = null;
    const finish = (r) => {
      if (settled) return;
      settled = true;
      try { if (currentReq) currentReq.destroy(); } catch (e) { /* 已结束 */ }
      resolve(r);
    };
    const inconclusive = (reason) => finish({
      ok: true, skip: true, reason, note: '', total: null, kind: '',
    });
    const go = (raw, hops) => {
      let u;
      try {
        u = new URL(raw);
      } catch (e) {
        return inconclusive('badurl');
      }
      if (!(u.protocol === 'http:' || u.protocol === 'https:')) return inconclusive('scheme');
      const left = deadline - Date.now();
      if (left <= 0) return inconclusive('timeout');
      const mod = u.protocol === 'https:' ? https : http;
      const req = mod.request({
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        method: 'GET',
        headers: {
          'User-Agent': 'Mozilla/5.0',
          'Referer': 'http://www.kuwo.cn/',
          'Accept-Encoding': 'identity',
          'Range': `bytes=0-${PREFIX_PROBE_BYTES - 1}`,
        },
      }, (res) => {
        const code = res.statusCode || 0;
        const loc = res.headers.location;
        if ([301, 302, 303, 307, 308].indexOf(code) >= 0 && loc && hops < PREFIX_REDIRECT_HOPS) {
          res.resume();
          return go(new URL(loc, raw).toString(), hops + 1);
        }
        // 4xx/5xx 只说明"探测被挡"，不说明文件坏 → 不拦截
        if (!(code === 200 || code === 206)) {
          res.resume();
          return inconclusive(`http${code}`);
        }
        const ct = String(res.headers['content-type'] || '');
        if (isNonAudioContentType(ct)) {
          res.resume();
          return finish({
            ok: false, skip: false, reason: 'content-type',
            note: `服务器返回网页/接口内容（${ct}）`, total: null, kind: '',
          });
        }
        const ce = String(res.headers['content-encoding'] || '');
        if (ce && !/^identity$/i.test(ce)) {
          res.resume();
          return finish({
            ok: false, skip: false, reason: 'content-encoding',
            note: `服务器返回压缩内容（${ce}），不是音频直链`, total: null, kind: '',
          });
        }
        let total = null;
        const cr = String(res.headers['content-range'] || '');
        const m = cr.match(/bytes\s+\d+-\d+\/(\d+|\*)/i);
        if (m && m[1] !== '*') {
          total = parseInt(m[1], 10);
        } else if (code === 200) {
          const cl = parseInt(String(res.headers['content-length'] || ''), 10);
          if (Number.isFinite(cl) && cl > 0) total = cl;
        }
        const chunks = [];
        let got = 0;
        const doneReading = () => {
          const buf = Buffer.concat(chunks);
          let kind = sniffAudioPrefix(buf);
          if (!kind && /^audio\//i.test(ct)) kind = 'audio';
          if (!kind) {
            // 头没看懂（少见格式 / ID3 标签大于前缀）不拦截
            return finish({
              ok: true, skip: true, reason: 'unknown-magic',
              note: total ? `${(total / 1024).toFixed(0)}KB·格式未知` : '格式未知',
              total, kind: '',
            });
          }
          const note = (total ? `${(total / 1024).toFixed(0)}KB` : '大小未知')
            + '·' + kind.toUpperCase();
          finish({ ok: true, skip: false, reason: '', note, total, kind });
        };
        res.on('data', (c) => {
          chunks.push(c);
          got += c.length;
          if (got >= PREFIX_PROBE_BYTES) {
            res.destroy();
            doneReading();
          }
        });
        res.on('end', doneReading);
        res.on('error', doneReading);
      });
      currentReq = req;
      req.setTimeout(Math.max(200, left), () => inconclusive('timeout'));
      req.on('error', () => inconclusive('error'));
      req.end();
    };
    go(url, 0);
  });
}

/** 防盗音/可播性检测：默认用 4KB 前缀探测（顺带拿总大小），关闭时退回 HEAD */
async function checkAudioSize(url, budgetLeftMs) {
  if (!PREFIX_PROBE) {
    const len = await headContentLength(url, HEAD_TIMEOUT_MS);
    if (len === null) return { ok: true, note: '' };  // 无法探测（chunked/HEAD失败）不拦截
    if (len < ANTI_PIRACY_MIN_BYTES) {
      return {
        ok: false,
        note: `疑似防盗提示音/试听片段（仅 ${(len / 1024).toFixed(0)}KB < ${(ANTI_PIRACY_MIN_BYTES / 1024).toFixed(0)}KB）`,
      };
    }
    return { ok: true, note: `${(len / 1024).toFixed(0)}KB` };
  }
  const cap = Math.max(200, Number(budgetLeftMs) || PREFIX_PROBE_MS);
  const left = budgetLeftMs && budgetLeftMs > 0 ? budgetLeftMs - 500 : cap;
  const probe = await probeAudioPrefix(url, Math.max(200, Math.min(PREFIX_PROBE_MS, left)));
  if (!probe.ok) return { ok: false, note: probe.note };
  if (probe.total !== null && probe.total > 0 && probe.total < ANTI_PIRACY_MIN_BYTES) {
    return {
      ok: false,
      note: `疑似防盗提示音/试听片段（仅 ${(probe.total / 1024).toFixed(0)}KB < ${(ANTI_PIRACY_MIN_BYTES / 1024).toFixed(0)}KB）`,
    };
  }
  return { ok: true, note: probe.note || '前缀探测通过' };
}

/** 依次尝试已加载音源，取回可播放地址（含防盗音过滤）
 *
 * §2026-09-19（项 B/C/D）：原实现"每源 15s + HEAD 8s、无总预算"，单个坏源就能吃掉
 * 客户端全部超时预算 → 后面的可用源没机会试（表现为"全部连接不上"）。现改为：
 *  - **总预算** RESOLVE_BUDGET_MS：到点立即收尾并返回已试明细，不再无限拖；
 *  - 每源超时 PER_SOURCE_MS、HEAD 超时 HEAD_TIMEOUT_MS（且预算将尽时跳过 HEAD）；
 *  - **失败源冷却** SOURCE_COOLDOWN_MS：刚失败的源短期内排到队尾/跳过（preferred 除外），
 *    避免每次点播都被同一个坏源先拖一遍；
 *  - preferred（该平台最近成功的源，Python 侧从 URL 缓存里带过来）排最前，通常一次命中。
 *
 * §2026-09-23（用户）：上面的"失败冷却 / preferred"以及新增的**「秒连加分」全部按平台
 * 分别记账**——同一音源对不同平台的支持与速度并不相同，用一个全局排名是错的。排序口径
 * 统一收在 sortBySpeed()：preferred 最前 → 本平台未冷却的 → 本平台冷却中的垫底；
 * 同组内按"本平台历史成功耗时"升序（快的先试）。
 *
 * §2026-09-19（项 G：播放失败换源）新增 `exclude`：音源名数组，**本次直接剔除、绝不尝试**。
 * 背景实测（id=597625246《流着泪说再见》13 个音源）：它们解析出的其实只有 **4 条不同直链**，
 * 5 个源指向同一条 `car-er.kuwo.cn/...M500003TyVdv4RL9Gq.mp3`、3 个源指向同一条
 * `kw-lv.kuwo.cn/...M500004KKFnX3MtFhd.mp3` —— 所以播放失败后只做"重解析/排到队尾"，
 * 极可能又拿回**同一条链**（用户实测："重新解析还是这个音源链接，依然播放不了"）。
 * 只有把已试过的源真正排除掉，才可能落到另一条直链上。
 */
/**
 * 试**一个**音源取址：调用 → 校验 → 防盗音体积 → 成功则「秒连加分」+ **同址检测**。
 * 只负责"试"和记账，**不碰**冷却表与失败清单 —— 那是调用方按语境决定的：
 *   · `resolveUrl`（正常点播）：失败/非法/防盗音都记本平台冷却；
 *   · 探针检测（`/priority/probe`）：用户手动试一下，**失败不记冷却**（否则点两下就把源打死了）。
 * 成功时更新的是"本平台"的耗时，并做同址检测（不同歌曲返回同一条直链 → 标红）。
 * 返回 `{ok:true, url, costMs, type, sizeNote}` 或 `{ok:false, error, reason, costMs}`。
 */
async function tryOneSource(s, platform, musicInfo, quality, budgetLeftMs) {
  const qs = (s.sources[platform].qualitys || []);
  const type = quality && qs.includes(quality) ? quality : qs[0];
  if (!type) return { ok: false, error: '该平台无可用音质', reason: 'noquality' };
  // 剩余预算不足该源的单源超时 → 按剩余预算截断，避免"最后一个源拖过总预算"
  const perTry = Math.max(800, Math.min(PER_SOURCE_MS, budgetLeftMs));
  const t0 = Date.now();
  let url;
  try {
    url = await Promise.race([
      s.host.call(platform, 'musicUrl', { musicInfo, type }),
      new Promise((_, rj) => setTimeout(() => rj(new Error('timeout')), perTry)),
    ]);
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e).slice(0, 80),
             reason: 'error', costMs: Date.now() - t0 };
  }
  const costMs = Date.now() - t0;   //「秒连加分」量的是**解析本身**的耗时（不含防盗音 HEAD）
  if (!(typeof url === 'string' && /^https?:/.test(url) && url.length <= 2048)) {
    return { ok: false, error: '返回内容非法: ' + String(url).slice(0, 60),
             reason: 'illegal', costMs };
  }
  // 防盗音过滤：酷我 VIP 歌曲的免费链接常为几秒试听片段（实测约 181KB）。
  // 预算将尽或开关关闭时跳过该探测（宁可先放出地址，也不要因此超时整体失败）。
  let sizeCheck = { ok: true, note: '跳过防盗音探测' };
  // §8.224：前缀探测与 HEAD 共用同一个开关；预算不够时跳过（宁可放行，也不能因此超时）
  const probeGuardMs = (PREFIX_PROBE ? PREFIX_PROBE_MS : HEAD_TIMEOUT_MS) + 300;
  if (ANTI_PIRACY_HEAD && budgetLeftMs > probeGuardMs) {
    sizeCheck = await checkAudioSize(url, budgetLeftMs);
  }
  if (!sizeCheck.ok) {
    return { ok: false, error: sizeCheck.note, reason: 'pirate', costMs };
  }
  noteLatency('url', platform, s.name, costMs);     // 成功 → 刷新**本平台**耗时
  // §2026-09-23 修【致命】：歌曲 ID 在 musicInfo 里是**平台专属字段名**（见 ID_FIELD：
  // kw/tx=songmid、kg=hash、wy=id、mg=copyrightId）。这里原来写死 `musicInfo.id` ——
  // 只有**网易云**取得到值，酷我/QQ/酷狗/咪咕全是 undefined，于是 `if (... && sid)` 恒假，
  // **同址检测在这些平台上从未执行过**。用户实测佐证：酷我上同一个源连续命中 10 首
  // 不同歌（00:49:02~00:49:25），全程"标红 0 个"，用户听到的就是"所有歌都是同一首"。
  // 为什么回归测试没抓到：老用例是**直接**调 `checkSameUrl('kw','X','id1',…)`，绕过了
  // 这一步的 ID 取值 —— 见 tests/_probe_bridge_priority.js 新增的 [M] 段（走真实链路）。
  const sid = musicInfo && (musicInfo[ID_FIELD[platform]] || musicInfo.id);
  if (sid) checkSameUrl(platform, s.name, sid, url);
  return { ok: true, url, costMs, type, sizeNote: sizeCheck.note };
}

/**
 * §8.226（用户 2026-11-02："酷狗只能下载128K"）：用户**明确选了音质**时，把"声明支持
 * 该档"的源排到前面。
 *
 * 起因：`tryOneSource` 对没声明该档的源会**自动降级**成它声明的最低档（`qs[0]`）。
 * 排序又是"preferred / 未冷却 / 秒连加分"优先，于是像 monster.js 这种只声明 `128k`
 * 的酷狗源一旦排前面，用户点 320K/无损也只会拿回 128K —— 后面明明有支持 320K/flac
 * 的源，却没机会被尝试。
 *
 * 只做**稳定分组**（组内保持原排序）：高音质源全失败时，低档源仍在后面兜底，
 * 不会把"能下 128K"变成"什么都下不到"。`quality` 为空（自动）时不分组。
 */
function partitionByQuality(list, platform, quality) {
  const q = String(quality || '').trim().toLowerCase();
  if (!q) return list;
  const yes = [];
  const no = [];
  for (const s of list) {
    const qs = (s.sources[platform] && s.sources[platform].qualitys) || [];
    const has = qs.some((x) => String(x || '').trim().toLowerCase() === q);
    (has ? yes : no).push(s);
  }
  return yes.concat(no);
}

async function resolveUrl(sources, platform, musicInfo, quality, preferred, exclude) {
  const deadline = Date.now() + RESOLVE_BUDGET_MS;
  const now = Date.now();
  const ex = new Set((exclude || []).map((s) => String(s).trim()).filter(Boolean));
  // §2026-09-23：被试用户**按平台禁用**的源在这里就剔除（连兜底都不参与）。
  const all = sources.filter((s) => s.ok && s.sources && s.sources[platform]
    && !ex.has(s.name) && !isSrcDisabled(platform, s.name));
  if (!all.length) {
    // 换源换到"无源可试"时给出明确原因，避免与"加载中/未勾选"混淆
    const e2 = new Error(ex.size
      ? `已排除全部候选音源（exclude=${[...ex].join(',')}）`
      : '当前没有可用音源（可能仍在加载，或音源管理中未勾选）');
    e2.tried = [];
    throw e2;
  }
  // 排序：preferred 最前 → 该平台未冷却的 → 该平台冷却中的垫底；同组内按"秒连加分"
  sortBySpeed(all, 'url', platform, preferred, now);

  const tried = [];
  // §8.136③：坏链**第一轮不试**，全都没戏才把坏链补上再走一遍（第二轮）。
  // §2026-09-25（改造一）：分流按**取址(url)**动作的账本（与耗时/冷却同一维度）。
  const { good, bad } = splitByBad('url', platform, all);
  // §8.226：明确选了音质时，"声明支持该档"的源优先（两组内都保持原排序）
  const goodQ = partitionByQuality(good, platform, quality);
  const badQ = partitionByQuality(bad, platform, quality);

  const runRound = async (list) => {
    for (const s of list) {
      if (Date.now() >= deadline) {
        tried.push({ source: '(全局预算耗尽)', error: `已达取址总预算 ${RESOLVE_BUDGET_MS}ms，剩余音源未尝试` });
        return null;
      }
      const r = await tryOneSource(s, platform, musicInfo, quality, deadline - Date.now());
      if (r.ok) {
        _cooldownUntil.delete(cdKey('url', platform, s.name));   // 成功 → 解除**本平台**冷却
        noteSrcOk('url', platform, s.name);                      // §8.136③ 成功 → 移出坏链表
        blog(`[url] ${platform} 命中 ${s.name}（${r.type}，${r.costMs}ms）`);
        return { url: r.url, viaSource: s.name, quality: r.type,
                 engine: PLATFORM_NAMES[platform] || platform, size: r.sizeNote };
      }
      tried.push({ source: s.name, error: r.error });
      // 「该平台无可用音质」不是源的过错，不记冷却、不记坏链（与原行为一致）
      if (r.reason !== 'noquality') {
        _cooldownUntil.set(cdKey('url', platform, s.name), Date.now() + SOURCE_COOLDOWN_MS);
        noteSrcFail('url', platform, s.name);                    // §8.136③ 失败 → 计数
      }
      blog(`[url] ${platform} ${s.name} 未取到（${r.reason}，${r.costMs || 0}ms）：${r.error}`);
    }
    return null;
  };

  const hit = await runRound(goodQ)
    || (badQ.length && Date.now() < deadline ? await runRound(badQ) : null);
  if (hit) return hit;
  const err = new Error(tried.some((t) => String(t.source).includes('预算耗尽'))
    ? `取址超时（已试 ${tried.length} 个音源）`
    : '所有音源均未能取回可播放地址');
  err.tried = tried;
  throw err;
}

/**
 * 取歌词（§项 O）：优先"提供音频的那个源"（preferred），再依次试其它**声明支持 lyric** 的源。
 *
 * 与 resolveUrl 的三个差别（有意为之）：
 *   · 只挑 `sources[platform].actions` 里声明了 `lyric` 的源，不做无谓尝试；
 *   · 拿不到**不抛错**、不进失败源冷却——歌词缺失不该让整个下载失败；
 *   · 复用同一份 musicInfo 构造（ID 字段按平台映射）。
 *
 * §2026-09-25（改造二）：新增 `full`（`/lyric?full=1`，后台纠错用的**较全面扫描**）：
 *   · 不再受 LYRIC_MAX_SOURCES(6) 限制 → 放开到**全部**已加载候选源；
 *   · 总预算换成独立的 LYRIC_FULL_BUDGET_MS（默认 30s；单源超时仍沿用 LYRIC_PER_SOURCE_MS）；
 *   · 排序**忽略冷却**（`ignoreCooldown=true`），未实测的源照常以中性先验参与，不垫底/不排除；
 *   · **仍跳过** `isSrcBad('lyric', …)` 的明确坏链（连续失败 >= BAD_STRIKES）；
 *   · 关闭 good/bad 两轮次，**一次跑完**。
 * `full` 为假时（默认）行为与改造前完全一致。
 */
async function resolveLyric(sources, platform, musicInfo, preferred, full) {
  full = !!full;
  const budgetMs = full ? LYRIC_FULL_BUDGET_MS : LYRIC_BUDGET_MS;
  const deadline = Date.now() + budgetMs;
  const now = Date.now();
  // 候选：**与取址同一口径**（只要该平台有条目就算候选）。不能只认"声明了 lyric action"的源：
  // 大量音源根本不写 `actions`（实测用户这 13 个可用源里只有 2 个声明了 lyric，只认声明会把
  // 能取到歌词的源全部排除掉）。改为"声明了的优先，未声明的照样兜底尝试"——试错成本很低，
  // 换源顺序见下面的排序。
  const all = sources.filter((s) => s.ok && s.sources && s.sources[platform]
    && !isSrcDisabled(platform, s.name));
  const declares = (s) => {
    const acts = (s.sources[platform] || {}).actions;
    return Array.isArray(acts) && acts.includes('lyric');
  };
  // 排序：声明了 lyric 的源优先，其余走与取址同一口径（preferred → 本平台未冷却 →
  // 「秒连加分」按本平台歌词历史耗时升序；歌词耗时与取址耗时分开记账，互不污染）。
  // 全量模式额外忽略冷却（第 3 步）：冷却/未实测都不该让源被垫底。
  sortBySpeed(all, 'lyric', platform, preferred, now,
    (a, b) => (declares(a) ? 0 : 1) - (declares(b) ? 0 : 1), full);
  const tried = [];
  // §8.136③：与取址**同一口径的两轮次** —— 坏链第一轮不试，全都没戏才补上再走一遍。
  // 手动搜索也走这里：它照样能试到坏链（第二轮），而且**成功/失败同样记账**
  // （用户补充："手动搜索如果坏链搜索成功了，也应加入正常列表；反之也要加入计数"）。
  // §2026-09-25（改造一）：分流/记账一律按 **lyric** 动作的账本（不再与取址共用键）。
  const { good, bad } = splitByBad('lyric', platform, all);

  const runRound = async (list, cap) => {
    for (const s of list.slice(0, cap)) {
      if (Date.now() >= deadline) {
        tried.push({ source: '(歌词预算耗尽)', error: `已达 ${budgetMs}ms` });
        return null;
      }
      const left = deadline - Date.now();
      const perTry = Math.max(800, Math.min(LYRIC_PER_SOURCE_MS, left));
      const t0 = Date.now();
      try {
        const r = await Promise.race([
          s.host.call(platform, 'lyric', { musicInfo }),
          new Promise((_, rj) => setTimeout(() => rj(new Error('timeout')), perTry)),
        ]);
        const costMs = Date.now() - t0;
        const txt = (v) => (typeof v === 'string' ? v : '');
        const lyric = (r && typeof r === 'object') ? txt(r.lyric) : '';
        if (lyric.trim()) {
          // §8.136③：**返回了东西就算连通** —— 哪怕没时间轴（那是"歌词不能用"，
          // 不是"这条链坏了"），所以先记成功再判时间轴。
          noteSrcOk('lyric', platform, s.name);
          // 洛雪 existTimeExp：无时间轴的歌词对字幕无用 —— 不能就此收工，继续试下一个源
          // （否则"某源只给纯文本歌词"会把后面本来有 LRC 的源全部挡掉）
          if (!LYRIC_EXIST_TIME_RE.test(lyric)) {
            tried.push({ source: s.name, error: '歌词无时间轴（对字幕无用）' });
            continue;
          }
          noteLatency('lyric', platform, s.name, costMs);   //「秒连加分」：记本平台歌词耗时
          return {
            lyric,
            tlyric: (r && typeof r === 'object') ? txt(r.tlyric) : '',
            rlyric: (r && typeof r === 'object') ? txt(r.rlyric) : '',
            lxlyric: (r && typeof r === 'object') ? txt(r.lxlyric) : '',
            viaSource: s.name, tried,
          };
        }
        tried.push({ source: s.name, error: '返回空歌词' });
        noteSrcFail('lyric', platform, s.name);             // §8.136③ 空返回 = 没连上
      } catch (e) {
        tried.push({ source: s.name, error: String((e && e.message) || e).slice(0, 80) });
        noteSrcFail('lyric', platform, s.name);             // §8.136③ 超时/抛错 = 没连上
      }
    }
    return null;
  };

  let hit;
  if (full) {
    // 全量模式：单轮跑完；只跳过**明确坏链**（连续失败 >= BAD_STRIKES），其余全部参与，
    // 且不做源数上限（cap = 候选总数）。
    const list = all.filter((s) => !isSrcBad('lyric', platform, s.name));
    hit = await runRound(list, list.length);
  } else {
    hit = await runRound(good, LYRIC_MAX_SOURCES)
      || (bad.length && Date.now() < deadline ? await runRound(bad, LYRIC_MAX_SOURCES) : null);
  }
  if (hit) return hit;
  return { lyric: '', tlyric: '', rlyric: '', lxlyric: '', viaSource: '', tried };
}

// ------------------------------------------------ §2026-09-21 封面（pic）
// 下载歌曲时顺带取封面 URL（与歌词同理：非必需，失败不抛错、不进失败源冷却）。
// 音源支持 `pic` action（实测多数源声明过：ikun / lx-music-source-free / 星海 / HYW 等）。
const PIC_BUDGET_MS = numEnv('LX_PIC_BUDGET_MS', 5000, 500, 120000);
const PIC_PER_SOURCE_MS = numEnv('LX_PIC_PER_SOURCE_MS', 3000, 300, 60000);
const PIC_MAX_SOURCES = numEnv('LX_PIC_MAX_SOURCES', 4, 1, 64);

async function resolvePic(sources, platform, musicInfo, preferred) {
  const deadline = Date.now() + PIC_BUDGET_MS;
  const declares = (s) => {
    const acts = (s.sources && s.sources[platform] || {}).actions;
    return Array.isArray(acts) && acts.includes('pic');
  };
  const all = sources.filter((s) => s.ok && s.sources && s.sources[platform]
    && !isSrcDisabled(platform, s.name));
  // 与取址/歌词同一口径：声明了 pic 的源优先，其余按 preferred → 本平台未冷却 → 秒连加分
  sortBySpeed(all, 'pic', platform, preferred, Date.now(),
    (a, b) => (declares(a) ? 0 : 1) - (declares(b) ? 0 : 1));
  const tried = [];
  // §8.136③：与取址/歌词同一口径的两轮次（坏链第一轮不试）
  // §2026-09-25（改造一）：按 **pic** 动作独立记账（封面失败不再拖累取址/取词账本）。
  const { good, bad } = splitByBad('pic', platform, all);

  const runRound = async (list) => {
    for (const s of list.slice(0, PIC_MAX_SOURCES)) {
      if (Date.now() >= deadline) return null;
      const left = deadline - Date.now();
      const perTry = Math.max(600, Math.min(PIC_PER_SOURCE_MS, left));
      const t0 = Date.now();
      try {
        const r = await Promise.race([
          s.host.call(platform, 'pic', { musicInfo }),
          new Promise((_, rj) => setTimeout(() => rj(new Error('timeout')), perTry)),
        ]);
        const costMs = Date.now() - t0;
        const url = (typeof r === 'string' ? r : (r && typeof r === 'object' && (r.url || r.picUrl || r.cover))) || '';
        if (/^https?:\/\//i.test(url)) {
          noteLatency('pic', platform, s.name, costMs);   //「秒连加分」：记本平台封面耗时
          noteSrcOk('pic', platform, s.name);             // §8.136③ 成功 → 移出坏链
          return { url, viaSource: s.name, tried };
        }
        tried.push({ source: s.name, error: '返回空/非法封面地址' });
        noteSrcFail('pic', platform, s.name);             // §8.136③ 没拿到 = 计数
      } catch (e) {
        tried.push({ source: s.name, error: String((e && e.message) || e).slice(0, 80) });
        noteSrcFail('pic', platform, s.name);
      }
    }
    return null;
  };

  const hit = await runRound(good)
    || (bad.length && Date.now() < deadline ? await runRound(bad) : null);
  if (hit) return hit;
  return { url: '', viaSource: '', tried };
}

// ------------------------------------------------------------------- HTTP

function json(res, code, obj) {
  const body = JSON.stringify(obj, null, 2);
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Access-Control-Allow-Origin': '*' });
  res.end(body);
}

/** 重载音源目录并替换当前加载（供 POST /reload 热重载，失败时保持旧源不变） */
async function reloadSources() {
  _loading = true;
  _cooldownUntil.clear();   // §2026-09-19 热重载 = 全部源都重新加载，冷却记录一并清零
  _srcLatency.clear();      // §2026-09-23 同理：脚本换了，"这个源多快"的旧记忆也不再可靠
  clearResolveRate();       // §项 H 同理：热重载是显式用户动作，限流桶一并重置
  _sameUrlSeen.clear();     // §2026-09-23 同址计数重新开始（**标红结论保留**，由用户在对话框里清）
  loadPriority();           // §2026-09-23 人工优先级是用户偏好，**不因刷新音源而丢**
  _loadingPromise = loadAllSources()
    .then((fresh) => { _sources = fresh; _loading = false; return fresh; })
    .catch((e) => { _loading = false; throw e; });
  return _loadingPromise;
}

async function startServer(port) {
  const server = http.createServer(async (req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const qp = u.searchParams;

    try {
      // 音源仍在后台加载/热重载时，先等待完成再处理**依赖音源**的业务请求（避免空候选 502）。
      // /search 是平台原生接口、不依赖音源，冷启动时无须等 16+ 个音源加载完（否则首次搜索
      // 会被拖到 15s+ 超时，见 2026-09-18 实测）。
      const needsSources = p === '/url' || p === '/lyric' || p === '/sources' || p === '/set-source' || p === '/reload' || p === '/scan';
      if (needsSources) await waitSourcesLoaded();

      if (p === '/health') {
        // §2026-09-23：顺手把「初步排序」的状态带上 —— /health **不等音源加载完**，
        // 所以客户端可以拿它做"毫秒级点火前的探路"（绝不会把界面卡住）。
        return json(res, 200, {
          ok: true, loading: _loading,
          rank: _rank, warmupRunning: _warmupRunning,
          sources: _sources.filter((s) => s.ok).map((s) => s.name),
        });
      }
      if (p === '/sources') {
        const now = Date.now();
        return json(res, 200, {
          loading: _loading,
          // §2026-09-19（项 E）状态可见：附带失败源冷却剩余（ms）与"从未成功过"标记，
          // 供 UI 提示"哪些音源当前不可用/正在冷却"。
          // §2026-09-23：冷却改为按 (平台×音源) 记账，键输出成可读的 `平台·音源`
          // （如 `kw·monster`），值仍是"剩余 ms"，UI 侧的取键/判正值逻辑无需改动。
          cooldown: Object.fromEntries(
            [..._cooldownUntil.entries()]
              .map(([k, v]) => [labelOf(k, false), Math.max(0, v - now)])
              .filter(([, ms]) => ms > 0)),
          // §2026-09-23「秒连加分」耗时快照（诊断用）：`动作:平台·音源` → 平均成功耗时(ms)
          latency: Object.fromEntries(
            [..._srcLatency.entries()].map(([k, v]) => [labelOf(k, true), v])),
          // §2026-09-23「初步排序」摘要：没跑过初评就是 null（客户端据此决定要不要点火）；
          // warmupRunning = 后台初评是否正在进行（客户端拿它显示"正在评测…"）
          rank: _rank,
          warmupRunning: _warmupRunning,
          // §项 H 限流状态：全局剩余额度、单曲桶参数（供诊断/排障）
          ratelimit: rateLimitState(),
          sources: _sources.map(sourcePublic),
        });
      }
      if (p === '/clear-cooldown') {
        // 手动清空失败源冷却（故障排除/用户点了"刷新音源"后立即重试全部源）
        // §项 H：一并清空限流桶 —— 该入口是**显式用户操作**（不可能被连点成滥用），
        // 用户被限流时点它即可立即恢复，比干等回填体验好。
        // §2026-09-23：冷却表按 (平台×音源) 记账，整体 clear() 即"所有平台的冷却全清"。
        // 「秒连加分」的耗时表**不清** —— 它是"速度记忆"而非"故障状态"，源没换就没必要忘。
        _cooldownUntil.clear();
        clearResolveRate();
        return json(res, 200, { ok: true, rateLimitCleared: true });
      }
      if (p === '/clear-ratelimit') {
        clearResolveRate();
        return json(res, 200, { ok: true, ratelimit: rateLimitState() });
      }
      if (p === '/set-source' && req.method === 'POST') {
        // 音源启用/停用（勾选管理）：写 sources/config.json 后热替换该音源
        const body = JSON.parse((await readBody(req)) || '{}');
        const file = String(body.file || '');
        if (!file || !/\.js$/i.test(file)) {
          return json(res, 400, { error: '缺少有效的 file 参数' });
        }
        const want = body.enabled !== false;
        if (!fs.existsSync(path.join(SOURCE_DIR, file))) {
          return json(res, 404, { error: '音源文件不存在: ' + file });
        }
        if (want) {
          _sourceConfig.disabled = _sourceConfig.disabled.filter((f) => f !== file);
        } else if (!_sourceConfig.disabled.includes(file)) {
          _sourceConfig.disabled.push(file);
        }
        if (!saveSourceConfig()) {
          return json(res, 500, { error: '音源配置保存失败' });
        }
        const idx = _sources.findIndex((s) => s.file === file);
        let entry;
        if (want) {
          if (idx >= 0 && _sources[idx].ok) {
            entry = _sources[idx];   // 已在内存且可用，直接恢复
          } else {
            entry = await loadOneFile(file);   // 新启用/上次失败 → 重新加载
          }
          if (idx >= 0) _sources[idx] = entry; else _sources.push(entry);
        } else {
          // 停用不删除：保留 stub 在列表中（enabled:false），以后可随时重新勾选
          const meta = readMeta(fs.readFileSync(path.join(SOURCE_DIR, file), 'utf8'), path.basename(file, '.js'));
          entry = { file, name: meta.name, ok: false, sources: null, note: '已停用（未勾选）' };
          if (idx >= 0) _sources[idx] = entry; else _sources.push(entry);
        }
        return json(res, 200, { ok: true, file, enabled: want, source: sourcePublic(entry) });
      }
      if (p === '/reload' && req.method === 'POST') {
        // 热重载 sources/ 目录：新增/更新/删除的音源脚本立即生效，无需重启程序
        const fresh = await reloadSources();
        return json(res, 200, {
          ok: true,
          loaded: fresh.length,
          sources: fresh.filter((s) => s.ok).map((s) => s.name),
          failed: fresh.filter((s) => !s.ok).map((s) => ({ name: s.name, note: s.note })),
        });
      }
      if (p === '/scan' && req.method === 'POST') {
        // 扫描已勾选音源：重新加载（默认全部启用项，也可指定 files），返回每项
        // {file, name, ok, note}，客户端据此把扫描失败的自动取消勾选。
        //
        // §2026-09-23（项②）：原实现是**逐个串行 await loadOneFile**。35 个音源时，
        // loadOneFile 单文件最坏可到 35s（它自己的 race 上限），串行总计必然超过客户端
        // 40s 超时 —— 用户看到的就是「桥接服务请求失败：timed out」。现在改为：
        //   · 按 SCAN_CONCURRENCY 并发加载（结果按原顺序回填，客户端看到稳定次序）；
        //   · **单个文件异常只记该文件失败，不中断整轮扫描**（原来一个文件抛错会让整个
        //     /scan 返回 500，后面的音源连扫都没扫到）；
        //   · 客户端另按批调用（见 core/lx_bridge.py::scan_sources），每批都能及时返回。
        const body = JSON.parse((await readBody(req)) || '{}');
        const wanted = Array.isArray(body.files) && body.files.length
          ? body.files.filter((f) => typeof f === 'string')
          : _sources.filter((s) => isSourceEnabled(s.file)).map((s) => s.file);
        const files = wanted.filter((f) => /\.js$/i.test(f) && fs.existsSync(path.join(SOURCE_DIR, f)));
        const results = new Array(files.length);
        let next = 0;
        async function scanWorker() {
          for (;;) {
            const i = next++;
            if (i >= files.length) return;
            const file = files[i];
            let entry;
            try {
              entry = await loadOneFile(file);
            } catch (e) {
              entry = {
                file, name: path.basename(file, '.js'), ok: false,
                note: '扫描异常: ' + String((e && e.message) || e).slice(0, 80),
              };
            }
            const idx = _sources.findIndex((s) => s.file === file);
            if (idx >= 0) _sources[idx] = entry; else _sources.push(entry);
            results[i] = { file, name: entry.name, ok: entry.ok, note: entry.ok ? '' : (entry.note || '') };
            blog(`[scan] ${file} → ${entry.ok ? '可用' : '失败: ' + results[i].note}`);
          }
        }
        const n = Math.max(1, Math.min(SCAN_CONCURRENCY, files.length));
        await Promise.all(Array.from({ length: n }, () => scanWorker()));
        const okN = results.filter((r) => r && r.ok).length;
        blog(`[scan] 完成：${files.length} 个音源，可用 ${okN}，失败 ${files.length - okN}（并发 ${n}）`);
        return json(res, 200, { ok: true, results: results.filter(Boolean) });
      }
      if (p === '/warmup' && req.method === 'POST') {
        // §2026-09-23（用户）："初次进入软件时，把各个源在各个平台扫描一次，留个初步的排序"。
        //
        // **立即返回、后台跑**：客户端只做一次"点火"，不持有长连接、也不等结果。
        // 为什么必须这样（实测教训）：让客户端把这条请求一直挂着等 ~45 秒，
        // **打包版（Nuitka）会在响应回来的那一刻整个进程消失** —— 开发版怎么都不复现
        // （无控制台、sys.stderr=None、跨线程碰控件都单独验过，都不是）。
        // 现在客户端毫秒级返回，进度/结果统一从 `/health`、`/sources` 的 `rank` 读
        // （客户端本来就在轮询），这条长尾工作彻底离开应用进程。
        if (_warmupRunning) return json(res, 200, { ok: true, running: true, rank: _rank });
        const body = JSON.parse((await readBody(req)) || '{}');
        const platforms = body.platforms;
        _warmupRunning = true;
        warmupSources(platforms)
          .catch((e) => blog('[warmup] 后台异常: ' + (e && e.message)))
          .then(() => { _warmupRunning = false; });
        return json(res, 200, { ok: true, started: true, running: true });
      }
      // ---- §2026-09-23（用户）「音源优先级管理」对话框的三个接口 ----
      if (p === '/priority') {
        if (req.method === 'POST') {
          const body = JSON.parse((await readBody(req)) || '{}');
          const pl = body.platform;
          // §8.180：本次操作作用在**哪个动作**上（缺省 url —— 老客户端不传也该按老行为走）
          const scope = SRC_ACTIONS.has(body.action) ? body.action : 'url';
          // §8.140（用户）：允许 `all` —— 目前只用于"清空坏链表"（跨平台一次清完）
          const allPlats = pl === 'all';
          if (!allPlats && !PLATFORM_NAMES[pl]) return json(res, 400, { error: '未知平台: ' + pl });
          if (Array.isArray(body.order)) {
            // 只收"该平台真正支持"的音源名，并把这些名字之外的支持项按原顺序补到后面 ——
            // 保证存下来的一定是**完整清单**（用户只调了前几个也 OK，不会因为漏传而丢源）
            const sup = _sources.filter((s) => s.ok && s.sources && s.sources[pl]).map((s) => s.name);
            const seen = new Set();
            const ord = [];
            for (const n of body.order) {
              if (sup.includes(n) && !seen.has(n)) { ord.push(n); seen.add(n); }
            }
            for (const n of sup) if (!seen.has(n)) ord.push(n);
            if (!_prio.order[scope]) _prio.order[scope] = {};
            _prio.order[scope][pl] = ord;
          }
          if (body.clearOrder) {          // 「使用自动管理」：撤销该动作 × 该平台的手动顺序
            // 注意不能用 `order: []` 来表达"清空" —— 那会被上面的补全逻辑填成完整清单，
            // 反而变成一份"新手动顺序"。所以要一个**显式**的删除动作。
            delete (_prio.order[scope] || {})[pl];
          }
          if (body.disable && body.disable.name) {
            // ⚠ §8.180 刻意**不带动作**：禁用是**源级**属性（"这个源我不用了"），
            //   三个动作页签共用同一个禁用状态 —— 否则同一个源会有三份互相矛盾的开关。
            const arr = new Set(_prio.disabled[pl] || []);
            if (body.disable.value === false) arr.delete(body.disable.name);
            else arr.add(body.disable.name);
            _prio.disabled[pl] = [...arr];
          }
          if (body.clearFlags) {          // 「重新判断标红」：清掉该平台的标红与同址计数
            for (const k of Object.keys(_prio.flags)) {
              if (String(k).split('\u0000')[0] === pl) delete _prio.flags[k];
            }
            for (const k of [..._sameUrlSeen.keys()]) {
              if (String(k).split('\u0000')[0] === pl) _sameUrlSeen.delete(k);
            }
          }
          if (body.clearBad) {            // §8.136③「清空坏链表」
            clearBad(allPlats ? 'all' : pl);
          }
          savePriority();
          blog(`[priority] 已更新 ${scope}·${pl}：手动顺序 `
            + `${((_prio.order[scope] || {})[pl] || []).length} 条、`
            + `禁用 ${(_prio.disabled[pl] || []).length} 个、标红 ${Object.keys(_prio.flags).length} 个`);
          return json(res, 200, prioritySnapshot());
        }
        return json(res, 200, prioritySnapshot());
      }
      if (p === '/priority/reset' && req.method === 'POST') {
        _prio.order = {};
        _prio.disabled = {};
        _prio.flags = {};
        _prio.bad = {};        // §8.136③ 坏链账本一并清空
        _sameUrlSeen.clear();
        savePriority();
        blog('[priority] 已恢复自动排序（手动顺序 / 按平台禁用 / 标红 / 坏链账本 全部清空）');
        return json(res, 200, prioritySnapshot());
      }
      if (p === '/priority/probe') {
        const pl = qp.get('platform') || 'kw';
        const name = qp.get('source') || '';
        const s = _sources.find((x) => x.name === name && x.ok && x.sources && x.sources[pl]);
        if (!s) return json(res, 200, { ok: false, error: '该音源不支持这个平台，或还没加载好' });
        const target = await probeTargetFor(pl);
        if (!target) return json(res, 200, { ok: false, error: '探针歌搜索失败（该平台搜索接口不通？）' });
        const rl = checkResolveRate(pl, target.id);
        if (!rl.ok) {
          return json(res, 200, {
            ok: false, rateLimited: true, retryAfterS: rl.retryAfterS, target,
            error: `检测过于频繁（约 ${rl.retryAfterS} 秒后可再试）`,
          });
        }
        const r = await tryOneSource(s, pl, buildMusicInfo(pl, target.id, { name: target.name }),
          qp.get('quality'), PER_SOURCE_MS);
        blog(`[priority] 检测 ${pl}·${name}（用《${target.name}》）：`
          + (r.ok ? `OK ${r.costMs}ms` : `失败 ${r.error}`));
        return json(res, 200, Object.assign(
          { platform: pl, source: name, target, flagged: isSrcFlagged(pl, name),
            disabled: isSrcDisabled(pl, name) }, r));
      }
      if (p === '/lyric') {
        const platform = qp.get('platform') || 'kw';
        const id = qp.get('id');
        if (!id) return json(res, 400, { error: '缺少 id 参数' });
        // §2026-09-25（改造二）：`full=1`（或 body 里的 full 字段）= 后台纠错用的**全量扫描**。
        // 非 full 时行为与前完全一致（不额外读 body、返回体不加字段）。
        let full = /^(1|true|yes)$/i.test(String(qp.get('full') || ''));
        if (!full && req.method === 'POST') {
          try {
            const body = JSON.parse((await readBody(req)) || '{}');
            full = body.full === true || /^(1|true|yes)$/i.test(String(body.full || ''));
          } catch (e) { /* 无效 body 不影响按非全量处理 */ }
        }
        const musicInfo = buildMusicInfo(platform, id, {
          name: qp.get('name') || 'unknown',
          album_id: qp.get('album_id') || undefined,
        });
        // 不占用取址限流额度（歌词不是播放必需，且下载是低频操作）
        const r = await resolveLyric(_sources, platform, musicInfo, qp.get('source'), full);
        const out = Object.assign({ platform, id }, r);
        if (full) out.full = true;   // 标明这是全量模式结果，便于客户端区分
        return json(res, 200, out);
      }
      if (p === '/search') {
        const platform = qp.get('platform') || 'kw';
        const kw = qp.get('q') || qp.get('keyword');
        if (!kw) return json(res, 400, { error: '缺少 q 参数' });
        const limit = qp.get('limit') || 20;
        const page = Number(qp.get('page')) || 1;
        // §2026-09-23 聚合搜索（与洛雪 `sourceId == 'all'` 同款）：并发搜全部平台，
        // 按平台顺序拼接 + 平台内按 id 去重。见 `search.js::searchMulti` 的详细说明。
        if (platform === 'all') {
          const r = await searchMulti(kw, limit, page);
          return json(res, 200, {
            platform: 'all', keyword: kw, page,
            count: r.songs.length, songs: r.songs,
            byPlatform: r.byPlatform,     // 供界面显示"各平台各贡献了几条"
          });
        }
        const list = await search(platform, kw, limit, page);
        return json(res, 200, { platform, keyword: kw, page, count: list.length, songs: list });
      }
      // §2026-09-23 **榜单**（用户："各平台的榜单可以做吗？洛雪有这个功能"）。
      // 两条路由分开：`/charts` 给"这个平台有哪些榜"（静态表，零网络），
      // `/chart` 才去取歌。界面先 `/charts` 填左栏、选中后再 `/chart` 拉右栏。
      if (p === '/charts') {
        const platform = qp.get('platform') || 'kw';
        const boards = chartBoards(platform);
        return json(res, 200, { platform, count: boards.length, boards });
      }
      if (p === '/chart') {
        const platform = qp.get('platform') || 'kw';
        const board = qp.get('board') || qp.get('id');
        if (!board) return json(res, 400, { error: '缺少 board 参数' });
        const songs = await chart(platform, board, qp.get('limit') || 30,
                                  Number(qp.get('page')) || 1);
        // 榜单名一并回填：界面左栏与标题都要用，省得前端再查一次表
        const hit = chartBoards(platform).find((x) => x.id === String(board));
        return json(res, 200, {
          platform, board: String(board), boardName: hit ? hit.name : '',
          page: Number(qp.get('page')) || 1, count: songs.length, songs,
        });
      }
      // §2026-09-23（用户第 3 轮）**歌单**：三层结构，各一条路由
      // （分类分组 / 歌单列表 / 歌单详情）。id 字段与 search/chart 同口径，
      // 所以详情回来的歌可以直接走既有取址链路。
      if (p === '/pl-tags') {
        const platform = qp.get('platform') || 'kw';
        const r = await playlistTags(platform);
        return json(res, 200, { platform, count: r.groups.length,
                                groups: r.groups, sorts: r.sorts });
      }
      if (p === '/playlists') {
        const platform = qp.get('platform') || 'kw';
        const data = await playlists(platform, qp.get('group') || '',
                                     qp.get('tag') || '', qp.get('sort') || 'hot',
                                     Number(qp.get('page')) || 1,
                                     Number(qp.get('limit')) || 0);
        return json(res, 200, Object.assign({ platform,
                                              group: qp.get('group') || '',
                                              tag: qp.get('tag') || '',
                                              sort: qp.get('sort') || 'hot' }, data));
      }
      // §8.250「歌手」选项卡：按首字母取歌手列表（建本地缓存用）
      //   /artist-list?platform=wy|tx&initial=A&limit=80&page=1
      if (p === '/artist-list') {
        const platform = qp.get('platform') || 'wy';
        const initial = (qp.get('initial') || 'A').toUpperCase();
        const data = await artistList(platform, initial,
                                      Number(qp.get('limit')) || 80,
                                      Number(qp.get('page')) || 1);
        return json(res, 200, data);
      }
      // §8.250「歌手」选项卡：关键词搜歌手（带头像）
      //   /artist-search?q=周杰伦&limit=20&platform=wy|tx|kg|kw
      //   platform 是"刷新头像时换平台取"用的；不传＝网易（保持老调用行为不变）。
      if (p === '/artist-search') {
        const kw = (qp.get('q') || '').trim();
        if (!kw) return json(res, 400, { error: '缺少 q 参数' });
        const platform = (qp.get('platform') || 'wy').toLowerCase();
        const data = await artistSearch(kw, Number(qp.get('limit')) || 20, platform);
        return json(res, 200, Object.assign({ keyword: kw, platform }, data));
      }
      // §8.250「歌手」选项卡：**按歌手 id 直取热歌**（用户 2026-11-07："每个歌手是否有
      // 固定的歌曲列表可以直接取" → 有；不用按名字搜歌）
      //   /artist-songs?platform=wy|tx|kg&id=...&page=1&limit=100
      if (p === '/artist-songs') {
        const platform = (qp.get('platform') || 'wy').toLowerCase();
        const id = (qp.get('id') || '').trim();
        if (!id) return json(res, 400, { error: '缺少 id 参数' });
        const data = await artistSongs(platform, id,
                                       Number(qp.get('page')) || 1,
                                       Number(qp.get('limit')) || 100);
        return json(res, 200, data);
      }
      if (p === '/pl-search') {
        const platform = qp.get('platform') || 'kw';
        const kw = (qp.get('q') || '').trim();
        if (!kw) return json(res, 400, { error: '缺少 q 参数' });
        const data = await playlistSearch(platform, kw, Number(qp.get('page')) || 1,
                                          qp.get('limit') || 30);
        return json(res, 200, Object.assign({ platform, keyword: kw }, data));
      }
      if (p === '/playlist') {
        const platform = qp.get('platform') || 'kw';
        const id = qp.get('id');
        if (!id) return json(res, 400, { error: '缺少 id 参数' });
        const data = await playlistSongs(platform, id, Number(qp.get('page')) || 1);
        return json(res, 200, Object.assign({ platform, id: String(id) }, data));
      }
      if (p === '/pic') {
        const platform = qp.get('platform') || 'kw';
        const id = qp.get('id');
        if (!id) return json(res, 400, { error: '缺少 id 参数' });
        // §2026-09-21（洛雪同思路）：**先取平台原生封面**——搜索结果自带的 cover、
        // 或腾讯按 albummid 拼、网易查歌曲详情。原生拿得到就不问音源（音源常返回通用图，
        // 用户实测"下载的全是网易的图标"就是这么来的）。
        try {
          const native = await coverUrl(platform, id, {
            cover: qp.get('cover') || '',
            album_id: qp.get('album_id') || '',
          });
          if (native) {
            return json(res, 200, { platform, id, url: native,
                                    viaSource: '（平台原生）', tried: [] });
          }
        } catch (e) { /* 原生取不到 → 退回音源 */ }
        const musicInfo = buildMusicInfo(platform, id, {
          name: qp.get('name') || 'unknown',
          album_id: qp.get('album_id') || undefined,
        });
        const r = await resolvePic(_sources, platform, musicInfo, qp.get('source'));
        return json(res, 200, Object.assign({ platform, id }, r));
      }
      if (p === '/url') {
        const platform = qp.get('platform') || 'kw';
        const id = qp.get('id');
        if (!id) return json(res, 400, { error: '缺少 id 参数' });
        // §项 H 限流：单位时间内取址次数超限 → 直接 429（**不触达上游音源**）。
        // 放在取址前，才能真正起到"保护音源不被自己打爆"的作用。
        const rl = checkResolveRate(platform, id);
        if (!rl.ok) {
          return json(res, 429, {
            error: rl.scope === 'song'
              ? `同一首歌取址过于频繁（限制：${RL_SONG_CAP} 次突发、之后约每 ${Math.round(RL_SONG_REFILL_MS / 1000)} 秒恢复 1 次）`
              : `取址请求过于频繁（全局限制：${RL_GLOBAL_CAP} 次突发、之后约每 ${Math.round(RL_GLOBAL_REFILL_MS / 1000)} 秒恢复 1 次）`,
            rateLimited: true,
            scope: rl.scope,
            retryAfterS: rl.retryAfterS,
            limit: rateLimitState(),
          });
        }
        const musicInfo = buildMusicInfo(platform, id, {
          name: qp.get('name') || 'unknown',
          album_id: qp.get('album_id') || undefined,
        });
        // §项 G：exclude = 逗号分隔的音源名（播放失败换源用，硬跳过）
        const exclude = (qp.get('exclude') || '').split(',').map((s) => s.trim()).filter(Boolean);
        const r = await resolveUrl(_sources, platform, musicInfo, qp.get('quality'), qp.get('source'), exclude);
        return json(res, 200, Object.assign({ platform, id }, r));
      }
      return json(res, 404, { error: '未知路径: ' + p });
    } catch (e) {
      return json(res, 502, { error: e.message, tried: e.tried || undefined });
    }
  });

  server.listen(port, '127.0.0.1', () => {
    console.log(`[lx-bridge] 已启动 http://127.0.0.1:${port}`);
    console.log('[lx-bridge] 可用音源: ' + _sources.filter((s) => s.ok).map((s) => s.name).join(', ') || '(无)');
  });
  return server;
}

// ------------------------------------------------------------------- CLI

async function main() {
  const args = process.argv.slice(2);

  if (args[0] === '--serve') {
    const port = Number(args[1]) || 38120;
    loadSourceConfig();   // 启动即加载音源启用配置（勾选状态）
    loadPriority();       // §2026-09-23 人工优先级（手动顺序 / 按平台禁用 / 标红）
    await startServer(port);
    // 音源后台加载：端口先就绪（health 立即可用），加载完成前业务请求
    // 经 waitSourcesLoaded 等待，避免大/多音源（如六音 1.4MB）导致启动数十秒
    _loading = true;
    _loadingPromise = loadAllSources()
      .then((s) => {
        _sources = s;
        _loading = false;
        loadRank();   // §2026-09-23：把上次初评的排序读回来（没跑过就什么都不做）
        console.log(`[lx-bridge] 音源加载完成: ${_sources.filter((x) => x.ok).length} 个可用`);
      })
      .catch((e) => { _loading = false; console.error('[lx-bridge] 音源加载失败: ' + (e && e.message)); });
    await _loadingPromise.catch(() => {});
    return;
  }

  loadSourceConfig();   // CLI 模式同样尊重勾选配置
  const sources = await loadAllSources();
  const ok = sources.filter((s) => s.ok);

  if (args[0] === 'sources') {
    console.log('已加载音源:');
    for (const s of sources) {
      console.log(`  ${s.ok ? 'OK  ' : 'FAIL'} ${s.name.padEnd(20)} ${s.ok ? Object.keys(s.sources).join(',') : s.note}`);
    }
    process.exit(0);
  }

  if (args[0] === 'search') {
    const platform = args[1] || 'kw';
    const kw = args.slice(2).join(' ');
    if (!kw) {
      console.log('用法: node server.js search <kw|wy|kg> <关键词>');
      process.exit(1);
    }
    const list = await search(platform, kw, 10);
    console.log(`${platform} 搜索「${kw}」命中 ${list.length} 条:`);
    list.forEach((s, i) => console.log(`  ${String(i + 1).padStart(2)}. ${s.name} - ${s.artist}  [id=${s.id}]`));
    process.exit(0);
  }

  if (args[0] === 'url') {
    const platform = args[1] || 'kw';
    const id = args[2];
    const quality = args[3];
    if (!id) {
      console.log('用法: node server.js url <kw|wy|kg> <歌曲ID> [音质]');
      process.exit(1);
    }
    try {
      const r = await resolveUrl(ok, platform, buildMusicInfo(platform, id), quality);
      console.log('播放地址:', r.url);
      console.log('来源音源:', r.viaSource, ' 音质:', r.quality);
    } catch (e) {
      console.log('失败:', e.message);
      if (e.tried) e.tried.forEach((t) => console.log(`  ${t.source}: ${t.error}`));
    }
    process.exit(0);
  }

  console.log('用法:');
  console.log('  node server.js sources                      列出已加载音源');
  console.log('  node server.js search <kw|wy|kg> <关键词>   平台搜索');
  console.log('  node server.js url <kw|wy|kg> <ID> [音质]   取播放地址');
  console.log('  node server.js --serve [端口]               启动本地 HTTP 服务');
  process.exit(0);
}

module.exports = {
  loadAllSources, reloadSources, resolveUrl, resolveLyric, resolvePic,
  buildMusicInfo, startServer, ID_FIELD,
  // §8.226：明确音质时的"声明支持该档的源优先"分组，供探针单测
  partitionByQuality,
  // §2026-09-23：导出内部件供探针直接做**单元级**验证（无需起服务、无需真实网络）：
  // 排序口径（sortBySpeed/latencyOf/_cooldownUntil/_srcLatency/cdKey/latKey）与
  // 环境变量解析（numEnv）。
  sortBySpeed, numEnv, latencyOf, noteLatency, cdKey, latKey, _cooldownUntil, _srcLatency,
  LATENCY_PRIOR_MS,
  // §2026-09-23 初步排序（warmup）：供探针单独验证
  warmupSources, loadRank, saveRank, RANK_FILE,
  // 探针/初评选歌：跳过"测试音乐/试听片段"（几秒）—— 供探针单测
  pickProbeSong, PROBE_MIN_DURATION_MS,
  // §2026-09-23 人工优先级 + 同址检测：同上，供探针做单元级验证
  loadPriority, savePriority, prioritySnapshot, checkSameUrl, tryOneSource,
  // §8.224 前缀探测：供探针单元级验证（本地起 HTTP 服务造各种响应，不碰真实音源）
  probeAudioPrefix, sniffAudioPrefix, checkAudioSize, isNonAudioContentType,
  PREFIX_PROBE, PREFIX_PROBE_BYTES,
  manualRank, isSrcDisabled, isSrcFlagged, effCost, _prio, _sameUrlSeen,
  PRIORITY_FILE, MANUAL_BONUS_MS, MANUAL_STEP_MS, SAMEURL_STRIKES,
  // §8.136③（2026-09-24）坏链表：同上，供探针做单元级验证（不用起服务、不用真网络）
  isSrcBad, noteSrcFail, noteSrcOk, splitByBad, BAD_STRIKES, clearBad,
  // §2026-09-25（改造一/二）：动作维度的键与迁移（供探针/临时脚本验证幂等），以及全量预算
  badKey, migrateBadLedger, SRC_ACTIONS, LYRIC_FULL_BUDGET_MS, LYRIC_MAX_SOURCES,
  // §8.180：`order` 的动作维度迁移（供探针验证幂等与判别）
  migrateOrder,
  resolveUrl, resolveLyric, resolvePic, _sources,
};

// 仅在被直接执行时运行 CLI，被 require 时只导出函数
if (require.main === module) {
  main().catch((e) => {
    console.error('执行失败:', e && e.message);
    process.exit(1);
  });
}
