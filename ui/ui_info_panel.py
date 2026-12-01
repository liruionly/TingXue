# -*- coding: utf-8 -*-
"""信息显示区（原 AVPlayer 主界面信息区，抽成独立模块）。

四个部件，前三个搬自 `ui_mainwindow.py`（只把"分区 A/B 分支"简化成单分区）：
  · `ScrollingLabel`  —— 文件名跑马灯（播放中滚动，停止静态）
  · `SpectrumWidget`  —— 频谱柱（§2026-09-20 已由伪动画改为**真 FFT 数据**）
  · `LyricLabel`      —— 歌词显示（单行居中大字）
  · `InfoPanel`       —— 文件名 + 频谱 + 歌词

§2026-09-20 用户："删除信息区倒计时显示，增加歌词显示取代它" —— 原来的倒计时液晶框
（`lbl_countdown`）已整体换成 `LyricLabel`，`set_countdown()` 一并去掉。
"""
import os

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter,
    QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

# 双路导入：直跑（ui/ 在 sys.path）与包内导入都要能用
try:
    import lyrics as _lyrics
except ImportError:  # pragma: no cover
    from core import lyrics as _lyrics

try:
    import config
except ImportError:  # pragma: no cover
    import core.config as config

try:
    from utils import main_icon_path
except ImportError:  # pragma: no cover
    main_icon_path = None

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

# §2026-09-24（用户）：曲名行右侧那个「词」（桌面歌词开关）按钮的边长，
# 以及它两侧预留槽的宽度 —— 两侧**同宽**才能保证曲名仍然居中。
# 20px 与歌词栏那个悬浮刷新按钮同款；槽宽多给 4px 做呼吸位。
_DTL_BTN = 20
_DTL_SIDE = _DTL_BTN + 4
# §8.149（用户第 1 条）：主窗歌词的**逐字填充**门槛 —— 进度变化小于它就**不重绘**。
# 引擎的 position 事件约 200ms 一次，而一行歌词几秒到十几秒，每拍进度必然变化，
# 所以除非真的走到"这一句已唱满、只剩等下一句"的状态，否则不会被这个门槛吃掉；
# 而那种状态下 `frac` 恒为 1.0，正好省掉每秒 5 次的无谓重绘（与 §2026-09-20 那条
# "只在行号变化时重绘"是同一个初衷，只是现在"行号没变"不再等于"画的东西没变"）。
_FILL_EPS = 0.004

# §8.154（用户："主窗口的歌词，逐字显示的时候感觉一顿一顿的，不丝滑"）：**补间节拍**。
#
# 实测：引擎 `position_changed` 约 **10Hz**（间隔中位 99.5ms），主窗歌词原来还只在 200ms 那一拍
# 取位置 → **5 步/秒**，一步跳约 3.3 个字（一句 10 字），看着就是一格一格蹦。
# 所以这里加一个 30fps 的节拍：两次引擎位置之间，用本地时钟把**进度**推出去（行号仍只用
# 引擎给的位置 —— 见 `_apply()`，免得估算超前把歌词提前切走）。洛雪也是这套（5Hz 驱动 + 补间）。
#
# §8.156（用户："停止或暂停播放时，歌词仍不停的染色半个字（像个横向电平表一样）"）：
# **补间只许在"引擎位置真的在推进"时外推**。暂停/停止时引擎的位置不再往前，可本地时钟照涨；
# 涨出来的那一截会被 `_apply()` 的 `max()` 攒成"高水位"，等引擎再报**同一个**位置时，那差值
# 够判"明显回退"（≥ `_TWEEN_BACK_MS`）又被清零 → 于是 5Hz 反复扫。实测摆幅 **0.038 句宽**，
# 正是一句 5 秒的歌词被扫过 200ms（≈ 用户看到的"半个字"）。
# 三道闸：①`set_playing(False)`（暂停/停止）立刻停节拍并把进度退回引擎真值；
# ②引擎位置连续 `_TWEEN_STALE_MS` **没变过**就当它停了（兜住"没人播报播放态"的调用方）；
# ③`_TWEEN_LEAD_MS` 封顶，保证"还在播但卡住了"（缓冲）时也不会跑飞。
_TWEEN_MS = 33             # 补间节拍（≈30fps）
_TWEEN_LEAD_MS = 200       # 补间最多领先引擎多少毫秒（≈两拍，引擎一拍 ≈100ms）—— 封顶用
_TWEEN_STALE_MS = 500      # 引擎位置这么久**没变过**（暂停/停止）→ 停节拍并退回引擎真值
_TWEEN_BACK_MS = 450       # 引擎位置"明显回退"（seek）→ 单调基准重来。
                           # ★ 必须 > `_TWEEN_LEAD_MS`：否则补间自己外推的那一截会被误判成
                           #   "回退"而清零 —— 那正是 §8.156 那台"电平表"的成因


def _tight_rect(fm, text):
    """文字**紧致墨迹框**（相对基线的矩形）。

    §2026-09-21（用户："歌名和歌词都没有上下居中"）：`QFontMetrics.boundingRect()`
    会带上字体自带的上下 padding（实测让中文垂直居中偏约 2px），`tightBoundingRect()`
    才是字形真正的墨迹范围 —— 用它反推基线才能做到"眼睛看到的居中"。
    """
    try:
        return fm.tightBoundingRect(text)
    except Exception:  # noqa: BLE001
        return fm.boundingRect(text)


# §8.239（用户）：圆环中心贴听雪的应用图标。`assets/Icons/app_logo.png` 是从
# `MusicPlayer.ico` 转出来的 256×256 PNG（ico 在 QPainter 里取帧不稳，PNG 更可控），
# 首次绘制时才读盘，之后模块级缓存一份。
_RING_LOGO = []


def _ring_logo():
    if _RING_LOGO:
        return _RING_LOGO[0]
    pm = QPixmap()
    try:
        pm.load(config.icon_path("app_logo.png"))
    except Exception:  # noqa: BLE001
        pass
    if pm.isNull():
        pm = None
    _RING_LOGO.append(pm)
    return pm


class SpectrumWidget(QWidget):
    """真频谱柱：每根柱子的高度 = 一个频带的实际能量。

    §2026-09-20 用户："真频谱仪实施" —— 从"伪频谱"改为**真数据**。

    旧实现（`update_levels(env)`）：只拿一个**标量**电平当整体包络，再乘上
    `sin(相位 + i*k)` 假装柱子在错落起伏。柱高与"此刻到底有没有这个频率的声音"
    完全无关 —— 放白噪声和放纯低音，画面一模一样。

    现在：数据来自 `core.list_meter.ListMeter.bands`，那是把解码后的 PCM 送进
    `core.spectrum.SpectrumAnalyzer` 做 **FFT**、再按对数等分频带取带内峰值得到的。
    低频鼓点只会点亮左边的柱子，镲片只会点亮右边的。

    本控件只负责"画"：分析器里已经做过快起慢落的包络，这里额外加一点**下落缓动**
    （数据源断开时柱子是滑下来而不是瞬间消失）。
    """

    _BARS = 24               # 默认柱数（真数据到达后按实际长度画）

    # §8.237（用户 2026-11-06）：右键菜单里的款式，顺序即菜单顺序
    # §8.238：补圆环；镜像改成"竖镜面"（左右对称）
    # §8.239（用户）："瀑布不要，不好看" —— 移除瀑布
    _STYLES = (("cover", "封面"), ("bars", "柱状"), ("peak", "峰值帽"),
               ("mirror", "镜像"), ("curve", "曲线"), ("dots", "点阵"))
    # ("ring", "圆环") 2026-11-21（用户）：先注释掉（紧凑/迷你菜单都不再提供）

    clicked = Signal()       # 点击频谱区（用于"封面 ⇄ 上一次的频谱款式"切换）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._levels = [0.0] * self._BARS
        self._targets = [0.0] * self._BARS
        self._peaks = [0.0] * self._BARS      # 峰值帽（peak 款式用）
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._color = QColor("#4FC3F7")
        # §8.240（用户）：波峰色。None = 纯色（只有波谷色）；
        # 设了它之后，每根柱/每段环按能量在 波谷色→波峰色 之间线性插值。
        self._color_hi = None
        self._bg = QColor(0, 0, 0, 34)
        # 2026-11-21（用户）：整体透明度倍率（迷你条作为背景覆盖层时压淡）
        self._alpha_scale = 1.0
        # §8.237：当前款式（'cover' 或 _STYLES 里的波形款式），默认柱状
        self._style = "bars"
        self._last_wave = "bars"              # 左键从封面切回来时用的款式
        # §2026-09-21（用户第 2 条）：封面显示。有封面时点击可在"频谱 ⇄ 封面"之间切换，
        # 封面**居中、保持比例**（KeepAspectRatio），不拉伸变形。
        self._cover = None
        # 右键菜单配色（跟随主题，InfoPanel.set_theme 会覆盖）
        self._menu_bg = QColor("#2b2b2b")
        self._menu_fg = QColor("#e8e8e8")
        self._menu_border = QColor("#444444")
        self._menu_accent = QColor("#4FC3F7")
        self.setCursor(Qt.ArrowCursor)

    # `_show_cover` 旧字段保留为 `_style` 的视图（tests/_probe_cover.py 还在直接赋值）
    @property
    def _show_cover(self):
        return self._style == "cover"

    @_show_cover.setter
    def _show_cover(self, on):
        if on:
            if self._cover is not None:
                if self._style != "cover":
                    self._last_wave = self._style
                self._style = "cover"
        elif self._style == "cover":
            self._style = self._last_wave

    # ---------------------------------------------------------------- 封面
    def set_cover(self, image):
        """设置封面（QImage/QPixmap）。传 None / 空图 = 没有封面 → 退回频谱。

        §2026-09-23（用户第 3 条："点击频谱切换成封面时，下首歌曲也应优先使用封面"）：
        这里**故意不复位 `_show_cover`**（用户在"频谱 ⇄ 封面"里选的显示模式）。

        为什么：`main._refresh_cover()` 每次换歌都会先清空一下再填新的。若清空时把模式也复位，
        用户选的封面模式就**换一首歌就丢**，于是"点了封面，下一首又回到频谱"。
        现在模式是**粘性**的：
          · 下一首没封面 → 依旧显示频谱（`showing_cover()` 因 `_cover is None` 返回 False），
            视觉上还是"没封面就退回频谱"，与旧行为一致；
          · 再下一首有封面 → 自动继续显示封面（正是用户要的）。
        """
        if image is None:
            self._cover = None
        else:
            try:
                if hasattr(image, "toImage"):      # QPixmap → QImage（绘制统一走 drawImage）
                    image = image.toImage()
                if hasattr(image, "isNull") and image.isNull():
                    image = None
            except Exception:  # noqa: BLE001
                pass
            self._cover = image
        # 有封面才把手型光标露出来（提示"这里可点"），没有就保持箭头
        self.setCursor(Qt.PointingHandCursor if self._cover is not None else Qt.ArrowCursor)
        self.update()

    def has_cover(self):
        return self._cover is not None

    def showing_cover(self):
        return bool(self._style == "cover" and self._cover is not None)

    def style(self):
        return self._style

    def set_style(self, key):
        """切换到指定款式（右键菜单调用）。没有封面时无法切到「封面」。"""
        if key == "cover":
            if self._cover is None:
                return False
            if self._style != "cover":
                self._last_wave = self._style
            self._style = "cover"
        elif key in [k for k, _ in self._STYLES]:
            self._last_wave = key
            self._style = key
        else:
            return False
        self.update()
        return True

    def toggle_cover(self):
        """左键：封面 ⇄ 上一次的频谱款式；没有封面时什么都不做（返回 False）。"""
        if self._style == "cover":
            self._style = self._last_wave
        else:
            if self._cover is None:
                return False
            self._last_wave = self._style
            self._style = "cover"
        self.update()
        return True

    def set_menu_theme(self, bg, fg, border, accent):
        """右键菜单配色跟随主题（InfoPanel.set_theme 里调用）"""
        for attr, val in (("_menu_bg", bg), ("_menu_fg", fg),
                          ("_menu_border", border), ("_menu_accent", accent)):
            try:
                setattr(self, attr, QColor(val))
            except Exception:  # noqa: BLE001
                pass

    def _menu_qss(self):
        return (
            f"QMenu{{background:{self._menu_bg.name()};color:{self._menu_fg.name()};"
            f"border:1px solid {self._menu_border.name()};border-radius:6px;padding:4px;}}"
            "QMenu::item{padding:6px 26px 6px 14px;border-radius:4px;}"
            f"QMenu::item:selected{{background:{self._menu_accent.name()};color:#ffffff;}}"
            "QMenu::separator{height:1px;margin:4px 8px;"
            f"background:{self._menu_border.name()};}}"
            f"QMenu::item:disabled{{color:{self._menu_border.name()};}}"
        )

    def contextMenuEvent(self, event):
        """§8.237（用户 2026-11-06）：右键选频谱款式；配色跟随主题。"""
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_qss())
        for key, label in self._STYLES:
            act = menu.addAction(("✓ " if self._style == key else "　 ") + label)
            if key == "cover" and self._cover is None:
                act.setEnabled(False)
            act.triggered.connect(lambda _=False, k=key: self.set_style(k))
        menu.exec(event.globalPos())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def set_color(self, c):
        self._color = QColor(c or "#4FC3F7")

    def set_color_hi(self, c):
        """波峰色（§8.240）：传 None / 空串 = 关闭渐变，回到纯色。"""
        if c:
            col = QColor(c)
            self._color_hi = col if col.isValid() else None
        else:
            self._color_hi = None
        self.update()

    def _tint(self, lv, alpha):
        """按能量取色：波谷色 →（配置了波峰色时）波峰色，再套透明度。

        用户（§8.240）："设置波谷绿色、波峰黄色，那么频谱的颜色就是绿-黄渐变"。
        所以颜色只跟**这一根柱/这一段环的能量**有关：能量低偏波谷色、能量高偏波峰色。
        """
        t = 0.0 if lv < 0.0 else (1.0 if lv > 1.0 else lv)
        lo, hi = self._color, self._color_hi
        if hi is None:
            col = QColor(lo)
        else:
            col = QColor(
                int(lo.red() + (hi.red() - lo.red()) * t),
                int(lo.green() + (hi.green() - lo.green()) * t),
                int(lo.blue() + (hi.blue() - lo.blue()) * t))
        col.setAlphaF(max(0.0, min(1.0, alpha * self._alpha_scale)))
        return col

    def set_alpha_scale(self, k):
        """2026-11-21（用户）：整体透明度倍率（1.0 = 原样；迷你条用 ~0.6）。"""
        try:
            self._alpha_scale = max(0.0, min(1.0, float(k)))
        except Exception:  # noqa: BLE001
            self._alpha_scale = 1.0
        self.update()

    def set_bg(self, bg):
        self._bg = QColor(bg)

    def set_bands(self, bands):
        """喂入各频带能量（0~1 的列表）。传空列表 = 没有数据 → 目标归零、缓落。

        每调用一次推进一帧（由 `InfoPanel` 的 50ms 定时器驱动）。
        **只在数值真的变了才 `update()`** —— 空闲时不重绘，避免 20Hz 空转。
        """
        if bands:
            t = []
            for v in bands:
                try:
                    f = float(v)
                except Exception:  # noqa: BLE001
                    f = 0.0
                t.append(0.0 if f < 0.0 else (1.0 if f > 1.0 else f))
        else:
            t = [0.0] * len(self._levels)      # 无数据：目标归零，靠下落缓动收掉
        if len(t) != len(self._levels):
            # 首次/频带数变化：直接对齐，避免从错误的柱数缓动
            self._levels = list(t) if t else [0.0] * self._BARS
            self._targets = list(self._levels)
            self._peaks = list(self._levels)
            if not self.showing_cover():
                self.update()
            return
        self._targets = t
        changed = False
        for i, tg in enumerate(self._targets):
            cur = self._levels[i]
            if abs(tg - cur) < 0.002:
                continue
            # 上升直接跟（分析器已做快起）；下落缓一档，柱子不会"闪断"
            self._levels[i] = tg if tg > cur else cur + (tg - cur) * 0.28
            changed = True
        # §8.237：峰值帽 —— 瞬时跟高、缓慢下落（每帧 1.2%，约 0.6 s 落满一格）
        if len(self._peaks) != len(self._levels):
            self._peaks = list(self._levels)
        peak_moved = False
        for i, lv in enumerate(self._levels):
            if lv >= self._peaks[i]:
                if abs(lv - self._peaks[i]) > 1e-6:
                    peak_moved = True
                self._peaks[i] = lv
            elif self._peaks[i] > lv:
                self._peaks[i] = max(lv, self._peaks[i] - 0.012)
                peak_moved = True
        # 封面模式下不重绘（20Hz 重画同一张封面纯属白烧；切回频谱时 toggle 会 update）
        if (changed or (peak_moved and self._style == "peak")) and not self.showing_cover():
            self.update()

    def bands(self):
        return list(self._levels)

    def paintEvent(self, event):
        p = QPainter(self)
        w, h = self.width(), self.height()
        if w <= 3 or h <= 3:
            p.end()
            return
        # §2026-09-21（用户第 2 条）：封面模式 —— 居中、保持比例画封面（不拉伸变形）
        if self.showing_cover():
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.setBrush(self._bg)
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(1, 1, w - 2, h - 2, 5, 5)
            try:
                scaled = self._cover.scaled(max(1, w - 4), max(1, h - 4),
                                            Qt.KeepAspectRatio, Qt.SmoothTransformation)
                p.drawImage((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
            except Exception:  # noqa: BLE001
                pass
            p.end()
            return
        B = len(self._levels)
        if B <= 0:
            p.end()
            return
        # 背景槽（所有款式共用）
        p.setBrush(self._bg)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(1, 1, w - 2, h - 2, 5, 5)
        style = self._style
        if style == "mirror":
            self._paint_mirror(p, w, h, B)
        elif style == "curve":
            self._paint_curve(p, w, h, B)
        elif style == "dots":
            self._paint_dots(p, w, h, B)
        elif style == "ring":
            self._paint_ring(p, w, h, B)
        else:
            self._paint_bars(p, w, h, B, peaks=(style == "peak"))
        p.end()

    def _bar_layout(self, w, B):
        gap = 1
        bw = (w - gap * (B - 1) - 4) / B
        return gap, bw

    def _paint_bars(self, p, w, h, B, peaks=False):
        """柱状（默认）；peaks=True 时在柱顶画一颗缓慢下落的峰值帽"""
        gap, bw = self._bar_layout(w, B)
        if bw <= 0:
            return
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        for i in range(B):
            lv = min(1.0, self._levels[i])
            x = int(2 + i * (bw + gap))
            if lv > 0.01:
                bh = max(1.0, (h - 5) * lv)
                p.setBrush(self._tint(lv, 0.35 + 0.65 * lv))
                p.drawRect(x, int(h - 2 - bh), int(bw), int(bh))
            if peaks:
                pv = min(1.0, max(self._peaks[i], lv))
                if pv <= 0.02:
                    continue
                p.setBrush(self._tint(pv, 0.95))
                ph = max(1.0, (h - 5) * pv)
                p.drawRect(x, int(h - 2 - ph) - 2, int(bw), 2)

    def _paint_mirror(self, p, w, h, B):
        """镜像（**竖镜面 + 上下双向生长** §8.238 / §8.248）：以垂直中线为轴左右对称。

        用户（§8.238）："镜像柱能不能做成竖的" —— 以垂直中线为轴左右对称，
        低频在中间、高频向两侧展开。
        用户（§8.248）："镜像改变一下，改成中轴线向上下生长，并且分为左右两部分镜像，
        低频在中间，最外面是高频" —— 每根柱不再从底边向上长，而是**以水平中轴为中心
        上下对称生长**；左右两半仍严格镜像，低频靠中间、高频在最外侧。
        """
        if B < 2:
            return
        half = B // 2
        gap = 1
        mid = w // 2
        # 宽度必须是整数，否则左右两块各自取整会差 1px（视觉上镜面"歪"）
        bw = (mid - 3 - gap * (half - 1)) // half
        if bw <= 0:
            return
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        for i in range(half):
            lv = min(1.0, self._levels[half - 1 - i])   # 靠中线的取低频
            if lv <= 0.01:
                continue
            bh = max(1, int((h - 5) * lv))
            top = (h - bh) // 2                       # 垂直居中：向上下同时生长
            p.setBrush(self._tint(lv, 0.35 + 0.65 * lv))
            dx = i * (bw + gap)
            xl = mid - 1 - dx - bw
            xr = w - xl - bw            # 关于 w-1 严格镜像（整数运算，天然对称）
            p.drawRect(xl, top, bw, bh)
            p.drawRect(xr, top, bw, bh)

    def _paint_ring(self, p, w, h, B):
        """圆环（§8.239/§8.242）：左右镜像 + 波峰贴边 + 中心贴听雪图标 + 外圈**平滑曲线**。

        用户："圆环能否做镜像？左半圆和右半圆镜像，另外圆环波峰距离边框空隙有点大，
        这个空隙可以不要，另外圆环的中心可以把听雪的图标贴进去。"
        用户（§8.241）："圆环能否改下表达？圆外面的柱状改成线？"
        用户（§8.242）："圆环跟曲线结合可以吗？"
        用户（§8.243）："圆环内圈放射线不要，曲线太粗了，细一点"
          · 表达：只画一圈平滑曲线（各频带的"线尖"用 Catmull-Rom 串起来），
            不再画内圈放射线；线宽收细；
          · 镜像：第 i 段与第 B-1-i 段共用平均能量，坐标天然左右严格对称；
          · 贴边：外半径取 `min(w,h)/2 - 1`，能量拉满时曲线顶到边框，不再留空；
          · 中心：内半径里画 `assets/Icons/app_logo.png`（保持比例、平滑缩放）。
        """
        if B <= 0:
            return
        import math
        p.setRenderHint(QPainter.Antialiasing, True)
        # 像素中心用 (w-1)/2：镜像后的左右两半才能**逐像素**对称
        cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
        rmax = min(w, h) / 2.0 - 1.0
        if rmax <= 2:
            return
        # §8.245（用户："图标放大了，最初的○大小也要同时调整啊"）：
        # 内圈半径同步放大 30%（0.44 → 0.572）。图标仍占内圈直径的 92%，
        # 于是图标绝对尺寸 = 原来的 1.3 倍，且始终落在曲线基线圆之内、不会被曲线压到。
        r0 = rmax * 0.44 * 1.3
        step = 2 * math.pi / B
        # ---- 坐标：角度取频带中心，i 与 B-1-i 关于竖直中线严格镜像 ----
        # 两段共用平均能量后，线尖坐标天然左右对称，不必再用画布镜像
        # （transform 镜像在负缩放下还会偏 1px）。
        tips, radii = [], []
        for i in range(B):
            j = B - 1 - i
            lv = min(1.0, 0.5 * (self._levels[i] + self._levels[j]))
            ang = -math.pi / 2 + (i + 0.5) * step      # 曲线顶点对准频带中心
            ca, sa = math.cos(ang), math.sin(ang)
            r1 = r0 + (rmax - r0) * lv
            tips.append(QPointF(cx + r1 * ca, cy - r1 * sa))
            radii.append(lv)

        # 曲线用竖直渐变（底部波谷色 → 顶部波峰色），跟"曲线"款式同一套配色语言
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, self._tint(1.0, 0.95))
        g.setColorAt(1.0, self._tint(0.0, 0.95))
        # §8.243（用户："曲线太粗了，细一点"）
        curve_w = max(1.0, min(1.8, rmax * 0.026))
        half = max(1, B // 2)
        # 曲线右半段的两端落在竖直中线上（正下方 / 正上方），镜像后与另一半严丝合缝
        seam_bot = QPointF(cx, cy + (r0 + (rmax - r0) * radii[0]))
        seam_top = QPointF(cx, cy - (r0 + (rmax - r0) * radii[half - 1]))

        def _draw_half():
            # 平滑曲线（§8.242）：把各频带顶点用 Catmull-Rom 转三次贝塞尔串起来，
            # 两端接到中线的上/下缝口。（§8.246 曾改折线，按用户要求恢复平滑）
            p.setBrush(Qt.NoBrush)          # 只描边、不填充（drawPath 默认会闭合填充）
            pts = [seam_bot] + tips[:half] + [seam_top]
            path = QPainterPath()
            path.moveTo(pts[0])
            for k in range(len(pts) - 1):
                p0 = pts[max(0, k - 1)]
                p1, p2 = pts[k], pts[k + 1]
                p3 = pts[min(len(pts) - 1, k + 2)]
                c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6.0,
                             p1.y() + (p2.y() - p0.y()) / 6.0)
                c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6.0,
                             p2.y() - (p3.y() - p1.y()) / 6.0)
                path.cubicTo(c1, c2, p2)
            curve_pen = QPen(QBrush(g), curve_w)
            curve_pen.setCapStyle(Qt.RoundCap)
            curve_pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(curve_pen)
            p.drawPath(path)

        # 只画右半圈，左半圈用画布镜像复制 —— 直线/曲线的栅格化本身并不对称
        # （实测直接按对称坐标画，仍有 58 个采样点左右不一致），镜像才能严格对称。
        _draw_half()
        p.save()
        p.translate(cx, 0)
        p.scale(-1, 1)
        p.translate(-cx, 0)
        # Qt 在负缩放下的栅格化会比几何位置**偏左 1 像素**（实测 drawRect 200 宽：
        # 140..159 的镜像落在 39..58 而非 40..59），补 1 像素才是逐像素对称。
        p.translate(-1, 0)
        _draw_half()
        p.restore()

        # ---- 中心图标（最后画：低能量曲线也不会压到它）----
        logo = _ring_logo()
        if logo is not None:
            # 图标占内圈直径的 92%；内圈已在 §8.245 放大，图标随之达到原来的 1.3 倍
            side = int(r0 * 2 * 0.92)
            if side > 2:
                p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                scaled = logo.scaled(side, side, Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
                p.drawPixmap(int(round(cx - scaled.width() / 2.0)),
                             int(round(cy - scaled.height() / 2.0)), scaled)

    def _paint_curve(self, p, w, h, B):
        """平滑曲线：各频带顶部连成一条平滑色带（三次贝塞尔，控制点取相邻中点）"""
        gap, bw = self._bar_layout(w, B)
        if bw <= 0:
            return
        p.setRenderHint(QPainter.Antialiasing, True)
        pts = []
        for i in range(B):
            lv = min(1.0, self._levels[i])
            cx = 2 + i * (bw + gap) + bw / 2.0
            pts.append(QPointF(cx, h - 2 - max(0.0, (h - 5) * lv)))
        path = QPainterPath()
        path.moveTo(2.0, h - 2.0)
        path.lineTo(pts[0].x(), pts[0].y())
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            mx = (a.x() + b.x()) / 2.0
            path.cubicTo(QPointF(mx, a.y()), QPointF(mx, b.y()), b)
        path.lineTo(pts[-1].x(), h - 2.0)
        path.closeSubpath()
        # §8.240：曲线用竖直渐变 —— 底部=波谷色、顶部=波峰色（没配波峰色时同色）
        g = QLinearGradient(0, 0, 0, h)
        top = self._tint(1.0, 0.80)
        bot = self._tint(0.0, 0.10)
        g.setColorAt(0.0, top)
        g.setColorAt(1.0, bot)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(path)

    def _paint_dots(self, p, w, h, B):
        """点阵 / LED：每根柱由一格一格小方块堆成"""
        gap, bw = self._bar_layout(w, B)
        if bw <= 0:
            return
        cell, cgap = 3, 1
        step = cell + cgap
        n_max = max(1, int((h - 5) // step))
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        cw = max(2, int(bw))
        for i in range(B):
            lv = min(1.0, self._levels[i])
            n = int(round(n_max * lv))
            if n <= 0:
                continue
            p.setBrush(self._tint(lv, 0.45 + 0.55 * lv))
            x = int(2 + i * (bw + gap))
            for j in range(n):
                y = int(h - 2 - (j + 1) * step)
                if y < 1:
                    break
                p.drawRect(x, y, cw, cell)


class ScrollingLabel(QWidget):
    """超宽文本水平滚动（跑马灯）：**文本真的超出可视宽度**才滚动，否则静态显示。

    §2026-09-20 修复（用户："信息区的滚动字幕，当窗口被放大、歌名又比较短时，
    字会从中间冒出来……差了一截"）：
    原先 `_need_scroll()` 是"只要有文本就滚"（注释说"作为正在播放的指示"）。而两段式
    无缝滚动的前提是 **周期(文本宽 + 间隔) ≥ 控件宽**：一旦窗口放大、控件变宽而歌名又短，
    周期就小于控件宽了 —— 于是 `paintEvent` 里画的**第二段会直接落在控件中间**，
    看起来就是"字从中间冒出来"（间隔是 7 个字，所以正好"差了一截"）。
    现在只有"放不下"才滚，两段式的前提自然成立（超出时 周期 = 文本宽 + 间隔 > 控件宽）；
    放得下就静态画一段，不再有第二段。
    播放中的指示不靠这个：信息区的频谱、以及文件名本身的强调色都会随播放变化。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._playing = False
        self._offset = 0
        self._color = QColor("#101010")
        self._font = QFont("微软雅黑", 11, QFont.Bold)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(26)
        self._timer = QTimer(self)
        self._timer.setInterval(55)
        self._timer.timeout.connect(self._step)

    def set_text(self, text, playing):
        text = text or ""
        self._playing = bool(playing)
        # 只有文本真正变化才重置滚动位置；否则播放状态/位置刷新会反复重置 offset → 文本左右晃
        if text != self._text:
            self._text = text
            self._offset = 0
        self._sync_timer()
        self.update()

    def text(self):
        """§8.158：当前完整文本（公开读口 —— 探针/自检不用去摸私有的 `_text`）。"""
        return self._text

    def _need_scroll(self):
        """要不要滚：只在文本**超出可视宽度**时滚（见类文档里对"从中间冒出来"的说明）"""
        if not self._text:
            return False
        fm = QFontMetrics(self._font)
        return fm.horizontalAdvance(self._text) > self.width() - 8

    def _sync_timer(self):
        if self._playing and self._need_scroll():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._offset = 0          # 回到静态显示时把偏移归零，免得残留在半路

    def resizeEvent(self, event):
        """宽度变了要重判"还滚不滚"。

        这一步不能省：窗口被放大时控件随之变宽，原先在滚的短文本应当**停下来并归位**，
        否则定时器继续推进 offset，画面照样会出现"第二段从中间冒出来"（用户遇到的就是这个：
        他放大了窗口）。反过来，窗口变小到放不下时也要能自动开始滚。
        """
        super().resizeEvent(event)
        self._sync_timer()
        self.update()

    def _step(self):
        fm = QFontMetrics(self._font)
        tw = fm.horizontalAdvance(self._text)
        gap = fm.horizontalAdvance("测") * 7
        total = tw + gap
        if total <= 0:
            self._timer.stop()
            return
        self._offset -= 1
        # 第一段完全出界后整体前移一段：第二段顶上，无需等文本完全滚出再进入
        if -self._offset >= total:
            self._offset += total
        self.update()

    def set_theme(self, color):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(self._font)
        p.setPen(self._color)
        w = self.width()
        fm = QFontMetrics(self._font)
        tw = fm.horizontalAdvance(self._text)
        # §2026-09-21（用户："歌名和歌词都没有上下居中"）：按**墨迹**居中，不按"行盒"。
        # 行盒 = ascent + descent，而 CJK/大写字母几乎没有下伸部 → 行盒居中会让字看起来偏；
        # 用 `tightBoundingRect`（Qt 专为"紧致字形框"提供的接口，`boundingRect` 会带上
        # 字体自带的 padding、实测偏 2px）反推基线，才是眼睛看到的居中。
        ink = _tight_rect(fm, self._text)
        y = (self.height() - ink.height()) / 2.0 - ink.top()
        if not self._text:
            p.end()
            return
        if not (self._playing and self._need_scroll()):
            # 静态：放得下就居中；放不下（暂停时的长名字）从左边截断显示
            p.save()
            p.setClipRect(self.rect())
            if tw > w - 8:
                p.drawText(0, round(y), self._text)
            else:
                p.drawText(round((w - tw) / 2.0), round(y), self._text)
            p.restore()
        else:
            # 跑马灯：第二段在"文本宽 + 间隔"之后，必然还在可视区之外（见类文档）
            gap = fm.horizontalAdvance("测") * 7
            p.save()
            p.setClipRect(self.rect())
            p.drawText(round(self._offset), round(y), self._text)
            p.drawText(round(self._offset + tw + gap), round(y), self._text)
            p.restore()
        p.end()


class LyricLabel(QWidget):
    """歌词区：**单行、居中、大字**显示当前句；无歌词时显示一行提示。

    取代了原来的倒计时液晶框（用户："删除信息区倒计时显示，增加歌词显示取代它"）。
    §2026-09-20 用户："歌词居中；歌词显示一行即可，字体可以大一点"：
      · 由"当前行 + 下一行"两行改为**单行**（省下的高度归频谱）；
      · 水平**居中**（原来是左对齐）；
      · 字号 10pt → 13pt。

    实现要点：
      · 时间→行的映射交给 `core.lyrics.index_at()`（二分），绘制只认"当前下标"；
      · **只在行号变化时 `update()`** —— 主窗 200ms 刷一次位置，若每次都重绘，
        这个面板会一直无谓地刷（与频谱那次的空转问题同源）；
      · 超长行**不截断、不缩字号**（§8.231：用户"字号大小不能缩放，空间不够时
        把歌词截断成两段，依次显示"）—— 按当前宽度把整句切成若干段，唱到前一段末尾
        就整行换成下一段；歌词框高度始终只有一行。

    §2026-09-21 用户改版：歌词栏的"刷新小按钮"改为**悬浮款** —— 不占歌词栏布局
    （原窗口尺寸不变），平时隐藏，鼠标移到歌词栏（含按钮自身）上才浮现，位置贴
    在歌词栏右内侧（见 `attach_hover_button` / `_sync_btn`）。
    """

    LINE_H = 32            # 单行高（配 13pt 字）
    PAD = 2                # 上下留白（LINE_H + 2*PAD = 36px；用户：44px 太高，字体高度+8~12 就够）
    FONT_PT = 13           # 字号（用户要求比原来的 10pt 大；§8.231 起**不随歌词长短缩放**）
    BTN_MARGIN = 6         # 悬浮刷新按钮距歌词栏右缘的间距

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lines = []           # [(ms, text)]
        self._chars = []           # §8.141 [(ms, text, [(起始ms,时长ms,该段文字),…])] 逐字时间戳
        self._char_map = {}        # §8.149 {(起始ms, 文本): 逐字段} —— `lyrics.karaoke_frac` 要的查表
        self._pc = None            # §8.149 全曲"每字时长中位数"缓存（换曲重算）
        self._pos = 0              # §8.149 最近一次播放位置（毫秒，**引擎原值**，不含偏移）
        self._frac = 0.0           # §8.149 当前句"已唱几成" 0~1（**上次真画出去的那个值**）
        self._idx = -1
        self._offset_ms = 0        # §8.154 歌词偏移（正 = 提前；与桌面歌词同一套语义）
        self._est_ms = 0           # §8.154 补间用的"单调不回退"进度位置
        self._clock = QElapsedTimer()
        self._clock.start()
        self._pos_ts = 0           # 最近一次引擎位置到达时的 `_clock` 读数
        self._adv_ts = 0           # §8.156 引擎位置**真的变过**时的 `_clock` 读数（判"停了没"）
        self._playing = False      # §8.156 播放态 —— **暂停时不许补间**（见 `set_playing`）
        self._tween = QTimer(self)         # §8.154 补间节拍（只在有进度时跑）
        self._tween.setInterval(_TWEEN_MS)
        self._tween.timeout.connect(self._on_tween_tick)
        self._hint = "暂无歌词"
        self._pal = {}
        self._flat = False         # 2026-11-20（用户）：紧凑模式 → 不画歌词框底
        self._btn = None           # 悬浮刷新按钮（attach_hover_button 挂上）
        self._hover = False        # 鼠标是否在歌词栏上
        self._btn_hover = False    # 鼠标是否在悬浮按钮上
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        # §8.231：高度**只有一行**（用户："歌词框改完后太大了，严重影响原布局"）。
        self.setFixedHeight(self.LINE_H + self.PAD * 2)
        self._layout_key = None
        self._layout_val = [""]
        self.setToolTip("歌词随播放进度自动滚动（居中显示，超长句分两段依次显示，已唱部分变色）")
        self.set_theme(False)

    # ---------------------------------------------------------------- 数据
    def set_lines(self, lines, hint=None, chars=None):
        """整批换歌词（换曲时调用）。`lines` = [(毫秒, 文本)]，空表示无歌词。

        `chars`（§8.141）：这首歌的**逐字时间戳**（来自 .lrc 末尾的 `[wx:]` 行，
        见 `lyrics.parse_lrc_ex`）。§8.149 起本控件也用它做**逐字填充**（与桌面歌词同一份
        数学，见 `lyrics.karaoke_frac`），所以这里顺手建好查表 + 把中位数缓存清掉。
        """
        self._lines = list(lines or [])
        self._chars = list(chars or [])
        cmap = {}
        for c in self._chars:
            try:
                cmap[(int(c[0]), str(c[1]))] = c[2]
            except Exception:  # noqa: BLE001
                continue
        self._char_map = cmap
        self._pc = None
        self._pos = 0
        self._frac = 0.0
        self._est_ms = 0
        if hint is not None:
            self._hint = str(hint or "")
        self._idx = -1
        self.update()

    def set_position(self, pos_ms):
        """按播放位置推进当前行 + 逐字进度。

        §8.149 之前：只有**行号变了**才重绘（引擎一拍 200ms，每拍都刷这个面板是空转）。
        §8.149 之后：同一句里填充边界一直在走，所以还要看**进度**变没变 —— 门槛
        `_FILL_EPS` 挡掉的是"这一句已唱满、正等下一句"那种 frac 恒定的状态。
        §8.154 之后：位置来源改成"引擎 `position_changed`（≈10Hz）为主、200ms 那拍兜底"，
        并在两次之间用 `_on_tween_tick()` 把进度补出去（否则 5~10 步/秒，用户说"一顿一顿"）。
        """
        try:
            pos = int(pos_ms or 0)
        except Exception:  # noqa: BLE001
            pos = 0
        now = self._clock.elapsed()
        if pos != self._pos:
            self._adv_ts = now             # 引擎位置**真的往前了**（不是同一个值重报）
        self._pos = pos
        self._pos_ts = now
        self._apply(pos, pos)
        # 补间只在"有歌词 + 在播 + 引擎位置在推进"时才起搏。§8.156：暂停/停止时位置不再推进
        # （`_adv_ts` 会变陈），这里就别再起搏了 —— 否则本地时钟一路外推，就是那台"电平表"。
        if (self._lines and not self._tween.isActive() and self._playing
                and now - self._adv_ts <= _TWEEN_STALE_MS):
            self._tween.start()

    def set_playing(self, on):
        """§8.156 播放态 —— **暂停/停止时不许补间**。

        用户实报："停止或暂停播放时，歌词仍不停的染色半个字（像个横向电平表一样）"。
        补间是拿**本地时钟**在两次引擎位置之间往前外推的；引擎一停，位置不再推进，外推照涨，
        攒成"高水位"后又被判成回退清零 → 5Hz 反复扫（实测摆幅 **0.038 句宽** = 那个"半个字"）。
        所以播放态一关就：停节拍 + 把进度**退回引擎真值**（最多回退 ≈ 一拍，看不出来）。
        """
        on = bool(on)
        if on == self._playing:
            return
        self._playing = on
        if on:
            self._pos_ts = self._clock.elapsed()
            if self._lines and not self._tween.isActive():
                self._tween.start()
        else:
            self._tween.stop()
            self._resync()

    def playing(self):
        """§8.156：当前播放态（抽出来便于自检，不用截图判）。"""
        return bool(self._playing)

    def _resync(self):
        """§8.156：丢掉补间外推的那一截，进度回到**引擎真值**。"""
        self._est_ms = self._pos + int(self._offset_ms)
        self._apply(self._pos, self._pos)

    def set_lyric_offset(self, ms):
        """§8.154 歌词偏移（毫秒，**正 = 提前显示**）—— 与桌面歌词同一套语义、同一个值。

        用户："提前和延迟歌词时间对主窗口歌词不生效" —— 桌面歌词工具条上的「提前/延迟0.5秒」
        和歌词区右键菜单里的那两项都走这里（由 `main` 把桌面歌词窗的偏移镜像过来，
        见 `ui_desktop_lyric.py` 的 `offset_changed`）。

        改完**立刻按最近一次位置重算**：否则要等下一拍（最多 200ms）才看出来，用户会以为没反应
        （与桌面歌词 `set_offset()` 同一条理由）。
        """
        try:
            ms = int(ms or 0)
        except Exception:  # noqa: BLE001
            ms = 0
        if ms == self._offset_ms:
            return
        self._offset_ms = ms
        self._est_ms = self._pos + ms
        self._apply(self._pos, self._pos)

    def lyric_offset(self):
        """§8.154：当前歌词偏移（毫秒，正 = 提前）—— 抽出来便于自检，不用截图判。"""
        return int(self._offset_ms)

    def _on_tween_tick(self):
        """§8.154 补间节拍：`最近一次引擎位置 + 本地流逝时间` 当作**进度**位置。

        ⚠ 只喂进度（`_apply` 的第二个参数），行号仍用引擎原值 —— 估算最多超前 100ms
        （引擎一拍），若拿它判行号就会"歌词提前跳走"。
        ⚠ 用 `max()` 保证单调：引擎的 position 偶有 ±几毫秒抖动，回退会让已唱边界**倒着走**
        一下（看着像卡了一下）；`_est_ms` 只在换行时重置。
        ⚠ §8.156：引擎位置连续 `_TWEEN_STALE_MS` **没变过**（暂停/停止，或调用方忘了播报
        播放态）→ 停节拍 + 退回引擎真值。判据看的是"位置**变过没**"，不是"有没有被调进来"
        —— 暂停时那个 200ms 兜底仍会按**同一个**位置调进来，只看调用的话节拍永远停不下来。
        """
        now = self._clock.elapsed()
        if now - self._adv_ts > _TWEEN_STALE_MS:
            self._tween.stop()
            self._resync()
            return
        self._apply(self._pos, self._pos + int(now - self._pos_ts))

    def _apply(self, pos_idx, pos_frac):
        """按"行号位置 `pos_idx`" + "进度位置 `pos_frac`" 重算，**只在该重绘时**重绘。

        · 行号：`index_at(_, pos_idx + 偏移)`（二分）；
        · 进度：`karaoke_frac(_, _, 行号, pos_frac + 偏移)`（优先真逐字，否则估算封顶）；
        · `self._frac` 存的是**上次真画出去**的值（不是每次算出来的值）—— 否则摊到 30fps 之后
          每一小步都不到 `_FILL_EPS`，门槛会把**所有**重绘都吃掉（第一版就是这么写的，
          结果补间等于没接上）。存"已画值"则改动会自己累积，攒够 `_FILL_EPS` 才画一次。
        """
        off = int(self._offset_ms)
        i = _lyrics.index_at(self._lines, pos_idx + off) if self._lines else -1
        raw = pos_frac + off
        if i != self._idx or raw < self._est_ms - _TWEEN_BACK_MS:
            # 换行 / 明显回退（seek 或改了偏移）→ 单调基准重来，否则新位置会被旧的"高水位"挡住
            self._est_ms = raw
        else:
            self._est_ms = max(self._est_ms, raw)
        # §8.156：补间最多领先引擎 `_TWEEN_LEAD_MS`。引擎位置不再推进时（缓冲/暂停），
        # 本地时钟涨出来的那一截不许越过这条线 —— 否则高水位会一路往上爬。
        self._est_ms = min(self._est_ms, pos_idx + off + _TWEEN_LEAD_MS)
        frac = 0.0
        if i >= 0:
            if self._pc is None:
                self._pc = _lyrics.per_char_ms(self._lines)
            frac = _lyrics.karaoke_frac(self._lines, self._char_map, i,
                                        self._est_ms, self._pc) or 0.0
        if (i != self._idx) or (abs(frac - self._frac) >= _FILL_EPS):
            self._idx = i
            self._frac = float(frac)
            self.update()

    def karaoke_fraction(self):
        """§8.149：当前句"已唱几成" 0~1（抽出来便于测试，不用截图判颜色）。"""
        return float(self._frac)

    def lyric_lines(self):
        return list(self._lines)

    def lyric_chars(self):
        """§8.141：这首歌的逐字时间戳（没有则空列表），给桌面歌词做真·逐字填充。"""
        return list(self._chars)

    def current_index(self):
        return self._idx

    # ---------------------------------------------------------------- 主题
    def set_theme(self, dark, accent=None):
        """`accent`（2026-11-20 用户）：紧凑模式下歌词也用强调色 ——
        当前句用实色，待唱/提示用同色降透明度，不再是主题中性蓝灰。"""
        c = dict(InfoPanel._THEME_COLORS[bool(dark)])
        if accent:
            try:
                acc = QColor(accent)
                if acc.isValid():
                    c["lyric_cur"] = acc
                    nxt = QColor(acc)
                    nxt.setAlpha(150)
                    c["lyric_next"] = nxt
            except Exception:  # noqa: BLE001
                pass
        self._pal = c
        self.update()

    def set_flat(self, on):
        """2026-11-20（用户）：紧凑模式下去掉歌词框的底色/边框，只留文字。"""
        self._flat = bool(on)
        self.update()

    # ---------------------------------------------------------------- 悬浮刷新按钮
    def attach_hover_button(self, btn):
        """挂"悬浮刷新按钮"（§2026-09-21 用户改版）：按钮作为本控件的子控件，
        不占歌词栏布局（原窗口尺寸不变），平时隐藏，鼠标移到歌词栏或按钮上才浮现，
        位置贴在歌词栏右内侧。"""
        self._btn = btn
        btn.setParent(self)
        btn.installEventFilter(self)
        btn.hide()
        self._place_btn()

    def eventFilter(self, obj, event):
        if obj is self._btn and event.type() in (QEvent.Enter, QEvent.Leave):
            self._btn_hover = event.type() == QEvent.Enter
            self._sync_btn()
            return True
        return super().eventFilter(obj, event)

    def enterEvent(self, event):
        self._hover = True
        self._sync_btn()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        # 延迟一拍再判断：鼠标移向子按钮时会**先**触发本控件的 leave、子按钮的
        # enter 还没到 —— 等它到了再决定收不收，避免按钮闪现一下又消失。
        QTimer.singleShot(0, self._sync_btn)
        super().leaveEvent(event)

    def _sync_btn(self):
        """按"鼠标在歌词栏或按钮上"决定悬浮按钮显隐；显示时抬到最上层。"""
        if self._btn is None:
            return
        show = self._hover or self._btn_hover
        if show != self._btn.isVisible():
            self._btn.setVisible(show)
        if show:
            self._btn.raise_()

    def _place_btn(self):
        if self._btn is not None:
            self._btn.move(self.width() - self._btn.width() - self.BTN_MARGIN,
                           (self.height() - self._btn.height()) // 2)

    def resizeEvent(self, event):
        self._place_btn()
        super().resizeEvent(event)

    # ---------------------------------------------------------------- 绘制
    def display_state(self):
        """当前该显示什么：(文字, 用哪个颜色键)。抽出来便于测试，不用截图判颜色。

        三种状态：
          · 无歌词      → (提示文字, "hint")
          · 还没唱到第一句 → (首句, "lyric_next") —— 用次要色表示"待唱"，而不是留空
          · 正常        → (当前句, "lyric_cur")
        """
        if not self._lines:
            return (self._hint or "", "hint")
        i = self._idx
        if i < 0:
            return (self._lines[0][1], "lyric_next")
        if i >= len(self._lines):
            i = len(self._lines) - 1
        return (self._lines[i][1], "lyric_cur")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        c = self._pal or InfoPanel._THEME_COLORS[False]
        if not self._flat:
            p.setBrush(QColor(c["box"]))
            p.setPen(QColor(c["box_border"]))
            p.drawRoundedRect(0, 0, w - 1, h - 1, 10, 10)

        text, color_key = self.display_state()
        inner = max(10, w - 20)
        segs = self._layout_text(text, inner)
        p.setFont(QFont("微软雅黑", self.FONT_PT, QFont.Bold))
        fm = p.fontMetrics()

        # §8.149（用户第 1 条）：**当前句也做逐字填充** —— 先按"未唱色"整行画一遍，
        # 再把已唱的那一段裁出来用"已唱色"重画（卡拉 OK 的两遍画法，与桌面歌词同源）。
        # 只有"正在唱的这句"才有"已唱 / 未唱"之分：还没唱到第一句时整行是 `lyric_next`
        # （待唱色），无歌词提示同理，都不参与填充。
        # ⚠ 底稿**恒用"未唱色"**（`frac == 0` 时也是）—— 第一版写成"没开填就用当前句色"，
        # 于是每一句刚起头的那一拍整行都是"已唱色"（探针 F6 的像素计数就是这么暴露的）。
        frac = max(0.0, min(1.0, float(self._frac)))
        karaoke = (color_key == "lyric_cur")
        p.setPen(QColor(c["lyric_next"] if karaoke else c[color_key]))

        # §8.231：按整句已唱比例选"该显示哪一段"，并算出段内已唱比例。
        _seg_i, line, lf = self._pick_segment(segs, frac if karaoke else 0.0)
        # **水平居中**（用户 2026-09-20 要求）+ **垂直按墨迹居中**（用户 2026-09-21：
        # "歌词没有上下居中"）。`AlignCenter` 是按行盒（ascent+descent）居中的，
        # 而中文几乎没有下伸部 → 看起来会偏；这里用 `tightBoundingRect`（紧致字形框）
        # 反推基线。
        ink = _tight_rect(fm, line)
        y = (h - ink.height()) / 2.0 - ink.top()
        tw = fm.horizontalAdvance(line)
        x = 10 + (inner - tw) / 2.0
        p.drawText(round(x), round(y), line)
        if karaoke and lf > 0.0:
            p.save()
            p.setClipRect(QRectF(x, 0.0, tw * lf, float(h)))
            p.setPen(QColor(c[color_key]))
            p.drawText(round(x), round(y), line)
            p.restore()
        p.end()

    # ---------------------------------------------------------------- §8.231 分段
    @staticmethod
    def _wrap_lines(text, fm, width):
        """按 `fm` 在 `width` 内贪心切断：中文按字断，西文尽量整词搬走。

        返回的每一段都**放得下**（段宽 ≤ width），所以段数就是"这一句要分几屏"。
        """
        if not text:
            return [""]
        lines, cur = [], ""
        for ch in text:
            if not cur or fm.horizontalAdvance(cur + ch) <= width:
                cur += ch
                continue
            cut = cur.rfind(" ")
            if cut >= max(1, len(cur) // 2) and not ch.isspace():
                lines.append(cur[:cut])
                cur = cur[cut + 1:] + ch
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
        return lines or [""]

    def _layout_text(self, text, inner):
        """把当前句切成若干**放得下**的段，返回 `[段文本…]`。

        字号**固定 `FONT_PT`，不随长短缩放**（用户："字体大小不能缩放"）；不换行、
        不加省略号 —— 放不下就多切一屏，由 `_pick_segment()` 按唱到的位置翻页。
        结果按 (文本, 宽度) 缓存：200ms 那拍和补间 30fps 都会进来，不缓存等于每帧重排。
        """
        key = (text, int(inner))
        if key == self._layout_key:
            return self._layout_val
        fm = QFontMetrics(QFont("微软雅黑", self.FONT_PT, QFont.Bold))
        val = self._wrap_lines(text, fm, inner)
        self._layout_key = key
        self._layout_val = val
        return val

    @staticmethod
    def _pick_segment(segs, frac):
        """按**整句**已唱比例 `frac` 选"此刻显示哪一段"，返回 `(段号, 段文本, 段内已唱比例)`。

        `frac` 是整句的进度（0~1），先换算成"已唱几个字"，再按每段的字数分布落到某一段；
        段内比例 = 本段已唱字数 / 本段字数。没开始唱（`frac<=0`）就显示第一段。
        段与段之间是**硬切**（唱满上一段才换），不做动画 —— 与 30fps 补间兼容、不会抖。
        """
        if not segs:
            return 0, "", 0.0
        try:
            frac = max(0.0, min(1.0, float(frac)))
        except Exception:  # noqa: BLE001
            frac = 0.0
        total = sum(len(s) for s in segs) or 1
        used = frac * total
        start = 0
        for k, seg in enumerate(segs):
            n = len(seg)
            if used < start + n or k == len(segs) - 1:
                return k, seg, max(0.0, min(1.0, (used - start) / max(1, n)))
            start += n
        return len(segs) - 1, segs[-1], 1.0


class InfoPanel(QWidget):
    """信息区：文件名（跑马灯）+ 频谱 + 歌词。

    与原实现的差异（都是因为单分区/解耦 + 本轮需求）：
      · 配色不再按 zone_id 分支，改为内部中性配色表；
      · 滚轮调音量不再去 `self.window()._set_audio_volume`（跨窗耦合），
        改为调用构造时传入的 `on_volume_step(delta)` 回调；
      · **倒计时换成歌词**（用户 2026-09-20 要求），对外接口相应改为
        `set_lyric()` / `set_lyric_position()`；歌词为单行居中大字；
      · §2026-09-21 歌词栏右侧多了个透明背景的刷新小按钮，点击请求"搜歌词"
        （`lyric_search_requested` 信号，谁接谁负责开窗 —— 面板不碰桥接与播放状态）。
    """

    lyric_search_requested = Signal()      # 点了歌词栏那个小刷新按钮
    desktop_lyric_toggled = Signal(bool)   # §2026-09-24 点了曲名右侧那个「词」开关
    # §2026-09-24（用户第 2 轮）："锁定歌词可以在「词」按钮上增加右键开关（与洛雪逻辑一样）"
    desktop_lyric_lock_toggled = Signal(bool)
    # §8.149（用户第 3 轮）：**歌词显示区右键菜单**的动作 —— 内容全是"桌面歌词的相关选项"。
    # 参数是动作 id：`toggle` / `topmost` / `lock` / `offset_advance` / `offset_delay` /
    # `font_down` / `font_up` / `bright_down` / `bright_up`（见 `lyric_menu()`）。
    # 用**一个**信号带 id，而不是九个信号：菜单项是从同一个列表生成的，加/删一项只改一处，
    # 组合根那边也只需一个分发函数。
    desktop_lyric_action = Signal(str)
    eq_panel_requested = Signal()          # §8.169 点了曲名左侧那个「EQ」按钮（开/收 EQ 浮窗）

    # 中性配色表（用户："用正常的白色或浅灰就行"）。
    #   panel       信息框底色      box          频谱框/歌词框底色
    #   border      信息框描边      box_border   控件描边
    #   name        曲名文字色      spec         频谱柱颜色
    #   lyric_cur   歌词当前行      lyric_next   歌词下一行
    #   hint        无歌词时的提示文字
    #   dtl_off     「词」开关**未启用**（用户："中灰 / 浅灰"）
    #   dtl_on      「词」开关**已启用**（用户："黑 / 白"）
    _THEME_COLORS = {
        False: {"panel": "#ffffff", "border": "#dcdcdc", "box": "#f2f2f2",
                "surface": "#f7f7fa",
                "box_border": "#e2e2e2", "name": "#333333", "spec": "#4a90c2",
                "lyric_cur": "#1f4f7a", "lyric_next": "#6a6a72", "hint": "#7c7c86",
                "dtl_off": "#a8a8ae", "dtl_on": "#1a1a1a"},
        True: {"panel": "#303030", "border": "#3f3f3f", "box": "#232323",
               "surface": "#26262a",
               "box_border": "#3a3a3a", "name": "#e0e0e0", "spec": "#5a9fd4",
               "lyric_cur": "#8ecdf7", "lyric_next": "#a8a8b2", "hint": "#90909a",
               "dtl_off": "#7c7c84", "dtl_on": "#f5f5f5"},
    }

    def __init__(self, color="#4FC3F7", meter=None, on_volume_step=None, parent=None):
        super().__init__(parent)
        self._color_hex = color or "#4FC3F7"
        # 2026-11-22（用户）：频谱颜色不再提供设置 —— 统一跟随背景自适应。
        self._spec_hex = ""
        self._spec_hi_hex = ""
        self._dark = False
        self._flat = False             # 2026-11-20（用户）：紧凑模式 → 透明信息区
        self._accent = ""              # 紧凑模式频谱/歌词用的强调色
        self._pal = None
        self._dtl_locked = False       # 桌面歌词「词」开关的"锁定"态（右键切换）
        # §8.149：桌面歌词的"置顶"态 —— 本面板自己看不到（窗口在组合根那边），由
        # `set_desktop_lyric_topmost()` 从外部同步，供歌词区右键菜单决定显示"置顶/取消置顶"。
        self._dtl_topmost = False
        self._meter = meter
        self._on_volume_step = on_volume_step
        self.setObjectName("audioInfoPanel")
        # **必须显式打开**：`InfoPanel` 是 QWidget 的直接子类、又没有自己重写 paintEvent，
        # Qt 对这类窗口部件**不会**绘制样式表里的 background/border（实测底色为窗口灰
        # 240,240,240，而不是设计的蓝 47,127,214）——结果白天模式下白色曲名压在浅灰底上，
        # 基本看不见。打开这个属性后，`set_theme()` 里那套"蓝色面板 / 深蓝面板"才真正生效。
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 8)
        lay.setSpacing(4)

        # ---- 曲名行：左侧预留位 + 曲名 + 右侧「词」开关 ----
        # §2026-09-24 用户：「播放器歌词开关（桌面歌词）放在曲名显示区域右侧，悬浮透明背景，
        # 一个「词」字按钮，亮暗两套色：未启用=中灰/浅灰、启用=黑/白；歌名显示区域略微缩小
        # （**两侧同步缩小、保持居中**），左侧空出来的位置以后还能加个别按钮（例如 EQ）。"
        #
        # 做法：曲名行改成三段 [左预留位][曲名(吃掉剩余宽度)][右开关位]，**两侧同宽**
        # （`_DTL_SIDE`）—— 这样曲名仍然是光学居中的，也天然给左侧留好了等宽的空槽。
        self.lbl_file = ScrollingLabel()
        self.lbl_file.setToolTip("当前播放曲目（超长自动滚动）")
        _name_row = QHBoxLayout()
        _name_row.setContentsMargins(0, 0, 0, 0)
        _name_row.setSpacing(0)
        self._name_slot_left = QWidget()          # §8.169 起：这里放「EQ」按钮（原来是空预留槽）
        self._name_slot_left.setFixedWidth(_DTL_SIDE)
        _lsl = QHBoxLayout(self._name_slot_left)
        _lsl.setContentsMargins(0, 0, 0, 0)
        _lsl.setSpacing(0)
        # §8.169（用户）："增加一个按钮「EQ」，在播放器窗口左上、歌名行左侧" ——
        #   正是 §8.128 预留的那个 24px 左槽，恰好是右边「词」按钮的**对称位**。
        #   左键 → 开/收 EQ 小浮窗；外观反映**开关状态**（与「词」两态同款：
        #   未启用=中灰/浅灰、启用=黑/白+加粗）。Qt 后端没有 EQ → 置灰 + 提示。
        self.btn_eq = QPushButton("EQ")
        self.btn_eq.setObjectName("eqSwitch")
        self.btn_eq.setFixedSize(_DTL_BTN, _DTL_BTN)
        self.btn_eq.setCursor(Qt.PointingHandCursor)
        self.btn_eq.setFocusPolicy(Qt.NoFocus)
        self.btn_eq.clicked.connect(self.eq_panel_requested.emit)
        _lsl.addWidget(self.btn_eq)
        _lsl.addStretch(1)
        _name_row.addWidget(self._name_slot_left)
        _name_row.addWidget(self.lbl_file, 1)
        _right_slot = QWidget()
        _right_slot.setFixedWidth(_DTL_SIDE)
        _rsl = QHBoxLayout(_right_slot)
        _rsl.setContentsMargins(0, 0, 0, 0)
        _rsl.setSpacing(0)
        _rsl.addStretch(1)
        self.btn_desktop_lyric = QPushButton("词")
        self.btn_desktop_lyric.setObjectName("desktopLyricSwitch")
        self.btn_desktop_lyric.setCheckable(True)
        self.btn_desktop_lyric.setFixedSize(_DTL_BTN, _DTL_BTN)
        self.btn_desktop_lyric.setCursor(Qt.PointingHandCursor)
        self.btn_desktop_lyric.setFocusPolicy(Qt.NoFocus)
        self.btn_desktop_lyric.toggled.connect(self._on_desktop_lyric_toggled)
        # §2026-09-24（用户第 2 轮）：**右键**「词」= 切换桌面歌词的"锁定"（鼠标穿透）。
        # 用户原话："锁定歌词可以在「词」按钮上增加右键开关（与洛雪逻辑一样）"——
        # 洛雪那边是全局热键，我们没有热键系统，右键同一个按钮是最省事又不用记快捷键的做法。
        # 用 `CustomContextMenu` 而不是重写 `contextMenuEvent`：不用为了右键再建一个子类。
        self.btn_desktop_lyric.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_desktop_lyric.customContextMenuRequested.connect(self._on_dtl_context)
        _rsl.addWidget(self.btn_desktop_lyric, 0, Qt.AlignVCenter)
        _name_row.addWidget(_right_slot)
        lay.addLayout(_name_row)
        self._sync_desktop_lyric_btn()

        # 频谱占主要高度；下面是歌词区（取代了原来的倒计时液晶框）
        self._spectrum = SpectrumWidget()
        self._spectrum.setMinimumHeight(54)
        # §2026-09-21（用户第 2 条）：点频谱区 = 在"频谱 ⇄ 封面"之间切换
        self._spectrum.setToolTip("点击可切换「频谱 / 封面」")
        self._spectrum.clicked.connect(self._spectrum.toggle_cover)
        lay.addWidget(self._spectrum, 1)

        self.lyric = LyricLabel()
        self._lyric_row = QHBoxLayout()
        self._lyric_row.setContentsMargins(0, 0, 0, 0)
        self._lyric_row.setSpacing(4)
        self._lyric_row.addWidget(self.lyric, 1)
        # §2026-09-21（用户改版）：歌词栏刷新按钮改为**悬浮款** ——
        # 不再占歌词栏布局（原窗口尺寸不变），平时隐藏，鼠标移到歌词栏上才浮现，
        # 位置贴在歌词栏右内侧。样式保持透明、圆形、悬停给一层半透明灰。
        self.btn_lyric_search = QPushButton()
        self.btn_lyric_search.setFixedSize(20, 20)
        self.btn_lyric_search.setCursor(Qt.PointingHandCursor)
        self.btn_lyric_search.setFlat(True)
        self.btn_lyric_search.setToolTip("歌词不对 / 没搜到？点这里手动搜一搜，选一版替换\n"
                                        "（也可以切到「封面搜索」页换一张封面）")
        self.btn_lyric_search.setStyleSheet(
            "QPushButton { border:none; background:transparent; border-radius:10px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.30); }"
            "QPushButton:pressed { background:rgba(128,128,128,0.45); }")
        self.btn_lyric_search.clicked.connect(self.lyric_search_requested.emit)
        self.lyric.attach_hover_button(self.btn_lyric_search)
        # §8.149（用户第 3 轮）：歌词显示区**右键** = 桌面歌词快捷操作菜单。
        # 用 `CustomContextMenu`（与「词」按钮同款做法），不必为右键再建子类。
        self.lyric.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lyric.customContextMenuRequested.connect(self._on_lyric_context)
        lay.addLayout(self._lyric_row)

        self.set_theme(False)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick_spectrum)
        self._timer.start()

    # ---------------------------------------------------------------- 频谱
    def _tick_spectrum(self):
        """把**真频谱**数据喂给频谱柱。

        数据来自 `ListMeter.bands`（对解码 PCM 做 FFT 得到的各频带能量）。
        拿不到数据（没在播 / 没有分析器）时传空列表让柱子落下 ——
        **绝不回退到假动画**：那正是这次要替换掉的东西。
        """
        bands = None
        try:
            meter = self._meter
            if meter is not None:
                got = getattr(meter, "bands", None)
                if got is not None:
                    bands = list(got)
        except Exception:  # noqa: BLE001
            bands = None
        self._spectrum.set_bands(bands or [])

    # ---------------------------------------------------------------- 滚轮调音量
    def wheelEvent(self, event):
        """滚轮调节总音量（每格 8%）"""
        delta = event.angleDelta().y()
        if delta == 0 or self._on_volume_step is None:
            super().wheelEvent(event)
            return
        try:
            self._on_volume_step(8 if delta > 0 else -8)
            event.accept()
        except Exception:  # noqa: BLE001
            super().wheelEvent(event)

    # ---------------------------------------------------------------- 主题
    def set_theme(self, dark, flat=False):
        """主题切换：背景 + 文本 + 频谱/歌词配色。

        §2026-09-20 用户："信息框背景色和控件的背景色用正常的白色或浅灰就行"。
        于是把原来那套"分区蓝/绿面板 + 半透明控件底"整体换成中性色：
        面板 = 白（白天）/ 深灰（夜间）；面板内的频谱框、歌词框 = 浅灰 / 更深的灰。

        `flat=True`（2026-11-20 用户，紧凑模式）：信息区、频谱、歌词三块都去掉
        自己的底色/边框，统一透出整窗背景 —— 不再各是一张颜色不同的"卡片"。
        """
        self._dark = bool(dark)
        self._flat = bool(flat)
        c = self._THEME_COLORS[bool(dark)]
        self._pal = c
        accent = ""
        if self._flat:
            # 2026-11-20（用户）：紧凑模式的频谱与歌词统一用强调色
            try:
                accent = str(_theme.runtime_accent(self._dark) or "")
            except Exception:  # noqa: BLE001
                accent = ""
        self._accent = accent
        if self._flat:
            self.setStyleSheet(
                "#audioInfoPanel{ background:transparent; border:none; }")
        else:
            self.setStyleSheet(
                f"#audioInfoPanel{{ background:{c['panel']};"
                f" border:1px solid {c['border']}; border-radius:10px; }}")
        self.lbl_file.set_theme(c["name"])
        # 2026-11-22（用户）：频谱统一跟随背景自适应（亮底近黑、暗底近白），
        # 不再读取"波谷/波峰颜色"设置。
        bg = QColor(c["surface"]) if self._flat else QColor(c["panel"])
        spec = (QColor(14, 16, 20) if bg.lightnessF() >= 0.5
                else QColor(240, 243, 248))
        self._spectrum.set_color(spec)
        self._spectrum.set_color_hi("")
        self._spectrum.set_bg(QColor(0, 0, 0, 0) if self._flat else QColor(c["box"]))
        # §8.237：频谱右键菜单也跟随主题（背景/文字/边框/高亮）
        self._spectrum.set_menu_theme(c["panel"], c["name"], c["border"], spec)
        self.lyric.set_theme(self._dark, accent=accent or None)
        self.lyric.set_flat(self._flat)
        self._sync_desktop_lyric_btn()     # 「词」开关的两态颜色也跟着主题换
        # §8.169：曲名行左侧那个「EQ」按钮同理 —— 换主题必须重摆一次字色
        self.refresh_eq_button(getattr(self, "_eq_on", False),
                               getattr(self, "_eq_available", True))
        # 图标分黑/白两套，跟着主题换（否则黑夜下深色图标压在深底上等于看不见）
        if main_icon_path is not None and hasattr(self, "btn_lyric_search"):
            try:
                self.btn_lyric_search.setIcon(
                    QIcon(main_icon_path("rotate_cw", self._dark)))
                self.btn_lyric_search.setIconSize(self.btn_lyric_search.size() * 0.78)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 桌面歌词开关
    def _on_desktop_lyric_toggled(self, on):
        self._sync_desktop_lyric_btn()
        self.desktop_lyric_toggled.emit(bool(on))

    def _on_dtl_context(self, _pos=None):
        """右键「词」= 切换**锁定**（用户第 2 轮："与洛雪逻辑一样"）。

        锁定态由窗口那边真正生效（鼠标穿透），这里只负责发请求 ——
        真实状态由 `set_desktop_lyric_locked()` 回灌（谁改的谁负责把状态说清楚）。
        """
        self.desktop_lyric_lock_toggled.emit(not bool(self._dtl_locked))

    def set_desktop_lyric_locked(self, locked):
        """外部同步"锁定"态（只影响本按钮的提示文字，不回流信号）。"""
        self._dtl_locked = bool(locked)
        self._sync_desktop_lyric_btn()

    def desktop_lyric_locked(self):
        return bool(self._dtl_locked)

    def _sync_desktop_lyric_btn(self):
        """「词」开关的观感。

        2026-11-18（用户）：不再盖"淡锁"图标，改用字色表达三种状态 ——
        关闭 = 中灰/浅灰；开启 = 主题前景色（黑夜白 / 白天黑）；锁定 = 强调色。
        """
        btn = getattr(self, "btn_desktop_lyric", None)
        if btn is None:
            return
        c = self._pal or self._THEME_COLORS[bool(self._dark)]
        on = bool(btn.isChecked())
        locked = bool(getattr(self, "_dtl_locked", False))
        tip = f"桌面歌词：{'开' if on else '关'}（点击{'关闭' if on else '打开'}）"
        tip += "\n右键：锁定 / 解锁（锁定后鼠标穿透，点得到下面的窗口）"
        if on and locked:
            tip += "\n当前：**已锁定**"
        btn.setToolTip(tip)
        if on and locked:
            col = self._color_hex or c["spec"]
        else:
            col = c["dtl_on"] if on else c["dtl_off"]
        btn.setStyleSheet(
            "QPushButton#desktopLyricSwitch {"
            " border:none; background:transparent; border-radius:10px;"
            # §8.137（用户）：字号 11 → 13（"加两个字号"）
            " padding:0px; font-size:13px;"
            f" color:{col};"
            f" font-weight:{'bold' if on else 'normal'}; }}"
            "QPushButton#desktopLyricSwitch:hover { background:rgba(128,128,128,0.30); }"
            "QPushButton#desktopLyricSwitch:pressed { background:rgba(128,128,128,0.45); }")

    def refresh_eq_button(self, on=False, available=True):
        """§8.169：把「EQ」按钮摆成当前状态（字色/字重与「词」两态同款）。

        `available=False`（Qt 后端没有 EQ 能力）→ **置灰** + 光标变箭头 + 提示写明原因，
        不做"点了没反应"这种哑巴交互。

        ⚠ 换主题后必须再调一次（否则黑字配深底看不见 —— §8.155 的坑），
        所以 `ui_player_window._apply_theme` 里也接了一处。
        """
        btn = getattr(self, "btn_eq", None)
        if btn is None:
            return
        self._eq_on = bool(on)
        self._eq_available = bool(available)
        c = self._pal or self._THEME_COLORS[bool(self._dark)]
        btn.setEnabled(bool(available))
        btn.setCursor(Qt.PointingHandCursor if available else Qt.ArrowCursor)
        if not available:
            tip = ("均衡器：当前播放后端（Qt）**不支持 EQ**\n"
                   "改用 mpv 后端即可（AV_AUDIO_BACKEND=mpv）")
        else:
            tip = "均衡器：%s（点击%s面板）" % ("开" if on else "关",
                                              "收起" if on else "打开")
        btn.setToolTip(tip)
        col = c["dtl_on"] if (on and available) else c["dtl_off"]
        btn.setStyleSheet(
            "QPushButton#eqSwitch {"
            " border:none; background:transparent; border-radius:10px;"
            " padding:0px; font-size:11px;"
            " color:%s; font-weight:%s; }"
            "QPushButton#eqSwitch:hover { background:rgba(128,128,128,0.30); }"
            "QPushButton#eqSwitch:pressed { background:rgba(128,128,128,0.45); }"
            % (col, "bold" if (on and available) else "normal"))

    def eq_button_state(self):
        """探针用：(on, available)"""
        return (bool(getattr(self, "_eq_on", False)),
                bool(getattr(self, "_eq_available", True)))

    def set_desktop_lyric_on(self, on):
        """外部同步开关状态（**不回发** `desktop_lyric_toggled`，避免信号回环）。"""
        btn = getattr(self, "btn_desktop_lyric", None)
        if btn is None:
            return
        if btn.isChecked() != bool(on):
            btn.blockSignals(True)
            btn.setChecked(bool(on))
            btn.blockSignals(False)
        self._sync_desktop_lyric_btn()

    def desktop_lyric_on(self):
        """当前「词」开关是开是关。"""
        btn = getattr(self, "btn_desktop_lyric", None)
        return bool(btn is not None and btn.isChecked())

    def set_desktop_lyric_topmost(self, on):
        """外部同步"置顶"态（只影响歌词区右键菜单的文案，不发信号）。"""
        self._dtl_topmost = bool(on)

    def desktop_lyric_topmost(self):
        return bool(self._dtl_topmost)

    # ---------------------------------------------------------------- 歌词区右键菜单（§8.149）
    def lyric_menu(self):
        """构造歌词显示区右键菜单（**只构造、不弹出** —— 探针可直接查菜单项）。

        §8.149（用户第 3 轮）："增加右键功能，内容为桌面歌词的相关选项"，分组就是用户给的
        那几条竖线：
            开启/关闭桌面歌词、置顶/取消置顶、锁定/取消锁定 | 歌词提前0.5秒、歌词延迟0.5秒
            | 减小字体、增大字体 | 减小歌词亮度、增大歌词亮度
        三处开关的**文案随当前状态变**（开⇄关、置顶⇄取消置顶、锁定⇄取消锁定）；偏移/字号/
        亮度这六项是"动作"，没有勾选态。

        拆成"构造"与"弹出"两步是为了可测：`QMenu.exec()` 是原生阻塞调用，探针没法在真的弹
        菜单的同时检查菜单项（列表窗的 `build_tab_menu()` 同一套做法）。
        """
        on = self.desktop_lyric_on()
        locked = bool(self._dtl_locked)
        top = bool(self._dtl_topmost)
        menu = QMenu(self)
        try:                                   # 弹出层不继承窗口 QSS，得单独套主题（§2026-09-23）
            menu.setStyleSheet(config.menu_qss(bool(self._dark)))
        except Exception:  # noqa: BLE001
            pass
        acts = []
        for key, text in (
                ("toggle", "关闭桌面歌词" if on else "开启桌面歌词"),
                ("topmost", "取消置顶" if top else "置顶"),
                ("lock", "取消锁定" if locked else "锁定"),
                (None, ""),                                       # 分隔线
                ("offset_advance", "歌词提前0.5秒"),
                ("offset_delay", "歌词延迟0.5秒"),
                (None, ""),
                ("font_down", "减小字体"),
                ("font_up", "增大字体"),
                (None, ""),
                ("bright_down", "减小歌词亮度"),
                ("bright_up", "增大歌词亮度"),
        ):
            if key is None:
                menu.addSeparator()
                continue
            a = menu.addAction(text)
            a.setData(key)
            acts.append(a)
        return menu, acts

    def _on_lyric_context(self, pos=None):
        """右键歌词区 → 弹出桌面歌词快捷菜单（弹在鼠标处）。"""
        menu, _acts = self.lyric_menu()
        gp = QCursor.pos()
        if pos is not None:
            try:
                gp = self.lyric.mapToGlobal(pos)
            except Exception:  # noqa: BLE001
                pass
        chosen = menu.exec(gp)
        if chosen is None:
            return
        key = str(chosen.data() or "")
        if key:
            self.desktop_lyric_action.emit(key)

    # ---------------------------------------------------------------- 对外
    def set_file(self, name, playing):
        """设置当前曲目名；播放中超宽则水平滚动，停止/暂停静态显示"""
        self.lbl_file.set_text(name or "—", bool(playing))

    def set_lyric(self, lines, hint="暂无歌词", chars=None):
        """整批换歌词（换曲时调用）。`lines` = [(毫秒, 文本)]，空 = 无歌词。
        `chars`（§8.141）= 逐字时间戳（见 `lyrics.parse_lrc_ex`）。"""
        self.lyric.set_lines(lines, hint=hint, chars=chars)

    def set_cover(self, image):
        """§2026-09-21（用户第 2 条）：设置当前曲目的封面（QImage）。None = 没有封面。"""
        self._spectrum.set_cover(image)

    def has_cover(self):
        return self._spectrum.has_cover()

    def showing_cover(self):
        return self._spectrum.showing_cover()

    def set_lyric_position(self, pos_ms):
        """按播放位置推进歌词当前行"""
        self.lyric.set_position(pos_ms)

    def set_lyric_offset(self, ms):
        """§8.154：歌词偏移（正 = 提前）—— 与桌面歌词同一个值（由 `main` 镜像过来）。"""
        self.lyric.set_lyric_offset(ms)

    def set_lyric_playing(self, on):
        """§8.156：播放态 —— 暂停/停止时内部 `LyricLabel` 会停掉补间（否则进度自己往前扫）。"""
        self.lyric.set_playing(on)

    def lyric_playing(self):
        """§8.156：当前播放态。"""
        return self.lyric.playing()

    def lyric_offset(self):
        """§8.154：当前歌词偏移（毫秒，正 = 提前）。"""
        return self.lyric.lyric_offset()

    def lyric_lines(self):
        return self.lyric.lyric_lines()

    def lyric_text(self):
        """当前该显示的歌词文本（2.0 播放条左侧用）。

        无歌词返回空串（不把"暂无歌词"之类的提示搬到播放条上）；
        还没唱到第一句时返回首句（与信息区 `display_state()` 的原逻辑一致）。
        """
        try:
            if not self.lyric.lyric_lines():
                return ""
            return str(self.lyric.display_state()[0] or "")
        except Exception:  # noqa: BLE001
            return ""

    def lyric_index(self, pos_ms=0):
        """当前该高亮第几行歌词（2.0 播放模式用）；无歌词 / 未到首句返回 -1。

        与 `LyricLabel._apply()` 同口径：位置 + 歌词偏移后再二分。
        """
        try:
            lines = self.lyric.lyric_lines()
            if not lines:
                return -1
            return _lyrics.index_at(
                lines, int(pos_ms or 0) + int(self.lyric.lyric_offset()))
        except Exception:  # noqa: BLE001
            return -1

    def lyric_chars(self):
        """§8.141：逐字时间戳（转发给内部 `LyricLabel`）"""
        return self.lyric.lyric_chars()
