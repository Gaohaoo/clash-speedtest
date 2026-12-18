"""配置路径与绿色版（PyInstaller）路径适配测试。"""

from pathlib import Path

import pytest
import yaml

from src.config import load_config, resolve_app_paths


def test_load_config_reads_first_byte_timeout() -> None:
    cfg = load_config()
    assert cfg.speedtest.first_byte_timeout_sec > 0
    assert cfg.speedtest.max_concurrency >= 64


def test_load_config_defaults_missing_first_byte_timeout(tmp_path: Path) -> None:
    raw = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
    del raw["speedtest"]["first_byte_timeout_sec"]
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")

    cfg = load_config(cfg_file)
    assert cfg.speedtest.first_byte_timeout_sec > 0


@pytest.mark.parametrize("bad_value", [0, -1.5])
def test_load_config_rejects_non_positive_first_byte_timeout(tmp_path: Path, bad_value: float) -> None:
    raw = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
    raw["speedtest"]["first_byte_timeout_sec"] = bad_value
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="first_byte_timeout_sec"):
        load_config(cfg_file)


def test_resolve_app_paths_source_mode(tmp_path: Path) -> None:
    cfg_path, static_dir = resolve_app_paths(tmp_path / "bundle", tmp_path / "app", frozen=False)
    assert cfg_path.name == "config.yaml"
    assert cfg_path.parent.name == "clash_speedtest"
    assert static_dir.name == "static"


def test_resolve_app_paths_frozen_copies_default_config(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    exe_dir = tmp_path / "exe"
    (bundle / "static").mkdir(parents=True)
    exe_dir.mkdir()
    (bundle / "config.yaml").write_text("server:\n  port: 8766\n", encoding="utf-8")

    cfg_path, static_dir = resolve_app_paths(bundle, exe_dir, frozen=True)

    assert cfg_path == exe_dir / "config.yaml"
    assert cfg_path.read_text(encoding="utf-8") == "server:\n  port: 8766\n"
    assert static_dir == bundle / "static"
