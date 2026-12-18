"""Clash 兼容 YAML 序列化测试：防止科学计数法外观字符串被 Go YAML 误解析。"""

import yaml

from src.yaml_utils import dump_clash_yaml


class TestDumpClashYaml:
    """验证 dump_clash_yaml 对特殊字符串的引号处理。"""

    def test_scientific_notation_string_is_quoted(self) -> None:
        """科学计数法外观的字符串必须加引号，否则 Go YAML 会解析为浮点数。"""
        data = {"short-id": "4498e107"}
        result = dump_clash_yaml(data)
        assert "'4498e107'" in result
        reparsed = yaml.safe_load(result)
        assert reparsed["short-id"] == "4498e107"

    def test_short_scientific_notation_is_quoted(self) -> None:
        """短科学计数法（如 4498e1）也必须加引号。"""
        data = {"short-id": "4498e1"}
        result = dump_clash_yaml(data)
        assert "'4498e1'" in result

    def test_long_scientific_notation_is_quoted(self) -> None:
        """长科学计数法（如 4498e10700）也必须加引号。"""
        data = {"short-id": "4498e10700"}
        result = dump_clash_yaml(data)
        assert "'4498e10700'" in result

    def test_normal_hex_string_not_quoted(self) -> None:
        """普通 hex 字符串（不含 e 的数字开头）不需要额外引号。"""
        data = {"short-id": "5c3e2abd"}
        result = dump_clash_yaml(data)
        # PyYAML 默认不会给这种字符串加引号，我们也不应该加
        assert result.strip() == "short-id: 5c3e2abd"

    def test_pure_hex_string_not_quoted(self) -> None:
        """纯 hex 字符串（如 ffffffff）不需要额外引号。"""
        data = {"short-id": "ffffffff"}
        result = dump_clash_yaml(data)
        assert result.strip() == "short-id: ffffffff"

    def test_zero_string_not_quoted(self) -> None:
        """全零字符串不需要额外引号。"""
        data = {"short-id": "00000000"}
        result = dump_clash_yaml(data)
        assert result.strip() == "short-id: '00000000'" or result.strip() == "short-id: 00000000"

    def test_integer_string_is_quoted_by_default(self) -> None:
        """整数字符串 PyYAML 默认就会加引号。"""
        data = {"value": "12345"}
        result = dump_clash_yaml(data)
        assert "'12345'" in result

    def test_actual_integer_not_quoted(self) -> None:
        """真正的整数不应该加引号。"""
        data = {"port": 7890}
        result = dump_clash_yaml(data)
        assert result.strip() == "port: 7890"

    def test_actual_float_not_quoted(self) -> None:
        """真正的浮点数不应该加引号。"""
        data = {"timeout": 5.5}
        result = dump_clash_yaml(data)
        assert result.strip() == "timeout: 5.5"

    def test_chinese_string_not_quoted(self) -> None:
        """中文字符串不需要引号。"""
        data = {"name": "香港HKT3"}
        result = dump_clash_yaml(data)
        assert "香港HKT3" in result
        assert "'香港HKT3'" not in result

    def test_nested_reality_opts(self) -> None:
        """嵌套的 reality-opts.short-id 必须正确处理。"""
        data = {
            "proxies": [
                {
                    "name": "测试节点",
                    "type": "vless",
                    "reality-opts": {"short-id": "4498e107", "public-key": "abc123"},
                }
            ]
        }
        result = dump_clash_yaml(data)
        assert "'4498e107'" in result
        reparsed = yaml.safe_load(result)
        assert reparsed["proxies"][0]["reality-opts"]["short-id"] == "4498e107"

    def test_multiple_scientific_strings(self) -> None:
        """多个科学计数法字符串都要加引号。"""
        data = {
            "node1": {"short-id": "4498e107"},
            "node2": {"short-id": "123e456"},
        }
        result = dump_clash_yaml(data)
        assert "'4498e107'" in result
        assert "'123e456'" in result

    def test_negative_scientific_notation(self) -> None:
        """带符号的科学计数法字符串也要加引号。"""
        data = {"value": "-123e456"}
        result = dump_clash_yaml(data)
        assert "'-123e456'" in result

    def test_scientific_with_decimal(self) -> None:
        """带小数点的科学计数法字符串也要加引号。"""
        data = {"value": "123.456e789"}
        result = dump_clash_yaml(data)
        assert "'123.456e789'" in result

    def test_sort_keys_false(self) -> None:
        """保持键的原始顺序。"""
        data = {"zebra": 1, "alpha": 2}
        result = dump_clash_yaml(data)
        zebra_pos = result.index("zebra")
        alpha_pos = result.index("alpha")
        assert zebra_pos < alpha_pos
