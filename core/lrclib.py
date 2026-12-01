# -*- coding: utf-8 -*-
"""LRCLIB 专业歌词库客户端（§2026-09-23，用户："记得其他软件有专门的歌词插件，有专业的
歌词网站，看看能否借用"）。

## 为什么是 LRCLIB（调研结论，别推翻重来）

- **洛雪生态接不了在线歌词源**：官方《自定义源脚本编写说明》明确 `lyric` / `pic` 只对
  **local** 源开放，在线源（kw/kg/tx/wy/mg）的 `actions` 被硬性限制为 `['musicUrl']`。
  所以"借用专业歌词网站"只能在**本播放器里自己做**，指望换个 lx 音源脚本是走不通的。
- 公开可用的几家横向比过，只有它同时满足四个硬条件：
  **免 key** / `/api/get` 支持**按时长精确匹配**（官方容差 ±2s）/ 返回**标准 LRC**
  （`syncedLyrics`）/ **有中文歌词**（实测中文歌命中且质量良好）。
  被排除的：Musixmatch（免费档只返回 30% 片段）、Genius（API 不返回完整歌词）、
  Lyrics.ovh（无时间轴，对字幕无用）、QQ 官方 OpenAPI（要企业资质）。

## 用法礼仪（官方要求，违反会被限流/封禁）

1. **必须带 User-Agent** —— 不带直接 403；
2. **串行**请求，批量时两次之间隔 200~500ms（本模块用模块级锁 + 最小间隔强制做到）；
3. 429 要**尊重 `Retry-After`** —— 本模块把它转成进程内"静默期"，期间直接短路不再发请求；
4. `/api/search` **不接受 `duration` 参数**、最多返回 20 条、**无分页** ——
   所以"按时长精确匹配"只能靠 `/api/get`；search 拿回来的列表必须**在本地**按时长过滤。

## 定位：**兜底源**，不是首选

调用点在 `lx_bridge.fetch_lyric_any()` 的**末尾** —— 各 lx 平台都找不到时才试它。
这样对现有成功路径**零影响**（不增加任何请求、不改变排序结果），纯粹是"多一层网"。

只依赖标准库（与本项目一致，不引入 requests）。
"""
import gzip
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse

BASE = "https://lrclib.net"
_HOST = urllib.parse.urlsplit(BASE).netloc        # "lrclib.net"（建连用）
# 官方要求带 UA；写清客户端与用途，便于对方在限流时识别。
USER_AGENT = "TingXue/1.0 (TingXue music player; local lyrics fallback)"
# 实测直连 1.6~1.9s（走 Cloudflare，会波动），给足超时；失败就当没有，不拖慢主流程。
DEFAULT_TIMEOUT = 6.0
# 名字相似度门槛：与 `lx_bridge._LYRIC_NAME_MIN_SCORE` 同口径（宁缺勿错配）
NAME_MIN_SCORE = 0.55
# 时长容差（毫秒）：与 `lx_bridge` 同一套口径（§8.135）—— 绝对下限 + 相对 10%
DUR_TOL_MS = 3000
DUR_TOL_RATIO = 0.10
# 官方建议串行 + 200~500ms 间隔；取 250ms（下限留一点余量）
MIN_INTERVAL_S = 0.25

_lock = threading.RLock()         # 串行化：官方要求，也避免我们自己的并发把配额打满
_last_call = 0.0                  # 上次请求时刻（用于最小间隔）
_block_until = 0.0                # 429 静默期截止时刻


def _ipv4_create_connection(address, timeout=None, source_address=None):
    """只解析并使用 **IPv4** 建连（逐个尝试，第一个通就用）。

    ⚠ 这不是"洁癖"，是**实测必需**，别改回 `socket.create_connection`：

    实测（本机，2026-09-23）：`lrclib.net` 有 AAAA 记录，`getaddrinfo` 返回
    **IPv6 优先**，而其中**第一个** IPv6 地址 TCP 连接会**卡满超时**（8s 都不通）。
    `socket.create_connection` 是**串行**试地址列表 —— 于是每次请求都先撞一次墙：
    Python urllib 实测 **7.7s**，而 curl（有 Happy Eyeballs，会并行回落）只要 **1.4s**。
    差的 6 秒全在这个"撞墙"上。只挑 IPv4 后，实测 **~1.4s**，与 curl 一致。

    （这是"目标站点有 AAAA 记录但本机 IPv6 出口不通"的通用坑，不只影响本模块。）
    """
    host, port = address[0], address[1]
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    err = None
    for fam, typ, proto, _cn, sa in infos:
        sock = socket.socket(fam, typ, proto)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as e:
            err = e
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
    if err is not None:
        raise err
    raise OSError("没有可用的 IPv4 地址")


class _Conn(http.client.HTTPSConnection):
    """HTTPS 连接：把建连换成**只走 IPv4** 的那版。

    ⚠ 必须在 `__init__` 里设**实例属性**，不能在类上覆盖 `_create_connection`：
    `http.client.HTTPConnection.__init__` 会执行 `self._create_connection =
    socket.create_connection` —— 类属性会被这个实例属性**盖掉**，于是"改了等于没改"。
    （实测踩过：以为已经是 IPv4 了，实际每次请求仍在撞 IPv6，白白多花 6 秒。）
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _ipv4_create_connection


def enabled():
    """是否启用 LRCLIB 兜底。

    优先级：环境变量 `AV_LRCLIB`（`0`/`false`/`off`/`no` 关闭）> 配置项 `lrclib` > 默认开。
    环境变量那层是给排障用的：出问题时不必进设置就能关掉。
    """
    v = (os.environ.get("AV_LRCLIB", "") or "").strip().lower()
    if v in ("0", "false", "off", "no"):
        return False
    if v in ("1", "true", "on", "yes"):
        return True
    try:
        import config
    except ImportError:                      # 独立脚本只加了 core/
        try:
            from core import config
        except ImportError:
            return True
    try:
        return bool(config.lrclib_enabled())
    except Exception:  # noqa: BLE001
        return True


def _norm(s):
    """归一化：去括号补充说明（`(Live)`/`【纯音乐】`）、去标点空白、小写、全角转半角。

    与 `lx_bridge._norm_name` 同思路，但这里**故意不 import 它** —— `lx_bridge` 要 import
    本模块，反向依赖会成环。规则保持简单一致即可（比的是"像不像同一首"，不是精确相等）。
    """
    s = (s or "").strip().lower()
    # 全角 → 半角（ASCII 可见区）
    out = []
    for ch in s:
        o = ord(ch)
        out.append(chr(o - 0xFEE0) if 0xFF01 <= o <= 0xFF5E else ch)
    s = "".join(out)
    s = re.sub(r"[\[\]【】()（）].*?[\[\]【】()（）]", "", s)   # 括号补充说明
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)                 # 标点/空白
    return s


def _score(want_title, got_title, want_artist="", got_artist=""):
    """0~1：像不像同一首（曲名为主 + 歌手加成/扣分）。与 lx 侧口径一致。"""
    a, b = _norm(want_title), _norm(got_title)
    if not a or not b:
        return 0.0
    if a == b:
        base = 1.0
    elif a in b or b in a:
        base = 0.75
    else:
        base = 0.0
    wa, ga = _norm(want_artist), _norm(got_artist)
    if wa and ga:
        if wa == ga or wa in ga or ga in wa:
            base = min(1.0, base + 0.15)
        else:
            base -= 0.25
    return max(0.0, base)


def _tier_key(d_ms, sc, target_ms):
    """排序键：时长分层（0=对得上 → 1=知道但差很远 → 2=没给时长）→ **相似度** → Δ。

    §8.135（用户 2026-09-24 口径）：容差 `max(3 秒, 目标时长 × 10%)`；
    且**"知道时长"一律排在"不知道时长"之前** —— 没给时长的源更不可信。
    §8.136（用户）：层内改为**相似度优先**（原来 Δ 在前）、Δ 只做同分兜底。
    （与 `lx_bridge._lyric_judge_key` 同一套口径，两处必须同步改。）
    """
    if target_ms > 0 and d_ms > 0:
        dist = abs(d_ms - target_ms)
        tol = max(DUR_TOL_MS, int(int(target_ms) * DUR_TOL_RATIO))
        tier = 0 if dist <= tol else 1
    else:
        dist, tier = float("inf"), 2
    return (tier, -float(sc or 0), dist)


def _to_ms(rec):
    """LRCLIB 的 `duration` 是**秒**（可能是小数）；我们内部一律毫秒。"""
    try:
        return int(float(rec.get("duration") or 0) * 1000)
    except Exception:  # noqa: BLE001
        return 0


# 时间轴判据：`[mm:ss` 起手（对字幕有用才有意义）。
# 按定义 `syncedLyrics` 就该是同步歌词，但**不能只信字段名** —— 上游数据出错时这里要兜住，
# 否则会出现"列表里看着有效、当字幕用时一动不动"。
_TIME_RE = re.compile(r"\[\d{1,2}:\d{2}")


def _has_time(lrc):
    return bool(_TIME_RE.search(lrc or ""))


def _pick(records, want_title, want_artist, target_ms):
    """从 search 结果里挑最好的一条（时长优先）。返回 `(记录, 相似度)`，没合适的返回 `(None, 0)`。"""
    scored = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        lrc = (r.get("syncedLyrics") or "").strip()
        if not lrc or not _has_time(lrc):
            continue                                  # 无时间轴对字幕没用，直接跳过
        sc = _score(want_title, r.get("trackName") or "",
                    want_artist, r.get("artistName") or "")
        if sc < NAME_MIN_SCORE:
            continue
        scored.append((r, sc))
    if not scored:
        return None, 0.0
    best = min(scored, key=lambda it: _tier_key(_to_ms(it[0]), it[1], target_ms))
    return best[0], best[1]


def search_candidates(keyword, target_ms=0, limit=6):
    """按关键词搜出一批**可人工挑选**的候选（给「歌词搜索」窗用）。

    与 `fetch_best` 的分工：那个是"自动挑一条"，这个是"都摆出来让人挑"。

    ⚠ 用 `q=`（任意字段关键字）而不是 `track_name=`：调用方传进来的 keyword 有两种形态 ——
    在线歌是**纯曲名**、本地歌是**「曲名 歌手」**。用 `q` 两种都搜得到，然后本地再判相似度。
    相似度取两种口径的较大值：`keyword vs 曲名`、`keyword vs 曲名+歌手`
    （后者让"夜曲 周杰伦"这种拼接词也能与"夜曲 / 周杰伦"完美对上）。
    """
    out = []
    kw = (keyword or "").strip()
    if not kw or not enabled():
        return out
    data, err, _until = _request("/api/search", {"q": kw}, DEFAULT_TIMEOUT)
    if err or not isinstance(data, list):
        return out
    scored = []
    for r in data:
        if not isinstance(r, dict):
            continue
        lrc = (r.get("syncedLyrics") or "").strip()
        if not lrc or not _has_time(lrc):
            continue
        tn = r.get("trackName") or ""
        an = r.get("artistName") or ""
        sc = max(_score(kw, tn, "", an), _score(kw, (tn + " " + an).strip()))
        if sc < NAME_MIN_SCORE:
            continue
        scored.append((r, sc))
    scored.sort(key=lambda it: _tier_key(_to_ms(it[0]), it[1], target_ms))
    for r, sc in scored[:max(1, int(limit))]:
        out.append({"id": str(r.get("id") or ""),
                    "trackName": r.get("trackName") or "",
                    "artistName": r.get("artistName") or "",
                    "albumName": r.get("albumName") or "",
                    "durationMs": _to_ms(r),
                    "lyric": (r.get("syncedLyrics") or "").strip(),
                    "score": round(float(sc), 2)})
    return out


def _request(path, params, timeout):
    """GET 一次并返回 `(data, error, blocked_until)`；`error` 非空即失败。

    锁在这里（而不是各调用方）—— 这样**任何**调用路径都自动串行，且能在锁内强制
    官方要求的"两次请求之间 200~500ms"最小间隔。`RLock` 是为了调用方若已持锁也不死锁。

    用 `http.client` 而不是 `urllib.request`：只为能换掉建连方式（只走 IPv4，
    见 `_ipv4_create_connection` 的实测说明）。urllib 走 `HTTPSHandler` 默认类，改不进去。
    """
    global _last_call, _block_until
    with _lock:
        now = time.time()
        if _block_until > now:
            return None, "限流静默中（%ds 后重试）" % int(_block_until - now + 1), _block_until
        # 最小间隔：官方要求串行且间隔 200~500ms，否则容易被判定为滥用
        gap = now - _last_call
        if _last_call and gap < MIN_INTERVAL_S:
            time.sleep(MIN_INTERVAL_S - gap)
        q = "&".join("%s=%s" % (urllib.parse.quote(str(k)), urllib.parse.quote(str(v)))
                     for k, v in (params or {}).items() if v not in (None, ""))
        target = path + (("?" + q) if q else "")
        conn = None
        try:
            conn = _Conn(_HOST, timeout=timeout,
                         context=ssl.create_default_context())
            conn.request("GET", target, headers={
                "User-Agent": USER_AGENT,             # 不带会被 403
                "Accept": "application/json",
                # 响应体不小（一次 search 实测 **200KB**，因为每条记录都带完整 LRC 文本），
                # 压缩后能省一大截传输时间。
                "Accept-Encoding": "gzip",
                "Connection": "close",                # 一次性请求，别让服务端等 keep-alive
            })
            resp = conn.getresponse()
            raw_bytes = resp.read()
            if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                try:
                    raw_bytes = gzip.decompress(raw_bytes)
                except Exception:  # noqa: BLE001
                    pass                          # 解不开就按原样解析（下面会走 JSON 失败分支）
            body = raw_bytes.decode("utf-8", "replace")
            status = resp.status
            _last_call = time.time()
            if status == 404:
                # 官方语义：精确匹配不到就是 404，**不是**错误
                return None, "not_found", 0.0
            if status == 429:
                try:
                    ra = int(float(resp.getheader("Retry-After") or 30))
                except Exception:  # noqa: BLE001
                    ra = 30
                ra = max(5, min(600, ra))
                _block_until = time.time() + ra
                return None, "被限流（%ds 后重试）" % ra, _block_until
            if status != 200:
                return None, "HTTP %d" % status, 0.0
            return (json.loads(body) if body.strip() else None), "", 0.0
        except (socket.timeout, TimeoutError):
            _last_call = time.time()
            return None, "超时（%.0fs）" % float(timeout), 0.0
        except (OSError, http.client.HTTPException) as e:
            _last_call = time.time()
            return None, "网络错误：%s" % str(e)[:60], 0.0
        except (ValueError, json.JSONDecodeError):
            _last_call = time.time()
            return None, "返回内容不是 JSON", 0.0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass


def fetch_best(track_name, artist_name="", duration_ms=0, album_name="",
               timeout=None, allow_search=True):
    """按"曲名 + 歌手 + 时长"取一份**带时间轴**的歌词。

    返回 `{ok, lyric, trackName, artistName, durationMs, how, error, rateLimited}`：
      · `how`：命中的方式 —— `"get"`（`/api/get` 精确匹配，含 ±2s 时长）/ `"search"`（模糊搜索本地挑）；
      · `lyric`：标准 LRC 文本（`syncedLyrics`）；`ok=False` 时为空串；
      · 任何失败都**不抛异常** —— 它只是兜底源，绝不能让上层取歌词流程崩掉。
    """
    res = {"ok": False, "lyric": "", "trackName": "", "artistName": "",
           "durationMs": 0, "how": "", "error": "", "rateLimited": False}
    nm = (track_name or "").strip()
    if not nm:
        res["error"] = "曲名为空"
        return res
    if not enabled():
        res["error"] = "已关闭（AV_LRCLIB=0 或设置里关掉了）"
        return res
    ar = (artist_name or "").strip()
    tgt = max(0, int(duration_ms or 0))
    to = float(timeout or DEFAULT_TIMEOUT)

    # 整个"先 /api/get、不成再 /api/search"作为一个**串行单元**：两次请求都必须守官方的
    # 最小间隔，且不希望中间被别的调用插队（兜底场景调用很少，排一下队没有代价）。
    with _lock:
        # ---- ① 精确匹配：`/api/get` 支持 duration（官方容差 ±2s）----
        # 官方要求 track_name 与 artist_name **都**必填，所以没歌手时只能走 search。
        if ar:
            params = {"track_name": nm, "artist_name": ar}
            if album_name:
                params["album_name"] = album_name
            if tgt > 0:
                sec = int(round(tgt / 1000.0))
                if 1 <= sec <= 3600:                 # 官方范围，越界会被拒
                    params["duration"] = sec
            data, err, until = _request("/api/get", params, to)
            if isinstance(data, dict) and (data.get("syncedLyrics") or "").strip():
                res.update({"ok": True, "lyric": data["syncedLyrics"].strip(),
                            "trackName": data.get("trackName") or nm,
                            "artistName": data.get("artistName") or ar,
                            "durationMs": _to_ms(data),
                            "how": "get"})
                return res
            if err and err != "not_found":
                res["error"] = err
                res["rateLimited"] = bool(until)
                # 网络/限流类错误就别再打第二次（search）了，徒增配额消耗
                if until or err.startswith("网络错误"):
                    return res

        if not allow_search:
            if not res["error"]:
                res["error"] = "精确匹配未命中，且不允许模糊搜索"
            return res

        # ---- ② 模糊搜索：search **不吃 duration**，拿回本地按时长+名字挑 ----
        params = {"track_name": nm}
        if ar:
            params["artist_name"] = ar
        data, err, until = _request("/api/search", params, to)
        if err:
            res["error"] = err
            res["rateLimited"] = bool(until)
            return res
        recs = data if isinstance(data, list) else []
        hit, sc = _pick(recs, nm, ar, tgt)
        if hit is None:
            res["error"] = ("搜索到 %d 条，但没有一条同时满足「有 LRC 时间轴 + 曲名匹配」"
                            % len(recs)) if recs else "没有搜索结果"
            return res
        res.update({"ok": True, "lyric": (hit.get("syncedLyrics") or "").strip(),
                    "trackName": hit.get("trackName") or nm,
                    "artistName": hit.get("artistName") or ar,
                    "durationMs": _to_ms(hit),
                    "how": "search", "score": round(float(sc), 2)})
        return res


def state():
    """诊断用：当前开关、静默期、最近一次调用时刻。"""
    now = time.time()
    return {"enabled": enabled(), "blockedForS": max(0, int(_block_until - now)),
            "lastCallAgoS": (None if not _last_call else round(now - _last_call, 1))}
