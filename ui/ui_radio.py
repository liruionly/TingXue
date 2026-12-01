# -*- coding: utf-8 -*-
"""「随便听听」分类页（2026-11-16 用户）。

口径：
  · 左栏「随便听听」不再是"点一下直接播"，而是进这个**分类网格**；
  · 分类按口味权重排列（听过的曲风对应分类自动靠前）；
  · 点某个分类 → 后台按「猜你喜欢」的画像权重，从该分类的公开榜随机挑 30 首播放。

分类定义、权重与取歌逻辑都在 `core/recommend.py`（`category_list` / `category_radio`），
本文件只负责展示与发信号，不碰网络。
"""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

import config

try:
    import recommend as _recommend
except ImportError:  # pragma: no cover
    from core import recommend as _recommend

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme


def _hex(v) -> str:
    if isinstance(v, QColor):
        return v.name()
    return str(v or "#000000")


class _CatCard(QFrame):
    """一张分类卡：名称 + 一句说明。整卡可点。"""

    clicked = Signal(str)

    def __init__(self, cat, parent=None):
        super().__init__(parent)
        self.setObjectName("radioCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(88)
        self._key = str((cat or {}).get("key") or "")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)
        name = QLabel(str((cat or {}).get("name") or ""))
        name.setObjectName("radioName")
        desc = QLabel(str((cat or {}).get("desc") or ""))
        desc.setObjectName("radioDesc")
        desc.setWordWrap(True)
        lay.addWidget(name)
        lay.addWidget(desc)
        lay.addStretch(1)
        self.setToolTip(f"{name.text()} · {desc.text()}\n点击按你的口味随机播放")

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self._key)
        super().mouseReleaseEvent(e)

    def set_selected(self, on):
        """选中态：边框高亮由 QSS 的 `[selected="true"]` 负责。"""
        self.setProperty("selected", "true" if on else "false")
        st = self.style()
        st.unpolish(self)
        st.polish(self)
        self.update()


class _BusyOverlay(QWidget):
    """推荐中的整页遮罩：半透明底 + 沙漏图标 + 文案。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dark = True
        self._snapshot = None                    # 打开遮罩前的整页快照
        self._accent = QColor("#4FC3F7")
        self._fg = QColor("#E6E6E6")
        # 2026-11-23（用户）：原来手绘的两个三角看着像"暂停"，改成图标库里的
        # `hourglass_not_done.png`（打包后走 :/icons/ 单文件资源）。
        self._icon = QPixmap(config.icon_path("hourglass_not_done.png"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        lay.addSpacing(96)                       # 给上方沙漏图标留位置
        self.text_label = QLabel("正在为您推荐…", self)
        self.text_label.setObjectName("radioBusyText")
        self.text_label.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.text_label)
        lay.addStretch(1)

    def set_text(self, text):
        self.text_label.setText(str(text or "正在为您推荐…"))

    def set_snapshot(self, pixmap):
        self._snapshot = pixmap
        self.update()

    def set_colors(self, accent, fg, dark):
        self._accent = QColor(accent)
        self._fg = QColor(fg)
        self._dark = bool(dark)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if self._snapshot is not None and not self._snapshot.isNull():
            p.drawPixmap(self.rect(), self._snapshot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 150) if self._dark
                   else QColor(255, 255, 255, 190))
        # 沙漏图标画在文案正上方（原图 64×64，显示 56×56，保持清晰）
        tr = self.text_label.geometry()
        cx = self.width() / 2.0
        side = 56.0
        top = float(max(24, tr.top() - 78))
        if not self._icon.isNull():
            p.drawPixmap(int(cx - side / 2.0), int(top),
                         int(side), int(side), self._icon)
        p.end()


class RadioPage(QWidget):
    """分类网格页。点分类只发信号，挑歌与播放由 MainShell 接线。"""

    category_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("radioRoot")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.dark = True
        self._cards = []
        self._selected_key = ""       # 点过的分类：列表不变就一直高亮（切页也保持）
        self._busy = False            # 正在推荐：整页变暗、禁止再点
        self._pending_key = ""
        self._build()

    # ---------------------------------------------------------------- 构建
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self.scroll)

        body = QWidget()
        body.setObjectName("radioBody")
        self.scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(14)

        title = QLabel("随便听听")
        title.setObjectName("radioTitle")
        sub = QLabel("挑一个分类，按你的口味随机 30 首")
        sub.setObjectName("radioSub")
        lay.addWidget(title)
        lay.addWidget(sub)

        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 6, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(12)
        lay.addLayout(self.grid)

        self.hint = QLabel("正在按你的口味排分类…")
        self.hint.setObjectName("radioHint")
        lay.addWidget(self.hint)
        lay.addStretch(1)

        # 2026-11-17（用户）：点分类后整页变暗 + 大沙漏，既防连点也告诉用户在等
        self._busy_timer = QTimer(self)
        self._busy_timer.setSingleShot(True)
        self._busy_timer.setInterval(250)          # 短防抖：双击只发一次请求
        self._busy_timer.timeout.connect(self._fire_pending)
        self._overlay = _BusyOverlay(self)
        self._ov_text = self._overlay.text_label
        self._overlay.hide()

    # ---------------------------------------------------------------- 外部
    def refresh_categories(self):
        """重新算权重并重建卡片（进入本页时调用）；选中项保持不变。"""
        try:
            cats = _recommend.category_list()
        except Exception:  # noqa: BLE001
            cats = []
        self._render(cats)

    def set_categories(self, cats):
        """外部（后台亲和分扫完）直接给排好序的分类列表。"""
        self._render(list(cats or []))

    def select_category(self, key):
        """设置选中分类；列表里没有这个键时清空。"""
        key = str(key or "")
        if key and not any(c._key == key for c in self._cards):
            key = ""
        self._selected_key = key
        for c in self._cards:
            c.set_selected(c._key == key)

    def selected_key(self) -> str:
        return self._selected_key

    def set_status(self, text):
        self.hint.setText(str(text or ""))
        self.hint.setVisible(bool(text))

    def set_dark_mode(self, dark):
        self.dark = bool(dark)
        self._apply_style()

    def _render(self, cats):
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        self._cards = []
        if not cats:
            self.hint.setText("分类暂时不可用，稍后再试")
            self.hint.setVisible(True)
            return
        cols = 4
        for i, cat in enumerate(cats):
            card = _CatCard(cat, self)
            card.clicked.connect(self._on_card)
            self.grid.addWidget(card, i // cols, i % cols)
            self._cards.append(card)
        # 保持之前点过的分类高亮；分类里已经没有它才自然清空
        self.select_category(self._selected_key)
        self.hint.setText("")
        self.hint.setVisible(False)
        self._apply_style()

    def _on_card(self, key):
        if self._busy:
            return                      # 推荐中：整页变暗，不再响应
        self.select_category(key)
        self._pending_key = str(key or "")
        self._busy_timer.start()        # 250ms 防抖：期间再点别的分类会直接换目标

    def _fire_pending(self):
        key = self._pending_key
        self._pending_key = ""
        if not key or self._busy:
            return
        self.set_busy(True)
        self.category_requested.emit(key)

    def set_busy(self, on, text="正在为您推荐…"):
        """推荐中：整页盖一层半透明遮罩 + 大沙漏，挡住所有分类点击。"""
        self._busy = bool(on)
        if on:
            self._ov_text.setText(str(text or "正在为您推荐…"))
            self._overlay.hide()
            self._overlay.setGeometry(self.rect())
            # 先抓一张"没变暗"的整页快照垫在遮罩下，半透明才能看出底下是分类页
            try:
                self._overlay.set_snapshot(self.grab())
            except Exception:  # noqa: BLE001
                self._overlay.set_snapshot(None)
            self._overlay.show()
            self._overlay.raise_()
        else:
            self._busy_timer.stop()
            self._overlay.hide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_overlay"):
            self._overlay.setGeometry(self.rect())

    def _apply_style(self):
        c = _theme.theme_colors(self.dark)
        fg, sub = _hex(c["fg"]), _hex(c["sub"])
        border, accent = _hex(c["border"]), _hex(c["accent"])
        scroll, scroll_hover = _hex(c["scroll"]), _hex(c["scroll_hover"])
        # 2026-11-17（用户）：和主页/本地页同一档页面底色。铺背景图时用半透明面板，
        # 没铺图时 surface_css 自动返回实色面板 —— 否则这里会比其他列表多出一块实色底。
        page_bg = _theme.surface_css(self.dark, "panel",
                                     0.40 if self.dark else 0.30)
        # 2026-11-17（用户2）：卡片原本用实色 `surface`，铺背景图时比页面明显更暗，显得
        # 一块块发黑。改成"比背景略深一点点的半透明遮罩"——叠在页面/背景图上只压暗一档，
        # 主题染色、封面取色、开不开背景图都自动协调，不会出现"卡比页暗一截"。
        card_bg = "rgba(0,0,0,0.16)" if self.dark else "rgba(0,0,0,0.045)"
        if hasattr(self, "_overlay"):
            self._overlay.set_colors(accent, fg, self.dark)
        self.setStyleSheet(f"""
QWidget#radioRoot {{ background:{page_bg}; }}
QWidget#radioBody {{ background:transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background:transparent; border:none; }}
QLabel#radioTitle {{ color:{fg}; font-size:20px; font-weight:bold; }}
QLabel#radioSub {{ color:{sub}; font-size:12px; }}
QLabel#radioHint {{ color:{sub}; font-size:12px; }}
QLabel#radioBusyText {{ color:{fg}; font-size:16px; font-weight:bold;
    background:transparent; border:none; }}
QFrame#radioCard {{ background:{card_bg}; border:1px solid {border};
    border-radius:10px; }}
QFrame#radioCard:hover {{ background:{card_bg}; border:1px solid {accent}; }}
QFrame#radioCard[selected="true"] {{ border:2px solid {accent}; }}
QFrame#radioCard[selected="true"]:hover {{ border:2px solid {accent}; }}
QLabel#radioName {{ color:{fg}; font-size:16px; font-weight:bold;
    background:transparent; border:none; }}
QLabel#radioDesc {{ color:{sub}; font-size:11px;
    background:transparent; border:none; }}
/* 2026-11-23（用户）：右侧滚动条改成超窄式样（与本地/在线/主页同款：
   6px、3px 圆角、30px 最小滑块、无箭头） */
QScrollArea QScrollBar:vertical {{ background:transparent; width:6px;
    margin:0; border:none; }}
QScrollArea QScrollBar::handle:vertical {{ background:{scroll};
    border-radius:3px; min-height:30px; }}
QScrollArea QScrollBar::handle:vertical:hover {{ background:{scroll_hover}; }}
QScrollArea QScrollBar::add-line:vertical,
QScrollArea QScrollBar::sub-line:vertical {{ height:0;
    background:transparent; border:none; }}
QScrollArea QScrollBar::add-page:vertical,
QScrollArea QScrollBar::sub-page:vertical {{ background:transparent; }}
""")
