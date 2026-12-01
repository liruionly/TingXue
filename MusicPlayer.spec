# -*- mode: python ; coding: utf-8 -*-
r"""MusicPlayer 打包配方（§2026-09-21 首次打包）。

**构建第一步：重建 `assets/icons.rcc`**（§8.306，用户 2026-11-12："合并到打包流程里，
避免更新新图标时遗漏"）。原来这一步只写在 `tools/make_icon_rcc.py` 的文档里，靠人记得
手敲 —— 一旦漏掉，交付件里的按钮图标就还是上一版（`config.load_icon_resources()`
读的是构建前那一刻的 `icons.rcc`）。现在在 spec 里直接调用同一个函数，**每次构建都重跑**，
失败即中止（宁可打包失败，也别出一份图标不全的交付件）。

用法（在项目根）::

    & "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m PyInstaller MusicPlayer.spec

**为什么用 spec 而不是纯命令行**：命令行表达不了"四个数据目录里各取哪几层"。
spec 里把 `datas` 拆开写就精确了。

> §2026-09-23：原来这里还要表达"带整个 libs、但不带 `libs/projectm/previews`"——
> 可视化功能已整块移除（§8.98），`libs/` 目录本身也不存在了，那 4 条 `datas` 已删。
> 想恢复可视化请先看 `backup/可视化/说明文档.md`。

两个必须记住的坑：

1. **`pathex` 必须含 `core` 与 `ui`**。本项目是"双路导入"——`main.py` 在运行时才把
   这两个目录插进 `sys.path`，所以代码里写的是**裸导入**（`from ui_info_panel import ...`，
   见各文件的 `try/except ImportError`）。PyInstaller 是**静态分析**，看不到这种运行时注入；
   不加 `pathex` 就会漏收 14 个模块，打包后启动即
   `ModuleNotFoundError: No module named 'ui_info_panel'`（实测踩过）。

2. **`datas` 里的 `assets`/`bin`/`tools` 必须落在顶层**（打包后即 `_internal/`）。
   `config._find_app_root()` 靠"哪个目录**同时**含 `assets` 与 `bin`"来定位程序根。
   放错层级就会出现"图标全空 / 定位不到程序根"。
   （原来这条还牵连 `core/projectm.py` 拼 `libs/projectm` —— 该模块已删除。）
"""
import os
import sys

# spec 由 PyInstaller 在临时目录下执行，`SPECPATH` 是 spec 所在目录（项目根）。
# 兜底：取 `SPEC` 的目录，再不行用当前目录 —— 三处都拿绝对路径，避免 rcc 相对
# qrc 文件解析时找不到图（`make_icon_rcc.main()` 内部也会再 abspath 一次）。
_here = globals().get('SPECPATH') or os.path.dirname(os.path.abspath(globals().get('SPEC', '') or os.getcwd()))
if not _here or not os.path.isdir(os.path.join(_here, 'assets')):
    _here = os.path.abspath(os.getcwd())
sys.path.insert(0, os.path.join(_here, 'tools'))
import make_icon_rcc  # noqa: E402

_rc = make_icon_rcc.main(os.path.join(_here, 'assets', 'Icons'),
                         os.path.join(_here, 'assets', 'icons.rcc'))
if _rc != 0:
    raise SystemExit('[打包中止] icons.rcc 生成失败（rc=%s）—— 图标合并是交付必需步骤，'
                     '请先单独跑 tools/make_icon_rcc.py 排查' % _rc)

a = Analysis(
    ['main.py'],
    pathex=['core', 'ui'],
    binaries=[],
    datas=[
        ('assets', 'assets'),
        ('bin', 'bin'),
        ('tools', 'tools'),
        # §2026-09-23：原来这里还有 6 条 libs/projectm/*（DLL、预设、贴图、版权说明），
        # 随可视化功能一并删除 —— `libs/` 目录已不存在。恢复步骤见
        # `backup/可视化/说明文档.md`。
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MusicPlayer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # 纯窗口：双击不弹黑框（有 write_log + 崩溃钩子兜底）
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='MusicPlayer',
)
