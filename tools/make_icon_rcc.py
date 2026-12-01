# -*- coding: utf-8 -*-
r"""把 assets/Icons 下的按钮图标合并成单个 Qt 资源文件（打包脚本每次构建都会重跑）。

用法：
    python tools/make_icon_rcc.py assets/Icons assets/icons.rcc

· 输出一个 `icons.rcc`（Qt 资源）；运行时 `config.load_icon_resources()` 注册后，
  所有图标路径统一是 `:/icons/<相对路径>`，交付件里只剩这一个文件 + assets 根下的 .ico；
· `.ico` 不入资源（exe/主菜单按钮仍按文件加载），其余 PNG 全部打进去；
· **每次打包重建**，新增/改动的图标不会漏（用户 2026-11-12："每次打包时更新图标"）。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import xml.sax.saxutils as sx


def _collect(src):
    items = []
    for root, _dirs, files in os.walk(src):
        for n in sorted(files):
            if n.lower().endswith(".ico"):
                continue
            p = os.path.join(root, n)
            rel = os.path.relpath(p, src).replace("\\", "/")
            items.append((p, rel))
    return items


def _find_rcc():
    exe = shutil.which("pyside6-rcc")
    if exe:
        return exe
    cand = os.path.join(os.path.dirname(sys.executable), "Scripts",
                        "pyside6-rcc.exe")
    return cand if os.path.isfile(cand) else ""


def main(src, out):
    # qrc 是写在临时目录里的，`<file>` 里的**相对路径会被 rcc 相对 qrc 文件解析**，
    # 所以这里必须转成绝对路径 —— 否则 `python tools/make_icon_rcc.py assets/Icons ...`
    # （相对路径，也就是文档里的用法）会报 `Cannot find file 'assets/Icons/xxx.png'`。
    src = os.path.abspath(src)
    out = os.path.abspath(out)
    items = _collect(src)
    if not items:
        print("[ERROR] 没有找到图标文件:", src)
        return 2
    qrc = ["<RCC>", '  <qresource prefix="/icons">']
    for p, rel in items:
        f = sx.escape(p.replace("\\", "/"))
        qrc.append(f'    <file alias="{sx.escape(rel)}">{f}</file>')
    qrc += ["  </qresource>", "</RCC>"]
    fd, qrc_path = tempfile.mkstemp(suffix=".qrc")
    os.close(fd)
    try:
        with open(qrc_path, "w", encoding="utf-8") as f:
            f.write("\n".join(qrc))
        rcc = _find_rcc()
        if not rcc:
            print("[ERROR] 找不到 pyside6-rcc，无法合并图标")
            return 3
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        # --binary 才是可直接 registerResource 的 .rcc；不加会输出 C++ 源码
        subprocess.run([rcc, "--binary", "-o", out, qrc_path], check=True)
    finally:
        try:
            os.remove(qrc_path)
        except OSError:
            pass
    print(f"[OK] {len(items)} 个图标 -> {out} "
          f"({os.path.getsize(out) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    sys.exit(main(sys.argv[1], sys.argv[2]))
