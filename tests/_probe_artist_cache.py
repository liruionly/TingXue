# -*- coding: utf-8 -*-
r"""§8.250「歌手」数据层探针。

覆盖：
  [A] `initial_of` 拼音首字母（GB2312 码位区间）
  [B] 缓存合并是**只增不减**、去重、补空头像、抬高歌曲数、排序
  [C] 桥接新路由 `/artist-list`、`/artist-search` 真实可用（联网，允许失败但要有明确提示）

用法： python tests\_probe_artist_cache.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

try:
    import artist_cache as ac
except ImportError:
    from core import artist_cache as ac

try:
    import lx_bridge
except ImportError:
    from core import lx_bridge

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 80)
print("§8.250 歌手数据层")
print("=" * 80)

# ---- A. 首字母 ----
print("\n[A] 拼音首字母", flush=True)
cases = {"周杰伦": "Z", "陈奕迅": "C", "林俊杰": "L", "王菲": "W",
         "Adele": "A", "Beyoncé": "B", "5月天": "#", "": "#"}
for name, want in cases.items():
    got = ac.initial_of(name)
    ck(got == want, f"A. initial_of({name!r}) = {got}（期望 {want}）")
ck(ac.initial_of("阿杜") == "A", "A. 阿杜 → A")
ck(ac.initial_of("邓紫棋") == "D", "A. 邓紫棋 → D")

# ---- B. 合并规则（用临时缓存文件，不碰真实缓存）----
print("\n[B] 合并只增不减", flush=True)
tmp = tempfile.mkdtemp(prefix="tx_artist_")
ac.CACHE_FILE = os.path.join(tmp, "tingxue_artists.json")
ac._loaded = False
ac._data, ac._index, ac._updated = [], {}, 0.0

ac.merge([
    {"name": "周杰伦", "cover": "", "platform": "wy", "id": "1", "songCount": 10},
    {"name": "周杰伦", "cover": "http://a", "platform": "tx", "id": "2", "songCount": 5},
    {"name": "Adele", "cover": "http://b", "platform": "wy", "id": "3", "songCount": 3},
])
rows = ac.artists()
ck(len(rows) == 2, f"B1. 同名去重后 2 条（实际 {len(rows)}）")
zj = [r for r in rows if r["name"] == "周杰伦"][0]
ck(zj["cover"] == "http://a", "B2. 空头像被后续记录补上")
ck(zj["songCount"] == 10, "B3. 歌曲数取较大值（不被小的覆盖）")
ck([r["name"] for r in rows] == ["周杰伦", "Adele"],
   f"B4. 知名歌手按名单顺序置顶（{['周杰伦', 'Adele']} → {[r['name'] for r in rows]}）")

# 只增不减：再并一条新歌手，旧条目必须还在
ac.merge([{"name": "陈奕迅", "cover": "http://c", "platform": "wy", "id": "4", "songCount": 7}])
rows2 = ac.artists()
ck(len(rows2) == 3, f"B5. 新条目并入后 3 条（实际 {len(rows2)}）")
ck(any(r["name"] == "周杰伦" for r in rows2), "B6. 旧条目没有被删")

# 落盘 + 重新载入
ck(ac.save(), "B7. save() 成功")
raw = json.load(open(ac.CACHE_FILE, "r", encoding="utf-8"))
ck(len(raw.get("artists") or []) == 3, "B8. 缓存文件里有 3 条")
ac._loaded = False
ac._data, ac._index = [], {}
ck(len(ac.artists()) == 3, "B9. 重新 load 后仍是 3 条")

# §2026-11-08：名单外的"曲库大号"（搬运/合集）不能顶掉置顶歌手
ac.merge([{"name": "DJ某搬运号", "songCount": 9999, "platform": "wy", "id": "9"}])
_names = [r["name"] for r in ac.artists()]
ck(_names[0] == "周杰伦" and _names[-1] == "DJ某搬运号",
   f"B9b. 曲库数 9999 的名单外歌手仍排在置顶歌手之后（{_names}）")

# 合并空/脏数据不炸
ck(ac.merge([None, {}, {"name": ""}, {"name": "X"}]) >= 1, "B10. 脏数据只留合法项")

# ---- C. 桥接真实接口 ----
print("\n[C] 桥接接口（联网）", flush=True)
rows = []
try:
    data = lx_bridge.artist_list("wy", "Z", limit=5)
    rows = data.get("list") or []
    ck(len(rows) > 0, f"C1. 网易 /artist-list?initial=Z 返回 {len(rows)} 条")
    if rows:
        r0 = rows[0]
        ck(bool(r0.get("name")), f"C2. 首条有名字：{r0.get('name')}")
        ck("cover" in r0 and "songCount" in r0, "C3. 字段齐全（cover / songCount）")
except Exception as e:  # noqa: BLE001
    ck(False, "C1. 网易 /artist-list 可用", str(e)[:90])

try:
    data = lx_bridge.artist_list("tx", "Z", limit=5)
    rows = data.get("list") or []
    ck(len(rows) > 0, f"C4. 腾讯 /artist-list?initial=Z 返回 {len(rows)} 条")
except Exception as e:  # noqa: BLE001
    ck(False, "C4. 腾讯 /artist-list 可用", str(e)[:90])

try:
    data = lx_bridge.artist_search("周杰伦", limit=5)
    rows = data.get("list") or []
    ck(len(rows) > 0 and any("周杰伦" in r.get("name", "") for r in rows),
       f"C5. /artist-search 搜到周杰伦（{len(rows)} 条）")
except Exception as e:  # noqa: BLE001
    ck(False, "C5. /artist-search 可用", str(e)[:90])

# §8.250 第三轮（用户 2026-11-07）：换平台刷头像要用的另外三家
for plat in ("tx", "kg", "kw"):
    try:
        data = lx_bridge.artist_search("周杰伦", limit=5, platform=plat)
        rows = data.get("list") or []
        ck(bool(rows) and any(r.get("cover") for r in rows),
           f"C6. {plat} 换源搜歌手可用（{len(rows)} 条，带头像）")
    except Exception as e:  # noqa: BLE001
        ck(False, f"C6. {plat} 换源搜歌手可用", str(e)[:90])

# §8.250 第三轮：**按歌手 id 直取热歌**（用户问的"每个歌手是否有固定的歌曲列表"）
for plat, label in (("wy", "网易"), ("tx", "腾讯"), ("kg", "酷狗")):
    try:
        found = lx_bridge.artist_search("周杰伦", limit=5, platform=plat).get("list") or []
        best = next((r for r in found if "周杰伦" in (r.get("name") or "")), None)
        songs = lx_bridge.artist_songs(plat, (best or {}).get("id") or "",
                                       limit=5).get("songs") or []
        ck(bool(songs), f"C7. {label} /artist-songs 按 id 直取热歌（{len(songs)} 首）")
        if songs:
            s0 = songs[0]
            ck(bool(s0.get("name")) and s0.get("platform") == plat,
               f"C8. {label} 首条字段齐（{s0.get('name')} / {s0.get('artist')}）")
    except Exception as e:  # noqa: BLE001
        ck(False, f"C7. {label} /artist-songs 可用", str(e)[:90])

print("\n" + "=" * 80)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    for m in FAIL:
        print("  FAIL:", m)
print("=" * 80)
os._exit(0 if not FAIL else 1)
