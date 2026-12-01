# -*- coding: utf-8 -*-
"""开机自启（当前用户，HKCU\\...\\Run）。

只对**打包版**生效：开发环境跑的是 python.exe，写进 Run 键没有意义，所以
`available()` 返回 False，设置页的勾选框会置灰。

用注册表而不是“启动”文件夹快捷方式：
  · 不需要创建 .lnk（免 COM）；
  · 用户注销/换机时随 HKCU 走，路径就是当前 exe，绿色版换目录后重新勾一次即可。
"""
import os
import sys

try:
    import winreg
except ImportError:  # pragma: no cover - 非 Windows
    winreg = None

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "TingXue"


def _exe_path() -> str:
    """打包版 exe 的绝对路径；开发环境返回空串。"""
    if not (getattr(sys, "frozen", False) or "__compiled__" in globals()):
        return ""
    try:
        p = os.path.abspath(sys.executable)
    except Exception:  # noqa: BLE001
        return ""
    return p if os.path.isfile(p) else ""


def available() -> bool:
    """当前环境能否设置开机自启（仅打包版）。"""
    return winreg is not None and bool(_exe_path())


def is_enabled() -> bool:
    """注册表里的启动项是否指向当前 exe。"""
    exe = _exe_path()
    if not exe or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            val, _typ = winreg.QueryValueEx(k, _VALUE_NAME)
    except OSError:
        return False
    return os.path.normcase(str(val).strip().strip('"')) == os.path.normcase(exe)


def set_enabled(on: bool) -> None:
    """写入 / 删除启动项；调用方负责处理异常并回滚勾选框。"""
    exe = _exe_path()
    if not exe or winreg is None:
        raise RuntimeError("开发环境不支持开机自启（仅打包版可用）")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, _VALUE_NAME, 0, winreg.REG_SZ, f'"{exe}"')
        else:
            try:
                winreg.DeleteValue(k, _VALUE_NAME)
            except FileNotFoundError:
                pass
