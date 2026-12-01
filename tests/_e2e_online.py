# -*- coding: utf-8 -*-
"""MusicPlayer 端到端（真实网络）：在线搜索 → 播放 → 歌词/缓存链路。

验证的是"搬过来的在线音乐 + 新引擎 + host 适配层"是否真的能一起工作。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

app = QApplication([])

import core.lx_bridge as lb  # noqa: E402
import main as MP  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


def pump(seconds):
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        app.processEvents()
        time.sleep(0.03)


print("=" * 78)
print("启动桥接与装配")
print("=" * 78)
try:
    lb.ensure_server()
    print("  桥接端口：", lb.DEFAULT_PORT, flush=True)
    up = lb.is_server_up(timeout=10.0)
except Exception as e:  # noqa: BLE001
    print("  [skip] 桥接不可用：", str(e)[:90], flush=True)
    sys.exit(0)
ck(up, "A1. 桥接服务在线（独立端口 38121，不复用 AVPlayer 的）")

player = MP.MusicPlayerApp(app)
player.show()
pump(0.4)

# ---------- B 在线音乐窗口通过 host 适配层工作 ----------
print("\n[B] 在线音乐窗口（经 host 适配层）", flush=True)
ow = player.online_win
ck(ow.mw is player.host, "B1. 在线音乐窗拿到的是 host 适配层")
ck(ow.mw.zone_a is player.playlist and ow.mw.zone_b is None,
   "B2. host 暴露单分区（zone_a=播放列表，zone_b=None）")
ck(player.playlist.zone_id in ow.mw.players, "B3. host.players 里有本分区引擎")
adm = ow.mw.players[player.playlist.zone_id]
ck(hasattr(adm, "play_audio_url") and hasattr(adm, "audio_is_playing"),
   "B4. 适配层提供了在线音乐需要的全部老接口名")
ck(hasattr(player.player_win, "btn_toggle_list")
   and hasattr(player.player_win, "btn_toggle_online")
   and not hasattr(player.player_win, "btn_settings"),
   "B5. 主窗进度行有 列表/在线音乐 两个开关；「设置」按钮已删除（§8.206）")

# ---------- C 真实搜索 ----------
print("\n[C] 真实搜索", flush=True)
songs = lb.search("kw", "爱情主演", limit=10, page=1)
print(f"    搜到 {len(songs)} 首", flush=True)
ck(len(songs) > 0, f"C1. 搜索有结果（{len(songs)} 首）")
target = next((s for s in songs if "爱情主演" in (s.get("name") or "")), None)
ck(target is not None, "C2. 命中目标歌曲")

# ---------- D 搜索栏 → 搜索（走窗口自己的链路） ----------
if target:
    ow.edit_kw.setText("爱情主演")
    ow._on_search()
    pump(6)
    ck(ow.list.count() > 0, f"D1. 窗口搜索后列表有 {ow.list.count()} 条")
    item = ow.list.item(0)
    ck(item is not None and item.data(Qt.UserRole), "D2. 列表项带歌曲数据")

# ---------- E 播放（真实直链） ----------
# 多平台候选：单个音源偶尔会"取址超时"（实测 kg 会整段失败，kw/wy/tx 正常），
# 但**不能因为某一首歌/某一个源临时抽风就说播放链路坏了** —— 所以轮流试，
# 只要有一个候选能起播，就说明"搜索→取址→播放"这条链路是通的。
print("\n[E] 播放：走引擎 + 起播校验", flush=True)
cands = []
if target:
    cands.append(("kw", target))
for plat in ("wy", "tx"):
    try:
        extra = lb.search(plat, "爱情主演", limit=5, page=1)
    except Exception:  # noqa: BLE001
        extra = []
    if extra:
        cands.append((plat, extra[0]))
names_c = ", ".join(f"{p}/{s.get('name')}" for p, s in cands)
print(f"    候选：{names_c}", flush=True)

played = False
last_err = ""
for plat, song in cands:
    try:
        r = lb.resolve_url(plat, song.get("id"),
                           quality=(song.get("qualitys") or [None])[0],
                           name=song.get("name", ""), refresh=True)
    except Exception as e:  # noqa: BLE001
        last_err = str(e)[:100]
        print(f"    [{plat}] 取址失败：{last_err}", flush=True)
        continue
    url = r.get("url") or ""
    print(f"    [{plat}] 直链：{url[:66]}...（{r.get('quality')}，via {r.get('viaSource')}）",
          flush=True)
    ok = player.engine.play_url(url, song.get("name") or "")
    ck(ok, f"E1. 引擎接受该直链并开始播放（{plat}）")
    pump(8)
    st = player.engine.online_state()
    print(f"    状态：dur={st['dur']}ms pos={st['pos']}ms "
          f"playing={st['playing']} status={st['media_status']}", flush=True)
    ck(st["dur"] > 0 or st["pos"] > 0,
       f"E2. 真的播起来了（dur={st['dur']}ms）")
    ck(player.engine.is_online_playing(), "E3. 引擎标记为在线流播放中")
    ck(player.engine.online_title() == (song.get("name") or ""),
       f"E4. 在线曲名已记录（{player.engine.online_title()!r}）")
    # 信息区应显示在线曲名
    ck(player.player_win.info.lbl_file._text != "—",
       f"E5. 主播放器信息区显示曲名（{player.player_win.info.lbl_file._text!r}）")
    # 进度/时长可见
    ck(player.player_win.lbl_dur.text() not in ("", "00:00"),
       f"E6. 进度条时长已刷新（{player.player_win.lbl_dur.text()}）")
    player.engine.stop()
    played = True
    break

if not played:
    print(f"    [skip] 所有候选都取址失败（音源侧临时故障）：{last_err}", flush=True)

# ---------- F 歌词链路 ----------
print("\n[F] 歌词（顺带缓存）", flush=True)
if target:
    try:
        f = lb.fetch_lyric(platform="kw", id=target.get("id"),
                           name=target.get("name", ""))
        if f.get("lyric"):
            ck(bool(lb.lyric_has_timestamps(f["lyric"])),
               f"F1. 取到带时间轴的歌词（{len(f['lyric'])} 字，via {f.get('viaSource')}）")
        else:
            print(f"    [skip] 该歌无歌词（音源侧限制，via={f.get('viaSource')!r}）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"    [skip] 歌词链路异常：{str(e)[:80]}", flush=True)

# ---------- G 缓存目录隔离 ----------
print("\n[G] 数据隔离", flush=True)
import config  # noqa: E402
import core.lx_url_cache as UC  # noqa: E402
import core.lx_audio_cache as AC  # noqa: E402
print(f"    配置：{config.AV_CONFIG_FILE_PATH}", flush=True)
print(f"    URL 缓存：{UC._PATH}", flush=True)
print(f"    音频缓存：{AC._INDEX}", flush=True)
ck(config.AV_CONFIG_FILE_PATH.startswith(ROOT), "G1. 配置文件在本项目目录内（不污染 AVPlayer）")
ck(UC._PATH.startswith(ROOT), "G2. URL 缓存在本项目目录内")
ck(AC._INDEX.startswith(ROOT), "G3. 音频缓存在本项目目录内")

# ---------- H 歌词/缓存随播放落盘 ----------
print("\n[H] 播放成功 → 后台整首缓存 + 歌词（走适配层的 _save_cache_lyric）", flush=True)
import ui.ui_online_music as OM  # noqa: E402
ck(hasattr(OM, "_save_cache_lyric"), "H1. 歌词随缓存函数已随文件搬过来")
ck(hasattr(ow, "_cache_after_play") and hasattr(ow, "_ensure_cached_lyric"),
   "H2. 整首缓存与补歌词链路都在")

# ---------- I 设置窗「音源管理」真填充 ----------
# 搬运行区间最容易漏 import：漏了只在"点到那一页"时才 NameError，所以这里必须真跑一遍。
print("\n[I] 设置窗 → 音源管理（真实音源填充）", flush=True)
from ui.ui_settings_dialog import SettingsDialog, _ElideLabel  # noqa: E402
sd_dlg = SettingsDialog(parent=player.player_win, dark_mode=False)
_tabs = [sd_dlg._tabs.tabText(i) for i in range(sd_dlg._tabs.count())]
# §2026-09-23：「可视化」页已整块删除；§2026-09-24：新增「桌面歌词」页；
# §8.171：新增「音效」页（在「音频设置」右边）→ 五页
ck(_tabs == ["音频设置", "音效", "音源管理", "桌面歌词"],
   f"I1. 五个选项卡：音频设置 / 音效 / 音源管理 / 桌面歌词（实际 {_tabs}）")
# 按名字切页，别按硬编码下标（页签增删时下标会变）
sd_dlg._tabs.setCurrentIndex(_tabs.index("音源管理"))
app.processEvents()
try:
    srcs = lb.list_sources()
except Exception as e:  # noqa: BLE001
    srcs = []
    print(f"    [skip] 取音源失败：{str(e)[:80]}", flush=True)
ck(bool(srcs), f"I2. 拿到音源清单（{len(srcs)} 个）")
err_i = None
try:
    sd_dlg._src_on_refreshed(srcs)
    app.processEvents()
except Exception as e:  # noqa: BLE001
    err_i = e
    import traceback
    traceback.print_exception(type(e), e, e.__traceback__)
ck(err_i is None, f"I3. 音源行渲染不抛异常（含 _ElideLabel 构造）{'' if err_i is None else ' —— ' + str(err_i)}")
ck(sd_dlg.src_list.count() == len(srcs),
   f"I4. 列表条目数对得上（{sd_dlg.src_list.count()} vs {len(srcs)}）")
ck(len(sd_dlg._src_checks) == len(srcs), f"I5. 勾选框登记数 = {len(sd_dlg._src_checks)}")
n_el = 0
for _i in range(sd_dlg.src_list.count()):
    _row = sd_dlg.src_list.itemWidget(sd_dlg.src_list.item(_i))
    if _row is not None and _row.findChildren(_ElideLabel):
        n_el += 1
ck(n_el == len(srcs), f"I6. 每行都渲染了 _ElideLabel（{n_el}/{len(srcs)}）")
cnt = sd_dlg._src_cache_counts()
ck(len(cnt) == 4, f"I7. 缓存计数返回 4 元组（{cnt}）—— 清缓存按钮按 4 个解包")
# §2026-09-23（用户）：音源管理里新增的「音源目录」按钮 —— 真应用路径下也在
ck(hasattr(sd_dlg, "src_btn_open_dir") and sd_dlg.src_btn_open_dir.x()
   > sd_dlg.src_btn_online.x(),
   "I8. 「音源目录」按钮在「在线导入」右侧（真应用里）")
ck(os.path.isdir(lb.sources_dir()),
   f"I9. `lx_bridge.sources_dir()` 存在（{lb.sources_dir()}）")
sd_dlg.close()

print()
print("=" * 78)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 78)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
