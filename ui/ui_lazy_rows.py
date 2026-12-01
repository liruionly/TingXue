# -*- coding: utf-8 -*-
"""列表行控件懒加载（2026-11-11 用户：大列表打开卡顿）。

用户原话：
> "列表文件过多时…点击打开的时候会卡一下…能否先读开头的 20 首左右，剩下的
>  滚动列表时再读（如果不滚动直接切其他列表不就不用读了）？"

做法：**只懒加载"行控件"，不懒加载 item**。
  · `QListWidgetItem` 很轻，全部先塞进模型 —— `count()` / `item(i)` / 选中 /
    双击 / 拖拽排序 / "播放此列表" 都仍按**整份列表**工作，语义零变化；
  · 真正贵的是每行 `setItemWidget(QWidget + 按钮 + 布局)`：先只给视口附近挂，
    滚动到哪儿再挂哪儿。
  · 未挂行控件的行由 `setSizeHint` 撑住高度，滚动条范围一开始就是对的。
"""
from PySide6.QtCore import QEvent, QObject, QPoint, QTimer


class LazyRowWidgets(QObject):
    """按视口给 `QListWidget` 行挂控件。

    `attach(index)`：调用方负责"取 item、建行控件、setItemWidget"；
    同一个下标只会调用一次（`reset()` 后重新计）。
    """

    def __init__(self, view, attach=None, batch=24, overscan=5, parent=None):
        super().__init__(parent if parent is not None else view)
        self._view = view
        self._attach = attach
        self._batch = max(1, int(batch))
        self._overscan = max(0, int(overscan))
        self._done = set()
        self._scheduled = False
        view.verticalScrollBar().valueChanged.connect(self._schedule)
        view.currentRowChanged.connect(self._on_current)
        view.installEventFilter(self)

    # ---------------------------------------------------------------- 对外
    def reset(self, attach=None):
        """列表内容整份换了：清计数，先挂前 `batch` 行，再按视口补。"""
        if attach is not None:
            self._attach = attach
        self._done.clear()
        for i in range(min(self._view.count(), self._batch)):
            self.ensure(i)
        self._schedule()

    def ensure(self, idx):
        """强制挂某一行（当前播放行 / 程序定位行）。"""
        try:
            i = int(idx)
        except Exception:  # noqa: BLE001
            return
        if i < 0 or i >= self._view.count() or i in self._done:
            return
        self._done.add(i)
        if self._attach is not None:
            self._attach(i)

    def attach_all(self):
        """整份都挂上（拖拽排序等需要所有行控件时用）。"""
        for i in range(self._view.count()):
            self.ensure(i)

    # ---------------------------------------------------------------- 内部
    def _on_current(self, row):
        self.ensure(row)

    def eventFilter(self, obj, event):
        if obj is self._view and event.type() in (QEvent.Resize, QEvent.Show):
            self._schedule()
        return False

    def _schedule(self, *_a):
        if self._scheduled:
            return
        self._scheduled = True
        QTimer.singleShot(0, self._run)

    def _run(self):
        self._scheduled = False
        n = self._view.count()
        if n <= 0:
            return
        vp = self._view.viewport().rect()
        top = self._view.indexAt(QPoint(vp.left() + 1, vp.top() + 1)).row()
        if top < 0:
            top = 0
        # 不能用「视口底部的 indexAt」：最后一行没铺满视口时它会返回 -1，
        # 结果滚到底也不挂行控件。按「行高 × 可视行数」估更稳。
        row_h = self._view.sizeHintForRow(top)
        if row_h <= 0:
            row_h = 32
        visible = max(1, vp.height() // row_h + 1)
        bottom = min(n - 1, top + visible - 1)
        lo = max(0, top - self._overscan)
        hi = min(n - 1, bottom + self._overscan)
        for i in range(lo, hi + 1):
            self.ensure(i)
        # 首次布局尚未完成时，视口可能什么都取不到；保证开头一批先挂上
        for i in range(min(n, self._batch)):
            self.ensure(i)
