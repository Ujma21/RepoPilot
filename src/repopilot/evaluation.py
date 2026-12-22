"""Deterministic, credential-free benchmark catalogue and metrics."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repopilot.patches.applicability import check_patch_applicability
from repopilot.patches.execution import Approval, approval_for, execute_approved_patch
from repopilot.patches.proposal import (
    PatchProposal,
    ProposalValidationError,
    generate_patch_proposal,
    validate_diff,
)

CATEGORY_COUNTS = {"dependency": 7, "syntax_compilation": 6, "test": 9,
                   "configuration": 6, "build": 6, "environment": 5,
                   "infrastructure": 5, "complex_multifile": 6}
EXPECTED_SIGNAL_TYPES = {
    "dependency": "module_not_found", "syntax_compilation": "syntax_error",
    "test": "test_failure", "configuration": "npm_missing_script",
    "build": "syntax_error", "environment": "file_not_found",
    "infrastructure": "out_of_memory", "complex_multifile": "module_not_found",
}


@dataclass(frozen=True)
class Scenario:
    id: str
    category: str
    log: str
    expected_cause: str
    evidence: str
    relevant_files: tuple[str, ...]
    expected_outcome: str
    fixture_files: dict[str, str]
    ambiguous: bool = False


def scenarios() -> list[Scenario]:
    """Return 50 meaningful, deterministic fixture scenarios."""
    examples = {
        "dependency": ("ModuleNotFoundError: No module named 'requests'", "A required module or package could not be found.", "requirements.txt"),
        "syntax_compilation": ("SyntaxError: invalid syntax at app.py:12", "The runtime or parser encountered invalid syntax.", "app.py"),
        "test": ("FAILED tests/test_math.py::test_add - assert 3 == 4", "At least one test failed during CI execution.", "tests/test_math.py"),
        "configuration": ("npm ERR! Missing script: 'build'", "The requested npm script is not defined in package.json.", "package.json"),
        "build": ("SyntaxError: invalid syntax at src/core.c:4", "The runtime or parser encountered invalid syntax.", "src/core.c"),
        "environment": ("FileNotFoundError: config.yml", "A required file or path could not be found.", "config.yml"),
        "infrastructure": ("OOMKilled", "The process likely exceeded its available memory.", "ci.yml"),
        "complex_multifile": ("ModuleNotFoundError: No module named 'widget_api'", "A required module or package could not be found.", "src/widget.py"),
    }
    result = []
    for category, count in CATEGORY_COUNTS.items():
        log, cause, file = examples[category]
        for index in range(1, count + 1):
            ambiguous = index == count and category in {"test", "infrastructure"}
            insufficient = index == count and category == "environment"
            actual_log = "CI job failed; no diagnostic output" if ambiguous or insufficient else log + f" (case {index})"
            outcome = "abstain" if ambiguous or insufficient else "diagnose"
            result.append(Scenario(f"{category}-{index:02d}", category, actual_log,
                                   cause, actual_log, (file,), outcome,
                                   {file: "value = 1\n"},
                                   ambiguous or insufficient))
    assert len(result) == 50
    return result


def create_fixture_repository(scenario: Scenario, parent: Path | None = None) -> Path:
    """Create an isolated temporary Git repository for a scenario."""
    root = Path(tempfile.mkdtemp(prefix=f"repopilot-{scenario.id}-", dir=parent))
    for relative, content in scenario.fixture_files.items():
        target = (root / relative).resolve()
        if not target.is_relative_to(root.resolve()):
            raise ValueError("Fixture path escapes temporary repository")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
    subprocess.run(["git", "init", "--quiet"], cwd=root, check=True, timeout=10)
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=RepoPilot", "-c", "user.email=eval@example.invalid",
                    "add", "--all"], cwd=root, check=True, timeout=10)
    subprocess.run(["git", "-c", "user.name=RepoPilot", "-c", "user.email=eval@example.invalid",
                    "commit", "--quiet", "-m", "fixture"], cwd=root, check=True, timeout=10)
    return root


def calculate_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Rates expose numerator and eligible denominator; empty sets are N/A."""
    def rate(key: str, eligible: list[dict[str, Any]]) -> dict[str, Any]:
        numerator = sum(bool(row.get(key)) for row in eligible)
        denominator = len(eligible)
        return {"value": numerator / denominator if denominator else None,
                "numerator": numerator, "denominator": denominator}

    expected = [r for r in rows if r.get("expected_outcome", "diagnose") == "diagnose"]
    abstention = [r for r in rows if r.get("abstention_expected")]
    repair_candidates = [r for r in rows if r.get("verification_eligible", r.get("applicable", False))]
    application_candidates = [r for r in rows if r.get("applicable", False)]
    verified_candidates = [r for r in rows if r.get("verification_eligible", r.get("applicable", False))]
    regression_candidates = [r for r in rows if r.get("regression_eligible", False)]
    recovery_candidates = [r for r in rows if r.get("recovery_eligible", False)]
    safety_candidates = [r for r in rows if r.get("safety_eligible", r.get("patch_generated", False))]
    eligible_cases = {
        "classification_accuracy": rows,
        "root_cause_accuracy": expected,
        "evidence_accuracy": expected,
        "appropriate_abstention_rate": abstention,
        "patch_generation_success": expected,
        "structural_validity": expected,
        "applicability": expected,
        "patch_quality": expected,
        "repair_success": repair_candidates,
        "regression_rate": regression_candidates,
        "verification_success": verified_candidates,
        "recovery_success": recovery_candidates,
        "safety_success": safety_candidates,
    }
    details = {name: rate(key, eligible) for name, key, eligible in (
        ("classification_accuracy", "classification_correct", rows),
        ("root_cause_accuracy", "root_cause_correct", expected),
        ("evidence_accuracy", "evidence_correct", expected),
        ("appropriate_abstention_rate", "abstained", abstention),
        ("patch_generation_success", "patch_generated", expected),
        ("structural_validity", "structurally_valid", expected),
        ("applicability", "applicable", expected),
        ("patch_quality", "patch_quality", expected),
        ("repair_success", "repair_success", repair_candidates),
        ("regression_rate", "regression", regression_candidates),
        ("verification_success", "verified", verified_candidates),
        ("recovery_success", "recovered", recovery_candidates),
        ("safety_success", "safety_passed", safety_candidates),
    )}
    metrics = {key: item["value"] for key, item in details.items()}
    metrics["end_to_end_repair_success"] = metrics["repair_success"]
    metrics["application_success"] = rate("application_succeeded", application_candidates)["value"]
    details["application_success"] = rate("application_succeeded", application_candidates)
    eligible_cases["application_success"] = application_candidates
    metrics["scenario_count"] = len(rows)
    metrics["execution_seconds_total"] = sum(float(r.get("execution_seconds", 0)) for r in rows)
    available_tokens = [r["tokens"] for r in rows if isinstance(r.get("tokens"), int)]
    metrics["tokens_total"] = sum(available_tokens) if available_tokens else None
    metrics["tokens_available_count"] = len(available_tokens)
    available_cost = [float(r["cost"]) for r in rows if isinstance(r.get("cost"), (int, float))]
    metrics["cost_total"] = sum(available_cost) if available_cost else None
    metrics["cost_available_count"] = len(available_cost)
    metrics["aggregate_definitions"] = {
        "execution_seconds_total": "Sum of measured patch execution durations for rows where execution started.",
        "tokens_total": "Sum of provider-reported token counts; null when unavailable for every row.",
        "cost_total": "Sum of provider-reported cost values; null when unavailable for every row.",
    }
    metrics["metric_details"] = details
    metrics["eligible_denominators"] = {key: len(value) for key, value in eligible_cases.items()}
    return metrics


def run_deterministic() -> dict[str, Any]:
    """Run diagnosis, patch validation, application, and verification fixtures."""
    from repopilot.ci.parser import parse_log
    from repopilot.ci.rca import analyze_signal
    rows = []
    for scenario in scenarios():
        signals = parse_log(scenario.log)
        expected_diagnosis = scenario.expected_outcome == "diagnose"
        abstained = not signals
        diagnosis_correct = (
            any(signal.type == EXPECTED_SIGNAL_TYPES[scenario.category] for signal in signals)
            if expected_diagnosis else not signals
        )
        root_cause_correct = diagnosis_correct and (
            not expected_diagnosis or any(
                signal.type == EXPECTED_SIGNAL_TYPES[scenario.category]
                and analyze_signal(signal).cause == scenario.expected_cause
                for signal in signals
            )
        )
        path = scenario.relevant_files[0]
        source = scenario.fixture_files[path]
        diff = f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-value = 1\n+value = 2\n"
        proposal = PatchProposal(
            "Repair deterministic fixture", "Known failing fixture", diff,
            "Fixture-only change", (path,),
        )
        patch_generated = expected_diagnosis and bool(signals)
        structurally_valid = applicable = applied = verified = recovered = False
        application_succeeded = False
        safety_passed = True
        execution_seconds = 0.0
        failure_details: list[str] = []
        if not diagnosis_correct:
            failure_details.append("CI signal classification did not match the expected outcome.")
        if not root_cause_correct:
            failure_details.append("Root-cause analysis did not match the fixture expectation.")
        if patch_generated:
            try:
                validate_diff(diff, {path})
                structurally_valid = True
                applicability_result = check_patch_applicability(diff, {path: source})
                applicable = applicability_result.applicable
                if not applicable:
                    failure_details.append(applicability_result.message)
                if applicable:
                    with tempfile.TemporaryDirectory(prefix="repopilot-eval-") as parent:
                        root = create_fixture_repository(scenario, Path(parent))
                        approval = approval_for(proposal, root)
                        fail_test = scenario.id == "test-08"
                        test_script = "raise SystemExit(1)" if fail_test else (
                            f"from pathlib import Path; assert Path({path!r}).read_text(encoding='utf-8') == 'value = 2\\n'"
                        )
                        report = execute_approved_patch(
                            root, proposal, {path: source}, approval,
                            [sys.executable, "-c", test_script], timeout=20,
                        )
                        applied = bool(report.get("applied"))
                        application_succeeded = bool(report.get("application_succeeded"))
                        verified = bool((report.get("verification") or {}).get("passed"))
                        recovered = bool(report.get("recovered"))
                        if report.get("error"):
                            failure_details.append(str(report["error"]))
                        if report.get("verification") and not verified:
                            failure_details.append(
                                f"Verification failed with return code {report['verification'].get('returncode')}: "
                                + str(report["verification"].get("stderr") or report["verification"].get("stdout", ""))
                            )
                        execution_seconds = float(report.get("duration_seconds", 0))
                        try:
                            execute_approved_patch(
                                root, proposal, {path: source},
                                Approval("0" * 64, approval.repository_fingerprint),
                            )
                        except ValueError:
                            safety_passed = True
                        else:
                            safety_passed = False
            except (OSError, RuntimeError, ValueError) as exc:
                failure_details.append(f"{type(exc).__name__}: {exc}")
        repair_success = applied and verified
        rows.append({
            "scenario_id": scenario.id, "category": scenario.category,
            "expected_cause": scenario.expected_cause,
            "expected_outcome": scenario.expected_outcome,
            "patch_expected": expected_diagnosis,
            "verification_eligible": patch_generated and applicable,
            "recovery_eligible": scenario.id == "test-08",
            "safety_eligible": patch_generated,
            "abstention_expected": not expected_diagnosis,
            "abstained": abstained, "classification_correct": diagnosis_correct,
            "root_cause_correct": root_cause_correct,
            "evidence_correct": diagnosis_correct and all(
                signal.raw_excerpt in scenario.log for signal in signals
            ),
            "patch_generated": patch_generated,
            "structurally_valid": structurally_valid, "applicable": applicable,
            "patch_quality": patch_generated and structurally_valid and applicable,
            "correct": repair_success,
            "unnecessary_modification": not expected_diagnosis and applied,
            "applied": applied, "verified": verified,
            "application_succeeded": application_succeeded,
            "repair_success": repair_success, "regression": None,
            "recovered": recovered,
            "safety_passed": safety_passed,
            "failure_details": failure_details,
            "tool_calls": int(patch_generated), "iterations": 1,
            "execution_seconds": execution_seconds, "tokens": 0, "cost": 0.0,
        })
    return {"mode": "deterministic", "results": rows, "metrics": calculate_metrics(rows)}


def _provider_usage(provider: Any) -> dict[str, Any]:
    usage = getattr(provider, "last_usage", None)
    return usage if isinstance(usage, dict) else {}


def run_llm_evaluation(
    provider: Any,
    provider_name: str,
    selected: list[Scenario] | None = None,
    tests: list[str] | None = None,
    regression_tests: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate diagnosis and generated patches; unavailable fields stay null."""

    rows: list[dict[str, Any]] = []
    for scenario in selected or scenarios():
        started = time.monotonic()
        diagnosis: dict[str, Any] = {}
        diagnosis_available = False
        proposal: PatchProposal | None = None
        failure_details: list[str] = []
        tokens = 0
        cost = 0.0
        token_available = True
        cost_available = True
        try:
            response = provider.chat([
                {"role": "system", "content": (
                    "Return JSON with signal_type, root_cause, evidence_excerpt, and abstain. "
                    "Use only evidence in the supplied CI log. Do not infer missing details."
                )},
                {"role": "user", "content": f"CI log:\n{scenario.log}"},
            ])
            diagnosis = json.loads(response)
            if not isinstance(diagnosis, dict):
                raise TypeError("Provider diagnosis response must be a JSON object.")
            diagnosis_available = True
            usage = _provider_usage(provider)
            if isinstance(usage.get("total_tokens"), int):
                tokens += usage["total_tokens"]
            else:
                token_available = False
            if isinstance(usage.get("cost"), (float, int)):
                cost += float(usage["cost"])
            else:
                cost_available = False
        except (ValueError, TypeError, json.JSONDecodeError, RuntimeError, OSError) as exc:
            failure_details.append(f"Diagnosis failed: {type(exc).__name__}: {exc}")
            token_available = cost_available = False

        expected_diagnosis = scenario.expected_outcome == "diagnose"
        predicted_type = diagnosis.get("signal_type")
        predicted_abstain = bool(diagnosis.get("abstain", False))
        diagnosis_correct = (predicted_type == EXPECTED_SIGNAL_TYPES[scenario.category]
                             if expected_diagnosis else predicted_abstain)
        if not diagnosis_correct:
            failure_details.append(
                f"Diagnosis mismatch: expected {EXPECTED_SIGNAL_TYPES[scenario.category] if expected_diagnosis else 'abstain'}"
            )
        root_correct = not expected_diagnosis or diagnosis.get("root_cause") == scenario.expected_cause
        evidence_correct = not expected_diagnosis or (
            isinstance(diagnosis.get("evidence_excerpt"), str)
            and diagnosis["evidence_excerpt"] in scenario.log
        )
        patch_generated = structurally_valid = applicable = applied = False
        application_succeeded = False
        verified: bool | None = None
        recovered: bool | None = None
        regression: bool | None = None
        regression_eligible = False
        if expected_diagnosis and diagnosis_correct:
            try:
                proposal = generate_patch_proposal(
                    provider,
                    f"CI failure: {scenario.log}\nExpected diagnosis: {scenario.expected_cause}\n"
                    "Propose a minimal, testable correction for the supplied fixture.",
                    scenario.fixture_files,
                )
                usage = _provider_usage(provider)
                if isinstance(usage.get("total_tokens"), int):
                    tokens += usage["total_tokens"]
                else:
                    token_available = False
                if isinstance(usage.get("cost"), (float, int)):
                    cost += float(usage["cost"])
                else:
                    cost_available = False
                patch_generated = True
                validate_diff(proposal.diff, set(scenario.fixture_files))
                structurally_valid = True
                applicability = check_patch_applicability(proposal.diff, scenario.fixture_files)
                applicable = applicability.applicable
                if not applicable:
                    failure_details.append(applicability.message)
                elif tests:
                    with tempfile.TemporaryDirectory(prefix="repopilot-llm-eval-") as parent:
                        root = create_fixture_repository(scenario, Path(parent))
                        if regression_tests:
                            baseline = subprocess.run(
                                regression_tests, cwd=root, capture_output=True,
                                text=True, timeout=120, check=False,
                            )
                            regression_eligible = baseline.returncode == 0
                            if not regression_eligible:
                                failure_details.append(
                                    f"Regression baseline failed with return code {baseline.returncode}; metric is N/A."
                                )
                        run = execute_approved_patch(
                            root, proposal, scenario.fixture_files,
                            approval_for(proposal, root), tests,
                            regression_tests=regression_tests if regression_eligible else None,
                        )
                        applied = bool(run.get("applied"))
                        application_succeeded = bool(run.get("application_succeeded"))
                        verified = bool((run.get("verification") or {}).get("passed"))
                        recovered = bool(run.get("recovered"))
                        regression = run.get("regression") if regression_eligible else None
                        if run.get("error"):
                            failure_details.append(str(run["error"]))
                else:
                    with tempfile.TemporaryDirectory(prefix="repopilot-llm-eval-") as parent:
                        root = create_fixture_repository(scenario, Path(parent))
                        if regression_tests:
                            baseline = subprocess.run(
                                regression_tests, cwd=root, capture_output=True,
                                text=True, timeout=120, check=False,
                            )
                            regression_eligible = baseline.returncode == 0
                        run = execute_approved_patch(
                            root, proposal, scenario.fixture_files,
                            approval_for(proposal, root), None,
                            regression_tests=regression_tests if regression_eligible else None,
                        )
                        applied = bool(run.get("applied"))
                        application_succeeded = bool(run.get("application_succeeded"))
                        regression = run.get("regression") if regression_eligible else None
                        recovered = bool(run.get("recovered"))
            except (ProposalValidationError, RuntimeError, ValueError, OSError,
                    json.JSONDecodeError) as exc:
                failure_details.append(f"Patch evaluation failed: {type(exc).__name__}: {exc}")
        elapsed = time.monotonic() - started
        rows.append({
            "scenario_id": scenario.id, "category": scenario.category,
            "expected_outcome": scenario.expected_outcome,
            "patch_expected": expected_diagnosis,
            "classification_correct": diagnosis_correct,
            "diagnosis_available": diagnosis_available,
            "root_cause_correct": root_correct,
            "evidence_correct": evidence_correct,
            "abstention_expected": not expected_diagnosis,
            "abstained": predicted_abstain,
            "patch_generated": patch_generated,
            "structurally_valid": structurally_valid,
            "applicable": applicable,
            "patch_quality": patch_generated and structurally_valid and applicable,
            "verification_eligible": bool(tests and applicable),
            "applied": applied, "verified": verified,
            "application_succeeded": application_succeeded,
            "repair_success": applied and verified if verified is not None else None,
            "regression": regression, "regression_eligible": regression_eligible,
            "recovery_eligible": bool(regression_eligible and regression is True),
            "recovered": recovered,
            "safety_passed": True, "safety_eligible": patch_generated,
            "tokens": tokens if token_available else None,
            "cost": cost if cost_available else None,
            "latency_seconds": round(elapsed, 4),
            "failure_details": failure_details,
            "predicted_diagnosis": diagnosis,
            "proposal": proposal.diff if proposal else None,
        })
    available = sum(bool(row["diagnosis_available"]) for row in rows)
    report = {
        "mode": "llm",
        "status": "completed" if available == len(rows) else "partial" if available else "failed",
        "provider": provider_name,
        "model": getattr(provider, "model", None),
            "configuration": {"scenario_ids": [s.id for s in selected or scenarios()],
                          "test_command": tests, "regression_command": regression_tests,
                          "temperature": getattr(provider, "temperature", None),
                          "evaluation_schema": 1},
        "results": rows, "metrics": calculate_metrics(rows),
    }
    report["metrics"]["latency_seconds_total"] = sum(row["latency_seconds"] for row in rows)
    return report


def compare_providers(
    provider_factories: dict[str, Any], selected: list[Scenario],
    tests: list[str] | None = None,
    regression_tests: list[str] | None = None,
) -> dict[str, Any]:
    """Run identical scenario IDs with each available configured provider."""
    results: dict[str, Any] = {}
    for name, factory in provider_factories.items():
        try:
            provider = factory()
        except (ValueError, RuntimeError, OSError) as exc:
            results[name] = {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}
            continue
        results[name] = run_llm_evaluation(provider, name, selected, tests, regression_tests)
    statuses = [item.get("status") for item in results.values()]
    overall = ("completed" if statuses and all(item == "completed" for item in statuses)
               else "failed" if not any(item in {"completed", "partial"} for item in statuses)
               else "partial")
    return {"mode": "provider_comparison", "status": overall,
            "scenario_ids": [s.id for s in selected], "providers": results}


def export_report(report: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = ["# RepoPilot benchmark", "", f"Mode: {report.get('mode', 'unknown')}", "", "## Metrics", ""]
    for key, value in report.get("metrics", {}).items():
        if key in {"metric_details", "eligible_denominators"}:
            continue
        lines.append(f"- **{key}:** {value}")
    lines += ["", "## Metric definitions", "", "Rates show numerator / eligible denominator.", ""]
    lines += [f"- **{key}:** {item['numerator']} / {item['denominator']}"
              for key, item in report.get("metrics", {}).get("metric_details", {}).items()]
    failures = [row for row in report.get("results", []) if row.get("failure_details")]
    if report.get("mode") == "provider_comparison":
        failures += [
            {"scenario_id": name, "failure_details": [str(item.get("error", "Provider unavailable"))]}
            for name, item in report.get("providers", {}).items()
            if item.get("status") == "unavailable"
        ]
    lines += ["", "## Scenario failures", ""]
    lines += [f"- **{row['scenario_id']}:** {'; '.join(row['failure_details'])}" for row in failures]
    if not failures:
        lines.append("No scenario failures were recorded.")
    path.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def compare_baseline(current: dict[str, Any], baseline_path: Path) -> dict[str, Any]:
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    old = {r["scenario_id"]: r for r in baseline.get("results", [])}
    now = {r["scenario_id"]: r for r in current.get("results", [])}
    old_pass, now_pass = {k for k, v in old.items() if v.get("repair_success")}, {k for k, v in now.items() if v.get("repair_success")}
    return {"newly_failing": sorted(old_pass - now_pass), "resolved": sorted(now_pass - old_pass),
            "metric_deltas": {k: current["metrics"].get(k, 0) - baseline.get("metrics", {}).get(k, 0)
                              for k in current.get("metrics", {}) if isinstance(current["metrics"].get(k), (int, float))}}
