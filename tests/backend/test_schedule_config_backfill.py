# -*- coding: utf-8 -*-
"""schedule.toml 读取健壮性：旧版本文件缺字段时应自动补齐并回写。"""

import pytest

from backend import schedule_manager


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ZSXQ_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(schedule_manager, "get_data_dir", lambda: str(tmp_path))
    return tmp_path


LEGACY_TOML = """# 定时采集+下载配置（由应用设置界面生成）
[schedule]
enabled = true
interval_min = 5
interval_max = 15
run_crawl = true
run_download = true
group_ids = ["15284248885222"]

[[schedule.windows]]
start = "08:00"
end = "09:00"
"""


def test_legacy_file_is_backfilled_with_defaults(data_dir):
    # 旧版本（无 runs_per_window / keep_logs）写出的文件
    path = data_dir / "schedule.toml"
    path.write_text(LEGACY_TOML, encoding="utf-8")

    settings = schedule_manager.load_schedule_settings()

    # 读取行为不变：缺失字段走默认值
    assert settings.enabled is True
    assert settings.runs_per_window == 1
    assert settings.keep_logs is True
    assert settings.group_ids == ["15284248885222"]

    # 关键：文件被补全，磁盘内容与默认行为一致，用户能看到真实生效的配置
    rewritten = path.read_text(encoding="utf-8")
    assert "runs_per_window = 1" in rewritten
    assert "keep_logs = true" in rewritten
    # 已有值不能被默认值覆盖
    assert "interval_min = 5" in rewritten
    assert "interval_max = 15" in rewritten
    assert 'start = "08:00"' in rewritten
    assert 'group_ids = ["15284248885222"]' in rewritten

    # 幂等：再次加载不应再改写（缺失键已补齐）
    before = rewritten
    schedule_manager.load_schedule_settings()
    assert path.read_text(encoding="utf-8") == before


def test_missing_file_creates_complete_config(data_dir):
    path = data_dir / "schedule.toml"
    assert not path.exists()

    settings = schedule_manager.load_schedule_settings()

    assert settings.enabled is False
    assert path.exists()
    content = path.read_text(encoding="utf-8")
    for key in schedule_manager._SCHEDULE_SCALAR_KEYS:
        assert key in content, f"{key} 未写入初始配置"


def test_missing_keys_detection(data_dir):
    section = {"enabled": True, "interval_min": 5}
    missing = schedule_manager._missing_schedule_keys(section)
    assert "runs_per_window" in missing
    assert "keep_logs" in missing
    assert "enabled" not in missing
    assert "interval_min" not in missing


def test_corrupted_file_falls_back_to_defaults(data_dir):
    path = data_dir / "schedule.toml"
    path.write_text("这不是合法的 TOML [[[", encoding="utf-8")

    settings = schedule_manager.load_schedule_settings()

    # 解析失败时按默认值处理，不抛错
    assert settings.enabled is False
    assert settings.runs_per_window == 1


def test_runs_per_window_is_clamped(data_dir):
    path = data_dir / "schedule.toml"
    path.write_text(
        '[schedule]\nenabled = true\nruns_per_window = 0\n', encoding="utf-8"
    )
    settings = schedule_manager.load_schedule_settings()
    assert settings.runs_per_window == 1