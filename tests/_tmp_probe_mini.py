# -*- coding: utf-8 -*-
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "core"))
sys.path.insert(0, os.path.join(_ROOT, "ui"))

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from ui_mini_bar import MiniBar  # noqa: E402

mb = MiniBar()
mb.resize(320, 92)
mb.show()
for _ in range(10):
    app.processEvents()
print("buttons:", mb.btn_prev.x(), mb.btn_play.x(), mb.btn_next.x(), mb.btn_volume.x(),
      "vol right:", mb.btn_volume.x() + mb.btn_volume.width(), "width:", mb.width(),
      flush=True)
mb.set_state("歌名", "歌手", False, None, volume=82, muted=False)
print("slider:", mb._vol_slider.value(), "label:", mb._vol_lab.text(),
      "icon:", mb.btn_volume.property("iconName"), flush=True)
_vals = []
mb.volume_changed.connect(_vals.append)
mb._vol_slider.setValue(40)
print("emitted:", _vals, "label:", mb._vol_lab.text(),
      "icon:", mb.btn_volume.property("iconName"), flush=True)
mb._show_volume_popup()
print("popup visible:", mb._vol_pop.isVisible(), "size:", mb._vol_pop.width(),
      mb._vol_pop.height(), flush=True)
