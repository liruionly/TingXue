# -*- coding: utf-8 -*-
"""歌手缓存（§8.250）。

用户（2026-11-07）："『歌手』选项卡其实最终是按『歌手』搜索歌曲，目前的搜索其实也能
做到，现在只是专门给个分类选项卡，其实完全可以一次把歌手在线缓存到本地，每次打开软件
联网时更新一次就行……歌手的内容只会增加，现有内容是不会变的。"

于是本模块只做**只增不减**的本地索引：

  · `refresh()`   —— 按 A-Z 逐字母向桥接要一批歌手（网易 + 腾讯），合并进缓存；
  · `merge()`     —— 按「名字归一化」去重：已存在的条目**不删**，只补空头像、抬高歌曲数；
  · `artists()`   —— 给 UI 用的只读快照，已排好序（知名歌手置顶，其余按曲库数降序）；
  · `initial_of()`—— 拼音首字母：GB2312 一级汉字本身就是按拼音排序的，所以用**码位区间**
                     判断即可（零依赖，不引入 pypinyin）。

缓存文件落在 `config.AV_PERSIST_DIR/TingXue_Artists.json`（开发环境=项目根，
打包后=exe 目录），与 `TingXue_Config.json` 同级。

命令行（发版前预生成缓存，随包带走）：

    python core/artist_cache.py --refresh
"""
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

# 直接 `python core/artist_cache.py --refresh` 时，`sys.path[0]` 是 `core/`，
# 顶层名 `config` / `lx_bridge` 都找不到 → 先把项目根补上（幂等，重复导入无副作用）。
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

try:
    import config
except ImportError:  # pragma: no cover
    import core.config as config

try:
    import lx_bridge
except ImportError:  # pragma: no cover
    from core import lx_bridge

_FILENAME = "TingXue_Artists.json"
# AUD-153：空串 = 跟随 `config.AV_PERSIST_DIR`（运行时现算）；探针/工具可显式覆盖。
CACHE_FILE = ""


def _cache_file() -> str:
    return CACHE_FILE or os.path.join(config.AV_PERSIST_DIR, _FILENAME)


LETTERS = tuple(chr(c) for c in range(65, 91))          # A-Z
# 启动时刷新的最小间隔：用户口径是"每次打开软件更新一次"，这里再加 1 小时护栏，
# 避免开发期反复重启把四个平台刷成限流。
REFRESH_MIN_INTERVAL_S = 3600
# 每个字母每个平台取多少（网易单页上限 100；腾讯固定单页 80）
PER_LETTER_LIMIT = 80

# GB2312 一级汉字按拼音排列，区间即首字母（业内通用的那张表）。
_GBK_RANGES = (
    ("A", 0xB0A1, 0xB0C4), ("B", 0xB0C5, 0xB2C0), ("C", 0xB2C1, 0xB4ED),
    ("D", 0xB4EE, 0xB6E9), ("E", 0xB6EA, 0xB7A1), ("F", 0xB7A2, 0xB8C0),
    ("G", 0xB8C1, 0xB9FD), ("H", 0xB9FE, 0xBBF6), ("J", 0xBBF7, 0xBFA5),
    ("K", 0xBFA6, 0xC0AB), ("L", 0xC0AC, 0xC2E7), ("M", 0xC2E8, 0xC4C2),
    ("N", 0xC4C3, 0xC5B5), ("O", 0xC5B6, 0xC5BD), ("P", 0xC5BE, 0xC6D9),
    ("Q", 0xC6DA, 0xC8BA), ("R", 0xC8BB, 0xC8F5), ("S", 0xC8F6, 0xCBF9),
    ("T", 0xCBFA, 0xCDD9), ("W", 0xCDDA, 0xCEF3), ("X", 0xCEF4, 0xD184),
    ("Y", 0xD185, 0xD3B8), ("Z", 0xD3B9, 0xD7F9),
)

_lock = threading.RLock()
_data = []          # [{name, cover, platform, id, songCount, initial}]
_index = {}         # 归一化名字 → 下标
_updated = 0.0
_loaded = False


def initial_of(name):
    """歌手名 → 拼音首字母（A-Z），非一级汉字/数字/符号一律归 '#'。"""
    s = str(name or "").strip()
    if not s:
        return "#"
    ch = s[0]
    if "a" <= ch.lower() <= "z":
        return ch.upper()
    if ch.isdigit():
        return "#"
    try:
        raw = ch.encode("gbk")
    except Exception:  # noqa: BLE001
        return "#"
    if len(raw) != 2:
        return "#"
    code = (raw[0] << 8) | raw[1]
    for letter, lo, hi in _GBK_RANGES:
        if lo <= code <= hi:
            return letter
    return "#"


def _norm_key(name):
    """去重键：忽略大小写与空格（"G.E.M. 邓紫棋" 与 "G.E.M.邓紫棋" 视为同一人）。"""
    return "".join(str(name or "").lower().split())


# 知名歌手名单（按列表顺序**置顶**，其后才是其余歌手按曲库数降序）。
#
# 为什么需要：平台按字母给的歌手列表只带 `musicSize`（曲库收录歌曲数），它**不是热度** ——
# 搬运号 / DJ 混音 / 翻唱合集动辄几千首，会把陈奕迅（约 1800）、周杰伦（约 1000）压在后面
# （2026-11-08 用户："很多排在开头的都不认识"）。接口没有粉丝数/播放量字段，所以用一份
# 编辑维护的名单来兜底：认识的排前面，其余仍按曲库数。
#
# 匹配规则见 `_known_rank`：忽略大小写/空格，支持 "周杰伦 (Jay Chou)" 这类括号别名，
# 少数写法和 `_KNOWN_ALIASES` 里对齐。**只增不减**，名单顺序就是置顶顺序。
#
# 2026-11-08 第二轮：用户"知名歌手名单有没有范围再大点的，很多老歌手不在名单"——
# 张宇、张雨生、张含韵、李玉刚、林志炫、黎明等全部补进来，并成批补了经典港台/内地、
# 组合、日韩、欧美老牌歌手（共约 300 位）。
_KNOWN_ARTISTS = (
    # 华语（当红）
    "周杰伦", "林俊杰", "陈奕迅", "邓紫棋", "薛之谦", "李荣浩", "毛不易", "华晨宇",
    "张杰", "王力宏", "陶喆", "张学友", "刘德华", "王菲", "那英", "孙燕姿",
    "蔡依林", "梁静茹", "田馥甄", "张惠妹", "五月天", "苏打绿", "Beyond", "许嵩",
    "汪苏泷", "周深", "张碧晨", "杨丞琳", "林宥嘉", "任贤齐", "李宗盛", "罗大佑",
    "邓丽君", "张国荣", "梅艳芳", "陈慧娴", "李克勤", "谭咏麟", "古巨基", "容祖儿",
    "谢霆锋", "王杰", "齐秦", "赵雷", "李健", "朴树", "宋冬野", "陈粒",
    "房东的猫", "郭顶", "杨千嬅", "陈小春", "潘玮柏", "罗志祥", "萧敬腾", "张韶涵",
    "王心凌", "杨宗纬", "徐佳莹", "A-Lin", "梁博", "毛阿敏", "韩红", "孙楠",
    # ---- 华语男（经典 / 老歌手）----
    "张宇", "张雨生", "张信哲", "张震岳", "张敬轩", "张卫健", "周华健", "周传雄",
    "伍佰", "庾澄庆", "赵传", "游鸿明", "熊天平", "苏永康", "许志安", "郑中基",
    "郑伊健", "郑源", "欢子", "六哲", "后弦", "徐良", "庞龙", "刀郎",
    "汪峰", "许巍", "郑钧", "老狼", "水木年华", "羽泉", "小虎队", "F4",
    "黎明", "郭富城", "梁朝伟", "林子祥", "罗文", "许冠杰", "陈百强", "林志炫",
    "李玉刚", "费玉清", "费翔", "腾格尔", "刘欢", "韩磊", "满文军", "毛宁",
    "解晓东", "黄家驹", "蔡国庆", "沙宝亮", "杨坤",
    # ---- 华语女（经典 / 老歌手）----
    "刘若英", "莫文蔚", "郑秀文", "林忆莲", "辛晓琪", "许茹芸", "万芳", "张清芳",
    "孟庭苇", "高胜美", "卓依婷", "韩宝仪", "叶倩文", "徐小凤", "陈淑桦", "潘越云",
    "齐豫", "蔡琴", "凤飞飞", "黄莺莺", "李翊君", "许美静", "梁咏琪", "陈慧琳",
    "谢安琪", "卫兰", "薛凯琪", "李玟", "萧亚轩", "徐怀钰", "范晓萱", "温岚",
    "黄小琥", "彭佳慧", "彭羚", "杨钰莹", "田震", "孙悦", "陈明", "韦唯",
    "张含韵", "张靓颖", "李宇春", "周笔畅", "何洁", "尚雯婕", "谭维维", "郁可唯",
    "金莎", "黄龄", "郭静", "戴佩妮", "蔡健雅", "陈绮贞", "张悬", "魏如萱",
    "艾怡良",
    # ---- 组合 / 乐队 ----
    "S.H.E", "Twins", "动力火车", "信乐团", "飞儿乐团", "F.I.R.", "凤凰传奇",
    "筷子兄弟", "逃跑计划", "告五人", "黑豹乐队", "草蜢", "飞轮海", "达明一派",
    # 欧美（当红）
    "Taylor Swift", "Adele", "Ed Sheeran", "Bruno Mars", "Billie Eilish",
    "Coldplay", "Maroon 5", "Justin Bieber", "The Weeknd", "Ariana Grande",
    "Lady Gaga", "Rihanna", "Michael Jackson", "Eminem", "Beyoncé",
    "The Beatles", "Queen", "Linkin Park", "Avicii", "Alan Walker",
    # 日韩（当红）
    "米津玄師", "YOASOBI", "Ado", "LiSA", "宇多田ヒカル", "久石让",
    "IU", "BTS", "BLACKPINK", "TWICE", "NewJeans", "少女时代",
    # ---- 日韩（补充）----
    "中岛美雪", "玉置浩二", "山口百惠", "坂本龙一", "手嶌葵", "あいみょん",
    "ONE OK ROCK", "King Gnu", "Official髭男dism",
    "BIGBANG", "EXO", "Super Junior", "东方神起", "SHINee", "2NE1",
    "Red Velvet", "(G)I-DLE", "ITZY", "aespa", "LE SSERAFIM", "IVE",
    "SEVENTEEN", "Stray Kids", "PSY",
    # ---- 欧美（经典 / 老牌）----
    "Madonna", "Celine Dion", "Whitney Houston", "Mariah Carey", "Britney Spears",
    "Christina Aguilera", "Shakira", "Katy Perry", "P!nk", "Sam Smith",
    "Shawn Mendes", "Dua Lipa", "Harry Styles", "Olivia Rodrigo", "Post Malone",
    "Drake", "Kanye West", "Jay-Z", "Elvis Presley", "Bob Dylan",
    "David Bowie", "Sting", "Elton John", "John Lennon", "Eagles",
    "Bon Jovi", "Guns N' Roses", "Nirvana", "Metallica", "Green Day",
    "Radiohead", "Oasis", "U2", "Pink Floyd", "Led Zeppelin",
    "AC/DC", "Red Hot Chili Peppers", "Imagine Dragons", "OneRepublic",
    "One Direction", "Backstreet Boys", "Westlife", "Justin Timberlake", "Usher",
    "Nicki Minaj", "Sia", "Lana Del Rey", "Selena Gomez", "Miley Cyrus",
    "Camila Cabello", "Charlie Puth", "Zedd", "Martin Garrix", "Marshmello",
    "The Chainsmokers", "Calvin Harris", "Kygo", "David Guetta",
)
_KNOWN_RANK = {_norm_key(n): i for i, n in enumerate(_KNOWN_ARTISTS)}

# 缓存里出现、但和名单写法不同的名字（键、值都经过 `_norm_key`）。
# 不做"包含匹配"：那样 "长胖变成宋冬野"、"Above & Beyond" 会被误当成宋冬野 / Beyond。
_KNOWN_ALIASES = {
    "g.e.m.邓紫棋": "邓紫棋",
    "五月天阿信": "五月天",
    "久石譲": "久石让",
    "f.i.r.飞儿乐团": "飞儿乐团",
}


def _known_rank(name):
    """歌手名在置顶名单里的名次；不在名单返回 `len(_KNOWN_ARTISTS)`（排在最后面）。"""
    key = _norm_key(name)
    if not key:
        return len(_KNOWN_ARTISTS)
    r = _KNOWN_RANK.get(key)
    if r is not None:
        return r
    # "周杰伦 (Jay Chou)" / "Adele (阿黛尔)" 这类带括号别名的写法
    base = _norm_key(str(name).split("(")[0])
    r = _KNOWN_RANK.get(base)
    if r is not None:
        return r
    canon = _KNOWN_ALIASES.get(key) or _KNOWN_ALIASES.get(base)
    if canon:
        return _KNOWN_RANK.get(_norm_key(canon), len(_KNOWN_ARTISTS))
    return len(_KNOWN_ARTISTS)


def _clean(item):
    """把桥接/缓存里的一条记录收拾成统一结构；名字为空返回 None。"""
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    try:
        song_count = int(item.get("songCount") or 0)
    except (TypeError, ValueError):
        song_count = 0
    return {
        "name": name,
        "cover": str(item.get("cover") or ""),
        "platform": str(item.get("platform") or ""),
        "id": str(item.get("id") or ""),
        "songCount": max(0, song_count),
        "initial": initial_of(name),
    }


def load():
    """读盘（只读一次）。文件缺失/损坏都当空缓存，不抛异常。"""
    global _data, _index, _updated, _loaded
    with _lock:
        if _loaded:
            return _data
        _data, _index, _updated = [], {}, 0.0
        try:
            with open(_cache_file(), "r", encoding="utf-8") as f:
                raw = json.load(f)
            _updated = float(raw.get("updated") or 0)
            for it in raw.get("artists") or []:
                row = _clean(it)
                if row is None:
                    continue
                key = _norm_key(row["name"])
                if key in _index:
                    continue
                _index[key] = len(_data)
                _data.append(row)
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001
            _data, _index, _updated = [], {}, 0.0
        _loaded = True
        _sort()
        return _data


def _sort():
    """知名歌手置顶，其余按**曲库数**降序（`songCount` 是各平台给的曲库规模）。

    用户（2026-11-08）："很多排在开头的都不认识" —— 平台没有真热度字段，`musicSize`
    只是收录歌曲数，搬运号/合集动辄几千首。所以先按 `_KNOWN_ARTISTS` 的名单顺序置顶，
    名单外的再按曲库数降序；同数量再按首字母、名字兜底，保证顺序稳定。

    因为全局已排好，按首字母过滤出来的子集天然继承这个顺序（置顶歌手在前，其余按曲库数），
    UI 不需要二次排序。
    """
    _data.sort(key=lambda r: (_known_rank(r["name"]),
                              -int(r.get("songCount") or 0),
                              r["initial"], r["name"]))


def artists():
    """只读快照（已排序）。UI 直接拿它建网格。"""
    load()
    with _lock:
        return list(_data)


def updated_at():
    load()
    return _updated


def merge(items):
    """把一批歌手并进缓存（**只增不减**）。返回新增/有变化的条数。"""
    load()
    changed = 0
    with _lock:
        for it in items or []:
            row = _clean(it)
            if row is None:
                continue
            key = _norm_key(row["name"])
            i = _index.get(key)
            if i is None:
                _index[key] = len(_data)
                _data.append(row)
                changed += 1
                continue
            old = _data[i]
            dirty = False
            if not old.get("cover") and row["cover"]:
                old["cover"] = row["cover"]
                dirty = True
            if row["songCount"] > old.get("songCount", 0):
                old["songCount"] = row["songCount"]
                dirty = True
            if not old.get("id") and row["id"]:
                old["id"] = row["id"]
                dirty = True
            if dirty:
                changed += 1
    if changed:
        _sort()
    return changed


def save():
    """落盘（先写临时文件再替换，避免半截 JSON）。"""
    load()
    path = _cache_file()
    tmp = path + ".tmp"
    try:
        with _lock:
            payload = {"updated": _updated, "artists": list(_data)}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass
        return False


def is_stale(min_interval_s=REFRESH_MIN_INTERVAL_S):
    load()
    return (time.time() - _updated) >= min_interval_s


def _cancelled(ev) -> bool:
    """`cancel_event` 兼容任意带 `is_set()` 的对象（threading.Event / Qt 线程桥接）。"""
    try:
        return bool(ev is not None and ev.is_set())
    except Exception:  # noqa: BLE001
        return False


def refresh(force=False, port=None, per_letter=PER_LETTER_LIMIT, progress=None,
            cancel_event=None, fill_timeout=60.0):
    """在线刷新（阻塞）。返回 `(新增或更新条数, 成功平台字母数, 错误列表)`。

    容错口径：**单个字母/平台失败只记错，不影响其它**；全程离线返回 0 条且保留旧缓存。
    `progress(letter, done, total)` 可选，供命令行/界面显示进度。

    AUD-152：
      · `cancel_event`（任何带 `is_set()` 的对象）可在退出/关窗时中止；
      · 置顶名单补齐段改为 5 路并发，且**总时限** `fill_timeout` 秒（超时保存已取到的部分），
        不再单线程串行数百次请求。
    """
    global _updated
    if not force and not is_stale():
        return (0, 0, [])
    port = port or getattr(lx_bridge, "DEFAULT_PORT", 38121)
    total = len(LETTERS) * 2
    done = 0
    ok = 0
    errs = []
    changed = 0
    for letter in LETTERS:
        if _cancelled(cancel_event):
            break
        for platform in ("wy", "tx"):
            if _cancelled(cancel_event):
                break
            try:
                data = lx_bridge.artist_list(platform, letter,
                                             limit=per_letter, port=port)
                rows = data.get("list") or []
                if rows:
                    ok += 1
                changed += merge(rows)
            except Exception as e:  # noqa: BLE001
                errs.append(f"{platform}/{letter}: {str(e)[:60]}")
            done += 1
            if progress:
                try:
                    progress(letter, done, total)
                except Exception:  # noqa: BLE001
                    pass
    # §2026-11-08：按字母的第一页只是平台曲库的一个切片（实测孙燕姿、Taylor Swift
    # 都不在前 80 条里），置顶名单里没进缓存的名字再按名字搜一次补上 —— 否则"置顶"
    # 无从谈起。搜到的条目 `songCount` 可能为 0，但不影响置顶顺序，只是 tooltip 少个数。
    if ok and not _cancelled(cancel_event):
        have = {_known_rank(r["name"]) for r in artists()}
        todo = []
        for name in _KNOWN_ARTISTS:
            want = _known_rank(name)
            if want not in have and name not in todo:
                todo.append(name)
        if todo:
            deadline = time.time() + max(1.0, float(fill_timeout))
            pool = ThreadPoolExecutor(max_workers=5,
                                      thread_name_prefix="artist-fill")
            futs = []

            def _fetch(nm):
                if _cancelled(cancel_event):
                    return nm, []
                try:
                    res = lx_bridge.artist_search(nm, limit=3, port=port)
                    return nm, (res or {}).get("list") or []
                except Exception:  # noqa: BLE001
                    return nm, []

            try:
                futs = [pool.submit(_fetch, nm) for nm in todo]
                for fut in as_completed(futs):
                    if _cancelled(cancel_event) or time.time() > deadline:
                        break
                    try:
                        nm, rows = fut.result()
                    except Exception:  # noqa: BLE001
                        continue
                    best = next((r for r in rows
                                 if _norm_key(r.get("name")) == _norm_key(nm)
                                 or _known_rank(r.get("name")) == _known_rank(nm)),
                                None)
                    if best:
                        changed += merge([best])
                        have.add(_known_rank(nm))
            finally:
                for f in futs:
                    f.cancel()              # 丢掉还没开始的；在跑的请求自己会超时结束
                pool.shutdown(wait=False)
    if ok:
        _updated = time.time()
        save()
    return (changed, ok, errs)


def refresh_async(on_done=None, force=False, port=None, cancel_event=None):
    """后台线程刷新；`on_done(changed, ok, errs)` 在**工作线程**里回调。

    界面侧不要直接在回调里碰控件 —— 用 QThread + signal 包一层（见
    `ui/ui_online_music.py::ArtistPage` 的 `_ArtistWorker`）。
    """
    def _run():
        try:
            result = refresh(force=force, port=port, cancel_event=cancel_event)
        except Exception as e:  # noqa: BLE001
            result = (0, 0, [str(e)[:120]])
        if on_done:
            try:
                on_done(*result)
            except Exception:  # noqa: BLE001
                pass

    t = threading.Thread(target=_run, name="artist-cache-refresh", daemon=True)
    t.start()
    return t


if __name__ == "__main__":  # 发版前预生成缓存：python core/artist_cache.py --refresh
    import sys

    force = "--refresh" in sys.argv
    n, ok, errors = refresh(force=force, progress=lambda l, d, t: print(
        f"\r[{d}/{t}] {l}", end="", flush=True))
    print(f"\n合并 {n} 条，成功平台字母 {ok} 个，错误 {len(errors)} 条")
    for e in errors[:10]:
        print("  !", e)
    print("缓存文件:", _cache_file())
