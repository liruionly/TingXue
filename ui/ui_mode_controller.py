# -*- coding: utf-8 -*-
"""2.0 M5 界面模式控制：Full / Mini。

2026-11-22（用户）：删除紧凑模式，只保留完整与迷你两档。两种模式共用
**同一个顶层窗口** `MainShell`：切换时只换视图与尺寸，不新建窗口、不重建控件。
这样做的好处：
  · 播放引擎、歌单、在线音乐面板的父窗始终不变，信号不用重接；
  · 切换是"一次性 setGeometry"，不会出现主窗与卫星窗不同步的中间态。

Geometry 落盘：
  `ui2_mode` + `ui2_geom_full/mini`（`{x,y,w,h}`）。旧配置里的 compact 由
  `config.ui_mode()` 自动回落为 full，`MainShell.restore_state()` 失败再走旧逻辑。
"""
import sys

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

import config
from ui_mini_bar import MINI_SPEC_STYLES
from utils import main_icon_path, write_log

try:
    from core.playlist import LOOP_LABELS, LOOP_ORDER
except ImportError:  # pragma: no cover
    from playlist import LOOP_LABELS, LOOP_ORDER

_MODE_NAMES = (("full", "完整"), ("mini", "迷你"))


class ModeController(QObject):
    """尺寸 / 置顶 / 任务栏 / 几何保存 / 两档入口。"""

    mode_changed = Signal(str)

    def __init__(self, shell, player_win=None):
        super().__init__(shell)
        self.shell = shell
        self.player_win = player_win
        self._mode = "full"
        self._geom = {}                    # mode -> QRect
        self._mini_topmost = False
        self._taskbar_visible = True
        self.btn_mode = None
        self.btn_player_mode = None
        self._install_shell_entry()
        self._install_player_entry()
        self._wire_mini()
        self._hide_legacy_drawer_buttons()

    # ---------------------------------------------------------------- 入口
    def _install_shell_entry(self):
        btn = getattr(self.shell, "btn_mode", None)
        if btn is None:
            return
        self.btn_mode = btn
        # 2026-11-22（用户）：删除紧凑模式后，完整模式的模式按钮点击直接进迷你。
        btn.clicked.connect(lambda _c=False: self.set_mode("mini"))

    def _install_player_entry(self):
        """Compact 下播放器窗自己的标题栏也要有模式入口（否则只能靠双击迷你条回去）。"""
        pw = self.player_win
        if pw is None:
            return
        bar = getattr(pw, "title_bar", None)
        lay = bar.layout() if bar is not None else None
        if lay is None:
            return
        btn = QToolButton()
        btn.setObjectName("tileCtrl")
        btn.setFixedSize(22, 22)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("界面模式：完整 / 迷你")
        btn.setIcon(QIcon(main_icon_path(
            "window_restore", bool(getattr(pw, "dark_mode", True)))))
        btn.clicked.connect(
            lambda: self._show_mode_menu(btn.mapToGlobal(btn.rect().bottomLeft())))
        # §8.291（用户）：挪到「最小化」的左侧 —— 窗口控制键排成「模式 | 最小化 | 关闭」，
        # 不再是插在左上角程序图标旁边（那里离其余窗口键隔着一整个标题）。
        _idx = lay.indexOf(getattr(pw, "btn_min", None))
        lay.insertWidget(_idx if _idx >= 0 else 1, btn)
        self.btn_player_mode = btn
        # §8.291（用户）：紧凑档右下角「当前列表」按钮 —— 由本控制器显隐并接线，
        # 点击走主壳的当前列表抽屉（与完整模式播放条那枚是同一个开关）。
        qb = getattr(pw, "btn_queue_compact", None)
        if qb is not None:
            qb.setVisible(True)
            qb.clicked.connect(lambda _c=False: self._toggle_queue())
        # Compact 下播放器窗的 × / — 在 panel 模式下被改义成"请求宿主隐藏/最小化"，
        # 2.0 里必须接上，否则点了没反应。
        try:
            pw.request_hide_panel.connect(self._on_player_close)
            pw.request_app_minimize.connect(self.shell.showMinimized)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_queue(self):
        """开关「当前列表」抽屉（紧凑档右下角按钮走这里）。"""
        fn = getattr(self.shell, "_toggle_queue", None)
        if callable(fn):
            fn()

    def _wire_mini(self):
        mini = getattr(self.shell, "_mini", None)
        if mini is None:
            return
        mini.prev_requested.connect(lambda: self.shell._transport("prev"))
        mini.next_requested.connect(lambda: self.shell._transport("next"))
        mini.play_pause_requested.connect(
            lambda: self.shell._transport("play_pause"))
        # 2026-11-21（用户）：迷你条底部进度线可点击/拖动调整进度
        mini.seek_requested.connect(self.shell._on_seek_ratio)
        mini.full_requested.connect(lambda: self.set_mode("full"))
        mini.menu_requested.connect(self._show_mini_menu)
        # §8.292（用户）：迷你条的音量原本没接线（拖滑块引擎不动），补上；
        # 点击音量图标 = 静音开关，与主窗口一致。
        mini.volume_changed.connect(self._on_mini_volume)
        mini.mute_requested.connect(self._on_mini_mute)
        # 2026-11-20（用户）：迷你条右上角「最小化 / X」
        mini.minimize_requested.connect(self.shell.showMinimized)
        mini.close_requested.connect(self._on_player_close)

    def _on_mini_volume(self, v):
        fn = getattr(self.shell, "_on_volume", None)
        if callable(fn):
            fn(int(v))

    def _on_mini_mute(self):
        fn = getattr(self.shell, "_on_mute", None)
        if callable(fn):
            fn()

    def _hide_legacy_drawer_buttons(self):
        """2.0 的 Compact 不再需要「列表」「在线音乐」两个抽屉按钮。

        只 `hide()` 不删除：`PlayerWindow._build_main_menu()` 仍引用它们。
        """
        pw = self.player_win
        for name in ("btn_toggle_list", "btn_toggle_online"):
            b = getattr(pw, name, None)
            if b is not None:
                b.hide()

    def _on_player_close(self):
        cb = getattr(self.shell, "on_close_requested", None)
        if callable(cb):
            cb()
        else:
            self.shell.close()

    # ---------------------------------------------------------------- 切换
    @property
    def current_mode(self):
        return self._mode

    def set_mode(self, mode, persist=True):
        mode = str(mode or "")
        if mode not in config.UI_MODES:
            mode = "full"
        if mode == self._mode:
            # 已经在该模式：不重设几何（否则用户手动拖动/缩放后的位置会被默认值顶掉）
            return
        # 先记住旧模式的几何（含用户拖动/缩放后的结果）
        try:
            self._geom[self._mode] = QRect(self.shell.geometry())
        except Exception:  # noqa: BLE001
            pass
        self._mode = mode
        self._apply_min_size(mode)
        try:
            self.shell.apply_mode_view(mode)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 切换界面模式失败（{mode}）：{str(e)[:100]}")
        self._apply_geometry(mode)
        # 2026-11-20（用户）：迷你档新增「最小化」按钮 —— 必须保留任务栏按钮，
        # 否则 Qt.Tool 窗口最小化后会彻底找不到（无托盘、无 Alt+Tab）。
        self.set_taskbar_visible(True)
        # AUD-060：这里只“应用”置顶状态，不能改 `_mini_topmost` 偏好 ——
        # 原来调用 `set_mini_topmost(False)` 离开迷你，会把用户勾选的偏好永久清零。
        self._apply_mini_topmost(bool(self._mini_topmost and mode == "mini"))
        if persist:
            try:
                config.save_ui_mode(mode)
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 保存界面模式失败：{str(e)[:80]}")
        self.mode_changed.emit(mode)

    def cycle(self):
        order = list(config.UI_MODES)
        try:
            i = order.index(self._mode)
        except ValueError:
            i = 0
        self.set_mode(order[(i + 1) % len(order)])

    def _apply_min_size(self, mode):
        try:
            if mode == "full":
                # 2026-11-21（用户）：高 DPI 小屏上 900×620 也可能放不下 ——
                # 最小尺寸同样不能超过当前屏幕的可用区域。
                a = self._available()
                mw = max(320, min(config.UI_FULL_MIN_W, a.width() - 24))
                mh = max(240, min(config.UI_FULL_MIN_H, a.height() - 24))
                self.shell.setMinimumSize(mw, mh)
            else:
                # 不先清掉 900×620，窗口会被最小尺寸夹住，设成 400×350 也无效
                self.shell.setMinimumSize(0, 0)
        except Exception:  # noqa: BLE001
            pass

    def _apply_geometry(self, mode):
        rect = self._geom.get(mode)
        if rect is None or rect.width() <= 0 or rect.height() <= 0:
            rect = self._default_geom(mode)
        else:
            rect = self._clamp(rect)
        try:
            self.shell.setGeometry(rect)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 应用 {mode} 几何失败：{str(e)[:80]}")

    def _available(self):
        try:
            scr = QApplication.screenAt(self.shell.geometry().center())
            if scr is None:
                scr = QApplication.primaryScreen()
            return scr.availableGeometry() if scr is not None else QRect(0, 0, 1280, 800)
        except Exception:  # noqa: BLE001
            return QRect(0, 0, 1280, 800)

    def _clamp(self, rect):
        a = self._available()
        w = max(1, min(rect.width(), a.width()))
        h = max(1, min(rect.height(), a.height()))
        x = max(a.left(), min(rect.x(), a.right() - w + 1))
        y = max(a.top(), min(rect.y(), a.bottom() - h + 1))
        return QRect(x, y, w, h)

    def _default_geom(self, mode):
        a = self._available()
        if mode == "mini":
            w, h = config.UI_MINI_W, config.UI_MINI_H
            return QRect(a.right() - w - 24, a.bottom() - h - 24, w, h)
        else:
            # 2026-11-21（用户）：完整模式默认尺寸按屏幕逻辑可用区域自适应
            w, h = config.ui_full_size(a.width(), a.height())
        return QRect(a.center().x() - w // 2, a.center().y() - h // 2, w, h)

    # ---------------------------------------------------------------- 置顶 / 任务栏
    def _apply_mini_topmost(self, on):
        """只改原生置顶，**不动** `_mini_topmost` 偏好（AUD-060）。"""
        try:
            from ui_native_topmost import native_topmost
            native_topmost(int(self.shell.winId()), bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 迷你窗置顶设置失败（不影响使用）：{str(e)[:80]}")

    def set_mini_topmost(self, on):
        """菜单勾选入口：记录偏好并立即应用（仅在迷你模式需要改原生状态）。"""
        self._mini_topmost = bool(on)
        if self._mode == "mini":
            self._apply_mini_topmost(self._mini_topmost)

    def set_taskbar_visible(self, on):
        """迷你模式隐藏任务栏按钮，其余模式恢复。

        用 `Qt.Tool` 标志切换（Windows 上 Tool 窗不进任务栏）。切换标志会让 Qt
        重建原生窗口，所以先 hide、保留几何、再 show；失败只记日志。
        """
        on = bool(on)
        if on == self._taskbar_visible:
            return
        self._taskbar_visible = on
        if not sys.platform.startswith("win"):
            return
        win = self.shell
        try:
            geo = QRect(win.geometry())
            was_visible = bool(win.isVisible())
            win.hide()
            win.setWindowFlag(Qt.Tool, not on)
            win.setGeometry(geo)
            if was_visible:
                win.show()
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 任务栏显示切换失败（窗口仍可用）：{str(e)[:80]}")

    # ---------------------------------------------------------------- 菜单
    def _menu(self):
        m = QMenu(self.shell)
        try:
            m.setStyleSheet(config.menu_qss(bool(getattr(self.shell, "dark_mode", True))))
        except Exception:  # noqa: BLE001
            pass
        return m

    def _show_mode_menu(self, pos: QPoint):
        m = self._menu()
        for key, label in _MODE_NAMES:
            a = m.addAction(label)
            a.setCheckable(True)
            a.setChecked(key == self._mode)
            a.triggered.connect(lambda _c=False, k=key: self.set_mode(k))
        m.exec(pos)

    def _show_mini_menu(self, pos: QPoint):
        m = self._menu()
        # 2026-11-23（用户）：迷你档右键只留"返回完整模式"；"迷你模式"本身
        # 已在迷你档里，列出来没有意义。
        a_full = m.addAction("返回完整模式")
        a_full.triggered.connect(lambda _c=False: self.set_mode("full"))
        m.addSeparator()
        # 2026-11-10（用户）：迷你条右键增加 EQ / 桌面歌词 / 播放模式
        m.addAction("EQ", self._mini_open_eq)
        pw = self.player_win
        lyric_on = False
        try:
            lyric_on = bool(pw.desktop_lyric_on()) if pw is not None else False
        except Exception:  # noqa: BLE001
            lyric_on = False
        a_dl = m.addAction("桌面歌词")
        a_dl.setCheckable(True)
        a_dl.setChecked(lyric_on)
        a_dl.toggled.connect(self._mini_toggle_desktop_lyric)
        # 2026-11-22（用户）：任务栏歌词三态子菜单（迷你档入口）
        tb_menu = m.addMenu("任务栏歌词")
        cur_tb = (pw.taskbar_lyric_mode() if pw is not None
                  else config.TASKBAR_LYRIC_MODE_DEFAULT)
        for _key in ("minimized", "always", "off"):
            a = tb_menu.addAction(
                config.TASKBAR_LYRIC_MODE_LABELS.get(_key, _key))
            a.setCheckable(True)
            a.setChecked(_key == cur_tb)
            a.triggered.connect(
                lambda _c=False, k=_key: self._mini_set_taskbar_lyric(k))
        # 2026-11-21（用户）：频谱可视化（放在「桌面歌词」下方）
        mini = getattr(self.shell, "_mini", None)
        cur_spec = "bars"
        try:
            if mini is not None:
                cur_spec = mini.spectrum_style()
        except Exception:  # noqa: BLE001
            cur_spec = "bars"
        spec_menu = m.addMenu("频谱可视化")
        for key, label in (("off", "关闭"),) + MINI_SPEC_STYLES:
            a = spec_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(key == cur_spec)
            a.triggered.connect(lambda _c=False, k=key: self._mini_set_spec(k))
        loop_menu = m.addMenu("播放模式")
        cur_mode = "list"
        try:
            q = self.shell._queue()
            cur_mode = str(getattr(q, "audio_loop_mode", "list") or "list")
        except Exception:  # noqa: BLE001
            cur_mode = "list"
        for key in LOOP_ORDER:
            a = loop_menu.addAction(LOOP_LABELS.get(key, key))
            a.setCheckable(True)
            a.setChecked(key == cur_mode)
            a.triggered.connect(lambda _c=False, k=key: self._mini_set_loop(k))
        m.addSeparator()
        a_top = m.addAction("置顶")
        a_top.setCheckable(True)
        a_top.setChecked(bool(self._mini_topmost))
        a_top.toggled.connect(self.set_mini_topmost)
        m.addSeparator()
        m.addAction("退出程序", self._on_player_close)
        m.exec(pos)

    # ------------------------------------------------ 迷你条右键动作
    def _mini_open_eq(self):
        try:
            self.shell._show_eq()
        except Exception as e:  # noqa: BLE001
            write_log(f"[迷你] 打开 EQ 失败：{str(e)[:80]}")

    def _mini_toggle_desktop_lyric(self, on):
        try:
            self.shell._toggle_desktop_lyric(bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[迷你] 桌面歌词开关失败：{str(e)[:80]}")

    def _mini_set_taskbar_lyric(self, mode):
        """2026-11-22（用户）：迷你档右键「任务栏歌词」三态。"""
        pw = self.player_win
        if pw is None:
            return
        try:
            pw.request_taskbar_lyric_mode.emit(str(mode))
        except Exception as e:  # noqa: BLE001
            write_log(f"[迷你] 任务栏歌词模式切换失败：{str(e)[:80]}")

    def _mini_set_spec(self, key):
        """2026-11-21（用户）：迷你条频谱款式（关闭 / 柱状 / 峰值帽 / …）。"""
        mini = getattr(self.shell, "_mini", None)
        if mini is None:
            return
        try:
            mini.set_spectrum_style(str(key))
        except Exception as e:  # noqa: BLE001
            write_log(f"[迷你] 频谱款式切换失败：{str(e)[:80]}")

    def _mini_set_loop(self, mode):
        pw = self.player_win
        if pw is None:
            return
        try:
            pw.set_loop_mode(mode)
        except Exception as e:  # noqa: BLE001
            write_log(f"[迷你] 设置播放模式失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 持久化
    def restore(self):
        """读 `ui2_mode` 与三档几何；有记录返回 True。"""
        try:
            cfg = config.av_load_config()
        except Exception:  # noqa: BLE001
            return False
        found = False
        for key, _label in _MODE_NAMES:
            g = cfg.get(f"ui2_geom_{key}") or {}
            try:
                w = int(g.get("w") or 0)
                h = int(g.get("h") or 0)
                if w > 0 and h > 0:
                    self._geom[key] = QRect(int(g.get("x") or 0),
                                            int(g.get("y") or 0), w, h)
                    found = True
            except Exception:  # noqa: BLE001
                continue
        mode = config.ui_mode(cfg)
        # §8.265：默认尺寸变更（UI_GEOM_REV +1）→ 旧存档的 Full 几何作废一次，
        # 否则"默认尺寸加大"只对新用户生效，老用户永远停在旧尺寸上。
        try:
            if int(cfg.get("ui2_geom_rev") or 1) < int(getattr(config, "UI_GEOM_REV", 1)):
                self._geom.pop("full", None)
        except Exception:  # noqa: BLE001
            pass
        if mode != "full":
            found = True
        if not found:
            return False
        self._mode = mode
        self._apply_min_size(mode)
        try:
            self.shell.apply_mode_view(mode)
        except Exception:  # noqa: BLE001
            pass
        self._apply_geometry(mode)
        self.set_taskbar_visible(True)
        return True

    def save(self):
        """退出前落盘：当前模式 + 两档几何。"""
        try:
            self._geom[self._mode] = QRect(self.shell.geometry())
        except Exception:  # noqa: BLE001
            pass
        try:
            cfg = config.av_load_config()
            cfg["ui2_mode"] = self._mode
            cfg["ui2_geom_rev"] = int(getattr(config, "UI_GEOM_REV", 1))
            for key, _label in _MODE_NAMES:
                r = self._geom.get(key)
                if r is not None and r.width() > 0 and r.height() > 0:
                    cfg[f"ui2_geom_{key}"] = {"x": r.x(), "y": r.y(),
                                              "w": r.width(), "h": r.height()}
            # 旧键保留一份 Full 几何，回退到 1.x 布局时仍能恢复
            full = self._geom.get("full")
            if full is not None and full.width() > 0:
                cfg["ui2_geom"] = {"x": full.x(), "y": full.y(),
                                   "w": full.width(), "h": full.height()}
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 保存界面模式/几何失败：{str(e)[:80]}")
