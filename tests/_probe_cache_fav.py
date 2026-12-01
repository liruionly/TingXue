# -*- coding: utf-8 -*-
r"""§8.115 收藏缓存「永久保存」+ 退出清理非收藏缓存（2026-09-23 用户）。

用户原话：
> 缓存保留 增加对收藏列表的单独逻辑，收藏列表的缓存为永久保存，关闭时扫描，
> 清理不在收藏中的缓存文件

追问后用户把口径收敛成**一条规则 + 一条豁免**：

> 非收藏也按天数保留、退出只清"已过期"的。或者说在"收藏"列表中的缓存打个免疫清除
> 标记？其他缓存按策略清除？这样是不是逻辑简单点也不容易规则冲突？

最终裁定：
  · **规则**：过期就删（启动次数 / 天数，原文 §项 的保留策略）；
  · **豁免**：收藏条目**永不过期**（用"运行时查收藏名单"实现，不落"免疫标记"字段 ——
    理由见 `core/lx_audio_cache.py` 里 `favorites_snapshot` 的说明）；
  · **封面记忆不进退出清理**（用户裁定）：它是手动挑的数据、比音频缓存活得久，
    退出时只收孤儿图片。

分段守这些：
  [A] 开关口径：`config.cache_keep_favorites()` 默认开；false/0/off 关；环境变量可强制关。
  [B] 启动清理**豁免收藏**：非收藏的过期条目照删（连音频文件），收藏的无论多旧都留着。
  [C] 容量兜底（写入路径）同样豁免收藏：把上限压小，淘汰只动非收藏。
  [D] **读不到收藏数据**时这一轮不做任何破坏性清理（既不误删，也不静默丢功能）。
  [E] 退出清理 `sweep_expired()`：**只清已过期**的（收藏豁免、新鲜非收藏原样留），
      目录里的孤儿音频/歌词残骸一并收掉。
  [F] 封面记忆：退出清理**不动**非收藏的记忆本体（含 title 兜底键、缓存目录外的路径键），
      只收没人指向的孤儿图片。
  [G] 关掉开关 → 旧的纯"启动次数/天数"策略，收藏不再豁免、退出也不清理。
  [H] `stats()` 如实报「其中 N 首是收藏」。
  [I] 设置页「缓存保留」多了这个勾选框，且能写盘。
  [J] 退出清理**只在真实入口**生效 —— 探针 `import main` 后直接造 App 不该触发它
      （否则会清掉开发机上真实的缓存/封面，见 `main._REAL_APP` 的说明）。

**全程离线**：只动临时目录，不联网。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_cache_fav.py
"""
import json
import os
import sys
import tempfile
from datetime import date as _date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

import config                                            # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_cachefav_")
config.AV_PERSIST_DIR = TMP                              # 必须在导入缓存模块**之前**改：
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

# ⚠ `lx_audio_cache._DIR/_INDEX` 是**导入期常量**（`os.path.join(config.AV_PERSIST_DIR, ...)`），
# 所以上面两行一定要在 import 之前 —— 否则会动到真实缓存目录（那是用户的数据）。
import lx_audio_cache as ac                              # noqa: E402
import online_favorites as fav                           # noqa: E402
import cover_memory as cm                                # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  ----  " + msg, flush=True)


TODAY = __import__("datetime").datetime.now().strftime("%Y-%m-%d")


def write_cfg(d):
    with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


def session_reset():
    """模拟"重启"：丢掉内存索引，强制从盘上重读（三个模块都有 `_state` 缓存）"""
    ac._state = None
    fav._state = None
    cm._state = None


def fresh():
    """清空缓存目录 + 索引 + 收藏，开始一段干净的用例"""
    ac.clear()
    fav.clear()
    session_reset()


def set_launches(n):
    """把"当前启动次数"设成 n（`_is_expired` 的启动次数判据以它为基准）"""
    with ac._lock:
        ac._load_locked()
        ac._state["launches"] = int(n)
        ac._save_locked()


def add_entry(platform, sid, *, launches=0, created="", lyric=False, size=512):
    """造一条真实缓存条目（音频文件真写盘），并按需要把它"调旧"。

    走 `ac.put()` 这条真实路径登记，再直接改条目里的 `launches` / `created` ——
    这样"启动次数/天数"两条过期判据都能精确摆布。
    """
    path = ac.target_path(platform, sid, "320k")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\0" * size)
    lp = ""
    if lyric:
        lp = ac.lyric_path_for(path)
        with open(lp, "w", encoding="utf-8") as f:
            f.write("[00:01.00]测试歌词\n")
    ac.put(platform, sid, path, quality="320k", title=f"曲{sid}", lyric=lp)
    with ac._lock:
        ac._load_locked()
        e = ac._state["entries"].get(ac._key(platform, sid))
        if isinstance(e, dict):
            e["launches"] = launches
            e["created"] = created or TODAY
        ac._save_locked()
    return path


def entry_keys():
    return {i["key"] for i in ac.stats()["entries"]}


# ---------------------------------------------------------------- A 开关口径
print("=" * 88)
print("[A] 开关口径（默认开 / false 关 / 环境变量强制关）", flush=True)
write_cfg({})
ck(config.cache_keep_favorites() is True, "A1. 配置里没写 → 默认开")
write_cfg({"cache_keep_favorites": False})
ck(config.cache_keep_favorites() is False, "A2. false → 关")
write_cfg({"cache_keep_favorites": 0})
ck(config.cache_keep_favorites() is False, "A3. 0 → 关")
write_cfg({"cache_keep_favorites": "off"})
ck(config.cache_keep_favorites() is False, "A4. 字符串 off → 关")
write_cfg({"cache_keep_favorites": "true"})
ck(config.cache_keep_favorites() is True, "A5. 字符串 true → 开")
write_cfg({"cache_keep_favorites": True})
ck(ac.keep_favorites() is True, "A6. `ac.keep_favorites()` 跟着配置走")
os.environ["AV_LX_CACHE_FAV"] = "0"
ck(ac.keep_favorites() is False, "A7. 环境变量 AV_LX_CACHE_FAV=0 可强制关（排障用）")
del os.environ["AV_LX_CACHE_FAV"]
ck(ac.keep_favorites() is True, "A8. 去掉环境变量 → 回到配置口径")

# ---------------------------------------------------------------- B 启动淘汰豁免收藏
print("\n[B] 启动淘汰：非收藏过期照删，收藏的永久保存", flush=True)
fresh()
fav.add({"platform": "kw", "id": "a", "name": "收藏曲"}, "kw")
p_a = add_entry("kw", "a", launches=0, created="2000-01-01")     # 很旧，但被收藏
p_b = add_entry("kw", "b", launches=0, created="2000-01-01")     # 很旧，没收藏
p_c = add_entry("kw", "c", launches=10)                          # 新鲜
session_reset()
with ac._lock:
    ac._load_locked()
    ac._state["launches"] = 10                                   # 保证"启动次数差"必然 >= 3
    ac._save_locked()
st = ac.ensure_launch()
ck(st.get("removed") == 1, f"B1. 只清掉那 1 条过期非收藏（removed={st.get('removed')}）")
ck(st.get("favorites") == 1, f"B2. 其中 1 条是收藏（favorites={st.get('favorites')}）")
ck(not os.path.isfile(p_b), "B3. 过期非收藏的**音频文件**真被删了")
ck(os.path.isfile(p_a), "B4. 收藏的过期条目**文件仍在**（永久保存）")
ck("kw:a" in entry_keys(), "B5. 收藏条目仍在索引里")
ck("kw:b" not in entry_keys(), "B6. 过期非收藏条目已清")
ck("kw:c" in entry_keys(), "B7. 新鲜的非收藏照旧活着（原策略没被改坏）")

# ---------------------------------------------------------------- C 容量兜底豁免收藏
print("\n[C] 容量兜底（写入路径）：超上限也只淘汰非收藏", flush=True)
fresh()
fav.add({"platform": "kw", "id": "keep", "name": "收藏曲"}, "kw")
p_keep = add_entry("kw", "keep", launches=99)
old_max = ac._MAX_ENTRIES
ac._MAX_ENTRIES = 2                                   # 上限 2 → 写第 3 条起就要淘汰
try:
    for _i in range(3):
        add_entry("kw", f"n{_i}", launches=99)
    kept = entry_keys()
    ck("kw:keep" in kept,
       f"C1. 收藏条目没被**写入路径**的容量兜底挤掉（{sorted(kept)}）")
    ck(len(kept) == 2, f"C2. 总数仍被压回上限 2（{sorted(kept)}）")
    ck(os.path.isfile(p_keep), "C3. 收藏的音频文件没被删")
    ck("kw:n0" not in kept, "C4. 被挤掉的是最旧的非收藏")
finally:
    ac._MAX_ENTRIES = old_max

# ---------------------------------------------------------------- D 读不到收藏 → 不动手
print("\n[D] 读不到收藏数据 → 这一轮不清理（绝不误删）", flush=True)
fresh()
p_d = add_entry("kw", "d", launches=0, created="2000-01-01")
_orig_favmod = ac._fav_module


def _boom():
    raise RuntimeError("收藏索引读不到")


ac._fav_module = _boom
try:
    ok, keys = ac.favorites_snapshot()
    ck(ok is False and keys == set(), "D1. `favorites_snapshot` 如实报「读不到」")
    session_reset()
    with ac._lock:
        ac._load_locked()
        ac._state["launches"] = 10
        ac._save_locked()
    st = ac.ensure_launch()
    ck(st.get("skipped") == "favorites-unreadable",
       f"D2. 启动清理整轮跳过（skipped={st.get('skipped')!r}）")
    ck(os.path.isfile(p_d) and "kw:d" in entry_keys(),
       "D3. 本该过期的条目也**没被删**（宁可多留一轮）")
    st2 = ac.sweep_expired()
    ck(st2.get("skipped") == "favorites-unreadable",
       f"D4. 退出清理同样跳过（skipped={st2.get('skipped')!r}）")
    ck(os.path.isfile(p_d), "D5. 退出清理也没删任何东西")
    # 写入路径同理：读不到收藏时**不敢淘汰**（宁可先超限，下次启动再收拾）
    _old_max = ac._MAX_ENTRIES
    ac._MAX_ENTRIES = 1
    try:
        p_e = add_entry("kw", "e", launches=99)
        kept = entry_keys()
        ck("kw:d" in kept and "kw:e" in kept,
           f"D6. 读不到收藏时写入路径也不淘汰（{sorted(kept)}）")
        ck(os.path.isfile(p_d) and os.path.isfile(p_e), "D7. 两个文件都还在")
    finally:
        ac._MAX_ENTRIES = _old_max
finally:
    ac._fav_module = _orig_favmod

# ---------------------------------------------------------------- E 退出清理
print("\n[E] 退出清理：**只清已过期**的（收藏豁免、新鲜的原样留）", flush=True)
fresh()
fav.add({"platform": "kw", "id": "a", "name": "收藏曲"}, "kw")
p_a = add_entry("kw", "a", launches=0, created="2000-01-01", lyric=True)   # 收藏 + 已过期
lp_a = ac.lyric_path_for(p_a)
p_b = add_entry("kw", "b", launches=0, created="2000-01-01", lyric=True)   # 非收藏 + 已过期
lp_b = ac.lyric_path_for(p_b)
p_c = add_entry("kw", "c", launches=99)                                    # 非收藏 + 新鲜
p_d = add_entry("kw", "d", launches=0, created="2000-01-01")               # 非收藏 + 已过期
stray = os.path.join(ac._DIR, "stray_orphan.mp3")
with open(stray, "wb") as f:
    f.write(b"\0" * 64)
session_reset()
with ac._lock:
    ac._load_locked()
    ac._state["launches"] = 10                      # 与 launches=0 的条目差 10 ≥ 3 → 过期
    ac._save_locked()
st = ac.sweep_expired()
ck(st.get("skipped") == "", f"E1. 正常执行、没跳过（skipped={st.get('skipped')!r}）")
ck(st.get("removed") == 2, f"E2. 只删掉 2 条**已过期**的非收藏（removed={st.get('removed')}）")
ck(st.get("kept") == 2, f"E3. 保留 2 条（收藏 + 新鲜，kept={st.get('kept')}）")
ck(not os.path.isfile(p_b) and not os.path.isfile(lp_b),
   "E4. 过期非收藏的音频**和同名歌词**都删了")
ck(not os.path.isfile(p_d), "E5. 另一条过期的非收藏也删了")
ck(os.path.isfile(p_c), "E6. **新鲜的非收藏原样留着**（这正是「退出只清已过期」的意思）")
ck(os.path.isfile(p_a) and os.path.isfile(lp_a), "E7. 过期但被收藏 → 音频与歌词都保住了")
ck(not os.path.isfile(stray), "E8. 目录里的孤儿残骸仍会清掉（它不属于任何条目）")
ck(st.get("strays") == 1, f"E9. strays 计数如实（{st.get('strays')}）")
ck(entry_keys() == {"kw:a", "kw:c"},
   f"E10. 索引里剩「收藏 a + 新鲜 c」（{sorted(entry_keys())}）")

# 退出清理与启动清理**同源判据**：同一条目在两边结论必须一致
ck(ac._is_expired({"launches": 0, "created": "2000-01-01"}, 10, 3, 3, _date.today()) is True,
   "E11. `_is_expired` 对「很久没启动过」的条目判过期")
ck(ac._is_expired({"launches": 10, "created": _date.today().strftime("%Y-%m-%d")},
                  10, 3, 3, _date.today()) is False,
   "E12. 刚写入、当次启动 → 不过期")

# ---------------------------------------------------------------- F 封面记忆
print("\n[F] 封面记忆：退出清理**不动**记忆本体，只收孤儿图", flush=True)
fresh()
set_launches(5)
fav.add({"platform": "kw", "id": "a", "name": "收藏曲"}, "kw")
p_a = add_entry("kw", "a", launches=5)                    # 收藏 + 新鲜
p_b = add_entry("kw", "b", launches=5)                    # 非收藏 + 新鲜
outside = os.path.join(TMP, "download", "local.mp3")      # 缓存目录**外**（本地/已下载）
os.makedirs(os.path.dirname(outside), exist_ok=True)
with open(outside, "wb") as f:
    f.write(b"\0" * 64)
PNG = b"\x89PNG\r\n\x1a\n" + b"Z" * 256
cm.put(cm.keys_for("kw", "a", path=p_a, title="收藏曲"), PNG,
       title="收藏曲", platform="kw", song_id="a")
cm.put(cm.keys_for("kw", "b", path=p_b, title="非收藏曲"), PNG,
       title="非收藏曲", platform="kw", song_id="b")
cm.put(cm.keys_for("", "", path=outside, title="本地曲"), PNG, title="本地曲")
# 最容易被误删的那种：非收藏、且**连 path 键都没有**（音频从没缓存成功过的在线曲）
cm.put(cm.keys_for("kg", "z", title="无本地文件的非收藏曲"), PNG,
       title="无本地文件的非收藏曲", platform="kg", song_id="z")
ck(cm.stats()["keys"] == 10, f"F0. 四张图共 10 个键（{cm.stats()['keys']}）")
_cm_dir = cm._dir()
os.makedirs(_cm_dir, exist_ok=True)
_stray_img = os.path.join(_cm_dir, "deadbeefdeadbeef.png")      # 没有任何键指向的图片残骸
with open(_stray_img, "wb") as f:
    f.write(PNG)
session_reset()
st = ac.sweep_expired()
ck(cm.stats()["keys"] == 10,
   f"F1. 退出清理**一个记忆键都没删**（{cm.stats()['keys']}，仍是 10）")
ck(cm.get(["kw:a"]) is not None, "F2. 收藏曲的封面还在")
ck(cm.get(["kw:b"]) is not None and cm.get(["title:非收藏曲"]) is not None,
   "F3. **非收藏**曲的封面也在（记忆不按「是不是收藏」删）")
ck(cm.get(["kg:z"]) is not None and cm.get(["title:无本地文件的非收藏曲"]) is not None,
   "F4. 连 path 键都没有的非收藏封面同样留住了")
ck(cm.get(["path:" + cm._norm_path(outside)]) is not None,
   "F5. 缓存目录外那份（本地/已下载文件）保留")
ck(not os.path.isfile(_stray_img), "F6. 但**孤儿图片残骸**仍会清掉")
ck(st.get("cover_strays") == 1, f"F7. cover_strays 计数如实（{st.get('cover_strays')}）")
# 最要紧的一条：**音频缓存没了，封面记忆还得在**（这正是 cover_memory 存在的理由）
os.remove(p_b)
with ac._lock:
    ac._load_locked()
    ac._state["entries"].pop("kw:b", None)
    ac._save_locked()
st = ac.sweep_expired()
ck(not os.path.isfile(p_b), "F8. 前提：b 的缓存音频确实没了（条目也摘了）")
ck(cm.get(["kw:b"]) is not None and cm.get(["title:非收藏曲"]) is not None,
   "F9. 音频缓存消失后封面记忆**仍在**（「比音频缓存活得久」这条约定没被破坏）")

# ---------------------------------------------------------------- G 关掉开关
print("\n[G] 关掉开关 → 旧的纯「启动次数/天数」策略", flush=True)
write_cfg({"cache_keep_favorites": False})
fresh()
fav.add({"platform": "kw", "id": "a", "name": "收藏曲"}, "kw")
p_a = add_entry("kw", "a", launches=0, created="2000-01-01")
p_b = add_entry("kw", "b", launches=99)
session_reset()
with ac._lock:
    ac._load_locked()
    ac._state["launches"] = 10
    ac._save_locked()
st = ac.ensure_launch()
ck(not os.path.isfile(p_a), "G1. 关掉后收藏条目也照旧被淘汰（不再豁免）")
ck(int(st.get("favorites") or 0) == 0, f"G2. favorites 计数为 0（{st.get('favorites')}）")
st2 = ac.sweep_expired()
ck(st2.get("skipped") == "feature-off", f"G3. 退出清理跳过（{st2.get('skipped')!r}）")
ck(os.path.isfile(p_b), "G4. 退出时什么都没删（旧的保留策略仍然有效）")
write_cfg({"cache_keep_favorites": True})

# ---------------------------------------------------------------- H stats 字段
print("\n[H] stats 字段", flush=True)
fresh()
fav.add({"platform": "kw", "id": "a", "name": "收藏曲"}, "kw")
add_entry("kw", "a")
add_entry("kw", "b")
_s = ac.stats()
ck(_s.get("count") == 2, f"H1. 两条缓存（{_s.get('count')}）")
ck(_s.get("favorites") == 1, f"H2. 其中 1 条是收藏（{_s.get('favorites')}）")
ck(_s.get("keep_favorites") is True, "H3. keep_favorites 如实报开")

# ---------------------------------------------------------------- I 设置页控件
print("\n[I] 设置页「缓存保留」多了收藏开关", flush=True)
try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication                    # noqa: E402
    from ui.ui_settings_dialog import SettingsDialog              # noqa: E402

    _app = QApplication.instance() or QApplication([])
    write_cfg({})
    sd = SettingsDialog(parent=None, dark_mode=True)
    ck(hasattr(sd, "cb_keep_fav"), "I1. 有 `cb_keep_fav` 勾选框")
    ck(sd.cb_keep_fav.isChecked() is True, "I2. 配置为空 → 默认勾选（与默认口径一致）")
    write_cfg({"cache_keep_favorites": False})
    sd2 = SettingsDialog(parent=None, dark_mode=True)
    ck(sd2.cb_keep_fav.isChecked() is False, "I3. 配置为 false → 不勾选")
    sd2.cb_keep_fav.setChecked(True)
    sd2._on_ok()
    _cfg = config.av_load_config()
    ck(_cfg.get("cache_keep_favorites") is True,
       f"I4. 点确定 → 写进配置（{_cfg.get('cache_keep_favorites')}）")
except Exception as e:  # noqa: BLE001
    skip(f"I. 设置页段无法运行（{e!r}）")
write_cfg({})

# ---------------------------------------------------------------- J 只在真实入口生效
print("\n[J] 退出清理只在真实入口生效（保护探针/开发机数据）", flush=True)
try:
    import main as MP                                              # noqa: E402

    ck(callable(getattr(MP, "_exit_sweep_enabled", None)),
       "J1. `main` 里有 `_exit_sweep_enabled()` 这道闸")
    ck(getattr(MP, "_REAL_APP", None) is False, "J2. 模块级 `_REAL_APP` 默认 False")
    ck(MP._exit_sweep_enabled() is False,
       "J3. 只是 `import main`（没走入口）→ 退出清理**不生效**")
    _msrc = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    ck("if _exit_sweep_enabled():" in _msrc and "sweep_expired()" in _msrc,
       "J4. `quit()` 用这道闸包着 `sweep_expired()`")
    ck("_REAL_APP = True" in _msrc, "J5. 真实入口 `main()` 会把它置 True")
except Exception as e:  # noqa: BLE001
    skip(f"J. main 段无法运行（{e!r}）")

# ---------------------------------------------------------------- 收尾
print("\n" + "=" * 88)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}", flush=True)
for m in FAIL:
    print("  FAIL  " + m, flush=True)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
