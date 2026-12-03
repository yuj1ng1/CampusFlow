"""命令行输入、帮助及空分数导出可在无数据库环境下验证。"""

import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.eval.metrics import MEASURES
from scripts.run_eval import export_report, main as cli_main

ROOT = Path(__file__).resolve().parents[2]


def test_cli_help_and_invalid_paths_arguments(tmp_path, capsys):
    help_ = subprocess.run(
        [sys.executable, "scripts/run_eval.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        timeout=60,
    )
    assert help_.returncode == 0 and b"hybrid_rerank_agent" in help_.stdout
    for flags in (
        ["--limit", "0"],
        ["--concurrency", "0"],
        ["--strategy", "n/a"],
        ["--export", "data/eval_dataset.json"],
    ):
        with pytest.raises(SystemExit) as err:
            cli_main(flags)
        assert err.value.code == 2
    path = tmp_path / "不存在.json"
    assert cli_main(["--dataset", str(path)]) == 1
    assert "INVALID_DATASET" in capsys.readouterr().err


def test_markdown_export_preserves_unmeasured_values(tmp_path):
    output = tmp_path / "失败批次.md"
    row = {
        "run_id": 1,
        "strategy_tag": "naive_vector",
        "status": "failed",
        **dict.fromkeys(MEASURES, None),
    }
    export_report(output, [row])
    text = output.read_text(encoding="utf-8")
    assert text.count("未测") == len(MEASURES)
    assert "failed" in text and "0.0" not in text
