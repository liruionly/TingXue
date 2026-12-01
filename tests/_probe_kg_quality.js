/**
 * §8.226（用户 2026-11-02："酷狗只能下载128K的，能不能增加可下载320K和无损的？"）
 *
 * 两层缘故：
 *   ① `search.js::searchKg` 把每首歌的 `qualitys` 写死成 `['128k']` → 下载对话框只给
 *      128K 一个选项（酷狗搜索返回其实带 `320hash` / `sqhash`）。
 *   ② `server.js::resolveUrl` 的源排序是"preferred / 秒连加分"优先，而 `tryOneSource`
 *      对没声明该档的源会**自动降级**成 `qs[0]` —— 只声明 128k 的源（如 monster.js）
 *      一旦排前面，用户点 320K/无损也只会拿回 128K。
 *
 * 本探针全程离线（源都是 stub，`LX_ANTI_PIRACY_HEAD=0` 关掉前缀探测）：
 *   [A] `kgQualitys`：按 320/sq 的 hash/filesize 如实产出档位；
 *   [B] `partitionByQuality`：稳定分组（只把"声明支持该档"的源提前，组内顺序不动）；
 *   [C] `resolveUrl` 端到端：显式选 320K/无损时先试高音质源；高音质源失败仍回落 128K；
 *       选"自动"时排序完全照旧（preferred 优先）。
 *
 * 用法： node tests/_probe_kg_quality.js
 */
'use strict';
const path = require('path');
const os = require('os');
const fs = require('fs');

// ---- 离线/不写真实账本（必须在 require server.js 之前设置）
process.env.LX_ANTI_PIRACY_HEAD = '0';
process.env.LX_PREFIX_PROBE = '0';
const TMP_PRIO = path.join(os.tmpdir(), `mp_kgq_prio_${process.pid}.json`);
process.env.LX_PRIORITY_FILE = TMP_PRIO;
try { fs.unlinkSync(TMP_PRIO); } catch (e) { /* 没有就算了 */ }

const S = require('../tools/lx-source-bridge/search.js');
const B = require('../tools/lx-source-bridge/server.js');

let PASS = 0;
let FAIL = 0;

function ck(cond, msg, extra = '') {
  if (cond) {
    PASS++;
    console.log('  PASS  ' + msg);
  } else {
    FAIL++;
    console.log('  FAIL  ' + msg + (extra ? '  [' + extra + ']' : ''));
  }
}

// ==================================================== [A] kgQualitys
console.log('\n[A] `kgQualitys`：酷狗搜索里"这首歌有哪些档"');
ck(JSON.stringify(S.kgQualitys(null)) === '["128k"]', 'A1. null → 只有 128k');
ck(JSON.stringify(S.kgQualitys({})) === '["128k"]', 'A2. 空对象 → 只有 128k');

ck(JSON.stringify(S.kgQualitys({ '320hash': 'abc' })) === '["128k","320k"]',
   'A3. 有 320hash → 补 320k');
ck(JSON.stringify(S.kgQualitys({ '320filesize': 13758367 })) === '["128k","320k"]',
   'A4. 有 320filesize → 补 320k');
ck(JSON.stringify(S.kgQualitys({ sqhash: 'def' })) === '["128k","flac"]',
   'A5. 有 sqhash → 补 flac');
ck(JSON.stringify(S.kgQualitys({ sqfilesize: 36701685 })) === '["128k","flac"]',
   'A6. 有 sqfilesize → 补 flac');

const full = {
  hash: '7de9a9cd041157f6bf3fe9ffbcf120e3',
  '320hash': '3e9c95fcd1f582fc0061b829d418d7e7',
  '320filesize': 13770912,
  sqhash: '8c64775a55a2bfdd04e2975340549b7f',
  sqfilesize: 36701685,
};
ck(JSON.stringify(S.kgQualitys(full)) === '["128k","320k","flac"]',
   'A7. 完整记录 → 128k/320k/flac 三档（与实测搜索返回一致）');
ck(JSON.stringify(S.kgQualitys({ '320hash': '  ', '320filesize': 0, sqhash: '', sqfilesize: 0 }))
   === '["128k"]', 'A8. 字段存在但为空/0 → 不虚报档位');
ck(JSON.stringify(S.kgQualitys({ '320filesize': '12345' })) === '["128k","320k"]',
   'A9. 接口给字符串数字也认');

// ==================================================== [B] partitionByQuality
console.log('\n[B] `partitionByQuality`：稳定分组');
const src = (name, qualitys) => ({ name, sources: { kg: { qualitys } } });
const a = src('A128', ['128k']);
const b = src('BHD', ['128k', '320k', 'flac']);
const c = src('CFLAC', ['flac']);
const list = [a, b, c];

let out = B.partitionByQuality(list, 'kg', '320k');
ck(out.map((x) => x.name).join(',') === 'BHD,A128,CFLAC',
   'B1. 320k → 声明该档的提前，其余保持相对顺序（' + out.map((x) => x.name).join(',') + '）');
out = B.partitionByQuality(list, 'kg', 'flac');
ck(out.map((x) => x.name).join(',') === 'BHD,CFLAC,A128',
   'B2. flac → 两个声明源都提前（' + out.map((x) => x.name).join(',') + '）');
out = B.partitionByQuality(list, 'kg', '');
ck(out === list, 'B3. quality 为空（自动）→ 原数组原样返回（连顺序都不动）');
out = B.partitionByQuality(list, 'kg', ' FLAC ');
ck(out.map((x) => x.name).join(',') === 'BHD,CFLAC,A128',
   'B4. 大小写/空格容错（' + out.map((x) => x.name).join(',') + '）');
out = B.partitionByQuality(list, 'kg', 'master');
ck(out.map((x) => x.name).join(',') === 'A128,BHD,CFLAC',
   'B5. 没人声明该档 → 顺序不变（' + out.map((x) => x.name).join(',') + '）');
ck(B.partitionByQuality([a, b], 'wy', '320k').map((x) => x.name).join(',') === 'A128,BHD',
   'B6. 平台没有 sources → 不崩、顺序不变');

// ==================================================== [C] resolveUrl 端到端
console.log('\n[C] `resolveUrl`：显式音质优先 / 失败回落 / 自动不受影响');

const calls = { A128: [], BHD: [] };

function mkSource(name, qualitys, fn) {
  return {
    ok: true,
    name,
    sources: { kg: { qualitys, actions: ['musicUrl'] } },
    host: {
      call: async (platform, action, params) => {
        calls[name].push(params.type);
        return fn(params.type);
      },
    },
  };
}

const sA = mkSource('A128', ['128k'], () => 'http://stub/a-128.mp3');
const sB = mkSource('BHD', ['128k', '320k', 'flac'], (type) => {
  if (type === 'flac' && sB._failFlac) throw new Error('flac 源挂了');
  return `http://stub/b-${type}.mp3`;
});

function resetCalls() {
  calls.A128.length = 0;
  calls.BHD.length = 0;
}

async function run(quality, preferred) {
  resetCalls();
  return B.resolveUrl([sA, sB], 'kg', B.buildMusicInfo('kg', 'h1', { name: '黄昏' }),
                      quality, preferred, []);
}

(async () => {
  // C1：preferred 是只支持 128k 的 A，但用户明确要 320k → 必须先试 B
  let r = await run('320k', 'A128');
  ck(r && r.viaSource === 'BHD' && r.quality === '320k',
     'C1. 选了 320k：即使 128k 源是 preferred，也先命中 320k 源（'
     + (r && `${r.viaSource}/${r.quality}`) + '）');
  ck(calls.A128.length === 0, 'C2. 320k 命中后，128k 源根本没被调用（零浪费）');

  // C3：明确要 flac，最高档源也成功
  r = await run('flac', 'A128');
  ck(r && r.viaSource === 'BHD' && r.quality === 'flac',
     'C3. 选了无损 → 命中无损源（' + (r && `${r.viaSource}/${r.quality}`) + '）');

  // C4：无损源失败 → 仍回落 128k（不把"能下 128K"变成"下不到"）
  sB._failFlac = true;
  r = await run('flac', 'A128');
  ck(r && r.viaSource === 'A128' && r.quality === '128k',
     'C4. 无损源失败 → 回落 128k 源（' + (r && `${r.viaSource}/${r.quality}`) + '）');
  ck(calls.BHD.length === 1 && calls.A128.length === 1,
     'C5. 两个源各试一次（' + `BHD=${calls.BHD.length}, A128=${calls.A128.length}` + '）');
  sB._failFlac = false;

  // C6：quality 为空（自动）→ 排序照旧，preferred 先命中
  r = await run('', 'A128');
  ck(r && r.viaSource === 'A128' && r.quality === '128k',
     'C6. 自动音质 → preferred 照旧优先（' + (r && `${r.viaSource}/${r.quality}`) + '）');
  ck(calls.BHD.length === 0, 'C7. 自动音质命中后不再试别的源');

  console.log('\n' + '='.repeat(88));
  console.log(`结果：PASS ${PASS} / 共 ${PASS + FAIL}`);
  try { fs.unlinkSync(TMP_PRIO); } catch (e) { /* 忽略 */ }
  process.exit(FAIL ? 1 : 0);
})().catch((e) => {
  console.log('\n异常：' + (e && e.stack || e));
  process.exit(1);
});
