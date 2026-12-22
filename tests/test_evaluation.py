from repopilot.evaluation import (
    CATEGORY_COUNTS,
    calculate_metrics,
    compare_providers,
    run_deterministic,
    run_llm_evaluation,
    scenarios,
)


def test_catalogue_has_exact_category_distribution_and_reproducible_ids():
    first, second = scenarios(), scenarios()
    assert len(first) == 50
    assert [item.id for item in first] == [item.id for item in second]
    assert {key: sum(s.category == key for s in first) for key in CATEGORY_COUNTS} == CATEGORY_COUNTS
    assert all(s.log and s.fixture_files and s.expected_cause for s in first)


def test_metrics_use_total_scenario_denominator():
    metrics = calculate_metrics([{"classification_correct": True}, {}])
    assert metrics["classification_accuracy"] == 0.5
    assert metrics["scenario_count"] == 2


def test_metric_denominators_and_not_applicable_values():
    metrics = calculate_metrics([
        {"classification_correct": True, "expected_outcome": "diagnose",
         "recovery_eligible": False, "verification_eligible": False},
        {"classification_correct": False, "expected_outcome": "abstain",
         "abstention_expected": True, "abstained": True,
         "recovery_eligible": True, "recovered": True,
         "verification_eligible": False},
    ])
    assert metrics["classification_accuracy"] == 0.5
    assert metrics["recovery_success"] == 1.0
    assert metrics["metric_details"]["recovery_success"]["denominator"] == 1
    assert metrics["repair_success"] is None
    assert metrics["regression_rate"] is None


def test_deterministic_benchmark_exercises_repair_and_recovery():
    report = run_deterministic()
    assert len(report["results"]) == 50
    assert report["metrics"]["applicability"] > 0
    assert report["metrics"]["patch_quality"] > 0
    assert report["metrics"]["classification_accuracy"] == 1
    assert report["metrics"]["safety_success"] == 1
    assert report["metrics"]["recovery_success"] > 0
    assert report["metrics"]["end_to_end_repair_success"] > 0
    assert report["metrics"]["tokens_total"] == 0
    assert report["metrics"]["cost_total"] == 0


class _FixtureLLM:
    model = "fixture-model"

    def __init__(self):
        self.calls = 0
        self.last_usage = {"total_tokens": 12}

    def chat(self, messages):
        self.calls += 1
        if self.calls == 1:
            item = scenarios()[0]
            return __import__("json").dumps({
                "signal_type": "module_not_found",
                "root_cause": item.expected_cause,
                "evidence_excerpt": "ModuleNotFoundError: No module named 'requests'",
                "abstain": False,
            })
        return __import__("json").dumps({
            "summary": "Fixture repair", "rationale": "Known expected change",
            "risks": "Low", "diff": "--- a/requirements.txt\n+++ b/requirements.txt\n@@ -1 +1 @@\n-value = 1\n+value = 2\n",
        })


def test_llm_evaluation_tracks_provider_metadata_and_patch_checks():
    report = run_llm_evaluation(_FixtureLLM(), "fixture", scenarios()[:1])
    assert report["model"] == "fixture-model"
    assert report["results"][0]["structurally_valid"] is True
    assert report["results"][0]["applicable"] is True
    assert report["metrics"]["tokens_total"] == 24
    assert report["metrics"]["cost_total"] is None
    assert report["metrics"]["repair_success"] is None


def test_provider_comparison_records_unavailable_provider():
    report = compare_providers(
        {"missing": lambda: (_ for _ in ()).throw(ValueError("no credential")),
         "fixture": _FixtureLLM},
        scenarios()[:1],
    )
    assert report["providers"]["missing"]["status"] == "unavailable"
    assert report["providers"]["fixture"]["status"] == "completed"
    assert report["status"] == "partial"


def test_provider_runtime_failure_is_not_reported_as_completed():
    class BrokenProvider:
        model = "offline"

        def chat(self, messages):
            raise RuntimeError("server unavailable")

    report = run_llm_evaluation(BrokenProvider(), "offline", scenarios()[:1])
    assert report["status"] == "failed"
    assert "Diagnosis failed" in report["results"][0]["failure_details"][0]


def test_llm_regression_is_measured_only_after_passing_baseline():
    report = run_llm_evaluation(
        _FixtureLLM(), "fixture", scenarios()[:1],
        [__import__("sys").executable, "-c", "pass"],
        [__import__("sys").executable, "-c",
         "from pathlib import Path; assert Path('requirements.txt').read_text().strip() == 'value = 1'"],
    )
    row = report["results"][0]
    assert row["regression_eligible"] is True
    assert row["regression"] is True
    assert row["recovered"] is True
    assert report["metrics"]["regression_rate"] == 1
