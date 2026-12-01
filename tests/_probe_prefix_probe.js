/**
 * §8.224 起播前 4KB 媒体前缀探测（借鉴 fnos_music_ext `probe_url`）单元探针。
 *
 * 本地起一个 HTTP 服务造各种响应（无外网、无真实音源）：
 *   [A] 魔数识别：fLaC / ID3+mp3 / OggS / WAV / m4a / WMA
 *   [B] 明确不是音频 → 判废：text/html、application/json、gzip 压缩内容
 *   [C] 探测失败/被挡 → **不拦截**：403、404、未知魔数（宁可放行，不能误杀）
 *   [D] 302 重定向跟随；请求头带 `Range: bytes=0-4095` 与 `Accept-Encoding: identity`
 *   [E] `checkAudioSize`：从 Content-Range 拿总大小做防盗音判断（<300KB 判试听片段）
 *
 * 运行：<内置 node> tests\_probe_prefix_probe.js
 */
'use strict';

const http = require('http');
const path = require('path');

process.env.LX_BRIDGE_LOG = '0';   // 安静跑，不刷诊断日志
delete process.env.LX_PREFIX_PROBE; // 用默认（开启）
process.env.LX_PRIORITY_FILE = path.join(
  require('os').tmpdir(), `tx_probe_prefix_${process.pid}.json`);

const SERVER = path.join(__dirname, '..', 'tools', 'lx-source-bridge', 'server.js');
const S = require(SERVER);

const PASS = [], FAIL = [];
function ck(cond, msg, extra) {
  (cond ? PASS : FAIL).push(cond ? msg : `${msg}  ${extra || ''}`.trim());
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg
    + (!cond && extra ? `  [${extra}]` : ''));
}

const HEADERS = {};
const BODY_FLAC = Buffer.concat([Buffer.from('fLaC'), Buffer.alloc(4092)]);
const BODY_ID3 = (() => {
  const b = Buffer.alloc(4096);
  b.write('ID3\x03\x00\x00', 0, 'latin1');
  const size = 2000;   // syncsafe
  b[6] = (size >>> 21) & 0x7f; b[7] = (size >>> 14) & 0x7f;
  b[8] = (size >>> 7) & 0x7f; b[9] = size & 0x7f;
  b[2010] = 0xff; b[2011] = 0xfb;   // ID3 标签后的 mp3 帧同步
  return b;
})();
const BODY_OGG = Buffer.concat([Buffer.from('OggS'), Buffer.alloc(4092)]);
const BODY_WAV = (() => {
  const b = Buffer.alloc(4096);
  b.write('RIFF', 0, 'latin1'); b.write('WAVE', 8, 'latin1');
  return b;
})();
const BODY_M4A = (() => {
  const b = Buffer.alloc(4096);
  b.write('ftyp', 4, 'latin1');
  return b;
})();
const BODY_WMA = (() => {
  const b = Buffer.alloc(4096);
  b[0] = 0x30; b[1] = 0x26; b[2] = 0xb2; b[3] = 0x75;
  return b;
})();

function _rangeTotal(req) {
  return 409600;   // 400KB：高于防盗音阈值
}

const srv = http.createServer((req, res) => {
  const url = req.url;
  HEADERS[url] = req.headers;
  const total = _rangeTotal(req);
  const sendAudio = (buf, totalBytes) => {
    res.writeHead(206, {
      'Content-Type': 'audio/mpeg',
      'Content-Range': `bytes 0-4095/${totalBytes}`,
      'Content-Length': '4096',
    });
    res.end(buf);
  };
  if (url === '/flac') return sendAudio(BODY_FLAC, total);
  if (url === '/ogg') return sendAudio(BODY_OGG, total);
  if (url === '/wav') return sendAudio(BODY_WAV, total);
  if (url === '/m4a') return sendAudio(BODY_M4A, total);
  if (url === '/wma') return sendAudio(BODY_WMA, total);
  if (url === '/mp3') return sendAudio(BODY_ID3, total);
  if (url === '/html') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    return res.end('<html><body>need login</body></html>');
  }
  if (url === '/json') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end('{"code":403,"msg":"no permission"}');
  }
  if (url === '/gzip') {
    res.writeHead(200, { 'Content-Type': 'audio/mpeg',
      'Content-Encoding': 'gzip', 'Content-Length': '4096' });
    return res.end(BODY_FLAC);
  }
  if (url === '/short') {
    res.writeHead(206, { 'Content-Type': 'audio/mpeg',
      'Content-Range': 'bytes 0-4095/185344', 'Content-Length': '4096' });
    return res.end(BODY_ID3);
  }
  if (url === '/redirect') {
    res.writeHead(302, { Location: '/flac' });
    return res.end();
  }
  if (url === '/unknown') {
    res.writeHead(200, { 'Content-Type': 'application/octet-stream',
      'Content-Length': '4096' });
    return res.end(Buffer.alloc(4096, 0x42));
  }
  if (url === '/403') {
    res.writeHead(403, { 'Content-Type': 'text/plain' });
    return res.end('forbidden');
  }
  res.writeHead(404, { 'Content-Type': 'text/plain' });
  return res.end('not found');
});

function start() {
  return new Promise((r) => srv.listen(0, '127.0.0.1', () => r(srv.address().port)));
}

(async () => {
  const port = await start();
  const base = `http://127.0.0.1:${port}`;

  console.log('='.repeat(88));
  console.log('[A] 魔数识别（4KB 前缀）', true);
  for (const [p, kind] of [['/flac', 'flac'], ['/mp3', 'mpeg'], ['/ogg', 'ogg'],
    ['/wav', 'wav'], ['/m4a', 'm4a'], ['/wma', 'wma']]) {
    const r = await S.probeAudioPrefix(base + p, 2000);
    ck(r.ok === true && r.kind === kind, `A. ${p} → ${kind}`, JSON.stringify(r));
  }

  console.log('='.repeat(88));
  console.log('[B] 明确不是音频 → 判废');
  for (const p of ['/html', '/json', '/gzip']) {
    const r = await S.probeAudioPrefix(base + p, 2000);
    ck(r.ok === false, `B. ${p} 判废`, JSON.stringify(r));
  }
  ck((await S.probeAudioPrefix(base + '/html', 2000)).reason === 'content-type',
    'B4. HTML 的判废原因是 content-type');
  ck((await S.probeAudioPrefix(base + '/gzip', 2000)).reason === 'content-encoding',
    'B5. 压缩响应按 content-encoding 判废');

  console.log('='.repeat(88));
  console.log('[C] 探测不到/被挡 → 不拦截');
  for (const p of ['/403', '/nope', '/unknown']) {
    const r = await S.probeAudioPrefix(base + p, 2000);
    ck(r.ok === true && r.skip === true, `C. ${p} 不拦截（${r.reason}）`, JSON.stringify(r));
  }

  console.log('='.repeat(88));
  console.log('[D] 重定向与请求头');
  const rd = await S.probeAudioPrefix(base + '/redirect', 2000);
  ck(rd.ok === true && rd.kind === 'flac', 'D1. 302 跟随到真实音频', JSON.stringify(rd));
  const h = HEADERS['/flac'] || {};
  ck(String(h.range || '') === `bytes=0-${S.PREFIX_PROBE_BYTES - 1}`, 'D2. 请求带 Range 0-4095',
    String(h.range));
  ck(String(h['accept-encoding'] || '').toLowerCase() === 'identity',
    'D3. 请求带 Accept-Encoding: identity', String(h['accept-encoding']));

  console.log('='.repeat(88));
  console.log('[E] checkAudioSize：前缀探测顺带做防盗音判断');
  const ok = await S.checkAudioSize(base + '/flac', 9000);
  ck(ok.ok === true && /KB/.test(ok.note), `E1. 正常音频放行（${ok.note}）`, JSON.stringify(ok));
  const short = await S.checkAudioSize(base + '/short', 9000);
  ck(short.ok === false && short.note.indexOf('防盗') >= 0,
    'E2. 181KB 试听片段判废', JSON.stringify(short));
  const html = await S.checkAudioSize(base + '/html', 9000);
  ck(html.ok === false, 'E3. 网页响应判废', JSON.stringify(html));
  const miss = await S.checkAudioSize(base + '/nope', 9000);
  ck(miss.ok === true, 'E4. 404 不拦截（探测被挡不等于文件坏）', JSON.stringify(miss));

  srv.close();
  console.log('='.repeat(88));
  const n = PASS.length + FAIL.length;
  console.log(`结果：PASS ${PASS.length} / 共 ${n}`);
  for (const f of FAIL) console.log('  ✗ ' + f);
  process.exit(FAIL.length ? 1 : 0);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
