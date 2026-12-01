# -*- coding: utf-8 -*-
"""猜你喜欢（V2.03）：按播放历史猜口味 —— 高频歌手为主，曲风榜单补歌。

用户口径（2026-11-16）：
  · 主页新增「猜你喜欢」区块；
  · 左栏「随便听听」直接按这份推荐整单播放；
  · 本地文件的播放也记进历史，画像不只靠在线歌。

数据来源（全部免登录、复用现有桥）：
  · `core/play_history`：最近 100 首（最新在前，在线 + 本地混排）；
  · 歌手通道：`lx_bridge.search()` 按歌手名搜歌，只留该歌手本人的歌；
  · 曲风通道：`lx_bridge.chart()` 取曲风榜（ID3 `genre` → 榜单映射）；
  · 本地曲风：mutagen 读 `genre`（没有标签就跳过，不强求）。

缓存：`AV_PERSIST_DIR/recommend_cache.json`
  · **永久保存**，不按时间过期 —— 只有历史条数变化 ≥ 8 首、或用户点「换一批」时才重算；
  · 「换一批」会把新找到的歌追加进池子（上限 120），不重复展示旧歌。

失败降级：任何通道抛异常都只丢那一路；全空时返回空列表，界面提示
"多听几首，我才能猜得更准"，不阻塞其它功能。
"""
import datetime
import hashlib
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

try:
    import config
    import lx_bridge as _lx
    import play_history as _history
    import online_favorites as _fav
except ImportError:  # pragma: no cover
    from core import config
    from core import lx_bridge as _lx
    from core import play_history as _history
    from core import online_favorites as _fav

_CACHE_FILE = "recommend_cache.json"
_AFFINITY_FILE = "radio_affinity.json"
_REBUILD_DELTA = 8                # 历史条数变化达到这个数就重算（不按时间过期）
_SIG_TOP = 20                     # 历史签名只看最近 20 首（口味变化比条数更灵敏）
_PROFILE_MAX = 300                # 画像最多吃最近 300 首（历史可留 1000，老歌逐渐降权）
_LOCAL_GENRE_MAX = 40             # 每次画像最多读 40 个本地文件的 ID3 曲风
_MAX_ARTISTS = 5                  # 画像最多取 5 位歌手
_MAX_GENRES = 2                   # 画像最多取 2 种曲风
_PER_ARTIST = 6                   # 每位歌手最多取 6 首
_PER_GENRE = 12                   # 每种曲风最多取 12 首
_MAX_POOL = 120                   # 推荐池上限（「换一批」会不断往池子里补新歌）
# 2026-11-30（用户）：不要"同一歌手刷屏"，也不必把听过的歌绝对排除。
# 口径按推荐池 120 首推算：同一歌手 ≤ 12 首、已听过 ≤ 12 首（均约 10%）；
# 一次列表 30 首则约 3 首（「左右」允许候选不够多样时放宽补齐）。
_ARTIST_RATIO = 0.10              # 同一歌手在结果里的占比上限
_LISTENED_RATIO = 0.10            # 已听过的歌在结果里的占比上限（允许少量回放）
_CACHE_VERSION = 2                # 推荐池口径版本（改配额/结构时 +1，旧缓存自动重算）
_ARTIST_PLATFORMS = ("kw", "kg", "tx", "wy")

# 曲风 → (平台, 榜单 id, 榜名)。只收四平台公开榜里**确实存在**的曲风榜；
# 榜单 id 取自 `tools/lx-source-bridge/search.js::CHARTS`。
_GENRE_BOARDS = {
    "流行": ("kw", "187", "流行趋势榜"),
    "华语": ("kw", "104", "华语榜"),
    "粤语": ("kw", "182", "粤语榜"),
    "欧美": ("kw", "22", "欧美榜"),
    "韩语": ("kw", "184", "韩语榜"),
    "日语": ("kw", "183", "日语榜"),
    "摇滚": ("kg", "59896", "摇滚榜"),
    "民谣": ("kg", "51341", "民谣榜"),
    "电子": ("kg", "33160", "电音榜"),
    "说唱": ("kg", "44412", "说唱先锋榜"),
    "爵士": ("kg", "59897", "爵士榜"),
    "古典": ("kg", "59899", "古典榜"),
    "R&B": ("kg", "59895", "R&B榜"),
    "乡村": ("kg", "59898", "乡村音乐榜"),
    "国风": ("wy", "5059642708", "国风榜"),
    "ACG": ("wy", "71385702", "ACG榜"),
    "伤感": ("kg", "51340", "伤感榜"),
    "纯音乐": ("kg", "59900", "纯音乐榜"),
}

# ID3 里的曲风写法很杂（英文、大小写、括号），按关键词归一到上面的键。
_GENRE_HINTS = (
    (("华语", "国语", "中文", "mandopop", "c-pop"), "华语"),
    (("粤语", "港台", "cantopop"), "粤语"),
    (("国风", "古风", "chinese style"), "国风"),
    (("摇滚", "rock", "metal", "金属", "朋克", "punk"), "摇滚"),
    (("民谣", "folk", "singer-songwriter"), "民谣"),
    (("电子", "electronic", "edm", "house", "techno", "trance", "dance", "dj"), "电子"),
    (("说唱", "嘻哈", "hip-hop", "hip hop", "rap", "trap"), "说唱"),
    (("爵士", "jazz", "blues", "蓝调"), "爵士"),
    (("古典", "classical", "交响", "symphony", "opera"), "古典"),
    (("r&b", "rnb", "r and b", "soul", "灵魂"), "R&B"),
    (("乡村", "country"), "乡村"),
    (("acg", "动漫", "二次元", "anime", "vocaloid"), "ACG"),
    (("伤感", "悲伤", "sad"), "伤感"),
    (("纯音乐", "instrumental", "轻音乐", "new age"), "纯音乐"),
    (("日语", "j-pop", "jpop", "japanese"), "日语"),
    (("韩语", "k-pop", "kpop", "korean"), "韩语"),
    (("欧美", "western", "pop rock"), "欧美"),
    (("流行", "pop", "idol"), "流行"),
)

# 画像为空时的兜底榜（保证「猜你喜欢」永远不是空块）
_FALLBACK_BOARDS = (
    ("kg", "6666", "飙升榜"),
    ("wy", "3778678", "热歌榜"),
    ("tx", "26", "热歌榜"),
)

# 「随便听听」分类（2026-11-16 用户）：场景 + 曲风混合，按口味权重排序。
# `genres` 只用于算权重（命中画像里的曲风就往前排）；`boards` 是实际取歌的公开榜。
CATEGORIES = (
    {"key": "classic", "name": "经典", "desc": "老歌与怀旧金曲",
     "genres": ("华语", "粤语", "流行"), "base": 0.5,
     "boards": (("kw", "26"), ("kg", "49223"), ("kg", "49225"))},
    {"key": "sport", "name": "运动", "desc": "节奏快，提神",
     "genres": ("电子", "说唱", "流行"), "base": 0.4,
     "boards": (("kw", "158"), ("kg", "52144"), ("tx", "60"))},
    {"key": "dj", "name": "DJ", "desc": "欧美电音与舞曲",
     "genres": ("电子",), "base": 0.3,
     "boards": (("kg", "33160"), ("kw", "242"), ("tx", "57"), ("wy", "1978921795"))},
    {"key": "dj_cn", "name": "国语DJ", "desc": "中文 DJ 与车载嗨曲",
     "genres": ("华语", "电子", "说唱"), "base": 0.3,
     "boards": (("wy", "6886768100"), ("kw", "176"), ("kg", "24971"), ("tx", "63"))},
    {"key": "guofeng", "name": "国风", "desc": "古风与国风热歌",
     "genres": ("国风", "华语"), "base": 0.4,
     "boards": (("wy", "5059642708"), ("tx", "65"), ("kg", "33161"), ("kw", "278"))},
    {"key": "work", "name": "工作", "desc": "纯音乐，不打断思路",
     "genres": ("纯音乐", "古典"), "base": 0.2,
     "boards": (("kg", "59900"), ("kw", "283"), ("wy", "71384707"))},
    {"key": "study", "name": "学习", "desc": "器乐与轻音乐",
     "genres": ("纯音乐", "古典"), "base": 0.2,
     "boards": (("kg", "59900"), ("wy", "71384707"), ("kg", "59899"))},
    {"key": "sleep", "name": "睡前", "desc": "安静、低刺激",
     "genres": ("纯音乐", "民谣"), "base": 0.1,
     "boards": (("kw", "283"), ("kg", "59900"), ("wy", "5059661515"))},
    {"key": "commute", "name": "通勤", "desc": "热门流行，一路有歌",
     "genres": ("流行", "华语"), "base": 0.1,
     "boards": (("kg", "6666"), ("wy", "3778678"), ("kw", "16"))},
    {"key": "pop", "name": "流行", "desc": "当下流行热歌",
     "genres": ("流行",), "boards": (("kg", "59703"), ("kw", "187"), ("tx", "4"))},
    {"key": "rock", "name": "摇滚", "desc": "吉他、鼓点与现场感",
     "genres": ("摇滚",), "boards": (("kg", "59896"), ("wy", "5059633707"))},
    {"key": "folk", "name": "民谣", "desc": "木吉他与故事",
     "genres": ("民谣",), "boards": (("kg", "51341"), ("wy", "5059661515"))},
    {"key": "rap", "name": "说唱", "desc": "嘻哈与节奏",
     "genres": ("说唱",), "boards": (("kg", "44412"), ("wy", "991319590"), ("tx", "58"))},
    {"key": "jazz", "name": "爵士", "desc": "慵懒与即兴",
     "genres": ("爵士",), "boards": (("kg", "59897"),)},
    {"key": "classical", "name": "古典", "desc": "交响与器乐",
     "genres": ("古典",), "boards": (("kg", "59899"), ("wy", "71384707"))},
    {"key": "rnb", "name": "R&B", "desc": "律动与灵魂",
     "genres": ("R&B",), "boards": (("kg", "59895"),)},
    {"key": "acg", "name": "ACG", "desc": "动漫与二次元",
     "genres": ("ACG",), "boards": (("wy", "71385702"), ("tx", "72"), ("kw", "290"))},
    {"key": "cantopop", "name": "粤语", "desc": "港乐与粤语金曲",
     "genres": ("粤语",), "boards": (("kw", "182"), ("kg", "33165"))},
    {"key": "western", "name": "欧美", "desc": "欧美热歌",
     "genres": ("欧美",), "boards": (("kw", "22"), ("kg", "31310"), ("wy", "2809513713"))},
    {"key": "jpop", "name": "日语", "desc": "日系流行",
     "genres": ("日语",), "boards": (("kw", "183"), ("kg", "31312"), ("wy", "5059644681"))},
    {"key": "kpop", "name": "韩语", "desc": "K-Pop",
     "genres": ("韩语",), "boards": (("kw", "184"), ("kg", "31311"), ("wy", "745956260"))},
    {"key": "sad", "name": "伤感", "desc": "慢歌与情绪",
     "genres": ("伤感",), "boards": (("kg", "51340"),)},
)

_lock = threading.RLock()
_cache = None                       # 内存缓存（进程内）
_affinity = None                    # 分类亲和分缓存（进程内）
_category_last = {}                 # 分类键 → 上一次播放清单的歌曲键集合
_category_last_names = {}           # 分类键 → 上一次播放清单的「歌名|歌手」集合（跨平台去重）
_genre_path_cache = {}              # 本地路径 → 归一后的曲风（空串 = 没标签）


def _norm(text) -> str:
    """归一化：小写、去空白/标点，用来比较歌手名与歌名。"""
    s = str(text or "").lower()
    return re.sub(r"[\s\-_/、,，.·&()（）'\"“”]+", "", s)


def _song_key(song):
    s = song or {}
    local = str(s.get("__local__") or s.get("local") or "")
    if local:
        return "local:" + os.path.normcase(os.path.abspath(local))
    plat = str(s.get("platform") or "")
    sid = str(s.get("id") or "")
    return f"{plat}:{sid}" if (plat and sid) else ""


def _name_key(song):
    s = song or {}
    return _norm(s.get("name")) + "|" + _norm(s.get("artist"))


def _artist_key(song) -> str:
    """歌手归一键（同一歌手的歌在配额里合并计数）。"""
    return _norm((song or {}).get("artist"))


def _listened_sets():
    """播放历史里的「platform:id」与「歌名|歌手」集合（用于"少量回放"配额）。"""
    keys, names = set(), set()
    try:
        for it in _history.all_items():
            k = _song_key(it)
            if k:
                keys.add(k)
            nk = _name_key(it)
            if nk != "|":
                names.add(nk)
    except Exception:  # noqa: BLE001
        pass
    return keys, names


def _is_listened(song, keys, names) -> bool:
    k = _song_key(song)
    if k and k in keys:
        return True
    nk = _name_key(song)
    return nk != "|" and nk in names


def _history_signature() -> str:
    """最近 20 首的指纹：历史到 100 首上限后条数不再变，靠它感知口味变化。"""
    try:
        keys = [_song_key(i) for i in _history.all_items()[:_SIG_TOP]]
    except Exception:  # noqa: BLE001
        keys = []
    keys = [k for k in keys if k]
    if not keys:
        return ""
    return hashlib.md5("|".join(keys).encode("utf-8")).hexdigest()


def _new_plays_since(ts) -> int:
    """从某个时间点之后又听了几首（历史最新在前，条目自带 `ts`）。"""
    try:
        items = _history.all_items()
    except Exception:  # noqa: BLE001
        return 0
    try:
        limit = float(ts or 0)
    except Exception:  # noqa: BLE001
        limit = 0.0
    n = 0
    for it in items:
        try:
            t = float(it.get("ts") or 0)
        except Exception:  # noqa: BLE001
            t = 0.0
        if not t or t <= limit:
            break
        n += 1
    return n


def _cache_path() -> str:
    return os.path.join(config.AV_PERSIST_DIR, _CACHE_FILE)


# ---------------------------------------------------------------- 曲风
def genre_of_text(text) -> str:
    """任意曲风文本（ID3/中文/英文）→ `_GENRE_BOARDS` 的键；认不出返回空串。"""
    t = str(text or "").strip().lower()
    if not t:
        return ""
    for words, canon in _GENRE_HINTS:
        if any(w in t for w in words):
            return canon
    return ""


_genre_warm_pending = set()
_genre_warm_lock = threading.Lock()


def _warm_local_genres(paths) -> None:
    """后台预热本地曲风标签（AUD-151）。

    画像在 UI 线程被调用（`category_list()` 等），而读 ID3 是同步文件 I/O，
    曲库在机械盘/网络盘时一次能卡几十毫秒到几百毫秒。这里把未命中的路径
    丢给一个守护线程慢慢读，读完写进 `_genre_path_cache`，下次画像直接命中。
    同一路径只排一次（`_genre_warm_pending`），避免反复点分类时线程堆积。
    """
    with _genre_warm_lock:
        todo = [p for p in paths
                if p and p not in _genre_path_cache and p not in _genre_warm_pending]
        if not todo:
            return
        _genre_warm_pending.update(todo)

    def work():
        try:
            for p in todo:
                read_local_genre(p)          # 阻塞读，写入缓存
        finally:
            with _genre_warm_lock:
                _genre_warm_pending.difference_update(todo)

    threading.Thread(target=work, daemon=True).start()


def read_local_genre(path, block=True) -> str:
    """读本地音频的曲风标签（读不到就空串，绝不抛）。结果按路径缓存。

    `block=False`（AUD-151）：缓存未命中时不读盘，只排后台预热并返回空串 ——
    UI 线程用它，绝不阻塞。
    """
    p = str(path or "")
    if not p:
        return ""
    if p in _genre_path_cache:
        return _genre_path_cache[p]
    if not block:
        _warm_local_genres([p])
        return ""
    got = ""
    try:
        from mutagen import File as _MutagenFile      # 延迟导入：没装也不影响推荐
        f = _MutagenFile(p, easy=True)
        if f is not None:
            tags = getattr(f, "tags", None) or {}
            raw = tags.get("genre") or tags.get("GENRE") or []
            if isinstance(raw, str):
                raw = [raw]
            for one in raw:
                got = genre_of_text(one)
                if got:
                    break
    except Exception:  # noqa: BLE001
        got = ""
    _genre_path_cache[p] = got
    return got


# ---------------------------------------------------------------- 画像
def _split_artists(text):
    """`A/B、C&G` → ["A", "B", "C", "G"]；过滤"未知歌手"这类占位。"""
    out = []
    for one in re.split(r"[/、,，&;；]", str(text or "")):
        name = one.strip()
        if not name:
            continue
        if name.lower() in ("unknown", "未知", "未知歌手", "various artists", "群星"):
            continue
        out.append(name)
    return out


def profile(block_local=True) -> dict:
    """播放画像：`{count, artists: [(名字, 权重)], genres: [(曲风, 权重)], local_genres}`。

    权重按"最近听过"折减：最近 15 首 ×3、接着 25 首 ×2、120 首内 ×1、更早的 ×0.5；
    历史里标记 `liked`（听满 90 秒）再 +1.5。同一歌手/曲风累加，收藏只补 1 分。
    `count` 仍是**全部历史条数**（历史可留 1000 首），但画像只吃最近 300 首 ——
    否则几年前偶尔听过一次的歌会把现在的口味冲淡。

    `block_local=False`（AUD-151）：本地曲风只取已缓存的，未命中的排后台预热，
    UI 线程调用时不读盘。
    """
    items = []
    try:
        items = _history.all_items()
    except Exception:  # noqa: BLE001
        items = []
    total = len(items)
    artists, genres, local_genres = {}, {}, {}
    local_reads = 0
    for idx, it in enumerate(items[:_PROFILE_MAX]):
        w = 3 if idx < 15 else (2 if idx < 40 else (1 if idx < 120 else 0.5))
        # 2026-11-17（用户）：听满 90 秒的才算"喜欢"—— 画像里额外加权
        if it.get("liked"):
            w += 1.5
        for name in _split_artists(it.get("artist")):
            artists[name] = artists.get(name, 0) + w
        path = str(it.get("local") or it.get("__local__") or "")
        if path and local_reads < _LOCAL_GENRE_MAX:
            local_reads += 1
            g = read_local_genre(path, block=block_local)
            if g:
                local_genres[g] = local_genres.get(g, 0) + 1
                genres[g] = genres.get(g, 0) + w
    try:
        for it in _fav.all_items()[:40]:
            for name in _split_artists(it.get("artist")):
                artists[name] = artists.get(name, 0) + 1
    except Exception:  # noqa: BLE001
        pass
    top_a = sorted(artists.items(), key=lambda kv: (-kv[1], kv[0]))[:_MAX_ARTISTS]
    top_g = sorted(genres.items(), key=lambda kv: (-kv[1], kv[0]))[:_MAX_GENRES]
    return {"count": total, "artists": top_a, "genres": top_g,
            "local_genres": local_genres}


# ---------------------------------------------------------------- 候选
def _fill_platform(songs, platform):
    out = []
    for s in songs or []:
        if not isinstance(s, dict) or not s.get("id"):
            continue
        one = dict(s)
        one.setdefault("platform", platform)
        out.append(one)
    return out


def _search_artist(name, platform, page=1):
    """按歌手名搜歌，只留"歌手字段确实包含这个名字"的歌。"""
    try:
        songs = _lx.search(platform, name, limit=30, page=page)
    except Exception:  # noqa: BLE001
        return []
    want = _norm(name)
    out = []
    for s in _fill_platform(songs, platform):
        if want and want in _norm(s.get("artist")):
            out.append(s)
    return out


def _artist_songs_via_wy(name):
    """搜索失败时的兜底：网易歌手页 → 该歌手的热门歌。"""
    try:
        got = _lx.artist_search(name, limit=5, platform="wy") or {}
        for a in got.get("list") or []:
            if _norm(a.get("name")) == _norm(name) and a.get("id"):
                data = _lx.artist_songs("wy", str(a["id"]), page=1, limit=30) or {}
                songs = data.get("songs") or []
                return _fill_platform(songs, "wy")
    except Exception:  # noqa: BLE001
        pass
    return []


def _artist_channels(artists, round_=0):
    """歌手通道：并发搜索，返回 `{歌手: [歌...]}`。

    `round_`（「换一批」）让平台与页码轮换 —— 同一批歌手也能翻出没出现过的歌，
    否则每次重算都是搜索结果的第一页，看起来像"换了个顺序"。
    """
    out = {}
    jobs = []
    page = 1 + (int(round_) % 3)
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(artists) or 1))) as ex:
        for i, (name, _w) in enumerate(artists):
            plat = _ARTIST_PLATFORMS[(i + int(round_)) % len(_ARTIST_PLATFORMS)]
            jobs.append((name, ex.submit(_search_artist, name, plat, page)))
        for name, fut in jobs:
            try:
                songs = fut.result() or []
            except Exception:  # noqa: BLE001
                songs = []
            if len(songs) < 3:
                songs = songs + _artist_songs_via_wy(name)
            if songs:
                out[name] = songs
    return out


def _genre_channel(genres, round_=0):
    """曲风通道：每个曲风取一张公开曲风榜，按日期 + 轮次做稳定轮换。"""
    out = {}
    if not genres:
        return out
    page = 1 + (int(round_) % 3)
    with ThreadPoolExecutor(max_workers=len(genres)) as ex:
        futs = {}
        for g, _w in genres:
            plat, board, _name = _GENRE_BOARDS[g]
            futs[g] = ex.submit(_lx.chart, plat, board, 30, page)
        for g, fut in futs.items():
            try:
                songs = _fill_platform(fut.result() or [], _GENRE_BOARDS[g][0])
            except Exception:  # noqa: BLE001
                songs = []
            if songs:
                out[g] = songs
    return out


def _fallback_channel(round_=0):
    out = []
    page = 1 + (int(round_) % 3)
    for plat, board, _name in _FALLBACK_BOARDS:
        try:
            out.extend(_fill_platform(_lx.chart(plat, board, 20, page) or [], plat))
        except Exception:  # noqa: BLE001
            continue
    return out


def _excluded():
    """已**收藏**的歌：键集合 + 歌名|歌手集合。

    2026-11-30（用户）：播放历史不再绝对排除 —— 已听过的歌交给 `_mix`
    按 `_LISTENED_RATIO`（约 10%）配额放行，避免推荐池"听过的全不给"。
    """
    keys, names = set(), set()
    try:
        for it in _fav.all_items():
            k = _song_key(it)
            if k:
                keys.add(k)
            nk = _name_key(it)
            if nk != "|":
                names.add(nk)
    except Exception:  # noqa: BLE001
        pass
    return keys, names


def _pick(songs, seen_keys, seen_names, excluded_keys, excluded_names, limit):
    out = []
    for s in songs or []:
        k = _song_key(s)
        nk = _name_key(s)
        if not k or k in seen_keys or k in excluded_keys or nk in seen_names \
                or nk in excluded_names:
            continue
        seen_keys.add(k)
        seen_names.add(nk)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _quota_pick(songs, limit, artist_cap, listened_cap,
                listened_keys=None, listened_names=None):
    """按「同一歌手 ≤ artist_cap、已听过 ≤ listened_cap」取歌。

    候选不够多样（配额挡住后凑不满）时，用被挡下的歌按原顺序补齐 ——
    用户口径是"3 首左右"，不为了配额把列表变短。
    """
    lk = listened_keys or set()
    ln = listened_names or set()
    out, overflow = [], []
    a_cnt, l_cnt = {}, 0
    for s in songs or []:
        if len(out) >= limit:
            break
        ak = _artist_key(s)
        is_l = _is_listened(s, lk, ln)
        if (ak and a_cnt.get(ak, 0) >= artist_cap) \
                or (is_l and l_cnt >= listened_cap):
            overflow.append(s)
            continue
        if ak:
            a_cnt[ak] = a_cnt.get(ak, 0) + 1
        if is_l:
            l_cnt += 1
        out.append(s)
    if len(out) < limit:
        out.extend(overflow[:limit - len(out)])
    return out


def _mix(artist_map, genre_map, fallback, limit, seed,
         extra_keys=None, extra_names=None):
    """2 首歌手歌 + 1 首曲风歌交替；不足时用兜底榜补齐，最后整体轻洗牌。

    `extra_keys / extra_names`：已经在推荐池里的歌，「换一批」时不能再出现。
    2026-11-30（用户）：同一歌手 ≤ 结果数的 10%（池 120 → 12、列表 30 → 3）、
    已听过的 ≤ 10% —— 听过的歌不再绝对排除，但也不能多到刷屏。
    """
    excluded_k, excluded_n = _excluded()
    excluded_k |= {str(k) for k in (extra_keys or ()) if k}
    excluded_n |= {str(n) for n in (extra_names or ()) if n}
    listened_k, listened_n = _listened_sets()
    artist_cap = max(1, int(round(limit * _ARTIST_RATIO)))
    listened_cap = max(1, int(round(limit * _LISTENED_RATIO)))
    artist_seen = {}
    listened_seen = 0
    seen_k, seen_n = set(), set()
    artist_pool = []
    for name, songs in artist_map.items():
        picked = _pick(songs, seen_k, seen_n, excluded_k, excluded_n, _PER_ARTIST)
        artist_pool.append(picked)
    genre_pool = []
    for g, songs in genre_map.items():
        genre_pool.append(_pick(songs, seen_k, seen_n, excluded_k, excluded_n, _PER_GENRE))
    out = []

    def add(song) -> bool:
        """按歌手/已听配额收歌；超配额返回 False（把名额留给别的歌）。"""
        nonlocal listened_seen
        ak = _artist_key(song)
        if ak and artist_seen.get(ak, 0) >= artist_cap:
            return False
        is_listened = _is_listened(song, listened_k, listened_n)
        if is_listened and listened_seen >= listened_cap:
            return False
        if ak:
            artist_seen[ak] = artist_seen.get(ak, 0) + 1
        if is_listened:
            listened_seen += 1
        out.append(song)
        return True

    ai = 0
    while len(out) < limit:
        progressed = False
        # 每位歌手每轮取 2 首（2:1 与曲风交替），下标按 ai*2 前进
        for k in range(2):
            for pool in artist_pool:
                idx = ai * 2 + k
                if idx < len(pool) and len(out) < limit:
                    if add(pool[idx]):
                        progressed = True
        ai += 1
        for pool in genre_pool:
            if len(out) >= limit:
                break
            idx = max(0, ai - 1)
            if idx < len(pool):
                if add(pool[idx]):
                    progressed = True
        if not progressed:
            break
    if len(out) < limit and fallback:
        for s in _pick(fallback, seen_k, seen_n, excluded_k, excluded_n,
                       max(limit, 1)):
            if len(out) >= limit:
                break
            add(s)
    rnd = random.Random(seed)
    rnd.shuffle(out)
    return out[:limit]


def _cap_pool(items):
    """推荐池最终配额收敛（保留较新的歌）。

    同一歌手最多 `_MAX_POOL × 10%`（120 首 → 12）、已听过最多 10%。
    「换一批」多轮追加后仍不超这个口径；超出时丢更旧的条目。
    """
    cap_artist = max(1, int(round(_MAX_POOL * _ARTIST_RATIO)))
    cap_listened = max(1, int(round(_MAX_POOL * _LISTENED_RATIO)))
    listened_k, listened_n = _listened_sets()
    kept = []
    a_cnt, l_cnt = {}, 0
    for s in reversed(items or []):
        ak = _artist_key(s)
        if ak and a_cnt.get(ak, 0) >= cap_artist:
            continue
        is_listened = _is_listened(s, listened_k, listened_n)
        if is_listened and l_cnt >= cap_listened:
            continue
        if ak:
            a_cnt[ak] = a_cnt.get(ak, 0) + 1
        if is_listened:
            l_cnt += 1
        kept.append(s)
    kept.reverse()
    return kept


# ---------------------------------------------------------------- 封面 / 缓存
def _fill_covers(songs):
    """补封面：只对缺封面的条目问桥的 `/pic`（平台原生、零落盘）。"""
    need = [s for s in songs
            if not s.get("cover") and s.get("platform") and s.get("id")]
    if not need:
        return songs

    def one(s):
        try:
            r = _lx.fetch_pic(s.get("platform"), str(s.get("id")),
                              name=s.get("name"),
                              album_id=((s.get("extra") or {}).get("album_id") or None))
            url = str((r or {}).get("url") or "")
            if url:
                s["cover"] = url
        except Exception:  # noqa: BLE001
            pass

    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(one, need))
    except Exception:  # noqa: BLE001
        pass
    return songs


def _load_disk_cache():
    try:
        with open(_cache_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict) and isinstance(got.get("items"), list):
            return got
    except Exception:  # noqa: BLE001
        pass
    return None


def _save_disk_cache(data):
    try:
        p = _cache_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


def _cache_fresh(got, count, sig="") -> bool:
    """缓存是否还能用：看**最近 20 首指纹**（没有指纹的老缓存才退回条数差）。

    **不按时间过期**：用户听的东西没变，就没有理由重算。
    """
    try:
        # 口径升级（歌手/已听配额）后，旧缓存立即作废重算，不等历史变化
        if int(got.get("version") or 0) != _CACHE_VERSION:
            return False
        old_sig = str(got.get("history_sig") or "")
        if sig and old_sig:
            return old_sig == sig
        return abs(int(got.get("history_count") or 0) - int(count)) < _REBUILD_DELTA
    except Exception:  # noqa: BLE001
        return False


def build(limit=40, force=False) -> dict:
    """生成推荐池。返回 `{items, profile, updated_at, history_count, reason}`。

    任何一步失败都只丢对应通道；返回空 items 由界面提示"多听几首"。
    """
    global _cache
    prof = profile()
    sig = _history_signature()
    with _lock:
        if not force:
            if _cache is None:
                _cache = _load_disk_cache()
            if _cache is not None and _cache_fresh(_cache, prof["count"], sig):
                cached_items = list(_cache.get("items") or [])
                if cached_items:
                    prof = dict(_cache.get("profile") or prof)
                    return {"items": cached_items[:_limit_safe(limit)],
                            "profile": prof,
                            "updated_at": _cache.get("updated_at") or 0,
                            "history_count": _cache.get("history_count") or 0,
                            "reason": _cache.get("reason") or ""}
    artist_map = _artist_channels(prof["artists"]) if prof["artists"] else {}
    genre_map = _genre_channel(prof["genres"]) if prof["genres"] else {}
    # 兜底榜要**无条件**准备：新用户（无历史/无收藏）画像就是空的，正是它该出场的时候（AUD-150）
    fallback = _fallback_channel()
    seed = datetime.date.today().toordinal()
    items = _mix(artist_map, genre_map, fallback, max(20, int(limit)), seed)
    items = _fill_covers(items)
    reason = "artist+genre" if (artist_map and genre_map) else (
        "artist" if artist_map else ("genre" if genre_map else "fallback"))
    data = {"items": items, "profile": prof, "updated_at": time.time(),
            "history_count": prof["count"], "history_sig": sig,
            "reason": reason, "round": 0, "version": _CACHE_VERSION}
    with _lock:
        _cache = data
    _save_disk_cache(data)
    return dict(data, items=list(items))


def more(limit=36) -> dict:
    """「换一批」把当前池子看完了：再找一批**没出现过**的新歌并追加进池子。

    返回 `{items: 新池子, start: 新歌在池子里的起点, added: 新歌数}`。
    用 `round` 轮换歌手搜索的平台/页码与曲风榜页码；池子上限 `_MAX_POOL`，
    超出时丢最旧的（和播放历史同一口径）。
    """
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load_disk_cache()
        base = dict(_cache or {})
    existing = list(base.get("items") or [])
    if not existing:
        data = build(limit=limit, force=True)
        return {"items": data["items"], "start": 0, "added": len(data["items"]),
                "round": 0}
    prof = profile()
    if not prof.get("artists") and not prof.get("genres"):
        prof = base.get("profile") or prof
    sig = _history_signature()
    rnd = int(base.get("round") or 0) + 1
    extra_k = {_song_key(s) for s in existing if _song_key(s)}
    extra_n = {_name_key(s) for s in existing if _name_key(s) != "|"}
    artist_map = _artist_channels(prof.get("artists") or [], rnd) \
        if prof.get("artists") else {}
    genre_map = _genre_channel(prof.get("genres") or [], rnd) \
        if prof.get("genres") else {}
    fallback = _fallback_channel(rnd)   # 画像为空时也要能继续「换一批」（AUD-150）
    fresh = _mix(artist_map, genre_map, fallback, max(12, int(limit)), rnd,
                 extra_keys=extra_k, extra_names=extra_n)
    fresh = _fill_covers(fresh)
    merged = (existing + fresh)
    if len(merged) > _MAX_POOL:
        merged = merged[-_MAX_POOL:]
    # 多轮追加后仍守「同一歌手 / 已听 ≤10%」：超出的丢更旧的条目
    merged = _cap_pool(merged)
    fresh_ids = {id(s) for s in fresh}
    fresh_kept = sum(1 for s in merged if id(s) in fresh_ids)
    start = len(merged) - fresh_kept
    data = {"items": merged, "profile": prof, "updated_at": time.time(),
            "history_count": int(prof.get("count") or base.get("history_count") or 0),
            "history_sig": sig, "reason": base.get("reason") or "", "round": rnd,
            "version": _CACHE_VERSION}
    with _lock:
        _cache = data
    _save_disk_cache(data)
    return {"items": merged, "start": max(0, start), "added": fresh_kept,
            "round": rnd}


def _limit_safe(n):
    try:
        return max(0, int(n))
    except Exception:  # noqa: BLE001
        return 40


def cached(limit=40, force=False) -> list:
    """界面用：只要歌单。"""
    try:
        return list(build(limit=limit, force=force).get("items") or [])
    except Exception:  # noqa: BLE001
        return []


def radio(limit=30, force=False) -> list:
    """「随便听听」：从推荐池里换一个顺序取前 N 首。

    2026-11-30（用户）：旧版磁盘缓存里可能已经存了跨平台重复条目
    （同一首歌在不同平台 `id` 不同），这里按「歌名|歌手」再兜底去重一次。
    """
    n = max(1, int(limit))
    pool = cached(limit=60, force=force)
    if len(pool) > n:
        rnd = random.Random(time.time())
        rnd.shuffle(pool)
    # 先按「歌名|歌手」兜底去重（兼容旧版缓存里的跨平台重复条目）
    deduped, names = [], set()
    for s in pool:
        nk = _name_key(s)
        if nk != "|":
            if nk in names:
                continue
            names.add(nk)
        deduped.append(s)
    # 2026-11-30（用户）：同一歌手约 3 首、已听过约 10%（30 首里 3 首）
    listened_k, listened_n = _listened_sets()
    return _quota_pick(deduped, n,
                       max(1, int(round(n * _ARTIST_RATIO))),
                       max(1, int(round(n * _LISTENED_RATIO))),
                       listened_k, listened_n)


def reset_cache():
    """测试用：清掉内存缓存（磁盘缓存由调用方自己删）。"""
    global _cache, _affinity
    with _lock:
        _cache = None
        _affinity = None
        _category_last.clear()
        _category_last_names.clear()
    _genre_path_cache.clear()


# ---------------------------------------------------------------- 随便听听分类
def _affinity_path() -> str:
    return os.path.join(config.AV_PERSIST_DIR, _AFFINITY_FILE)


def _load_affinity():
    try:
        with open(_affinity_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict):
            return got
    except Exception:  # noqa: BLE001
        pass
    return {}


def _affinity_map() -> dict:
    """分类键 → 口味亲和分（没有扫描结果时为空）。"""
    global _affinity
    with _lock:
        if _affinity is None:
            _affinity = _load_affinity() or {}
        got = _affinity or {}
    out = {}
    for one in got.get("order") or []:
        if isinstance(one, dict) and one.get("key"):
            try:
                out[str(one["key"])] = float(one.get("score") or 0)
            except Exception:  # noqa: BLE001
                continue
    return out


def category_affinity_stale() -> bool:
    """分类亲和分是否需要重扫。

    永久缓存，只有这三种情况重扫：
      · 从没扫过 / 分类有增减；
      · 扫描后**又听了 ≥ 8 首**新歌（靠历史条目的时间戳判断，不按时间过期）。
    """
    with _lock:
        got = _affinity if _affinity is not None else _load_affinity()
    if not got or not (got.get("order") or []):
        return True
    saved = {str(x.get("key")) for x in got.get("order") or [] if isinstance(x, dict)}
    if {c["key"] for c in CATEGORIES} - saved:
        return True
    try:
        if _new_plays_since(got.get("updated_at")) >= _REBUILD_DELTA:
            return True
        return abs(int(got.get("history_count") or 0)
                   - int(_history.count())) >= _REBUILD_DELTA
    except Exception:  # noqa: BLE001
        return True


def refresh_category_affinity(force=False) -> list:
    """按播放历史给每个分类打**亲和分**，再按总分排序。

    打分方式（每个分类取第一张挂载榜，第 1 页 30 首）：
      · 画像里的歌手出现在该榜 → 加该歌手的口味权重；
      · 榜里出现历史里播过的歌 → 再加 5 分（强信号）。
    结果永久落盘，只有历史指纹变化或分类增删时才重扫。
    """
    global _affinity
    if not force and not category_affinity_stale():
        return category_list()
    prof = profile()
    sig = _history_signature()
    top = {}
    for name, weight in prof.get("artists") or []:
        n = _norm(name)
        if n:
            top[n] = float(weight)
    hist_keys = set()
    try:
        for it in _history.all_items():
            k = _song_key(it)
            if k:
                hist_keys.add(k)
    except Exception:  # noqa: BLE001
        pass

    def scan(cat):
        score = 0.0
        boards = cat.get("boards") or ()
        if not boards:
            return cat["key"], 0.0
        plat, board = boards[0]
        try:
            songs = _fill_platform(_lx.chart(plat, board, 30, 1) or [], plat)
        except Exception:  # noqa: BLE001
            songs = []
        for s in songs:
            ar = _norm(s.get("artist"))
            if ar:
                for name, weight in top.items():
                    if name in ar:
                        score += weight
            if _song_key(s) in hist_keys:
                score += 5.0
        return cat["key"], score

    order = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(scan, cat) for cat in CATEGORIES]
        for fut in futs:
            try:
                key, score = fut.result()
            except Exception:  # noqa: BLE001
                continue
            order.append({"key": key, "score": round(float(score), 3)})
    data = {"order": order, "updated_at": time.time(),
            "history_count": int(prof.get("count") or 0), "history_sig": sig}
    with _lock:
        _affinity = data
    try:
        p = _affinity_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass
    return category_list()


def category_list() -> list:
    """分类清单，按**口味权重**从高到低排好。

    权重 = 基础分 + 画像曲风权重 + 分类亲和分（历史里常听的歌手/歌曲出现在该
    分类榜单上的加分）；没有画像时按定义顺序展示，保证
    "经典 / 运动 / DJ / 国风 / 工作 / 学习" 这些默认分类在第一排。
    """
    prof = profile(block_local=False)       # AUD-151：UI 线程只读缓存，不阻塞读标签
    gw = dict(prof.get("genres") or [])
    aff = _affinity_map()
    out = []
    for cat in CATEGORIES:
        weight = float(cat.get("base") or 0)
        weight += sum(gw.get(g, 0) for g in cat.get("genres") or ())
        weight += float(aff.get(cat["key"]) or 0)
        out.append({"key": cat["key"], "name": cat["name"],
                    "desc": cat["desc"], "weight": weight})
    out.sort(key=lambda c: -c["weight"])          # 稳定排序：同权重保持定义顺序
    return out


def category_radio(key, limit=30) -> list:
    """某个分类的「随便听听」：随机翻榜 + 口味加权，返回至多 limit 首歌。

    做法：
      · 该分类挂的公开榜随机挑 3 张，页码随机（1~3），各取 60 首当候选；
      · 去掉最近刚播的 5 首（避免一点开就是上一首）；
      · 画像里的歌手优先排在前面，其余随机 —— 既"随机"又不跑偏口味。
    """
    cat = None
    for c in CATEGORIES:
        if c["key"] == key:
            cat = c
            break
    if cat is None:
        return []
    rnd = random.Random(time.time_ns())
    boards = list(cat.get("boards") or ())
    prev = set(_category_last.get(key) or ())
    prev_names = set(_category_last_names.get(key) or ())
    recent = set()
    recent_names = set()
    try:
        for it in _history.all_items()[:5]:
            k = _song_key(it)
            if k:
                recent.add(k)
            nk = _name_key(it)
            if nk != "|":
                recent_names.add(nk)
    except Exception:  # noqa: BLE001
        pass
    seen = set()
    seen_names = set()
    pool = []

    def _pull():
        """翻一轮榜：每张挂载榜随机一页，各取 60 首。"""
        order = list(boards)
        rnd.shuffle(order)
        jobs = [(plat, board, rnd.randint(1, 3)) for plat, board in order]
        out = []
        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as ex:
            futs = [(plat, ex.submit(_lx.chart, plat, board, 60, page))
                    for plat, board, page in jobs]
            for plat, fut in futs:
                try:
                    out.extend(_fill_platform(fut.result() or [], plat))
                except Exception:  # noqa: BLE001
                    continue
        return out

    def _absorb(raw, skip_prev=True):
        for s in raw:
            k = _song_key(s)
            nk = _name_key(s)
            if not k or k in seen or k in recent:
                continue
            # 2026-11-30（用户）：同一首歌在不同平台各有自己的 id，只看
            # `platform:id` 会重复推荐 —— 再按「歌名|歌手」去重一次。
            if nk != "|" and (nk in seen_names or nk in recent_names):
                continue
            if skip_prev and (k in prev or (nk != "|" and nk in prev_names)):
                continue
            seen.add(k)
            if nk != "|":
                seen_names.add(nk)
            pool.append(s)

    _absorb(_pull(), skip_prev=True)
    # 候选不够（分类榜单页数有限）→ 再翻一轮；仍不够才允许重复上一批兜底
    tries = 0
    while len(pool) < max(1, int(limit)) and tries < 2:
        tries += 1
        _absorb(_pull(), skip_prev=True)
    if len(pool) < max(1, int(limit)):
        _absorb(_pull(), skip_prev=False)
    # 口味加权：画像歌手先排，组内保持随机
    try:
        top = {_norm(n) for n, _w in (profile().get("artists") or [])}
    except Exception:  # noqa: BLE001
        top = set()
    rnd.shuffle(pool)
    if top:
        pool.sort(key=lambda s: 0 if any(
            t in _norm(s.get("artist")) for t in top if t) else 1)
    # 2026-11-30（用户）：一次列表 30 首里同一歌手约 3 首、已听过约 10%
    n = max(1, int(limit))
    listened_k, listened_n = _listened_sets()
    items = _quota_pick(pool, n,
                        max(1, int(round(n * _ARTIST_RATIO))),
                        max(1, int(round(n * _LISTENED_RATIO))),
                        listened_k, listened_n)
    if items:
        # 记住这一批：下次点同一分类时把这些歌全部排除，保证清单不一样
        # （键与「歌名|歌手」各记一份：后者挡住换平台混进来的同一首歌）
        _category_last[key] = {_song_key(s) for s in items if _song_key(s)}
        _category_last_names[key] = {_name_key(s) for s in items
                                     if _name_key(s) != "|"}
    return items

