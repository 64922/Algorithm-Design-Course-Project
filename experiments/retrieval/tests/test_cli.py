from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from support import FakeEncoder, FakeOverlapReranker

from experiments.retrieval.artifacts import load_retrieval_experiment
from experiments.retrieval.cli import build_parser, main

ROOT = Path(__file__).resolve().parents[3]


def test_cli_help_lists_experiment_entry_options() -> None:
    parser = build_parser()
    help_text = parser.format_help()
    for option in (
        "--output-dir",
        "--artifact-path",
        "--embedding-model-dir",
        "--reranker-model-dir",
        "--no-timing",
        "--repeats",
        "--questions",
    ):
        assert option in help_text
    completed = subprocess.run(
        [sys.executable, str(ROOT / "experiments" / "retrieval" / "cli.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--output-dir" in completed.stdout


def test_cli_runs_offline_with_injected_fake_models_and_writes_loadable_artifacts(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "cli-run"
    exit_code = main(
        [
            "--output-dir",
            str(output_dir),
            "--artifact-path",
            "artifacts/experiments/retrieval/cli-test",
            "--no-timing",
            "--repeats",
            "1",
        ],
        encoder=FakeEncoder(),
        reranker=FakeOverlapReranker(),
    )
    assert exit_code == 0
    loaded = load_retrieval_experiment(output_dir)
    assert loaded["record"]["experiment_id"] == "rag-r0-r3"
    assert loaded["config"]["timing"]["measure_timing"] is False
    assert loaded["metrics"]["question_count"] == 30
    assert len(loaded["results"]["question_results"]) == 30
    assert (output_dir / "experiment_run.json").is_file()
    assert (output_dir / "config.json").is_file()
    assert (output_dir / "metrics.json").is_file()
    assert (output_dir / "results.json").is_file()


def test_cli_rejects_non_relative_artifact_path(tmp_path: Path) -> None:
    exit_code = main(
        [
            "--output-dir",
            str(tmp_path / "bad-run"),
            "--artifact-path",
            "C:/absolute/path",
            "--no-timing",
        ],
        encoder=FakeEncoder(),
        reranker=FakeOverlapReranker(),
    )
    assert exit_code == 1


def test_cli_rejects_non_positive_repeats() -> None:
    exit_code = main(
        ["--repeats", "0", "--no-timing"],
        encoder=FakeEncoder(),
        reranker=FakeOverlapReranker(),
    )
    assert exit_code == 1


def test_cli_sanitizes_unexpected_errors_without_paths_secrets_or_traceback(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    from experiments.retrieval import cli as cli_module

    def exploding(*_args, **_kwargs):
        raise RuntimeError(
            "C:\\Users\\private\\railmind.db API_KEY=sk-secret-token"
        )

    monkeypatch.setattr(cli_module, "run_retrieval_experiment", exploding)
    exit_code = cli_module.main(
        [
            "--output-dir",
            str(tmp_path / "exploding-run"),
            "--artifact-path",
            "artifacts/experiments/retrieval/exploding",
            "--no-timing",
        ],
        encoder=FakeEncoder(),
        reranker=FakeOverlapReranker(),
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    output = captured.out + captured.err
    assert "检索实验失败" in captured.err
    assert "ERROR_RuntimeError" in captured.err
    assert "Traceback" not in output
    assert "sk-secret-token" not in output
    assert "private" not in output
    assert "railmind.db" not in output
    assert not (tmp_path / "exploding-run" / "experiment_run.json").exists()


def test_cli_default_real_model_entry_reports_missing_weights_without_traceback(
    tmp_path: Path,
) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "experiments" / "retrieval" / "cli.py"),
            "--output-dir",
            str(tmp_path / "missing-models"),
            "--artifact-path",
            "artifacts/experiments/retrieval/missing-models",
            "--no-timing",
            "--embedding-model-dir",
            str(tmp_path / "no-encoder"),
            "--reranker-model-dir",
            str(tmp_path / "no-reranker"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert completed.returncode == 1
    assert "Traceback" not in (completed.stdout + completed.stderr)
    assert "检索实验失败" in completed.stderr
    assert not (tmp_path / "missing-models" / "experiment_run.json").exists()
