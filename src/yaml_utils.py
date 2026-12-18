"""Clash/mihomo 兼容的 YAML 序列化工具。

PyYAML 的 safe_dump 不会给科学计数法外观的字符串（如 4498e107）加引号，
但 Go 的 YAML 解析器（gopkg.in/yaml.v3）会将其误认为浮点数，
导致 mihomo 报 invalid REALITY short ID 等错误。
本模块确保这类字符串在序列化时始终带引号。
"""

from __future__ import annotations

import re
from typing import Any

import yaml

# 匹配 Go YAML 会解析为科学计数法的字符串模式：
#   4498e107, 123e+456, -123.456e789, .5e10 等
_SCIENTIFIC_NOTATION_RE = re.compile(
    r"^[+-]?(?:\d+\.?\d*|\.\d+)[eE][+-]?\d+$"
)


class _ClashDumper(yaml.SafeDumper):
    """自定义 Dumper，对科学计数法外观的字符串强制加引号。"""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    """对可能被 Go YAML 误认为数字的字符串使用单引号样式。"""
    if _SCIENTIFIC_NOTATION_RE.match(value):
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="'")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_ClashDumper.add_representer(str, _represent_str)


def dump_clash_yaml(data: dict[str, Any]) -> str:
    """序列化为 Clash/mihomo 兼容的 YAML 字符串。

    与 yaml.safe_dump 的区别：科学计数法外观的字符串会强制加引号，
    防止 Go YAML 解析器将其误认为浮点数。
    """
    return yaml.dump(data, Dumper=_ClashDumper, allow_unicode=True, sort_keys=False)
