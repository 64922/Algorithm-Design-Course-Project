from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _pinned_lines(text: str) -> set[str]:
    pins = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assert re.fullmatch(r"[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+", stripped), stripped
        pins.add(stripped)
    return pins


def test_environment_yml_matches_locked_python_requirements() -> None:
    requirements_text = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    requirements = _pinned_lines(requirements_text)
    environment_lines = (ROOT / "environment.yml").read_text(encoding="utf-8").splitlines()
    environment_pins = {
        line.strip().removeprefix("- ").strip()
        for line in environment_lines
        if line.strip().startswith("- ") and "==" in line
    }
    assert requirements
    assert environment_pins == requirements


def test_pyproject_runtime_dependencies_are_pinned_to_lock_versions() -> None:
    requirements_text = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    requirements = _pinned_lines(requirements_text)
    lock_by_name = {
        pin.split("==", 1)[0].lower(): pin.split("==", 1)[1] for pin in requirements
    }
    pyproject = (ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    runtime_block = pyproject.split("dependencies = [", 1)[1].split("]", 1)[0]
    for match in re.finditer(r'"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)"', runtime_block):
        name, version = match.groups()
        assert lock_by_name.get(name.lower()) == version


def test_env_example_documents_required_keys_with_default_model() -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "DEEPSEEK_API_KEY=" in example
    assert "DEEPSEEK_MODEL=deepseek-flash" in example
    assert "RAILWAY_API_KEY=" in example
    assert "RAILWAY_JISU_APPKEY=" in example
    assert "RAILWAY_ALIYUN_APPCODE=" in example
    assert "sk-" not in example
