/**
 * lx_host.js —— 洛雪音乐 userApi 脚本宿主（Node.js 版）
 *
 * 严格复刻 lx-music-desktop 的 renderer/preload.js 暴露的 globalThis.lx 契约：
 *   EVENT_NAMES / request(url, opts, cb) / send(event, data) / on(event, handler)
 *   utils.crypto{aesEncrypt,rsaEncrypt,randomBytes,md5} / utils.buffer{from,bufToString}
 *   utils.zlib{inflate,deflate} / currentScriptInfo / version='2.0.0' / env
 *
 * 用途：让 MusicPlayer 能直接复用洛雪生态的音源脚本，拿到可播放的 musicUrl。
 */
'use strict';

const http = require('http');
const https = require('https');
const zlib = require('zlib');
const crypto = require('crypto');
const vm = require('vm');

const EVENT_NAMES = {
  request: 'request',
  inited: 'inited',
  updateAlert: 'updateAlert',
};

function decodeScript(raw) {
  if (typeof raw !== 'string') return raw;
  if (raw.startsWith('gz_')) {
    return zlib.inflateSync(Buffer.from(raw.slice(3), 'base64')).toString('utf8');
  }
  return raw;
}

function httpRequest(url, opts, cb, onLog) {
  let done = false;
  const finish = (err, resp, body) => {
    if (done) return;
    done = true;
    cb.call(null, err, resp, body);
  };

  let u;
  try {
    u = new URL(url);
  } catch (e) {
    return finish(new Error('invalid url: ' + url), null, null);
  }

  const isHttps = u.protocol === 'https:';
  const agent = new (isHttps ? https : http).Agent({ keepAlive: false });
  const method = (opts.method || 'get').toUpperCase();
  const headers = Object.assign({}, opts.headers || {});

  let payload = null;
  if (opts.body) {
    payload = typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body);
    if (!headers['Content-Type'] && !headers['content-type']) {
      headers['Content-Type'] = 'application/json';
    }
  } else if (opts.form) {
    payload = new URLSearchParams(opts.form).toString();
    headers['Content-Type'] = 'application/x-www-form-urlencoded';
  }

  const timeout = typeof opts.timeout === 'number' && opts.timeout > 0 ? Math.min(opts.timeout, 60000) : 15000;

  const req = (isHttps ? https : http).request(
    {
      hostname: u.hostname,
      port: u.port || (isHttps ? 443 : 80),
      path: u.pathname + u.search,
      method,
      headers,
      agent,
    },
    (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const raw = Buffer.concat(chunks);
        let body = raw.toString('utf8');
        try {
          body = JSON.parse(body);
        } catch (_) {}
        if (onLog) onLog({ kind: 'response', url, statusCode: res.statusCode, body });
        finish(null, {
          statusCode: res.statusCode,
          statusMessage: res.statusMessage,
          headers: res.headers,
          bytes: raw.length,
          raw,
          body,
        }, body);
      });
    }
  );

  req.setTimeout(timeout, () => {
    req.destroy(new Error('ETIMEDOUT'));
  });
  req.on('error', (e) => finish(e, null, null));
  if (payload) req.write(payload);
  req.end();

  return () => {
    try { req.destroy(); } catch (_) {}
  };
}

/**
 * 载入一个洛雪 userApi 脚本。
 * @returns {Promise<{sources:Object, updateAlert:Object|null, call:Function, logs:Array, close:Function}>}
 */
function loadSource(api, options) {
  const opts = options || {};
  const script = decodeScript(api.script);
  const logs = [];
  const log = (entry) => {
    logs.push(entry);
    if (opts.verbose) {
      const brief = JSON.stringify(entry).slice(0, 300);
      console.log('[lx-host]', brief);
    }
  };

  const state = { inited: null, updateAlert: null, handler: null };

  const lx = {
    EVENT_NAMES,
    request(url, reqOpts, callback) {
      const o = reqOpts || {};
      log({ kind: 'request', url, headers: o.headers, method: o.method || 'get' });
      if (opts.blockHosts && opts.blockHosts.some((h) => String(url).includes(h))) {
        const err = new Error('blocked by test harness');
        setTimeout(() => callback.call(null, err, null, null), 0);
        return () => {};
      }
      return httpRequest(url, Object.assign({ method: 'get' }, o), callback, log);
    },
    send(eventName, data) {
      return new Promise((resolve, reject) => {
        if (eventName === EVENT_NAMES.inited) {
          state.inited = data;
          log({ kind: 'inited', sources: data && data.sources });
          resolve();
        } else if (eventName === EVENT_NAMES.updateAlert) {
          state.updateAlert = data;
          log({ kind: 'updateAlert', data });
          resolve();
        } else {
          reject(new Error('The event is not supported: ' + eventName));
        }
      });
    },
    on(eventName, handler) {
      if (eventName === EVENT_NAMES.request) state.handler = handler;
      else return Promise.reject(new Error('The event is not supported: ' + eventName));
      return Promise.resolve();
    },
    utils: {
      crypto: {
        md5: (str) => crypto.createHash('md5').update(str).digest('hex'),
        aesEncrypt(buffer, mode, key, iv) {
          const cipher = crypto.createCipheriv(mode, key, iv);
          return Buffer.concat([cipher.update(buffer), cipher.final()]);
        },
        rsaEncrypt(buffer, key) {
          const padded = Buffer.concat([Buffer.alloc(128 - buffer.length), buffer]);
          return crypto.publicEncrypt({ key, padding: crypto.constants.RSA_NO_PADDING }, padded);
        },
        randomBytes: (size) => crypto.randomBytes(size),
      },
      buffer: {
        from: (...args) => Buffer.from(...args),
        bufToString: (buf, format) => Buffer.from(buf, 'binary').toString(format),
      },
      zlib: {
        inflate: (buf) => new Promise((res, rej) => zlib.inflate(buf, (e, d) => (e ? rej(e) : res(d)))),
        deflate: (data) => new Promise((res, rej) => zlib.deflate(data, (e, d) => (e ? rej(e) : res(d)))),
      },
    },
    currentScriptInfo: {
      name: api.name,
      description: api.description || '',
      version: api.version,
      author: api.author || '',
      homepage: api.homepage || '',
      rawScript: api.script,
    },
    version: '2.0.0',
    env: opts.env || 'desktop',
  };

  // 补齐 Electron 渲染进程常见的浏览器全局量，提升音源脚本兼容性
  const sandbox = {
    lx,
    console,
    Buffer,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    URL,
    URLSearchParams,
    TextEncoder,
    TextDecoder,
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    encodeURIComponent,
    decodeURIComponent,
    encodeURI,
    decodeURI,
    unescape,
    escape,
    globalThis: null,
  };
  // 部分音源脚本会用到名为 text 的全局工具（浏览器环境下的惯用写法）
  sandbox.text = (v) => (typeof v === 'string' ? v : Buffer.from(v).toString('utf8'));

  // 最小 DOM / 浏览器环境垫片：不少音源用 document.createElement('a') 解析 URL、
  // 或读取 navigator/location，缺失会直接抛 ReferenceError 导致初始化失败。
  const fakeEl = () => {
    const el = {
      style: {},
      dataset: {},
      classList: { add() {}, remove() {}, contains: () => false },
      children: [],
      childNodes: [],
      innerHTML: '',
      innerText: '',
      textContent: '',
      href: '',
      src: '',
      id: '',
      className: '',
      setAttribute() {},
      getAttribute: () => null,
      removeAttribute() {},
      appendChild(c) { return c; },
      removeChild(c) { return c; },
      insertBefore(c) { return c; },
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent: () => true,
      click() {},
      remove() {},
      getElementsByTagName: () => [],
      querySelector: () => null,
      querySelectorAll: () => [],
      getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0 }),
    };
    return el;
  };
  const fakeDoc = {
    createElement: fakeEl,
    createElementNS: fakeEl,
    createTextNode: fakeEl,
    head: fakeEl(),
    body: fakeEl(),
    documentElement: fakeEl(),
    // 有些音源通过 document.getElementsByTagName('body')[0] 取节点，这里返回可用元素
    getElementsByTagName: () => [fakeEl()],
    getElementById: () => fakeEl(),
    getElementsByClassName: () => [fakeEl()],
    querySelector: () => fakeEl(),
    querySelectorAll: () => [fakeEl()],
    addEventListener() {},
    cookie: '',
  };
  sandbox.document = fakeDoc;
  sandbox.navigator = {
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 lx-music-desktop/2.12.5',
    platform: 'Win32',
    language: 'zh-CN',
  };
  sandbox.location = { href: 'https://music.local/', protocol: 'https:', host: 'music.local', origin: 'https://music.local' };
  sandbox.XMLHttpRequest = function XMLHttpRequest() {
    throw new Error('XMLHttpRequest is not supported in lx_host sandbox');
  };
  sandbox.fetch = () => Promise.reject(new Error('fetch is not supported in lx_host sandbox'));

  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);

  const errors = [];
  try {
    vm.runInContext(script, sandbox, { timeout: opts.timeout || 15000, filename: (api.name || 'userApi') + '.js' });
  } catch (e) {
    errors.push(e);
    log({ kind: 'scriptError', message: e.message });
  }

  return {
    sources: (state.inited && state.inited.sources) || null,
    updateAlert: state.updateAlert,
    errors,
    logs,
    hasHandler: () => !!state.handler,
    async call(source, action, info) {
      if (!state.handler) throw new Error('request handler 未注册（脚本可能初始化失败）');
      return state.handler({ source, action, info });
    },
    raw: () => state,
  };
}

module.exports = { loadSource, decodeScript, EVENT_NAMES, httpRequest };
