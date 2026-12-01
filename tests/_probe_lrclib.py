# -*- coding: utf-8 -*-
r"""LRCLIB 专业歌词库接入的回归网（§2026-09-23，用户："借用专业的歌词网站"）。

分五段：
  [A] 选路与解析：`/api/get` 精确匹配 → 404 转 `/api/search`；无歌手只走 search；
      duration 单位换算与官方范围；429 静默期；网络错误不抛；开关关闭时不发请求。
  [B] 时长分层挑选：0 层（对得上）/ 1 层（已知但超容差）/ 2 层（没给时长）——
      §8.135 用户口径：**"时长已知"一律排在"时长未知"之前**，容差 = max(3s, 10%)。
  [C] `search_candidates`：用 `q=` 搜、双口径相似度（纯曲名 / 曲名+歌手）、无时间轴排除。
  [D] 与 `lx_bridge` 的集成：兜底（各平台都没有时才调用）、搜索候选里出现 lrclib、
      已带歌词的候选**不再发请求**、开关关闭时不出现、失败如实记进 tried。
  [E] 真网络（外部依赖；失败只提示、不计 FAIL），并**专门守 IPv6 那个坑**（见下）。

⚠ 两个必须注意的坑（这个文件里都踩过）：
  1. **双路导入**：`from core import lrclib` 与 `lx_bridge` 内部的 `import lrclib` 会得到
     **两个不同的模块对象**！打桩打错那一份 = 桩不生效（本文件第一版就因此让 D3 段跑了
     真网络、断言全乱）。所以下面一律用 `lc = lb._lrclib`，即"lx_bridge 实际引用的那份"。
  2. **打桩后必须还原**：`use()` 之后一定要 `restore()`，否则后面的用例（含真网络段）
     会一直在用桩，失败原因看起来完全莫名其妙。

⚠ 关于 [E] 的耗时断言：本机实测 `lrclib.net` 有 AAAA 记录，而**第一个 IPv6 地址连接
会卡满超时**；`socket.create_connection` 串行试地址 → 每次请求白等 6 秒（urllib 实测 7.7s）。
只走 IPv4 后 ~1.1s。所以这里断言"单次请求 < 4s"，退化就说明 IPv4 那条路被改坏了。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_lrclib.py
"""
import gzip
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["AV_LRCLIB"] = "1"          # 本用例测的是"开着"的行为，别被外部环境带偏
# §8.177：本用例专测 **LRCLIB** 那条路（D 段把它当"最后的兜底"来验）。
# 而 §8.177 新加的"官方直连"（网易云/酷狗）**排在 LRCLIB 之前**、且走它自己的 HTTP，
# D 段那句 `lb.search = lambda: []` 打桩盖不住它 ⇒ 会把 D 段的预期全打乱。
# 所以这里**把直连关掉**（直连自己由 `_probe_direct_lyric.py` 单独验）——
# 与 §8.112.5 里 `_probe_lyric_cross` 用 `AV_LRCLIB=0` 隔离是同一口径。
os.environ["AV_DIRECT_LYRIC"] = "0"

import core.lx_bridge as lb            # noqa: E402

lc = lb._lrclib                        # ⚠ 必须用它引用的那一份（见顶部坑 1）
if lc is None:                         # pragma: no cover
    print("lrclib 模块没被 lx_bridge 导入，无法继续")
    sys.exit(1)

REAL_REQUEST = lc._request             # 真身，[A2]/[E] 段要用它
REAL_SEARCH_CANDIDATES = lc.search_candidates
REAL_FETCH_BEST = lc.fetch_best

PASS, FAIL = [], []
NOTES = []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def note(msg):
    NOTES.append(msg)
    print("  [note] " + msg, flush=True)


LRC = ("[00:01.00]第一句\n[00:03.50]第二句\n[00:06.00]第三句\n"
       "[00:09.00]第四句\n[00:12.00]第五句")


def _reset():
    """清掉模块级的限流静默期与"上次调用时刻"，免得用例之间互相干扰。"""
    lc._block_until = 0.0
    lc._last_call = 0.0


class Fake:
    """打桩 `lc._request`：按 path 返回预设，并记录调用。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, path, params, timeout):
        self.calls.append((path, dict(params or {})))
        return self.handler(path, params)

    def paths(self):
        return [c[0] for c in self.calls]

    def params_of(self, path):
        for p, q in self.calls:
            if p == path:
                return q
        return None


def use(handler):
    f = Fake(handler)
    lc._request = f
    return f


def restore():
    lc._request = REAL_REQUEST
    _reset()


def rec(track="夜曲", artist="周杰伦", dur_s=229.0, lrc=LRC):
    return {"id": 1, "trackName": track, "artistName": artist, "albumName": "十一月的萧邦",
            "duration": dur_s, "syncedLyrics": lrc, "plainLyrics": ""}


class _Resp:
    def __init__(self, status, headers, body=b"{}"):
        self.status = status
        self._h = headers or {}
        self._b = body

    def read(self):
        return self._b

    def getheader(self, k, default=None):
        for kk, vv in self._h.items():
            if kk.lower() == str(k).lower():
                return vv
        return default


class _FakeConn:
    """假的 HTTPS 连接：只回一个预设响应，用来测 `_request` 自己的状态码处理。"""

    made = 0

    def __init__(self, status, headers, body=b"{}"):
        _FakeConn.made += 1
        self._r = _Resp(status, headers, body)

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return self._r

    def close(self):
        pass


print("=" * 88)
print("LRCLIB 歌词库接入（§2026-09-23）")
print("=" * 88)
ck(lc is not None, "Z0. 拿到 lx_bridge 实际引用的 lrclib 模块（避开双路导入陷阱）")

# ------------------------------------------------------------------ A 选路与解析
print("\n[A] 选路与解析", flush=True)
_reset()
f = use(lambda p, q: (rec(), "", 0.0))
r = lc.fetch_best("夜曲", artist_name="周杰伦", duration_ms=229000)
ck(r.get("ok") and r.get("how") == "get", f"A1. /api/get 命中（how={r.get('how')}）")
ck(r.get("durationMs") == 229000, f"A1b. 秒 → 毫秒换算正确（{r.get('durationMs')}ms）")
ck(f.paths() == ["/api/get"], f"A1c. 命中就不再打 search（实际 {f.paths()}）")
ck((r.get("lyric") or "").startswith("[00:01.00]"),
   f"A1d. 带回标准 LRC 正文（{((r.get('lyric') or '')[:14])!r}…）")
restore()

_reset()
f = use(lambda p, q: ((None, "not_found", 0.0) if p == "/api/get" else ([rec()], "", 0.0)))
r = lc.fetch_best("夜曲", artist_name="周杰伦", duration_ms=229000)
ck(r.get("ok") and r.get("how") == "search",
   f"A2. /api/get 404 → 转 /api/search 命中（how={r.get('how')}）")
ck(f.paths() == ["/api/get", "/api/search"], f"A2b. 两次调用顺序正确（{f.paths()}）")
restore()

_reset()
f = use(lambda p, q: ([rec()], "", 0.0))
r = lc.fetch_best("夜曲", artist_name="")          # 没有歌手
ck(f.paths() == ["/api/search"], f"A3. 无歌手 → 直接 search、不试 get（{f.paths()}）")
ck(r.get("ok"), "A3b. 无歌手也能命中")
restore()

_reset()
f = use(lambda p, q: (rec(), "", 0.0))
lc.fetch_best("夜曲", artist_name="周杰伦", duration_ms=269500)
ck(f.params_of("/api/get").get("duration") == 270,
   f"A4. duration 由毫秒取整为**秒**（269500ms → {f.params_of('/api/get').get('duration')}）")
restore()

_reset()
f = use(lambda p, q: (rec(), "", 0.0))
lc.fetch_best("夜曲", artist_name="周杰伦", duration_ms=0)
ck("duration" not in f.params_of("/api/get"),
   "A4b. 不知道时长 → 不传 duration（官方拿它当必须匹配，不传更宽松）")
restore()

_reset()
f = use(lambda p, q: (rec(), "", 0.0))
lc.fetch_best("夜曲", artist_name="周杰伦", duration_ms=4 * 3600 * 1000)   # 4 小时
ck("duration" not in f.params_of("/api/get"),
   "A4c. 超出官方范围（>3600s）→ 不传该参数（否则会被拒）")
restore()

_reset()
use(lambda p, q: ([{"trackName": "夜曲", "artistName": "周杰伦", "duration": 229,
                    "syncedLyrics": "", "plainLyrics": "纯文本"}], "", 0.0))
r = lc.fetch_best("夜曲", artist_name="周杰伦")
ck(not r.get("ok") and "没有一条" in (r.get("error") or ""),
   f"A5. 只有纯文本（无时间轴）→ 拒绝（{r.get('error')}）")
restore()

_reset()
use(lambda p, q: ([rec(track="完全不相干的歌", artist="别人")], "", 0.0))
r = lc.fetch_best("夜曲", artist_name="周杰伦")
ck(not r.get("ok"), "A6. 名字对不上 → 宁缺勿错配（不返回歌词）")
restore()

_reset()
use(lambda p, q: (None, "网络错误：timed out", 0.0))
r = lc.fetch_best("夜曲", artist_name="周杰伦")
ck(not r.get("ok") and "网络错误" in (r.get("error") or ""),
   f"A7. 网络错误 → 如实返回、**不抛异常**（{r.get('error')}）")
ck(r.get("lyric") == "", "A7b. 失败时 lyric 是空串（上层据此判断）")
restore()

_reset()
f = use(lambda p, q: (None, "网络错误：timed out", 0.0))
lc.fetch_best("夜曲", artist_name="周杰伦")
ck(f.paths() == ["/api/get"], f"A7c. 网络错误后**不再**追加 search（省配额）（{f.paths()}）")
restore()

# ---- 429 静默期：这条必须用**真** `_request`（静默逻辑在里面），打桩连接层来观察"有没有发请求"
print("\n[A2] 静默期与状态码（真 _request + 打桩连接层）", flush=True)
_orig_conn = lc._Conn
try:
    _reset()
    _FakeConn.made = 0
    lc._block_until = time.time() + 30
    lc._Conn = lambda *a, **k: _FakeConn(200, {})
    r = lc.fetch_best("夜曲", artist_name="周杰伦")
    ck(not r.get("ok") and "限流" in (r.get("error") or ""),
       f"A8. 静默期内直接短路（{r.get('error')}）")
    ck(_FakeConn.made == 0, f"A8b. 静默期内**一次连接都不建**（实际 {_FakeConn.made} 次）")

    _reset()
    _FakeConn.made = 0
    lc._Conn = lambda *a, **k: _FakeConn(429, {"Retry-After": "12"})
    data, err, until = REAL_REQUEST("/api/search", {"q": "x"}, 5.0)
    ck(data is None and "限流" in err, f"A10. 429 被识别（{err}）")
    ck(0 < until - time.time() <= 13,
       f"A10b. 尊重 Retry-After：静默期约 12s（实际 {until - time.time():.0f}s）")
    ck(lc._block_until > time.time(), "A10c. 静默期写入模块状态（后续请求被短路）")

    _reset()
    lc._Conn = lambda *a, **k: _FakeConn(404, {})
    data, err, _u = REAL_REQUEST("/api/get", {"x": 1}, 5.0)
    ck(data is None and err == "not_found",
       "A11. 404 被当作「没找到」而不是错误（官方语义）")

    _reset()
    lc._Conn = lambda *a, **k: _FakeConn(500, {})
    data, err, _u = REAL_REQUEST("/api/get", {"x": 1}, 5.0)
    ck(err == "HTTP 500", f"A12. 其它状态码如实报出（{err}）")

    _reset()
    lc._Conn = lambda *a, **k: _FakeConn(200, {"Content-Encoding": "gzip"},
                                         gzip.compress(b'{"ok":1}'))
    data, err, _u = REAL_REQUEST("/api/get", {"x": 1}, 5.0)
    ck(isinstance(data, dict) and data.get("ok") == 1,
       f"A13. gzip 响应能正确解开（data={data}）")
finally:
    lc._Conn = _orig_conn
    _reset()

# 开关：AV_LRCLIB=0 时连请求都不该有
_reset()
os.environ["AV_LRCLIB"] = "0"
f = use(lambda p, q: (rec(), "", 0.0))
r = lc.fetch_best("夜曲", artist_name="周杰伦")
ck(not r.get("ok") and f.calls == [], "A9. 关掉开关 → 不发任何请求")
os.environ["AV_LRCLIB"] = "1"
restore()

# ------------------------------------------------------------------ B 时长分层
print("\n[B] 时长分层挑选（_pick）", flush=True)
T = 229000


def picked(recs, tgt=T, kw="夜曲", ar="周杰伦"):
    hit, _sc = lc._pick(recs, kw, ar, tgt)
    return (hit or {}).get("trackName")


ck(picked([rec(track="夜曲", dur_s=229.0), rec(track="夜曲 (Live)", dur_s=320.0)])
   == "夜曲",
   "B1. 时长相符的压过「相差 90s」的另一版")
ck(picked([rec(track="夜曲（未知时长）", dur_s=0),
           rec(track="夜曲（差很远）", dur_s=350.0)]) == "夜曲（差很远）",
   "B2. §8.135 口径：**「时长已知但差很远」排在「时长未知」之前**"
   "（分层：对得上=0 / 已知但超容差=1 / 未知=2）")
ck(picked([rec(track="夜曲", dur_s=228.0), rec(track="夜曲", dur_s=231.5)]) == "夜曲",
   "B3. 同在容差内 → Δ 更小的赢（229 vs 228）")
ck(picked([rec(track="夜曲", dur_s=0), rec(track="夜曲", dur_s=0)], tgt=0) == "夜曲",
   "B4. 拿不到当前时长（0）→ 退回纯相似度，不误伤")
ck(lc._pick([], "夜曲", "周杰伦", T) == (None, 0.0), "B5. 空列表 → (None, 0.0)")
ck(picked([rec(track="夜曲", dur_s=229.0, lrc="第1句\n第2句")]) is None,
   "B6. ⚠ 无时间轴的记录一律不算候选（只信字段名会把垃圾也放进来）")
ck(picked([rec(track="夜曲", dur_s=229.0, lrc="[00:01.00]只有一句")]) == "夜曲",
   "B6b. 只要有一条 `[mm:ss` 就算有时间轴（不要求格式多完整）")

# ------------------------------------------------------------------ C 搜索候选
print("\n[C] search_candidates", flush=True)
_reset()
f = use(lambda p, q: ([rec(), rec(track="另一个", artist="别人", dur_s=100.0)], "", 0.0))
cs = lc.search_candidates("夜曲 周杰伦", target_ms=T, limit=5)
ck("q" in (f.params_of("/api/search") or {}),
   "C1. 用 `q=` 搜（而不是 track_name，因为关键词可能是「曲名 歌手」）")
ck(len(cs) == 1 and cs[0]["trackName"] == "夜曲",
   f"C2. 「曲名+歌手」拼接词能匹配上、不相关的被过滤（剩 {len(cs)} 条）")
ck(cs and cs[0]["durationMs"] == 229000,
   f"C2b. 时长带出且换算成毫秒（{cs[0]['durationMs'] if cs else None}）")
ck(cs and cs[0]["lyric"].startswith("[00:01.00]"), "C2c. 候选自带 LRC（search 接口就返回了）")
restore()

_reset()
use(lambda p, q: ([rec(track="夜曲", artist="周杰伦", lrc="")], "", 0.0))
ck(lc.search_candidates("夜曲 周杰伦", limit=5) == [], "C3. 无 LRC 的记录被排除")
restore()

_reset()
use(lambda p, q: ([rec(track="夜曲", artist="周杰伦", lrc="纯文本没有时间轴")], "", 0.0))
ck(lc.search_candidates("夜曲 周杰伦", limit=5) == [], "C3b. 有时间字段但无时间轴 → 也排除")
restore()

_reset()
f = use(lambda p, q: ([rec()], "", 0.0))
ck(lc.search_candidates("", limit=5) == [] and f.calls == [], "C4. 空关键词 → 不发请求")
restore()

# ------------------------------------------------------------------ D 与 lx_bridge 集成
print("\n[D] 与 lx_bridge 集成（打桩）", flush=True)


def _stub_lrclib(ok=True, raw=LRC, track="夜曲", artist="周杰伦", score=1.0):
    """打桩 `lc.fetch_best`（只替换这一个函数）。"""
    def _f(track_name, artist_name="", duration_ms=0, album_name="", **kw):
        if not ok:
            return {"ok": False, "lyric": "", "error": "刻意失败（探针）",
                    "trackName": "", "artistName": "", "durationMs": 0, "how": ""}
        return {"ok": True, "lyric": raw, "trackName": track, "artistName": artist,
                "durationMs": 229000, "how": "get", "score": float(score), "error": ""}
    return _f


_orig_search = lb.search
_orig_fetch_lyric = lb.fetch_lyric

try:
    # D1：兜底 —— 各 lx 平台都搜不到时，最后落到 LRCLIB
    lc.fetch_best = _stub_lrclib()
    lb.search = lambda *a, **k: []                      # 所有平台"无搜索结果"
    res = lb.fetch_lyric_any("夜曲", artist="周杰伦", target_duration=229000)
    ck((res.get("lyric") or "").strip() == LRC.strip(),
       f"D1. 各平台都没有 → 用 LRCLIB 兜底取到歌词（len={len(res.get('lyric') or '')}）")
    ck(res.get("viaSource") == "LRCLIB", f"D1b. 来源如实标注（{res.get('viaSource')}）")
    ck((res.get("matched") or {}).get("platform") == "lrclib",
       "D1c. matched 里标出命中的是 LRCLIB（界面据此显示来源）")
    _t1 = [t for t in (res.get("tried") or []) if t.get("platform") == "lrclib"]
    ck(_t1 == [], "D1d. 命中时不把 LRCLIB 记进 tried（tried 只放失败明细）")

    # D2：lx 平台**成功**时不该碰 LRCLIB（对现有路径零影响）
    _calls = []

    def _counting(track_name, **kw):
        _calls.append(track_name)
        return _stub_lrclib()(track_name, **kw)
    lc.fetch_best = _counting
    lb.search = lambda *a, **k: [{"name": "夜曲", "id": "1", "artist": "周杰伦",
                                  "duration": 229000}]
    lb.fetch_lyric = lambda **kw: {"lyric": LRC, "tlyric": "", "rlyric": "", "lxlyric": ""}
    res2 = lb.fetch_lyric_any("夜曲", artist="周杰伦", target_duration=229000)
    ck(res2.get("viaSource") != "LRCLIB" and _calls == [],
       f"D2. lx 平台能取到时**完全不调用** LRCLIB（实际调用 {len(_calls)} 次）")

    # D2b：平台候选**可疑**（时长对不上）→ 请 LRCLIB 仲裁一次，并改用更优的那条
    _calls2 = []

    def _counting2(track_name, **kw):
        _calls2.append(track_name)
        return _stub_lrclib()(track_name, **kw)
    lc.fetch_best = _counting2
    lb.search = lambda *a, **k: [{"name": "夜曲", "id": "1", "artist": "周杰伦",
                                  "duration": 429000}]      # 名字像、时长差 200s
    lb.fetch_lyric = lambda **kw: {"lyric": LRC, "tlyric": "", "rlyric": "", "lxlyric": ""}
    res2b = lb.fetch_lyric_any("夜曲", artist="周杰伦", target_duration=229000)
    ck(len(_calls2) == 1 and res2b.get("viaSource") == "LRCLIB",
       f"D2b. 平台候选**可疑**（时长对不上）→ 请 LRCLIB 仲裁**一次**并改用更优的"
       f"（调用 {len(_calls2)} 次，来源 {res2b.get('viaSource')}）")

    # D2c：可疑但 LRCLIB **压根没匹配上**（真实失败模式）→ 老实回到平台结果
    lc.fetch_best = _stub_lrclib(ok=False)
    res2c = lb.fetch_lyric_any("夜曲", artist="周杰伦", target_duration=229000)
    ck(res2c.get("viaSource") != "LRCLIB" and (res2c.get("lyric") or "") == LRC,
       f"D2c. LRCLIB 没匹配上 → 老实回到平台结果（来源 {res2c.get('viaSource')}）")
    _t2c = [t for t in (res2c.get("tried") or []) if t.get("platform") == "lrclib"]
    ck(len(_t2c) == 1, f"D2c2. 且如实记一条 lrclib 明细（实际 {len(_t2c)} 条）")

    # D2d：LRCLIB 结果**没带 score** 时不能用 0 分（那会让它永远输、且毫无痕迹）
    _missing = {"trackName": "夜曲", "artistName": "周杰伦", "lyric": LRC}
    ck(lb._lrclib_score(_missing, "夜曲", "周杰伦") > 0.8,
       f"D2d. 缺 score 时用平台那套算法现场算"
       f"（得 {lb._lrclib_score(_missing, '夜曲', '周杰伦'):.2f}，不是 0）")

    # D2e：**同层比相似度、跨层比时长**（§8.136 统一判据的两半）
    _k = lb._lyric_judge_key
    ck(_k(0.99, 229000, 229000) < _k(0.60, 230000, 229000),
       "D2e. 同一层内 → **相似度高的赢**")
    ck(_k(0.60, 229000, 229000) < _k(0.99, 429000, 229000),
       "D2e2. 跨层 → **时长（闸门）优先**，0.99 的也没用")

    # D3：搜索候选里出现 lrclib，且已带歌词 → enrich 不再发请求
    lc.fetch_best = _stub_lrclib()
    lc.search_candidates = lambda kw, **k: [{"id": "77", "trackName": "夜曲",
                                             "artistName": "周杰伦", "albumName": "",
                                             "durationMs": 229000, "lyric": LRC,
                                             "score": 1.0}]
    lb.search = lambda *a, **k: []
    _enrich_n = []
    _real_fetch_lyric = lb.fetch_lyric

    def _count_enrich(**kw):
        _enrich_n.append(kw)
        return {"lyric": "", "tlyric": "", "rlyric": "", "lxlyric": ""}
    lb.fetch_lyric = _count_enrich
    items = lb.search_lyric_candidates("夜曲 周杰伦", target_duration=229000)
    lr = [x for x in items if x.get("platform") == "lrclib"]
    ck(len(lr) == 1, f"D3. 搜索候选里出现 lrclib 一项（实际 {len(lr)} 项）")
    ck(lr and lr[0]["key"] == "lrclib:77" and lr[0]["duration"] == 229000,
       "D3b. key/时长正确（列表按 key 把歌词贴回原行）")
    ck(bool(lr) and lr[0]["has_time"] and lr[0]["line_count"] == 5,
       f"D3c. 搜索时就已算好 has_time/line_count（{(lr[0]['line_count'] if lr else None)} 行）")
    _hit = lb.enrich_lyric_candidate(dict(lr[0])) if lr else {}
    ck(_hit.get("lyric") and _hit.get("line_count") == 5,
       "D3d. enrich 对已带词的候选直接复用（行数没被算坏）")
    ck(_enrich_n == [],
       f"D3e. ⚠ enrich **没有**再发一次取词请求（实际 {len(_enrich_n)} 次）—— 省配额")
    lb.fetch_lyric = _real_fetch_lyric

    # D4：关掉开关 → 候选里不出现 lrclib
    os.environ["AV_LRCLIB"] = "0"
    items2 = lb.search_lyric_candidates("夜曲 周杰伦", target_duration=229000)
    ck([x for x in items2 if x.get("platform") == "lrclib"] == [],
       "D4. 关掉开关 → 候选里没有 lrclib")
    lc.fetch_best = _stub_lrclib(ok=False)
    res3 = lb.fetch_lyric_any("夜曲", artist="周杰伦")
    ck(res3.get("viaSource") != "LRCLIB", "D4b. 关掉开关 → 不做兜底")
    os.environ["AV_LRCLIB"] = "1"

    # D5：兜底失败要如实记进 tried（否则用户只看到"都没找到"）
    lc.fetch_best = _stub_lrclib(ok=False)
    res4 = lb.fetch_lyric_any("夜曲", artist="周杰伦")
    t4 = [t for t in (res4.get("tried") or []) if t.get("platform") == "lrclib"]
    ck(len(t4) == 1 and bool(t4[0].get("error")),
       f"D5. 兜底失败时记一条 lrclib 明细（{t4[0].get('error') if t4 else None}）")

    # D6：LRCLIB 返回的歌词若无时间轴，不该被当成命中
    lc.fetch_best = _stub_lrclib(raw="纯文本没有时间轴")
    res5 = lb.fetch_lyric_any("夜曲", artist="周杰伦")
    ck(res5.get("viaSource") != "LRCLIB",
       "D6. 兜底带回来的歌词无时间轴 → 不当作命中（字幕用不了）")
finally:
    lc.fetch_best = REAL_FETCH_BEST
    lc.search_candidates = REAL_SEARCH_CANDIDATES
    lb.search = _orig_search
    lb.fetch_lyric = _orig_fetch_lyric
    restore()

# ------------------------------------------------------------------ E 真网络
print("\n[E] 真网络（外部依赖；失败只提示、不计 FAIL）", flush=True)
try:
    _reset()
    t0 = time.time()
    r = lc.fetch_best("晴天", artist_name="周杰伦", duration_ms=269000)
    el = time.time() - t0
    if r.get("ok"):
        ck(el < 4.0, f"E1. 单次命中耗时 {el:.2f}s < 4s（守 IPv6 撞墙那个坑）")
        ck(bool(r.get("lyric")) and "[00:" in r["lyric"],
           f"E2. 真取到带时间轴的中文 LRC（{len(r['lyric'].splitlines())} 行）")
        ck(r.get("durationMs") > 0, f"E3. 带回时长（{r.get('durationMs')}ms）")
    else:
        note(f"LRCLIB 未命中/不可达（{r.get('error')}）—— 网络依赖，不计 FAIL")
    t1 = time.time()
    cs2 = REAL_SEARCH_CANDIDATES("夜曲 周杰伦", target_ms=229000, limit=3)
    note(f"真网络 search_candidates：{time.time() - t1:.2f}s、{len(cs2)} 条候选")
    if cs2:
        ck(all("[00:" in c["lyric"] for c in cs2), "E4. 真网络候选都带时间轴")
finally:
    _reset()

print("\n" + "=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for m in FAIL:
    print("  - " + m)
if NOTES:
    print("提示（非失败）：")
    for m in NOTES:
        print("  · " + m)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
