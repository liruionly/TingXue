# -*- coding: utf-8 -*-
r"""MusicPlayer 全局配置与常量。

独立音频播放器项目（从 AVPlayer 抽出）。
只保留音频链路真正需要的东西：路径、主题 QSS、在线音源、下载/歌词、缓存保留策略、
以及三窗口布局常量。视频/大屏/图片相关的配置全部不在这里。

注：本文件顶部的文档字符串写成 **raw 字符串**（前缀 r）—— 里面写了 Windows 路径
（`C:\MusicPlayer` 之类），普通字符串里 `\M` 是非法转义，Python 3.12+ 会打印
`SyntaxWarning: invalid escape sequence '\M'`，启动时看着像报错。
"""
import os
import shutil
import sys
import time
import json

# ====================== 程序根目录 ======================
# 与 AVPlayer 同一套"实测哪个目录同时含 assets 与 bin"的策略：开发环境取项目根，
# 打包后取 dist / _internal（避免把素材与配置写到错误层级）。
def _find_app_root():
    """定位"程序根"（同时含 `assets` 与 `bin` 的那一层）。

    候选顺序**从"exe 所在目录"开始**（§2026-09-21 代码审查修复）：
      · PyInstaller onedir：数据在 `exe目录/_internal`；
      · Nuitka `--standalone`：`--include-data-dir=assets=assets` 会把素材放在
        **exe 旁边**（dist 根）；
      · 开发环境：exe 是 Python 解释器，那两个目录都不在它旁边，于是自然落到
        `__file__` 所在目录（项目根）。

    为什么必须把 exe 目录排在最前：编译型打包器（Nuitka）下 `__file__` 可能仍指向
    **源码目录**，而源码目录里恰好**也有** assets/bin —— 那会让 `app_path` 误判成源码目录，
    资源与日志都读写到错误的位置。先认 exe 目录就从根上避免这种误判。
    """
    _dirs = []
    try:
        _de = os.path.dirname(os.path.abspath(sys.executable))
    except Exception:  # noqa: BLE001
        _de = None
    if _de:
        _dirs.append(_de)                                     # Nuitka / 常规 dist 根
        _dirs.append(os.path.join(_de, "_internal"))           # PyInstaller 6.x
        _dirs.append(os.path.join(_de, "_MEIPASS"))            # PyInstaller onefile
    _dirs.append(os.path.dirname(os.path.abspath(__file__)))   # 开发环境（本文件就在项目根）
    for _d in _dirs:
        if not _d:
            continue
        _d = os.path.normpath(_d)
        if os.path.isdir(os.path.join(_d, "assets")) and os.path.isdir(os.path.join(_d, "bin")):
            return _d
    return os.path.dirname(os.path.abspath(__file__))


app_path = _find_app_root()
ASSETS_DIR = os.path.join(app_path, "assets")
# §8.207 音乐剪辑：ffmpeg/ffplay 所在目录（打包时随 exe 一起带过去）。
BIN_DIR = os.path.join(app_path, "bin")
LOG_FILE_PATH = os.path.join(app_path, "TingXue_Log.txt")
LOG_KEEP_SESSIONS = 3

# ====================== 按钮图标（合并成单文件） ======================
# 用户 2026-11-12："图标能不能合并？是按钮图标。注意需要每次打包时更新图标。"
# 打包脚本每次构建都用 pyside6-rcc 把 `assets/Icons` 下的 PNG 合成一个
# `assets/icons.rcc`（单个文件），并把散图从交付目录里删掉。运行时注册资源后，
# 全项目图标统一走 `:/icons/...`；开发环境没有 rcc 时仍直接读散图，改图/测试不受影响。
_ICON_RES_ACTIVE = False


def load_icon_resources() -> bool:
    """注册打包生成的 `assets/icons.rcc`（须在 QApplication 之后调用）。"""
    global _ICON_RES_ACTIVE
    p = os.path.join(ASSETS_DIR, "icons.rcc")
    if not os.path.isfile(p):
        return False
    try:
        from PySide6.QtCore import QResource
        _ICON_RES_ACTIVE = bool(QResource.registerResource(p))
    except Exception:  # noqa: BLE001
        _ICON_RES_ACTIVE = False
    return _ICON_RES_ACTIVE


def icon_path(name: str, sub: str = "") -> str:
    """按钮图标路径（正斜杠）。

    打包版 → `:/icons/...`（单文件资源）；开发环境 → `assets/Icons/...` 散图。
    `sub` 非空表示子目录（目前只有 `music_icon`）。
    """
    rel = f"{sub}/{name}" if sub else str(name)
    if _ICON_RES_ACTIVE:
        return ":/icons/" + rel
    bits = [ASSETS_DIR, "Icons"]
    if sub:
        bits.append(sub)
    bits.append(str(name))
    return os.path.join(*bits).replace("\\", "/")


# ====================== 可持久化数据目录 ======================
def _persistent_data_dir() -> str:
    """配置/日志写入稳定可写位置。

    打包时 `sys.frozen`/`__compiled__` 为真，写 exe 目录；不可写则回退
    LOCALAPPDATA/TingXue。开发环境直接用项目根。
    """
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        try:
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            os.makedirs(exe_dir, exist_ok=True)
            probe = os.path.join(exe_dir, ".tx_w")
            with open(probe, "a", encoding="utf-8"):
                pass
            os.remove(probe)
            return exe_dir
        except Exception:  # noqa: BLE001
            home = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            d = os.path.join(home, "TingXue")
            os.makedirs(d, exist_ok=True)
            return d
    return app_path


AV_PERSIST_DIR = _persistent_data_dir()
AV_CONFIG_FILE_PATH = os.path.join(AV_PERSIST_DIR, "TingXue_Config.json")

# ====================== 产品标识 ======================
# 正式名称：听雪（§2026-09-21 用户："播放器正式命名'听雪'"）
APP_NAME = "听雪"
# 标题栏左上角显示的文字。§2026-09-23（用户）："去除标题栏的 by：liruionly" ——
# 署名从标题栏挪到「设置 → 关于」里做落款（标题栏保持干净，只留产品名）。
#
# §8.194（用户 2026-10-04）："主界面左上角『听雪』文本后面加上版本号" ——
# 于是它 = 产品名 + 空格 + 版本号（如 `听雪 V1.01`）。
# **派生而不是写死**：以后升级版本号只改 `APP_VERSION` 那一行，标题栏自动跟着走
# （写死两个地方迟早对不上，而"标题栏版本号"正是最容易被看出来的那种不一致）。
# §8.204（用户 2026-10-23）："版本号更新到 1.03"（本次含 §8.202 声道平衡/外观设置与 §8.203 的
# 字体实时预览、滚动条统一后的发版）。
# §8.208（用户 2026-10-26）："版本号更新到 1.04"（本次含 §8.205 主题入口迁移、§8.206 删设置按钮
# 与抽屉提速、§8.207 音乐剪辑集成；ffmpeg 已在同批换成 8.2MB 音频专用构建）。
# §8.213（用户 2026-10-31）："版本号更新到 1.05"（含 §8.211 主菜单音乐剪辑/关闭与在线
# 「下载并剪辑」、§8.212 缓存已能播时直接把缓存另存为下载文件）。
# §8.222（用户 2026-11-01）："版本号更新到 1.06"（含 §8.214~§8.220 六项体验需求与
# 右键搜歌词/封面、§8.221 各平台加密音乐导入时离线解密）。
# §8.227（用户 2026-11-02）："版本号更新1.07"（含 §8.223~§8.226 下载/起播加固与
# 酷狗 320K/无损可选）。
# §8.235（用户 2026-11-06）："版本号更新到 1.08"（含 §8.230~§8.234 切列表不中断播放、
# 歌词超长句分段、窗口最小高度/去阴影、四角纯直角、四边八向可拖缩放）。
# §8.251（用户 2026-11-08）："打包该版本，版本号更新到 1.10，产出物同步到 NAS"
# （含 §8.250 歌手页/白名单/头像裁切、歌单页每页条数按窗口实时计算）。
# §2026-11-10（用户）："打包，版本号改到 2.0beta"（2.0 主壳/主页/整窗背景 Beta）。
# §2026-11-10（用户）："版本号更新到 V2.0，主界面标题栏不要版本号，左栏下方版本号
# 文本也删除，保留设置-关于里的版本号即可" —— 版本号只留「关于」页，标题栏只显示产品名。
# §2026-11-12（用户）："版本号更新到 2.01"（含中文目录对话框、系统拖放/打开方式、
# 当前列表工具栏、歌词候选行高与懒加载等修复）。
# §2026-11-17（用户）：V2.03 —— 猜你喜欢/随便听听分类、播放历史 30s/90s 规则、
# 进度条缓存与手动 seek 切缓存、白天模式底色加深等。
# §2026-11-18（用户）：V2.04 —— 主页「刷新主页」重取全部封面、音量浮层收窄/滚轮/半透明、
# 播放条与播放页新增收藏/下载按钮、设置窗超细滚动条、启动恢复后按钮立即可用等。
# §2026-11-19（用户）：V2.05 —— 播放页全宽曲线频谱与开关、播放模式进出动画修复
#（整窗快照 / DPR 清晰度 / 700ms）、桌面歌词锁定态配色、主页封面缓存限流降内存等。
# §2026-11-21（用户）：V2.06 —— 当前列表失效本地文件标记、播放模式动画白天发白修复、
# 播放页频谱自适应取色、迷你档最小化/关闭、紧凑档信息区透明+强调色、主页标题对齐/
# 去掉榜单速览、主窗高 DPI 自适应尺寸、迷你档大封面/进度线/频谱、任务栏歌词。
# §2026-11-23（用户）：V2.07 —— 任务栏歌词双击恢复主界面（并临时置顶一次）、
# 迷你档右键只留「返回完整模式」、搜索框删除历史记录且双击恢复原生选词、
# 本地列表排序（名称/修改日期，正倒序）与拖拽排序持久化、播放顺序跟随列表、
# 「▶播放此列表」改用 play 黑白图标 + 小号常规字重正文、随便听听超窄滚动条。
# §2026-11-23（用户）：V2.08 —— 播放模式歌词拖拽预览（虚线 + 该句时间 + 悬浮
# play_circle 按钮，播放中 3 秒回位、暂停常驻、主播放键回当前进度）、当前列表抽屉
# 贴合进度条/全屏定位修复、桌面歌词指示线样式与播放页统一、退出播放全屏后
# 低分辨率/高 DPI 尺寸还原修复。
# §2026-11-27（用户）：V2.09 —— 代码审计 165 项全部复核/修复（含 AUD-121 首次
# 全量目录枚举异步化、AUD-135 五份省略标签合并、AUD-017 下载页按任务 id 增量刷新）；
# 1.x 旧壳清理完成；音频工作台波形解码隐藏控制台黑框；在线播放换源/探针选歌跳过
# 几秒测试曲、过期取址任务不再清掉新请求的忙碌态。
# §2026-11-30（用户）：V2.10 —— 系统媒体控件（SMTC）、开机自启 + 最小化到托盘、
# 在线等待封面加载指示、随便听听跨平台去重 + 歌手/已听配额、任务栏歌词点击闪烁修复、
# 标准增强 LRC 逐字解析修复 + 候选「逐字歌词」标注、逐字歌词优先级（正确性第一、
# 逐字第二）。
APP_VERSION = "V2.10"
APP_TITLE = APP_NAME
# 署名（"关于"选项卡里落款用）。放在这里而不是写死在 UI 里：
# 版本号与署名都是产品标识，将来要改只该改一处。
APP_AUTHOR = "liruionly"
# ====================== 「关于」弹窗 ======================
# 2026-11-13（用户）：设置里的「关于」选项卡删掉，改成主界面图标菜单里的「关于」弹窗。
# 依赖版本集中放这里：以后升级 FFmpeg / libmpv / Qt 只改这几行，弹窗自动跟着变。
DEP_FFMPEG_VERSION = "9.0.2"
DEP_LIBMPV_VERSION = "0.42.0"
DEP_QT_VERSION = "6.12.0"
DEP_PYTHON_VERSION = "3.13"


def app_build_date() -> str:
    """打包日期（「关于」弹窗显示，形如 `2026年11月13日`）。

    打包后取 **exe 的修改时间** —— 每次构建都会自动刷新，不用手工改日期；
    开发环境取 `config.py` 的修改时间，避免显示 Python 解释器的日期。
    """
    try:
        if getattr(sys, "frozen", False) or "__compiled__" in globals():
            ts = os.path.getmtime(sys.argv[0])
        else:
            ts = os.path.getmtime(__file__)
    except Exception:  # noqa: BLE001
        ts = time.time()
    return time.strftime("%Y年%m月%d日", time.localtime(ts))


# ====================== 音频文件 ======================
AUDIO_EXTENSIONS = (".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus",
                    ".wma", ".ape", ".aiff", ".aif", ".mka", ".mp4")

# ====================== 在线音乐（外部音源） ======================
# §2026-09-22（用户："下载目录可设置为默认 C:\Music"）：默认下载目录从
# `exe目录/download/music` 改为 **C:\Music**（带可写回退，见 `_default_download_dir`）。
#
# 为什么必须改：原来的默认值跟 `app_path` 走，而 `app_path` 取的是 **exe 所在目录**。
# 绿色版解压到可写目录没事，但**装到 `C:\Program Files\` 这类只读目录时下载会直接失败**
# —— 配置/日志/音频缓存都有 `_persistent_data_dir()` 的"写不进去就回退 LOCALAPPDATA"兜底，
# **唯独下载目录没有**，这是多机部署的一个缺口（§8.90.8 记录）。
#
# 固定到 C:\Music 的好处：① 与安装位置解耦，换目录/重新解压都不丢已下载的歌；
# ② 位置直观、用户容易找到。
def _default_download_dir() -> str:
    """默认下载目录：**C:\\Music** → 用户"音乐"目录 → 持久化数据目录\\download\\music。

    三级回退的理由：C 盘根目录在极少数机器上可能无权限（组策略/精简系统），
    而"下载功能因为找不到目录就报错"是不可接受的 —— 所以逐个**实测可写**
    （建目录 + 写一个探针文件再删掉），第一个能写的就用。
    """
    cands = []
    if os.name == "nt":
        cands.append("C:\\Music")
    try:
        cands.append(os.path.join(os.path.expanduser("~"), "Music"))
    except Exception:  # noqa: BLE001
        pass
    cands.append(os.path.join(AV_PERSIST_DIR, "download", "music"))
    for d in cands:
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".tx_w")
            with open(probe, "a", encoding="utf-8"):
                pass
            os.remove(probe)
            return d
        except Exception:  # noqa: BLE001
            continue
    return AV_PERSIST_DIR          # 兜底：至少这个是刚刚验证过可写的（配置就在里面）


AUDIO_DOWNLOAD_DIR = _default_download_dir()
SOURCE_PROXIES = [
    ("不使用代理（直连）", ""),
    ("ghproxy 加速", "https://ghproxy.net/"),
    ("gh-proxy 加速", "https://gh-proxy.com/"),
    ("jsDelivr 加速", "https://fastly.jsdelivr.net/"),
]

DOWNLOAD_QUALITY_DEFAULT = ""


def audio_download_dir(cfg=None) -> str:
    """在线歌曲下载目录（可被配置覆盖）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        d = (cfg or {}).get("audio_download_dir") or AUDIO_DOWNLOAD_DIR
        return d or AUDIO_DOWNLOAD_DIR
    except Exception:  # noqa: BLE001
        return AUDIO_DOWNLOAD_DIR


def download_quality(cfg=None) -> str:
    """记住的下载音质（"" = 自动跟随歌曲默认）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return str((cfg or {}).get("download_quality", DOWNLOAD_QUALITY_DEFAULT) or "")
    except Exception:  # noqa: BLE001
        return DOWNLOAD_QUALITY_DEFAULT


# 2.0 M4：本地页的目录分组（用户 2026-11-08："本地按目录分组，含「全部」项"）。
# 「全部」是界面里的虚拟项，不落盘；这里只存用户添加的真实目录。
# 缺省/为空时回落到下载目录 —— 用户口径："默认目录 = 下载目录（当前 C:\Music）"。
LOCAL_DIRS_MAX = 50


def _norm_dirs(dirs) -> list:
    """目录列表规范化：绝对路径、去重（Windows 大小写不敏感）、保序、丢弃空串。"""
    out, seen = [], set()
    for d in (dirs or []):
        s = str(d or "").strip()
        if not s:
            continue
        try:
            s = os.path.abspath(s)
            key = os.path.normcase(s)
        except Exception:  # noqa: BLE001
            key = s
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= LOCAL_DIRS_MAX:
            break
    return out


def local_dirs(cfg=None) -> list:
    """本地页的目录列表；没配置过 → `[下载目录]`。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        got = _norm_dirs((cfg or {}).get("local_dirs") or [])
        return got or [audio_download_dir(cfg)]
    except Exception:  # noqa: BLE001
        return [AUDIO_DOWNLOAD_DIR]


def set_local_dirs(dirs, cfg=None) -> bool:
    """写入 `local_dirs`（空列表允许，读取时会回落到下载目录）。"""
    try:
        own = cfg is None
        if own:
            cfg = av_load_config()
        cfg = dict(cfg or {})
        cfg["local_dirs"] = _norm_dirs(dirs)
        if own:
            av_save_config(cfg)
        return True
    except Exception:  # noqa: BLE001
        return False


# §8.147（用户："增加「输出设置」项，一个下拉菜单，可以选择输出设备"）：
# 音频输出设备。`""` = **系统默认输出设备**（也是默认值）。
# 值取 `QAudioDevice.id()` 归一后的字符串（见 `core/audio_engine._dev_text`）——
# 引擎的 `set_audio_device()` 同时认 id 和 description，所以两种写法都能匹配上。
# 落盘后由 `main` 在启动时套用；设备拔掉/换默认时引擎自己会退回系统默认（见 `_on_audio_devices_changed`）。
AUDIO_OUTPUT_DEVICE_DEFAULT = ""


def audio_output_device(cfg=None) -> str:
    """记住的音频输出设备（"" = 系统默认输出设备）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return str((cfg or {}).get("audio_output_device", AUDIO_OUTPUT_DEVICE_DEFAULT) or "")
    except Exception:  # noqa: BLE001
        return AUDIO_OUTPUT_DEVICE_DEFAULT


# ====================== 播放后端（§8.164：改用 libmpv） ======================
# 用户："libmpv 核心有缓存优势那就值得换" —— 把播放核心从 QtMultimedia（QMediaPlayer）
# 换成 libmpv。
#
# ⚠ 这是**双后端并存**，不是原地替换：`qt` 时行为与从前**完全一致**
#   （`core/audio_engine.py` 一行没动，全部老探针继续验它）；设成 `mpv` 才走
#   `core/mpv_engine.py`。所以切换只是配置层的事，随时可退回。
#
# 取值：`qt` / `mpv`。环境变量 `AV_AUDIO_BACKEND` 优先（A/B 与排障命脉）。
#
# §8.167（用户："先切过来源码试听"）：**默认改成 `mpv`**。
# DLL 用社区 `libmpv-r27`（7.69 MiB，`bin\libmpv-2.dll`，SHA256 `1B3D4A97…C38C0F66` 已核）：
# mpv 0.42.0 + FFmpeg 9.0.2，af 滤镜 86 个、含 smb2 与 `pcm-tap-frame` 抽头，
# 许可 LGPL-3.0-or-later（文本在 `bin\libmpv-licenses\`），详见 §8.165。
# 找不到 DLL 仍会**自动退回 qt**。
AUDIO_BACKEND_DEFAULT = "mpv"

# libmpv-2.dll 的**显式**路径。留空 = 按下面的候选顺序自动找（见 `find_mpv_dll`）；
# 全都找不到就**自动退回 qt** —— 绝不因为少个 DLL 而起不来。
AUDIO_MPV_DLL_DEFAULT = ""

# 音频缓冲（秒）—— 这就是换 mpv 的**主要理由**：把"关显示器再点亮 / 切分辨率"那种
# 百毫秒级主线程停顿整个吞掉（Qt 侧没有任何旋钮能调）。
#   0.2 = mpv 默认；0.5~1.0 就能明显抗抖。代价是起播/seek/暂停的响应变慢
#   （最大延迟 ≈ 缓冲秒数），所以默认 1.0（对音乐播放器是"刚刚好"）。
AUDIO_BUFFER_SEC_DEFAULT = 1.0

# 网络流的解码前瞻（秒）。只影响在线直链：调大 = 更抗网络抖动、起播更慢。
AUDIO_CACHE_SEC_DEFAULT = 20.0

# WASAPI **独占模式**：绕开系统混音器，理论上最稳、延迟最低。
# ⚠ 独占会**占住设备** —— 别的程序没声音、系统音量/混音器失效、切设备要重开。
# 所以默认 **关**，当作"共享模式还压不住卡顿时的最后一张牌"。
AUDIO_EXCLUSIVE_DEFAULT = False

# 额外 mpv 选项（一行一个 `key=value`）。这是留给 DSP 的口子 ——
# §8.163 编进来的那 23 个音频滤镜就靠它用，例如：
#   af=equalizer=f=100:t=q:w=1:g=3
#   replaygain=track
#   audio-samplerate=0          （用源采样率，避免重采样）
AUDIO_MPV_EXTRA_DEFAULT = ""


def audio_backend(cfg=None) -> str:
    """当前播放后端：`"qt"` 或 `"mpv"`（§8.164）。

    优先级：环境变量 `AV_AUDIO_BACKEND` > 配置 `audio_backend` > 默认。
    环境变量这条是**排障命脉**：换成 mpv 后一旦怀疑是它的锅，
    `set AV_AUDIO_BACKEND=qt` 一条命令就能立刻回到已验证的那条路，不必改配置。
    """
    try:
        env = (os.environ.get("AV_AUDIO_BACKEND") or "").strip().lower()
        if env in ("qt", "mpv"):
            return env
        if cfg is None:
            cfg = av_load_config()
        v = str((cfg or {}).get("audio_backend", AUDIO_BACKEND_DEFAULT) or "").strip().lower()
        return v if v in ("qt", "mpv") else AUDIO_BACKEND_DEFAULT
    except Exception:  # noqa: BLE001
        return AUDIO_BACKEND_DEFAULT


def _app_dirs() -> list:
    """要找 DLL 时该翻的目录（打包后 / 开发时）。"""
    out = []
    try:
        if getattr(sys, "frozen", False):
            out.append(os.path.dirname(os.path.abspath(sys.executable)))
        else:
            out.append(os.path.dirname(os.path.abspath(__file__)))
            out.append(os.getcwd())
    except Exception:  # noqa: BLE001
        pass
    return out


def find_mpv_dll(cfg=None) -> str:
    """定位 `libmpv-2.dll`；找不到返回 `""`（调用方据此**退回 qt**，不报错）。

    候选顺序：显式配置 → 环境变量 `AV_MPV_DLL` / `TX_LIBMPV` →
    各候选目录下的 `bin\\`、`lib\\`、根目录里的 `libmpv-2*.dll`。

    为什么要"全找不到就静默退回"：`mpv` 只是**性能更好的可选项**，
    缺了它应该照常能听歌（退到 Qt），而不是让播放器起不来。
    """
    try:
        if cfg is None:
            cfg = av_load_config()
        explicit = str((cfg or {}).get("audio_mpv_dll", AUDIO_MPV_DLL_DEFAULT) or "").strip()
    except Exception:  # noqa: BLE001
        explicit = ""
    cands = []
    if explicit:
        cands.append(explicit)
    for env in ("AV_MPV_DLL", "TX_LIBMPV"):
        v = (os.environ.get(env) or "").strip()
        if v:
            cands.append(v)
    for d in _app_dirs():
        for sub in ("bin", "lib", ""):
            for name in ("libmpv-2.dll", "libmpv-2-0.dll", "libmpv.dll"):
                cands.append(os.path.join(d, sub, name) if sub else os.path.join(d, name))
    # 上面的都是"确切文件名"；再补一轮通配（自编版可能带后缀）
    for d in _app_dirs():
        for sub in ("bin", "lib"):
            p = os.path.join(d, sub)
            try:
                if os.path.isdir(p):
                    for n in sorted(os.listdir(p)):
                        if n.lower().startswith("libmpv") and n.lower().endswith(".dll"):
                            cands.append(os.path.join(p, n))
            except Exception:  # noqa: BLE001
                pass
    for c in cands:
        try:
            if c and os.path.isfile(c):
                return os.path.abspath(c)
        except Exception:  # noqa: BLE001
            continue
    return ""


def audio_buffer_sec(cfg=None) -> float:
    """音频缓冲秒数（§8.164，见 `AUDIO_BUFFER_SEC_DEFAULT`）"""
    return _num_cfg(cfg, "audio_buffer_sec", AUDIO_BUFFER_SEC_DEFAULT, 0.05, 30.0)


def audio_cache_sec(cfg=None) -> float:
    """网络流解码前瞻秒数（§8.164）"""
    return _num_cfg(cfg, "audio_cache_sec", AUDIO_CACHE_SEC_DEFAULT, 0.0, 3600.0)


def audio_exclusive(cfg=None) -> bool:
    """是否用 WASAPI 独占模式（§8.164，默认关，见 `AUDIO_EXCLUSIVE_DEFAULT`）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("audio_exclusive", AUDIO_EXCLUSIVE_DEFAULT))
    except Exception:  # noqa: BLE001
        return AUDIO_EXCLUSIVE_DEFAULT


def audio_mpv_extra(cfg=None) -> str:
    """额外 mpv 选项原文（§8.164，DSP 口子）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return str((cfg or {}).get("audio_mpv_extra", AUDIO_MPV_EXTRA_DEFAULT) or "")
    except Exception:  # noqa: BLE001
        return AUDIO_MPV_EXTRA_DEFAULT


def _num_cfg(cfg, key, default, lo, hi) -> float:
    """读一个数值配置并夹到 [lo, hi]（读不到/坏了就用默认）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        v = (cfg or {}).get(key, default)
        v = float(v)
        if v != v:                       # NaN
            return float(default)
        return max(float(lo), min(float(hi), v))
    except Exception:  # noqa: BLE001
        return float(default)


# ====================== 歌词（随歌下载） ======================
DOWNLOAD_LYRIC_DEFAULT = True                  # 是否随歌曲一起下载歌词
DOWNLOAD_LYRIC_TRANSLATION_DEFAULT = True      # 合并翻译歌词（按主歌词时间轴过滤）
DOWNLOAD_PIC_DEFAULT = True                    # §2026-09-21 随歌曲一起刮削封面（同名 .jpg）
LYRIC_FILE_FORMAT_DEFAULT = "utf8"             # utf8（带 BOM，Windows 播放器识别更稳）/ gbk
# §2026-09-21（用户第 2 条）：当前播放的歌没有歌词时，自动联网补一份并显示
LYRIC_AUTOFILL_DEFAULT = True
# §2026-09-23（用户）：LRCLIB 专业歌词库**兜底**。各 lx 平台都找不到时才试它
# （原因是洛雪生态的在线源拿不到歌词，见 `core/lrclib.py` 顶部说明）。
LRCLIB_DEFAULT = True

# ====================== 桌面歌词（§2026-09-24） ======================
# 用户：「播放器歌词开关可以放在播放器窗口-歌名显示区域的右侧……一个「词」字按钮」。
# 这个键就是那个开关的状态（也是桌面歌词窗的总开关）。
#   · `desktop_lyric`      总开关（曲名右侧「词」按钮）
#   · `desktop_lyric_lock` 锁定（锁定后窗口鼠标穿透，点得动下面的程序；右键「词」也能切）
#   · 位置/尺寸：`dl_x` / `dl_y` / `dl_w` / `dl_h`（**逻辑坐标**，见 §8.120 的混合 DPI 坑；
#     x/y 为 None = 还没摆过 → 首次按下排中间（"屏幕中间下部居中"））
#   · 样式：`dl_font_size` / `dl_opacity` / `dl_color_played` / `dl_color_unplayed` /
#           `dl_outline` / `dl_align` / `dl_topmost` / `dl_pause_hide`
#   · §8.147 起再加：`dl_screen`（输出到哪块屏）/ `dl_grid`（九宫格格子，见下）
#   §2026-09-24 用户第 2 轮："字号初始默认先设置为48，看到实际效果再调整"、
#   "窗口两行即可"、"透明悬浮窗口……可以自由调整大小"。
DESKTOP_LYRIC_DEFAULT = False
DESKTOP_LYRIC_LOCK_DEFAULT = False
# 版面版本：**默认字号 / 行距 / 窗口尺寸 / 对齐**一起改过（§8.131 起对照洛雪）→
# 旧版存下来的位置尺寸作废一次。否则新默认字号会配上一个按旧字号拖出来的怪尺寸
# —— 与 §8.120.3 的 `SHELL_LAYOUT_VERSION` 同一个思路。
# v2：照洛雪（字号 20 / 行距 15 / 居中 / 450×300）；v3：用户定稿（字号 36 / 行距 15 /
# 宽 620 容 16 个汉字 / 高 256 容 3 行，见 §8.133）。
DL_LAYOUT_VERSION = 3
DL_X_DEFAULT = None
DL_Y_DEFAULT = None
DL_W_DEFAULT = 620                    # 容得下 16 个汉字（字号 36）—— 见 `DL_W_CHARS_BASE`
DL_H_DEFAULT = 256                    # 容得下 3 行（字号 36 → 行高 ≈ 78.6）
# `DL_W_DEFAULT` 里的"字数"（§8.158：原来写的是 15 个汉字/580px；用户要「自动尺寸」按 **16 个汉字**
# 算，于是把基准本身提到 16 —— 这样"默认尺寸""重置字体""自动尺寸"三处是**同一个数**，
# 也顺带保证默认尺寸 ≥ 下面的最小长边，不会出现"重置完比最小值还小"的怪事）。
DL_W_CHARS_BASE = 16
# §8.158（用户）：窗口**长边**的最小尺寸。用户原话："只要设置长边的最小宽度大于 600 就行了
# （歌词栏本身就需要这个宽度，600 也只够很小尺寸的歌词显示，而且宽度过大并不影响歌词的显示
# 效果，最小尺寸设置为 800 都可以）"。
#
# 为什么必须卡这个：顶部/侧边工具条横向要 ≈ 510px 才摆得下 10 个元素（见 §8.158 的说明），
# 窗口长边小于它，按钮就会互相挤压/被裁掉 —— §8.158 用「竖排时工具条也竖过来」解决竖排，
# 这条则把**所有**情况下"长边太短"这个前提直接掐掉。
# 长边 = 横排时的宽、竖排时的高（`min(w, h)` 那个概念由窗口自己按方向换算）。
DL_MIN_LONG_SIDE = 600
# §8.158（用户）：新增「自动尺寸」—— 调字号时窗口跟着字号变，基准 **3 行 × 16 个汉字**
# （上限由窗口夹到目标屏可用区，见 `ui_desktop_lyric._apply_auto_size()`）。
# 默认**关**：它会让"改字号"顺带改窗口大小，属于会改变既有观感的新行为，不该悄悄地替老用户打开。
DL_AUTO_SIZE_DEFAULT = False
DL_AUTO_CHARS = 16                    # 自动尺寸按几个汉字宽
DL_AUTO_LINES = 3                     # 自动尺寸按几行高（`DL_H_DEFAULT` 就是 3 行，故高度沿用）
# §8.187（用户）：把"显示几行"做成可选项，且**任何时候都生效** ——
# 用户："增加下拉可选项，自动尺寸可设定显示歌词行数：3行（现在的自动尺寸行数），
#       2行（显示当前播放和即将播放的下句），1行（当前播放行）。"
#   · 自动尺寸**开**着 → 窗口按「N 行 × 16 汉字」两根轴整体重算（`DL_AUTO_LINES` 从常量变可配）；
#   · 自动尺寸**关**着 → 只把"行数"那条轴调成 N 行（横排 = 高、竖排 = 列数 → 宽），
#     另一条轴保持用户手拖出来的值（见 `ui_desktop_lyric._apply_lines_size`）。
# 2026-11-13（用户）：默认行数改为 **2 行**（当前句 + 下一句）。
DL_LINES_DEFAULT = 2
DL_LINES_MIN = 1
DL_LINES_MAX = 3
# §8.187（用户）：歌词**在窗口里**的位置 —— 别和上面 `dl_align`（窗口在九宫格里的对位）搞混：
#   "center" = 居中（画布原行为，§8.147 起被写死就是这个值）；
#   "top"    = 横排贴**顶** / 竖排贴**右**（直接用画布 `align` 的既有语义，见 §8.142 ——
#              竖排是"右→左"排，所以"贴起始边"就是贴右）。
# 2026-11-13（用户）：默认歌词位置改为**居上**（横排贴顶 / 竖排贴右）。
DL_LYRIC_ALIGN_DEFAULT = "top"
DL_LYRIC_ALIGNS = ("center", "top")
DL_FONT_SIZE_DEFAULT = 36             # 用户实测这个尺寸最合适（§8.133）
# §8.148（用户）："字号上限太少了，在高分辨率显示设备上 120 有时仍嫌太小，上限为 240 吧"
# ↑ 上限 120 → **240**。⚠ 上下限统一读这两个常量：原来 120 这个字面量散在**四处**
#   （设置页 SpinBox、`desktop_lyric_style()`、`desktop_lyric_default_size()`、工具条 A+），
#   改一次得满仓找一遍 —— 这次就顺手把它收拢了。
DL_FONT_SIZE_MIN = 8
DL_FONT_SIZE_MAX = 240
DL_FONT_FAMILY_DEFAULT = "微软雅黑"     # 空 = 用默认字体
DL_FONT_BOLD_DEFAULT = True           # 加粗（§8.138 做成可勾选；默认开＝沿用旧行为/洛雪默认）
DL_FONT_ITALIC_DEFAULT = False        # 倾斜（§8.138 新增，默认关）
DL_LINE_GAP_DEFAULT = 15              # 洛雪 desktopLyric.style.lineGap
DL_OPACITY_DEFAULT = 100              # 整体不透明度（2026-11-13 用户：默认 100%）
# §8.158（用户）：这两项默认**都是 100%**（原来分别是 70 / 40）。
DL_OPACITY_PLAYED_DEFAULT = 100       # 正在播放那一句的不透明度（用户："两项全部改为100%"）
DL_OPACITY_UNPLAYED_DEFAULT = 100     # 其余句的不透明度
# 歌词偏移（正 = 提前显示，工具条「提前/延迟0.5s」）**只在本次会话里有效、不落盘** ——
# 用户 §8.145："这个不需要也不能持久化"。所以这里**没有** `dl_offset_ms` 这个配置键：
# 开窗一律从 0 开始，既不再写、也不再从旧配置里读（见 `desktop_lyric_style()` 的注释）。
DL_COLOR_PLAYED_DEFAULT = "#4FC3F7"   # §8.157（用户）：默认已唱色由绿(#07c556) 改成**天蓝**
                                      # —— 就是本软件标题栏/进度条那个主色（= `ACCENT`）。
                                      # 洛雪原本是 `desktopLyric.style.lyricPlayedColor` 的绿
DL_COLOR_UNPLAYED_DEFAULT = "#ffffff"  # 洛雪 desktopLyric.style.lyricUnplayColor
DL_OUTLINE_DEFAULT = True
DL_OUTLINE_COLOR_DEFAULT = "#000000"  # §8.140 描边色（原来写死黑；半透明叠加见 _SHADOW_ALPHA）
# §8.141（用户："描边是多少？太粗了吧……应该可以设置"）：描边**粗细**（像素，0 = 不描边）。
# 旧版是"字号 × 0.04"的**比例**，字号一调大描边跟着变粗（用户就是这样觉得太粗的）；
# 现在改成**固定像素**，和字号解耦，默认 1px（＝旧版在默认字号 36 下的实际粗细，观感不变）。
DL_OUTLINE_WIDTH_DEFAULT = 1
DL_OUTLINE_WIDTH_MAX = 8
DL_KARAOKE_DEFAULT = True             # §8.140 逐字填充（卡拉OK）
# §8.149：工具条「提前0.5s / 延迟0.5s」一次走多少毫秒。放在 config 里是为了让**主窗歌词区
# 右键菜单**（`main._on_desktop_lyric_action`）和工具条用**同一个步长**，不会各写一个 500。
DL_OFFSET_STEP_MS = 500
# §8.142（用户）：竖排（按古书习惯**从右到左**排"列"，一个字一个字往下堆）
DL_VERTICAL_DEFAULT = False
# §8.142（用户）：错位显示 —— 逐句**跨轴**交替：横排 居左/居右 交替、竖排 居上/居下 交替
DL_STAGGER_DEFAULT = True             # 2026-11-13（用户）：默认勾选错位显示
# §8.147（用户）：桌面歌词的**屏幕 + 九宫格定位**。窗口位置不再只能靠拖：
#   · `dl_screen` 显示屏名（`""` = **主屏**，也是默认）—— 多显示器时把歌词窗丢到指定那块屏。
#   · `dl_grid`   九宫格格子 `0~8`（行优先：0 1 2 / 3 4 5 / 6 7 8）；点一格 → 窗口**居中**在那格。
#   · `dl_align`  在格子里的进一步对位。用户定稿："**只管窗口位置**"，不再管"当前句在窗内哪"
#     （原来那个含义已取消，当前句一律**居中**在窗口里）。语义：
#         横排 → center / top / bottom = 格子里 居中 / 贴格子顶 / 贴格子底；
#         竖排 → center / top / bottom = 格子里 居中 / 贴格子右 / 贴格子左
#                （与画布竖排既有的"top→贴右、bottom→贴左"同一套约定，见 §8.142）。
DL_GRID_DEFAULT = 7             # 下排中间 = 屏幕"中间下部居中"（与「重置位置」同一个落点）
DL_SCREEN_DEFAULT = ""          # "" = 主屏
# 歌词行在窗内的垂直位置（洛雪 `scrollAlign`）：center / top / bottom
DL_ALIGN_DEFAULT = "center"
DL_TOPMOST_DEFAULT = True
DL_PAUSE_HIDE_DEFAULT = True
_DL_ALIGNS = ("top", "center", "bottom")



def desktop_lyric_enabled(cfg=None) -> bool:
    """桌面歌词（曲名右侧「词」开关）是否开启。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("desktop_lyric", DESKTOP_LYRIC_DEFAULT))
    except Exception:  # noqa: BLE001
        return DESKTOP_LYRIC_DEFAULT


def desktop_lyric_default_size(font_size=None) -> tuple:
    """§8.147：「重置大小」该用多大的窗口 → `(w, h)`。

    基准 `DL_W_DEFAULT × DL_H_DEFAULT`（620×256）就是"字号 36 + 行距 15"下
    **`DL_W_CHARS_BASE` 个汉字宽 / 3 行高** —— 用户："重置大小按前面设置的字号36显示3行的大小"。
    所以按字号**等比**折算：字号 36 时原样，字号 48 时放大 1/3。
    （行距不参与折算：它是"句与句之间的空隙"，跟字号不是同一个量纲，硬折算反而更离谱。）
    """
    try:
        fs = int(font_size if font_size is not None else DL_FONT_SIZE_DEFAULT)
    except Exception:  # noqa: BLE001
        fs = DL_FONT_SIZE_DEFAULT
    k = float(max(DL_FONT_SIZE_MIN, min(DL_FONT_SIZE_MAX, fs))) / float(DL_FONT_SIZE_DEFAULT)
    return int(round(DL_W_DEFAULT * k)), int(round(DL_H_DEFAULT * k))


def desktop_lyric_lock(cfg=None) -> bool:
    """桌面歌词窗是否处于**锁定**态（锁定 = 鼠标穿透 + 隐藏工具条）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("desktop_lyric_lock", DESKTOP_LYRIC_LOCK_DEFAULT))
    except Exception:  # noqa: BLE001
        return DESKTOP_LYRIC_LOCK_DEFAULT


def desktop_lyric_geometry_valid(cfg=None) -> bool:
    """旧版面版本存下来的位置/尺寸还能不能用（见 `DL_LAYOUT_VERSION`）。

    不能用时 `desktop_lyric_style()` 会把 x/y/w/h 当"没摆过"处理（回默认尺寸+屏幕右下角），
    组合根在开窗时把 `dl_layout_version` 与清掉的几何一起写回。
    """
    try:
        if cfg is None:
            cfg = av_load_config()
        return int((cfg or {}).get("dl_layout_version", 0) or 0) == DL_LAYOUT_VERSION
    except Exception:  # noqa: BLE001
        return False


def desktop_lyric_style(cfg=None) -> dict:
    """桌面歌词窗的样式参数（全部有默认值，缺键也不炸）。

    `clamp` 不在里边：窗口位置/尺寸的屏幕夹取由窗口自己按 **目标屏可用区** 做
    （§8.120 混合 DPI 的教训：坐标只认逻辑坐标，夹取必须针对具体那块屏）。
    """
    try:
        if cfg is None:
            cfg = av_load_config()
        cfg = cfg or {}
    except Exception:  # noqa: BLE001
        cfg = {}

    def _int(key, default):
        try:
            return int(cfg.get(key, default) or default)
        except Exception:  # noqa: BLE001
            return int(default)

    _align = str(cfg.get("dl_align") or DL_ALIGN_DEFAULT).lower()
    if _align not in _DL_ALIGNS:
        _align = DL_ALIGN_DEFAULT
    # §8.147：九宫格格子（越界/坏值一律回默认）
    try:
        _grid = int(cfg.get("dl_grid", DL_GRID_DEFAULT) or 0)
    except Exception:  # noqa: BLE001
        _grid = DL_GRID_DEFAULT
    if not (0 <= _grid <= 8):
        _grid = DL_GRID_DEFAULT
    # 版面版本对不上 → 位置尺寸一律按"没摆过"处理（见 DL_LAYOUT_VERSION 的说明）
    _geo_ok = desktop_lyric_geometry_valid(cfg)
    # §8.187：歌词在窗口里的位置（center / top），坏值一律回默认
    _lyric_align = str(cfg.get("dl_lyric_align") or DL_LYRIC_ALIGN_DEFAULT).lower()
    if _lyric_align not in DL_LYRIC_ALIGNS:
        _lyric_align = DL_LYRIC_ALIGN_DEFAULT
    return {
        "x": cfg.get("dl_x", DL_X_DEFAULT) if _geo_ok else None,
        "y": cfg.get("dl_y", DL_Y_DEFAULT) if _geo_ok else None,
        "w": max(120, _int("dl_w", DL_W_DEFAULT)) if _geo_ok else DL_W_DEFAULT,
        "h": max(48, _int("dl_h", DL_H_DEFAULT)) if _geo_ok else DL_H_DEFAULT,
        # §8.147：屏幕 + 九宫格（决定窗口摆在哪；x/y 为 None 时用它们算落点）
        "screen": str(cfg.get("dl_screen", DL_SCREEN_DEFAULT) or DL_SCREEN_DEFAULT),
        "grid": _grid,
        # §8.148：上限 240（原来 120 —— 高分屏嫌小）
        "font_size": min(DL_FONT_SIZE_MAX,
                         max(DL_FONT_SIZE_MIN, _int("dl_font_size", DL_FONT_SIZE_DEFAULT))),
        "font_family": str(cfg.get("dl_font_family") or DL_FONT_FAMILY_DEFAULT),
        "font_bold": bool(cfg.get("dl_font_bold", DL_FONT_BOLD_DEFAULT)),
        "font_italic": bool(cfg.get("dl_font_italic", DL_FONT_ITALIC_DEFAULT)),
        "line_gap": min(60, max(0, _int("dl_line_gap", DL_LINE_GAP_DEFAULT))),
        "opacity": min(100, max(10, _int("dl_opacity", DL_OPACITY_DEFAULT))),
        "opacity_played": min(100, max(5, _int("dl_opacity_played", DL_OPACITY_PLAYED_DEFAULT))),
        "opacity_unplayed": min(100, max(5, _int("dl_opacity_unplayed", DL_OPACITY_UNPLAYED_DEFAULT))),
        "color_played": str(cfg.get("dl_color_played") or DL_COLOR_PLAYED_DEFAULT),
        "color_unplayed": str(cfg.get("dl_color_unplayed") or DL_COLOR_UNPLAYED_DEFAULT),
        # ⚠ §8.145：这里**故意没有** `"offset_ms"` —— 歌词偏移是"本次会话内的临时校准"，
        # 不落盘（用户："这个不需要也不能持久化"）。所以：
        #   · 开窗一律从 0 开始（旧配置里的 `dl_offset_ms` 也读不到，等于自动失效）；
        #   · 设置页改任何别的项都会 `apply_style(desktop_lyric_style())` 重灌一遍样式，
        #     正因为这里没有这个键，**会话里手调的偏移不会被冲掉**（这正是要的效果）。
        "outline": bool(cfg.get("dl_outline", DL_OUTLINE_DEFAULT)),
        "outline_color": str(cfg.get("dl_outline_color") or DL_OUTLINE_COLOR_DEFAULT),
        # §8.141：描边粗细（px，0 = 不描边）
        "outline_width": min(DL_OUTLINE_WIDTH_MAX,
                             max(0, _int("dl_outline_width", DL_OUTLINE_WIDTH_DEFAULT))),
        "karaoke": bool(cfg.get("dl_karaoke", DL_KARAOKE_DEFAULT)),
        "vertical": bool(cfg.get("dl_vertical", DL_VERTICAL_DEFAULT)),      # §8.142 竖排
        "stagger": bool(cfg.get("dl_stagger", DL_STAGGER_DEFAULT)),         # §8.142 错位显示
        # §8.158（用户）：自动尺寸 —— 改字号时窗口按「3 行 × 16 汉字」跟着变
        "auto_size": bool(cfg.get("dl_auto_size", DL_AUTO_SIZE_DEFAULT)),
        # §8.187（用户）：显示行数（1~3）+ 歌词在窗口里的位置（center 居中 / top 居上·居右）
        "lines": min(DL_LINES_MAX, max(DL_LINES_MIN, _int("dl_lines", DL_LINES_DEFAULT))),
        "lyric_align": _lyric_align,
        # §8.147：`align` 现在的含义是"窗口在九宫格格子里的对位"（**不管**当前句在窗内哪，
        # 当前句一律居中）—— 见 `DL_ALIGN_DEFAULT` 上面的说明。
        "align": _align,
        "topmost": bool(cfg.get("dl_topmost", DL_TOPMOST_DEFAULT)),
        "pause_hide": bool(cfg.get("dl_pause_hide", DL_PAUSE_HIDE_DEFAULT)),
    }


def lrclib_enabled(cfg=None) -> bool:
    """「用 LRCLIB 歌词库兜底」开关（设置-歌词下载）。

    注意它只是**兜底源**：现有 lx 平台能取到歌词时根本不会碰它，所以关掉也不会让
    已有歌词变少，只会少一层"都没有时"的额外尝试。
    """
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("lrclib", LRCLIB_DEFAULT))
    except Exception:  # noqa: BLE001
        return LRCLIB_DEFAULT


def lyric_autofill_enabled(cfg=None) -> bool:
    """「自动补充下载歌词」开关（设置-歌词下载）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("lyric_autofill", LYRIC_AUTOFILL_DEFAULT))
    except Exception:  # noqa: BLE001
        return LYRIC_AUTOFILL_DEFAULT


# §8.259（用户 2026-11-08）：封面也要有"自动补充下载"开关，与歌词同款。
COVER_AUTOFILL_DEFAULT = True


def cover_autofill_enabled(cfg=None) -> bool:
    """「自动补充下载封面」开关（设置-歌词下载，与自动补词放在一起）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("cover_autofill", COVER_AUTOFILL_DEFAULT))
    except Exception:  # noqa: BLE001
        return COVER_AUTOFILL_DEFAULT


# ====================== 可视化（projectM）已移除（§2026-09-23） ======================
# 原来这里有一组可视化配置：`VISUALIZER_DEFAULT` / `VISUALIZER_PRESET_DEFAULT` 两个常量
# 与 `visualizer_enabled()` / `visualizer_preset()` 两个读取函数。
# 用户 §2026-09-23："可视化功能……对我来说现在是个鸡肋，找了几百个就没有能用的"
# → 整个功能（代码 + `libs/projectm`）已删除并备份到 `backup/可视化/`，
# 想恢复请按 `backup/可视化/说明文档.md` 的第 3 节回填（含这两个函数）。


def download_lyric_enabled(cfg=None) -> bool:
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("download_lyric", DOWNLOAD_LYRIC_DEFAULT))
    except Exception:  # noqa: BLE001
        return DOWNLOAD_LYRIC_DEFAULT


def download_lyric_translation(cfg=None) -> bool:
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("download_lyric_translation",
                                    DOWNLOAD_LYRIC_TRANSLATION_DEFAULT))
    except Exception:  # noqa: BLE001
        return DOWNLOAD_LYRIC_TRANSLATION_DEFAULT


def lyric_file_format(cfg=None) -> str:
    """歌词文件编码：'utf8'（默认，带 BOM）/ 'gbk'"""
    try:
        if cfg is None:
            cfg = av_load_config()
        v = str((cfg or {}).get("lyric_file_format", LYRIC_FILE_FORMAT_DEFAULT) or "").lower()
        return "gbk" if v == "gbk" else "utf8"
    except Exception:  # noqa: BLE001
        return LYRIC_FILE_FORMAT_DEFAULT


def download_pic_enabled(cfg=None) -> bool:
    """§2026-09-21：下载歌曲时是否顺带刮削封面（同名 .jpg）。默认开。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("download_pic", DOWNLOAD_PIC_DEFAULT))
    except Exception:  # noqa: BLE001
        return DOWNLOAD_PIC_DEFAULT


# ====================== 缓存保留策略 ======================
CACHE_RETENTION_DAYS_DEFAULT = 3               # 缓存保留天数
CACHE_RETENTION_LAUNCHES_DEFAULT = 3           # 缓存保留启动次数（"3 次启动后清除"）


def cache_retention_days(cfg=None) -> int:
    try:
        if cfg is None:
            cfg = av_load_config()
        d = int((cfg or {}).get("cache_retention_days", CACHE_RETENTION_DAYS_DEFAULT) or 0)
        return d if d > 0 else CACHE_RETENTION_DAYS_DEFAULT
    except Exception:  # noqa: BLE001
        return CACHE_RETENTION_DAYS_DEFAULT


def cache_retention_launches(cfg=None) -> int:
    try:
        if cfg is None:
            cfg = av_load_config()
        n = int((cfg or {}).get("cache_retention_launches",
                                CACHE_RETENTION_LAUNCHES_DEFAULT) or 0)
        return n if n > 0 else CACHE_RETENTION_LAUNCHES_DEFAULT
    except Exception:  # noqa: BLE001
        return CACHE_RETENTION_LAUNCHES_DEFAULT


CACHE_KEEP_FAVORITES_DEFAULT = True            # 收藏列表缓存永久保存 + 退出清理其余缓存


def cache_keep_favorites(cfg=None) -> bool:
    """§8.115（2026-09-23 用户）：收藏列表的缓存**永久保存**，退出时清理非收藏缓存。

    用户原话："收藏列表的文件缓存永久保存，在线音乐列表的缓存按现有策略实施
    （3天或3次启动未使用），退出软件时检查收藏列表文件名单，不在收藏列表中的缓存删除
    （包括音乐、歌词、封面）"。

    默认**开**；设为 false/0 则退回旧的纯"启动次数/天数"策略（收藏也不再豁免）。
    """
    try:
        if cfg is None:
            cfg = av_load_config()
        v = (cfg or {}).get("cache_keep_favorites", CACHE_KEEP_FAVORITES_DEFAULT)
        if isinstance(v, str):
            return v.strip().lower() not in ("", "0", "false", "no", "off")
        return bool(v)
    except Exception:  # noqa: BLE001
        return CACHE_KEEP_FAVORITES_DEFAULT


# ====================== 配置读写 ======================
_cfg_cache_key = None       # (mtime_ns, size)：外部改写文件后缓存自动失效
_cfg_cache = None
_cfg_broken = False         # 主/备都存在但都无法解析 → 禁止用空配置覆盖（AUD-006）
_cfg_main_bad = False       # 主文件解析失败、当前数据来自 .bak（保存时别拿坏文件覆盖备份）


def _parse_config_file(path):
    """读并解析一个配置文件；不可读/不是 dict 一律返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def av_load_config() -> dict:
    """配置读取（本项目的独立配置文件）。

    §2026-09-21 代码审查优化：加一层 `(mtime, size)` 缓存。这个文件里同时存着
    **全部本地列表**，体积随曲库增长；而一次用户操作可能经十余个 helper 调到这里
    多次（实测"在线下载一次"会读 6 次），每次都做"开文件 + 全量 JSON 解析"。
    外部改写文件（mtime/size 变化）时缓存自动失效，返回的始终是**副本**
    （调用方习惯"读出来改一改再存回去"，共享同一份会串味）。

    §2026-09-21 代码审查修复：主文件解析失败时**回退 `.bak`** —— 配合
    `av_save_config` 的原子写，做到"最坏也能退回上一次的配置"，而不是静默清空
    主题/下载目录/全部歌单。
    """
    global _cfg_cache_key, _cfg_cache, _cfg_broken, _cfg_main_bad
    try:
        if not os.path.exists(AV_CONFIG_FILE_PATH):
            _cfg_broken = False
            _cfg_main_bad = False
            return {}
        st = os.stat(AV_CONFIG_FILE_PATH)
        key = (st.st_mtime_ns, st.st_size)
        if _cfg_cache is not None and _cfg_cache_key == key:
            return dict(_cfg_cache)
        data = _parse_config_file(AV_CONFIG_FILE_PATH)
        _cfg_main_bad = data is None
        if data is None:
            data = _parse_config_file(AV_CONFIG_FILE_PATH + ".bak")
        if data is not None:
            _cfg_cache_key, _cfg_cache = key, data
            _cfg_broken = False
            return dict(data)
        _cfg_broken = True
    except Exception:  # noqa: BLE001
        pass
    return {}


def av_load_config_strict():
    """严格读取配置，用于“读-改-写”的写路径。

    返回 `{}` = 文件确实不存在（首次运行，可以安全新建）；
    返回 `None` = 文件存在但主文件与 `.bak` 都无法解析（**不要**拿空配置覆盖它）。
    """
    try:
        if not os.path.exists(AV_CONFIG_FILE_PATH):
            return {}
        data = _parse_config_file(AV_CONFIG_FILE_PATH)
        if data is None:
            data = _parse_config_file(AV_CONFIG_FILE_PATH + ".bak")
        return dict(data) if data is not None else None
    except Exception:  # noqa: BLE001
        return None


def av_save_config(config_dict: dict, force: bool = False) -> bool:
    """配置写入 —— **原子写**（临时文件 + `os.replace`），并保留一份 `.bak`。

    §2026-09-21 代码审查修复：原来是 `open(path, "w")` 直接覆盖目标文件。写失败、
    或进程在写一半被杀，就会留下**截断的 JSON**；而读取侧遇到解析失败会静默按空处理
    → 主题、下载目录、缓存策略、**全部本地列表**一起回到默认值，且没有任何提示。
    现在改成"先写 `.tmp` → 覆盖前留 `.bak` → 原子替换"：替换是原子的，
    要么是完整的新内容、要么还是旧的完整内容，**不会出现截断**。
    """
    global _cfg_cache_key, _cfg_cache, _cfg_broken, _cfg_main_bad
    path = AV_CONFIG_FILE_PATH
    # 读取侧发现主/备都解析失败时会把 _cfg_broken 置 True。此时调用方拿到的
    # 多半是 {} —— 再写回就会把主题、下载目录、全部歌单一起清掉；除非明确
    # 要求（恢复默认），否则拒写并留痕。（AUD-006）
    if not force and _cfg_broken:
        try:
            import utils
            utils.write_log("[配置] 主/备均损坏，已拒绝写入以免覆盖设置（可用“恢复默认”强制重建）")
        except Exception:  # noqa: BLE001
            pass
        return False
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(config_dict, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())            # 确保内容真的落盘再替换
        if os.path.exists(path) and not _cfg_main_bad:
            try:
                shutil.copyfile(path, path + ".bak")
            except Exception:  # noqa: BLE001
                pass
        os.replace(tmp, path)
        _cfg_cache_key, _cfg_cache = None, None     # 下次读走真实文件
        _cfg_broken = False
        _cfg_main_bad = False
        return True
    except Exception as e:  # noqa: BLE001
        # 写盘失败必须留痕：用户以为"设置已保存"、歌单已存，实际没有
        try:
            import utils
            utils.write_log(f"[配置] 写入失败：{str(e)[:140]}")
        except Exception:  # noqa: BLE001
            pass
        return False


# ====================== §8.162 Windows 播放防卡顿五件套 ======================
# 用户点名的 5 项 Win32 措施（实现见 `core/win_boost.py`）。这里只放**总开关**；
# 逐项的临时开关走环境变量（`AV_WIN_BOOST=0` 总关；`AV_WIN_BOOST_PRIO/POWER/TIMER/
# THREADS/AWAKE=0` 单项关），不占设置页（用户没要求 UI）。
#
# ⚠ 默认开的理由与代价：这一套是用户明确要求"对抗别的程序抢 CPU"。其中"整进程提权"
# 在 §8.90.9 里本来是**不建议**的（音频线程 Qt 已提到 15/14，提整进程只会让**界面**也去
# 压别人）。要退回就把这里设 False，或跑一次 `AV_WIN_BOOST_PRIO=0`。
WIN_BOOST_DEFAULT = True


def win_boost_enabled(cfg=None) -> bool:
    """§8.162：Windows 播放防卡顿五件套是否启用（默认开）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("win_boost", WIN_BOOST_DEFAULT))
    except Exception:  # noqa: BLE001
        return WIN_BOOST_DEFAULT


# ====================== §8.157 设置整体重置 ======================
# 用户（§8.157）："音频设置里，最下方增加一个重置设置按钮，把所有设置恢复为默认设置
# （不包括缓存、坏链接记录等重要信息）"。
#
# 做法：**把配置文件里"设置类"的键全删掉** —— 所有设置都是"读的时候 `cfg.get(k, 默认)`"，
# 删掉即回到默认，不必在这里把几十个默认值再抄一遍（抄一遍就多一处会走样的地方）。
#
# 为什么用"保留名单"而不是"设置名单"：用户要的是**所有**设置 —— 设置名单漏一个就是
# "悄悄没复位"（难查），保留名单漏一个只是"该删的没删"（看得见）。两种错的代价不对称。
SETTINGS_PRESERVE_KEYS = (
    "local_lists",     # 全部本地列表（歌单）本体 —— 本配置文件里最重的用户数据
    "eq_custom",       # §8.169 **用户自己存下来的 EQ 预设** —— 也是用户数据，不能顺手清掉
)
# 其余"重要信息"本来就不在这个配置文件里，重置天然碰不到，一并记在这儿备查：
#   · 在线收藏          → online_favorites.json
#   · 封面/歌词记忆      → cover_memory.json
#   · 直链 / 整首音频缓存 → lx_url_cache.json / lx_audio_cache.json / lx_audio_cache/
#   · 歌词搜索缓存       → lyric_search_cache.json
#   · 音源坏链接记录     → tools/lx-source-bridge/sources/_priority.json（桥接侧写）
#   · 音源初次评测       → tools/lx-source-bridge/sources/_rank.json
# ⚠ 将来若有"用户数据"要存进 `TingXue_Config.json`，**必须**加进上面这个元组，
#   否则会被重置顺手丢掉（`_probe_settings_reset.py` 会盯着这条）。


def reset_settings() -> dict:
    """§8.157：把**全部设置项**恢复默认，返回重置后写盘的配置（只剩保留名单里的）。

    ⚠ 写盘走 `av_save_config()`：它会把**重置前**的整份配置留成 `.bak` —— 误点了还有得救。

    注意"删键"只解决了**落盘**那一半。窗口尺寸/位置这类项在退出时会被当时的真实值**写回去**
    （`shell.save_state()` / `FramelessDialog._save_geometry()`），所以调用方还得把活着的
    窗口也摆回默认，否则等于没重置（见 `SettingsDialog._on_reset_settings`）。
    """
    cfg = av_load_config()
    keep = {k: v for k, v in cfg.items() if k in SETTINGS_PRESERVE_KEYS}
    av_save_config(keep, force=True)   # 用户显式重置：允许覆盖损坏的主/备配置
    return keep


# ====================== 在线音乐「搜索联想」 ======================
# 2026-11-23（用户）：搜索历史已删除（点击搜索框不再弹层，避免抢走双击的第二次点击）。
# 保留下来的只有"打字 → 平台建议词"这一路，这里只管下拉一次显示几条。
ONLINE_SEARCH_TIP_SHOW = 5          # 联想下拉一次最多显示几条


# ====================== §8.169 均衡器（EQ） ======================
# 用户（§8.169）："做EQ等特效，入口在主界面，增加一个按钮「EQ」，在播放器窗口左上、
# 歌名行左侧（前面说过的预留位置，就在「词」按钮的**对称位**）；加入常用的几个预设场景，
# 默认为全归0，设置eq开关。" 追问后选定：**10 段 + 更多预设 + 自定义保存**。
#
# 载体是 mpv 的 `af`（libavfilter 的 `equalizer`）：一段一个滤镜，
#   31/62/125/250/500/1k/2k/4k/8k/16k，`t=o w=1`（倍频程带宽 —— 10 段 EQ 的通行做法，
#   各段刚好首尾相接、不平不叠）。
#
# ⚠ **只在 mpv 后端生效**：Qt 的 `QMediaPlayer` 没有任何 EQ 能力（用户已知晓并接受）。
#   `AudioEngine.eq_supported()` 返回 False，UI 据此把按钮置灰并给提示 ——
#   不做"点了没反应"这种哑巴交互。
EQ_ENABLED_DEFAULT = False
EQ_BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_GAIN_MIN = -12.0
EQ_GAIN_MAX = 12.0
EQ_FLAT = (0.0,) * len(EQ_BANDS)
# §8.202（用户）："EQ内增加左右声道平衡滑块" —— 落 mpv 的 `balance` 属性：
# −1 = 全左、0 = 居中、+1 = 全右。Qt 后端没有这个能力（见 `AudioEngine.set_balance`）。
EQ_BALANCE_MIN = -1.0
EQ_BALANCE_MAX = 1.0
EQ_BALANCE_DEFAULT = 0.0

# 常用预设。
#
# §8.182（用户）："我的EQ大部分预设差不多，都是高低音增强，中频衰减，去网上找些大软件的
# 经典预设，参考一下。" —— 旧那批确实是清一色"两头翘"（低提+中衰+高提），风格区分度很低。
# 现改为 **iTunes / Apple Music 那套 10 段经典预设的公开数值**：它的频点正是
# **32/64/125/250/500/1k/2k/4k/8k/16k**，与我们的 `EQ_BANDS`（31…16k）**一一对应**，
# 所以**一个都不用插值**（这正是选它、而不是 Winamp/AIMP 的原因 —— 后者频点是
# 60/170/310/600/1k/3k/6k/12k/14k/16k，硬套得靠猜）。里面风格差异也真的大：
# 人声/语音/休闲是**中频凸**、深沉/小喇叭是**低提+高切**、低音衰减/高音衰减是纯衰减……
#
# ⚠ 出处与保留意见（别把这段当"Apple 官方认证"）：数值取自公开的 iTunes 预设表
# （日本乐迷整理的 29 项，其中 24~29 明显是网友自制、已剔除）。**Apple 官方文档只列预设名、
# 不公布分贝值**，所以无法逐位比对官方实现；名称那部分已用多份 App Store 应用说明交叉核对过。
# 另：该表里第 8 项叫 "Fine"，不在任何一份标准名单里（标准集是 …Hip-Hop/Jazz/Latin/…），
# 判为孤例，**不收**。
#
# 数值都落在 ±12dB 内（最大 +7.8 / 最小 −5.8），一位小数 —— 正好是 `eq_chain` 的 `%.1f` 输出精度。
# 「默认」放第一位（§8.183 用户要求：原名「平坦」改叫「默认」，且开面板时默认就选中它）：
# 它就是全 0（=等于没开），也就是用户要的默认值。
# 顺序按"用途分组"排（低频向 → 中频/人声向 → 高频向 → 风格），下拉里好找。
EQ_PRESETS = {
    "默认":     (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),          # Flat
    # ---- 低频方向 ----
    "低音增强": (5.8, 4.5, 3.8, 2.8, 1.2, 0.0, 0.0, 0.0, 0.0, 0.0),          # Bass Booster
    "深沉":     (4.8, 3.5, 1.8, 1.2, 3.0, 2.8, 1.5, -1.8, -3.2, -4.2),       # Deep
    "小喇叭":   (5.5, 4.2, 3.8, 2.8, 1.5, 0.0, -1.0, -2.5, -3.0, -4.0),      # Small Speakers
    "低音衰减": (-5.8, -4.5, -3.8, -2.8, -1.2, 0.0, 0.0, 0.0, 0.0, 0.0),     # Bass Reducer
    # ---- 中频 / 人声方向 ----
    "人声":     (0.0, 0.0, -4.8, 2.5, 5.0, 5.0, 2.5, 2.5, 0.0, -2.5),        # Vocal Booster
    "语音":     (-3.5, -0.5, 0.0, 0.5, 3.5, 4.5, 4.8, 4.2, 2.5, 0.0),        # Spoken Word
    "休闲":     (-2.5, -1.2, -0.5, 1.6, 4.0, 2.8, 0.0, -1.2, 1.8, 1.2),      # Lounge
    # ---- 高频方向 ----
    "高音增强": (0.0, 0.0, 0.0, 0.0, 0.0, 1.2, 2.8, 3.8, 4.2, 5.5),          # Treble Booster
    "高音衰减": (0.0, 0.0, 0.0, 0.0, 0.0, -1.0, -2.2, -3.5, -4.2, -5.2),     # Treble Reducer
    "齿音抑制": (-1.0, -1.0, -1.0, -1.0, -1.0, 0.0, -2.0, -4.0, -5.0, -5.0), # 本项目自加（不在 iTunes 表里）
    # ---- 风格 ----
    "流行":     (0.0, 0.0, 0.0, 2.5, 5.0, 5.0, 0.0, 2.5, -2.5, -2.5),        # Pop
    "摇滚":     (5.0, 4.0, 3.0, 1.5, -0.5, -1.0, 0.8, 2.5, 3.5, 4.5),        # Rock
    "古典":     (4.5, 4.0, 3.0, 2.5, -1.8, -1.8, 0.0, 2.5, 3.5, 4.0),        # Classical
    "爵士":     (0.0, 2.5, 2.5, 2.5, -2.5, -2.5, 0.0, 2.5, 5.0, 5.0),        # Jazz
    "舞曲":     (0.0, 2.5, 7.8, 0.0, 2.5, 5.0, 7.8, 2.5, 2.5, 0.0),          # Dance
    "电子":     (4.0, 3.5, 1.5, 0.0, -1.8, 2.0, 0.8, 1.2, 4.0, 4.5),         # Electronic
    "嘻哈":     (5.0, 4.0, 1.0, 2.5, -1.0, -1.0, 1.0, -0.5, 2.0, 2.8),       # Hip-Hop
    "R&B":      (2.8, 7.0, 5.8, 1.5, -1.8, -1.0, 2.0, 2.8, 3.0, 4.0),        # R&B
    "雷鬼":     (4.5, 3.0, 0.0, 0.0, -1.5, -1.5, -1.5, 0.0, 3.0, 4.5),       # Reggae
    "声学":     (5.5, 5.2, 4.0, 1.0, 2.0, 1.5, 3.5, 4.2, 3.5, 2.2),          # Acoustic
    "钢琴":     (3.0, 2.0, 0.0, 2.5, 3.0, 1.5, 3.5, 4.5, 3.0, 3.5),          # Piano
    "响亮":     (6.0, 4.0, 0.0, 0.0, -1.8, 0.0, -1.0, -4.8, 4.0, 1.0),       # Loudness
}
PRESET_ORDER = list(EQ_PRESETS.keys())   # 界面按这个顺序摆（「默认」在最前）


def _clamp_gains(vals):
    """任何来源的增益都过这道闸：定长 10、数值、钳到 ±12。坏数据不许进滤镜串。"""
    out = []
    for i in range(len(EQ_BANDS)):
        try:
            v = float(vals[i]) if vals and i < len(vals) else 0.0
        except Exception:  # noqa: BLE001
            v = 0.0
        out.append(max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, v)))
    return out


def eq_enabled(cfg=None) -> bool:
    """EQ 总开关（默认关 —— 用户："默认为全归0"）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("eq_enabled", EQ_ENABLED_DEFAULT))
    except Exception:  # noqa: BLE001
        return EQ_ENABLED_DEFAULT


def eq_gains(cfg=None) -> list:
    """当前 10 段增益（定长、已钳位）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return _clamp_gains((cfg or {}).get("eq_gains"))
    except Exception:  # noqa: BLE001
        return list(EQ_FLAT)


def eq_preset(cfg=None) -> str:
    """当前预设名；不在预设表里（=用户自己调的）返回空串。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        name = str((cfg or {}).get("eq_preset") or "")
        return name if name in EQ_PRESETS else ""
    except Exception:  # noqa: BLE001
        return ""


def eq_custom_presets(cfg=None) -> dict:
    """用户自定义预设 {名字: [10 个增益]}。坏数据一律丢掉，不让它污染界面。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        raw = (cfg or {}).get("eq_custom")
        if not isinstance(raw, dict):
            return {}
        return {str(k): _clamp_gains(v) for k, v in raw.items() if str(k).strip()}
    except Exception:  # noqa: BLE001
        return {}


def save_eq(enabled=None, gains=None, preset=None, custom=None, balance=None) -> dict:
    """一次落盘写完 EQ 相关的项（**只传要改的**，其余原样保留）。

    为什么要"一次写"：`av_save_config` 要整份读写 + fsync，调 4 次就闪 4 次；
    而拖推子这种高频操作更不能每次都落盘（UI 侧是"松手才存"）。
    """
    cfg = av_load_config()
    if enabled is not None:
        cfg["eq_enabled"] = bool(enabled)
    if gains is not None:
        cfg["eq_gains"] = _clamp_gains(gains)
    if preset is not None:
        cfg["eq_preset"] = str(preset or "")
    if custom is not None:
        cfg["eq_custom"] = {str(k): _clamp_gains(v) for k, v in custom.items()}
    if balance is not None:
        cfg["eq_balance"] = _clamp_balance(balance)
    av_save_config(cfg)
    return cfg


def _clamp_balance(v) -> float:
    try:
        return max(EQ_BALANCE_MIN, min(EQ_BALANCE_MAX, float(v)))
    except Exception:  # noqa: BLE001
        return EQ_BALANCE_DEFAULT


def eq_balance(cfg=None) -> float:
    """§8.202：左右声道平衡（−1 全左 … +1 全右，默认 0 = 居中）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return _clamp_balance((cfg or {}).get("eq_balance", EQ_BALANCE_DEFAULT))
    except Exception:  # noqa: BLE001
        return EQ_BALANCE_DEFAULT


def eq_chain(gains) -> str:
    """把 10 段增益编成 mpv 的 `af` 滤镜串；**全 0 返回空串**（=不挂滤镜）。

    空串这条很重要：全 0 的 10 个 `equalizer` 虽然听感上等于没接，但白白让音频多走
    10 级滤波（多一层浮点运算、也给排查添噪音）。所以"等于没开就别挂"。
    """
    g = _clamp_gains(gains)
    if not any(abs(v) > 0.01 for v in g):
        return ""
    return ",".join("equalizer=f=%d:t=o:w=1:g=%.1f" % (f, v)
                    for f, v in zip(EQ_BANDS, g))



# ====================== §8.170 音量均衡 / 起播淡入 / 流缓存落盘 ======================
# 用户："改进体验的，比如音量均衡、起播淡入，cache-on-disk 先实施。"
# 三条都用 mpv 原生能力，**都不需要 UI**（先走配置项 + 环境变量，设置页以后再加）。
#
# ① 音量均衡 —— 两种模式，默认 **off**（保守：不改动现有听感）：
#      · "replaygain"：读文件里的 ReplayGain 标签（`replaygain=track` + `clip` 防削波）。
#        **只改增益、不动动态**，音质最干净；但**没标签的歌无效**（中文 MP3 大多没标签）。
#      · "dynamic"   ：挂 `dynaudnorm` 实时归一。**不需要标签、一定生效**，
#        代价是轻微压缩动态 —— 商用播放器说的"音量均衡"通常就是它。
#    ⚠ **默认必须 off**：归一化会改变听感，不能悄悄替用户决定。
NORMALIZE_DEFAULT = "off"
NORMALIZE_MODES = ("off", "replaygain", "dynamic")

# ② 起播淡入 —— `afade`（默认 80ms，`0` = 关）。
#    每次 `loadfile`（=起播/换歌）滤镜链都从流时间 0 开始，所以**每首歌都会淡入**。
#    ⚠ 它是"流时间 0 处"的淡入：**中途 seek 不会重来**（要每次 seek 都淡入，得在 seek 后
#      重新下发 `af` 并算新位置 —— 会引入时序问题，先不做，记在这儿备查）。
FADE_IN_DEFAULT = 0.08
FADE_IN_MAX = 1.0


def normalize_mode(cfg=None) -> str:
    try:
        if cfg is None:
            cfg = av_load_config()
        v = str((cfg or {}).get("normalize", NORMALIZE_DEFAULT) or "").strip().lower()
        return v if v in NORMALIZE_MODES else NORMALIZE_DEFAULT
    except Exception:  # noqa: BLE001
        return NORMALIZE_DEFAULT


def fade_in_sec(cfg=None) -> float:
    try:
        if cfg is None:
            cfg = av_load_config()
        v = float((cfg or {}).get("fade_in_sec", FADE_IN_DEFAULT))
        return max(0.0, min(FADE_IN_MAX, v))
    except Exception:  # noqa: BLE001
        return FADE_IN_DEFAULT


def stream_cache_on_disk(cfg=None) -> bool:
    """§8.170 网络流缓存落盘（默认**开**：只对网络流生效，本地文件不受影响）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("stream_cache_disk", True))
    except Exception:  # noqa: BLE001
        return True


def stream_cache_dir() -> str:
    """流缓存落盘目录（在持久化目录下；mpv 自己清理临时文件）。"""
    try:
        base = AV_PERSIST_DIR
    except Exception:  # noqa: BLE001
        base = os.path.dirname(AV_CONFIG_FILE_PATH)
    try:
        d = os.path.join(base, "stream_cache")
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:  # noqa: BLE001
        return base


def save_audio_opts(normalize=None, fade_in=None, cache_disk=None) -> dict:
    """一次落盘写完这三项（**只传要改的**）。UI 以后接上来也用这个。"""
    cfg = av_load_config()
    if normalize is not None:
        nm = str(normalize).strip().lower()
        cfg["normalize"] = nm if nm in NORMALIZE_MODES else NORMALIZE_DEFAULT
    if fade_in is not None:
        try:
            cfg["fade_in_sec"] = max(0.0, min(FADE_IN_MAX, float(fade_in)))
        except Exception:  # noqa: BLE001
            cfg["fade_in_sec"] = FADE_IN_DEFAULT
    if cache_disk is not None:
        cfg["stream_cache_disk"] = bool(cache_disk)
    av_save_config(cfg)
    return cfg


# ====================== §8.202 总音量 / 外观字体 ======================
# 用户："音量大小不能持久化"。以前总音量只活在 `Playlist.audio_volume` 里，
# 一关程序就回 100 —— 这里给它一个落盘位，启动时读回来铺到滑块和引擎上。
PLAYER_VOLUME_DEFAULT = 100


def player_volume(cfg=None) -> int:
    try:
        if cfg is None:
            cfg = av_load_config()
        v = int(float((cfg or {}).get("player_volume", PLAYER_VOLUME_DEFAULT)))
        return max(0, min(100, v))
    except Exception:  # noqa: BLE001
        return PLAYER_VOLUME_DEFAULT


def save_player_volume(v) -> dict:
    cfg = av_load_config()
    try:
        v = max(0, min(100, int(v)))
    except Exception:  # noqa: BLE001
        v = PLAYER_VOLUME_DEFAULT
    cfg["player_volume"] = v
    av_save_config(cfg)
    return cfg


# §8.207 音乐剪辑的导出目录（独立版存在 mw.app_config 里，听雪统一走配置文件）。
# 默认与在线下载目录一致：用户平时下歌就落在那儿，剪完导到隔壁最不意外。
def editor_output_dir(cfg=None) -> str:
    """剪辑导出目录（可被配置覆盖）"""
    try:
        if cfg is None:
            cfg = av_load_config()
        d = (cfg or {}).get("editor_output_dir") or ""
        return d or audio_download_dir(cfg)
    except Exception:  # noqa: BLE001
        return AUDIO_DOWNLOAD_DIR


def save_editor_output_dir(d) -> dict:
    cfg = av_load_config()
    cfg["editor_output_dir"] = str(d or "")
    av_save_config(cfg)
    return cfg


# §8.205 主题默认值（用户："默认设置为黑夜主题"）。
# 配置文件里没有 `dark_mode` 键时按黑夜启动；已有显式值（用户自己选过白天）继续尊重。
DARK_MODE_DEFAULT = True

# 外观字体：空字符串 = 跟随系统默认字体；字号单位是 px（与项目 QSS 口径一致）。
# `ui/ui_font.py` 以 12px 为 QSS 原始字号基线等比缩放各窗口字号与列表行高。
# §8.259（用户 2026-11-08）：默认字号 12 → **14**（"原 12 有些小了"）。
UI_FONT_FAMILY_DEFAULT = ""
UI_FONT_SIZE_DEFAULT = 14
UI_FONT_SIZE_MIN = 9
UI_FONT_SIZE_MAX = 22


def ui_font_family(cfg=None) -> str:
    try:
        if cfg is None:
            cfg = av_load_config()
        return str((cfg or {}).get("ui_font_family", UI_FONT_FAMILY_DEFAULT) or "")
    except Exception:  # noqa: BLE001
        return UI_FONT_FAMILY_DEFAULT


def ui_font_size(cfg=None) -> int:
    try:
        if cfg is None:
            cfg = av_load_config()
        v = int(float((cfg or {}).get("ui_font_size", UI_FONT_SIZE_DEFAULT)))
        return max(UI_FONT_SIZE_MIN, min(UI_FONT_SIZE_MAX, v))
    except Exception:  # noqa: BLE001
        return UI_FONT_SIZE_DEFAULT


def save_ui_font(family=None, size=None) -> dict:
    """一次落盘写完字体两项（**只改传了的**）。"""
    cfg = av_load_config()
    if family is not None:
        cfg["ui_font_family"] = str(family or "")
    if size is not None:
        try:
            s = int(float(size))
        except Exception:  # noqa: BLE001
            s = UI_FONT_SIZE_DEFAULT
        cfg["ui_font_size"] = max(UI_FONT_SIZE_MIN, min(UI_FONT_SIZE_MAX, s))
    av_save_config(cfg)
    return cfg


def audio_chain(gains=None, with_eq=None, cfg=None, balance=None) -> str:
    """§8.170/§8.202：把 **动态归一 + 均衡 + 声道平衡 + 起播淡入** 编成**同一条** `af` 串。

    ⚠ **为什么必须合成一条**：`af` 是**一个**属性 —— EQ 设一次、淡入再设一次，
    后设的会把先设的**整条覆盖掉**（表现是"开了 EQ 就没有淡入"，这种最难查）。
    所以拼装只在**这一处**，`MpvEngine.apply_filters()` 只下发这一条。

    顺序：**动态归一 → 均衡 → 平衡 → 淡入**（先定电平、再调音色、调像位、最后淡入收尾）。
    ReplayGain 不在这里 —— 它走 mpv 自己的 `replaygain` 属性（读文件标签）。

    §8.202 声道平衡走 `stereotools` 滤镜的 `balance_out`（`−1` 全左 / `+1` 全右），
    **不能**用 mpv 的 `balance` 属性：实测本机的 `libmpv-2.dll` 根本没有这个属性
    （`mpv_set_property_string` 返回 **−8 property not found**，静默丢弃 ⇒ "拖了没反应"）。
    前面加 `aformat=channel_layouts=stereo` 是为了保证 `stereotools` 拿到的一定是双声道
    （单声道/多声道源会先被上/下混为立体声；`balance` 本来也只对双声道有意义）。
    `balance` 为 0（居中）时**一个滤镜都不加** —— 默认行为零改动。
    """
    if cfg is None:
        cfg = av_load_config()
    parts = []
    if normalize_mode(cfg) == "dynamic":
        parts.append("dynaudnorm")
    if with_eq is None:
        with_eq = eq_enabled(cfg)
    if with_eq:
        _eq = eq_chain(eq_gains(cfg) if gains is None else gains)
        if _eq:
            parts.append(_eq)
    if balance is None:
        balance = eq_balance(cfg)
    try:
        _bal = max(EQ_BALANCE_MIN, min(EQ_BALANCE_MAX, float(balance)))
    except Exception:  # noqa: BLE001
        _bal = EQ_BALANCE_DEFAULT
    if abs(_bal) >= 0.005:                      # 小于 0.5% 视为居中（别为抖动挂滤镜）
        parts.append("aformat=channel_layouts=stereo,stereotools=balance_out=%.3f" % _bal)
    _d = fade_in_sec(cfg)
    if _d > 0:
        parts.append("afade=t=in:st=0:d=%.3f" % _d)
    return ",".join(parts)


# ====================== 主题色 ======================
# 主播放器面板沿用原来的"分区色"体系：单分区用 A 的天蓝
ZONE_COLORS = {"A": "#4FC3F7"}

ACCENT = "#4FC3F7"

# ====================== 窗口最小尺寸 ======================
# 单个窗口最小尺寸。主窗现在只有 380 宽，控件行按此宽度做过紧凑化；
# 最小宽不能再大到 320 以上，否则用户无法把窗口拉得比默认更小。
WIN_MIN_W = 300
WIN_MIN_H = 160

# ---- 2.0 MainShell 的尺寸（M2）----
# 侧栏 6 项（在线音乐 / 我的列表 / 歌单 / 排行榜 / 歌手 / 本地与下载），
# 底部播放条按用户口径 **120px**（"无需太省"，播放/暂停按钮额外加大）。
UI_MAIN_W = 1100
UI_MAIN_H = 770
# 几何版本（用户 2026-11-08 第 1 条："默认尺寸加大"；2026-11-09 回调到 1100×770）：
# 默认尺寸变化时 +1，旧存档的 Full 几何作废一次，否则用户会一直停在旧默认尺寸上。
# §8.270：上一次 rev=3 的首次启动把窗口按"当时的手动尺寸 900×765"存了档，
# rev 随之写成 3 —— 之后再启动就一直是 900×765。这里再 +1，强制回到 1100×770 一次。
UI_GEOM_REV = 5
UI_SIDEBAR_W = 184
UI_PLAYER_BAR_H = 120

# ---- 2.0 界面模式（M5）----
# 2026-11-22（用户）：删除紧凑模式，只保留 Full（完整主壳）/ Mini（320×92 迷你条）。
# 旧配置里的 "compact" 会由 ui_mode() 自动回落为 full。
UI_MODES = ("full", "mini")
UI_MODE_DEFAULT = "full"
UI_MINI_W = 320
UI_MINI_H = 92
# 迷你窗四边吸附阈值（用户口径：<12px 贴边）
UI_SNAP_PX = 12
# Full 最小尺寸（方案 §3 尺寸契约：再小建议切小窗）
UI_FULL_MIN_W = 900
UI_FULL_MIN_H = 620


def ui_full_size(avail_w=None, avail_h=None, margin=24):
    """完整模式窗口该用多大（Qt 逻辑像素）。

    2026-11-21（用户）：1080P 笔记本开 150% / 175% 缩放时，逻辑可用高度只有
    ~690 / ~590，固定 1100×770 会超出屏幕底部（播放条被裁掉）。这里按当前
    屏幕的可用区域收缩并留 `margin`，但绝不超过设计默认尺寸。
    """
    try:
        aw, ah = int(avail_w), int(avail_h)
    except (TypeError, ValueError):
        return UI_MAIN_W, UI_MAIN_H
    if aw <= 0 or ah <= 0:
        return UI_MAIN_W, UI_MAIN_H
    w = min(UI_MAIN_W, max(360, aw - int(margin)))
    h = min(UI_MAIN_H, max(300, ah - int(margin)))
    return int(w), int(h)


# ---- 任务栏歌词三态（2026-11-22 用户）----
TASKBAR_LYRIC_MODES = ("minimized", "always", "off")
TASKBAR_LYRIC_MODE_LABELS = {
    "minimized": "最小化时打开任务栏歌词",
    "always": "打开任务栏歌词",
    "off": "关闭",
}
TASKBAR_LYRIC_MODE_DEFAULT = "minimized"


def taskbar_lyric_mode(cfg=None) -> str:
    """任务栏歌词模式：minimized / always / off（默认最小化时打开）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
    except Exception:  # noqa: BLE001
        cfg = {}
    mode = str((cfg or {}).get("taskbar_lyric_mode") or "")
    if mode in TASKBAR_LYRIC_MODES:
        return mode
    # 兼容旧版布尔键：开 → 始终打开；关（旧默认）→ 新的默认"最小化时打开"
    if "taskbar_lyric" in (cfg or {}):
        return ("always" if bool(cfg.get("taskbar_lyric"))
                else TASKBAR_LYRIC_MODE_DEFAULT)
    return TASKBAR_LYRIC_MODE_DEFAULT


def ui_mode(cfg=None) -> str:
    """上次退出时的界面模式（未知值一律回落 full）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        m = str((cfg or {}).get("ui2_mode", UI_MODE_DEFAULT) or "")
        return m if m in UI_MODES else UI_MODE_DEFAULT
    except Exception:  # noqa: BLE001
        return UI_MODE_DEFAULT


def save_ui_mode(mode) -> str:
    m = str(mode or "")
    if m not in UI_MODES:
        m = UI_MODE_DEFAULT
    cfg = av_load_config()
    cfg["ui2_mode"] = m
    av_save_config(cfg)
    return m


# ---- 2.0 主题预设 / 自定义强调色 / 封面取色（M5）----
# 预设 id 与 `core/theme.PRESETS` 一致；config 不 import core.theme（避免循环），
# 这里只做白名单校验。
THEME_PRESETS = ("blue", "green", "orange", "violet", "gray")
THEME_PRESET_DEFAULT = "blue"


def theme_preset(cfg=None) -> str:
    try:
        if cfg is None:
            cfg = av_load_config()
        p = str((cfg or {}).get("ui2_theme_preset", THEME_PRESET_DEFAULT) or "")
        return p if p in THEME_PRESETS else THEME_PRESET_DEFAULT
    except Exception:  # noqa: BLE001
        return THEME_PRESET_DEFAULT


def save_theme_preset(preset) -> str:
    p = str(preset or "")
    if p not in THEME_PRESETS:
        p = THEME_PRESET_DEFAULT
    cfg = av_load_config()
    cfg["ui2_theme_preset"] = p
    av_save_config(cfg)
    return p


def theme_accent(cfg=None) -> str:
    """自定义强调色；空串 = 跟随预设。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return str((cfg or {}).get("ui2_theme_accent", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def save_theme_accent(color) -> str:
    """传空串 = 清除自定义色（恢复跟随预设）。"""
    color = str(color or "").strip()
    cfg = av_load_config()
    if color:
        cfg["ui2_theme_accent"] = color
    else:
        cfg.pop("ui2_theme_accent", None)
    av_save_config(cfg)
    return color


def cover_tint(cfg=None) -> bool:
    """播放条封面取色开关（默认开）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("ui2_cover_tint", True))
    except Exception:  # noqa: BLE001
        return True


def save_cover_tint(on) -> bool:
    on = bool(on)
    cfg = av_load_config()
    cfg["ui2_cover_tint"] = on
    av_save_config(cfg)
    return on


# ---- 2.0 主界面背景（2026-11-10 用户）----
# 背景图片默认开启：四平台歌单封面轮流做模糊底；关闭后用下面的背景色兜底。
BG_IMAGE_DEFAULT = True
BG_COLOR_LIGHT = "#FCFCFE"
BG_COLOR_DARK = "#202022"


def bg_image_enabled(cfg=None) -> bool:
    """主界面背景图片开关（默认开）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        return bool((cfg or {}).get("ui2_bg_image", BG_IMAGE_DEFAULT))
    except Exception:  # noqa: BLE001
        return BG_IMAGE_DEFAULT


def save_bg_image_enabled(on) -> bool:
    on = bool(on)
    cfg = av_load_config()
    cfg["ui2_bg_image"] = on
    av_save_config(cfg)
    return on


def _bg_hex(color, default):
    t = str(color or "").strip()
    if len(t) == 7 and t.startswith("#"):
        try:
            int(t[1:], 16)
            return t.lower()
        except ValueError:
            pass
    return default


def bg_color(dark=True, cfg=None) -> str:
    """白天/黑夜两套背景色（兜底）。返回 `#RRGGBB`。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        key = "ui2_bg_color_dark" if dark else "ui2_bg_color_light"
        default = BG_COLOR_DARK if dark else BG_COLOR_LIGHT
        return _bg_hex((cfg or {}).get(key, default), default)
    except Exception:  # noqa: BLE001
        return BG_COLOR_DARK if dark else BG_COLOR_LIGHT


def bg_color_custom(dark=True, cfg=None) -> str:
    """用户**显式设置过**的背景色；没设置过返回空串（空串 = 跟随主题染色）。"""
    try:
        if cfg is None:
            cfg = av_load_config()
        key = "ui2_bg_color_dark" if dark else "ui2_bg_color_light"
        return _bg_hex((cfg or {}).get(key, ""), "")
    except Exception:  # noqa: BLE001
        return ""


def clear_bg_color(dark=True) -> str:
    """删掉自定义背景色，恢复"跟随主题"（默认色 + 强调色染色）。"""
    cfg = av_load_config()
    cfg.pop("ui2_bg_color_dark" if dark else "ui2_bg_color_light", None)
    av_save_config(cfg)
    return ""


def save_bg_color(dark, color) -> str:
    default = BG_COLOR_DARK if dark else BG_COLOR_LIGHT
    v = _bg_hex(color, default)
    cfg = av_load_config()
    cfg["ui2_bg_color_dark" if dark else "ui2_bg_color_light"] = v
    av_save_config(cfg)
    return v


# ====================== 统一按钮样式（§2026-09-21 用户第 4 条） ======================
# 用户原话："所有按钮使用同一样式，如图（白天），黑夜使用深色底浅色字；包括但不限于
# 在线音乐窗口右上角的X，搜索列表下方的页码按钮，搜索按钮，列表、在线音乐按钮，
# 添加音乐按钮，添加、移除、清空按钮，设置里的几个按钮等等等等，其实设置按钮就很好，
# 都向它看齐。还有两个清理缓存的红色字体边框别动，配色可以符合白天黑夜模式。"
#
# 配方就是主窗口标题栏那个「设置」按钮（原 `#tileTitleBtn`）：**透明底 + 一圈细边 +
# 当前主题的文字色**，悬停叠一层半透明灰，选中/正在生效时改主色实心 + 白字。
#   · 白天 → 透出浅色窗口 = 浅色底 + 深色字（描边 #dcdcdc、字 #333333）；
#   · 黑夜 → 透出深色窗口 = 深色底 + 浅色字（描边 #3c3c3c、字 #e0e0e0）。
# 悬停那层特意用 `rgba(128,128,128,·)`：中灰半透明在两种底色上都成立，省掉两套色值，
# 也不会像 `rgba(0,0,0,·)` 那样在深色底上"越悬停越黑"。
#
# 为什么要做成函数：全项目有 4 处各写各的 QSS —— 应用级 `GLOBAL_QSS`/`DARK_QSS`、
# 三个面板各自的 `_apply_theme`、对话框的 `_build_dialog_qss`。它们各写一份正是
# "按钮样式到处不一样"的根源，所以色值只在这里定义一次，其余地方来取。
BTN_ON_LIGHT = "#1565C0"        # 浅色主题下"选中/生效"的实心色（#4FC3F7 配白字对比度不够）
BTN_ON_DARK = ACCENT            # 深色主题下可以直接用主色


def _runtime_accent_hex(dark: bool) -> str:
    """当前主题强调色（延迟导入 `core.theme`，避免 config ↔ theme 循环）。"""
    try:
        try:
            import theme as _theme
        except ImportError:  # pragma: no cover
            from core import theme as _theme
        return str(_theme.runtime_accent(bool(dark)))
    except Exception:  # noqa: BLE001
        return ACCENT if dark else BTN_ON_LIGHT


def button_palette(dark: bool) -> dict:
    """统一按钮的色值表（各窗口/对话框的 QSS 都从这里取）。

    §8.262：`btn_on`（选中/生效的实心色）改为跟随**运行时强调色**；
    默认蓝与旧值逐字相同，自定义/预设色会整体换色。
    """
    from PySide6.QtGui import QColor
    acc = QColor(_runtime_accent_hex(bool(dark)))
    if not acc.isValid():
        acc = QColor(BTN_ON_LIGHT if not dark else ACCENT)
    if not dark and acc.lightness() > 170:
        acc = acc.darker(150)          # 浅色主题下过亮的自定义色压深，保证白字对比度
    on_fg = "#202020" if acc.lightness() > 178 else "#ffffff"
    if dark:
        return {"btn_fg": "#e0e0e0", "btn_border": "#3c3c3c",
                "btn_hover": "rgba(128,128,128,0.22)",
                "btn_pressed": "rgba(128,128,128,0.34)",
                "btn_on": acc.name(), "btn_on_fg": on_fg,
                "btn_off_fg": "#6f6f6f", "btn_off_border": "#454545",
                # 破坏性操作（清理缓存）：橙红描边 + 同色字，随主题调一档保证对比度
                "danger_fg": "#FF8A65", "danger_border": "#FF8A65",
                "danger_hover": "rgba(255,138,101,0.18)"}
    return {"btn_fg": "#333333", "btn_border": "#dcdcdc",
            "btn_hover": "rgba(128,128,128,0.18)",
            "btn_pressed": "rgba(128,128,128,0.30)",
            "btn_on": acc.name(), "btn_on_fg": on_fg,
            "btn_off_fg": "#a8a8a8", "btn_off_border": "#e6e6e6",
            "danger_fg": "#E64A19", "danger_border": "#E64A19",
            "danger_hover": "rgba(230,74,25,0.14)"}


def button_qss(dark: bool, pad: str = "8px 12px") -> str:
    """统一按钮的 QSS 片段（`QPushButton`；`pad` 让各处保留自己的内边距，免得改样式顺带改了版式）。

    刻意**不动内边距**：主窗只有 380 宽、标题栏也只有 24px 高，各处按钮的内边距是配合
    版式定好的；统一"长相"不该顺带把版式也改了。
    """
    c = button_palette(dark)
    return (
        "QPushButton {\n"
        "    background-color: transparent;\n"
        f"    color: {c['btn_fg']};\n"
        f"    border: 1px solid {c['btn_border']};\n"
        "    border-radius: 4px;\n"
        f"    padding: {pad};\n"
        "}\n"
        f"QPushButton:hover {{ background-color: {c['btn_hover']}; }}\n"
        f"QPushButton:pressed {{ background-color: {c['btn_pressed']}; }}\n"
        f"QPushButton:checked {{ background-color: {c['btn_on']}; color: {c['btn_on_fg']};\n"
        f"    border-color: {c['btn_on']}; font-weight: bold; }}\n"
        f"QPushButton:disabled {{ color: {c['btn_off_fg']};"
        f" border-color: {c['btn_off_border']}; background-color: transparent; }}\n"
    )


def danger_button_qss(dark: bool) -> str:
    """破坏性操作按钮（清理缓存）的 QSS：**保留橙红描边**，只让配色跟随主题。

    用户："还有两个清理缓存的红色字体边框别动，配色可以符合白天黑夜模式。"
    """
    c = button_palette(dark)
    return (
        "QPushButton { background-color: transparent;\n"
        f"    color: {c['danger_fg']}; border: 1px solid {c['danger_border']};\n"
        "    border-radius: 4px; padding: 5px 14px; }\n"
        f"QPushButton:hover {{ background-color: {c['danger_hover']}; }}\n"
        f"QPushButton:disabled {{ color: {c['btn_off_fg']};"
        f" border-color: {c['btn_off_border']}; background-color: transparent; }}\n"
    )


# ====================== 右键菜单 ======================
# §2026-09-23（用户报"本地列表的右键菜单颜色未根据亮暗主题变化"）：
#
# 为什么单列一份配方：`QMenu` 是**独立的弹出层**（哪怕 parent 是某个窗口，它也不继承
# 那个窗口**子控件**的样式），所以"窗口里看着都对、一弹右键菜单还是系统浅色"是必然的
# —— 除非菜单自己（或它 parent 的窗口级 QSS）写了 `QMenu` 规则。本项目原先只有「在线音乐」
# 窗口写了（它给整个窗口设了带 `QMenu` 的 QSS），本地列表面板没写 → 就是这个 bug。
# 现在两份都从这里取，免得再出现"一处写、一处漏"。
#
# 色值刻意与「本地列表」面板已有的那几项**逐值一致**（panel/fg/sub/选中行同色），
# 这样右键菜单和它弹出来的那个列表看起来是一套。
MENU_SEL_LIGHT = "#dceffa"      # 浅色主题下菜单选中项底色（= 列表选中行色）
MENU_SEL_DARK = "#3a4a5e"


def menu_palette(dark: bool) -> dict:
    """右键菜单的色值表（与本地列表/在线列表的面板配色同源）"""
    if dark:
        return {"menu_bg": "#2a2a2e", "menu_fg": "#e0e0e0",
                "menu_border": "#3c3c3c", "menu_sel": MENU_SEL_DARK,
                "menu_sep": "#9a9aa2", "menu_disabled": "#7a7a82"}
    return {"menu_bg": "#ffffff", "menu_fg": "#333333",
            "menu_border": "#dcdcdc", "menu_sel": MENU_SEL_LIGHT,
            "menu_sep": "#888890", "menu_disabled": "#a8a8b0"}


def menu_qss(dark: bool) -> str:
    """右键菜单的 QSS（各窗口的 `QMenu` 都从这里取，保证亮/暗两套一致）。

    `QMenu::item:disabled` 是必须的：本地列表**选项卡**的右键菜单里"修改名称/删除列表"
    在只剩一个列表时会置灰，不写这条的话置灰项仍用主文字色，看着像可点。
    """
    c = menu_palette(dark)
    return (
        "QMenu {\n"
        f"    background-color: {c['menu_bg']};\n"
        f"    color: {c['menu_fg']};\n"
        f"    border: 1px solid {c['menu_border']};\n"
        "    border-radius: 6px;\n"
        "    padding: 4px;\n"
        "}\n"
        "QMenu::item { padding: 5px 22px; border-radius: 4px; }\n"
        f"QMenu::item:selected {{ background-color: {c['menu_sel']};"
        f" color: {c['menu_fg']}; }}\n"
        f"QMenu::item:disabled {{ color: {c['menu_disabled']}; }}\n"
        f"QMenu::separator {{ height: 1px; background-color: {c['menu_sep']};"
        f" margin: 4px 6px; }}\n"
        "QMenu::icon { padding-left: 6px; }\n"
    )


def tooltip_qss(dark: bool) -> str:
    """悬浮提示（`QToolTip`）的 QSS（§8.188）。

    用户："所有黑夜模式时的悬浮框均为白底黑字，改成与黑夜模式相符的白字透明底。"

    Qt 默认 tooltip 是一个**浅色小方块**（跟系统调色板走），应用级 QSS 又只装了按钮那一套，
    于是黑夜模式下所有悬浮框都还是白底黑字、与深色窗口格格不入。这里给它一条规则：
    深色模式 = 半透明深底 + 白字（与右键菜单同一套色值，看着是一家）；浅色模式顺手统一成
    白底深字。⚠ 下拉弹层（`QComboBox QAbstractItemView`）与智能滑块的 tooltip 各有自己的
    主题处理（§8.86 / `ui_smart_slider`），不靠这条。
    """
    if dark:
        return ("QToolTip {\n"
                "    background-color: rgba(42, 42, 46, 235);\n"
                "    color: #ececee;\n"
                "    border: 1px solid #4a4a52;\n"
                "    border-radius: 4px;\n"
                "    padding: 4px 8px;\n"
                "}\n")
    return ("QToolTip {\n"
            "    background-color: rgba(255, 255, 255, 245);\n"
            "    color: #333333;\n"
            "    border: 1px solid #c8c8d0;\n"
            "    border-radius: 4px;\n"
            "    padding: 4px 8px;\n"
            "}\n")


def combo_arrow_qss(dark: bool) -> str:
    """下拉框（QComboBox）的箭头：无边框、无背景的 `chevron_down`（用户 2026-11-08 第 4 条）。

    装在**窗口级 QSS**（`ui_frameless_dialog` / `ui_online_music`）：全项目几十个
    下拉框（搜索平台 / 音质 / 设置页各项 / 音源顺序…）各自窗口的 QSS 都没写箭头，
    不统一就只能吃系统默认的灰白小三角。窗口自己若定义了 `::drop-down` 的**尺寸**
    仍优先（如 `#platformCombo` 的 16×25），这里只负责图形与"无边框无背景"这一层。
    """
    suffix = "_white" if dark else "_black"
    # 打包版返回 `:/icons/...`（icons.rcc 单文件资源），开发环境是散图路径
    p = icon_path(f"chevron_down{suffix}.png")
    # §8.293（用户）：下拉展开时箭头要朝上。QComboBox 在 `showPopup()` 期间会给
    # `::down-arrow` 打上 `:on` 伪状态，直接换图即可（实测弹出前后箭头区域像素有变化）。
    pu = icon_path(f"chevron_up{suffix}.png")
    return (
        "QComboBox::drop-down {\n"
        "    border: none;\n"
        "    background: transparent;\n"
        "}\n"
        "QComboBox::down-arrow {\n"
        f'    image: url("{p}");\n'
        "    width: 10px;\n"
        "    height: 10px;\n"
        "}\n"
        "QComboBox::down-arrow:on {\n"
        f'    image: url("{pu}");\n'
        "}\n"
    )


def primary_button_qss(dark: bool) -> str:
    """「主按钮」（对话框里的「确定」这类要引导用户点的那个）的 QSS。

    和统一配方同一套色值，只是把底填实：靠"实心 vs 描边"区分主次，而不是靠另一种颜色 ——
    这样主/次按钮仍然是同一个家族的样式（用户第 4 条要的就是"看起来是一套"）。
    """
    c = button_palette(dark)
    return (
        "QPushButton { background-color: " + c['btn_on'] + "; color: " + c['btn_on_fg'] + ";\n"
        "    border: 1px solid " + c['btn_on'] + "; border-radius: 4px;\n"
        "    font-weight: bold; }\n"
        "QPushButton:hover { border-color: #ffffff; }\n"
        "QPushButton:disabled { background-color: transparent;\n"
        "    color: " + c['btn_off_fg'] + "; border-color: " + c['btn_off_border'] + "; }\n"
    )


