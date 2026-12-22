"""Human-gated patch application and bounded verification."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repopilot.patches.applicability import check_patch_applicability
from repopilot.patches.proposal import PatchProposal, validate_diff


def _git(root: Path, *args: str, timeout: int = 10) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True,
                            text=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Git command failed")
    return result.stdout


def repository_fingerprint(root: Path) -> str:
    root = root.resolve()
    head = _git(root, "rev-parse", "HEAD").strip()
    status = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    return hashlib.sha256((str(root) + "\0" + head + "\0" + status).encode()).hexdigest()


@dataclass(frozen=True)
class Approval:
    patch_hash: str
    repository_fingerprint: str


def approval_for(proposal: PatchProposal, root: Path) -> Approval:
    return Approval(hashlib.sha256(proposal.diff.encode()).hexdigest(), repository_fingerprint(root))


def execute_approved_patch(root: Path, proposal: PatchProposal,
                           source_files: dict[str, str], approval: Approval,
                           tests: list[str] | None = None,
                           timeout: int = 120,
                           regression_tests: list[str] | None = None) -> dict[str, Any]:
    """Validate, apply only exact approved diff, and verify under timeout."""
    root = root.resolve()
    before = repository_fingerprint(root)
    patch_hash = hashlib.sha256(proposal.diff.encode()).hexdigest()
    if approval.patch_hash != patch_hash or approval.repository_fingerprint != before:
        raise ValueError("Approval is stale or does not match this exact patch.")
    status = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    if status.strip():
        raise ValueError("Working tree is dirty; unrelated changes are protected.")
    changed = validate_diff(proposal.diff, set(source_files))
    for rel in changed:
        target = (root / rel).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Patch path escapes repository.")
        if target.read_bytes().decode("utf-8") != source_files[rel]:
            raise ValueError("Repository source changed since proposal generation.")
    applicable = check_patch_applicability(proposal.diff, source_files)
    if not applicable.applicable:
        raise ValueError(applicable.message)
    started = time.monotonic()
    application_succeeded = False

    def recover() -> tuple[bool, str | None]:
        rollback = subprocess.run(
            ["git", "apply", "--ignore-space-change", "-R", "-"], cwd=root,
            input=proposal.diff, capture_output=True, text=True,
            timeout=10, check=False,
        )
        recovered = rollback.returncode == 0
        return recovered, None if recovered else (rollback.stderr.strip() or "Rollback failed")

    try:
        subprocess.run(["git", "apply", "--ignore-space-change", "-"], cwd=root, input=proposal.diff,
                       capture_output=True, text=True, timeout=10, check=True)
        application_succeeded = True
        verification = None
        if tests:
            # Tests are explicit argument vectors, never shell strings.
            result = subprocess.run(tests, cwd=root, capture_output=True, text=True,
                                    timeout=timeout, check=False)
            verification = {"passed": result.returncode == 0, "returncode": result.returncode,
                            "stdout": result.stdout[-4000:], "stderr": result.stderr[-4000:]}
        if verification and not verification["passed"]:
            recovered, recovery_error = recover()
            return {"applied": False, "application_succeeded": application_succeeded,
                    "verification": verification,
                    "recovered": recovered, "recovery_error": recovery_error,
                    "duration_seconds": round(time.monotonic() - started, 3)}
        regression = None
        regression_result = None
        if regression_tests:
            try:
                regression_result = subprocess.run(
                    regression_tests, cwd=root, capture_output=True, text=True,
                    timeout=timeout, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                recovered, recovery_error = recover()
                return {
                    "applied": False, "application_succeeded": application_succeeded,
                    "verification": verification,
                    "regression": True, "error": f"Regression tests timed out: {exc}",
                    "recovered": recovered, "recovery_error": recovery_error,
                    "duration_seconds": round(time.monotonic() - started, 3),
                }
            regression = regression_result.returncode != 0
            if regression:
                recovered, recovery_error = recover()
                return {
                    "applied": False, "application_succeeded": application_succeeded,
                    "verification": verification,
                    "regression": True, "regression_returncode": regression_result.returncode,
                    "regression_stdout": regression_result.stdout[-4000:],
                    "regression_stderr": regression_result.stderr[-4000:],
                    "recovered": recovered, "recovery_error": recovery_error,
                    "duration_seconds": round(time.monotonic() - started, 3),
                }
        return {"applied": True, "application_succeeded": application_succeeded,
                "verification": verification,
                "regression": regression,
                "duration_seconds": round(time.monotonic() - started, 3)}
    except subprocess.TimeoutExpired as exc:
        # Roll back only the exact approved patch, with git apply reverse.
        recovered, recovery_error = recover()
        return {"applied": False, "application_succeeded": application_succeeded,
                "error": f"Timed out: {exc}",
                "recovered": recovered, "recovery_error": recovery_error,
                "duration_seconds": round(time.monotonic() - started, 3)}
    except subprocess.CalledProcessError as exc:
        return {"applied": False, "error": exc.stderr or "Git could not apply the patch.",
                "recovered": True,
                "duration_seconds": round(time.monotonic() - started, 3)}
    except OSError as exc:
        recovered, recovery_error = recover()
        return {"applied": False, "application_succeeded": application_succeeded,
                "error": f"Execution failed: {exc}",
                "recovered": recovered, "recovery_error": recovery_error,
                "duration_seconds": round(time.monotonic() - started, 3)}


def write_execution_report(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = "# RepoPilot execution report\n\n```json\n" + json.dumps(report, indent=2) + "\n```\n"
    path.with_suffix(".md").write_text(md, encoding="utf-8")
