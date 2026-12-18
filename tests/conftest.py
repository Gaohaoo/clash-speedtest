"""测试共享 fixture。"""

from pathlib import Path

import pytest
import yaml


@pytest.fixture()
def sample_clash_config() -> dict:
    """构造包含多种节点、重名节点和代理组的订阅配置。"""
    return {
        "proxies": [
            {"name": "香港节点 01", "type": "ss", "server": "1.1.1.1", "port": 8388},
            {"name": "日本节点", "type": "vmess", "server": "2.2.2.2", "port": 443},
            {"name": "香港节点 01", "type": "trojan", "server": "3.3.3.3", "port": 443},
            {"name": "DIRECT", "type": "ss", "server": "4.4.4.4", "port": 80},
        ],
        "proxy-groups": [
            {
                "name": "自动选择",
                "type": "url-test",
                "proxies": ["香港节点 01", "日本节点"],
            }
        ],
    }


@pytest.fixture()
def sample_clash_yaml(sample_clash_config: dict) -> str:
    return yaml.safe_dump(sample_clash_config, allow_unicode=True)


@pytest.fixture()
def temp_dir(tmp_path: Path) -> Path:
    return tmp_path
