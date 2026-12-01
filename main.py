# -*- coding: utf-8 -*-
"""MusicPlayer —— 独立音频播放器（从 AVPlayer 抽出的音频链路）。

三窗口布局（约 900×700，可在 config.py 调整）：
    ┌──────────────────────────┬──────────────┐
    │  主播放器（信息区+控件） │  在线音乐    │
    ├──────────────────────────┤  （与左列    │
    │  本地音乐列表            │    等高）    │
    └──────────────────────────┴──────────────┘
拖主窗 → 其余跟随；卫星窗拖到主窗边缘 20px 内 → 吸附。

启动：python main.py
"""
import os
import sys
import threading

# ---- 路径：项目根 + core/ + ui/（沿用 AVPlayer 的双路导入习惯，便于搬运代码）----
_ROOT = os.path.dirname(os.path.abspath(__file__))
for _p in (_ROOT, os.path.join(_ROOT, "core"), os.path.join(_ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---- §2026-09-22：限制 OpenBLAS 线程数（**必须在 import numpy 之前**）----
# numpy 的 Windows wheel 自带 OpenBLAS（包内实测 `numpy.libs/libscipy_openblas64_*.dll`，
# 映射 19.8MB）。它会在**首次 import numpy 时**按 CPU 逻辑核数创建线程池：
# 实测本机（36 核）进程线程数 **38 → 15**（设成 1 之后），即多出来的 **23 个**都是它。
#
# 为什么要设：本项目只用到 `numpy.fft.rfft`（走 pocketfft），**一次 BLAS 运算都没有**
# —— 那 23 个线程是纯白占（多核机器上尤其夸张；低配机虽只开几个，但同样无用）。
# 设成 1 不影响频谱：pocketfft 不经过 OpenBLAS，实测频谱输出与之前一致。
#
# **位置很关键**：`main.py` 下面那批 `from core... / from ui...` 会经
# `core.list_meter → core.spectrum` 把 numpy 提前导进来，那时再设就已经晚了
# （OpenBLAS 在 DLL 初始化时就定好了线程数）。所以只能放在这批 import **之前**。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

# AUD-078：时长补探每批入队的数量。串行探针每首最长 4s，几千首一次性塞进去会排上
# 几十分钟并长期占着文件句柄；分批后每批结束再补下一批。
_PROBE_BATCH = 100


def _install_crash_guard():
    """把未捕获异常写进日志，避免"闪退后什么都没留下"。

    AUD-077：除主线程 `sys.excepthook` 外，也接管 `threading.excepthook` 与
    `sys.unraisablehook` —— 解密/下载/封面/歌词/桥接等后台线程的未捕获异常默认只
    打印到 stderr，打包后无控制台就等于丢失。
    """
    import traceback

    def _fmt(exc_type, exc, tb) -> str:
        try:
            return "".join(traceback.format_exception(exc_type, exc, tb))
        except Exception:  # noqa: BLE001
            return f"{exc_type!r}: {exc!r}"

    def hook(exc_type, exc, tb):
        try:
            from utils import write_log
            write_log("[崩溃] " + _fmt(exc_type, exc, tb))
        except Exception:  # noqa: BLE001
            traceback.print_exception(exc_type, exc, tb)
    sys.excepthook = hook

    try:
        import threading

        def thread_hook(args):
            try:
                from utils import write_log
                t = getattr(args, "thread", None)
                write_log(f"[崩溃/线程] {getattr(t, 'name', '?')}"
                          f"（id={getattr(t, 'ident', '?')}）："
                          + _fmt(args.exc_type, args.exc_value, args.exc_traceback))
            except Exception:  # noqa: BLE001
                pass
        threading.excepthook = thread_hook
    except Exception:  # noqa: BLE001
        pass

    try:
        def unraisable_hook(args):
            try:
                from utils import write_log
                write_log("[崩溃/不可抛出] " + str(getattr(args, "err_msg", "") or "")
                          + "：" + _fmt(args.exc_type, args.exc_value, args.exc_traceback))
            except Exception:  # noqa: BLE001
                pass
        sys.unraisablehook = unraisable_hook
    except Exception:  # noqa: BLE001
        pass


def _install_qt_translator(app):
    """装 Qt 自带的中文翻译（用户 2026-11-11 第 1 条）。

    本地页「添加本地目录」要支持多选，而 Windows 原生目录框不支持多选，只能开
    `DontUseNativeDialog` 的 Qt 自绘框 —— 不装翻译时它整窗都是英文
    （Look in / Choose / Cancel）。`assets/translations/qtbase_zh_CN.qm`
    随 assets 一起打包；开发环境找不到时回落到 PySide6 安装目录里的同一份。
    """
    try:
        from PySide6.QtCore import QLibraryInfo, QTranslator
    except Exception:  # noqa: BLE001
        return False
    tr = QTranslator(app)
    dirs = [os.path.join(config.ASSETS_DIR, "translations")]
    try:
        dirs.append(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    except Exception:  # noqa: BLE001
        pass
    for d in dirs:
        try:
            if d and tr.load("qtbase_zh_CN", d):
                app.installTranslator(tr)
                # 必须留引用：翻译器被回收后对话框会退回英文
                app._qt_zh_translator = tr
                write_log(f"[外观] Qt 中文翻译已加载：{d}")
                return True
        except Exception:  # noqa: BLE001
            continue
    write_log("[外观] 未找到 qtbase_zh_CN.qm，Qt 自绘对话框将显示英文")
    return False


def _startup_audio_files(argv):
    """命令行里的音频文件（系统「打开方式」/ 拖到 exe 上启动）。"""
    _exts = {str(e).lower() for e in config.AUDIO_EXTENSIONS}
    out = []
    for raw in (argv or [])[1:]:
        p = str(raw or "").strip().strip('"')
        if not p or p.startswith("-") or not os.path.isfile(p):
            continue
        ok = os.path.splitext(p)[1].lower() in _exts
        if not ok:
            # AUD-076：加密容器（.ncm/.kgm/.qmc…）也要放进来，后续走异步解密路径
            try:
                ok = _audio_unlock is not None and bool(_audio_unlock.is_encrypted(p))
            except Exception:  # noqa: BLE001
                ok = False
        if ok:
            out.append(os.path.abspath(p))
    return out


from PySide6.QtCore import Qt, QEvent, QObject, QTimer, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

import config  # noqa: E402
from core.audio_engine import AudioEngine  # noqa: E402
from core.duration_probe import DurationProber  # noqa: E402
from core.list_meter import ListMeter  # noqa: E402
from core.playlist import Playlist  # noqa: E402
from core.playlist_book import PlaylistBook  # noqa: E402
from core import win_boost  # noqa: E402  §8.162 Windows 防卡顿五件套
from ui import ui_font  # noqa: E402  §8.202 全局外观字体
from ui.ui_online_music import OnlineMusicDialog, run_download_task  # noqa: E402
from ui.ui_local_download import LocalDownloadPage  # noqa: E402  §2.0 M4
from core import download_service  # noqa: E402  §2.0 M4
from ui.ui_player_window import PlayerWindow  # noqa: E402
from ui.ui_playlist_window import PlaylistWindow  # noqa: E402
from ui.ui_main_shell import MainShell  # noqa: E402  §2.0 M2
from ui.ui_settings_dialog import SettingsDialog  # noqa: E402
from utils import cleanup_expired_logs, write_log  # noqa: E402

# §8.221（用户）：各平台客户端下载的加密容器（ncm / kgm / qmc…）在**导入时**离线解密。
# 双路导入：包模式走 core.audio_unlock，`core/` 直接进 sys.path 时走裸名（与 lx_bridge 一致）。
# 模块缺失/装坏时不让整个程序起不来 —— 退化成"不认加密格式"，其它功能照旧。
try:
    from core import audio_unlock as _audio_unlock
except Exception:  # noqa: BLE001  pragma: no cover
    try:
        import audio_unlock as _audio_unlock
    except Exception:  # noqa: BLE001
        _audio_unlock = None

try:
    from ui.ui_frameless_msgbox import FramelessMessageBox  # noqa: E402
except Exception:  # noqa: BLE001  pragma: no cover
    FramelessMessageBox = None


class _CoverSignal(QObject):
    """§2026-09-21（用户第 2 条）：后台线程解析封面 → 主线程刷到信息区。"""
    loaded = Signal(object, object)      # (token, 图片字节 or None)


_COVER_SIGNAL = _CoverSignal()


class _EngineAdapter:
    """把 `AudioEngine` 的新接口映射成 `ui_online_music` 期待的老接口。

    在线音乐那个文件是从 AVPlayer 整块搬过来的（2372 行），它按老名字调播放器
    （`play_audio_url` / `audio_is_playing` / `seek_audio` ...）。与其把几十处调用点
    逐个改名（每个都是回归风险），不如在这里做一层薄适配：**新引擎保持干净命名，
    搬运来的老 UI 零改动。**
    """

    def __init__(self, engine):
        self._e = engine

    # --- 在线相关 ---
    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        return self._e.play_url(url, title, allow_local, artist)

    def online_play_state(self):
        return self._e.online_state()

    def is_online_playing(self):
        return self._e.is_online_playing()

    def online_url(self):
        return self._e.online_url()

    def online_play_error(self):
        return self._e.online_error()

    def set_online_loop(self, on):
        self._e.set_online_loop(on)

    def connect_online_finished(self, slot):
        """§2026-09-23：在线流自然播完 → 通知在线音乐窗（收藏列表按主窗口循环模式续播）。

        为什么不复用 `track_finished`：那条**本地曲播完也会发**，界面层无法区分，
        会出现"本地歌播完，收藏列表自己接上了"（详见 `AudioEngine.online_finished`）。
        """
        self._e.online_finished.connect(slot)

    def refresh_online_volume(self):
        """在线流按总音量重设输出（列表项单独音量不应盖掉在线流）"""
        self._e._apply_volume()

    # --- 通用播放 ---
    def audio_is_playing(self):
        return self._e.is_playing()

    def audio_play(self):
        self._e.play()

    def audio_pause(self):
        self._e.pause()

    def audio_stop(self):
        self._e.stop()

    def audio_position(self):
        return self._e.position()

    def audio_duration(self):
        return self._e.duration()

    def seek_audio(self, ms):
        self._e.seek(ms)


def _lx_available() -> bool:
    """歌词桥接模块能不能用（只探导入，不拉起服务）"""
    try:
        from core import lx_bridge  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _path_key(p) -> str:
    """路径比较键（Windows 大小写/相对路径口径统一）。

    §8.220：判断"写完歌词/封面要不要刷新界面"时要比路径 —— 两边都过一遍这个函数，
    免得 `C:\\Music\\a.mp3` 与 `c:/music/a.mp3` 被当成两首歌。
    """
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:  # noqa: BLE001
        return p or ""


class _UnlockSignals(QObject):
    """后台解密线程的结果投递（跨线程自动排队回主线程）"""
    done = Signal(object)      # {"paths": [...], "unsupported": [...], "failed": [...]}


class _UnlockWorker(threading.Thread):
    """把一批"平台加密容器"解成普通音频（§8.221）。

    为什么必须放后台：一次拖进十几首 `.ncm`，每首 0.2~2 秒（纯 Python 的 AES 只用在头部，
    主体是 XOR/RC4 流），同步做会把界面卡住好几秒。与 §8.219「转换为 MP3」同一套模式
    （daemon 线程 + 结果投递），只是那边在列表窗、这边在组合根。

    "不支持"与"解密失败"分开收集：前者要给用户一句"先用 Unlock Music 转好再导入"的
    说明（`.kgg`、新版 `.mflac/.mgg`、酷我 KwmV2 的密钥在厂商客户端私有库里），
    后者是文件坏了/格式不对，属于另一种提示。
    """

    def __init__(self, paths, sig):
        super().__init__(daemon=True)
        self._paths = list(paths or [])
        self._sig = sig

    def run(self):
        outs, unsupported, failed = [], [], []
        for p in self._paths:
            try:
                # kind 由解密模块**显式标注**（unsupported / damaged），不靠猜中文串：
                # "解密后无法识别音频格式"是文件坏了，绝不能说成"密钥在客户端库里"。
                ok, out, err, kind = _audio_unlock.unlock_file_status(p)
            except Exception as e:  # noqa: BLE001
                ok, out, err, kind = False, "", f"解密异常：{str(e)[:120]}", "damaged"
            if ok and out:
                outs.append(out)
                write_log(f"[解密] {os.path.basename(p)} → {out}")
            elif kind == "unsupported":
                unsupported.append((p, err))
            else:
                failed.append((p, err or "解密失败"))
        self._sig.done.emit({"paths": outs, "unsupported": unsupported,
                             "failed": failed})


class PlayerHost(QObject):
    """模拟 AVPlayer 主窗口的接口，供搬过来的在线音乐窗口使用。

    它只需要提供 7 个成员（这是实测出来的真实耦合面）：
    `players` / `zone_a` / `zone_b` / `active_zone` / `dark_mode` / `theme_changed` /
    `audio_panel_a` `audio_panel_b` / `_set_audio_volume`。
    """

    theme_changed = Signal(bool)

    def __init__(self, playlist, engine):
        super().__init__()
        self.zone_a = playlist
        self.zone_b = None                     # 单分区：没有 B 区
        self.active_zone = playlist
        self.players = {playlist.zone_id: _EngineAdapter(engine)}
        self.audio_panel_a = None              # 没有"分区音频面板"这个概念了
        self.audio_panel_b = None
        self.dark_mode = config.DARK_MODE_DEFAULT
        # 在线音乐「加入列表」的落地钩子（由 MusicPlayerApp 注入）。
        # 见 `add_audio_to_list()` 的说明：搬运过来的在线音乐代码按 AVPlayer 的
        # `zone_a.add_audio(MediaItem(...))` 写法调用，本项目没有那套分区面板，
        # 所以改为回调应用层统一处理（入列 + 显示列表 + 时长探测）。
        self.on_add_audio = None
        # §8.211（用户）：在线音乐「下载并剪辑」下载完成后打开剪辑窗。
        # 与 `on_add_audio` 同一套思路 —— 在线音乐窗不认识剪辑窗，只把这个意图交给宿主。
        self.on_open_music_editor = None

    def _set_audio_volume(self, zid, value):
        """在线音乐窗口滚轮/滑块改音量时回调到这里"""
        try:
            self.players[zid]._e.set_volume(int(value))
        except Exception:  # noqa: BLE001
            pass

    def add_audio_to_list(self, path):
        """在线音乐「加入列表」入口：把一首歌加进本地播放列表。

        §2026-09-20 修复"在线音乐『加入列表』无效"：
        搬运过来的 `_on_download_done()` 里原本是
            from core.playback_zone import MediaItem      # ← 本项目没有这个模块
            zone.add_audio(MediaItem(..., media_type="audio", ...))
        两个问题叠在一起：`core.playback_zone` 不存在（MusicPlayer 里叫
        `core.playlist`），且本项目的 `MediaItem` 不接受 `media_type` 参数。
        于是这一步直接抛异常，下载完文件落在磁盘上、列表里却什么都没有 ——
        用户看到的就是"点了加入列表但没反应"。

        这里不再去修补那段移植代码的细节，而是把它转成一个**明确的宿主回调**：
        入列、显示列表窗口、补探时长都由应用层做（这些正是它比 AVPlayer 少掉的部分）。
        返回 True/False，供在线音乐窗口如实提示。
        """
        fn = getattr(self, "on_add_audio", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(path))
        except Exception:  # noqa: BLE001
            return False

    def set_dark_mode(self, dark):
        self.dark_mode = bool(dark)
        self.theme_changed.emit(self.dark_mode)

    def open_music_editor(self, path=""):
        """在线音乐「下载并剪辑」下载完成 → 交给应用层打开剪辑窗（§8.211 用户）。

        与 `add_audio_to_list()` 同一套分工：在线音乐窗只管下载，剪辑窗的打开由组合根做
        （那里统一暂停当前播放）。宿主没接钩子时返回 False，供调用方如实提示。
        """
        fn = getattr(self, "on_open_music_editor", None)
        if not callable(fn):
            return False
        try:
            fn(path)
            return True
        except Exception:  # noqa: BLE001
            return False

# §8.115：退出清理只在**真实运行**（走 `main()` 入口）时执行。
# 为什么要这道闸：测试会 `import main` 后直接 `MusicPlayerApp(app)` —— 那是"构造了 App
# 但并非真实运行"的路径，而多数探针**没有隔离 `AV_PERSIST_DIR`**（它们只改了配置文件路径），
# 真让它们触发退出清理就会把开发机上真实的缓存/封面一起删掉。真实程序永远走 `main()`，
# 所以这道闸对用户可见行为没有任何影响。
_REAL_APP = False


def _exit_sweep_enabled() -> bool:
    """退出时要不要扫一遍非收藏缓存（见 `_REAL_APP` 的说明）"""
    return bool(_REAL_APP)


def _make_engine(playlist):
    """按 `config.audio_backend()` 造播放引擎（§8.164）。

    `qt`（默认）走 `core.audio_engine.AudioEngine` —— 那条路**一行没动**，全部老探针
    继续验它；`mpv` 走 `core.mpv_engine.MpvEngine`（自编的音频精简版 libmpv，§8.163）。

    **任何一步失败都退回 qt**，并且留日志：换后端最怕"起不来还不知道为什么"，
    宁可降级到 Qt 也不要白屏。
    """
    try:
        want = config.audio_backend()
    except Exception:  # noqa: BLE001
        want = "qt"
    if want == "mpv":
        try:
            from core.mpv_engine import MpvEngine
            eng = MpvEngine(playlist)
            try:
                eng.set_audio_device(config.audio_output_device())
            except Exception:  # noqa: BLE001
                pass
            write_log("[播放后端] libmpv：%s  audio-buffer=%.2fs  cache=%.1fs  exclusive=%s"
                      % (config.find_mpv_dll() or "?", config.audio_buffer_sec(),
                         config.audio_cache_sec(), config.audio_exclusive()))
            return eng
        except Exception as e:  # noqa: BLE001
            why = ""
            try:
                from core import mpv_engine
                why = mpv_engine._MpvLib.last_error()
            except Exception:  # noqa: BLE001
                pass
            write_log(f"[播放后端] libmpv 初始化失败，已退回 Qt：{str(e)[:160]} {why[:160]}")
    return AudioEngine(playlist)


class _FlatToolTipStyler(QObject):
    """§8.276：把 QToolTip 改成"无边框、无底色、强调色文字"。

    QToolTip 是独立顶层窗，窗口级 QSS 到不了它；应用级 QSS 又太贵（见
    `_apply_app_qss`）。这里用应用级事件过滤器，在它 Show 的当下给**那一个**
    tooltip 控件设属性/调色板/局部样式 —— 只抛光一个小控件，主题切换也不发卡。
    """

    def __init__(self, app, dark_getter):
        super().__init__(app)
        self._app = app
        self._dark_getter = dark_getter
        app.installEventFilter(self)

    def eventFilter(self, obj, event):
        try:
            et = event.type()
            # ⚠ 必须用 `windowType()` 精确比较：`Qt.ToolTip` 是组合枚举（13），
            # 用 `windowFlags() & Qt.ToolTip` 会把任何 `Qt.Window`/`Qt.Popup`
            # 都误判成 tooltip（曾把主壳和下拉弹层刷成透明底，导致下拉变黑）。
            if et == QEvent.Show:
                wt = getattr(obj, "windowType", lambda: None)()
                if wt == Qt.ToolTip:
                    QTimer.singleShot(0, lambda w=obj: self._style(w))
                elif isinstance(obj, QMenu):
                    # §2026-11-10（用户第 1 条）：所有右键菜单跟随主题。
                    # QMenu 是独立顶层弹层，窗口级 QSS 到不了；这里在 Show 事件里
                    # 只给**这一个菜单**刷一次局部样式（子菜单各自 Show，各自刷）。
                    self._style_menu(obj)
            elif et == QEvent.ToolTip:
                QTimer.singleShot(0, self._style_visible)
        except Exception:  # noqa: BLE001
            pass
        return False

    def _style_visible(self):
        for w in QApplication.topLevelWidgets():
            try:
                if w.isVisible() and w.windowType() == Qt.ToolTip:
                    self._style(w)
            except Exception:  # noqa: BLE001
                pass

    def _style_menu(self, menu):
        """给单个 QMenu（含子菜单）套当前主题的底色/文字/选中态。"""
        try:
            from PySide6.QtGui import QColor, QPalette
            from core import theme as _theme
            c = _theme.theme_colors(bool(self._dark_getter()))

            def _qc(v):
                q = QColor(v)
                return q if q.isValid() else QColor("#888888")

            bg = _qc(c["panel"])
            fg = _qc(c["fg"])
            sub = _qc(c["sub"])
            border = _qc(c["border"])
            accent = _qc(c["accent"])
            sel = (f"rgba({accent.red()},{accent.green()},{accent.blue()},0.22)")
            menu.setStyleSheet(
                f"QMenu {{ background:{bg.name()}; color:{fg.name()};"
                f" border:1px solid {border.name()}; padding:4px; }}"
                f"QMenu::item {{ padding:5px 26px 5px 14px; border-radius:4px; }}"
                f"QMenu::item:selected {{ background:{sel}; color:{accent.name()}; }}"
                f"QMenu::item:disabled {{ color:{sub.name()}; }}"
                f"QMenu::separator {{ height:1px; background:{border.name()};"
                f" margin:4px 8px; }}")
            pal = menu.palette()
            pal.setColor(QPalette.Window, bg)
            pal.setColor(QPalette.WindowText, fg)
            pal.setColor(QPalette.Base, bg)
            pal.setColor(QPalette.Text, fg)
            pal.setColor(QPalette.Button, bg)
            pal.setColor(QPalette.ButtonText, fg)
            pal.setColor(QPalette.HighlightedText, accent)
            menu.setPalette(pal)
            menu.update()
            # §2026-11-25（用户）：右键菜单弹出后光标压在菜单左边缘/第一项上，要求向右让 4px。
            self._nudge_menu_from_cursor(menu)
            # §2026-11-25（用户）：右键菜单在屏幕下沿会被裁掉最后几项（如「刷新/删除文件」）。
            # 根因：菜单是在 Show 事件里才套这份 QSS 的（每个 item 多 5px+5px padding、
            # 外框多 1px），而 Qt 早在 Show 之前就按"未套样式"的尺寸算好了弹出位置 ——
            # 套完样式菜单变高，底部就顶出屏幕。这里先同步夹一次（多数情况一帧都不闪），
            # 再等布局落定补一次，兜住"Show 当下尺寸还没算完"的情况。
            self._fit_menu_to_screen(menu)
            QTimer.singleShot(0, lambda m=menu: self._fit_menu_to_screen(m))
        except Exception:  # noqa: BLE001
            pass

    def _nudge_menu_from_cursor(self, menu):
        """右键菜单贴着光标弹出时，光标会压在菜单左边框/第一项上 → 整体右移 4px。

        只处理**根菜单**：子菜单是贴在父菜单项右侧的，按光标挪会跟父菜单错位；
        也只在"菜单左上角就在光标处"（即 `exec(globalPos)` 的右键弹出）时生效，
        按钮下拉、程序定位的菜单保持原位。
        """
        try:
            from PySide6.QtGui import QCursor
            if menu is None or not menu.isVisible():
                return
            if isinstance(menu.parentWidget(), QMenu):
                return
            cur = QCursor.pos()
            g = menu.frameGeometry()
            if abs(g.x() - cur.x()) <= 3 and abs(g.y() - cur.y()) <= 3:
                menu.move(g.x() + 4, g.y())
        except Exception:  # noqa: BLE001
            pass

    def _fit_menu_to_screen(self, menu):
        """把已弹出的 QMenu 夹进当前屏幕的可用区域（四边都管，子菜单同样生效）。

        只做"移动"，不改尺寸：菜单比屏幕还高时至少保证顶部可见，最后几项仍可通过
        键盘/滚动条访问，但常规菜单（十几个 item）夹一次就能完整显示。
        """
        try:
            if menu is None or not menu.isVisible():
                return
            menu.ensurePolished()
            menu.adjustSize()
            scr = menu.screen() or QApplication.screenAt(menu.frameGeometry().center())
            if scr is None:
                scr = QApplication.primaryScreen()
            if scr is None:
                return
            area = scr.availableGeometry()
            r = menu.frameGeometry()
            x, y = r.x(), r.y()
            if r.right() > area.right():
                x -= r.right() - area.right()
            if r.bottom() > area.bottom():
                y -= r.bottom() - area.bottom()
            if x < area.left():
                x = area.left()
            if y < area.top():
                y = area.top()
            if (x, y) != (r.x(), r.y()):
                menu.move(x, y)
        except Exception:  # noqa: BLE001
            pass

    def _style(self, w):
        try:
            from PySide6.QtGui import QColor, QPalette
            from core import theme as _theme
            accent = _theme.runtime_accent(bool(self._dark_getter()))
            w.setAttribute(Qt.WA_TranslucentBackground, True)
            w.setAttribute(Qt.WA_NoSystemBackground, True)
            pal = w.palette()
            pal.setColor(QPalette.ToolTipBase, QColor(0, 0, 0, 0))
            pal.setColor(QPalette.ToolTipText, QColor(accent))
            w.setPalette(pal)
            w.setStyleSheet(
                f"background:transparent; border:none; padding:0px; color:{accent};")
            w.update()
        except Exception:  # noqa: BLE001
            pass


class MusicPlayerApp:
    """应用装配：模型 → 引擎 → 三窗口 → 分组。"""

    def __init__(self, qapp):
        self.qapp = qapp
        self._closing = False
        # §8.276：所有 QToolTip 统一成"透明底 + 强调色字"
        self._tooltip_styler = _FlatToolTipStyler(
            qapp, lambda: getattr(self, "_dark", True))

        # ---- 模型与引擎 ----
        self.playlist = Playlist()
        # §8.230（用户 2026-11-05）：切本地列表时播放不中断的"影子播放队列"。
        # None = 引擎和 live 是同一份；非 None = 引擎正在放它，live 只是"正在看的列表"。
        self._play_queue = None
        # §8.164：引擎由后端开关决定（默认 qt，与从前完全一致）
        self.engine = _make_engine(self.playlist)
        # §8.147（用户："增加「输出设置」项，一个下拉菜单，可以选择输出设备"）：
        # 启动就把上次选的输出设备套上（`""` = 系统默认）。引擎自己会在设备热插拔时
        # 只在"没手动指定"的情况下跟随系统默认（见 `_on_audio_devices_changed`）。
        try:
            _dev = config.audio_output_device()
            if _dev:
                self.engine.set_audio_device(_dev)
        except Exception as e:  # noqa: BLE001
            write_log(f"[输出设备] 启动套用失败（仍用系统默认）：{str(e)[:80]}")
        # §8.202（用户）："音量大小不能持久化" —— 启动把上次的总音量读回来，
        # 先落到引擎（`Playlist.audio_volume`），窗口随后建出来时滑块自然跟着它。
        try:
            self.engine.set_volume(config.player_volume())
        except Exception as e:  # noqa: BLE001
            write_log(f"[音量] 启动恢复失败（按 100% 起）：{str(e)[:80]}")
        # §8.162 Windows 播放防卡顿五件套（进程提权 / 关 EcoQoS / 定时器精度 / 线程守卫 /
        # 防休眠）。**只在真实入口生效** —— 与 §8.115 `_REAL_APP` 同一套闸：测试/探针构造的
        # App 不动机器级设置（否则跑一次回归就把整台机器调了一遍）。播放起停由引擎信号驱动。
        if _REAL_APP:
            try:
                write_log(f"[防卡顿] 已启用：{win_boost.apply(self.engine)}")
            except Exception as e:  # noqa: BLE001
                write_log(f"[防卡顿] 启用失败（不影响播放）：{str(e)[:120]}")
        self.meter = ListMeter(self.engine)        # 频谱/电平数据源（读 _audio_player 的 PCM）
        # §8.166：mpv 后端的频谱 PCM 来自 `pcm-tap-frame` 抽头，把它接到同一个 ListMeter。
        # Qt 后端没有 `set_pcm_sink`（它自己从 QAudioBufferOutput 拿），所以用 getattr 兜一层；
        # 属性不存在（换成上游 mpv）时抽头会静默降级 —— **只是频谱不亮，播放不受影响**。
        try:
            _set_sink = getattr(self.engine, "set_pcm_sink", None)
            if callable(_set_sink):
                _set_sink(self.meter.push_pcm)
        except Exception as e:  # noqa: BLE001
            write_log(f"[频谱抽头] 挂接失败（频谱将静默，播放不受影响）：{str(e)[:120]}")
        self.prober = DurationProber()
        self.prober.duration_ready.connect(self._on_duration)
        self.prober.finished.connect(self._on_probe_batch_done)
        self.host = PlayerHost(self.playlist, self.engine)

        # §8.221（用户）：加密音乐导入时后台解密。同一时刻只跑一个线程，
        # 期间再拖进来的先排队（`_unlock_waiting`），这一批结束再接着解，
        # 免得两个线程各写同一个输出文件。
        self._unlock_sig = _UnlockSignals()
        self._unlock_sig.done.connect(self._on_unlock_done)
        self._unlock_thread = None
        self._unlock_waiting = []
        # 拖到主窗且其中含加密文件时，等解密完成再起播（同步接口拿不到解出来的路径）
        self._unlock_play_pending = False

        # ---- 多本地列表（选项卡）----
        # 顺序很重要：**先恢复**，这样窗口建出来时显示的就已经是上次那个列表，
        # 不会先闪一下空列表再被内容顶掉。
        self.book = PlaylistBook(self.playlist)
        self.book.restore()

        # 主题/背景的运行时状态必须在**建窗之前**写入（2026-11-10 用户：
        # "默认配置打开染色不完全"）。主壳与各面板的构造函数就会先套一次 QSS
        # （标题栏/侧栏/图标/半透明面板都从 `core.theme` 取令牌），晚写就会让
        # 第一帧停在默认蓝或实心底色，只靠后面的 `_set_dark()` 纠正 ——
        # 那一次广播一旦漏掉某块，界面就永远停在旧色上。
        self._dark = bool(config.av_load_config().get(
            "dark_mode", config.DARK_MODE_DEFAULT))
        # 2026-11-22（用户）：任务栏歌词三态（最小化时 / 始终 / 关闭）
        self._tb_mode = config.taskbar_lyric_mode()
        try:
            from core import theme as _theme
            _theme.set_runtime_theme(config.theme_preset(), config.theme_accent())
            _theme.set_runtime_wallpaper(
                bool(config.bg_image_enabled()),
                config.bg_color_custom(False), config.bg_color_custom(True))
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 运行时主题初始化失败（回退默认蓝）：{str(e)[:80]}")

        # ---- 单一顶层窗口 + 三块面板（2.x 唯一形态） ----
        # 旧的 1.x `PanelShell` 与多窗口成组路径已按死代码清理移除；
        # `PlayerWindow` 仅作为隐藏的逻辑宿主（信息区/歌词/桌面歌词/传输控制）。
        self.shell = MainShell()
        self.player_win = PlayerWindow(self.playlist, self.engine, self.meter,
                                       parent=self.shell, as_panel=True)
        self.list_win = PlaylistWindow(self.playlist, parent=self.shell,
                                       as_panel=True)
        self.online_win = OnlineMusicDialog(main_window=self.host,
                                            parent=self.shell, as_panel=True)
        # 2.0 M4：本地与下载页 + 全局下载服务（runner 注入，core 不依赖 UI）
        self.local_page = LocalDownloadPage(self.shell)
        try:
            download_service.get_service().set_runner(run_download_task)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 下载服务初始化失败：{str(e)[:80]}")
        self.local_page.play_requested.connect(self._play_local_path)
        # 2026-11-10（用户）：本地页右上角「播放」= 当前目录整单播放
        self.local_page.play_all_requested.connect(self._play_local_all)
        # §2026-11-09（用户第 6 条）：本地列表右键新增动作
        self.local_page.play_next_requested.connect(self._queue_local_paths_next)
        self.local_page.search_requested.connect(self._search_online_keyword)
        # 2026-11-25：本地与下载 → 音频处理工作台（右键选中项一并带入）；
        # 当前列表（壳）右键的「音乐剪辑」仍走原剪辑窗口，保留旧连接。
        self.local_page.request_music_editor.connect(self.open_music_editor)
        self.local_page.request_audio_workbench.connect(self.open_audio_workbench)
        self.local_page.request_lyric_search.connect(self.open_lyric_search_for_path)
        self.local_page.files_converted.connect(self._on_local_files_converted)
        # §8.286（用户）：本地列表右键「删除文件」——删正在播放/被探针占着的文件
        # 之前，先放开本应用自己的句柄（与本地列表窗同一套钩子）。
        self.local_page.release_file_handles = self._release_file_handles
        self.shell.attach(self.player_win, self.list_win, self.online_win,
                          self.local_page)
        # 面板上的"关闭"：播放器那块翻译成退出程序（见 MainShell 的关闭委托）
        self.shell.on_close_requested = self.quit
        # 在线音乐「加入列表」→ 应用层统一入列（见 PlayerHost.add_audio_to_list）
        self.host.on_add_audio = self._add_audio_from_online
        # §8.211（用户）：在线音乐「下载并剪辑」→ 下载完成后打开剪辑窗（统一暂停播放）
        self.host.on_open_music_editor = self.open_music_editor
        # §2026-09-23（用户第 1 条）：收藏列表播放时，主窗口的播放控件改为控制**收藏列表**。
        # 判据（"这次播放是不是从收藏点起来的"）只有在线音乐窗知道，所以把本窗交给它做路由。
        try:
            self.player_win.set_online_transport(self.online_win)
        except Exception as e:  # noqa: BLE001
            write_log(f"[启动] 播放控件路由注入失败（控件将只控制本地列表）：{str(e)[:80]}")
        self._wire()
        # 2.0 M5.5：恢复上次关闭前的「当前列表」（只恢复列表，不自动起播）
        try:
            self.online_win.restore_current_queue()
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 启动恢复失败（从空列表开始）：{str(e)[:80]}")

        # ---- §8.169 均衡器：主窗「EQ」按钮 → 独立**无边框**小浮窗 ----
        # 位置就在曲名行左侧那个 §8.128 预留槽（`info.btn_eq`），是右边「词」按钮的对称位。
        # 面板是**常驻、非模态**的（关闭=收起，能边听边拖推子），见 `ui/ui_eq_panel.py` 的模块头。
        # ⚠ 面板要在 `self.player_win` 建好之后才能挂父窗 —— 所以放在 `_wire()` 之后。
        #
        # §8.184（用户）："EQ设置持久化" —— **"恢复已存的 EQ" 与 "建面板" 必须分开**。
        # 旧版把 `_apply_eq(...)` / `refresh_eq_button(...)` / `EqPanel(...)` 塞在**同一个 try** 里，
        # 于是"面板建不起来"（历史真发生过：`dark_mode` 取错对象）会把已存的 EQ **一并丢掉**，
        # 界面上还看不出异常、只在日志留一行。现在拆成三段，各失败各的。
        try:
            # 启动就把已存的 EQ 下发给引擎：mpv 的 `af` 是**全局属性**，只需下一次。
            # §8.202：平衡不传（None）⇒ 引擎按 `config.eq_balance()` 读上次的值，
            # 与 EQ/淡入**拼进同一条链**下一次 —— 分两次下发的话后一次会覆盖前一次。
            self._apply_eq(config.eq_enabled(), config.eq_gains())
        except Exception as e:  # noqa: BLE001
            write_log(f"[均衡器] 启动恢复失败（不影响播放）：{str(e)[:100]}")
        try:
            self._sync_visible_eq_buttons(config.eq_enabled(), self._eq_supported())
        except Exception:  # noqa: BLE001
            pass
        try:
            try:
                from ui.ui_eq_panel import EqPanel
            except ImportError:  # pragma: no cover
                from ui_eq_panel import EqPanel
            self.eq_panel = EqPanel(self.player_win,
                                    dark_mode=bool(getattr(self.host, "dark_mode", False)))
            self.player_win.info.eq_panel_requested.connect(self._on_eq_panel_requested)
            self.eq_panel.changed.connect(self._on_eq_changed)
            # §8.184：**建完立刻把已存状态铺到界面上** —— 否则引擎里 EQ 在响、
            # 面板却显示"全 0 / 没选预设"，看着就像"设置没保存下来"。
            self.eq_panel.reload_from_config()
        except Exception as e:  # noqa: BLE001
            # EQ 是锦上添花：装不上只是没有面板入口，**已存的 EQ 仍照配置生效**
            write_log(f"[均衡器] 面板初始化失败（EQ 仍按配置生效，只是没有面板入口）：{str(e)[:120]}")

        # 2026-11-13（用户）：全局快捷键功能整体删除（设置里的「关于」页与相关代码一并移除）。

        # 主题/背景的运行时状态已在**建窗之前**写入（见上方注释），
        # `self._dark` 也在那里按配置取好；这里不再重复写。
        # §8.265（用户第 5 条）：封面取色 —— 封面主色写进主题的 tint 令牌，
        # 所有窗口/控件的中性面跟着变（不再是只染播放条）。
        self._last_cover_img = None
        self._cover_tint_hex = ""
        try:
            cfg = config.av_load_config()
            self._set_dark(bool(cfg.get("dark_mode", config.DARK_MODE_DEFAULT)))
            # §8.209（用户："置顶按钮不需要，删除它"）：主界面不再有置顶入口，
            # 也不再恢复上次的 `always_on_top` —— 否则老配置里留着 true 时，
            # 窗口会一启动就钉在最前且**没有按钮可取消**。
            # §2026-09-24（用户）：桌面歌词「词」开关的初始状态（默认关）
            self.player_win.set_desktop_lyric_on(
                bool(cfg.get("desktop_lyric", config.DESKTOP_LYRIC_DEFAULT)))
            self.player_win.set_desktop_lyric_locked(
                bool(cfg.get("desktop_lyric_lock", config.DESKTOP_LYRIC_LOCK_DEFAULT)))
            # 2026-11-22（用户）：任务栏歌词三态初始值（窗口在 show() 里恢复）
            self.player_win.set_taskbar_lyric_mode(
                config.taskbar_lyric_mode(cfg))
        except Exception:  # noqa: BLE001
            pass

        # 时长补探：恢复出来的列表（配置里只有路径/时长，旧配置连时长都没有）里
        # 凡是还没有时长的，启动后立刻补探一次（用户 §2026-09-20："歌曲时长不能正确显示"）。
        # 以前只有"加入列表"那条路会探测，于是**重启之后整列时长都是 00:00**。
        # 这里用一个防抖定时器：`playlist.changed` 在增删/切页时都会发，不必每发一次就扫一遍。
        self._probe_tried = set()          # 本次会话已排过队的路径（失败的不反复重试）
        self._probe_backlog = []           # AUD-078：还没入队补探的路径（分批消费）
        self._probe_pumping = False        # 已有一批在探针队列里（等 finished 再补）
        # 注意父对象：`MusicPlayerApp` **不是 QObject**（它只持有 qapp），传它给 QTimer
        # 会报 "called with wrong argument types"。这里挂到 qapp 上，
        # 生命周期与应用一致；引用也留在 self 上，不会被回收。
        self._probe_timer = QTimer(self.qapp)
        self._probe_timer.setSingleShot(True)
        self._probe_timer.setInterval(300)
        self._probe_timer.timeout.connect(self._probe_missing_durations)
        # §8.203（用户）：外观字体"每点一次箭头就实时套用一次"，但**落盘**要延迟合并 ——
        # 每格都整份写配置（+ fsync）会让连续点箭头明显发卡。停手 400ms 才写一次，
        # 退出时 `quit()` 里再补一次兜底（否则"调完立刻关窗"那一格就丢了）。
        self._ui_font_pending = None
        self._ui_font_save_timer = QTimer(self.qapp)
        self._ui_font_save_timer.setSingleShot(True)
        self._ui_font_save_timer.setInterval(400)
        self._ui_font_save_timer.timeout.connect(self._save_ui_font_now)
        # §8.268（用户）："改字号也很慢（3 秒以上）" —— 单次应用本身只有几毫秒，
        # 慢的是连续点箭头时**每一格**都把全窗 QSS 重设一遍（还会叠加重绘）。
        # 这里做 120ms 节流：连点期间只应用最后一次，松手后界面立刻到位。
        self._ui_font_target = None
        self._ui_font_apply_timer = QTimer(self.qapp)
        self._ui_font_apply_timer.setSingleShot(True)
        self._ui_font_apply_timer.setInterval(120)
        self._ui_font_apply_timer.timeout.connect(self._apply_ui_font_now)
        # AUD-087：桌面歌词工具条的 A+/A-、透明度、置顶这类高频操作，原来每一下都
        # `av_load_config()` + `av_save_config()` 整份重写（含全部歌单、写两份文件 + fsync）。
        # 改为合并到 500ms 后落盘一次；`quit()`/隐藏窗口时补写，避免最后一下丢失。
        self._dl_pending = {}
        self._dl_save_timer = QTimer(self.qapp)
        self._dl_save_timer.setSingleShot(True)
        self._dl_save_timer.setInterval(500)
        self._dl_save_timer.timeout.connect(self._flush_dl_prefs)
        self.playlist.changed.connect(lambda: self._probe_timer.start())
        self._probe_missing_durations()

        # 启动维护：缓存按"启动次数/天数"清理 + 日志按会话裁剪
        try:
            st = __import__("core.lx_audio_cache", fromlist=["x"]).ensure_launch()
            write_log(f"[启动] 本地音频缓存：{st}")
        except Exception:  # noqa: BLE001
            pass
        cleanup_expired_logs()

    def _probe_missing_durations(self):
        """把"还没有时长"的曲目排进探测队列（串行探测，不阻塞界面）。

        跳过本次会话已排过的路径：探测失败/超时的文件（损坏、临时不在的移动盘）
        不会因为列表每次变化就重排一遍，白占队列 4 秒。

        AUD-078：不再一次性塞入全部缺失项 —— 先进 backlog，再按 `_PROBE_BATCH`
        分批交给串行探针；正在播放的那首优先，其余保持列表顺序。
        """
        todo = []
        for it in self.playlist.audio_playlist:
            p = it.file_path
            if not p or it.duration or p in self._probe_tried:
                continue
            todo.append(p)
        if not todo:
            return
        # 正在播的那首优先补（用户最可能正看着它）
        try:
            cur = self.playlist.current_audio
            curp = getattr(cur, "file_path", "") if cur is not None else ""
        except Exception:  # noqa: BLE001
            curp = ""
        if curp and curp in todo:
            todo.remove(curp)
            todo.insert(0, curp)
        have = set(self._probe_backlog)
        fresh = [p for p in todo if p not in have]
        if not fresh:
            return
        self._probe_backlog.extend(fresh)
        write_log(f"[时长] 待补探 {len(fresh)} 首（分批，每批 {_PROBE_BATCH}）")
        self._pump_probe_backlog()

    def _pump_probe_backlog(self):
        """AUD-078：从 backlog 取一批交给串行探针；完成后再由 finished 补下一批。"""
        if self._probe_pumping or not self._probe_backlog:
            return
        batch = []
        while self._probe_backlog and len(batch) < _PROBE_BATCH:
            p = self._probe_backlog.pop(0)
            if not p or p in self._probe_tried:
                continue
            self._probe_tried.add(p)
            batch.append(p)
        if not batch:
            return
        self._probe_pumping = True
        try:
            self.prober.probe(batch)
        except Exception:  # noqa: BLE001
            self._probe_pumping = False
            # 启动失败：把这一批放回队首并撤销"已排过"标记，下次还能重试
            for p in reversed(batch):
                self._probe_tried.discard(p)
                self._probe_backlog.insert(0, p)

    def _on_probe_batch_done(self):
        """一批探完（或探针队列清空）→ 释放下一批。"""
        self._probe_pumping = False
        if self._probe_backlog:
            QTimer.singleShot(0, self._pump_probe_backlog)

    # ---------------------------------------------------------------- 接线
    def _release_file_handles(self, path):
        """删除本地文件前，放开**本应用自己**占着它的句柄（由列表窗回调进来）。

        为什么需要（§2026-09-21 用户报"正在播放的曲子右键删不掉、报占用"）：本项目有
        **两个** QMediaPlayer 会持有音频文件句柄 —— 播放引擎、以及时长探针（每首最长
        4s，补探整库时会持续很久）。只要还有一处占着，Windows 的 `os.remove` 就是
        `WinError 32`。所以两处都要放开。

        返回 True 表示"确实停掉了它的播放"（调用方只用来写日志）。
        """
        playing = False
        try:
            playing = bool(self.engine.release_file(path))
        except Exception:  # noqa: BLE001
            pass
        try:
            self.prober.release(path)
        except Exception:  # noqa: BLE001
            pass
        return playing

    def _wire(self):
        pw, lw = self.player_win, self.list_win
        pw.request_add_files.connect(self.add_files)
        # 拖到主窗 = 加入当前列表并立刻播放（用户 2026-11-11 第 2 条）；
        # 拖到列表窗 / 点「添加音乐」= 只加入本地列表
        pw.request_add_play_files.connect(self._play_files_now)
        lw.request_add_files.connect(self.add_files)
        lw.request_play_index.connect(self._play_index)
        # §2026-09-21（用户）：本地列表右键"在在线音乐中搜索「…」"
        # → 展开在线面板并把关键词搜出来
        lw.request_online_search.connect(self.search_online_keyword)
        # §8.207（用户）：本地列表右键「音乐剪辑」→ 打开剪辑窗并载入该曲
        lw.request_music_edit.connect(self.open_music_editor)
        # §8.220（用户）：本地列表右键「歌词与封面搜索」→ 为**那一行**开搜歌词/封面窗
        # （它不一定是正在播放的那首，所以关键词/时长/落盘路径全按那一行算）
        lw.request_lyric_search_item.connect(self.open_lyric_search_for_row)
        # §2026-09-21（用户）：删的若是**正在播放**的那首（或还被"时长探针"占着），
        # 先把这些句柄都放开，否则 Windows 下 `os.remove` 直接报 WinError 32。
        lw.release_file_handles = self._release_file_handles
        pw.request_settings.connect(self.open_settings)
        # §8.211（用户）：主菜单「音乐剪辑」→ 打开剪辑窗（不载入曲目，即空白剪辑窗）；
        # 最下方「关闭」→ 与标题栏 × 走同一条退出流程。
        pw.request_audio_workbench.connect(lambda: self.open_audio_workbench())
        pw.request_close_app.connect(self.quit)
        pw.request_about.connect(self.open_about)
        pw.request_toggle_theme.connect(self.toggle_dark)
        # §2026-09-21（用户）：歌词栏右侧那个小刷新按钮 → 打开"搜歌词"窗人工换一版
        pw.request_lyric_search.connect(self.open_lyric_search)
        # §2026-09-24（用户）：曲名右侧的「词」开关（桌面歌词总开关）
        pw.request_toggle_desktop_lyric.connect(self.set_desktop_lyric)
        # §2026-09-24（用户第 2 轮）：右键「词」= 切换锁定（鼠标穿透）
        pw.request_toggle_desktop_lyric_lock.connect(self.set_desktop_lyric_lock)
        # 2026-11-22（用户）：主菜单「任务栏歌词」三态
        pw.request_taskbar_lyric_mode.connect(self.set_taskbar_lyric_mode)
        # §8.149（用户第 3 轮）：歌词显示区右键菜单（内容全是桌面歌词快捷操作）
        pw.request_desktop_lyric_action.connect(self._on_desktop_lyric_action)
        # §8.209（用户）：标题栏「置顶」按钮已删除（主界面不再提供置顶入口）。
        # ---- 多本地列表（选项卡）----
        lw.request_new_list.connect(self.new_list)
        lw.request_switch_list.connect(self.switch_list)
        lw.request_rename_list.connect(self.rename_list)
        lw.request_delete_list.connect(self.delete_list)
        lw.request_move_list.connect(self.move_list)
        # §8.228（用户 2026-11-02）：右键「移动到」/ 拖到选项卡 → 条目移动到另一个本地列表
        lw.request_move_items.connect(self.move_items_to_list)
        self.book.lists_changed.connect(self._sync_tabs)
        self.book.active_changed.connect(self._on_list_switched)
        # §8.230：live 的循环模式被任何入口改动 → 影子队列同步（引擎按影子判断）
        self.playlist.mode_changed.connect(self._sync_play_queue_mode)
        # ---- 显隐 / 布局：单窗口内面板显隐（空间由兄弟面板接手，宿主尺寸不变） ----
        pw.request_toggle_list.connect(
            lambda on: self.shell.set_panel_visible(lw, on))
        pw.request_toggle_online.connect(
            lambda on: self.shell.set_panel_visible(self.online_win, on))
        self.shell.panel_visibility_changed.connect(self._on_panel_visibility_changed)
        self.list_win.closed.connect(self._sync_toggle_states)
        self.online_win.closed.connect(self._sync_toggle_states)
        # §2026-09-21（首次打包测试发现）：**系统关闭**（Alt+F4 / 任务栏"关闭窗口"）
        # 走宿主的 closeEvent，与面板上那个 × 按钮不是同一条路。不接这条的话，
        # 窗口会消失而进程留着（setQuitOnLastWindowClosed(False)），连带 node 子进程
        # 一起残留。接上之后两条路都归到 quit()。
        self.shell.closed.connect(self.quit)
        # 用户 2026-11-11 第 2 条：从系统拖文件到主窗 → 加入当前列表并播放
        try:
            self.shell.files_dropped.connect(self._play_files_now)
        except Exception:  # noqa: BLE001
            pass
        # 主窗关闭 → 整组退出
        pw.closed.connect(self.quit)
        # §项 P：在线歌词落盘 → 立刻刷新信息区字幕。
        # 用户 §2026-09-21："在线音乐没有歌词，播放在线音乐时顺手把歌词也缓存了"。
        # 歌词本身几 KB，现在起播就并行取回；但**刷新这一步不能省**——原先歌词存下来了
        # 却没人通知界面，于是要等"切歌"才重新读一次，播放中一直显示"暂无歌词"。
        self.online_win.lyric_cached.connect(self._on_online_lyric_cached)
        # §2026-09-21（用户第 2 条）：换曲 → 解析封面并显示到频谱区域（点击可切换频谱/封面）
        _COVER_SIGNAL.loaded.connect(self._on_cover_loaded)
        try:
            self.player_win.track_changed.connect(self._refresh_cover)
        except Exception:  # noqa: BLE001
            pass
        # §8.259：后台自动补到封面 → 主线程立刻显示（当前曲仍是它才显示）
        try:
            self.player_win.cover_autofilled.connect(self._on_cover_autofilled)
        except Exception:  # noqa: BLE001
            pass

    def _on_online_lyric_cached(self, _title=""):
        """§项 P：在线歌词一到就重读字幕（静默——只影响信息区那一块）"""
        try:
            self.player_win.reload_lyric()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------- 封面显示（§2026-09-21 用户第 2 条）

    def _refresh_cover(self, name, online, path):
        """换曲 → 解析封面并显示到信息区**频谱区域**（点击可在"频谱 ⇄ 封面"间切换）。

        本地曲 / 已缓存的在线曲：**直接读音频里的嵌入封面**（下载时写进去的），不联网；
        在线远端直链：后台取平台原生封面（`core/cover_art`）。拿不到就清空
        —— 用户："没封面也没事"。

        §8.265 修两个实报问题：
          · "明明写入了封面却不显示" —— 旧实现**先清图再判重**：同一首被重复通知时
            会把已显示的封面擦掉、然后因"键没变"直接 return，从此一直空着。
            现在先判重（已显示成功就不动），失败过的键才允许重试。
          · 本地曲经"影子列表"播放时引擎会报 `online=True`，旧实现拿**上一首在线歌**
            的封面上下文去查，既慢又可能张冠李戴。现在只要 `path` 是本地文件，
            就先按本地曲读它自己的标签（嵌入封面/同名图/封面记忆）。
        """
        # AUD-081：去重键必须带在线上下文（平台/id/album_id/原生封面 URL）——
        # 只按 (曲名, 在线, 本地路径) 会让同名不同平台的歌沿用上一张封面。
        ctx = {}
        if online:
            try:
                ctx = self.online_win.current_cover_context() or {}
            except Exception:  # noqa: BLE001
                ctx = {}
        key = (name, bool(online), path,
               str(ctx.get("platform") or ""), str(ctx.get("id") or ""),
               str(ctx.get("album_id") or ""), str(ctx.get("cover") or ""))
        if key == getattr(self, "_cover_key", None) and getattr(self, "_cover_ok", False):
            return
        self._cover_key = key
        self._cover_ok = False
        try:
            # 清掉上一首的图，避免"新歌还没解析出来时显示着旧封面"（张冠李戴）。
            # §2026-09-23（用户第 3 条）：这里**只清图、不复位显示模式** —— 用户在
            # "频谱 ⇄ 封面"里选的封面模式要跨曲保持（见 `SpectrumWidget.set_cover`）。
            self.player_win.info.set_cover(None)
            # 2.0 M5：主壳播放条封面与取色氛围同步清空
            _sh = getattr(self, "shell", None)
            if _sh is not None and hasattr(_sh, "set_cover_image"):
                _sh.set_cover_image(None)
        except Exception:  # noqa: BLE001
            return
        self._cover_token = getattr(self, "_cover_token", 0) + 1
        token = self._cover_token
        # 在线但已落缓存 → 优先读那个文件（含嵌入封面），比联网快
        local = path or ctx.get("path") or ""
        is_local_file = bool(local) and os.path.isfile(local)

        def work():
            data = None
            try:
                try:
                    import cover_art
                except ImportError:  # pragma: no cover
                    from core import cover_art
                if is_local_file:
                    # 本地文件优先（路径记忆 → 嵌入封面 → 同名图 → 曲名记忆）
                    data = cover_art.cover_bytes(
                        False, local, title=name or "",
                        artist=ctx.get("artist") or "")
                if not data:
                    data = cover_art.cover_bytes(
                        bool(online), local,
                        platform=ctx.get("platform") or "",
                        song_id=ctx.get("id") or "",
                        title=name or ctx.get("title") or "",
                        artist=ctx.get("artist") or "",
                        album_id=ctx.get("album_id"),
                        source=ctx.get("source") or None,
                        cover=ctx.get("cover") or None)
            except Exception:  # noqa: BLE001
                data = None
            # §8.259：平台原生/音源都没给图时，按曲名+歌手跨平台再找一张
            if not data and online:
                try:
                    data = cover_art.cover_bytes_by_search(
                        ctx.get("title") or name or "",
                        ctx.get("artist") or "")
                except Exception:  # noqa: BLE001
                    data = None
            try:
                _COVER_SIGNAL.loaded.emit(token, data)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_cover_autofilled(self, path, data):
        """§8.259：本地曲后台补到封面 → 若当前仍在播它，立刻显示。"""
        try:
            item = self.playlist.current_audio
            cur = str(getattr(item, "file_path", "") or "") if item is not None else ""
        except Exception:  # noqa: BLE001
            cur = ""
        if not cur or os.path.normcase(os.path.abspath(cur)) != \
                os.path.normcase(os.path.abspath(str(path or ""))):
            return
        try:
            from PySide6.QtGui import QImage
            img = QImage.fromData(bytes(data or b""))
            if img.isNull():
                return
        except Exception:  # noqa: BLE001
            return
        try:
            self.player_win.info.set_cover(img)
        except Exception:  # noqa: BLE001
            pass
        try:
            _sh = getattr(self, "shell", None)
            if _sh is not None and hasattr(_sh, "set_cover_image"):
                _sh.set_cover_image(img)
        except Exception:  # noqa: BLE001
            pass
        self._apply_cover_theme(img)
        # AUD-081：自动补封面也要更新成功标记 —— 否则下一次同曲 `_refresh_cover()`
        # 会先清图再重查，把刚补好的封面擦掉（闪空一次）。
        try:
            key = getattr(self, "_cover_key", None)
            kp = str(key[2] or "") if isinstance(key, tuple) and len(key) > 2 else ""
            if kp and os.path.normcase(os.path.abspath(kp)) == \
                    os.path.normcase(os.path.abspath(cur)):
                self._cover_ok = True
                # 作废在途的旧解析结果，避免它晚到后覆盖刚补的封面
                self._cover_token = getattr(self, "_cover_token", 0) + 1
        except Exception:  # noqa: BLE001
            pass

    def _on_cover_loaded(self, token, data):
        """封面解析完成（回到主线程）：字节 → QImage → 信息区频谱区域。"""
        if token != getattr(self, "_cover_token", 0):
            return
        img = None
        if data:
            try:
                from PySide6.QtGui import QImage
                img = QImage.fromData(bytes(data))
                if img.isNull():
                    img = None
            except Exception:  # noqa: BLE001
                img = None
        # §8.265：记下"这一键确实成功了" —— 重复通知同一首时才允许跳过（不擦图）
        self._cover_ok = bool(img is not None)
        try:
            self.player_win.info.set_cover(img)
        except Exception:  # noqa: BLE001
            pass
        # 2.0 M5：主壳播放条封面 + 封面取色氛围
        try:
            _sh = getattr(self, "shell", None)
            if _sh is not None and hasattr(_sh, "set_cover_image"):
                _sh.set_cover_image(img)
        except Exception:  # noqa: BLE001
            pass
        # §8.265：封面取色 —— 有新封面就按它给整个界面染色；没有则恢复原配色
        # §8.277：先让封面/曲名这一帧画出来，再算染色并刷壳（cover → tint 的优先级）
        QTimer.singleShot(16, lambda t=token, i=img: self._apply_cover_theme_later(t, i))

    def _apply_cover_theme_later(self, token, img):
        if token != getattr(self, "_cover_token", 0):
            return
        self._apply_cover_theme(img)

    def _on_panel_visibility_changed(self, _win, _on):
        """壳模式：面板被隐藏/恢复后，把播放器上的两个开关按回正确状态"""
        self._sync_toggle_states()

    def _sync_toggle_states(self):
        """按各面板"开/关"状态同步播放器标题栏上的两个开关按钮。

        判据必须用"面板是否被显式隐藏"，不能用 `isVisible()`：
        宿主没显示（启动前）或最小化时，所有面板的 `isVisible()` 都是 False，
        会把开关误刷成"关"。
        """
        try:
            self.player_win.set_toggle_state(
                self.shell.panel_visible(self.list_win),
                self.shell.panel_visible(self.online_win))
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 文件
    def _show_list_panel(self):
        """确保"本地列表"这块是开着的（加歌/播放时用），并同步开关按钮"""
        self.shell.set_panel_visible(self.list_win, True)
        self._sync_toggle_states()

    def _show_online_panel(self):
        """确保"在线音乐"这块是开着的（本地列表右键"在在线音乐中搜索"时用），并同步开关按钮"""
        self.shell.set_panel_visible(self.online_win, True)
        self._sync_toggle_states()

    def search_online_keyword(self, keyword):
        """本地列表右键「在在线音乐中搜索「…」」→ 展开在线面板并把关键词搜出来。

        §2026-09-21（用户）："本地播放列表也需支持右键选择关键字在在线音乐中搜索"。
        关键词由列表窗从**文件名**猜出（歌名 / 歌手，见 `PlaylistWindow.online_search_keywords`），
        这里只负责"把面板亮出来 + 填词 + 搜"（搜的那步在在线面板自己的
        `search_with_keyword` 里，与面板右键那两项走同一条路）。
        """
        kw = (keyword or "").strip()
        if not kw:
            return
        self._show_online_panel()
        try:
            self.online_win.search_with_keyword(kw)
        except Exception as e:  # noqa: BLE001
            write_log(f"[在线搜索] 从本地列表联动失败：{str(e)[:120]}")

    def add_files(self, paths):
        """导入本地文件（列表拖放 / 「添加音乐」/ 主窗拖放都走这里）。

        §8.221（用户）：各平台客户端下载的**加密容器**先解密再加 —— 解出来的普通音频
        落在 `config.AV_PERSIST_DIR/unlocked`，列表里看到的是解密后的路径（原文件原样保留）。
        解密是纯 CPU/IO，放后台线程；接口立刻返回，解完再自动入列（见 `_on_unlock_done`）。
        """
        paths = [p for p in (paths or []) if p]
        if not paths:
            return
        enc, plain = [], []
        for p in paths:
            if _audio_unlock is not None and _audio_unlock.is_encrypted(p):
                enc.append(p)
            else:
                plain.append(p)
        if plain:
            self._add_files_now(plain)
        if enc:
            self._unlock_and_add(enc)

    def _add_files_now(self, paths):
        """真正入列（原 `add_files` 的正文，未加密路径与解密完成的路径都走这里）。"""
        n = self.playlist.add_files(paths)
        if n:
            write_log(f"[列表] 加入 {n} 首")
            self._show_list_panel()
            # 时长回填（QMediaPlayer 串行探测，不用 ffprobe）
            # §2026-09-21 代码审查修复：原来这里自己拼了一份"没时长的路径"列表，
            # **绕过了 `_probe_tried` 去重表** —— 库里只要有 N 首损坏/临时不在的文件
            # （探测必然超时，单首 4 秒），**每次**添加音乐/拖放都会把这 N 首重新排进
            # 串行队列，最坏一次多等 N×4 秒。改走统一入口，与启动补探共用去重表。
            self._probe_missing_durations()

    def _play_local_path(self, path):
        """本地与下载页双击/右键「播放」：把这一首加入当前列表最后并立即播放。"""
        path = str(path or "")
        if not path or not os.path.isfile(path):
            return
        # AUD-080：加密文件不能直接交给播放器；走"解密完成后播放"的入口
        try:
            if _audio_unlock is not None and _audio_unlock.is_encrypted(path):
                self.add_files_and_play([path])
                return
        except Exception:  # noqa: BLE001
            pass
        ow = getattr(self, "online_win", None)
        if ow is not None and hasattr(ow, "play_local_path_now"):
            try:
                if ow.play_local_path_now(path):
                    return
            except Exception as e:  # noqa: BLE001
                write_log(f"[当前列表] 本地单曲入列失败（回退本地列表）：{str(e)[:80]}")
        before = len(self.playlist)
        self.add_files([path])
        if len(self.playlist) > before:
            self._play_index(before)

    def _play_files_now(self, paths):
        """主窗拖入 / 系统「打开方式」/ 启动参数：加入当前列表并立刻播放。

        用户 2026-11-11 第 2、3 条：这两条入口都要求"进当前列表并播放"，
        与本地页双击同一条链路；在线窗不可用时回退旧的"加入本地列表并播放"。
        """
        got = [str(p) for p in (paths or []) if p]
        if not got:
            return
        # AUD-080：含加密容器时不能走"直接入队播放"（引擎读不了 .ncm），
        # 交给 add_files_and_play 走异步解密，解完再播。
        try:
            if _audio_unlock is not None and any(_audio_unlock.is_encrypted(p) for p in got):
                self.add_files_and_play(got)
                return
        except Exception:  # noqa: BLE001
            pass
        ow = getattr(self, "online_win", None)
        if ow is not None and hasattr(ow, "open_local_paths_now"):
            try:
                if ow.open_local_paths_now(got):
                    return
            except Exception as e:  # noqa: BLE001
                write_log(f"[当前列表] 系统打开文件入列失败（回退本地列表）：{str(e)[:80]}")
        self.add_files_and_play(got)

    def _play_local_all(self):
        """本地页右上角「播放」：清空当前列表 → 当前目录整单加入 → 从第一首开始播。"""
        page = getattr(self, "local_page", None)
        ow = getattr(self, "online_win", None)
        if page is None or ow is None or not hasattr(ow, "set_current_queue_local"):
            return
        try:
            paths = page.current_paths()
            if not paths:
                return
            ow.set_current_queue_local(paths, 0, page.current_label())
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 本地整单播放失败：{str(e)[:80]}")

    def _queue_local_paths(self, paths):
        """「加入当前列表」：只入列，不自动起播（2.0 M5.5 起进影子列表）。"""
        got = [p for p in (paths or []) if p]
        if not got:
            return
        ow = getattr(self, "online_win", None)
        if ow is not None and hasattr(ow, "append_current_queue_local"):
            try:
                if ow.append_current_queue_local(got):
                    return
            except Exception as e:  # noqa: BLE001
                write_log(f"[当前列表] 追加入列失败（回退本地列表）：{str(e)[:80]}")
        self.add_files(got)

    def _queue_local_paths_next(self, paths):
        """「稍后播放」：把本地文件插到当前播放的下一首。"""
        got = [str(p) for p in (paths or []) if p]
        if not got:
            return
        ow = getattr(self, "online_win", None)
        entries = [{"__local__": p, "name": os.path.basename(p), "duration": 0}
                   for p in got]
        if ow is not None:
            try:
                if ow.insert_current_queue_next(entries):
                    return
            except Exception as e:  # noqa: BLE001
                write_log(f"[当前列表] 稍后播放失败（回退追加）：{str(e)[:80]}")
        self._queue_local_paths(got)

    def _search_online_keyword(self, keyword):
        """本地列表右键「搜索歌名/歌手」：切到在线音乐并搜索。"""
        kw = str(keyword or "").strip()
        if not kw:
            return
        ow = getattr(self, "online_win", None)
        if ow is None:
            return
        try:
            shell = getattr(self, "shell", None)
            if shell is not None:
                shell.open_search(kw)          # 侧栏「搜索」页（首页搜索框同款入口）
            else:
                ow.search_with_keyword(kw)
        except Exception as e:  # noqa: BLE001
            write_log(f"[本地] 跳转在线搜索失败：{str(e)[:80]}")

    def _on_local_files_converted(self, items):
        """音频转换完成后同步播放列表 / 当前列表。

        每条兼容两种结构：
          · `(src, dst, delete_original, add_to_list)`（2026-11-11 起）
          · `(src, dst)`（旧二元组，等价于删原文件 + 加入列表）
        规则：删原文件 → 原位置替换；未删且勾选加入列表 → 插到原文件的下一位。
        """
        norm = []
        for x in items or []:
            try:
                if len(x) >= 4:
                    s, d, delete, add = x[0], x[1], bool(x[2]), bool(x[3])
                elif len(x) == 3:
                    s, d, delete = x[0], x[1], bool(x[2])
                    add = True
                else:
                    s, d = x[0], x[1]
                    delete, add = True, True
            except Exception:  # noqa: BLE001
                continue
            if s and d:
                norm.append((str(s), str(d), delete, add))
        if not norm:
            return

        def _k(p):
            try:
                return os.path.normcase(os.path.abspath(p))
            except Exception:  # noqa: BLE001
                return str(p or "")

        mapping = {_k(s): (d, delete, add) for s, d, delete, add in norm}

        # ① 实机播放列表（live / 影子列表）
        try:
            pl = getattr(self, "playlist", None)
            old = list(getattr(pl, "audio_playlist", []) or [])
            out = []
            cur = int(getattr(pl, "current_audio_index", -1))
            delta = 0
            touched = False
            for i, it in enumerate(old):
                out.append(it)
                hit = mapping.get(_k(getattr(it, "file_path", "") or ""))
                if not hit:
                    continue
                dst, delete, add = hit
                if delete:
                    it.file_path = dst
                    it.file_name = os.path.basename(dst)
                    touched = True
                elif add:
                    cp = it.copy()
                    cp.file_path = dst
                    cp.file_name = os.path.basename(dst)
                    out.append(cp)
                    touched = True
                    if 0 <= cur and i < cur:
                        delta += 1
            if touched:
                if len(out) != len(old):
                    pl.audio_playlist[:] = out
                    if cur >= 0:
                        pl.current_audio_index = cur + delta
                pl.changed.emit()
        except Exception as e:  # noqa: BLE001
            write_log(f"[本地] 转换后同步播放列表失败：{str(e)[:80]}")

        # ② 当前列表（含正在播的那一行）
        ow = getattr(self, "online_win", None)
        if ow is not None:
            try:
                entries, _idx, _label = ow.current_queue_items()
                out = []
                changed = False
                for e in entries:
                    out.append(e)
                    p = str(e.get("__local__") or "")
                    hit = mapping.get(_k(p)) if p else None
                    if not hit:
                        continue
                    dst, delete, add = hit
                    if delete:
                        e["__local__"] = dst
                        e["name"] = os.path.basename(dst)
                        changed = True
                    elif add:
                        ne = dict(e)
                        ne["__local__"] = dst
                        ne["name"] = os.path.basename(dst)
                        out.append(ne)
                        changed = True
                if changed:
                    ow.reorder_current_queue(out)
            except Exception as e:  # noqa: BLE001
                write_log(f"[本地] 转换后同步当前列表失败：{str(e)[:80]}")

    def _unlock_and_add(self, paths):
        """加密文件排队解密；同一时刻只跑一个线程（两线程同时写同一输出会互相踩）。"""
        if self._unlock_thread is not None and self._unlock_thread.is_alive():
            self._unlock_waiting.extend(paths)
            write_log(f"[解密] 上一批还没完，{len(paths)} 个文件先排队")
            return
        self._start_unlock(paths)

    def _start_unlock(self, paths):
        write_log(f"[解密] 开始处理 {len(paths)} 个加密文件")
        self._unlock_thread = _UnlockWorker(paths, self._unlock_sig)
        self._unlock_thread.start()

    def _on_unlock_done(self, res):
        """后台解密结果：入列 + 对"解不了"的给出**一句话说明**（§8.221）。"""
        outs = (res or {}).get("paths") or []
        unsupported = (res or {}).get("unsupported") or []
        failed = (res or {}).get("failed") or []
        # AUD-080：pending 是"等这批解完再播"的意图标记，**本轮必须消费掉** ——
        # 解出来全是列表已有文件、或全部解密失败时也不能留到下一批，否则下次
        # 解密完成会突然补播一首用户没点的歌。
        _pending = self._unlock_play_pending
        self._unlock_play_pending = False
        if outs:
            before = len(self.playlist)
            self._add_files_now(outs)
            # 拖到主窗 = 入列并起播；加密文件要等解完才知道路径，所以起播推迟到这里
            if _pending and len(self.playlist) > before:
                self._play_index(before)

        lines = []
        if unsupported:
            lines.append("下面这些文件是加密格式，但密钥保存在厂商客户端的私有数据库里，"
                         "本程序无法离线解密：")
            for p, why in unsupported[:5]:
                lines.append(f"· {os.path.basename(p)}：{why}")
            if len(unsupported) > 5:
                lines.append(f"… 另有 {len(unsupported) - 5} 个")
            lines.append("")
            lines.append("请先用 Unlock Music（`um` 命令行版）解成 mp3/flac，再导入。")
        if failed:
            lines.append("")
            lines.append("解密失败：")
            for p, why in failed[:5]:
                lines.append(f"· {os.path.basename(p)}：{why}")
            if len(failed) > 5:
                lines.append(f"… 另有 {len(failed) - 5} 个")

        if lines and FramelessMessageBox is not None:
            try:
                FramelessMessageBox.information(self.player_win, "加密音乐",
                                                "\n".join(lines).strip())
            except Exception as e:  # noqa: BLE001
                write_log(f"[解密] 提示弹窗失败：{str(e)[:100]}")
        for p, why in unsupported:
            write_log(f"[解密] 放弃 {os.path.basename(p)}：{why}")
        for p, why in failed:
            write_log(f"[解密] 失败 {os.path.basename(p)}：{why}")

        waiting, self._unlock_waiting = self._unlock_waiting, []
        if waiting:
            self._start_unlock(waiting)

    def _on_duration(self, path, seconds):
        # 先写回**所有槽位**（异步探测期间用户可能已切走列表，只改当前页会丢结果），
        # 再让列表窗把可见的那一行刷新一下。
        try:
            self.book.apply_duration(path, seconds)
        except Exception:  # noqa: BLE001
            pass
        self.list_win.apply_duration(path, seconds)

    def add_files_and_play(self, paths):
        """拖到**主窗**：加入列表并立刻播放新加入的第一首。

        用户 2026-09-20："拖拽到列表为加入列表，拖拽到主窗口为加入列表并立刻播放"。
        用"加入前的长度"作为下标 —— `Playlist.add_files` 是**追加**到末尾，所以
        `before` 正好指向这次新加的第一首（即使其中有几首因重复被跳过也不受影响）。

        全部被去重/无效（长度没变）时不播：这种情况多半是"拖了已在列表里的歌"，
        此时强行播会让人以为误触了别的歌。
        """
        before = len(self.playlist)
        _enc = [p for p in (paths or []) if _audio_unlock is not None
                and _audio_unlock.is_encrypted(p)]
        if _enc:
            # 解密异步：先记「解完播」，等 `_on_unlock_done` 把路径加进列表后再起播
            self._unlock_play_pending = True
        self.add_files(paths)
        if len(self.playlist) == before:
            if _enc:
                return              # 加密的那批还在后台解，别当"重复文件"处理
            write_log("[拖放] 拖入的文件均已在列表中，未重复加入、也未起播")
            return
        # AUD-080：普通文件已经起播 → 消费掉"等解密再播"，否则解密完成后会再播一遍打断它
        self._unlock_play_pending = False
        self._play_index(before)

    def _add_audio_from_online(self, path):
        """在线音乐「加入列表」的真正落地：入列 + 显示列表窗 + 补探时长。

        §2026-09-20 修复"加入列表无效"。要点：
          · 入列走 `Playlist.add_files()`（含"同路径去重"与 `changed` 信号 →
            列表窗口自己会刷新），比直接往 `audio_playlist` 里 append 更稳；
          · **必须把列表窗口显示出来**：列表被用户关掉时，加进去的歌会"看不见"，
            看起来仍像没生效；
          · 时长复用 `DurationProber`（QMediaPlayer 串行探测，与本地添加同一条路）。
        返回 True = 确实进了列表（供在线音乐窗口如实提示）。
        """
        if not path or not os.path.isfile(path):
            return False
        n = self.playlist.add_files([path])
        # 无论是否去重命中，都要让列表可见 —— 否则用户以为没加进去
        self._show_list_panel()
        if n:
            write_log(f"[在线音乐] 加入列表：{os.path.basename(path)}")
            self.prober.probe([path])
        else:
            # 去重命中（同一文件已在列表里）也算"已加入"，但要说清楚
            write_log(f"[在线音乐] 已在列表中，未重复加入：{os.path.basename(path)}")
        return True

    def _play_index(self, index):
        """列表双击/右键播放；若曲目文件不存在则跳过并提示"""
        if index < 0 or index >= len(self.playlist):
            return
        item = self.playlist.audio_playlist[index]
        if not item.file_path or not os.path.isfile(item.file_path):
            write_log(f"[播放] 文件不存在：{item.file_path}")
            self.player_win.info.set_file(f"{item.file_name}（文件不存在）", False)
            return
        # §8.230：用户点播当前可见列表的文件 → 播放队列正式切到该列表
        self._attach_play_queue()
        self.engine.play_index(index)

    # ---------------------------------------------------------------- 多本地列表
    # 切页由 PlaylistBook 把内容整块搬进搬出（live 始终是"当前可见列表"）。
    # §8.230 起，"正在播放的那份队列"在切页前会被摘到影子 Playlist 上，
    # 所以切页不再停播，循环/自动下一首继续留在原列表（见下面 _detach_play_queue）。
    def _play_queue_idle(self) -> bool:
        """影子队列是不是已经没在放了（停止后切页要把 live 换回来）。"""
        try:
            if bool(self.engine.is_playing()):
                return False
            # AUD-037：Qt 停止后 `duration()` 仍返回上一首时长（源没卸载），不能再用
            # "duration<=0" 判空闲。有 `is_stopped()` 就以播放器状态为准；没有的旧后端
            # 才退回原来的时长判断。
            fn = getattr(self.engine, "is_stopped", None)
            if callable(fn):
                return bool(fn())
            return int(self.engine.duration()) <= 0
        except Exception:  # noqa: BLE001
            return True

    def _same_as_play_queue(self) -> bool:
        """当前可见列表的内容是否**就是**影子队列里那份（同一批对象）。"""
        q = self._play_queue
        if q is None:
            return False
        a, b = self.playlist.audio_playlist, q.audio_playlist
        if len(a) != len(b) or not a:
            return False
        return all(x is y for x, y in zip(a, b))

    def _detach_play_queue(self) -> bool:
        """切页前把"正在放的队列"摘到影子 Playlist 上（§8.230）。

        条件全满足才摘：引擎还挂在 live、不是在线流、确实有本地曲（在播或暂停）。
        摘完后 live 可以随便换内容，引擎仍按影子队列的循环模式播原来那一列表。
        """
        if self._play_queue is not None:
            return False
        if getattr(self.engine, "playlist", None) is not self.playlist:
            return False
        try:
            if self.engine.is_online_playing():
                return False
            playing = bool(self.engine.is_playing())
            # AUD-037：只有"正在播/暂停且已有源"才接管影子队列；停止态（Qt 的 duration
            # 还残留上一首时长）不能仅凭 duration>0 就摘队列。
            fn = getattr(self.engine, "is_stopped", None)
            if callable(fn):
                stopped = bool(fn())
            else:
                stopped = (not playing) and int(self.engine.duration()) <= 0
        except Exception:  # noqa: BLE001
            return False
        if stopped:
            return False
        idx = int(self.playlist.current_audio_index)
        if not (0 <= idx < len(self.playlist)):
            return False
        q = Playlist()
        q.audio_playlist = list(self.playlist.audio_playlist)
        q.current_audio_index = idx
        q.audio_loop_mode = self.playlist.audio_loop_mode
        q.audio_volume = self.playlist.audio_volume
        q.audio_mute = self.playlist.audio_mute
        q.bind_audio_device_id = self.playlist.bind_audio_device_id
        q.name = self.playlist.name
        q.current_changed.connect(self.player_win._on_track_changed)
        self._play_queue = q
        self.engine.playlist = q
        write_log(f"[列表] 播放队列已脱离「{q.name}」（继续按循环模式播放）")
        return True

    def _attach_play_queue(self, sync_index=False) -> bool:
        """把引擎队列换回 live 并丢弃影子（用户点播/回到原列表时）。"""
        q = self._play_queue
        if q is None:
            return False
        if sync_index:
            try:
                i = int(q.current_audio_index)
                if 0 <= i < len(self.playlist):
                    self.playlist.current_audio_index = i
            except Exception:  # noqa: BLE001
                pass
        self._play_queue = None
        if getattr(self.engine, "playlist", None) is q:
            self.engine.playlist = self.playlist
        write_log("[列表] 播放队列已切回当前列表")
        return True

    def _maybe_reattach_play_queue(self):
        """切页后若看到的就是原来那一列表 → 立刻换回 live（高亮/歌词对齐）。"""
        if self._play_queue is None or not self._same_as_play_queue():
            return
        self._attach_play_queue(sync_index=True)
        try:
            # 同步过的下标要让列表窗重新定位高亮
            self.playlist.current_changed.emit(self.playlist.current_audio_index)
        except Exception:  # noqa: BLE001
            pass

    def _sync_play_queue_mode(self, mode):
        """live 的循环模式被外部改动时，影子队列立刻跟上（引擎按影子判断）。"""
        if self._play_queue is not None:
            self._play_queue.audio_loop_mode = str(mode)

    def _sync_tabs(self):
        """把模型里的列表名与当前页回填到选项卡控件（防信号环在窗口里做）"""
        try:
            self.list_win.sync_tabs(self.book.names(), self.book.active_index())
        except Exception:  # noqa: BLE001
            pass

    def _on_list_switched(self, index):
        """当前列表变了（§8.230：**不再停播**，播放由影子队列接管）。

        §2026-09-23（用户："增加本地列表为什么会中断收藏列表播放？"）：
        这里原来无条件 `self.engine.stop()`，而 `stop()` 会 `_clear_online()` ——
        把**在线流**（在线音乐/收藏列表正在放的那条）一起打死。后来改成 `stop_local()`。

        §8.230（用户 2026-11-05："切换列表时播放不中断"）：切页前
        `_detach_play_queue()` 已把正在放的那份队列摘到影子 Playlist 上，
        引擎不再依赖 live 的内容 —— 所以这里连 `stop_local()` 也不需要了。
        """
        write_log(f"[列表] 当前列表「{self.book.active_name()}」"
                  f"（{len(self.playlist)} 首）")
        self._sync_tabs()

    def switch_list(self, index):
        try:
            index = int(index)
        except Exception:  # noqa: BLE001
            return
        if not (0 <= index < self.book.count()) or index == self.book.active_index():
            return                          # 点当前页/非法下标：什么都不做
        if self._play_queue is not None and self._play_queue_idle():
            self._attach_play_queue()      # 已停止的影子队列直接回收
        self._detach_play_queue()          # 必须在 set_active 之前（要复制 live 内容）
        if self.book.set_active(index):
            self._sync_tabs()
        self._maybe_reattach_play_queue()

    def new_list(self):
        # `add_list()` 内部会 set_active 换掉 live 内容 → 先把播放队列摘出去
        self._detach_play_queue()
        i = self.book.add_list()
        if i < 0:
            write_log("[列表] 列表数量已达上限，未新增")
        else:
            write_log(f"[列表] 新增列表「{self.book.active_name()}」")
        self._sync_tabs()
        self._maybe_reattach_play_queue()   # 上限拒绝时 live 没变 → 立刻换回

    def rename_list(self, index, name):
        if self.book.rename(index, name):
            write_log(f"[列表] 重命名为「{name}」")
        self._sync_tabs()

    def delete_list(self, index):
        old = self.book.name(index)
        if index == self.book.active_index():
            self._detach_play_queue()      # 删当前页会换 live 内容
        if self.book.remove(index):
            write_log(f"[列表] 已删除「{old}」")
        self._sync_tabs()
        self._maybe_reattach_play_queue()

    def move_list(self, frm, to):
        self.book.move(frm, to)
        self._sync_tabs()

    def move_items_to_list(self, rows, dest):
        """§8.228（用户 2026-11-02）：把**当前列表**的选中行移动到第 dest 个本地列表末尾。

        顺序：先从 live 摘掉（走 `remove_many`，当前曲/高亮按下标规则自然修正，与"从列表移除"
        完全同一套语义），再追加到目标槽位。`PlaylistBook` 监听 `changed`，摘除那一步
        已经同步回当前槽位，所以这里只需管目标列表。
        """
        try:
            dest = int(dest)
        except Exception:  # noqa: BLE001
            return
        # AUD-082：先校验目标槽位再动源列表。原实现是"先 remove_many 再 append_items"，
        # 目标下标越界/等于当前页时 append 返回 0，选中歌曲会直接从源列表消失。
        if not (0 <= dest < self.book.count()):
            write_log(f"[列表] 目标列表下标非法（{dest}），未移动")
            return
        if dest == self.book.active_index():
            return
        n = len(self.playlist)
        idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < n})
        if not idx:
            return
        items = [self.playlist.audio_playlist[r] for r in idx]
        # 先追加到目标列表，确认写入成功后才从源列表摘除；数量不足时只摘已写入部分。
        added = self.book.append_items(dest, items)
        if added <= 0:
            write_log(f"[列表] 移动到「{self.book.name(dest)}」失败，源列表保持不变")
            return
        if added < len(items):
            write_log(f"[列表] 目标列表只接收 {added}/{len(items)} 首，"
                      f"源列表仅移除已写入部分")
            idx = idx[:added]
        if not self.playlist.remove_many(idx):
            return
        write_log(f"[列表] 从「{self.book.active_name()}」移动到「{self.book.name(dest)}」"
                  f"{added} 首")
        self._sync_tabs()

    def _dialog_parent(self):
        """AUD-084：子窗的父窗应是主壳，而不是隐藏的逻辑宿主 `player_win`。"""
        return self.shell

    def open_about(self):
        """2026-11-13（用户）：主菜单「关于」→ 弹窗（版本 / 更新日期 / 依赖 / 开发人员）。"""
        from ui.ui_settings_dialog import AboutDialog
        dlg = AboutDialog(parent=self._dialog_parent(),
                          dark_mode=self._dark)
        dlg.exec()

    def _settings_audio_devices(self):
        """设置页输出设备列表：引擎有 `audio_devices()`（mpv）就用它的名字，否则 None。"""
        try:
            getter = getattr(self.engine, "audio_devices", None)
            if callable(getter):
                return list(getter())
        except Exception:  # noqa: BLE001
            pass
        return None

    # ---------------------------------------------------------------- 设置
    def open_settings(self):
        """打开设置窗口。

        `on_sources_reload`：设置里点「刷新音源」热重载了音源目录后，让常驻的在线音乐面板
        重查一次可用平台 —— 这里（组合根）把两边接起来，而不是让模块之间互相 import：
        本项目 UI 模块有 `ui_xxx` 与 `ui.ui_xxx` 两种导入路径，互相 import 会拿到**另一份
        模块对象**，全局信号/模块级状态都不同步（实测踩过：通知静默丢失）。
        """
        dlg = SettingsDialog(parent=self._dialog_parent(), dark_mode=self._dark,
                             on_theme_change=self._set_dark,
                             on_sources_reload=self.online_win.refresh_sources,
                             on_desktop_lyric_change=self._dl_settings_changed,
                             on_audio_device_change=self._on_audio_output_device,
                             # 2026-11-13（用户）：把引擎自己的设备表交给设置页 —— mpv 后端
                             # 必须用它自己的 `wasapi/{GUID}` 名字，Qt 的 ID 映射不上。
                             audio_devices=self._settings_audio_devices(),
                             on_settings_reset=self._on_settings_reset,
                             # §8.171「音效」页：改了均衡/淡入 → 立刻重下发 `af` 滤镜链
                             on_audio_effects_change=self._on_audio_effects,
                             # §8.202「外观设置」页：改字体/字号 → 立刻套用并落盘
                             on_appearance_change=self._apply_ui_font,
                             # 2.0 M5：主题预设 / 自定义强调色 / 封面取色 → 立刻广播
                             on_theme_accent_change=self._apply_theme_accent,
                             # 2026-11-22（用户）：任务栏歌词三态 → 立刻应用
                             on_taskbar_lyric_mode_change=self.set_taskbar_lyric_mode,
                             # 2026-11-10（用户）：背景图片/背景色 → 立刻重刷整窗背景
                             on_background_change=self._apply_background_settings)
        dlg.exec()

    # ---------------------------------------------------------------- 音乐剪辑
    def open_music_editor(self, path=""):
        """§8.207（用户）：打开独立剪辑窗并载入该曲。

        2026-11-25 起本地与下载页的入口改为「音频处理工作台」；这里保留给
        在线音乐「下载并剪辑」与当前列表右键「音乐剪辑」使用。

        单实例：已经开着就只把新文件载进去再激活（重复右键不叠窗口）。
        剪辑窗是**非模态**的 —— 边听边剪、随时回主界面点别的，不阻塞听雪。
        """
        from editor.ui_audio_editor_dialog import AudioEditorDialog

        # §8.211（用户："所有打开『音乐剪辑』时暂停正在播放的音乐"）。
        # 放在这**一个**入口里，菜单 / 本地列表右键 / 在线音乐「下载并剪辑」都经过这里。
        try:
            if self.engine.is_playing():
                self.engine.pause()
        except Exception as e:  # noqa: BLE001
            write_log(f"[音乐剪辑] 暂停播放失败（不影响打开剪辑窗）：{str(e)[:80]}")

        if path and not os.path.isfile(path):
            path = ""
        dlg = AudioEditorDialog.instance()
        if dlg is None:
            dlg = AudioEditorDialog(parent=self._dialog_parent(), audio_path=path,
                                    dark_mode=bool(self._dark))
            # 2026-11-25：剪辑窗导出后按「转换完成」同一套规则同步列表
            dlg.export_done.connect(self._on_editor_export_done)
        elif path:
            dlg.load_file(path)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_editor_export_done(self, info):
        """剪辑/转换窗导出完成（2026-11-25）：复用转换完成的列表同步规则。"""
        info = info or {}
        src = str(info.get("src") or "")
        dst = str(info.get("dst") or "")
        delete = bool(info.get("delete"))
        add = bool(info.get("add"))
        if dst and (delete or add):
            self._on_local_files_converted([(src, dst, delete, add)])

    def open_audio_workbench(self, paths=None, tab_index=None):
        """2026-11-26（用户 v2）：音频工作台（单页多轨）。

        加一轨直接导出=格式转换；设起止=剪辑；多轨=混音；选中轨右键=分离。
        单实例：已经开着就把新文件追加到音轨末尾并激活，不叠窗口。
        """
        from ui.ui_audio_workbench import AudioWorkbenchDialog

        try:
            if self.engine.is_playing():
                self.engine.pause()
        except Exception as e:  # noqa: BLE001
            write_log(f"[工作台] 暂停播放失败（不影响打开窗口）：{str(e)[:80]}")

        if isinstance(paths, str):
            paths = [paths]
        paths = [p for p in (paths or [])
                 if p and os.path.isfile(p)] if paths else []

        dlg = AudioWorkbenchDialog.instance()
        if dlg is None:
            dlg = AudioWorkbenchDialog(
                parent=self._dialog_parent(),
                dark_mode=bool(self._dark),
                paths=paths, tab_index=tab_index)
            # 转换结果 → 复用「本地页转换完成」那套列表同步（原位置替换/插入下一位）
            dlg.files_converted.connect(self._on_local_files_converted)
            # 分离/合成产物 → 加入当前列表
            dlg.files_separated.connect(self.add_files)
        elif paths:
            dlg.add_paths(paths)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_settings_reset(self):
        """§8.157（用户第 1 条）：设置整体恢复默认后的收尾 —— 把**活着的窗口/引擎**也拉回默认。

        为什么非做不可：光删配置键只解决了"落盘"那一半 ——
          · 主窗口几何是**退出时**由 `MainShell.save_state()` 按**当时**的真实值写回去的，
            不把窗口摆回默认，等于下次启动又变回来；
          · 置顶、输出设备、桌面歌词样式/位置同理，它们各自有"活的"状态。
        配置本身已由 `SettingsDialog._on_reset_settings()` 删干净（主题/桌面歌词
        在那一步里已经通知过，这里只补窗口与设备）。
        """
        try:
            self.shell.fit_to_body()            # 本体回到默认尺寸
            self.shell.apply_default_layout()   # 重新摆到"屏幕中央偏上"
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 主窗口几何归位失败：{str(e)[:80]}")
        try:
            self._apply_topmost(False)              # 默认不置顶（也会写回 always_on_top）
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 置顶归位失败：{str(e)[:80]}")
        try:
            # 桌面歌词：样式回默认；`dl_x/dl_y` 已删 → 组合根会按九宫格重摆位置；
            # 总开关默认是"关"，所以这一步通常就把那扇窗收掉了。
            self._dl_settings_changed()
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 桌面歌词归位失败：{str(e)[:80]}")
        try:
            self._on_audio_output_device("")        # 回到"系统默认输出设备"
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 输出设备归位失败：{str(e)[:80]}")
        # §8.171：`af` 滤镜链（动态归一 / 10 段 EQ / 起播淡入）也是**活在引擎上**的 ——
        # 只删配置键的话，当前这条链还挂着旧值（用户会看到"重置了但音效还在"）。
        # 这里按（已回默认的）配置重下发一次，并把 EQ 浮窗与主窗 EQ 按钮也拉回默认。
        try:
            self._on_audio_effects()
            self.eq_panel.reload_from_config()
            self._sync_visible_eq_buttons(config.eq_enabled(), self._eq_supported())
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 音效/EQ 归位失败：{str(e)[:80]}")
        # §8.202：界面字体也回默认（配置键已删，`apply(None, None)` 会读回默认值）
        try:
            ui_font.apply(self.qapp)
        except Exception as e:  # noqa: BLE001
            write_log(f"[重置] 界面字体归位失败：{str(e)[:80]}")
        write_log("[重置] 设置已全部恢复默认（歌单/收藏/缓存/封面记忆/音源记录未动）")

    def _apply_ui_font(self, family=None, size=None):
        """§8.202：套用界面字体（设置页「外观设置」改动 → **立刻生效**）。

        `family` 空串 = 系统默认；`size` 单位 px。应用失败只记日志，界面保持原样。

        §8.203（用户）："按下一次箭头就实时调整一次字体，可延迟落盘避免连续点击卡顿"。
        §8.268（用户）："改字号也很慢（3 秒以上）" —— 单次应用只有几毫秒，慢在连点
        期间每一格都把全窗 QSS 重设一遍再叠加重绘。现在应用也做 **120ms 节流**：
        连点只落最后一次，停手后 120ms 内到位（单次点击的观感仍然是"立刻"）。
        """
        self._ui_font_target = (family, size)
        try:
            if not self._ui_font_apply_timer.isActive():
                self._ui_font_apply_timer.start()
        except Exception:  # noqa: BLE001
            self._apply_ui_font_now()

    def _apply_ui_font_now(self):
        """节流定时器的真正执行点：把最近一次的字体/字号套到界面。"""
        target = getattr(self, "_ui_font_target", None)
        if target is None:
            return
        family, size = target
        try:
            ui_font.apply(self.qapp, family, size)
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 字体套用失败（界面保持原样）：{str(e)[:100]}")
            return
        self._ui_font_pending = (family, size)
        try:
            self._ui_font_save_timer.start()
        except Exception:  # noqa: BLE001
            self._save_ui_font_now()

    def _save_ui_font_now(self):
        """把最近一次字体/字号改动**落盘**（延迟合并写的真正执行点；退出前也会补调）。"""
        pending = self._ui_font_pending
        if not pending:
            return
        try:
            config.save_ui_font(family=pending[0], size=pending[1])
        except Exception as e:  # noqa: BLE001
            # AUD-083：写盘失败时保留 pending（磁盘满/只读/杀软占用），
            # 退出前 `quit()` 还会再补调一次，不会把用户最后一次设置永久丢掉。
            write_log(f"[外观] 字体设置落盘失败：{str(e)[:80]}")
            return
        # 写盘成功才清空；期间用户可能又调了一格，别把新值一起清掉。
        if self._ui_font_pending is pending:
            self._ui_font_pending = None

    def _on_audio_output_device(self, dev_id):
        """§8.147：设置页「输出设置」换了设备 → 立刻切（`""` = 系统默认输出设备）。"""
        try:
            self.engine.set_audio_device(str(dev_id or ""))
            # 2026-11-13：把引擎**实际**落到的设备也记下来 —— 名字对不上时 mpv 会静默
            # 退回 auto，只看"已切换"根本发现不了（用户报的"切换不生效"就是这么来的）。
            actual = ""
            getter = getattr(self.engine, "audio_device", None)
            if callable(getter):
                try:
                    actual = str(getter() or "")
                except Exception:  # noqa: BLE001
                    actual = ""
            write_log(f"[输出设备] 已切换：{dev_id or '(系统默认)'}"
                      + (f" → {actual}" if actual else ""))
        except Exception as e:  # noqa: BLE001
            write_log(f"[输出设备] 切换失败：{str(e)[:80]}")

    def _on_audio_effects(self):
        """§8.171：设置页「音效」改了音量均衡 / 起播淡入 → 让引擎**立刻**重下发 `af` 链。

        为什么是"整条重下发"而不是"只改那一项"：`af` 是**一个**属性 —— 动态归一、10 段 EQ、
        起播淡入**共用同一条串**（见 `config.audio_chain`）。改了其中任一项，都得按当前配置
        把整条重新拼一次；否则会被上一次设的串**整条覆盖掉**（表现就是
        "开了 EQ 就没有淡入"这种最难查的现象）。
        """
        fn = getattr(self.engine, "apply_filters", None)
        if fn is None:                 # qt 后端没有滤镜能力（`eq_supported()` 同为 False）
            return
        try:
            fn()
            write_log("[音效] 已按新设置重下发滤镜链")
        except Exception as e:  # noqa: BLE001
            write_log(f"[音效] 重下发失败（不影响播放）：{str(e)[:100]}")

    # ---------------------------------------------------------------- 搜歌词（人工替换）
    def open_lyric_search(self):
        """歌词栏右侧小按钮：打开「搜歌词」窗，让人**人工挑一版**替换。

        为什么需要人工这条路：自动那条（`lx_bridge.fetch_lyric_any`）是按"曲名+歌手"
        打分挑最像的一条，**关键词本身不对时它挑不出来**（本地文件名不规范、曲名带一堆
        后缀，或原平台就是没有）。用户反馈的正是这种。所以这里把候选都摆出来，并把
        时间信息（行数/首句/有没有时间轴）显示出来 —— 能不能当字幕用全看这个。
        """
        if not _lx_available():
            # 桥接不可用：不静默什么都不发生 —— 让对话框自己把原因显示出来
            # （它有 `lxbridge is None` 的分支，会写上"歌词桥接不可用"）
            write_log("[歌词搜索] 桥接模块不可用，仍打开窗口以便给出提示")
        kw, title, path = self._lyric_search_context()
        self._open_lyric_search_window(kw, title, path, self._current_track_duration_ms())

    def open_lyric_search_for_row(self, row):
        """§8.220（用户）：本地列表右键「歌词与封面搜索」——为**鼠标指着的那一首**开窗。

        与 `open_lyric_search`（针对正在播放的那首）的区别只有"针对谁"：
        这一行不一定在播放，所以关键词、曲名、时长、落盘目标**全按这一行的文件算**，
        一点不读当前播放状态 —— 否则会把歌词写到正在播的那首去（那就成了写错歌）。
        """
        try:
            item = self.playlist.audio_playlist[int(row)]
        except Exception:  # noqa: BLE001
            return
        self.open_lyric_search_for_path(getattr(item, "file_path", "") or "")

    def open_lyric_search_for_path(self, path):
        """按**文件路径**搜歌词 / 封面（2.0 本地页右键用，不依赖播放列表行号）。"""
        path = str(path or "")
        if not path or not os.path.isfile(path):
            write_log("[歌词搜索] 这一条的文件不在磁盘上，无法搜歌词 / 封面")
            return
        title = os.path.basename(path)
        kw = title
        try:
            from core import lx_bridge as lb
            cands = lb.guess_title_artist(path)     # 与"自动补歌词"同一套取法
            if cands:
                t, a = cands[0]
                kw = f"{t} {a}".strip()
                title = t or title
        except Exception:  # noqa: BLE001
            pass
        # 时长：本地页的探针结果（秒）拿来当候选排序键；拿不到就传 0。
        dur_ms = 0
        try:
            page = getattr(self, "local_page", None)
            sec = float((getattr(page, "_dur", {}) or {}).get(path, 0) or 0)
            dur_ms = max(0, int(sec * 1000))
        except Exception:  # noqa: BLE001
            dur_ms = 0
        self._open_lyric_search_window(kw, title, path, dur_ms, target_path=path)

    def _open_lyric_search_window(self, kw, title, path, dur_ms, target_path=""):
        """开「搜索歌词 / 封面」窗并对回调分工。

        `target_path` 非空 = **针对指定文件**（本地列表右键那一行）：
          · 歌词写到它同名 .lrc；封面只嵌它自己那份文件（不去碰下载目录里的同名文件）；
          · 写完后**只有**它正好是当前播放的那首才刷新界面（见 `_is_playing_path`）。
        为空 = 针对当前曲目（老路径，含在线曲）：沿用原来那套"当前曲目"回调。
        """
        try:
            from ui.ui_lyric_search import LyricSearchDialog
        except ImportError:  # pragma: no cover
            from ui_lyric_search import LyricSearchDialog
        if target_path:
            song_key = _path_key(target_path)
            on_apply = lambda text, cand=None: self._write_searched_lyric(   # noqa: E731
                target_path, title, text, cand)
            on_apply_cover = lambda data, cand=None: self._apply_searched_cover(  # noqa: E731
                data, cand, ctx=("", "", title, target_path))
        else:
            song_key = self._lyric_song_key()
            # AUD-086：把"这首歌写到哪个文件"在**开窗时**就固化进闭包。搜索常要几十秒，
            # 期间自动切歌；若应用阶段再读播放状态，歌词/封面会写到下一首。
            lyric_path, platform, sid, otitle = path, "", "", ""
            if not lyric_path or not os.path.isdir(os.path.dirname(lyric_path)):
                lyric_path, platform, sid, otitle = self._online_lyric_target()
            _title = title
            on_apply = lambda text, cand=None: self._write_searched_lyric(   # noqa: E731
                lyric_path, _title, text, cand,
                platform=platform, sid=sid, otitle=otitle)
            cover_ctx = self._cover_identity()
            on_apply_cover = lambda data, cand=None: self._apply_searched_cover(  # noqa: E731
                data, cand, ctx=cover_ctx)
        # "当前使用项"记忆：这首歌上次**手动替换**选中的候选 → 开窗即排第一并选中。
        current_key = ""
        try:
            # 用**包限定**导入：和 `ui_lyric_search` 里那份必须是同一个模块对象，
            # 否则会出现"两套内存状态"（§8.72.4 双份模块的老坑）。
            from core import lyric_search_cache as lsc
            current_key = lsc.get_current(song_key)
        except Exception:  # noqa: BLE001
            current_key = ""
        dlg = LyricSearchDialog(parent=self._dialog_parent(),
                                dark_mode=bool(self._dark),
                                keyword=kw, song_name=title,
                                target_duration=dur_ms,
                                current_key=current_key, song_key=song_key,
                                on_apply=on_apply,
                                on_apply_cover=on_apply_cover)
        dlg.exec()

    def _lyric_song_key(self):
        """这首歌在"歌词搜索记忆"里的身份键（给 `lyric_search_cache` 用）。

        优先用**歌词落地路径**：本地曲是与音频同名的 .lrc，在线曲是缓存里那个
        确定性算出的缓存文件名 —— 都唯一且稳定，比曲名可靠（同名歌不止一首）。
        拿不到路径（在线远端、缓存目标还没算出来）才退回曲名。
        """
        _kw, title, path = self._lyric_search_context()
        if path:
            try:
                return os.path.normcase(os.path.abspath(path))
            except Exception:  # noqa: BLE001
                return path
        return f"title:{title}" if title else ""

    def _lyric_search_context(self):
        """当前曲目的 (搜索关键词, 曲名, 歌词落地路径)。

        "原搜索关键字"是这样定的：**在线歌**用它的曲名（搜它时用的就是这个词）；
        **本地歌**按 `曲名 - 歌手` 猜（与"自动补歌词"同一套 `guess_title_artist`），
        猜不出来就退回文件名。
        """
        # AUD-085：桥接模块装坏/依赖缺失时不能在这里抛 ImportError ——
        # 否则 `open_lyric_search()` 还没走到开窗就中断，用户点按钮毫无反应。
        try:
            from core import lx_bridge as lb
        except Exception:  # noqa: BLE001
            lb = None
        title, path = "", ""
        online = False
        try:
            online = bool(self.engine.is_online_playing())
        except Exception:  # noqa: BLE001
            online = False
        if online:
            title = self.engine.online_title() or ""
            url = self.engine.online_url() or ""
            if url and os.path.isfile(url):
                path = url                    # 在线语义但数据源是本地缓存
            else:
                path = self._online_lyric_target()[0]
            return title, title, path
        item = self.playlist.current_audio
        if item is not None and item.file_path:
            path = item.file_path
            title = item.file_name or os.path.basename(path)
        kw = title
        try:
            cands = lb.guess_title_artist(path) if lb is not None else []
            if cands:
                t, a = cands[0]
                kw = f"{t} {a}".strip()
                title = t or title
        except Exception:  # noqa: BLE001
            pass
        return kw, title, path

    def _current_track_duration_ms(self):
        """当前曲目时长（毫秒）；拿不到返回 0。

        搜歌词窗要拿它当**排序第二键**（与当前曲目时长最接近的候选排在前面，
        因为同名歌常有原版 / Live / 翻唱多版）。取法与播放器刷新状态栏时同一套：
        优先问引擎，引擎还没有（本地曲刚载入还没探到）就退回列表条目的秒数。
        """
        try:
            dur = int(self.engine.duration() or 0)
        except Exception:  # noqa: BLE001
            dur = 0
        if dur <= 0:
            item = self.playlist.current_audio
            if item is not None and getattr(item, "duration", 0):
                try:
                    dur = int(float(item.duration) * 1000)
                except Exception:  # noqa: BLE001
                    dur = 0
        return max(0, dur)

    def _online_lyric_target(self):
        """在线**远端直链**时歌词该写到哪：交给在线音乐窗口算。

        为什么问它：缓存文件名是按 platform/id/音质 + 直链指纹生成的，
        只有它手里有这几个值（本层拿不到）。返回 (路径, platform, sid, 曲名)。
        """
        try:
            fn = getattr(self.online_win, "current_cache_target", None)
            if callable(fn):
                return fn()
        except Exception:  # noqa: BLE001
            pass
        return "", "", "", ""

    def _apply_searched_lyric(self, lyric_text, item):
        """把用户挑中的那版歌词落盘并立刻显示。返回 `(ok, msg)` 给对话框提示。"""
        _kw, title, path = self._lyric_search_context()
        platform = sid = otitle = ""
        if not path or not os.path.isdir(os.path.dirname(path)):
            path, platform, sid, otitle = self._online_lyric_target()
        return self._write_searched_lyric(path, title, lyric_text, item,
                                          platform=platform, sid=sid, otitle=otitle)

    def _write_searched_lyric(self, path, title, lyric_text, item=None,
                              platform="", sid="", otitle=""):
        """把一版歌词写到 `path`（§8.220 起也被"本地列表指定那一首"复用）。

        `platform / sid / otitle` 只对在线曲有意义（写完要登记进"曲名 → 歌词文件"索引）；
        本地列表那条只传 `path`，写完不登记索引。
        """
        if not lyric_text:
            return False, "这版歌词是空的。"
        from core import lx_bridge as lb
        if not path:
            return False, ("这首歌没有可写的本地文件（在线直链且还没缓存完），"
                           "先让它缓存好、或换一首再试。")
        try:
            # 不再合并翻译：这是用户**手工挑的一版**，保持原样最可预期
            text = lb.fix_kg_lyric(lyric_text)
            # 2026-11-30（用户）：候选带独立逐字数据（酷狗 KRC 等）时一并写进
            # `.lrc` 的 `[wx:]` 行 —— 否则明明挑了标「逐字歌词」的那版，替换后
            # 逐字数据却丢了（行内 `<mm:ss.xxx>` 格式的主歌词本身已带，不用处理）。
            lx = str((item or {}).get("lxlyric") or "").strip()
            if lx and "[wx:" not in text:
                text = lb.build_lrc(
                    {"lyric": text, "lxlyric": lb.fix_kg_lyric(lx)},
                    with_translation=False, with_lxlyric=True)
            saved = lb.save_lyric(text, path, encoding=config.lyric_file_format())
        except Exception as e:  # noqa: BLE001
            return False, f"写入失败：{str(e)[:120]}"
        if not saved:
            return False, "写入失败（目录不可写？）"
        # 在线：还要登记进"曲名 → 歌词文件"索引 —— 远端直链播放时信息区是按**曲名**
        # 反查歌词的，不登记就"写进去了但界面上没有"
        if platform and sid:
            try:
                import lx_audio_cache as ac
            except ImportError:  # pragma: no cover
                from core import lx_audio_cache as ac
            try:
                ac.put_lyric(platform, sid, otitle or title, saved)
            except Exception:  # noqa: BLE001
                pass
        # §8.220：只有写的正是**当前播放**那首才重读字幕 —— 给列表里别的歌写词时
        # 重读毫无意义，而且"自动补充歌词"开着时它还会给当前曲目发一次联网请求。
        # （在线远端直链没有"同名文件"可比，`platform/sid` 非空即当前曲目，照旧重读。）
        if (platform and sid) or self._is_playing_path(path):
            try:
                self.player_win.reload_lyric()
            except Exception:  # noqa: BLE001
                pass
        write_log(f"[歌词搜索] 已替换：{os.path.basename(path)}"
                  f"（{len(text)} 字节，来自 {item.get('platform') if item else '?'}）")
        return True, ""

    def _is_playing_path(self, path):
        """`path` 是不是**正被播放**的那份本地文件（决定"写完后要不要刷新界面"）。

        §8.220：右键搜的那首常常不是正在播的那首，那种情况下重读歌词/封面既没意义，
        `reload_lyric()` 在"自动补充歌词"开着时还会给当前曲目多发一次联网请求。
        """
        if not path:
            return False
        key = _path_key(path)
        try:
            if self.engine.is_online_playing():
                return key == _path_key(self.engine.online_url() or "")
        except Exception:  # noqa: BLE001
            return False
        item = self.playlist.current_audio
        return item is not None and key == _path_key(getattr(item, "file_path", ""))

    # ------------------------------------------- 封面替换（§2026-09-23 用户）
    def _cover_track_key(self):
        """`_refresh_cover` 要的那个 `(曲名, 是否在线, 本地路径)` —— 与"换曲"时同一口径。"""
        online = False
        try:
            online = bool(self.engine.is_online_playing())
        except Exception:  # noqa: BLE001
            online = False
        if online:
            name = self.engine.online_title() or "在线音乐"
        else:
            item = self.playlist.current_audio
            name = item.file_name if item is not None else "—"
        return name, online, self._current_cover_target_path()

    def _current_cover_target_path(self):
        """当前曲目**可写入封面**的本地文件路径（没有则 ""）。

        与歌词那侧同一套判断：本地曲用它的路径；在线曲优先用"播放器正在读的那个
        本地缓存文件"（`online_url()` 可能直接就是缓存文件），其次问在线面板要缓存目标。
        都没有 = 还在放远端直链 → 没有文件可写。
        """
        try:
            if self.engine.is_online_playing():
                url = self.engine.online_url() or ""
                if url and os.path.isfile(url):
                    return url
                ctx = self.online_win.current_cover_context() or {}
                p = ctx.get("path") or ""
                return p if p and os.path.isfile(p) else ""
        except Exception:  # noqa: BLE001
            return ""
        item = self.playlist.current_audio
        p = getattr(item, "file_path", "") if item is not None else ""
        return p if p and os.path.isfile(p) else ""

    def _cover_identity(self):
        """当前曲目的封面身份：`(platform, song_id, title, 可写本地文件, artist)`。

        在线曲的信息从在线面板的 `current_cover_context()` 拿（那本来就是为封面解析
        建的：platform/id/title/album_id/本地缓存路径）；本地曲只有曲名与文件路径。
        artist 一并固化（AUD-086 复核）：应用封面时不再回读"当前正在播"的歌手。
        """
        platform = sid = title = artist = ""
        try:
            online = bool(self.engine.is_online_playing())
        except Exception:  # noqa: BLE001
            online = False
        if online:
            try:
                ctx = self.online_win.current_cover_context() or {}
            except Exception:  # noqa: BLE001
                ctx = {}
            platform = ctx.get("platform") or ""
            sid = str(ctx.get("id") or "")
            title = ctx.get("title") or self.engine.online_title() or ""
            artist = ctx.get("artist") or ""
        else:
            item = self.playlist.current_audio
            title = (item.file_name if item is not None else "") or ""
        return platform, sid, title, self._current_cover_target_path(), artist

    def _current_cover_artist(self):
        """当前曲目的歌手（用于在下载目录里认出"这首歌的那份文件"）。"""
        try:
            if self.engine.is_online_playing():
                ctx = self.online_win.current_cover_context() or {}
                return ctx.get("artist") or ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _downloaded_file_for(self, title, artist):
        """在**下载目录**里找这首歌已下载的那份文件（找不到返回 ""）。

        §2026-09-23（用户实测）：`_current_cover_target_path()` 对在线曲只会返回
        `lx_audio_cache` 里的**临时缓存文件** —— 而那份文件会被"启动 N 次/天数"清理淘汰，
        用户真正在意的是下载到 `C:\\Music` 的那一份。手动挑的封面必须**也**写进去，
        否则用户看到的就是"下载后没封面、手动应用后文件里还是没有封面"。

        文件名按 `format_music_name`（与下载时同一口径）匹配，并允许 `(2)` 这类去重后缀。
        """
        if not title:
            return ""
        try:
            # §8.175：`lx_bridge` 有可变模块状态（`_proc`）→ 一律走 `core.` 这一条，
            # 裸导入会拿到另一份模块对象（本项目"双路导入"的老坑）。
            from core import lx_bridge
        except ImportError:  # pragma: no cover
            import lx_bridge
        base = lx_bridge.format_music_name(title, artist or "")
        for ch in '<>:"/\\|?*':
            base = base.replace(ch, "_")
        base = base.strip().lower()
        if not base:
            return ""
        try:
            d = config.audio_download_dir()
        except Exception:  # noqa: BLE001
            return ""
        if not d or not os.path.isdir(d):
            return ""
        exts = {e.lower() for e in getattr(config, "AUDIO_EXTENSIONS", ())}
        try:
            names = os.listdir(d)
        except OSError:
            return ""
        for n in sorted(names):
            stem, ext = os.path.splitext(n)
            if exts and ext.lower() not in exts:
                continue
            s = stem.strip().lower()
            # 精确同名，或"同名 + (n)"去重后缀
            if s == base or (s.startswith(base) and s[len(base):].strip().startswith("(")):
                p = os.path.join(d, n)
                if os.path.isfile(p):
                    return p
        return ""

    def _apply_searched_cover(self, data, item=None, ctx=None):
        """把「封面搜索」挑中的那张图应用给**当前曲目**（或 `ctx` 指定的那一首）。

        契约与 `_apply_searched_lyric` 一致（对话框只负责提示，不碰文件）——
        "写哪儿、写完刷新谁"都在组合根，这样它俩都好单独测。

        `ctx`（§8.220 新增，可选）= `(platform, sid, title, path[, artist])` 显式身份：
        本地列表右键「歌词与封面搜索」时传 `("", "", 曲名, 那一行的文件)`，
        这时只写那一份文件、**不去下载目录找同名文件**（那是在线曲才有的额外目标）。
        第 5 项 artist 用于"下载目录同名文件"目标，开窗时固化（AUD-086 复核）。

        §2026-09-23（用户）**两条路都走**，而不是二选一：

        ① **本地文件 → 直接嵌进文件标签**（`pic_embed`，与下载时同一条路）。
           这是"文件自带"：换机器、换播放器、缓存被清都还在。支持 mp3/flac/m4a/ogg/opus。
        ② **记进 `cover_memory`**（独立于音频缓存的记忆）。
           为什么②不可省：在线曲可能**还没有本地文件**（远端直链）、或者音频容器
           **根本不支持嵌入**（wma/ape/aiff 等）—— 只做①的话用户辛苦挑的图当场就丢。
           而且即便①成功，音频缓存本身会被"启动 N 次后清理"淘汰，封面也跟着没；
           ②的寿命独立于它，下次点同一首歌直接调取。

        所以：**只要记住了就算成功**（哪怕这个格式嵌不进去），并如实告知差异。
        """
        if not data:
            return False, "这张图是空的。"
        if ctx:
            platform, sid, title, path = ctx[:4]
            artist = ctx[4] if len(ctx) > 4 else self._current_cover_artist()
        else:
            platform, sid, title, path, artist = self._cover_identity()
        try:
            import cover_art
        except ImportError:  # pragma: no cover
            from core import cover_art

        # ② 记忆（先做：它不依赖文件，任何情况下都该留下）
        remembered = False
        try:
            remembered = cover_art.remember_cover(bytes(data), platform=platform,
                                                  song_id=sid, path=path, title=title)
        except Exception as e:  # noqa: BLE001
            write_log(f"[封面搜索] 写入封面记忆失败：{str(e)[:100]}")

        # ① 嵌进文件（有本地文件才谈得上）。
        # §2026-09-23（用户实测）：在线曲的 `path` 只是 `lx_audio_cache` 的**临时**缓存文件，
        # 会被"启动 N 次"清理淘汰；用户真正在意的是下载到 `C:\Music` 的那份。所以
        # **下载目录里的同名文件也是目标** —— 两份都在就都写。
        targets = []
        if path:
            targets.append(path)
        if platform:
            dl = self._downloaded_file_for(title, artist)
            if dl and all(os.path.normcase(dl) != os.path.normcase(t) for t in targets):
                targets.append(dl)
        embedded = False
        embed_note = ""
        if targets:
            try:
                import pic_embed
            except ImportError:  # pragma: no cover
                from core import pic_embed
            if not pic_embed.available():
                embed_note = "缺少 mutagen 组件，只记住了封面、没写进文件。"
            else:
                wrote, failed = [], []
                for t in targets:
                    try:
                        ok, why = pic_embed.embed_cover_bytes_ex(t, bytes(data))
                    except Exception as e:  # noqa: BLE001
                        ok, why = False, f"出错：{str(e)[:60]}"
                    if ok:
                        wrote.append(t)
                    else:
                        failed.append(f"{os.path.basename(t)}（{why}）")
                embedded = bool(wrote)
                if wrote:
                    embed_note = "已写进文件：" + "、".join(os.path.basename(x) for x in wrote)
                    if failed:
                        embed_note += "；另有写不进的文件：" + "；".join(failed)
                else:
                    embed_note = "写不进文件（已记住封面）：" + "；".join(failed)
        else:
            embed_note = ("这首歌还没有本地文件（在线直链尚未缓存完，且下载目录里也没有它），"
                          "已记住封面 —— 下次点这首歌会直接显示。")

        if not remembered and not embedded:
            return False, "封面没能保存（记忆与文件写入都失败了）。"

        # 写完必须**强制重读**：`_refresh_cover` 有"曲目键没变就不重来"的防抖，
        # 而这里文件/记忆的内容变了、键却没变 —— 不清掉它就会一直显示旧封面。
        # §8.220：指定文件那条只在它**正被播放**时才刷新（给列表里别的歌换封面时，
        # 刷新当前曲目的封面没有意义，还会白读一次文件）。
        if ctx is None or self._is_playing_path(path):
            self._cover_key = None
            try:
                self._refresh_cover(*self._cover_track_key())
            except Exception as e:  # noqa: BLE001
                write_log(f"[封面搜索] 应用成功但刷新显示失败：{str(e)[:100]}")
        write_log(f"[封面搜索] 封面已应用：{os.path.basename(path) if path else title}"
                  f"（{len(data)} 字节，来自 {item.get('platform') if item else '?'}；"
                  f"记忆={'是' if remembered else '否'} 文件={'是' if embedded else '否'}）")
        return True, embed_note

    # ------------------------------------------------ 可视化（projectM）已移除（§2026-09-23）
    # 这里原来有 4 个方法：`apply_visualizer()`（按配置开/关那个窗口，并把
    # `self.meter` 接上去）、`_sync_visualizer_topmost()`（跟随主窗置顶）、
    # `_on_visualizer_preset()`（记住选中的预设）、`_forget_visualizer()`（窗口被关掉
    # → 清引用并把「启用」改成关，退出时例外）。
    # 用户 §2026-09-23：「可视化功能……对我来说现在是个鸡肋，找了几百个就没有能用的」
    # → 连同 `ui/ui_visualizer.py`、`core/projectm.py`、`libs/projectm/` 一起删除，
    # 全文备份在 `backup/可视化/`（恢复步骤见那里的说明文档第 6 步）。
    # 相关调用点（`open_settings` / `show()` / `_apply_topmost` / `_set_dark`）也已清干净。
    # ================================================== §8.169 均衡器
    def _eq_supported(self) -> bool:
        """当前后端有没有 EQ 能力（Qt 后端没有 → UI 置灰）。**任何异常都当"没有"**。"""
        try:
            return bool(self.engine.eq_supported())
        except Exception:  # noqa: BLE001
            return False

    def _apply_eq(self, enabled, gains, balance=None) -> bool:
        """把 EQ（+ 声道平衡 + 淡入）**一次**下发给引擎；返回是否真挂了滤镜。

        §8.202：平衡必须与 EQ 走**同一次**下发 —— `af` 是单个属性，分两次写会互相覆盖。
        `balance is None` ⇒ 引擎按 `config.eq_balance()` 取（启动恢复走这条）。
        **失败只记日志，绝不抛**。
        """
        try:
            return bool(self.engine.apply_eq(gains, enabled, balance))
        except Exception as e:  # noqa: BLE001
            write_log(f"[均衡器] 下发失败（不影响播放）：{str(e)[:100]}")
            return False

    def _on_eq_changed(self, gains, enabled, preset, balance=None):
        """面板改了（拖推子/换预设/开关/拖平衡）→ 立刻下发引擎 + 同步主窗按钮外观。"""
        self._apply_eq(enabled, gains, balance)
        self._sync_visible_eq_buttons(enabled, self._eq_supported())

    def _sync_visible_eq_buttons(self, enabled, available):
        """2026-11-13（用户）：EQ 启用后**看得见的**那几个「EQ」按钮也要变亮。

        1.x 只有旧播放器信息区那个按钮，2.0 主壳的播放条与播放模式各有一个独立的
        「EQ」；不一起刷的话，用户点了 EQ 面板里的开关，主界面上完全看不出来。
        """
        try:
            self.player_win.info.refresh_eq_button(enabled, available)
        except Exception:  # noqa: BLE001
            pass
        sh = getattr(self, "shell", None)
        for holder in (sh, getattr(sh, "_now_page", None)):
            fn = getattr(holder, "set_eq_state", None)
            if not callable(fn):
                continue
            try:
                fn(enabled, available)
            except Exception:  # noqa: BLE001
                pass

    def _on_eq_panel_requested(self):
        """点了主窗那个「EQ」按钮：收起 / 弹出（并把它抬到最前）。"""
        try:
            p = self.eq_panel
        except AttributeError:
            return
        if p.isVisible():
            p.hide()
        else:
            # §8.184：每次浮现都按配置重铺一次 —— 配置可能被别处改过（如设置页「恢复默认」），
            # 面板是常驻的，不重铺就会拿旧界面去覆盖新配置。
            try:
                p.reload_from_config()
            except Exception:  # noqa: BLE001
                pass
            p.show()
            p.raise_()
            p.activateWindow()

    def toggle_dark(self):
        """标题栏「白天/黑夜」按钮：翻转当前主题并广播给三个窗口。"""
        self._set_dark(not bool(getattr(self, "_dark", False)))

    # ---------------------------------------------------------------- 总在最前
    def _apply_topmost(self, on):
        """置顶（壳模式 = 唯一的那个宿主窗口；多窗模式 = 三个窗口一起切）

        §8.209（用户）：主界面**已无**「置顶」按钮。这里只剩"恢复默认"那条路会用
        （见 `_reset_settings`），以及探针里直接调用它验证置顶能力本身还在。

        壳模式里抽屉跟主窗口是**同一个 HWND**，所以"整组置顶"是天然成立的。
        """
        self._topmost = bool(on)
        try:
            self.shell.set_topmost(self._topmost)
        except Exception:  # noqa: BLE001
            pass
        try:
            cfg = config.av_load_config()
            cfg["always_on_top"] = self._topmost
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 桌面歌词（「词」开关）
    def set_desktop_lyric(self, on):
        """曲名右侧那个「词」开关：开/关桌面歌词窗 + 记配置。

        §2026-09-24（用户第 2 轮）：窗口本体在 `ui/ui_desktop_lyric.py`。这里（组合根）
        负责三件事：懒建窗口、把"歌单/位置/播放态"接过去、把窗口冒上来的
        "关了窗/点了锁/改了字号/挪了位置"落盘。窗口自己**不读配置、不碰引擎**。
        """
        on = bool(on)
        self.player_win.set_desktop_lyric_on(on)
        try:
            cfg = config.av_load_config()
            cfg["desktop_lyric"] = on
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass
        if on:
            self._dl_show()
        else:
            self._dl_hide()
        write_log(f"[桌面歌词] 开关 = {'开' if on else '关'}")

    def set_desktop_lyric_lock(self, on):
        """锁定 / 解锁（右键「词」或窗口工具条上的「锁」）。"""
        on = bool(on)
        self.player_win.set_desktop_lyric_locked(on)
        try:
            cfg = config.av_load_config()
            cfg["desktop_lyric_lock"] = on
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass
        w = getattr(self, "_dl", None)
        if w is not None:
            try:
                w.set_locked(on)
            except Exception:  # noqa: BLE001
                pass
        write_log(f"[桌面歌词] 锁定 = {'开' if on else '关'}")

    def _on_desktop_lyric_action(self, action):
        """§8.149（用户第 3 轮）：主窗**歌词显示区右键菜单**的动作分发。

        菜单在 `InfoPanel.lyric_menu()`（ui/ui_info_panel.py）里构造，一路原样传到这里才落地 ——
        面板/窗口不碰配置、不碰引擎（本项目一贯做法：UI 只发意图，组合根负责真实动作与落盘）。

        对窗口那几项一律走 `DesktopLyricWindow.nudge_*()`：那几个口子内部直接复用**工具条**的
        处理路径（`_on_bar_offset` / `_on_bar_style` / `_on_bar_topmost`），所以"从右键改"和
        "从工具条改"的落盘行为完全一致，不会出现两条路各写各的。

        ⚠ 桌面歌词窗是**懒建**的：这里用 `_dl_window()` 保证窗口对象存在（**不显示**）——
        这样"桌面歌词还没开就先在右键菜单里把字号调小"也生效（值写进配置，下次开窗就是它）。
        代价只是多一个隐藏窗口对象，肉眼无变化。
        """
        a = str(action or "")
        if not a:
            return
        if a == "toggle":
            self.set_desktop_lyric(not self.player_win.desktop_lyric_on())
            return
        if a == "lock":
            self.set_desktop_lyric_lock(not self.player_win.desktop_lyric_locked())
            return
        try:
            w = self._dl_window()
        except Exception as e:  # noqa: BLE001
            write_log(f"[桌面歌词] 右键菜单动作失败（{a}）：{str(e)[:80]}")
            return
        step = int(config.DL_OFFSET_STEP_MS)
        try:
            if a == "topmost":
                w.nudge_topmost(not w.is_topmost())
            elif a == "offset_advance":            # 「歌词提前0.5秒」= 内部 +步长
                w.nudge_offset(+step)
            elif a == "offset_delay":
                w.nudge_offset(-step)
            elif a == "font_down":
                w.nudge_style("font", -1)
            elif a == "font_up":
                w.nudge_style("font", +1)
            elif a == "bright_down":
                w.nudge_style("opacity", -1)
            elif a == "bright_up":
                w.nudge_style("opacity", +1)
        except Exception as e:  # noqa: BLE001
            write_log(f"[桌面歌词] 右键菜单动作失败（{a}）：{str(e)[:80]}")

    def _dl_window(self):
        """懒建桌面歌词窗（第一次打开开关时才建；关掉只是 hide，下次复用）。"""
        w = getattr(self, "_dl", None)
        if w is not None:
            return w
        try:
            from ui.ui_desktop_lyric import DesktopLyricWindow
        except ImportError:  # pragma: no cover
            from ui_desktop_lyric import DesktopLyricWindow
        try:
            cfg = config.av_load_config()
        except Exception:  # noqa: BLE001
            cfg = {}
        style = config.desktop_lyric_style(cfg)
        w = DesktopLyricWindow(style=style, locked=config.desktop_lyric_lock(cfg))
        w.restore_geometry(style)
        # §8.149：把"置顶"的真实状态同步给主窗（歌词区右键菜单要按它决定显示"置顶/取消置顶"）
        try:
            self.player_win.set_desktop_lyric_topmost(w.is_topmost())
        except Exception:  # noqa: BLE001
            pass
        # §8.145（用户："提前/延迟0.5s 不需要也不能持久化"）：偏移**不落盘**，顺手把旧版留在
        # 配置里的 `dl_offset_ms` 清掉 —— 不清的话它虽然已读不到（`desktop_lyric_style()` 里
        # 没有这个键），但会让人以为"还在生效"。只在**真的存在**时写一次盘，不做无谓 IO。
        if cfg.pop("dl_offset_ms", None) is not None:
            try:
                config.av_save_config(cfg)
                write_log("[桌面歌词] 已清掉旧版残留的歌词偏移配置（偏移不再落盘）")
            except Exception:  # noqa: BLE001
                pass
        # 版面版本对不上 → 旧的位置尺寸不能用（新默认字号会配上按旧字号拖出来的怪尺寸），
        # 清掉并把新版本写回。同 §8.120.3 的 `SHELL_LAYOUT_VERSION` 做法。
        if not config.desktop_lyric_geometry_valid(cfg):
            try:
                for _k in ("dl_x", "dl_y", "dl_w", "dl_h"):
                    cfg.pop(_k, None)
                cfg["dl_layout_version"] = config.DL_LAYOUT_VERSION
                config.av_save_config(cfg)
                write_log("[桌面歌词] 版面版本已更新，位置尺寸重置为默认")
            except Exception:  # noqa: BLE001
                pass
        # ---- 数据来源：歌词 = 播放器窗（同一份，不重复取词）；位置/播放态 = 引擎 ----
        self.player_win.lyric_changed.connect(w.set_lyric)
        # §8.141：逐字时间戳单独一路（与歌词同批发出）→ 桌面歌词做真·逐字填充
        self.player_win.lyric_chars_changed.connect(w.set_char_times)
        try:
            self.engine.position_changed.connect(w.set_position)
            self.engine.state_changed.connect(lambda playing: w.set_playing(playing))
        except Exception as e:  # noqa: BLE001
            write_log(f"[桌面歌词] 接播放事件失败（歌词不会走字）：{str(e)[:80]}")
        # ---- 窗口冒上来的事，全部由这里落盘/转发 ----
        w.lock_toggled.connect(self.set_desktop_lyric_lock)
        w.closed.connect(lambda: self.set_desktop_lyric(False))
        w.style_changed.connect(self._dl_on_style)
        w.topmost_toggled.connect(self._dl_on_topmost)
        w.geometry_changed.connect(self._dl_on_geometry)
        # §8.144（用户）：拖拽时那条指示线旁的小播放按钮 → 跳到"指示线指着的那一句"开头
        w.seek_requested.connect(self._dl_seek)
        # §8.154（用户："提前和延迟歌词时间对主窗口歌词不生效"）：偏移只有桌面歌词窗那一份，
        # 主窗歌词跟着它走 —— 工具条上的「提前/延迟0.5秒」和歌词区右键菜单里的那两项都会到这儿。
        # ⚠ 只镜像、**不落盘**（§8.145：偏移是本次会话的临时校准）。
        w.offset_changed.connect(self._on_lyric_offset)
        self._dl = w
        return w

    def _on_lyric_offset(self, ms):
        """§8.154：把桌面歌词的偏移镜像到主窗歌词（两边同一套语义：正 = 提前）。"""
        try:
            self.player_win.set_lyric_offset(int(ms or 0))
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词偏移] 同步到主窗失败：{str(e)[:80]}")

    def _dl_show(self):
        w = self._dl_window()
        try:
            w.apply_style(config.desktop_lyric_style())
            w.set_lyric(self.player_win.info.lyric_lines())
            w.set_char_times(self.player_win.info.lyric_chars())   # §8.141 逐字时间戳
            w.set_position(self.engine.position())
            w.set_playing(bool(self.engine.is_playing()))
            w.set_locked(config.desktop_lyric_lock())
            # §8.154：开窗时把偏移同步给主窗歌词（窗口是复用的，偏移是会话级、不落盘）
            self._on_lyric_offset(w.canvas.offset_ms)
        except Exception as e:  # noqa: BLE001
            write_log(f"[桌面歌词] 开窗时初始化失败（仍显示窗口）：{str(e)[:80]}")
        w.show()
        w.raise_()

    def _dl_hide(self):
        # AUD-087：隐藏/关闭桌面歌词前把待写偏好落盘（合并定时器可能还没到点）
        self._flush_dl_prefs()
        w = getattr(self, "_dl", None)
        if w is not None:
            try:
                w.close_lyric()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 任务栏歌词
    def set_taskbar_lyric_mode(self, mode):
        """2026-11-22（用户）：任务栏歌词三态：minimized / always / off。"""
        mode = str(mode or "")
        if mode not in config.TASKBAR_LYRIC_MODES:
            mode = config.TASKBAR_LYRIC_MODE_DEFAULT
        self._tb_mode = mode
        try:
            self.player_win.set_taskbar_lyric_mode(mode)
        except Exception:  # noqa: BLE001
            pass
        try:
            cfg = config.av_load_config()
            cfg["taskbar_lyric_mode"] = mode
            cfg.pop("taskbar_lyric", None)          # 迁移后清掉旧布尔键
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass
        self._tb_apply_mode()
        write_log(f"[任务栏歌词] 模式 = {mode}")

    def _tb_is_minimized(self):
        """2026-12-01（用户）：最小化到托盘（hide）也要算"最小化"。"""
        try:
            return bool(self.shell.is_minimized_or_in_tray())
        except Exception:  # noqa: BLE001
            return False

    def _tb_gate(self):
        """三态判定：始终开 / 仅主窗最小化时显示 / 关闭。"""
        mode = str(getattr(self, "_tb_mode",
                           config.TASKBAR_LYRIC_MODE_DEFAULT))
        if mode == "always":
            return True
        if mode == "minimized":
            return self._tb_is_minimized()
        return False

    def _tb_apply_mode(self):
        mode = str(getattr(self, "_tb_mode",
                           config.TASKBAR_LYRIC_MODE_DEFAULT))
        if mode == "off":
            for w in (getattr(self, "_tb_lyric", None),
                      getattr(self, "_tb_ctrl", None)):
                if w is not None:
                    try:
                        w.set_enabled(False)
                    except Exception:  # noqa: BLE001
                        pass
            return
        # 非关闭：窗口保持启用，由 `_tb_gate` 每 500ms 判定"最小化时/始终"显隐
        self._tb_show()

    def _tb_lyric_window(self):
        """懒建任务栏歌词窗（与桌面歌词共用歌词/播放事件）。"""
        w = getattr(self, "_tb_lyric", None)
        if w is not None:
            return w
        try:
            from ui.ui_taskbar_lyric import TaskbarLyricWindow, TaskbarControlsWindow
        except ImportError:  # pragma: no cover
            from ui_taskbar_lyric import TaskbarLyricWindow, TaskbarControlsWindow
        w = TaskbarLyricWindow(dark=bool(self._dark))
        c = TaskbarControlsWindow(dark=bool(self._dark))
        try:
            w.set_gate(self._tb_gate)
            c.set_gate(self._tb_gate)
            # 2026-11-23（用户）：双击任务栏歌词 → 恢复/前置主界面
            w.restore_requested.connect(self._tb_restore)
            self.player_win.lyric_changed.connect(w.set_lyric)
            self.player_win.lyric_chars_changed.connect(w.set_char_times)
            self.engine.position_changed.connect(w.set_position)
            self.engine.state_changed.connect(
                lambda playing: w.set_playing(playing))
            # 2026-11-21（用户）：任务栏播放控件（歌词右侧、托盘左侧）
            c.prev_requested.connect(lambda: self._tb_transport("prev"))
            c.play_pause_requested.connect(
                lambda: self._tb_transport("play_pause"))
            c.next_requested.connect(lambda: self._tb_transport("next"))
            self.engine.state_changed.connect(
                lambda playing: c.set_playing(bool(playing)))
        except Exception as e:  # noqa: BLE001
            write_log(f"[任务栏歌词] 接歌词/播放事件失败：{str(e)[:80]}")
        self._tb_lyric = w
        self._tb_ctrl = c
        return w

    def _tb_transport(self, action):
        """任务栏播放控件 → 主窗播放路由（与播放条同一套动作）。"""
        try:
            self.player_win._transport(str(action))
        except Exception as e:  # noqa: BLE001
            write_log(f"[任务栏歌词] 播放控件动作失败（{action}）：{str(e)[:60]}")

    def _tb_show(self):
        w = self._tb_lyric_window()
        try:
            w.set_lyric(self.player_win.info.lyric_lines())
            w.set_char_times(self.player_win.info.lyric_chars())
            w.set_position(self.engine.position())
            w.set_playing(bool(self.engine.is_playing()))
            w.set_theme(bool(self._dark))
            w.set_enabled(True)
            ctrl = getattr(self, "_tb_ctrl", None)
            if ctrl is not None:
                ctrl.set_theme(bool(self._dark))
                ctrl.set_playing(bool(self.engine.is_playing()))
                ctrl.set_enabled(True)
        except Exception as e:  # noqa: BLE001
            write_log(f"[任务栏歌词] 显示失败（不影响其它功能）：{str(e)[:80]}")

    def _tb_restore(self):
        """2026-11-23（用户）：双击任务栏歌词 → 恢复/前置主界面。"""
        try:
            sh = getattr(self, "shell", None)
            if sh is None:
                return
            restore = getattr(sh, "_restore_from_tray", None)
            if callable(restore):
                # 顺带隐藏托盘图标、清掉托盘态（否则恢复后托盘图标残留，
                # 且 minimized 模式下任务栏歌词不会按预期收起）
                restore()
            else:
                if sh.isMinimized():
                    sh.showNormal()
                sh.show()
                sh.raise_()
                sh.activateWindow()
            # Windows 的前台锁有时会忽略 activateWindow；点击是用户输入，
            # 这里再补一次 SetForegroundWindow（句柄必须按 64 位传）。
            try:
                import ctypes
                _u = ctypes.windll.user32
                _hwnd = ctypes.c_void_p(int(sh.winId()))
                _u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
                _u.SetForegroundWindow.restype = ctypes.c_bool
                _u.SetForegroundWindow(_hwnd)
                # 2026-11-23（用户）：恢复时**置顶一次** —— 先抬到 HWND_TOPMOST，
                # 再用 HWND_NOTOPMOST 放回普通层并停在最前；只借它把窗口顶到所有
                # 窗口之上，不改用户自己的"总在最前"设置（已置顶的就不放回去）。
                _u.SetWindowPos.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                _u.SetWindowPos.restype = ctypes.c_bool
                _swp = 0x0001 | 0x0002 | 0x0010     # NOSIZE | NOMOVE | NOACTIVATE
                _u.SetWindowPos(_hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, _swp)
                if not bool(getattr(self, "_topmost", False)):
                    _u.SetWindowPos(_hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, _swp)
            except Exception:  # noqa: BLE001
                pass
            # 恢复后立刻按三态重新判定：minimized 模式会马上把任务栏歌词收掉。
            self._tb_apply_mode()
            write_log("[任务栏歌词] 双击恢复主界面")
        except Exception as e:  # noqa: BLE001
            write_log(f"[任务栏歌词] 恢复主界面失败：{str(e)[:80]}")

    def _queue_dl_pref(self, patch):
        """AUD-087：合并桌面歌词的 `dl_*` 偏好，停手 500ms 后统一落盘一次。"""
        if not patch:
            return
        try:
            self._dl_pending.update(patch)
            self._dl_save_timer.start()
        except Exception:  # noqa: BLE001
            pass

    def _flush_dl_prefs(self):
        """把待写的桌面歌词偏好一次性合并进配置（AUD-087）。"""
        patch, self._dl_pending = getattr(self, "_dl_pending", {}), {}
        if not patch:
            return
        try:
            cfg = config.av_load_config()
            cfg.update(patch)
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def _dl_on_style(self, patch):
        """窗口工具条改了字号/透明度 → 合并落盘（其它样式键在设置页里改）。

        §8.158（用户："有时窗口变不过来，还需要取消'自动尺寸'再勾选才能恢复"）：**光落盘不够**。
        工具条 A+/A- 是**窗口自己**直接改画布字号的（所以字号看着立刻变了），而"自动尺寸"挂在
        `apply_style()` 上 —— 这条路径从前没调它，于是窗口尺寸**不动**；用户得去设置页勾一下
        （那条路径会 `_dl_apply_style_from_config()`）才恢复。这里补上调一次，两条路径就一致了。
        """
        values = {}
        try:
            for k, v in (patch or {}).items():
                values["dl_" + k] = int(v)
        except Exception:  # noqa: BLE001
            values = {}
        # AUD-087：落盘合并延迟；但"自动尺寸"要用新值，先以 overrides 传给应用端。
        self._queue_dl_pref(values)
        self._dl_apply_style_from_config(overrides=values)   # §8.158：让"自动尺寸"等跟上

    def _dl_on_geometry(self, geo):
        """窗口挪了/缩了 → 落盘（窗口侧已防抖 500ms，松手才发一次）。"""
        # 窗口侧已经是"停手 500ms 才发一次"，这一层直接落盘即可（每次拖动最多一次）。
        try:
            cfg = config.av_load_config()
            cfg.update({k: int(v) for k, v in (geo or {}).items()})
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def _dl_on_topmost(self, on):
        """工具条「置顶」按钮 / 主窗右键菜单「置顶」→ 落盘 + 同步主窗菜单文案。"""
        on = bool(on)
        try:
            cfg = config.av_load_config()
            cfg["dl_topmost"] = on
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass
        try:                                                # §8.149：菜单文案跟着变
            self.player_win.set_desktop_lyric_topmost(on)
        except Exception:  # noqa: BLE001
            pass

    def _dl_seek(self, ms):
        """§8.144（用户）：桌面歌词里"拖到某句 → 点指示线旁那个小播放键" → 跳到那句开头。

        毫秒已经由画布**反解过 offset**（`该句起点 − offset`），这里只管跳 —— 跳完引擎会发
        `position_changed`，主窗进度/歌词、桌面歌词的"当前句"都会自己跟上。
        """
        try:
            self.engine.seek(max(0, int(ms)))
        except Exception as e:  # noqa: BLE001
            write_log(f"[桌面歌词] 跳转失败：{str(e)[:80]}")

    def _dl_apply_style_from_config(self, overrides=None):
        """把最新样式/锁定套到窗口上。

        ⚠ **不要每次都按配置摆位**：设置页拖一下滑块就重摆一次的话，用户刚把窗口拖到别处
        会被拽回去（而且尺寸防抖还没落盘时会弹回旧尺寸）。所以只在"配置里没有位置"
        （= 刚点了「重置位置与大小」）时才重摆。

        `overrides`（AUD-087）：工具条刚改的值还没落盘，用它覆盖配置里的旧值，
        保证"自动尺寸"等挂在 `apply_style()` 上的逻辑立刻按新字号生效。
        """
        w = getattr(self, "_dl", None)
        if w is None:
            return
        try:
            cfg = config.av_load_config()
            style = config.desktop_lyric_style(cfg)
            if overrides:
                for k, v in overrides.items():
                    style[k[3:] if k.startswith("dl_") else k] = v
            locked = config.desktop_lyric_lock(cfg)
            w.apply_style(style)
            w.set_locked(locked)
            self.player_win.set_desktop_lyric_locked(locked)
            if w.isVisible() and cfg.get("dl_x") is None:
                w.restore_geometry(style)
        except Exception:  # noqa: BLE001
            pass

    def _dl_settings_changed(self, action=None):
        """设置页「桌面歌词」页改了东西 → 立刻生效（含总开关，所以这里要同步"开/关窗"）。

        `action`（§8.147）：设置页那几个控件有"动作"语义，光靠 `apply_style()` 表达不了 ——
          · `None`              普通改动，套样式就行；
          · `"reset_size"`      点了「重置字体」（§8.149 前的「重置大小」）→ 还要把窗口真的缩回
                                默认尺寸（`apply_style` 从来不碰几何，位置/尺寸是另一条路）；
          · `"vertical"`        （§8.149）竖排开关翻转 → 设置页已把 `dl_w`/`dl_h`**长宽对调**，
                                这里按新尺寸把**开着**的那扇窗也换成新形状（中心不动）。
        「重置位置」不需要 action：它把 `dl_x`/`dl_y` 清掉，`_dl_apply_style_from_config()`
        里那句 `cfg.get("dl_x") is None → restore_geometry()` 就会按九宫格重摆。
        """
        try:
            cfg = config.av_load_config()
        except Exception:  # noqa: BLE001
            return
        try:
            want = bool(cfg.get("desktop_lyric", config.DESKTOP_LYRIC_DEFAULT))
            if want != self.player_win.desktop_lyric_on():
                self.set_desktop_lyric(want)
        except Exception:  # noqa: BLE001
            pass
        self._dl_apply_style_from_config()
        if action == "reset_size":
            w = getattr(self, "_dl", None)
            if w is not None:
                try:
                    w.reset_size()
                except Exception as e:  # noqa: BLE001
                    write_log(f"[桌面歌词] 重置字体失败：{str(e)[:80]}")
        elif action == "vertical":
            # §8.149（用户第 4 条后段）："竖排勾选时，窗口尺寸需长宽对调"。
            # 设置页已经按**新**的竖排态把 `dl_w`/`dl_h` 对调并落盘，这里只要把那扇**已经开着**
            # 的窗按新尺寸摆过去（`set_size` 围绕中心缩，位置不跳）。窗口没开就什么都不用做 ——
            # 下次 `restore_geometry()` 会直接读到对调后的尺寸。
            w = getattr(self, "_dl", None)
            if w is not None:
                try:
                    st2 = config.desktop_lyric_style()
                    w.set_size(st2.get("w") or w.width(), st2.get("h") or w.height())
                except Exception as e:  # noqa: BLE001
                    write_log(f"[桌面歌词] 竖排长宽对调失败：{str(e)[:80]}")

    def _apply_theme_accent(self):
        """2.0 M5：设置页改了主题预设/自定义强调色/封面取色 → 重读配置并广播。

        主题令牌在 `core.theme` 里是一份**进程内状态**（不是每次取色都读盘），
        所以这里先写运行时，再走 `_set_dark()` 让所有窗口按新强调色重建 QSS。
        """
        try:
            from core import theme as _theme
            _theme.set_runtime_theme(config.theme_preset(), config.theme_accent())
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 运行时强调色更新失败（沿用旧值）：{str(e)[:80]}")
        try:
            self._set_dark(self._dark)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 强调色广播失败（界面保持原样）：{str(e)[:80]}")
        # 封面取色开关：只影响主壳播放条，单独刷一次（不重建整窗 QSS）
        try:
            if hasattr(self.shell, "_apply_cover_tint"):
                self.shell._apply_cover_tint()
        except Exception:  # noqa: BLE001
            pass
        # 2026-11-22（用户）：强调色改了，任务栏歌词/控件要**立即**换色
        try:
            for _w in (getattr(self, "_tb_lyric", None),
                       getattr(self, "_tb_ctrl", None)):
                if _w is not None:
                    _w.set_theme(self._dark)
        except Exception:  # noqa: BLE001
            pass

    def _apply_background_settings(self):
        """2026-11-10（用户）：设置页改了背景图片/背景色 → 重读配置并广播。

        `_set_dark()` 会重建各面板 QSS（铺图时半透明、关闭时实底），
        主壳 `_apply_theme()` 里顺手把新的开关状态交给背景管理器。
        """
        try:
            from core import theme as _theme
            _theme.set_runtime_wallpaper(
                bool(config.bg_image_enabled()),
                config.bg_color_custom(False), config.bg_color_custom(True))
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 背景设置更新失败（沿用旧值）：{str(e)[:80]}")
        try:
            self._set_dark(self._dark)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 背景设置广播失败（界面保持原样）：{str(e)[:80]}")

    # ------------------------------------------------ 封面取色（§8.265 用户第 5 条）
    def _sync_cover_tint(self):
        """按当前封面 + 开关，把染色基准写进 `core.theme` 的 `tint` 令牌。

        只写令牌、不重建界面 —— 调用方（`_set_dark` / `_apply_cover_theme`）
        负责后续的 QSS 广播。没封面或没勾选时写空串，恢复"按强调色染色"。
        """
        try:
            from core import theme as _theme
            hexv = ""
            img = getattr(self, "_last_cover_img", None)
            if config.cover_tint() and img is not None and not img.isNull():
                hexv = _theme.cover_color(img, bool(self._dark)).name()
            self._cover_tint_hex = hexv
            _theme.set_runtime_theme(tint=hexv)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 封面取色令牌写入失败（沿用原配色）：{str(e)[:80]}")

    def _apply_cover_theme(self, image=None, force=False):
        """封面变了 → 重算染色基准；真正变化时才重建整窗 QSS（避免每首歌闪一下）。

        `image=None` = 当前没有封面：清掉 tint，恢复用户强调色。
        """
        try:
            img = image if (image is not None and not image.isNull()) else None
            self._last_cover_img = img
            from core import theme as _theme
            hexv = ""
            if config.cover_tint() and img is not None:
                hexv = _theme.cover_color(img, bool(self._dark)).name()
            old_hex = getattr(self, "_cover_tint_hex", "")
            if not force and hexv == old_hex:
                return
            self._cover_tint_hex = hexv
            _theme.set_runtime_theme(tint=hexv)
            # §8.277：优先保证播放/曲名/封面/主壳，重面板延后；颜色用旧色淡出过渡
            self._quick_theme_refresh(old_tint=old_hex)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 封面取色应用失败（沿用原配色）：{str(e)[:80]}")

    def _quick_theme_refresh(self, old_tint=""):
        """只刷主题相关的部分（切歌换封面色用，§8.267/§8.268/§8.277）。

        与 `_set_dark()` 的区别：不重设应用级 QSS（它与 tint 无关，且已按明暗
        缓存）、不给 `host` 发 `theme_changed`（那会让在线音乐在同一轮里被刷两遍）、
        不落盘配置 —— 明暗本来就没变。
        §8.277/§8.279：主壳与**当前可见面板**在同一轮事件里一起刷（避免侧栏已变色、
        列表还是旧色的割裂）；隐藏面板记脏等切页时补；旧染色值用 500ms 淡出过渡。
        """
        self._apply_app_qss(self._dark)
        try:
            self.shell.set_dark_mode(self._dark, panels=False)
            # §8.279（用户）：可见列表不能落后于侧栏/播放条 —— 取消 900ms
            # 延后，在**同一轮事件**里把当前可见面板也刷完；隐藏面板仍记脏，
            # 等切页/切 Compact 时补。这样主壳+列表在下一帧一起出图，
            # 不会出现"侧栏已经变色、列表还是旧色"的割裂。
            self.shell._panels_timer.stop()
            self.shell.apply_panels_theme(visible_only=True)
            self.shell.fade_tint(old_tint, 500)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 主壳换色失败：{str(e)[:80]}")
        try:
            self.host.dark_mode = self._dark      # 只同步状态，不发信号
        except Exception:  # noqa: BLE001
            pass
        # 2026-11-26（用户）：任务栏歌词文字颜色改为按任务栏实际深浅采样；
        # 应用主题只同步强调色与控件图标（不再决定白字/黑字）。
        try:
            w = getattr(self, "_tb_lyric", None)
            if w is not None:
                w.set_theme(self._dark)
            ctrl = getattr(self, "_tb_ctrl", None)
            if ctrl is not None:
                ctrl.set_theme(self._dark)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_theme_after_show(self):
        """首帧后兜一次主壳 + 当前可见页的主题（见 `show()` 里的说明）。

        只刷主壳与当前页：隐藏面板仍走 `_panels_dirty`，切页时再补，
        避免启动时把在线音乐那 836 个控件也重抛光一遍。
        """
        try:
            self.shell.set_dark_mode(self._dark, panels=False)
            self.shell._panels_timer.stop()
            self.shell.apply_panels_theme(visible_only=True)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 首帧主题兜底失败：{str(e)[:80]}")

    def _set_dark(self, dark):
        """主题广播给所有窗口（不各自读配置，避免不一致）

        注意**必须连宿主一起刷**：面板自己是深色的，但主窗口/抽屉的容器底色与边框是
        宿主画的 —— 漏掉宿主就会在深色面板外圈留一圈**浅色边框**（用户反馈的"黑夜模式
        有一圈白边"就是这个）。
        """
        dark = bool(dark)
        self._dark = dark          # 记住当前状态，供 toggle_dark 取反
        self._sync_cover_tint()    # §8.265：封面取色令牌要先于各窗口重建 QSS
        self._apply_app_qss(dark)
        self.host.set_dark_mode(dark)
        # §2026-09-21 代码审查修复：`shell.set_dark_mode()` 内部已经把主题
        # **广播给三块面板**（`_panels = [播放器, 列表, 在线音乐]`），不要再对同样
        # 三个窗口循环调一次 ⇒ 否则每切一次主题，三块面板各被刷**两遍**
        # （每次都重建 QSS + `setStyleSheet` 整棵控件树重算，播放器还会重建全部 QIcon）。
        # §2026-09-23：原来这里还要补一个"不在面板之列"的可视化窗，该功能已移除。
        try:
            self.shell.set_dark_mode(dark)
        except Exception:  # noqa: BLE001
            pass
        try:
            # §8.207：音乐剪辑窗是非模态常驻的，切主题时也得跟着变
            # （它不在三块面板之列，不做这一步就只能等下次重开才变色）
            from editor.ui_audio_editor_dialog import AudioEditorDialog
            _med = AudioEditorDialog.instance()
            if _med is not None:
                _med.set_dark_mode(dark)
        except Exception:  # noqa: BLE001
            pass
        try:
            # 2026-11-25：音频处理工作台同理（三个选项卡一起换色）
            from ui.ui_audio_workbench import AudioWorkbenchDialog
            _wb = AudioWorkbenchDialog.instance()
            if _wb is not None:
                _wb.set_dark_mode(dark)
        except Exception:  # noqa: BLE001
            pass
        try:
            # §2026-09-21 代码审查修复：只有真变了才回写。这个配置文件里还存着
            # **全部本地列表**，无谓的"每次启动都全量重写"既浪费又把写坏的窗口放大。
            cfg = config.av_load_config()
            if bool(cfg.get("dark_mode")) != dark:
                cfg["dark_mode"] = dark
                config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass
        # 2026-11-26（用户）：日夜切换后同步任务栏歌词的强调色；
        # 正文颜色由任务栏采样决定，不在这里强制。
        try:
            for _w in (getattr(self, "_tb_lyric", None),
                       getattr(self, "_tb_ctrl", None)):
                if _w is not None:
                    _w.set_theme(dark)
        except Exception:  # noqa: BLE001
            pass

    def _apply_app_qss(self, dark):
        """应用级样式入口：现在只同步 `QToolTip` 调色板。

        §8.268 起不再调用 `qapp.setStyleSheet()`（空串也要 ≈1.9s，是切主题"慢三秒"
        的主因）；各区域/各面板 QSS 已自带按钮与下拉箭头配方。方法名保留，供
        主题切换处与历史探针调用。
        """
        try:
            # §8.268：**不装应用级 QSS**。
            # `qapp.setStyleSheet()` 即使内容完全一样、甚至空串，也会让全进程 1000+
            # 控件重新抛光（实测 ≈2.0s）—— 这就是"切日夜/改主题慢三秒"的主因。
            # 各区域/各面板的 QSS 已经自带按钮与下拉箭头配方，不再需要它；
            # QToolTip 是独立顶层窗，改用调色板上色（见 `_apply_tooltip_palette`）。
            self._apply_tooltip_palette(bool(dark))
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 应用级样式装载失败：{str(e)[:80]}")

    def _apply_tooltip_palette(self, dark):
        """§8.268/§8.276：QToolTip 用调色板上色（只改 ToolTipBase/ToolTipText）。

        应用级 QSS 太贵（见上），而窗口级 QSS 到不了 QToolTip（它是独立顶层窗）。
        用户（§8.276）："无边框、无背景色，文字用强调色" —— 底色调成完全透明，
        文字取当前强调色；具体控件的边框/透明样式由 `_FlatToolTipStyler` 在 Show
        时补上（只抛光那一个小窗，不碰全进程）。
        """
        try:
            from PySide6.QtGui import QColor, QPalette
            from core import theme as _theme
            accent = _theme.runtime_accent(bool(dark))
            key = (bool(dark), accent)
            if getattr(self, "_tip_palette_key", None) == key:
                return
            self._tip_palette_key = key
            self._tip_palette_dark = bool(dark)
            pal = self.qapp.palette()
            # 应用级只给一个主题色兜底；"真透明/无边框"由 `_FlatToolTipStyler`
            # 在实际弹出的那个 tooltip 控件上做（见类注释）。
            pal.setColor(QPalette.ToolTipBase,
                         QColor(42, 42, 46, 235) if dark
                         else QColor(255, 255, 255, 245))
            pal.setColor(QPalette.ToolTipText, QColor(accent))
            self.qapp.setPalette(pal)
        except Exception as e:  # noqa: BLE001
            write_log(f"[主题] 悬浮提示配色失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 显示/退出
    def show(self):
        """先摆好位再显示，避免出现"先各自弹一下再归位"的抖动"""
        self._sync_tabs()
        # 启动时同步一次歌词（恢复的列表里可能有"当前曲"，但那时窗口还没建好、
        # 收不到 current_changed，需要主动拉一次）
        try:
            self.player_win.reload_lyric()
        except Exception:  # noqa: BLE001
            pass
        # §8.268（用户）："打开软件时，当前歌曲封面不能显示" —— 恢复的"当前曲"不会发
        # `track_changed`，所以启动时没人去解析封面。这里在窗口都建好之后主动补一次
        # （`_refresh_cover` 自带判重：真加载成功过就直接返回，不会白读文件）。
        try:
            self._refresh_cover(*self._cover_track_key())
        except Exception as e:  # noqa: BLE001
            write_log(f"[启动] 恢复当前曲封面失败：{str(e)[:80]}")
        # 先把主窗口本体的尺寸与位置定好再显示（一次成型，避免"先弹一下再归位"）
        if not self.shell.restore_state():
            # 没有历史记录（首次运行）→ 用默认尺寸居中
            self.shell.fit_to_body()
            self.shell.apply_default_layout()
        self.shell.show()
        # 2026-11-10（用户）：打开时把主窗提到最上层（激活并置前，不做永久置顶）
        self.shell.raise_()
        self.shell.activateWindow()
        # 2026-11-10（用户："默认配置打开染色不完全"）：首帧后再兜一次主壳
        # 主题。构造期已按配置套过 QSS，但个别环境下首个 show 的重新抛光
        # 可能只上了一半（表现为侧栏/标题栏停在浅色，播歌后被纠正）。
        # 放到事件循环第一拍：QSS 串没变时 `ui_font` 的包装会直接跳过，
        # 所以正常情况下这一步几乎零成本。
        QTimer.singleShot(0, self._refresh_theme_after_show)
        self._sync_toggle_states()
        write_log(f"[启动] 本地列表 {self.book.count()} 个"
                  f"（当前「{self.book.active_name()}」，{len(self.playlist)} 首）")
        # §2026-09-24（用户第 2 轮）：上次退出时开着桌面歌词 → 一并恢复
        # （放在主窗显示**之后**：它是置顶窗，先弹出来会被主窗盖一下，观感不好）
        try:
            if config.desktop_lyric_enabled():
                self.player_win.set_desktop_lyric_on(True)
                self._dl_show()
        except Exception as e:  # noqa: BLE001
            write_log(f"[启动] 恢复桌面歌词窗失败：{str(e)[:80]}")
        # 2026-11-22（用户）：任务栏歌词三态（默认最小化时打开）
        try:
            self._tb_mode = config.taskbar_lyric_mode()
            self.player_win.set_taskbar_lyric_mode(self._tb_mode)
            if self._tb_mode != "off":
                self._tb_apply_mode()
        except Exception as e:  # noqa: BLE001
            write_log(f"[启动] 恢复任务栏歌词失败：{str(e)[:80]}")
        write_log(f"[启动] {config.APP_NAME} 已就绪")
        self._sweep_stale_bridge()
        self._warmup_sources_soon()

    def _sweep_stale_bridge(self):
        """§8.192（用户 2026-10-02）：**启动时先清掉占着桥接端口的残留进程**。

        用户原话："因为我们的软件没有证书，容易被杀毒软件干掉，但是手动设置信任后会残留
        node 进程，导致再次启动时在线音乐无效、不能点歌，能否启动时增加检测，如果遇到残留
        进程杀掉保证程序正常启动？"

        为什么要在启动时单独扫一遍（`ensure_server()` 里本来也有清理）：
        ① 被杀软干掉留下的 node 是**孤儿**，它不归本次进程管（`_proc` 是模块级变量、
           重启后为 None），只能按**端口占用**去找；
        ② 把它放在**启动时**，用户还没点"在线音乐"端口就已经干净了 —— 真要起桥时不必再等
           一轮 kill+等释放（那几百毫秒正好落在"第一次点歌"的手感上）。
        ③ 后台线程里跑：`netstat`/`taskkill` 是控制台程序，最坏几百毫秒，不能卡住启动
           （`CREATE_NO_WINDOW` 已在 `clear_stale` 内部处理，不会闪黑框）。
        """
        try:
            from core import lx_bridge as lxbridge

            def _work():
                try:
                    r = lxbridge.clear_stale()
                    if r.get("pids"):
                        write_log(f"[启动] 桥接端口预清理：杀掉残留 PID="
                                  f"{','.join(r['pids'])}，端口已释放={r['released']}")
                except Exception as e:  # noqa: BLE001
                    write_log(f"[启动] 桥接端口预清理失败（不影响启动）：{str(e)[:80]}")

            threading.Thread(target=_work, name="bridge-sweep", daemon=True).start()
        except Exception as e:  # noqa: BLE001
            write_log(f"[启动] 桥接端口预清理未能启动：{str(e)[:80]}")

    def _warmup_sources_soon(self, attempt=0):
        """§2026-09-23（用户）："初次进入软件时，把各个源在各个平台扫描一次，留个初步的排序。"

        只在**还没有排序记录**时点火一次；桥接把结果落盘到
        `tools/lx-source-bridge/sources/_rank.json`，之后每次启动由桥接自己读回。

        为什么是"**主线程毫秒级点火**"（踩过的坑，写清楚免得后人改回去）：最早写的是
        "起后台线程 → `POST /warmup` 挂着等它跑完（~45s）→ 回来更新界面文字"。开发版一切
        正常，但**打包版（Nuitka）会在响应回来的那一刻整个进程消失** —— 日志停在"开始
        评测"、`_rank.json` 已落盘、没有崩溃记录、也没走正常退出（node 还留着）。
        单独验过、**排除**了：无控制台（`sys.stdout/stderr` 都是 None）、跨线程碰 Qt 控件。
        现在的形态：应用侧只发一次"点火"，服务端**立刻返回、后台跑** —— 不持有长连接、
        不起工作线程、不从任何别的线程碰控件，那条长尾彻底留在桥接进程里。
        结果由**主线程本来就在跑的 `/sources` 轮询**取回来（见 `_on_sources_done`）。

        `/health` **不等音源加载完**（`/sources` 才等），所以这里的探路不会卡界面。
        想关掉：环境变量 `AV_LX_WARMUP=0`。
        """
        if os.environ.get("AV_LX_WARMUP", "1") == "0":
            return
        # 2026-11-11（用户）：首次启动首页封面长时间空白。根因是 116 组音源初评
        # （30 源 × 4 平台）与首页六张榜/封面抢同一条网络。改成**响应式**：
        # 首页首屏三块都落定后 `HomePage.first_screen_ready` 发一次信号，收到再点火。
        self._warmup_signaled = False
        self._warmup_firing = False
        home = None
        try:
            shell = getattr(self, "shell", None)
            home = getattr(shell, "_home", None) if shell is not None else None
        except Exception:  # noqa: BLE001
            home = None
        if home is not None and hasattr(home, "first_screen_ready"):
            try:
                home.first_screen_ready.connect(self._on_home_first_screen_ready)
            except Exception:  # noqa: BLE001
                pass
            # 信号可能已经发过（首页在连接之前就加载完了）→ 补一次
            try:
                if bool(getattr(home, "_first_ready_emitted", False)):
                    self._on_home_first_screen_ready()
            except Exception:  # noqa: BLE001
                pass
        # 兜底：首页未创建 / 信号漏发时，90s 后仍走一次（内部还会判忙）
        QTimer.singleShot(90000, lambda: self._warmup_kick(attempt))

    def _on_home_first_screen_ready(self):
        """首页首屏三块首轮数据都落定 → 再给封面/背景图 12 秒，然后点火初评。"""
        if getattr(self, "_warmup_signaled", False):
            return
        self._warmup_signaled = True
        QTimer.singleShot(12000, lambda: self._warmup_kick(0))

    def _home_first_screen_busy(self):
        """首页首屏（今日推荐 / 歌单推荐 / 排行榜）是否还在取数据。"""
        try:
            shell = getattr(self, "shell", None)
            home = getattr(shell, "_home", None) if shell is not None else None
            if home is None:
                return False
            return any(bool(getattr(home, key, False)) for key in
                       ("_rec_loading", "_pl_loading", "_charts_loading"))
        except Exception:  # noqa: BLE001
            return False

    def _warmup_kick(self, attempt=0):
        """点火本身（在主线程，几十毫秒）：桥接没起来就过 8s 再来，最多 6 次。"""
        try:
            # 首屏还在请求 → 让路；最多让 8 轮（≈64s）
            if self._home_first_screen_busy() and attempt < 8:
                QTimer.singleShot(8000, lambda: self._warmup_kick(attempt + 1))
                return
            if getattr(self, "_warmup_firing", False):
                return
            self._warmup_firing = True
            try:
                import core.lx_bridge as lxbridge
                try:
                    st = lxbridge.bridge_state(timeout=0.4)
                except Exception:                      # noqa: BLE001
                    st = None
                if st is None:
                    if attempt < 6:
                        QTimer.singleShot(8000, lambda: self._warmup_kick(attempt + 1))
                    return
                if (st.get("rank") or {}).get("combos") or st.get("warmupRunning"):
                    return                             # 已有记录 / 正在跑 → 不重复点火
                lxbridge.warmup_sources()              # 服务端立即返回，桥接在后台跑
                write_log("[音源] 首次进入：已在后台开始评测各源在各平台的速度")
            finally:
                self._warmup_firing = False
        except Exception as e:                         # noqa: BLE001
            write_log(f"[音源] 初次评测跳过（不影响使用）：{e}")

    def quit(self):
        if self._closing:
            return
        self._closing = True
        # AUD-087：退出前把桌面歌词待写偏好补一次（500ms 合并可能没到点）
        try:
            self._flush_dl_prefs()
        except Exception:  # noqa: BLE001
            pass
        # §8.230：退出前把影子队列摘掉（引擎换回 live，免得退出时残留一份野队列）
        try:
            self._attach_play_queue()
        except Exception:  # noqa: BLE001
            pass
        # 先把列表状态落盘（防抖定时器可能还没到点）
        try:
            self.book.flush()
        except Exception:  # noqa: BLE001
            pass
        # AUD-018：URL 缓存命中的 ts/hits 是 30 秒节流落盘，退出前补一次
        try:
            from core import lx_url_cache as _uc
            _uc.flush()
        except Exception:  # noqa: BLE001
            pass
        # §8.202：音量同理 —— 500ms 合并落盘可能没到点，退出前再补一次
        try:
            self.player_win._save_volume()
        except Exception:  # noqa: BLE001
            pass
        # §8.203：字体/字号也是延迟合并落盘，退出前补一次（"调完立刻关窗"也不丢）
        try:
            # §8.268：应用有 120ms 节流 —— 先把还没套用的最后一格落地，
            # 否则 `_ui_font_pending` 还是上一格的值，写盘就丢了最新字号。
            if self._ui_font_apply_timer.isActive():
                self._ui_font_apply_timer.stop()
                self._apply_ui_font_now()
            self._save_ui_font_now()
        except Exception:  # noqa: BLE001
            pass
        # §8.278：offscreen 是探针/截图环境（窗口会被最小尺寸/虚拟屏幕夹成
        # 900×770），绝不能把测试几何写回用户真实配置；真实桌面才落盘。
        try:
            if QApplication.platformName().lower() != "offscreen":
                self.shell.save_state()  # 主窗口本体的几何（抽屉伸出状态不持久化）
        except Exception:  # noqa: BLE001
            pass
        # 2.0 M4：下载服务收尾（全部请求取消 + 限时等待，退出后不会留 running 记录）
        try:
            download_service.get_service().shutdown(2.0)
        except Exception:  # noqa: BLE001
            pass
        # 2.0 M5.5：当前列表（影子列表）落盘，下次启动可接着播
        try:
            self.online_win.save_current_queue()
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 退出保存失败：{str(e)[:80]}")
        # AUD-004 复核：上次写盘失败时内存里还有快照，退出前再补一次
        try:
            from core import current_list as _cl
            _cl.flush()
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 退出补写失败：{str(e)[:80]}")
        try:
            self.engine.stop()
        except Exception:  # noqa: BLE001
            pass
        # §8.164：libmpv 后端必须显式销毁（`mpv_terminate_destroy`），否则进程退出时
        # mpv 的音频线程可能还挂在 WASAPI 上。Qt 后端没有 `close()`，所以 getattr 兜一层，
        # 两种后端共用这一行退出代码。
        try:
            _close = getattr(self.engine, "close", None)
            if callable(_close):
                _close()
        except Exception:  # noqa: BLE001
            pass
        # §8.162：把防卡顿那套机器级设置**配对还原**（定时器精度 / 防休眠 / 进程优先级 /
        # EcoQoS），别留在别人的系统上。`engine.stop()` 已走过 `on_idle()`，这里是兜底。
        try:
            win_boost.restore()
        except Exception:  # noqa: BLE001
            pass
        # §2026-09-21（首次打包测试发现）：node 桥接是**我们拉起的子进程**，主程序退出
        # **不会**带走它 —— 它继续占着 `bin\node\node.exe`，于是用户下次覆盖安装/卸载
        # 打包目录时报"拒绝访问/文件被占用"（打包时实测踩到：`PermissionError [WinError 5]
        # node.exe`，得手动 kill 才能删掉旧 dist）。`shutdown()` 早就写好了、注释就写着
        # "主程序退出时调用"，只是没人调它 —— 这里补上调用点。
        # 局限：强杀（任务管理器结束进程）或崩溃时走不到这里，那种情况下 node 仍会残留。
        try:
            from core import lx_bridge as _lb
            _lb.shutdown()
        except Exception:  # noqa: BLE001
            pass
        # 在线音乐窗平时"关=隐藏"，退出时要放行真正关闭
        try:
            self.online_win._allow_close = True
        except Exception:  # noqa: BLE001
            pass
        for w in (self.online_win, self.list_win, self.player_win):
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass
        # 真正的顶层窗口是宿主，必须把宿主关掉才算退出干净
        try:
            self.shell.close()
        except Exception:  # noqa: BLE001
            pass
        # §8.115（2026-09-23 用户）：退出清理 —— 清掉**已过期**的缓存。
        # 收藏列表的缓存**永不失效**（"免疫"就是这么实现的），新鲜的非收藏缓存原样留着
        # 交给下次启动按"保留启动次数/天数"评估；封面记忆（用户手动挑的）不归这里管。
        # 放在最后：此时引擎已停、node 桥接已关，不会再有下载在往缓存目录里写文件。
        # 强杀/崩溃走不到这里，那种情况由下次启动的那次评估兜底。
        if _exit_sweep_enabled():
            try:
                try:
                    import lx_audio_cache as _ac      # 与界面层同一份（双路导入取顶层那份）
                except ImportError:  # pragma: no cover
                    from core import lx_audio_cache as _ac
                st = _ac.sweep_expired()
                if st.get("skipped"):
                    write_log(f"[退出] 过期缓存未清理（{st.get('skipped')}），"
                              f"缓存与收藏原样保留")
                else:
                    write_log(f"[退出] 已清理过期缓存：删音频 {st.get('removed', 0)} 首、"
                              f"孤儿文件 {st.get('strays', 0)} 个、孤儿封面图 "
                              f"{st.get('cover_strays', 0)} 张；保留 {st.get('kept', 0)} 首"
                              f"（含收藏）")
            except Exception as e:  # noqa: BLE001
                write_log(f"[退出] 过期缓存清理失败（不影响退出）：{str(e)[:120]}")
        self.qapp.quit()


def main():
    global _REAL_APP
    _REAL_APP = True          # §8.115：只有走真实入口才启用"退出时清理非收藏缓存"
    _install_crash_guard()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    # AUD-046：单实例锁。桥接端口固定 38121，启动清理又是"按端口占用、谁占都清"，
    # 第二个实例会把第一个实例健康的桥接杀掉、对方再反杀，形成互踢（在线音乐间歇失效）。
    # 这里直接不让第二个实例进主流程；锁随进程退出释放，崩溃残留由 QLockFile 按
    # stale 时间自动回收。
    try:
        from PySide6.QtCore import QLockFile, QStandardPaths
        _lock_dir = (QStandardPaths.writableLocation(QStandardPaths.TempLocation)
                     or os.path.expanduser("~"))
        _inst_lock = QLockFile(os.path.join(_lock_dir, "TingXue_MusicPlayer.lock"))
        _inst_lock.setStaleLockTime(30000)
        if not _inst_lock.tryLock(100):
            write_log("[程序启动] 已有另一个实例在运行，本次启动退出（AUD-046 单实例）")
            return 0
    except Exception as e:  # noqa: BLE001  锁不可用时不阻断启动
        write_log(f"[程序启动] 单实例锁不可用（按允许多开继续）：{str(e)[:100]}")
    app.setApplicationName(config.APP_NAME)
    app.setQuitOnLastWindowClosed(False)      # 三窗各有独立性，退出由 MusicPlayerApp 统一控制
    # §2026-11-12：按钮图标已合并成 assets/icons.rcc（打包时生成），必须赶在建窗口前注册
    if config.load_icon_resources():
        write_log("[外观] 按钮图标已从 icons.rcc 加载（单文件资源）")
    # 用户 2026-11-11 第 1 条：Qt 自绘对话框（本地页「添加本地目录」）显示中文
    _install_qt_translator(app)
    # §8.202：界面字体（必须在建窗口**之前**装好 —— 之后每一次 `setStyleSheet` 都会
    # 被按比例缩放并把原始串存下来；默认 12px 时原样通过，零视觉回归）
    try:
        ui_font.install(app)
        ui_font.apply(app)
    except Exception as e:  # noqa: BLE001
        write_log(f"[外观] 界面字体初始化失败（按默认字体继续）：{str(e)[:100]}")

    write_log("=" * 60)
    write_log(f"[程序启动] {config.APP_NAME} {config.APP_VERSION}")
    # 用户 2026-11-11 第 3 条：系统用听雪打开音乐文件（命令行带路径）→ 入当前列表并播放
    _open_files = _startup_audio_files(sys.argv)
    player = MusicPlayerApp(app)
    player.show()
    if _open_files:
        write_log(f"[系统打开] {len(_open_files)} 个文件：{_open_files[:3]}")
        QTimer.singleShot(0, lambda: player._play_files_now(_open_files))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
