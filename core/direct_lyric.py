# -*- coding: utf-8 -*-
r"""§8.177 官方**直连**歌词通道：网易云 / 酷狗（不经过音源、不经过第三方代理）。

## 为什么需要它（§8.176 的实测结论）

跑了一张逐源记分卡（3 首歌 × 4 平台 × 16 个音源）：
**只有 `HYWmusic_beta_公益测试` 一个源真能供词**，而且只覆盖 wy/tx；`kw`/`kg` **全灭**。
失败分两类：一半的源根本没实现取词（`action not support`），另一半"返回空歌词"。
⇒ 歌词实际只靠一个源撑着，它一抖就"取词全失败"。

而**官方接口直连是好的**（本文件全部实测过）：

| 平台 | 接口 | 实测 |
|---|---|---|
| 网易云 | `music.163.com/api/search/get` | 3/3 关键词命中 |
| 网易云 | `music.163.com/api/song/lyric?id=…` | 38~72 行带时间轴，一首还带 36 行翻译 |
| 酷狗 | `songsearch.kugou.com/song_search_v2` → `krcs.kugou.com/search` → `lyrics.kugou.com/download` | 39 行带时间轴 |

**关键性质**：这两个通道**不需要任何音源、不经过任何第三方代理** ——
源全挂、代理全死，它照样出词。这就是"稳"的来源。

## 对外接口（`lx_bridge` 只调这三个）

    enabled()                                  -> bool
    lyric_by_id(platform, song_id, ...)        -> dict | None   手工列表里已有 id 时走这条
    fetch_best(platform, name, artist, ...)    -> dict | None   自动取词只有曲名时走这条（含搜索）

## 设计约束

* **不抛错**：任何网络/解析异常都吞掉并返回 None / `{ok: False, error}` —— 歌词缺失
  绝不能让播放或下载失败（与 `core/lrclib.py` 同一条纪律）。
* **短超时**：都在起播/补词的路径上，宁可放弃也不能拖住 UI。
* **不缓存**：调用点（`lx_bridge`）自己负责"同一次取词只问一遍"。
"""
import base64
import html
import json
import os
import re
import urllib.parse
import urllib.request
import zlib

TIMEOUT_S = 8.0
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# 支持的平台（与音源体系的平台码一致：wy=网易云 / kg=酷狗 / tx=QQ音乐）
# ⚠ **酷我（kw）故意不在列表里**：它的 web 接口（`songinfoandlrc` / `api/www/search`）
#    实测一律回 `音乐查询失败 status 301`，且首页只发反爬 cookie、**拿不到 `kw_token`**，
#    各种会话/cookie 组合都被拒 ⇒ 直连走不通（不是"平台没歌词"，是加了会话校验）。
#    酷我的歌词仍走音源 / LRCLIB（见 §8.176/§8.178）。
SUPPORTED = ("wy", "kg", "tx")

_REFERER = {"wy": "https://music.163.com/", "kg": "https://www.kugou.com/",
            "tx": "https://y.qq.com/"}


# ============================================================ 开关
def enabled() -> bool:
    """环境变量 `AV_DIRECT_LYRIC`（0/false/off/no 关闭）> 配置项 `direct_lyric` > 默认**开**。"""
    v = (os.environ.get("AV_DIRECT_LYRIC") or "").strip().lower()
    if v in ("0", "false", "off", "no"):
        return False
    if v in ("1", "true", "on", "yes"):
        return True
    try:
        import config
        if hasattr(config, "direct_lyric_enabled"):
            return bool(config.direct_lyric_enabled())
        return bool((config.av_load_config() or {}).get("direct_lyric", True))
    except Exception:  # noqa: BLE001
        return True


# ============================================================ HTTP
def _get(url, referer="", timeout=TIMEOUT_S):
    """GET → 文本；失败返回 None（**不抛**）。"""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": _UA,
            "Referer": referer or "https://music.163.com/",
            "Accept": "application/json,text/plain,*/*",
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        if raw[:3] == b"\xef\xbb\xbf":          # 去掉 BOM
            raw = raw[3:]
        return raw.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None


def _get_json(url, referer=""):
    t = _get(url, referer)
    if not t:
        return None
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        return None


# ============================================================ 打分
def _norm(s) -> str:
    """归一化：去掉空白/括号/标点，只留字母数字与汉字。"""
    s = (s or "").lower()
    return re.sub(r"[\s\-_·、,，.。!！?？'\"“”‘’()（）\[\]【】《》<>/\\|+~`]+", "", s)


def _name_score(name, cand_name, artist="", cand_artist="") -> float:
    """0~1 的粗匹配分：曲名 0.7 + 歌手 0.3（互相包含即算命中）。

    与 `lx_bridge._name_score` 同一口径（互相包含、归一化后比较），
    刻意不去 import 那边的私有函数，免得两个模块互相纠缠。
    """
    a, b = _norm(name), _norm(cand_name)
    if not a or not b:
        return 0.0
    nm = 1.0 if a == b else (0.8 if (a in b or b in a) else 0.0)
    if not nm:
        return 0.0
    sc = 0.7 * nm
    if artist:
        x, y = _norm(artist), _norm(cand_artist)
        if x and y and (x == y or x in y or y in x):
            sc += 0.3
    elif not cand_artist:
        sc += 0.15
    return min(1.0, sc)


def _dur_ok(cand_ms, target_ms) -> bool:
    """时长对不对得上（容差 max(3s, 10%)；`target_ms<=0` 视为"没给时长"→ 不拦）。"""
    if not target_ms or not cand_ms:
        return True
    return abs(int(cand_ms) - int(target_ms)) <= max(3000, int(target_ms * 0.10))


# ============================================================ 网易云
def _wy_search(keyword, limit=6):
    url = ("https://music.163.com/api/search/get?s=%s&type=1&limit=%d&offset=0"
           % (urllib.parse.quote(keyword), int(limit)))
    j = _get_json(url, _REFERER["wy"])
    out = []
    for s in ((j or {}).get("result") or {}).get("songs") or []:
        try:
            ar = "/".join([a.get("name") or "" for a in (s.get("artists") or [])])
            out.append({"platform": "wy", "id": str(s.get("id")),
                        "name": s.get("name") or "", "artist": ar,
                        "durationMs": int(s.get("duration") or 0)})
        except Exception:  # noqa: BLE001
            continue
    return out


def _wy_lyric(song_id):
    url = ("https://music.163.com/api/song/lyric?id=%s&lv=1&kv=1&tv=-1"
           % urllib.parse.quote(str(song_id)))
    j = _get_json(url, _REFERER["wy"])
    if not isinstance(j, dict):
        return None
    lrc = ((j.get("lrc") or {}).get("lyric") or "").strip()
    tly = ((j.get("tlyric") or {}).get("lyric") or "").strip()
    if not lrc:
        return None
    return {"lyric": lrc, "tlyric": tly}


# ============================================================ 酷狗
def _kg_search(keyword, limit=6):
    url = ("https://songsearch.kugou.com/song_search_v2?keyword=%s&page=1&pagesize=%d"
           "&platform=WebFilter&format=json" % (urllib.parse.quote(keyword), int(limit)))
    j = _get_json(url, _REFERER["kg"])
    out = []
    for s in (((j or {}).get("data") or {}).get("lists")) or []:
        try:
            out.append({"platform": "kg", "id": str(s.get("FileHash") or ""),
                        "name": s.get("SongName") or "", "artist": s.get("SingerName") or "",
                        "durationMs": int(float(s.get("Duration") or 0) * 1000),
                        "extra": {"mix": s.get("EMixSongID") or "",
                                  "album_id": s.get("AlbumID") or ""}})
        except Exception:  # noqa: BLE001
            continue
    return out


# ---------------------------------------------------------------- 酷狗 KRC（真逐字）
# §2026-11-09：酷狗除了普通 LRC，还能给 **KRC**（逐字时间轴）。洛雪的做法（`musicSdk/kg/lyric.js`）：
#   · 搜索候选里看 `krctype == 1 && contenttype != 1` → 那一条有 KRC；
#   · 下载时用 `fmt=krc` → 返回的 `content` 是 base64(KRC)；
#   · 解码：去掉前 4 字节 → 16 字节密钥逐字节 XOR → zlib 解压（`lyricUtils/kg.js::decodeKrc`）。
# KRC 正文形如 `[行起始ms,行长ms]<字偏移ms,字长ms,0>字…`（**偏移相对行首**），
# 转成洛雪的增强 LRC：`[mm:ss.mmm]<字偏移ms,字长ms>字…` —— 正是本项目 `[wx:]` 的载体格式。
_KRC_KEY = bytes((0x40, 0x47, 0x61, 0x77, 0x5e, 0x32, 0x74, 0x47,
                   0x51, 0x36, 0x31, 0x2d, 0xce, 0xd2, 0x6e, 0x69))
_KRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_KRC_CHAR_RE = re.compile(r"<(\d+),(\d+),-?\d+>")
_KRC_LANG_RE = re.compile(r"^\[language:([A-Za-z0-9+/=\\]+)\]$")


def _krc_stamp(ms) -> str:
    ms = max(0, int(ms))
    return "%02d:%02d.%03d" % (ms // 60000, (ms % 60000) // 1000, ms % 1000)


def _krc_parse(text):
    """KRC 正文 → `{lyric, lxlyric, tlyric, rlyric}`（洛雪 `parseLyric` 的等价实现）。"""
    plain, lx = [], []
    lang = []
    stamps = []
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("[id:$"):
            continue
        m = _KRC_LANG_RE.match(line)
        if m:
            try:
                info = json.loads(base64.b64decode(m.group(1)).decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                info = {}
            lang.extend(info.get("content") or [])
            continue
        m = _KRC_LINE_RE.match(line)
        if not m:
            # `[ar:]` / `[ti:]` / `[offset:]` 之类头部：主歌词里原样留着
            if line.startswith("[") and "<" not in line:
                plain.append(line)
                lx.append(line)
            continue
        stamp = _krc_stamp(m.group(1))
        body = m.group(3)
        plain.append("[%s]%s" % (stamp, _KRC_CHAR_RE.sub("", body)))
        lx.append("[%s]%s" % (stamp, _KRC_CHAR_RE.sub(
            lambda x: "<%s,%s>" % (x.group(1), x.group(2)), body)))
        stamps.append(stamp)

    # 扩展歌词（`[language:]` 里的翻译/音译）：按"第几条带时间的行"对齐
    trans, roma = [], []
    for item in lang:
        try:
            kind = int(item.get("type"))
        except Exception:  # noqa: BLE001
            continue
        rows = item.get("lyricContent") or []
        if not isinstance(rows, list):
            continue
        body = "\n".join("[%s]%s" % (stamps[i], "".join(str(ch) for ch in row))
                         for i, row in enumerate(rows) if i < len(stamps) and row)
        if not body.strip():
            continue
        (trans if kind == 1 else roma).append(body)
    return {
        "lyric": "\n".join(plain).strip(),
        "lxlyric": "\n".join(lx).strip(),
        "tlyric": "\n".join(trans).strip(),
        "rlyric": "\n".join(roma).strip(),
    }


def _krc_decode(content):
    """base64(KRC) → 解析结果；解不开返回 None（调用方退回普通 LRC）。"""
    try:
        raw = base64.b64decode(content)
    except Exception:  # noqa: BLE001
        return None
    if len(raw) <= 4:
        return None
    buf = bytearray(raw[4:])
    for i in range(len(buf)):
        buf[i] ^= _KRC_KEY[i % 16]
    try:
        text = zlib.decompress(bytes(buf)).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None
    got = _krc_parse(text)
    return got if (got.get("lyric") or "").strip() else None


def _kg_download(kid, key, fmt):
    """按指定格式下载酷狗歌词；`fmt=krc` 时解码成逐字，其余按 base64 LRC 处理。"""
    durl = ("https://lyrics.kugou.com/download?ver=1&client=pc&id=%s&accesskey=%s"
            "&fmt=%s&charset=utf8" % (urllib.parse.quote(str(kid)),
                                      urllib.parse.quote(str(key)), fmt))
    dj = _get_json(durl, _REFERER["kg"])
    content = (dj or {}).get("content") or ""
    if not content:
        return None
    if str((dj or {}).get("fmt") or fmt).lower() == "krc":
        return _krc_decode(content)
    try:
        lrc = base64.b64decode(content).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None
    # ⚠ 酷狗解码出来的 LRC 常带 UTF-8 BOM（实测首行是 `\ufeff[id:$00000000]`）——
    #   不剥掉会让首行变成一个"非法行"，下游按行解析时凭空多一行垃圾。
    lrc = lrc.lstrip("\ufeff").strip()
    if not lrc:
        return None
    # 酷狗用的是 `[ar:]`/`[ti:]` 头（LRC 标准），桥接那边还有 `fix_kg_lyric` 会再规范一遍
    return {"lyric": lrc, "tlyric": "", "rlyric": "", "lxlyric": ""}


def _kg_has_krc(cand) -> bool:
    """候选是否提供 KRC（洛雪 `krctype == 1 && contenttype != 1`）。"""
    try:
        return int(cand.get("krctype") or 0) == 1 and int(cand.get("contenttype") or 0) != 1
    except Exception:  # noqa: BLE001
        return False


def _kg_lyric(hash_or_id, keyword="", mix=""):
    """取酷狗歌词：先用 hash 在 krcs 检索到 (id, accesskey)，再下载。

    **优先 KRC（真逐字）**：候选里有 `krctype=1` 就要 `fmt=krc` 并解码；解不开才退回
    `fmt=lrc`。以前这里写死 `fmt=lrc`，所以"真逐字"永远拿不到。
    """
    if not hash_or_id:
        return None
    url = ("https://krcs.kugou.com/search?ver=1&man=yes&client=mobi&keyword=%s&hash=%s"
           "&album_audio_id=%s" % (urllib.parse.quote(keyword or ""),
                                   urllib.parse.quote(str(hash_or_id)),
                                   urllib.parse.quote(str(mix or ""))))
    j = _get_json(url, _REFERER["kg"])
    cands = (j or {}).get("candidates") or []
    if not cands:
        return None
    c = next((x for x in cands if _kg_has_krc(x)), cands[0])
    kid, key = c.get("id"), c.get("accesskey")
    if not kid or not key:
        return None
    if _kg_has_krc(c):
        got = _kg_download(kid, key, "krc")
        if got:
            return got
    return _kg_download(kid, key, "lrc")


# ============================================================ 腾讯（QQ音乐）
# 实测（2026-09-26）：只要 `Referer: https://y.qq.com/` 就能用，**不需要签名/cookie**。
#   · 搜索 `c.y.qq.com/soso/fcgi-bin/client_search_cp` → 3 命中，拿 `songmid`
#   · 取词 `c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid=…&nobase64=1` → 38 行
# ⚠ 搜索参数**别乱加**：实测多传 `t=0&cr=1` 会让结果变空（`curnum:0`）；
#   `w=…&format=json&n=<limit>&p=1` 这三样就够。
def _tx_search(keyword, limit=6):
    url = ("https://c.y.qq.com/soso/fcgi-bin/client_search_cp?w=%s&format=json&n=%d&p=1"
           % (urllib.parse.quote(keyword), int(limit)))
    j = _get_json(url, _REFERER["tx"])
    out = []
    for s in ((((j or {}).get("data") or {}).get("song") or {}).get("list")) or []:
        try:
            out.append({"platform": "tx", "id": str(s.get("songmid") or ""),
                        "name": html.unescape(s.get("songname") or ""),
                        "artist": html.unescape("/".join(
                            [a.get("name") or "" for a in (s.get("singer") or [])])),
                        # ⚠ QQ 的 `interval` 是**秒**（不是毫秒），别照抄别家
                        "durationMs": int(float(s.get("interval") or 0) * 1000)})
        except Exception:  # noqa: BLE001
            continue
    return out


def _tx_lyric(songmid):
    url = ("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid=%s"
           "&format=json&nobase64=1&g_tk=5381" % urllib.parse.quote(str(songmid)))
    j = _get_json(url, _REFERER["tx"])
    if not isinstance(j, dict):
        return None
    # `nobase64=1` 时直接给明文 LRC；个别情况仍会给 base64，这里两种都兜住
    lrc = j.get("lyric") or ""
    if lrc and "[" not in lrc[:16]:
        try:
            lrc = base64.b64decode(lrc).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
    lrc = html.unescape(lrc).strip()
    tr = html.unescape(j.get("trans") or "").strip()
    if not lrc:
        return None
    return {"lyric": lrc, "tlyric": tr}


# ============================================================ 对外
def lyric_by_id(platform, song_id, name="", artist="", duration_ms=0, mix=""):
    """**已知 id** 时直接取词（手工候选列表走这条）。失败返回 None。"""
    if platform not in SUPPORTED or not song_id:
        return None
    got = None
    try:
        if platform == "wy":
            got = _wy_lyric(song_id)
        elif platform == "kg":
            got = _kg_lyric(song_id, keyword=(f"{name} {artist}".strip() if name else ""), mix=mix)
        elif platform == "tx":
            got = _tx_lyric(song_id)
    except Exception:  # noqa: BLE001
        got = None
    if not got:
        return None
    return {"ok": True, "platform": platform, "id": str(song_id),
            "lyric": got["lyric"], "tlyric": got.get("tlyric") or "",
            "rlyric": got.get("rlyric") or "", "lxlyric": got.get("lxlyric") or "",
            "trackName": name, "artistName": artist, "durationMs": int(duration_ms or 0),
            "how": "direct-by-id", "score": 1.0, "viaSource": _label(platform)}


def fetch_best(platform, name, artist="", duration_ms=0, limit=6):
    """按"曲名 + 歌手"搜一次再取词（自动取词走这条），返回**够好**的那条或 None。

    选法：先过曲名门槛（`_name_score` ≥ 0.7），再按时长对得上优先、其次分高者。
    与 `lx_bridge._pick_lyric_candidate` 同一思路（**时长优先**），理由也一样：
    同名 DJ版/现场版只靠曲名分不开。
    """
    if platform not in SUPPORTED or not (name or "").strip():
        return None
    kw = f"{name} {artist}".strip()
    try:
        if platform == "wy":
            cands = _wy_search(kw, limit)
        elif platform == "kg":
            cands = _kg_search(kw, limit)
        else:
            cands = _tx_search(kw, limit)
    except Exception:  # noqa: BLE001
        return None
    scored = []
    for c in cands:
        sc = _name_score(name, c.get("name") or "", artist, c.get("artist") or "")
        if sc >= 0.7:
            scored.append((c, sc))
    if not scored:
        return None
    # 时长对得上的优先；同档比分数；再同档比"离目标时长更近"
    def _key(item):
        c, sc = item
        ok = 1 if _dur_ok(c.get("durationMs"), duration_ms) else 0
        dd = abs(int(c.get("durationMs") or 0) - int(duration_ms or 0)) if duration_ms else 0
        return (-ok, -round(sc, 3), dd)

    best, best_sc = sorted(scored, key=_key)[0]
    got = None
    try:
        if platform == "wy":
            got = _wy_lyric(best["id"])
        elif platform == "kg":
            got = _kg_lyric(best["id"], keyword=kw, mix=(best.get("extra") or {}).get("mix"))
        else:
            got = _tx_lyric(best["id"])
    except Exception:  # noqa: BLE001
        got = None
    if not got:
        return {"ok": False, "platform": platform, "error": "直连未取到歌词"}
    return {"ok": True, "platform": platform, "id": best["id"],
            "lyric": got["lyric"], "tlyric": got.get("tlyric") or "",
            "rlyric": got.get("rlyric") or "", "lxlyric": got.get("lxlyric") or "",
            "trackName": best.get("name") or name, "artistName": best.get("artist") or artist,
            "durationMs": int(best.get("durationMs") or 0),
            "how": "direct", "score": round(best_sc, 2), "viaSource": _label(platform)}


def _label(platform) -> str:
    return {"wy": "网易云(直连)", "kg": "酷狗(直连)", "tx": "QQ音乐(直连)"}.get(platform, platform)
