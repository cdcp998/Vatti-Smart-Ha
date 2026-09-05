"""集成内部相对导入一致性测试。

运行时 NameError（如 setup 阶段才执行的函数引用了未导入的常量）无法
被 py_compile 与模块导入阶段发现；本测试静态扫描全部源文件的
from .const / .signing / .exceptions / .models / .device / .api / .coordinator
导入，逐名验证目标模块确实导出该名字。
"""

from __future__ import annotations

import ast
from pathlib import Path

from custom_components.vatti_smart_ha import (
    api,
    binary_sensor,
    button,
    captcha,
    config_flow,
    const,
    coordinator,
    device,
    entity,
    exceptions,
    fan,
    models,
    sensor,
    services,
    signing,
    switch,
    water_heater,
)

_MODULES = {
    "api": api,
    "binary_sensor": binary_sensor,
    "button": button,
    "captcha": captcha,
    "config_flow": config_flow,
    "const": const,
    "coordinator": coordinator,
    "device": device,
    "entity": entity,
    "exceptions": exceptions,
    "fan": fan,
    "models": models,
    "sensor": sensor,
    "services": services,
    "signing": signing,
    "switch": switch,
    "water_heater": water_heater,
}


def test_relative_imports_resolve():
    """所有 from .xxx import 的名字必须能在目标模块里找到。"""
    pkg_dir = (
        Path(__file__).resolve().parent.parent / "custom_components" / "vatti_smart_ha"
    )
    checked = 0
    for py in pkg_dir.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level != 1:
                continue
            target = _MODULES.get(node.module or "")
            if target is None:
                continue
            for alias in node.names:
                checked += 1
                assert hasattr(target, alias.name), (
                    f"{py.name} 引用了不存在的 {node.module}.{alias.name}"
                    "（运行时会 NameError）"
                )
    assert checked > 50
