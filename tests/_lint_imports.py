# -*- coding: utf-8 -*-
"""静态体检：找出"用了但没导入"的 Qt 名字。

为什么需要这个：本项目的 UI 代码是从 AVPlayer 里**按行区间搬运**过来的，搬运时最容易
出的错不是逻辑错，而是**漏掉某个 import**——而这类错误往往只在点到某个具体控件/某个
分支时才炸（例如 `设置 → 音源管理` 里 `QSizePolicy` 没导入，一进页面就 NameError）。
静态扫一遍比"点到才发现"便宜得多。

用法：python tests\\_lint_imports.py
"""
import ast
import builtins
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", "assets", "bin", "sources", "_reference"}


def module_names(tree):
    """收集模块级可见的标识符：导入名、函数/类名、赋值目标、参数、except 别名等"""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
    return names


def main():
    problems = []
    checked = 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, ROOT)
            checked += 1
            try:
                with open(full, "r", encoding="utf-8") as f:
                    src = f.read()
                tree = ast.parse(src, filename=full)
            except Exception as e:  # noqa: BLE001
                problems.append((rel, f"解析失败：{e}", 0))
                continue
            known = module_names(tree) | set(dir(builtins))
            missing = {}
            for node in ast.walk(tree):
                if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                        and node.id.startswith("Q") and node.id not in known):
                    missing.setdefault(node.id, node.lineno)
            for name, line in sorted(missing.items(), key=lambda kv: kv[1]):
                problems.append((rel, name, line))

    print("=" * 74)
    print(f"扫描 {checked} 个 .py（跳过 {', '.join(sorted(SKIP_DIRS))}）")
    print("=" * 74)

    if not problems:
        print("\nOK：没有发现「用了但没导入」的 Qt 名字")
        return 0

    print(f"\n发现 {len(problems)} 处可疑引用（以 Q 开头、未导入、非本地定义）：\n")
    cur = None
    for rel, name, line in problems:
        if rel != cur:
            cur = rel
            print(f"  {rel}")
        print(f"      第 {line} 行  ->  {name}")
    print()
    print("=" * 74)
    print(f"结果：FAIL（{len(problems)} 处）")
    print("=" * 74)
    return 1


if __name__ == "__main__":
    sys.exit(main())
