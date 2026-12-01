# -*- coding: utf-8 -*-
"""「猜你喜欢」探针（V2.03）：画像 / 歌手+曲风两通道 / 去重 / 缓存 / 随便听听。

全程离线：音源桥的 `search / chart / artist_search / fetch_pic` 全部换成假函数，
历史与收藏写进临时目录，不碰真实配置、不发任何网络请求。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_recommend.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import config                                                              # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_rec_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import play_history as H                                                   # noqa: E402
import recommend as R                                                      # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


def song(pid, name, artist, plat="kw", **kw):
    d = {"id": pid, "name": name, "artist": artist, "platform": plat,
         "duration": 180000, "qualitys": ["320k"], "cover": ""}
    d.update(kw)
    return d


print("=" * 84)
print("V2.03：「猜你喜欢」画像 / 双通道 / 去重 / 缓存 / 随便听听")
print("=" * 84)

print("\n[A] 曲风归一", flush=True)
ck(R.genre_of_text("Pop") == "流行", "A1. Pop → 流行")
ck(R.genre_of_text("华语流行") == "华语", "A2. 华语流行 → 华语")
ck(R.genre_of_text("Alternative Rock") == "摇滚", "A3. Alternative Rock → 摇滚")
ck(R.genre_of_text("Hip-Hop/Rap") == "说唱", "A4. Hip-Hop/Rap → 说唱")
ck(R.genre_of_text("R&B") == "R&B", "A5. R&B → R&B")
ck(R.genre_of_text("") == "" and R.genre_of_text("随便写") == "",
   "A6. 空/认不出 → 空串")

print("\n[B] 播放画像", flush=True)
H.clear()
for _i in range(3):
    H.add(song("z%d" % _i, "周杰伦歌%d" % _i, "周杰伦"), "kw")
for _i in range(2):
    H.add(song("e%d" % _i, "陈奕迅歌%d" % _i, "陈奕迅"), "kg")
_local = os.path.join(TMP, "本地.mp3")
H.add({"__local__": _local, "name": "本地.mp3"}, "local")
_p = R.profile()
_names = [n for n, _w in _p["artists"]]
ck("周杰伦" in _names and "陈奕迅" in _names,
   f"B1. 画像提取歌手：{_names}")
ck(_names[0] == "周杰伦", "B2. 高频歌手排第一")
ck(_p["count"] == 6, f"B3. 历史条数 = 6（实际 {_p['count']}）")
ck(any(i.get("key", "").startswith("local:") for i in H.all_items()),
   "B4. 本地播放也进历史（local: 键）")
# 本地曲风走 ID3；探针里没有真文件 → 用桩替掉读取函数，验证曲风如何进画像
R.read_local_genre = lambda _p, block=True: "摇滚"
_p2 = R.profile()
ck(_p2["genres"] and _p2["genres"][0][0] == "摇滚",
   f"B5. 本地 ID3 曲风进画像：{_p2['genres']}")

print("\n[C] 双通道推荐", flush=True)
calls = {"search": 0, "chart": 0, "pic": 0}


def fake_search(platform, keyword, limit=20, page=1, port=0):
    calls["search"] += 1
    if "周杰伦" in keyword:
        return [song("z%d_p%d" % (i, page), "周杰伦新歌%d_p%d" % (i, page),
                     "周杰伦", platform)
                for i in range(1, 5)] + [song("x9", "别人唱", "别人", platform)]
    if "陈奕迅" in keyword:
        return [song("e%d_p%d" % (i, page), "陈奕迅新歌%d_p%d" % (i, page),
                     "陈奕迅", platform)
                for i in range(1, 5)]
    return []


def fake_chart(platform, board="", limit=30, page=1, port=0):
    calls["chart"] += 1
    out = [song("g%s_%d_%d" % (board, page, i),
                "摇滚新歌%d_p%d" % (i, page), "摇滚乐队%d" % i, platform)
           for i in range(1, 31)]
    # 只在国风榜里放一首"口味歌手"的歌 → 分类亲和分应把国风顶到第一
    if board in ("5059642708", "65", "33161", "278"):
        out.append(song("g%s_%d_star" % (board, page),
                        "周杰伦国风_p%d" % page, "周杰伦", platform))
    return out


def fake_pic(platform="kw", id="", name=None, album_id=None, source=None, **kw):
    calls["pic"] += 1
    if platform == "kw":
        return {"url": "https://img.test/%s.jpg" % id}
    return {"url": ""}


R._lx.search = fake_search
R._lx.chart = fake_chart
R._lx.fetch_pic = fake_pic
R._lx.artist_search = lambda *a, **k: {"list": []}
R._lx.artist_songs = lambda *a, **k: {"songs": []}
R._genre_path_cache.clear()
R.reset_cache()
try:
    os.remove(os.path.join(TMP, "recommend_cache.json"))
except OSError:
    pass

_pool = R.cached(limit=40)
_names_out = [s.get("name") for s in _pool]
ck(len(_pool) >= 12, f"C1. 推荐池非空（{len(_pool)} 首）")
ck(all("别人唱" != n for n in _names_out), "C2. 只留该歌手本人的歌（剔除同名别人的歌）")
ck(not any(n and n.startswith("周杰伦歌") for n in _names_out),
   "C3. 已听过的歌不进推荐")
ck(calls["search"] >= 2 and calls["chart"] >= 1, f"C4. 歌手与曲风两条通道都被调用：{calls}")
ck(any((s.get("cover") or "").startswith("https://img.test/") for s in _pool),
   "C5. 缺封面的条目补过封面")
_keys = [R._song_key(s) for s in _pool]
ck(len(_keys) == len(set(_keys)), "C6. 推荐池内无重复键")

print("\n[D] 缓存与随便听听", flush=True)
_s0 = calls["search"]
_pool2 = R.cached(limit=40)
ck(calls["search"] == _s0,
   f"D1. 推荐结果**永久缓存**（不按时间过期），历史没变就不再搜歌手（search={calls['search']}）")
ck(len(_pool2) == len(_pool), "D2. 缓存前后条数一致")
_radio = R.radio(limit=10)
ck(0 < len(_radio) <= 10, f"D3. 随便听听返回不超过 10 首（{len(_radio)}）")
_radio_keys = [R._song_key(s) for s in _radio]
ck(len(_radio_keys) == len(set(_radio_keys)), "D4. 随便听听内部不重复")
R.reset_cache()
R.read_local_genre = lambda _p, block=True: ""
R._genre_path_cache.clear()
_p3 = R.build(limit=20, force=True)
ck(len(_p3.get("items") or []) >= 8,
   f"D5. 强制重算仍能出歌（{len(_p3.get('items') or [])} 首）")
_old = list(_p3.get("items") or [])
_m = R.more(limit=20)
_new = (_m.get("items") or [])[_m.get("start") or 0:]
_old_keys = {R._song_key(s) for s in _old}
_new_keys = {R._song_key(s) for s in _new}
ck(_m.get("added", 0) > 0 and _old_keys.isdisjoint(_new_keys),
   f"D6. 池子看完后能翻出**全新的歌**（+{_m.get('added')} 首，无重复）")
ck(len(_m.get("items") or []) >= len(_old),
   "D7. 新歌追加进池子，不丢已经看过的")

print("\n[E] 随便听听分类", flush=True)
# 画像里摇滚权重最高 → 摇滚分类应排到第一（其余同权重按定义顺序）
R.profile = lambda block_local=True: {"count": 6,
                     "artists": [("周杰伦", 9), ("陈奕迅", 4)],
                     "genres": [("摇滚", 12)], "local_genres": {"摇滚": 2}}
_cats = R.category_list()
ck([c["name"] for c in _cats][:2] == ["摇滚", "经典"],
   f"E1. 分类按口味权重排序：{[c['name'] for c in _cats][:5]}")
ck(any(c["name"] == "运动" for c in _cats) and any(c["name"] == "学习" for c in _cats),
   "E2. 场景分类齐全（经典/运动/DJ/国语DJ/国风/工作/学习）")
ck(any(c["key"] == "dj_cn" and c["name"] == "国语DJ" for c in _cats),
   "E2b. 中文 DJ 单独一个分类（不再和欧美电音混在一起）")
_pick = R.category_radio("guofeng", limit=30)
_pick_keys = [R._song_key(s) for s in _pick]
ck(0 < len(_pick) <= 30 and len(_pick_keys) == len(set(_pick_keys)),
   f"E3. 某分类随机取歌不重复（{len(_pick)} 首）")
ck(len(_pick) >= 20, "E4. 分类候选量足够（>=20 首）")
_top_artists = {"周杰伦"}
_first_half = _pick[:max(1, len(_pick) // 2)]
ck(any("周杰伦" in str(s.get("artist") or "") for s in _first_half),
   "E5. 口味歌手优先排在前面")
# 2026-11-17（用户）：同一分类连点两次，播放清单必须整批换新
R.reset_cache()
_a = R.category_radio("guofeng", limit=30)
_b = R.category_radio("guofeng", limit=30)
_ka = {R._song_key(s) for s in _a}
_kb = {R._song_key(s) for s in _b}
ck(len(_a) == 30 and len(_b) == 30 and _ka.isdisjoint(_kb),
   f"E6. 同一分类连点两次 → 30 首完全不同（重叠 {len(_ka & _kb)} 首）")

print("\n[F] 分类亲和分 / 永久缓存", flush=True)
R._affinity = None
try:
    os.remove(os.path.join(TMP, "radio_affinity.json"))
except OSError:
    pass
_aff_cats = R.refresh_category_affinity(force=True)
_aff_names = [c["name"] for c in _aff_cats]
ck("国风" in _aff_names[:2] and _aff_names.index("国风") < _aff_names.index("经典"),
   f"F1. 历史歌手出现在国风榜 → 国风被亲和分顶到前列：{_aff_names[:4]}")
ck(not R.category_affinity_stale(), "F2. 扫完落盘后不再判为过期")
ck(R._cache_fresh({"version": R._CACHE_VERSION, "history_sig": "sig-A",
                   "updated_at": 0, "history_count": 0}, 999, "sig-A"),
   "F3. 时间再久也复用（只看最近 20 首指纹）")
ck(not R._cache_fresh({"version": 1, "history_sig": "sig-A",
                       "updated_at": 0, "history_count": 0}, 999, "sig-A"),
   "F3b. 旧口径缓存（无 version / 版本不符）→ 重算")
ck(not R._cache_fresh({"version": R._CACHE_VERSION, "history_sig": "sig-A",
                       "updated_at": 0, "history_count": 0}, 999, "sig-B"),
   "F4. 指纹变了 → 重新计算")

print("\n[G] 推荐配额：同歌手 / 已听过 ≤10%（2026-11-30）", flush=True)
R._history.all_items = lambda: []
R._fav.all_items = lambda: []
_qc = [song("qa%d" % i, "配额歌%d" % i, "A") for i in range(10)] + \
      [song("qb%d" % i, "配额歌%d" % (100 + i), "B%d" % i) for i in range(30)]
_qo = R._quota_pick(_qc, 30, 3, 3, set(), set())
_qn_a = sum(1 for s in _qo if s["artist"] == "A")
ck(len(_qo) == 30 and _qn_a == 3, f"G1. 列表 30 首里同歌手 3 首（实际 {_qn_a}）")

_qh = [song("qh%d" % i, "听过的歌%d" % i, "H%d" % i) for i in range(10)]
R._history.all_items = lambda: _qh
_qk, _qn = R._listened_sets()
_qo = R._quota_pick(_qh + _qc, 30, 3, 3, _qk, _qn)
_qn_l = sum(1 for s in _qo if str(s.get("id") or "").startswith("qh"))
ck(_qn_l == 3, f"G2. 列表 30 首里已听过 3 首（实际 {_qn_l}）")

R._history.all_items = lambda: []
_am = {"A": [song("ma%d" % i, "池歌%d" % i, "A") for i in range(20)]}
_fb = [song("mb%d" % i, "兜底歌%d" % i, "F%d" % i) for i in range(40)]
_mo = R._mix(_am, {}, _fb, 40, 7)
_qn_a = sum(1 for s in _mo if s["artist"] == "A")
ck(len(_mo) == 40 and _qn_a <= 4,
   f"G3. 池 40 首里同歌手 ≤4（实际 {_qn_a}）")

_big = [song("pa%d" % i, "池A%d" % i, "A") for i in range(20)] + \
       [song("pb%d" % i, "池B%d" % i, "B%d" % i) for i in range(120)]
_co = R._cap_pool(_big)
_qn_a = sum(1 for s in _co if s["artist"] == "A")
ck(_qn_a <= 12, f"G4. 总池 120 首里同歌手 ≤12（实际 {_qn_a}）")

R._lx.chart = lambda *a, **k: \
    [song("ca%d" % i, "分类A%d" % i, "A") for i in range(30)] + \
    [song("cb%d" % i, "分类B%d" % i, "B%d" % i) for i in range(30)]
R.reset_cache()
_co = R.category_radio("guofeng", 30)
_qn_a = sum(1 for s in _co if s["artist"] == "A")
ck(len(_co) == 30 and _qn_a <= 3,
   f"G5. 分类列表 30 首里同歌手 ≤3（实际 {_qn_a}）")

print("\n" + "=" * 84)
print(f"结果：{len(PASS)} 通过 / {len(FAIL)} 失败")
if FAIL:
    for m in FAIL:
        print("  FAIL  " + m)
    sys.exit(1)
print("全部通过")
