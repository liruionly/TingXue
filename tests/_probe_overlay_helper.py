# -*- coding: utf-8 -*-
"""覆盖层实验的"下层窗口"：一个普通窗口，记录自己收到了几次点击。

用法：python _probe_overlay_helper.py <x> <y> <w> <h> <log文件> <存活秒数>
"""
import os
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget


class Helper(QWidget):
    def __init__(self, log):
        super().__init__()
        self._log = log
        self.n = 0
        self.setWindowTitle("HELPER")
        lay = QVBoxLayout(self)
        self.lbl = QLabel("HELPER 下层窗口\n点击计数：0")
        self.lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.lbl)

    def mousePressEvent(self, e):
        self.n += 1
        self.lbl.setText(f"HELPER 下层窗口\n点击计数：{self.n}")
        with open(self._log, "a", encoding="utf-8") as f:
            f.write(f"click {self.n}\n")
            f.flush()

    def showEvent(self, e):
        super().showEvent(e)
        with open(self._log, "a", encoding="utf-8") as f:
            f.write("ready\n")
            f.flush()


def main():
    x, y, w, h = (int(v) for v in sys.argv[1:5])
    log = sys.argv[5]
    life = float(sys.argv[6]) if len(sys.argv) > 6 else 15.0
    app = QApplication([])
    win = Helper(log)
    win.setGeometry(x, y, w, h)
    win.show()
    print(f"helper hwnd={int(win.winId())} rect=({x},{y},{w},{h})", flush=True)
    QTimer.singleShot(int(life * 1000), app.quit)
    app.exec()


if __name__ == "__main__":
    main()
