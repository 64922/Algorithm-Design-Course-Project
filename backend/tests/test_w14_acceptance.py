from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_TESTS = ROOT / "frontend" / "tests"


def _formal_e2e_scripts() -> list[str]:
    helpers = ("streaming_mock.py", "ticketing_mock.py", "knowledge_qa_support.py")
    return sorted(
        path.name
        for path in FRONTEND_TESTS.glob("*.py")
        if path.name not in helpers
    )


def test_unified_check_covers_every_formal_playwright_script() -> None:
    script = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8")
    scripts = _formal_e2e_scripts()
    assert scripts, "frontend/tests 下应存在正式端到端脚本"
    missing = [
        name
        for name in scripts
        if not re.search(
            rf"Script\s*=\s*'frontend/tests/{re.escape(name)}'", script
        )
    ]
    assert missing == [], f"scripts/check.ps1 遗漏端到端脚本：{missing}"
    assert "w14_journey.py" in scripts
