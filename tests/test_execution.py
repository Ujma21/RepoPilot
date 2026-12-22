import subprocess
import sys

import pytest

from repopilot.patches.execution import approval_for, execute_approved_patch
from repopilot.patches.proposal import PatchProposal


def _repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_bytes(b"value = 1\n")
    subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "add", "--all"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--quiet", "-m", "fixture"], cwd=root, check=True)
    return root


def _proposal():
    return PatchProposal(
        "Set the fixture value", "Test fixture", "", "No risk", ("app.py",)
    )


def _with_diff(proposal):
    return PatchProposal(
        proposal.summary, proposal.rationale,
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n",
        proposal.risks, proposal.files,
    )


def test_approved_patch_runs_tests_and_applies(tmp_path):
    root = _repository(tmp_path)
    source = {"app.py": "value = 1\n"}
    proposal = _with_diff(_proposal())
    report = execute_approved_patch(
        root, proposal, source, approval_for(proposal, root),
        [sys.executable, "-c", "from pathlib import Path; assert Path('app.py').read_text() == 'value = 2\\n'"],
    )
    assert report["applied"] is True
    assert report["verification"]["passed"] is True
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 2\n"


def test_failed_tests_recover_original_source(tmp_path):
    root = _repository(tmp_path)
    source = {"app.py": "value = 1\n"}
    proposal = _with_diff(_proposal())
    report = execute_approved_patch(
        root, proposal, source, approval_for(proposal, root),
        [sys.executable, "-c", "raise SystemExit(3)"],
    )
    assert report["applied"] is False
    assert report["recovered"] is True
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_regression_failure_rolls_back_approved_patch(tmp_path):
    root = _repository(tmp_path)
    source = {"app.py": "value = 1\n"}
    proposal = _with_diff(_proposal())
    report = execute_approved_patch(
        root, proposal, source, approval_for(proposal, root),
        [sys.executable, "-c", "pass"],
        regression_tests=[sys.executable, "-c", "raise SystemExit(4)"],
    )
    assert report["regression"] is True
    assert report["application_succeeded"] is True
    assert report["applied"] is False
    assert report["recovered"] is True
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_stale_approval_is_rejected_without_modification(tmp_path):
    root = _repository(tmp_path)
    source = {"app.py": "value = 1\n"}
    proposal = _with_diff(_proposal())
    approval = approval_for(proposal, root)
    (root / "app.py").write_text("value = 3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        execute_approved_patch(root, proposal, source, approval)
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 3\n"


def test_patch_mismatch_is_rejected(tmp_path):
    root = _repository(tmp_path)
    proposal = _with_diff(_proposal())
    wrong = PatchProposal("other", "", proposal.diff.replace("2", "4"), "", ("app.py",))
    with pytest.raises(ValueError, match="stale"):
        execute_approved_patch(root, wrong, {"app.py": "value = 1\n"}, approval_for(proposal, root))
