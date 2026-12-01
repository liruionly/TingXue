# -*- coding: utf-8 -*-
"""可**拖拽排序**的列表控件（本地列表 / 收藏列表共用，§8.199）。

用户："本地列表项与收藏列表项应能拖拽顺序"。

为什么不用 Qt 自带的 `InternalMove` 落地
----------------------------------------
那套的做法是**让模型自己搬行**（`dropMimeData` 先插入新行、再删旧行）。本项目这两个
列表的行都不是"纯文本"：

  · 本地列表每行带**显示序号**（`_ROLE_INDEX`，由行号算出来）—— 模型被搬过之后
    序号全错，只有整表重建才能修正；
  · 收藏列表每行挂着一套 `setItemWidget` 控件（收藏 / 加入列表 / 下载三个按钮）——
    行一旦被重建，那批控件随之销毁，拖一次就"行变空白"（`QListWidget` 的拖放搬运
    不会把 item widget 带过去）；而且那三个按钮的指针还塞在 item data 里，
    被 mime 序列化一遍基本就是野指针。

所以这里**完整接管拖放**：只算出"哪几行、挪到第几行"，发信号交给各自的模型层重排
（`Playlist.move_many` / `online_favorites.move`），再走原来的整表刷新 —— 拖拽结果
与模型永远一致，也不会碰坏行控件。

落点语义
--------
`rows_dropped(rows, dst)`：
  · `rows` —— **拖动前**的 0 基行号列表（多选时整块拖）；
  · `dst`  —— 把这些行**拿出去之后**的目标下标（0 .. 剩余条数）。
这样模型层只要"摘出 rows → 插到 dst"，不用自己算偏移。

外部文件拖进来走 `files_dropped(paths)`（本地列表用它加歌）。

拖动时拖拽图**30% 不透明度**（§8.201 用户："被抓取的拖拽项应半透明，30%"）。
`QAbstractItemView` 默认给的是一张**完全不透明**的截图，盖在目标行上看不清落点，
所以这里自己起 `QDrag`、把截图按 0.3 的透明度重画一遍。
"""
import json

from PySide6.QtCore import QByteArray, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QDrag, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QListWidget, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem,
)

# §8.228（用户 2026-11-02）：把"被拖的那几行"也塞进拖拽数据里，好让**选项卡条**接住它。
# 只在本项目内部使用（`ui_playlist_window._TabBar` 认这个格式），不影响外部拖入。
ROWS_MIME = "application/x-musicplayer-list-rows"


class RowWidgetDelegate(QStyledItemDelegate):
    """行内容由 `setItemWidget` 自绘的列表委托：**不画 item 自己的文字**。

    `QListWidget` 默认会先按 item text 画一遍，行控件再画一遍 —— 两条文字叠在
    一起（用户反馈"左栏文字重叠"）。item text 仍然保留：探针、无障碍读取、
    右键菜单都靠它，只是不让委托把它画出来。
    """

    def paint(self, painter, option, index):       # noqa: N802（Qt 命名）
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)


class ReorderListWidget(QListWidget):
    """内部拖拽排序 + 收外部文件拖放（**不改 Qt 模型**，只发信号）。"""

    rows_dropped = Signal(object, int)   # (拖动前的行号列表, 移除后的目标下标)
    files_dropped = Signal(list)         # 外部拖进来的本地文件路径

    def __init__(self, parent=None, drag_kind=""):
        super().__init__(parent)
        # `drag_kind` 标出这份拖拽来自哪个列表（本地列表 = "local"；空 = 不让选项卡接收）。
        # 收藏列表与本地列表共用本控件，没有这层标记的话"从收藏拖到本地选项卡"会被误当成移动。
        self._drag_kind = str(drag_kind or "")
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)     # 拖动时画插入位置横线
        # InternalMove 只用来声明"拖自己人"：落点由本类自己算，**绝不**调 super().dropEvent
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDragDropOverwriteMode(False)  # 覆盖语义会把落点行整行替换掉，不是排序
        self._drag_rows = []
        self._pending_drop = None      # 等待下一轮事件再落地的 (rows, pos)
        self._press_pos = None         # 按下时的视口坐标（算拖拽图的"抓取点"）

    # ---------------------------------------------------------------- 拖动开始
    def mousePressEvent(self, e):        # noqa: N802（Qt 命名）
        self._press_pos = e.position().toPoint()
        super().mousePressEvent(e)

    def startDrag(self, actions):        # noqa: N802（Qt 命名）
        """记下这次拖的是哪几行，并**自己起拖** —— 为了让拖拽图变成 30% 不透明度。

        不能"先调 super().startDrag 再改图"：`QDrag::exec()` 是阻塞的，进去就出不来，
        没有"之后"可改；只能在起拖**之前**把图换掉，所以整段照 Qt 的做法重写。
        """
        # `QListWidget.row()` 只收 `QListWidgetItem`；这里拿到的是 QModelIndex，
        # 行号直接从 index 上取（传错类型 PySide 会抛 TypeError，拖拽就整个失效）
        indexes = [i for i in self.selectedIndexes() if i.isValid()]
        self._drag_rows = sorted({i.row() for i in indexes})
        if not indexes:
            return
        data = self.model().mimeData(indexes)
        if data is None:
            return
        if self._drag_kind:
            # §8.228：附带"哪几行 + 来自哪类列表"。落到选项卡条时由它据此发"移动"意图；
            # 落在本控件自己身上时这份数据没人看（落点仍按视图算）。
            payload = json.dumps({"kind": self._drag_kind, "rows": self._drag_rows})
            data.setData(ROWS_MIME, QByteArray(payload.encode("utf-8")))
        rect = QRect(self.visualRect(indexes[0]))
        for i in indexes[1:]:
            rect = rect.united(self.visualRect(i))
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.setPixmap(self._ghost_pixmap(rect))
        if self._press_pos is not None:
            drag.setHotSpot(self._press_pos - rect.topLeft())
        # 跑完不等结果：落点由 dropEvent 自己算，模型由信号交给上层重排
        drag.exec(actions, Qt.MoveAction)

    def _ghost_pixmap(self, rect):
        """把 `rect` 那块视图截下来，按 **30% 不透明度**重画。"""
        shot = self.viewport().grab(rect)
        ghost = QPixmap(shot.size())
        # 新画布必须跟原图**同样的设备像素比**，否则高 DPI 下会缩成左上角一小块
        ghost.setDevicePixelRatio(shot.devicePixelRatio())
        ghost.fill(Qt.transparent)
        p = QPainter(ghost)
        p.setOpacity(0.3)                 # 用户原话："半透明，30%"
        p.drawPixmap(0, 0, shot)
        p.end()
        return ghost

    # ---------------------------------------------------------------- 拖入/移动
    def dragEnterEvent(self, e):         # noqa: N802（Qt 命名）
        if e.mimeData().hasUrls() or e.source() is self:
            e.acceptProposedAction()
            return
        e.ignore()

    def dragMoveEvent(self, e):          # noqa: N802（Qt 命名）
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            return
        if e.source() is not self:
            e.ignore()
            return
        # 借用 Qt 的插入横线（它只画指示、不动模型），但**落点仍由 `_insert_row` 说了算**
        super().dragMoveEvent(e)
        e.acceptProposedAction()

    def dropEvent(self, e):              # noqa: N802（Qt 命名）
        if e.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
            e.acceptProposedAction()
            if paths:
                self.files_dropped.emit(paths)
            return
        rows, self._drag_rows = self._drag_rows, []
        e.acceptProposedAction()
        if not rows:
            return
        # 落点**当场**算（此刻视图还是拖动前的样子，算出来才准）；真正改模型那一脚
        # **推到下一轮事件**：调用方收到信号后会整表重建，而现在 QDrag 的 `exec()`
        # 还没返回、被拖的那几行（收藏页的行内按钮）还在场 —— 当场 `clear()` 等于在
        # 拖放过程中销毁 sender，是 Qt 里的经典崩溃隐患。推迟一轮完全无感。
        plan = self._plan_drop(rows, e.position().toPoint())
        if plan is None:
            return
        self._pending_drop = plan
        QTimer.singleShot(0, self._flush_drop)

    def _flush_drop(self):
        plan, self._pending_drop = self._pending_drop, None
        if plan:
            self.rows_dropped.emit(*plan)

    # ---------------------------------------------------------------- 落点计算
    def perform_drop(self, rows, pos) -> bool:
        """把 `rows` 这几行挪到 `pos`（视口坐标）指向的位置；返回是否真的动了。

        **单独拆出来**是为了可测：探针不用真的起一次拖拽（离屏平台跑不了 `QDrag`），
        直接喂行号 + 坐标即可验证"落点算法 + 信号"。
        """
        plan = self._plan_drop(rows, pos)
        if plan is None:
            return False
        self.rows_dropped.emit(*plan)
        return True

    def _plan_drop(self, rows, pos):
        """算 `(行号列表, 移除后的目标下标)`；原地放回/无效选择 → None。"""
        n = self.count()
        idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < n})
        if not idx or len(idx) == n:
            return None
        ins = self._insert_row(pos)
        # 把行"拿出去"之后，目标下标要扣掉排在我前面、且同样被拿走的行
        dst = ins - sum(1 for r in idx if r < ins)
        contiguous = idx == list(range(idx[0], idx[0] + len(idx)))
        if contiguous and dst == idx[0]:
            return None                   # 放回原处：白跑一趟不如不刷新
        return idx, dst

    def _insert_row(self, pos: QPoint) -> int:
        """落点在**移除之前**该插到第几行（0 .. count）。"""
        index = self.indexAt(pos)
        if not index.isValid():
            return self.count()           # 空白处（通常是最后一行下面）→ 追加到末尾
        row = index.row()
        rect = self.visualRect(index)
        if pos.y() > rect.center().y():
            row += 1                      # 落在这一行的下半截 → 插到它后面
        return row
