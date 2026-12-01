# -*- coding: utf-8 -*-
r"""静态体检：找出会在 Python 3.12+ 抛 SyntaxWarning 的非法转义序列。

为什么需要这个：本项目里到处是 Windows 路径与正则（`C:\MusicPlayer`、`\d`、`\s`…），
只要写进**非 raw 字符串**就会变成非法转义。Python 3.12 起会对这类写法打印
`SyntaxWarning: invalid escape sequence '\M'` —— 启动时糊在控制台最上面，
看着像程序报错，很容易被误当成故障去排查。

注意：**必须用 3.12+ 的解释器跑**才有效（3.10/3.11 不会报这个警告）。
用户机上是 Python 3.13，故默认就命中。

用法：python tests\_lint_escapes.py
"""
import os
import sys
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", "assets", "bin", "sources", "_reference", "node_modules"}


def main():
    hits = []
    checked = 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, ROOT)
            checked += 1
            try:
                with open(full, "r", encoding="utf-8") as f:
                    src = f.read()
            except Exception as e:  # noqa: BLE001
                hits.append((rel, 0, f"读取失败：{e}"))
                continue
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                try:
                    compile(src, full, "exec")
                except SyntaxError as e:
                    hits.append((rel, e.lineno or 0, f"SyntaxError: {e.msg}"))
                    continue
                for item in caught:
                    if issubclass(item.category, SyntaxWarning):
                        hits.append((rel, item.lineno or 0, str(item.message)))

    print("=" * 74)
    print(f"扫描 {checked} 个 .py（Python {sys.version.split()[0]}）")
    if sys.version_info < (3, 12):
        print("提示：当前解释器低于 3.12，不会报 invalid escape 警告，本检查意义有限")
    print("=" * 74)

    if not hits:
        print("\nOK：没有 SyntaxWarning")
        return 0

    print(f"\n发现 {len(hits)} 处：\n")
    cur = None
    for rel, ln, msg in hits:
        if rel != cur:
            cur = rel
            print(f"  {rel}")
        print(f"      第 {ln} 行  {msg}")
    print()
    print("=" * 74)
    print(f"结果：FAIL（{len(hits)} 处）—— 把该字符串改成 raw（r\"...\"）或双写反斜杠")
    print("=" * 74)
    return 1


if __name__ == "__main__":
    sys.exit(main())
