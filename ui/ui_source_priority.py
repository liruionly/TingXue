# -*- coding: utf-8 -*-
"""「音源优先级管理」对话框（§2026-09-23 用户提议；§8.180 加「歌词源 / 封面源」）。

**三个动作页签**：音乐源（取址）/ 歌词源 / 封面源；每个页签内再用一个「平台」下拉
在酷我 / 网易 / 腾讯 / 酷狗之间切（§8.180 用户："在「音源优先级管理」里加入「歌词源」和
「封面源」选项卡，把这两项也加入进来。"）。

⚠ **为什么页签按动作、平台做下拉**：排序表本身就是"动作 × 平台"的二维表
（桥接侧 `order` 的形状就是 `{动作: {平台: [音源名…]}}`）—— 一维做页签、另一维做下拉，
3 × 4 = 12 张表各归各位，不会混。反过来"平台做页签、动作做下拉"也行，但取址是主用途，
把最常用的那维放在页签上更顺手。

每个 动作×平台 页里是该组音源的**生效顺序**列表 —— 顺序由桥接用**与实链路完全同一口径**
算出来，这里不做第二套算法，所以你看到的就是"实际会按什么顺序试"。每行可做三件事：

  · **检测**：只用这一个源解析"该平台固定的探针歌"（与初评同一首），回显 ✓ 与耗时；
    ⚠ 探针测的**只有"取地址"**，所以这个按钮只在「音乐源」页签可用，别的页签灰掉并说明；
  · **↑ / ↓**：调**该动作**的手动顺序；
  · **禁用 / 启用**：**按平台**禁用（该平台连兜底都不再尝试它）——
    ⚠ 禁用是**源级**开关，三个动作页签**共用**同一份状态（否则同一个源会有三份互相矛盾的开关）。

⚠ 两条口径（用户定，别改）：
  1. **手动顺序是加权，不是硬覆盖** —— 用户原话："手动只做加权啊，以后失效或者延迟大了
     可以自动用其他的替换" 。所以某个源冷却了、或明显比别人慢，自动仍会把它换下去；
     每行左侧会写"手动#n"，让你看得出"我排过它"（即使当时生效顺序不是它打头）。
  2. **标红**（同址源：同一音源对不同歌曲返回**同一条直链**，就是"所有歌都变成同一首"那种）
     只**降级垫底**、**不自动禁用**，且**不受加权抬升** —— 由你决定要不要禁用，
     旁边另有「重新判断标红」把它清掉重算。

§2026-09-23（用户）"手动/自动"的概念重做：
  · 原先底部那个「恢复自动排序」按钮**概念错了** —— 手动不是"另一套排序"，而是**对自动排序的
    补充**（加权）。所以它改成一个**模式开关**：「使用自动管理 / 使用手动管理」，点击需二次确认；
  · 每个 动作×平台 **各自**有模式（互不影响），列表右上角有一行指示文本：**自动模式（绿）/
    手动模式（红）**；
  · **自动模式**下 ↑/↓ 不可用（你没有可调的东西）；切到**手动模式**时会以"当前生效顺序"为
    起点，之后你的调整才作为加权生效；
  · 「标注」的标红行是**整行文字变红**，不只是状态列。
"""
import threading

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTabWidget, QWidget,
    QSizePolicy, QScrollArea, QComboBox, QStackedWidget,
)

from ui_frameless_dialog import FramelessDialog
from ui_frameless_msgbox import FramelessMessageBox
# AUD-135：单行省略标签统一到公共控件
try:
    from ui_elide_label import ElideLabel
except ImportError:  # pragma: no cover
    from ui.ui_elide_label import ElideLabel

# 平台显示顺序（与在线音乐下拉一致的口径：用户在酷我用得多）
PLATFORM_ORDER = ["kw", "wy", "tx", "kg"]
PLATFORM_LABELS = {"kw": "酷我音乐", "wy": "网易云", "tx": "QQ音乐", "kg": "酷狗音乐"}

# §8.180：动作显示顺序 + 标签。**动作码必须与桥接的 SRC_ACTIONS 一致**（url/lyric/pic）。
ACTION_ORDER = ["url", "lyric", "pic"]
ACTION_LABELS = {"url": "音乐源", "lyric": "歌词源", "pic": "封面源"}


class _ElideLabel(ElideLabel):
    """超长音源名自动省略（完整名放 tooltip），避免把行撑宽。"""

    def __init__(self, text="", parent=None, mode=Qt.ElideRight):
        super().__init__(text, parent, mode, tooltip=True)


class SourcePriorityDialog(FramelessDialog):
    """音源优先级管理窗。数据都从桥接取（`/priority`），动作也发给桥接，本地不留状态。"""

    data_ready = Signal(object)      # 快照（GET /priority）
    op_done = Signal(object)         # 排序/禁用/恢复自动/清标红 的返回快照
    probe_done = Signal(object)      # 单源检测结果
    op_failed = Signal(str)

    def __init__(self, parent=None, dark_mode=True):
        super().__init__(parent, title="音源优先级管理", min_width=720, min_height=470,
                         geometry_key="src_priority", default_size=(780, 580),
                         show_pin=False)
        self.dark_mode = bool(dark_mode)
        self._snap = None            # 最近一次快照
        # §8.180：三张表都是"动作 × 平台"两维的，所以下面这些映射的键统一是 (动作, 平台…)
        self._tab_of = {}            # (动作, 平台) → 该页的滚动容器布局
        self._row_widgets = {}       # (动作, 平台, 音源名) → 行上的控件（便于局部更新）
        self._mode_labels = {}       # 动作 → 右上角"自动模式/手动模式"指示标签（跟随该页选的平台）
        self._platform_combos = {}   # 动作 → 平台下拉
        self._platform_stacks = {}   # 动作 → QStackedWidget（每个平台一页，切下拉即切页）
        self._probe_all_btns = {}    # 动作 → 「检测全部」按钮
        self._busy = False           # 变更操作串行化（检测可并发）
        self.data_ready.connect(self._on_data)
        self.op_done.connect(self._on_data)
        self.probe_done.connect(self._on_probe)
        self.op_failed.connect(self._on_failed)

        # ⚠ QLabel 不渲染 Markdown（本项目踩过的坑），所以别写 **粗体**。
        tip = QLabel("顺序 = 实际生效顺序（桥接按同一口径算的，不是第二套算法）。"
                     "手动排序只是对自动排序的补充（加权）：某个源失效或明显变慢时仍会自动换别人；"
                     "标红（同址源：不同歌曲返回同一条直链）永远垫底、不受加权抬升。"
                     "三个动作（音乐源 / 歌词源 / 封面源）各自排序、互不影响；"
                     "「禁用」是源级开关，三个动作共用。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#8a8a92; font-size:12px;")
        self.content_layout.addWidget(tip)

        self._tabs = QTabWidget()
        for scope in ACTION_ORDER:
            self._tabs.addTab(self._build_action_tab(scope), ACTION_LABELS[scope])
        self.content_layout.addWidget(self._tabs, 1)
        # 切页要同步底部开关的文字与右上角指示（模式是**按 动作×平台** 的）
        self._tabs.currentChanged.connect(self._on_tab_changed)

        self.lbl_status = QLabel("正在读取…")
        self.lbl_status.setStyleSheet("color:#8a8a92; font-size:12px;")
        self.content_layout.addWidget(self.lbl_status)

        br = QHBoxLayout()
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh)
        br.addWidget(self.btn_refresh)
        br.addStretch(1)
        # §2026-09-23（用户）：原来的「恢复自动排序」概念不对（手动只是自动的补充），
        # 换成一个**模式开关**；文字随当前平台模式切换，点击要二次确认。
        self.btn_mode = QPushButton("使用手动管理")
        self.btn_mode.setCursor(Qt.PointingHandCursor)
        self.btn_mode.clicked.connect(self._toggle_mode)
        br.addWidget(self.btn_mode)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setMinimumWidth(84)
        self.btn_close.clicked.connect(self.reject)
        br.addWidget(self.btn_close)
        self.content_layout.addLayout(br)

        self._finalize_frameless()
        QTimer.singleShot(0, self.refresh)

    # ------------------------------------------------------------ 建页（§8.180）
    def _build_action_tab(self, scope):
        """一个**动作**页签：顶部「平台」下拉 + 检测/标红按钮 + 模式指示；下方是**按平台切页**的列表。

        用 `QStackedWidget` 而不是"切下拉就重建控件"：12 张表的行控件都常驻（切页只是换显隐），
        这样局部更新（`_on_probe` 改某一行）不会因为切来切去而打到已销毁的控件上。
        """
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        bar = QHBoxLayout()
        lbl = QLabel("平台：")
        lbl.setStyleSheet("color:#8a8a92; font-size:12px;")
        bar.addWidget(lbl)
        combo = QComboBox()
        combo.setCursor(Qt.PointingHandCursor)
        for p in PLATFORM_ORDER:
            combo.addItem(PLATFORM_LABELS[p], p)
        combo.currentIndexChanged.connect(lambda _i, sc=scope: self._on_platform_changed(sc))
        bar.addWidget(combo)
        self._platform_combos[scope] = combo

        b_all = QPushButton("检测全部")
        b_all.setCursor(Qt.PointingHandCursor)
        if scope == "url":
            b_all.setToolTip("只用该平台的探针歌，把这一列音源逐个检测一遍"
                             "（受限流约束，约每首 24 次，跑完一轮后需要等一会儿）")
            b_all.clicked.connect(lambda _=False, sc=scope: self._probe_all(self._cur_platform(sc)))
        else:
            # 探针只测"取地址"能力 —— 在别的动作页签里点它会得到不相关的结论，所以直接灰掉
            b_all.setEnabled(False)
            b_all.setToolTip("探针只测「取地址」能力，所以只在「音乐源」页签可用")
        bar.addWidget(b_all)
        self._probe_all_btns[scope] = b_all

        b_clear = QPushButton("重新判断标红")
        b_clear.setToolTip("清掉该平台的\"标红\"与同址计数，让桥接重新开始观察"
                           "（标红是源级标记，三个动作共用）")
        b_clear.setCursor(Qt.PointingHandCursor)
        b_clear.clicked.connect(lambda _=False, sc=scope: self._clear_flags(self._cur_platform(sc)))
        bar.addWidget(b_clear)
        bar.addStretch(1)

        # §2026-09-23（用户）列表右上角的模式指示：自动=绿字、手动=红字
        lab_mode = QLabel("")
        lab_mode.setStyleSheet("font-size:12px; font-weight:bold;")
        bar.addWidget(lab_mode)
        self._mode_labels[scope] = lab_mode
        lay.addLayout(bar)

        stack = QStackedWidget()
        stack.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        for p in PLATFORM_ORDER:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.NoFrame)
            inner = QWidget()
            inner_lay = QVBoxLayout(inner)
            inner_lay.setContentsMargins(0, 0, 6, 0)
            inner_lay.setSpacing(2)
            inner_lay.addStretch(1)
            scroll.setWidget(inner)
            stack.addWidget(scroll)
            self._tab_of[(scope, p)] = inner_lay
        lay.addWidget(stack, 1)
        self._platform_stacks[scope] = stack
        return page

    # ------------------------------------------------------------ 取数与整体刷新
    def refresh(self):
        """重新读一次快照（后台线程，避免桥接卡住界面）。"""
        if self._busy:
            return
        self._set_status("正在读取…")

        def work():
            try:
                import core.lx_bridge as lxbridge
                self.data_ready.emit(lxbridge.priority_state())
            except Exception as e:                      # noqa: BLE001
                self.op_failed.emit(f"读取失败：{e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_data(self, snap):
        if not isinstance(snap, dict) or not snap.get("ok"):
            self._set_status(f"读取失败：{snap}")
            return
        self._snap = snap
        cur = self._tabs.currentIndex()
        for scope in ACTION_ORDER:
            for p in PLATFORM_ORDER:
                self._fill_page(scope, p)
        self._tabs.setCurrentIndex(max(0, min(cur, self._tabs.count() - 1)))
        self._sync_mode_ui()
        self._sync_status()

    # ------------------------------------------------------------ 取行（§8.180）
    def _rows(self, scope, platform):
        """取某个 动作×平台 的行。

        优先用新快照的 `byAction`；**老桥接**（或还没更新的进程）只有 `platforms`(=取址口径)，
        这时只在 url 下回退，其余动作返回空 —— 宁可显示"暂无"，也不要拿取址的数冒充歌词的。
        """
        snap = self._snap or {}
        by = (snap.get("byAction") or {}).get(scope) or {}
        if by:
            return (by.get(platform) or {}).get("rows") or []
        if scope == "url":
            return ((snap.get("platforms") or {}).get(platform) or {}).get("rows") or []
        return []

    def _fill_page(self, scope, platform):
        lay = self._tab_of.get((scope, platform))
        if lay is None:
            return
        while lay.count() > 1:                          # 保留末尾的 stretch
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        # 旧行已被 deleteLater 回收，字典里的引用要一起丢掉（否则会碰到已销毁的控件）
        for k in [k for k in self._row_widgets if k[0] == scope and k[1] == platform]:
            self._row_widgets.pop(k, None)
        rows = self._rows(scope, platform)
        if not rows:
            lab = QLabel(f"（{ACTION_LABELS[scope]} × {PLATFORM_LABELS.get(platform, platform)} "
                         "暂无可用音源：可能还在加载，或音源管理里没勾选）")
            lab.setStyleSheet("color:#8a8a92; font-size:12px;")
            lay.insertWidget(lay.count() - 1, lab)
            return
        for i, r in enumerate(rows):
            w = self._make_row(scope, platform, i, r, len(rows))
            lay.insertWidget(lay.count() - 1, w)

    def _sync_status(self):
        """底部状态行：只报**当前看到的这一页**（动作 × 平台）。"""
        scope, pl = self._cur_scope(), self._cur_platform()
        rows = self._rows(scope, pl)
        n_manual = sum(1 for r in rows if r.get("manualRank") is not None)
        n_flag = sum(1 for r in rows if r.get("flagged"))
        probe = ((self._snap or {}).get("probe") or {}).get(pl, {})
        extra = f"　探针歌：《{probe.get('name')}》" if probe.get("name") else ""
        mode = "手动管理" if self._is_manual(scope, pl) else "自动管理"
        self._set_status(f"{ACTION_LABELS[scope]}·{PLATFORM_LABELS.get(pl, pl)}：{mode}｜"
                         f"手动排序 {n_manual} 个音源、标红 {n_flag} 个{extra}")

    def _make_row(self, scope, platform, idx, r, total):
        name = r.get("name") or ""
        act = ACTION_LABELS.get(scope, scope)
        manual_mode = self._is_manual(scope, platform)  # 自动管理下 ↑/↓ 不可用（没有可调的东西）
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(2, 1, 2, 1)
        h.setSpacing(6)

        lab_no = QLabel(f"{idx + 1}.")
        lab_no.setFixedWidth(24)
        lab_no.setStyleSheet("color:#8a8a92; font-size:12px;")
        h.addWidget(lab_no)

        mr = r.get("manualRank")
        lab_manual = QLabel("" if mr is None else f"手动#{mr + 1}")
        lab_manual.setFixedWidth(48)
        lab_manual.setToolTip(f"你为「{act}」手动排过的名次（加权）。名次比这靠前的源足够快时仍会排在前面。")
        lab_manual.setStyleSheet("color:#4f9cf7; font-size:11px;")
        h.addWidget(lab_manual)

        lab_name = _ElideLabel(name)
        lab_name.setMinimumWidth(150)
        h.addWidget(lab_name, 1)

        lab_lat = QLabel("—")
        lab_lat.setFixedWidth(66)
        lab_lat.setStyleSheet("color:#8a8a92; font-size:12px;")
        h.addWidget(lab_lat)

        lab_state = QLabel("")
        lab_state.setFixedWidth(96)
        lab_state.setStyleSheet("font-size:12px;")
        h.addWidget(lab_state)

        b_probe = QPushButton("检测")
        b_probe.setFixedWidth(52)
        b_probe.setCursor(Qt.PointingHandCursor)
        if scope == "url":
            b_probe.setToolTip(f"只用「{name}」解析该平台探针歌，看它到底行不行、多快")
            b_probe.clicked.connect(lambda _=False, sc=scope, pl=platform, n=name:
                                    self._probe_one(sc, pl, n))
        else:
            # 探针只测"取地址" —— 在歌词/封面页里点它会得到不相关的结论，灰掉并说明
            b_probe.setEnabled(False)
            b_probe.setToolTip("探针只测「取地址」能力；要检测这个源请到「音乐源」页签")
        h.addWidget(b_probe)

        b_up = QPushButton("↑")
        b_up.setFixedWidth(30)
        b_up.setCursor(Qt.PointingHandCursor)
        b_up.setToolTip(("上移一位（手动加权，只影响「%s」）" % act) if manual_mode
                        else "当前是自动管理，↑/↓ 不可用；先点底部「使用手动管理」")
        b_up.setEnabled(manual_mode and idx > 0)
        b_up.clicked.connect(lambda _=False, sc=scope, pl=platform, i=idx:
                             self._move(sc, pl, i, -1))
        h.addWidget(b_up)

        b_dn = QPushButton("↓")
        b_dn.setFixedWidth(30)
        b_dn.setCursor(Qt.PointingHandCursor)
        b_dn.setToolTip(("下移一位（手动加权，只影响「%s」）" % act) if manual_mode
                        else "当前是自动管理，↑/↓ 不可用；先点底部「使用手动管理」")
        b_dn.setEnabled(manual_mode and idx < total - 1)
        b_dn.clicked.connect(lambda _=False, sc=scope, pl=platform, i=idx:
                             self._move(sc, pl, i, +1))
        h.addWidget(b_dn)

        b_dis = QPushButton("启用" if r.get("disabled") else "禁用")
        b_dis.setFixedWidth(52)
        b_dis.setCursor(Qt.PointingHandCursor)
        b_dis.setToolTip("按平台禁用：该平台连兜底都不再尝试它（其他平台不受影响）。\n"
                         "⚠ 这是**源级**开关，音乐源/歌词源/封面源三个页签共用同一状态。")
        b_dis.clicked.connect(lambda _=False, pl=platform, n=name, v=not r.get("disabled"):
                              self._disable(pl, n, v))
        h.addWidget(b_dis)

        self._row_widgets[(scope, platform, name)] = {
            "no": lab_no, "name": lab_name,
            "lat": lab_lat, "state": lab_state, "manual": lab_manual,
            "up": b_up, "down": b_dn, "probe": b_probe, "disable": b_dis,
        }
        self._set_row_state(scope, platform, name, r)
        return row

    def _set_row_state(self, scope, platform, name, r, extra=""):
        w = self._row_widgets.get((scope, platform, name))
        if not w:
            return
        lat = r.get("latencyMs")
        w["lat"].setText(f"{lat}ms" if isinstance(lat, (int, float)) else "—")
        parts, color = [], "#8a8a92"
        if r.get("flagged"):
            fi = r.get("flagInfo") or {}
            ids = fi.get("ids") or []
            parts.append("标红·同址")
            color = "#d9534f"
            w["state"].setToolTip(
                f"同一音源对 {len(ids)} 首不同歌曲返回了同一条直链（歌曲 ID：{'、'.join(map(str, ids[:6]))}），"
                "会导致点哪首歌都播同一首。已降级垫底、不受手动加权抬升；"
                "确认它是坏源就点右侧「禁用」。")
        elif r.get("disabled"):
            parts.append("已禁用")
            color = "#8a8a92"
        elif r.get("cooledMs"):
            parts.append(f"冷却 {int(r['cooledMs'] / 1000)}s")
            color = "#e0a030"
        else:
            parts.append("正常")
        if extra:
            parts.append(extra)
        w["state"].setText("　".join(parts))
        # §2026-09-23（用户）："标红"要真的**把这一行字变成红色**，不只是状态列。
        self._paint_row(w, "#d9534f" if r.get("flagged") else None)
        w["state"].setStyleSheet(f"color:{color}; font-size:12px;")

    # 各行文字的默认配色（`_paint_row` 恢复时用）
    _ROW_DEFAULT_QSS = {
        "no": "color:#8a8a92; font-size:12px;",
        "manual": "color:#4f9cf7; font-size:11px;",
        "name": "",                                  # 跟随主题
        "lat": "color:#8a8a92; font-size:12px;",
    }

    def _paint_row(self, w, color=None):
        """整行文字染成同一色（标红用）；`color=None` 恢复各列默认配色。"""
        for key, default in self._ROW_DEFAULT_QSS.items():
            lab = w.get(key)
            if lab is None:
                continue
            lab.setStyleSheet(default if color is None else f"color:{color}; font-size:12px;")

    # ------------------------------------------------------------ 动作
    def _cur_scope(self):
        """当前页签对应的动作（url/lyric/pic）。"""
        i = self._tabs.currentIndex()
        return ACTION_ORDER[i] if 0 <= i < len(ACTION_ORDER) else "url"

    def _cur_platform(self, scope=None):
        """该动作页签当前选中的平台（不传 scope 就用当前页签）。"""
        scope = scope or self._cur_scope()
        c = self._platform_combos.get(scope)
        pl = c.currentData() if c is not None else None
        return pl if pl in PLATFORM_ORDER else PLATFORM_ORDER[0]

    def _row_order(self, scope, platform):
        return [r.get("name") for r in self._rows(scope, platform)]

    def _move(self, scope, platform, idx, delta):
        if not self._is_manual(scope, platform):
            self._set_status("当前是自动管理，先点底部「使用手动管理」再调顺序")
            return
        order = self._row_order(scope, platform)
        j = idx + delta
        if not (0 <= idx < len(order) and 0 <= j < len(order)):
            return
        order[idx], order[j] = order[j], order[idx]
        self._post(lambda lb, o=order: lb.priority_set(platform, order=o, action=scope))

    def _disable(self, platform, name, value):
        # ⚠ 不带 action：禁用是**源级**开关，三个动作页签共用（见模块头说明）
        self._post(lambda lb: lb.priority_set(platform, disable={"name": name, "value": value}),
                   note=("已禁用" if value else "已启用") + f" {name}"
                        f"（{PLATFORM_LABELS[platform]}，取址/歌词/封面共用）")

    def _clear_flags(self, platform):
        self._post(lambda lb: lb.priority_set(platform, clear_flags=True),
                   note=f"已重新开始判断标红：{PLATFORM_LABELS[platform]}")

    # ------------------------------------------------------------ §2026-09-23 模式开关
    def _is_manual(self, scope, platform):
        """该 动作×平台 当前是否"手动管理"（存在手动顺序 → 加权生效）。"""
        snap = self._snap or {}
        by = (snap.get("byAction") or {}).get(scope) or {}
        if by:
            return bool((by.get(platform) or {}).get("manual"))
        if scope == "url":      # 老快照兜底：只有 platforms(=取址口径)
            return bool(((snap.get("platforms") or {}).get(platform) or {}).get("manual"))
        return False

    def _on_tab_changed(self, _idx):
        self._sync_mode_ui()
        self._sync_status()

    def _on_platform_changed(self, scope):
        """下拉换平台 = 换堆叠页。"""
        st = self._platform_stacks.get(scope)
        if st is not None:
            st.setCurrentIndex(self._platform_combos[scope].currentIndex())
        self._sync_mode_ui()
        if scope == self._cur_scope():
            self._sync_status()

    def _sync_mode_ui(self):
        """刷新各动作页签右上角的模式指示 + 底部开关（模式是**按 动作×平台** 的）。

        标签挂在页签上（一个页签一个），但内容跟随**该页签当前选的平台** ——
        所以这里要按"每个页签自己的平台"分别算，不能只看当前页签。
        """
        for scope in ACTION_ORDER:
            pl = self._cur_platform(scope)
            manual = self._is_manual(scope, pl)
            lab = self._mode_labels.get(scope)
            if lab is not None:
                lab.setText(("手动模式" if manual else "自动模式")
                            + f"（{ACTION_LABELS[scope]}·{PLATFORM_LABELS.get(pl, pl)}）")
                lab.setStyleSheet("font-size:12px; font-weight:bold; color:%s;"
                                  % ("#d9534f" if manual else "#3fa34d"))
        scope, pl = self._cur_scope(), self._cur_platform()
        manual = self._is_manual(scope, pl)
        self.btn_mode.setText("使用自动管理" if manual else "使用手动管理")
        self.btn_mode.setToolTip(
            f"当前「{ACTION_LABELS[scope]}·{PLATFORM_LABELS.get(pl, pl)}」是手动管理："
            "点它可以撤销这组手动顺序、回到完全自动的判断"
            if manual else
            f"当前「{ACTION_LABELS[scope]}·{PLATFORM_LABELS.get(pl, pl)}」是自动管理："
            "点它可以开启手动管理（以当前生效顺序为起点，之后 ↑/↓ 才生效）")

    def _toggle_mode(self):
        """自动 ⇄ 手动（**按 动作×平台**；改动前二次确认）。"""
        scope, pl = self._cur_scope(), self._cur_platform()
        what = f"{ACTION_LABELS[scope]}·{PLATFORM_LABELS.get(pl, pl)}"
        if self._is_manual(scope, pl):
            if not FramelessMessageBox.yes_no(
                    self, "改用自动管理",
                    f"「{what}」将撤销你手动排的顺序，改为完全按自动判断排序"
                    "（实测耗时 / 冷却 / 标红垫底）。\n\n"
                    "注：另外两个动作的手动顺序、以及按平台的禁用与标红都**不受影响**。\n\n确定吗？"):
                return
            self._post(lambda lb: lb.priority_set(pl, clear_order=True, action=scope),
                       note=f"{what} 已改为自动管理")
            return
        order = self._row_order(scope, pl)
        if not order:
            self._set_status(f"{what} 没有可管理的音源")
            return
        if not FramelessMessageBox.yes_no(
                self, "改用手动管理",
                f"「{what}」将开启手动管理：以「当前生效顺序」为起点，之后你用 ↑/↓ "
                "做的调整作为加权生效。\n\n"
                "注意手动只是自动排序的补充 —— 某个源失效或明显变慢时，它仍会被自动换下；"
                "标红项也不会被加权抬升。\n\n确定吗？"):
            return
        self._post(lambda lb, o=order: lb.priority_set(pl, order=o, action=scope),
                   note=f"{what} 已改用手动管理")

    def _post(self, fn, note=""):
        """把一次"变更"发给桥接（后台线程 + 串行化，返回最新快照直接刷新界面）。"""
        if self._busy:
            self._set_status("上一个操作还没完成…")
            return
        self._busy = True
        self._set_status(note or "正在保存…")

        def work():
            try:
                import core.lx_bridge as lxbridge
                snap = fn(lxbridge)
                self.op_done.emit(snap)
            except Exception as e:                      # noqa: BLE001
                self.op_failed.emit(f"操作失败：{e}")
            finally:
                self._busy = False

        threading.Thread(target=work, daemon=True).start()

    def _probe_one(self, scope, platform, name):
        w = self._row_widgets.get((scope, platform, name))
        if w:
            w["probe"].setEnabled(False)
            w["state"].setText("检测中…")
            w["state"].setStyleSheet("color:#4f9cf7; font-size:12px;")

        def work():
            try:
                import core.lx_bridge as lxbridge
                r = lxbridge.priority_probe(platform, name)
                self.probe_done.emit({"scope": scope, "platform": platform, "name": name, "result": r})
            except Exception as e:                      # noqa: BLE001
                self.probe_done.emit({"scope": scope, "platform": platform, "name": name,
                                      "result": {"ok": False, "error": str(e)}})

        threading.Thread(target=work, daemon=True).start()

    def _probe_all(self, platform):
        # ⚠ 探针只测**取地址**，所以无论从哪个页签触发，都按 url 那张表来（按钮只在音乐源页可用）
        names = [r.get("name") for r in self._rows("url", platform)]
        if not names:
            self._set_status("该平台没有可检测的音源")
            return
        self._set_status(f"开始逐个检测 {PLATFORM_LABELS[platform]} 的 {len(names)} 个音源…")

        def work():
            ok = 0
            for n in names:
                try:
                    import core.lx_bridge as lxbridge
                    r = lxbridge.priority_probe(platform, n)
                except Exception as e:                  # noqa: BLE001
                    r = {"ok": False, "error": str(e)}
                if r.get("ok"):
                    ok += 1
                self.probe_done.emit({"scope": "url", "platform": platform, "name": n, "result": r})
            self.op_failed.emit(f"__INFO__{PLATFORM_LABELS[platform]} 检测完毕："
                               f"{ok}/{len(names)} 个能取到地址")

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ 回调
    def _on_probe(self, payload):
        scope = payload.get("scope") or "url"
        platform = payload.get("platform") or ""
        name = payload.get("name") or ""
        r = payload.get("result") or {}
        w = self._row_widgets.get((scope, platform, name))
        if w:
            w["probe"].setEnabled(True)
        if r.get("ok"):
            extra = f"✓ {r.get('costMs')}ms"
            if isinstance(r.get("costMs"), (int, float)):
                w and w["lat"].setText(f"{int(r['costMs'])}ms")
            self._set_status(f"{PLATFORM_LABELS.get(platform, platform)}·{name} 检测通过"
                             f"（{r.get('costMs')}ms，{r.get('type') or ''}；"
                             f"用《{(r.get('target') or {}).get('name')}》）")
            if r.get("flagged"):
                extra += "（标红）"
            if r.get("disabled"):
                extra += "（已禁用）"
            if w:
                w["state"].setText(extra)
                w["state"].setStyleSheet(
                    "color:#d9534f; font-size:12px;" if r.get("flagged")
                    else "color:#3fa34d; font-size:12px;")
        else:
            msg = r.get("error") or "未知原因"
            if w:
                w["state"].setText("✗ 失败")
                w["state"].setStyleSheet("color:#d9534f; font-size:12px;")
            self._set_status(f"{PLATFORM_LABELS.get(platform, platform)}·{name} 检测失败：{msg}")

    def _on_failed(self, msg):
        msg = str(msg)
        if msg.startswith("__INFO__"):
            self._set_status(msg[len("__INFO__"):])
            return
        self._set_status(msg)
        FramelessMessageBox.warning(self, "音源优先级", msg)

    def _set_status(self, text):
        self.lbl_status.setText(text or "")
