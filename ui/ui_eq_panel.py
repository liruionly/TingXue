# -*- coding: utf-8 -*-
r"""§8.169 EQ 独立小浮窗（**无边框**）。

用户："当然是独立小浮窗，别忘了做无边框。"

做法：复用项目自带的 `FramelessDialog` —— 它已经给了**自绘标题栏 + 阴影 + 圆角 +
跟随主题**（§8.96 起就在用），没必要另起一套。三个关键差别：

  1. **常驻、非模态**：设置窗那种是"模态、用完即毁"；EQ 面板要能**边听边拖推子**，
     所以**不用 `exec()`**，而且要把基类 `__init__` 里的 `WA_DeleteOnClose` **关掉** ——
     否则关一次就销毁，下次得重建（还会丢状态）。
  2. **关闭 = 收起**：覆写 `reject()/done()/closeEvent()` 成 `hide()`，
     下次点主窗「EQ」立刻回来。
  3. **拖动实时、落盘只在松手**：拖推子时只**下发引擎**（听得到变化），
     `sliderReleased` 才写配置 —— 否则一拖几十次 `av_save_config`（整份 JSON + fsync）。

位置/尺寸交给基类的 `geometry_key`（自动记住；头一次开是居中）。
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)

import config
from ui_frameless_dialog import FramelessDialog

_SLIDER_H = 132          # 竖向推子高度（够"看得见刻度"又不占地方）
_COL_W = 40              # 每段一列（增益数字 + 推子 + 频率）
_TICK_STEP = 10          # = 0.1dB 一档（range 用 int(±12*10)）


class _Band(QWidget):
    """一个频段：上面增益数字、中间竖向推子、下面频率。"""

    moved = Signal(float)          # 拖动中（实时下发引擎）
    released = Signal()            # 松手（落盘）

    def __init__(self, freq, gain, parent=None):
        super().__init__(parent)
        self.freq = int(freq)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.lbl_gain = QLabel(self._fmt(gain))
        self.lbl_gain.setAlignment(Qt.AlignCenter)
        self.lbl_gain.setFixedWidth(_COL_W - 6)
        lay.addWidget(self.lbl_gain)
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(int(config.EQ_GAIN_MIN * 10), int(config.EQ_GAIN_MAX * 10))
        self.slider.setValue(int(round(gain * 10)))
        self.slider.setFixedHeight(_SLIDER_H)
        self.slider.setMinimumWidth(18)
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setToolTip("%d Hz" % self.freq)
        self.slider.valueChanged.connect(self._on_change)
        self.slider.sliderReleased.connect(lambda: self.released.emit())
        # 把频率文字叠在推子下沿（省一行高度）
        holder = QHBoxLayout()
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addStretch(1)
        holder.addWidget(self.slider)
        holder.addStretch(1)
        lay.addLayout(holder)
        lay.addWidget(self._freq_label())
        lay.addStretch(1)

    def _freq_label(self):
        hz = self.freq
        txt = ("%dk" % (hz // 1000)) if hz >= 1000 else str(hz)
        lb = QLabel(txt)
        lb.setObjectName("eqFreq")
        lb.setAlignment(Qt.AlignCenter)
        lb.setFixedWidth(_COL_W - 2)
        return lb

    @staticmethod
    def _fmt(g):
        return "%+.1f" % g

    def _on_change(self, _v):
        g = self.value()
        self.lbl_gain.setText(self._fmt(g))
        self.moved.emit(g)

    def value(self) -> float:
        return self.slider.value() / 10.0

    def set_value(self, g):
        """**先屏蔽信号**：程序摆值时不该被当成"用户拖了一下"（否则会连锁下发/落盘）。"""
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(float(g) * 10)))
        self.slider.blockSignals(False)
        self.lbl_gain.setText(self._fmt(self.value()))


class EqPanel(FramelessDialog):
    """EQ 面板：开关 + 预设 + 10 段推子 + 保存/删除自定义。"""

    changed = Signal(list, bool, str, float)   # (gains, enabled, preset_name, balance) —— 交给 main 下发

    def __init__(self, parent=None, dark_mode=False):
        super().__init__(parent, title="均衡器", min_width=560, min_height=260,
                         geometry_key="eq_panel", show_pin=False)
        # ⚠ 三处覆盖（理由见模块头）：常驻 + 关闭即收起
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        # ⚠ **不要**把主题固定成构造时的值：这个面板是**常驻**的（不像设置窗每次重建），
        #   固定住以后切主题它就永远不变。真实主题由下面的 `dark_mode` 属性**实时**问父窗。
        self._dark_hint = bool(dark_mode)
        self._loading = False              # 程序摆值期间不要回灌信号
        self._bands = []
        self._build()
        self._finalize_frameless()
        self.reload_from_config()

    @property
    def dark_mode(self):
        """**实时**取当前主题（沿父链问，兜底构造时那个值）。

        为什么要写成属性：`FramelessDialog._is_dark()` 的查找顺序是
        "**自己身上**的 `dark_mode` → 父链 → 配置文件"。如果这里是普通属性，
        一旦被构造时写死，`_is_dark()` 就永远返回那个旧值 —— 直观表现是
        "主窗切到黑夜，EQ 面板还是白底黑字"。
        """
        p = self.parent()
        while p is not None:
            if hasattr(p, "dark_mode"):
                try:
                    return bool(p.dark_mode)
                except Exception:  # noqa: BLE001
                    break
            p = p.parent()
        return bool(self._dark_hint)

    # ---------------------------------------------------------------- 构建
    def _build(self):
        cl = self.content_layout

        # ---- 第 1 行：开关 + 预设 + 重置 ----
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.chk_on = QCheckBox("启用均衡器")
        self.chk_on.setCursor(Qt.PointingHandCursor)
        self.chk_on.toggled.connect(self._on_enabled)
        row1.addWidget(self.chk_on)
        self.lbl_preset = QLabel("预设")
        row1.addSpacing(6)
        row1.addWidget(self.lbl_preset)
        self.cmb_preset = QComboBox()
        self.cmb_preset.setMinimumWidth(120)
        self.cmb_preset.setCursor(Qt.PointingHandCursor)
        self.cmb_preset.currentIndexChanged.connect(self._on_preset)
        row1.addWidget(self.cmb_preset)
        # §8.202（用户）："EQ内增加左右声道平衡滑块，放在EQ窗口「预设」的右边"
        row1.addSpacing(10)
        self.lbl_bal = QLabel("平衡")
        row1.addWidget(self.lbl_bal)
        self.sld_bal = QSlider(Qt.Horizontal)
        self.sld_bal.setRange(int(config.EQ_BALANCE_MIN * 100), int(config.EQ_BALANCE_MAX * 100))
        self.sld_bal.setValue(0)
        self.sld_bal.setFixedWidth(96)
        self.sld_bal.setCursor(Qt.PointingHandCursor)
        self.sld_bal.setToolTip("左右声道平衡（左 − ／ 右 +）")
        self.sld_bal.valueChanged.connect(self._on_bal_moved)
        self.sld_bal.sliderReleased.connect(lambda: self._emit(save=True))
        row1.addWidget(self.sld_bal)
        self.lbl_bal_val = QLabel("居中")
        self.lbl_bal_val.setObjectName("eqBal")
        self.lbl_bal_val.setAlignment(Qt.AlignCenter)
        self.lbl_bal_val.setFixedWidth(44)
        row1.addWidget(self.lbl_bal_val)
        row1.addStretch(1)
        cl.addLayout(row1)

        # ---- 第 2 行：10 段推子 ----
        bands = QHBoxLayout()
        bands.setSpacing(2)
        bands.addStretch(1)
        for f in config.EQ_BANDS:
            b = _Band(f, 0.0)
            b.moved.connect(self._on_band_moved)
            b.released.connect(self._on_band_released)
            self._bands.append(b)
            bands.addWidget(b)
        bands.addStretch(1)
        cl.addLayout(bands, 1)

        # ---- 第 3 行：自定义预设的存/删 ----
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.btn_save = QPushButton("保存为自定义…")
        self.btn_save.setCursor(Qt.PointingHandCursor)
        self.btn_save.clicked.connect(self._on_save_custom)
        row3.addWidget(self.btn_save)
        self.btn_del = QPushButton("删除此自定义")
        self.btn_del.setCursor(Qt.PointingHandCursor)
        self.btn_del.clicked.connect(self._on_del_custom)
        row3.addWidget(self.btn_del)
        row3.addStretch(1)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setObjectName("eqHint")
        row3.addWidget(self.lbl_hint)
        # §8.202（用户）："把「重置为默认」改为「重置」，并放置于窗口右下角。"
        row3.addSpacing(8)
        self.btn_flat = QPushButton("重置")
        self.btn_flat.setCursor(Qt.PointingHandCursor)
        self.btn_flat.setToolTip("10 段全部归 0、声道平衡回居中（= 选「默认」预设）")
        self.btn_flat.clicked.connect(self._on_reset)
        row3.addWidget(self.btn_flat)
        cl.addLayout(row3)

    # ---------------------------------------------------------------- 数据
    def reload_from_config(self):
        """从配置读回并铺到界面上（开面板时调；也给探针用）。"""
        self._loading = True
        try:
            self.chk_on.blockSignals(True)
            self.chk_on.setChecked(config.eq_enabled())
            self.chk_on.blockSignals(False)
            g = config.eq_gains()
            for b, v in zip(self._bands, g):
                b.set_value(v)
            self.sld_bal.blockSignals(True)
            self.sld_bal.setValue(int(round(config.eq_balance() * 100)))
            self.sld_bal.blockSignals(False)
            self._sync_bal_label()
            self._rebuild_preset_combo(select=config.eq_preset())
            self._sync_hint()
        finally:
            self._loading = False

    def gains(self) -> list:
        return [b.value() for b in self._bands]

    def balance(self) -> float:
        """§8.202：左右声道平衡（−1 全左 … +1 全右）。"""
        return self.sld_bal.value() / 100.0

    def set_balance(self, v):
        """**先屏蔽信号**（同 `_Band.set_value`）：程序摆值不算"用户拖了一下"。"""
        self.sld_bal.blockSignals(True)
        self.sld_bal.setValue(int(round(float(v) * 100)))
        self.sld_bal.blockSignals(False)
        self._sync_bal_label()

    def enabled(self) -> bool:
        return bool(self.chk_on.isChecked())

    def current_preset_name(self) -> str:
        return str(self.cmb_preset.currentData() or "")

    def set_gains(self, gains, preset=None, save=True):
        """铺一组增益到推子上。

        §8.184（用户）：**默认 `save=True`** —— 调用方全是"用户动作"（选预设 / 重置为默认），
        旧版这里调 `self._emit()`（save 默认 False）⇒ 选了预设只改引擎、**不落盘**，重启就回去了。
        要"只铺界面不落盘"的场景显式传 `save=False`。
        """
        self._loading = True
        try:
            for b, v in zip(self._bands, gains):
                b.set_value(v)
            if preset is not None:
                self._rebuild_preset_combo(select=preset)
        finally:
            self._loading = False
        self._sync_hint()
        self._emit(save=save)

    def set_enabled(self, on):
        self.chk_on.blockSignals(True)
        self.chk_on.setChecked(bool(on))
        self.chk_on.blockSignals(False)
        self._emit()

    # ---------------------------------------------------------------- 交互
    def _rebuild_preset_combo(self, select=""):
        self.cmb_preset.blockSignals(True)
        self.cmb_preset.clear()
        for n in config.PRESET_ORDER:
            self.cmb_preset.addItem(n, n)
        customs = config.eq_custom_presets()
        if customs:
            self.cmb_preset.insertSeparator(self.cmb_preset.count())
            for n in sorted(customs):
                self.cmb_preset.addItem("%s（自定义）" % n, "★" + n)
        idx = self.cmb_preset.findData(select) if select else -1
        if idx < 0 and not any(abs(v) > 0.01 for v in (self.gains() or [])):
            # §8.183（用户）："「平坦」文本改为「默认」，并且默认选中。"
            # 没选过预设（或配置里存的是已不存在的旧名）时，让「默认」处于选中态 ——
            # 但**只在增益确实全是 0** 时才这么做：否则等于拿"默认"冒充用户自己调过的曲线。
            idx = self.cmb_preset.findData("默认")
        self.cmb_preset.setCurrentIndex(idx)      # -1 = 不选（用户手动调过、又不属于任何预设）
        self.cmb_preset.blockSignals(False)

    def _on_enabled(self, _on):
        if self._loading:
            return
        self._sync_hint()
        # §8.184（用户）：拨开关也是"设置"，要落盘 —— 旧版 `_emit()` 默认不存，
        # 于是"开着 EQ 关软件、下次打开又是关的"。
        self._emit(save=True)

    def _on_preset(self, _i):
        if self._loading:
            return
        name = self.current_preset_name()
        if not name:
            return
        if name.startswith("★"):
            g = config.eq_custom_presets().get(name[1:])
            if g:
                self.set_gains(g, preset=name)
            return
        g = config.EQ_PRESETS.get(name)
        if g:
            # 选预设时**顺手把开关打开**（否则"选了没反应"，像个坏按钮）
            self.chk_on.blockSignals(True)
            self.chk_on.setChecked(True)
            self.chk_on.blockSignals(False)
            self.set_gains(g, preset=name)

    def _on_band_moved(self, _g):
        if self._loading:
            return
        # 拖动中：只改下拉的显示状态，**不下发**（下发走 `changed` 信号，见 `_emit` 的节流说明）
        self._sync_hint()
        self._emit(save=False)

    def _on_band_released(self):
        self._emit(save=True)

    def _sync_bal_label(self):
        """平衡值文字：居中 / 左 30% / 右 30%。"""
        v = int(self.sld_bal.value())
        if v == 0:
            self.lbl_bal_val.setText("居中")
        else:
            self.lbl_bal_val.setText("%s %d%%" % ("左" if v < 0 else "右", abs(v)))

    def _on_bal_moved(self, _v):
        if self._loading:
            return
        self._sync_bal_label()
        self._emit(save=False)          # 拖动中只下发，松手才落盘（同推子）

    def _on_reset(self):
        """§8.202「重置」：10 段归 0 + 平衡回居中，并落盘。"""
        self._loading = True
        try:
            self.sld_bal.blockSignals(True)
            self.sld_bal.setValue(0)
            self.sld_bal.blockSignals(False)
        finally:
            self._loading = False
        self._sync_bal_label()
        self.set_gains(config.EQ_FLAT, preset="默认")

    def _on_save_custom(self):
        from ui_frameless_msgbox import FramelessInputBox   # 延迟导入：与其它对话框一致
        cur = self.current_preset_name()
        default = cur[1:] if cur.startswith("★") else "我的预设"
        name, ok = FramelessInputBox.get_text(self, "保存自定义预设", "预设名称：", default)
        if not ok or not name.strip():
            return
        name = name.strip()
        # ⚠ `save_eq(custom=…)` 是**整体替换**语义 ⇒ 必须先读出来、改完再写回（§8.169 探针验过）
        allp = dict(config.eq_custom_presets())
        allp[name] = self.gains()
        config.save_eq(custom=allp)
        self._rebuild_preset_combo(select="★" + name)
        self.lbl_hint.setText("已保存「%s」" % name)
        self._emit(save=True)

    def _on_del_custom(self):
        cur = self.current_preset_name()
        if not cur.startswith("★"):
            self.lbl_hint.setText("当前不是自定义预设")
            return
        name = cur[1:]
        allp = dict(config.eq_custom_presets())
        allp.pop(name, None)
        config.save_eq(custom=allp)
        self._rebuild_preset_combo(select="")
        self.lbl_hint.setText("已删除「%s」" % name)

    # ---------------------------------------------------------------- 收尾
    def _sync_hint(self):
        g = self.gains()
        flat = not any(abs(v) > 0.01 for v in g)
        if not self.enabled():
            self.lbl_hint.setText("未启用" if not flat else "")
        elif flat:
            self.lbl_hint.setText("全 0 = 等于没开（不会挂任何滤镜）")
        else:
            self.lbl_hint.setText("")

    def _emit(self, save=False):
        """把当前状态抛给外面（main 负责下发引擎；save=True 时顺带落盘）。"""
        if self._loading:
            return
        name = self.current_preset_name()
        if name.startswith("★"):
            name = ""
        self.changed.emit(self.gains(), self.enabled(), name, self.balance())
        if save:
            config.save_eq(enabled=self.enabled(), gains=self.gains(), preset=name,
                           balance=self.balance())

    # ---------------------------------------------------------------- 常驻语义
    def reject(self):
        self.hide()                       # 关闭 = 收起（不销毁）

    def done(self, _r=0):
        self.hide()

    def closeEvent(self, e):
        e.ignore()
        self.hide()

    # ---------------------------------------------------------------- 主题
    def _apply_theme(self):
        try:
            super()._apply_theme()
        except Exception:  # noqa: BLE001
            pass
        dark = bool(self._is_dark())
        bp = config.button_palette(dark)
        sub = "#b8b8c2" if dark else "#6a6a72"
        self.lbl_preset.setStyleSheet("color:%s; font-size:12px;" % sub)
        self.lbl_bal.setStyleSheet("color:%s; font-size:12px;" % sub)
        self.lbl_bal_val.setStyleSheet("color:%s; font-size:11px;" % sub)
        self.lbl_hint.setStyleSheet("color:%s; font-size:12px;" % sub)
        for b in self._bands:
            b.lbl_gain.setStyleSheet(
                "color:%s; font-size:11px;" % ("#9ad8ff" if dark else "#1b6fa8"))
            f = b.findChild(QLabel, "eqFreq")
            if f is not None:
                f.setStyleSheet("color:%s; font-size:10px;" % sub)
        for w in (self.btn_flat, self.btn_save, self.btn_del):
            w.setStyleSheet(
                "QPushButton { background:transparent; color:%s;"
                " border:1px solid %s; border-radius:4px; padding:3px 10px; font-size:12px; }"
                "QPushButton:hover { background:%s; }"
                % (bp["btn_fg"], bp["btn_border"], bp["btn_hover"]))
        self.chk_on.setStyleSheet("font-size:12px;")
