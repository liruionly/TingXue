# -*- coding: utf-8 -*-
r"""「音源优先级管理」对话框的离线回归网（§2026-09-23 用户提议；§8.180 加动作页签）。

全程**打桩**（不联网、不起桥接）：只验对话框本身 —— §8.180 的**三个动作页签**
（音乐源/歌词源/封面源，页内选平台，3×4=12 张表）、行按桥接给的**生效顺序**渲染、
标红行**整行变红**、↑/↓ 发出的顺序（**带 action**）、禁用/启用（源级）、检测回填、
「自动管理 ⇄ 手动管理」模式开关（含二次确认、右上角绿/红指示、自动模式下 ↑/↓ 不可用、
**三个动作各自独立**）、以及"探针只测取地址 → 非取址页灰掉"。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_src_priority_ui.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_prio_"), "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication, QPushButton            # noqa: E402

import core.lx_bridge as _lb                                       # noqa: E402

app = QApplication([])


def patch_yesno(value):
    """把「是/否」确认框打桩。

    ⚠ 必须打到**对话框实际用的那个类**上：`ui_frameless_msgbox` 与 `ui.ui_frameless_msgbox`
    是两个不同的模块/类对象（本项目有名的"双路导入"陷阱），只打其中一个会漏 ——
    第一版就漏了，结果真的弹出了模态框、探针挂死在那里。
    返回 `(还原函数, 命中的类副本数)`。
    """
    saved = []
    for name, mod in list(sys.modules.items()):
        if name.split(".")[-1] != "ui_frameless_msgbox":
            continue
        cls = getattr(mod, "FramelessMessageBox", None)
        if cls is None:
            continue
        saved.append((cls, cls.yes_no))
        cls.yes_no = staticmethod(lambda *a, **k: value)

    def restore():
        for cls, fn in saved:
            cls.yes_no = fn

    return restore, len(saved)


def pump(sec=0.3):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.02)


PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("音源优先级管理对话框（§2026-09-23）：打桩离线验证")
print("=" * 88)

# ---------------------------------------------------------------- 打桩：假快照 + 记录调用
CALLS = []


def _row(name, **kw):
    r = {"name": name, "manualRank": None, "disabled": False, "flagged": False,
         "flagInfo": None, "latencyMs": None, "cooledMs": 0, "qualitys": ["128k"]}
    r.update(kw)
    return r


SNAP = {
    "ok": True, "ts": 12345,
    "probe": {"kw": {"id": "400283071", "name": "爱情主演"}},
    "env": {"manualBonusMs": 900, "manualStepMs": 250,
            "sameUrlStrikes": 3, "cooldownMs": 300000},
    "platforms": {
        # kw 是"手动管理"（有手动顺序），wy/kg 是"自动管理"（无）—— 两种模式都要覆盖
        "kw": {"label": "酷我音乐", "manual": True, "rows": [
            _row("無名_公益源", manualRank=0, latencyMs=130),
            _row("坏源", flagged=True, flagInfo={"ids": ["1", "2"], "hits": 2}, latencyMs=90),
            _row("慢源", disabled=True, cooledMs=12000),
        ]},
        "wy": {"label": "网易云", "manual": False,
               "rows": [_row("A源", latencyMs=210), _row("B源")]},
        "tx": {"label": "QQ音乐", "manual": False, "rows": []},
        "kg": {"label": "酷狗音乐", "manual": False, "rows": [_row("C源", latencyMs=320)]},
    },
}
# §8.180：快照现在按**动作**各出一套；`platforms` 保留 = `byAction.url`（向后兼容）。
# 这里刻意让三个动作的"手动/自动"状态互不相同（url.kw 手动、lyric.wy 手动、pic 全自动），
# 才能验出"三张表各排各的"。
SNAP["byAction"] = {
    "url": SNAP["platforms"],
    "lyric": {
        "kw": {"label": "酷我音乐", "manual": False, "rows": [
            _row("L1", latencyMs=150), _row("L2", latencyMs=260)]},
        "wy": {"label": "网易云", "manual": True, "rows": [
            _row("N1", manualRank=0, latencyMs=180), _row("N2", latencyMs=310)]},
        "tx": {"label": "QQ音乐", "manual": False, "rows": []},
        "kg": {"label": "酷狗音乐", "manual": False, "rows": [_row("K1", latencyMs=90)]},
    },
    "pic": {
        "kw": {"label": "酷我音乐", "manual": False, "rows": [_row("P1", latencyMs=70)]},
        "wy": {"label": "网易云", "manual": False, "rows": []},
        "tx": {"label": "QQ音乐", "manual": False, "rows": []},
        "kg": {"label": "酷狗音乐", "manual": False, "rows": []},
    },
}
_orig = {n: getattr(_lb, n) for n in
         ("priority_state", "priority_set", "priority_reset", "priority_probe")}


def fake_state(port=_lb.DEFAULT_PORT):
    CALLS.append(("state", {}))
    return SNAP


def fake_set(platform, order=None, disable=None, clear_flags=False,
             clear_order=False, action="url", port=_lb.DEFAULT_PORT):
    CALLS.append(("set", {"platform": platform, "order": order,
                          "disable": disable, "clear_flags": clear_flags,
                          "clear_order": clear_order, "action": action}))
    return SNAP


def fake_reset(port=_lb.DEFAULT_PORT):
    CALLS.append(("reset", {}))
    return SNAP


def fake_probe(platform, source, port=_lb.DEFAULT_PORT):
    CALLS.append(("probe", {"platform": platform, "source": source}))
    return {"ok": True, "costMs": 42, "type": "128k", "url": "https://x/y.mp3",
            "target": {"id": "400283071", "name": "爱情主演"}, "flagged": False,
            "disabled": False}


_lb.priority_state = fake_state
_lb.priority_set = fake_set
_lb.priority_reset = fake_reset
_lb.priority_probe = fake_probe

try:
    from ui.ui_source_priority import SourcePriorityDialog  # noqa: E402

    print("\n[A] 结构（§8.180：三个**动作**页签，页内选平台）", flush=True)
    dlg = SourcePriorityDialog(parent=None, dark_mode=True)
    dlg.show()
    pump(0.8)
    ck(dlg._tabs.count() == 3, f"A1. 三个动作选项卡（实际 {dlg._tabs.count()}）")
    texts = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
    ck(texts == ["音乐源", "歌词源", "封面源"], f"A2. 选项卡文本与顺序正确 {texts}")
    ck(all(dlg._platform_combos[s].count() == 4 for s in ("url", "lyric", "pic")),
       "A2b. ★ 每个页签内都有 4 平台下拉")
    ck([dlg._platform_combos["url"].itemData(i) for i in range(4)] == ["kw", "wy", "tx", "kg"],
       "A2c. 下拉平台顺序与全项目口径一致（酷我→网易→QQ→酷狗）")
    ck(set(dlg._tab_of.keys()) == {(s, p) for s in ("url", "lyric", "pic")
                                   for p in ("kw", "wy", "tx", "kg")},
       f"A2d. ★ 3 × 4 = 12 张表都建好了（实际 {len(dlg._tab_of)}）")
    btns = [b.text() for b in dlg.findChildren(QPushButton)]
    for want in ("检测", "↑", "↓", "禁用", "检测全部", "重新判断标红", "刷新", "关闭"):
        ck(want in btns, f"A3. 按钮「{want}」在位")
    # 模式开关的文字随当前平台模式变（kw 在假快照里是手动管理 → 显示"使用自动管理"）
    ck(dlg.btn_mode.text() in ("使用手动管理", "使用自动管理"),
       f"A3b. 模式开关按钮在位（当前文字 {dlg.btn_mode.text()}）")
    ck("恢复自动排序" not in btns, "A3c. 旧的「恢复自动排序」已按用户要求撤掉")
    ck(any(c[0] == "state" for c in CALLS), "A4. 开窗即自动读了一次快照")

    print("\n[B] 行渲染（按桥接给的生效顺序）", flush=True)
    kw_rows = dlg._row_widgets
    K = lambda n: ("url", "kw", n)                       # noqa: E731  取址×酷我 那一页的行
    ck(K("無名_公益源") in kw_rows and K("坏源") in kw_rows,
       "B1. 音乐源·酷我页渲染出各行")
    order_shown = [r.get("name") for r in SNAP["platforms"]["kw"]["rows"]]
    ck(order_shown == ["無名_公益源", "坏源", "慢源"], f"B2. 顺序保持 {order_shown}")
    ck(kw_rows[K("無名_公益源")]["lat"].text() == "130ms",
       f"B3. 耗时显示实测值（{kw_rows[K('無名_公益源')]['lat'].text()}）")
    ck("标红" in kw_rows[K("坏源")]["state"].text(),
       f"B4. 标红行标出来了（{kw_rows[K('坏源')]['state'].text()}）")
    ck("禁用" in kw_rows[K("慢源")]["state"].text(),
       f"B5. 已禁用行标出来了（{kw_rows[K('慢源')]['state'].text()}）")
    ck("手动#1" == kw_rows[K("無名_公益源")]["manual"].text(),
       f"B6. 手动名次可见（{kw_rows[K('無名_公益源')]['manual'].text()}）")
    ck(not kw_rows[K("無名_公益源")]["up"].isEnabled()
       and not kw_rows[K("慢源")]["down"].isEnabled(),
       "B7. 首行的 ↑ 与末行的 ↓ 不可用（不越界）")
    # §2026-09-23（用户）：标红要**整行文字变红**，不只是状态列
    ck("#d9534f" in kw_rows[K("坏源")]["name"].styleSheet()
       and "#d9534f" in kw_rows[K("坏源")]["no"].styleSheet()
       and "#d9534f" in kw_rows[K("坏源")]["lat"].styleSheet()
       and "#d9534f" in kw_rows[K("坏源")]["state"].styleSheet(),
       "B7b. 标红行**整行**文字都是红的（序号/音源名/耗时/状态）")
    ck("#d9534f" not in kw_rows[K("無名_公益源")]["name"].styleSheet(),
       "B7c. 正常行不被染色")
    ck(dlg.lbl_status.text().startswith("音乐源·酷我音乐：手动管理"),
       f"B8. 状态行给出 动作·平台 + 模式 + 汇总（{dlg.lbl_status.text()[:38]!r}）")

    print("\n[C] ↑/↓ 发出新的手动顺序（带动作）", flush=True)
    CALLS.clear()
    dlg._move("url", "kw", 1, -1)          # 把第 2 行「坏源」上移
    pump(0.6)
    mv = [c for c in CALLS if c[0] == "set"]
    ck(len(mv) == 1 and mv[0][1]["order"] == ["坏源", "無名_公益源", "慢源"],
       f"C1. 上移 → 发出交换后的完整顺序（{mv[0][1]['order'] if mv else None}）")
    ck(mv and mv[0][1]["platform"] == "kw", "C2. 平台参数正确")
    ck(mv and mv[0][1]["action"] == "url",
       f"C2b. ★ 带 action=url（{mv[0][1]['action'] if mv else None}）")
    CALLS.clear()
    dlg._move("url", "kw", 0, -1)          # 已是第一位 → 不动
    pump(0.4)
    ck(not [c for c in CALLS if c[0] == "set"], "C3. 第一位再上移 → 不发请求（不越界）")

    print("\n[D] 禁用 / 启用（按平台，**源级**）", flush=True)
    CALLS.clear()
    dlg._disable("kw", "無名_公益源", True)
    pump(0.6)
    ds = [c for c in CALLS if c[0] == "set"]
    ck(ds and ds[0][1]["disable"] == {"name": "無名_公益源", "value": True},
       f"D1. 禁用发出 {ds[0][1]['disable'] if ds else None}")
    ck(ds and ds[0][1]["order"] is None, "D2. 只发禁用、不连带改顺序")
    ck(ds and ds[0][1]["action"] == "url",
       "D3. ★ 禁用不带动作语义（不传 action → 默认 url；三个页签共用一份禁用状态）")

    print("\n[E] 检测单个音源", flush=True)
    CALLS.clear()
    dlg._probe_one("url", "kw", "無名_公益源")
    pump(0.8)
    pr = [c for c in CALLS if c[0] == "probe"]
    ck(pr and pr[0][1] == {"platform": "kw", "source": "無名_公益源"},
       f"E1. 检测只针对这一个源（{pr[0][1] if pr else None}）")
    w = dlg._row_widgets[("url", "kw", "無名_公益源")]
    ck(w["lat"].text() == "42ms", f"E2. 检测结果回填耗时（{w['lat'].text()}）")
    ck("✓" in w["state"].text(), f"E3. 检测成功有 ✓（{w['state'].text()}）")
    ck(w["probe"].isEnabled(), "E4. 检测按钮已恢复可用")

    print("\n[F] 重新判断标红 / 模式开关（自动⇄手动）", flush=True)
    CALLS.clear()
    dlg._clear_flags("kw")
    pump(0.6)
    cf = [c for c in CALLS if c[0] == "set"]
    ck(cf and cf[0][1]["clear_flags"] is True and cf[0][1]["platform"] == "kw",
       "F1. 清标红带 clearFlags=True")
    CALLS.clear()
    restore, n_copy = patch_yesno(True)
    # 先确认"对话框实际用的那份"也打上了，否则不能点 —— 真弹出模态框会把探针挂死
    _dlg_cls = getattr(sys.modules.get(type(dlg).__module__), "FramelessMessageBox", None)
    ok_patch = bool(_dlg_cls is not None and _dlg_cls.yes_no(None, "", "") is True)
    ck(ok_patch, f"F0. 确认框打桩命中对话框实际用的那份（模块副本 {n_copy} 个）")
    try:
        if ok_patch:
            # url·kw 当前是"手动管理" → 点开关应"改用自动管理"（带 clearOrder）
            dlg._tabs.setCurrentIndex(0)          # 音乐源页签
            pump(0.2)
            dlg._toggle_mode()
            pump(0.6)
            tg = [c for c in CALLS if c[0] == "set"]
            ck(tg and tg[0][1]["platform"] == "kw" and tg[0][1]["clear_order"] is True
               and tg[0][1]["order"] is None and tg[0][1]["action"] == "url",
               f"F1b. 手动→自动：发 clearOrder + action=url、不带 order（{tg[0][1] if tg else None}）")
        else:
            ck(False, "F1b. 跳过：打桩没命中，点真确认框会挂住")
        restore()
        CALLS.clear()
        restore, _ = patch_yesno(False)
        if ok_patch:
            dlg._toggle_mode()
            pump(0.5)
            ck(not any(c[0] == "set" for c in CALLS), "F2. 确认框选「否」则不改模式")
        else:
            ck(False, "F2. 跳过：同上")
    finally:
        restore()

    print("\n[H] 模式指示 + 自动→手动（以当前生效顺序为起点）", flush=True)
    ck(dlg._mode_labels["url"].text().startswith("手动模式")
       and "#d9534f" in dlg._mode_labels["url"].styleSheet(),
       f"H1. 音乐源·酷我（手动）右上角红字（{dlg._mode_labels['url'].text()}）")
    # §8.180：同一页签**换平台**，指示要跟着换（wy 在该动作下是自动管理 → 应变绿）
    dlg._platform_combos["url"].setCurrentIndex(1)
    pump(0.2)
    ck(dlg._mode_labels["url"].text().startswith("自动模式")
       and "#3fa34d" in dlg._mode_labels["url"].styleSheet(),
       f"H2. ★ 页签内换平台（wy 自动）→ 指示变绿（{dlg._mode_labels['url'].text()}）")
    ck(dlg.btn_mode.text() == "使用手动管理",
       f"H3. 自动平台底部开关写「使用手动管理」（{dlg.btn_mode.text()}）")
    CALLS.clear()
    restore, _ = patch_yesno(True)
    try:
        dlg._toggle_mode()                # 自动 → 手动
        pump(0.6)
        tg2 = [c for c in CALLS if c[0] == "set"]
        ck(tg2 and tg2[0][1]["platform"] == "wy"
           and tg2[0][1]["order"] == ["A源", "B源"] and not tg2[0][1]["clear_order"],
           f"H4. 自动→手动：以当前生效顺序为起点写入手动顺序"
           f"（{tg2[0][1]['order'] if tg2 else None}）")
    finally:
        restore()
    ck(dlg._is_manual("url", "kw") is True and dlg._is_manual("url", "wy") is False,
       "H5. 同动作内不同平台的模式互相独立（kw 手动、wy 自动）")
    ck(dlg._is_manual("lyric", "kw") is False and dlg._is_manual("lyric", "wy") is True,
       "H5b. ★ **不同动作**的模式也互相独立（lyric·kw 自动、lyric·wy 手动）")
    w_auto = dlg._row_widgets[("url", "wy", "B源")]
    ck(not w_auto["up"].isEnabled() and not w_auto["down"].isEnabled(),
       "H6. 自动管理下 ↑/↓ 不可用（没有可调的东西）")
    CALLS.clear()
    dlg._move("url", "wy", 0, +1)                # 自动模式下硬调 → 不应发请求
    pump(0.4)
    ck(not [c for c in CALLS if c[0] == "set"], "H7. 自动模式下 _move 不生效")
    dlg._platform_combos["url"].setCurrentIndex(0)   # 复原到酷我
    pump(0.2)

    print("\n[G] 边界：空页 / 刷新按钮", flush=True)
    dlg._platform_combos["url"].setCurrentIndex(2)   # QQ音乐（url rows 为空）
    pump(0.2)
    ck(dlg._cur_platform() == "tx", f"G1. 当前平台跟随下拉（{dlg._cur_platform()}）")
    dlg._probe_all("tx")
    pump(0.4)
    ck("没有可检测" in dlg.lbl_status.text(),
       f"G2. 空平台点「检测全部」给出提示而不崩（{dlg.lbl_status.text()[:24]!r}）")
    CALLS.clear()
    dlg.refresh()
    pump(0.6)
    ck(any(c[0] == "state" for c in CALLS), "G3. 「刷新」重新读快照")
    dlg._platform_combos["url"].setCurrentIndex(0)
    pump(0.2)

    print("\n[K] §8.180「歌词源」「封面源」页签", flush=True)
    ck(dlg._tabs.tabText(1) == "歌词源" and dlg._tabs.tabText(2) == "封面源",
       "K1. 两个新页签就在「音乐源」右边")
    ck(("lyric", "kw", "L1") in dlg._row_widgets and ("pic", "kw", "P1") in dlg._row_widgets,
       "K2. ★ 歌词/封面两页各自渲染出自己的行（不是复用取址那张表）")
    dlg._tabs.setCurrentIndex(1)                    # 歌词源页签
    pump(0.2)
    ck(dlg._cur_scope() == "lyric", f"K3. 当前动作跟随页签（{dlg._cur_scope()}）")
    ck(dlg._cur_platform() == "kw", f"K4. 该页签默认平台仍是酷我（{dlg._cur_platform()}）")
    ck(dlg.lbl_status.text().startswith("歌词源·酷我音乐"),
       f"K5. 状态行写明动作（{dlg.lbl_status.text()[:26]!r}）")
    ck(dlg._mode_labels["lyric"].text().startswith("自动模式"),
       f"K6. ★ 歌词页的模式指示按「该页签选的平台」独立算（{dlg._mode_labels['lyric'].text()}）")
    CALLS.clear()
    dlg._move("lyric", "kw", 1, -1)                 # 该组是自动管理 → 不该发请求
    pump(0.4)
    ck(not [c for c in CALLS if c[0] == "set"], "K7. 歌词页自动管理下 ↑/↓ 不生效")
    ck(not dlg._row_widgets[("lyric", "kw", "L1")]["up"].isEnabled(),
       "K8. 歌词页的 ↑ 灰掉")
    # 探针只测"取地址" → 非取址页必须灰掉，免得用户拿它当"歌词检测"用
    ck(not dlg._row_widgets[("lyric", "kw", "L1")]["probe"].isEnabled()
       and not dlg._probe_all_btns["lyric"].isEnabled(),
       "K9. ★ 非取址页的「检测 / 检测全部」灰掉（探针只测取地址）")
    ck(dlg._row_widgets[("url", "kw", "無名_公益源")]["probe"].isEnabled()
       and dlg._probe_all_btns["url"].isEnabled(),
       "K10. 取址页的「检测 / 检测全部」照旧可用")
    ck(dlg._is_manual("url", "kw") and not dlg._is_manual("lyric", "kw"),
       "K11. ★ 同一平台（酷我）在取址页是手动、歌词页是自动 —— 两张表各自独立")

    dlg.close()
    pump(0.2)
finally:
    for n, f in _orig.items():
        setattr(_lb, n, f)

print("\n" + "=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
if FAIL:
    print("失败项：")
    for m in FAIL:
        print("  - " + m)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
