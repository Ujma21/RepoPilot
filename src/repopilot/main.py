
import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from repopilot.ci.parser import parse_log
from repopilot.ci.rca import analyze_signal
from repopilot.core.agent import Agent
from repopilot.integrations.github_client import GitHubAPIError, GitHubClient
from repopilot.patches.execution import (
    approval_for,
    execute_approved_patch,
    write_execution_report,
)
from repopilot.patches.proposal import (
    ProposalValidationError,
    generate_patch_proposal,
)
from repopilot.providers.gemini_adapter import GeminiAdapter
from repopilot.tools.git_tools import list_repo_files, read_repo_file

MAX_FAILED_JOBS_TO_INSPECT = 5


def benchmark(argv: list[str]) -> int:
    """Run the credential-free deterministic scenario suite and export it."""
    from repopilot.evaluation import (
        compare_providers,
        export_report,
        run_deterministic,
        run_llm_evaluation,
        scenarios,
    )
    parser = argparse.ArgumentParser(prog="repopilot benchmark")
    parser.add_argument("--scenario")
    parser.add_argument("--category")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--provider", choices=["gemini", "ollama", "compare"])
    parser.add_argument("--mode", choices=["deterministic", "llm"], default="deterministic")
    parser.add_argument("--output", type=Path, default=Path("benchmark-report.json"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--test-arg", action="append", help="Repeat for each verification command argument in LLM mode.")
    parser.add_argument("--regression-arg", action="append", help="Repeat for each known-passing regression command argument.")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    catalogue = scenarios()
    if args.scenario:
        catalogue = [s for s in catalogue if s.id == args.scenario]
    if args.category:
        catalogue = [s for s in catalogue if s.category == args.category]
    if not catalogue:
        parser.error("No scenarios match the requested selection.")
    from repopilot.evaluation import calculate_metrics
    selected = [s for s in catalogue]
    if args.mode == "llm":
        if not args.provider:
            parser.error("LLM mode requires --provider gemini, ollama, or compare.")
        factories = {
            "gemini": lambda: GeminiAdapter(),
        }
        from repopilot.providers.ollama_adapter import OllamaAdapter
        factories["ollama"] = lambda: OllamaAdapter()
        if args.provider == "compare":
            report = compare_providers(factories, selected, args.test_arg, args.regression_arg)
        else:
            name = args.provider
            try:
                provider = factories[name]()
            except (ValueError, RuntimeError, OSError) as exc:
                report = {"mode": "llm", "provider": name, "status": "unavailable",
                          "error": f"{type(exc).__name__}: {exc}", "results": [], "metrics": {}}
            else:
                report = run_llm_evaluation(provider, name, selected, args.test_arg, args.regression_arg)
        export_report(report, args.output)
        status = report.get("status", "completed")
        if report.get("mode") == "provider_comparison":
            provider_status = ", ".join(f"{name}={item['status']}" for name, item in report["providers"].items())
            print(f"Provider results: {provider_status}")
        print(f"LLM evaluation status: {status}; report: {args.output}")
        return 0 if status == "completed" else 2

    reports = []
    for _ in range(args.repeat):
        full = run_deterministic()
        selected = {s.id for s in catalogue}
        rows = [r for r in full["results"] if r["scenario_id"] in selected]
        reports.append({"mode": "deterministic", "results": rows, "metrics": calculate_metrics(rows)})
    report = reports[-1]
    report["repeat_count"] = args.repeat
    report["provider"] = None
    if args.baseline:
        from repopilot.evaluation import compare_baseline
        report["regression_comparison"] = compare_baseline(report, args.baseline)
    export_report(report, args.output)
    print(f"Evaluated {len(report['results'])} scenarios x {args.repeat}; report: {args.output}")
    return 0


def _github_repository(repo_path: Path) -> str:
    """Resolve the GitHub owner/repository from the local origin URL."""
    import subprocess

    result = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=repo_path,
        capture_output=True, text=True, timeout=10, check=False,
    )
    if result.returncode:
        raise ValueError("Could not identify the GitHub repository from origin.")
    remote = result.stdout.strip()
    match = re.search(r"(?:github\.com[:/])([^/]+/[^/]+?)(?:\.git)?$", remote)
    if not match:
        raise ValueError("The repository origin is not a GitHub URL.")
    return match.group(1)


def propose_fix(argv: list[str]) -> int:
    """Generate a read-only patch proposal for a GitHub Actions failure."""
    load_dotenv()
    parser = argparse.ArgumentParser(prog="repopilot propose-fix")
    parser.add_argument("--repo", required=True, help="Local repository directory.")
    parser.add_argument("--run-id", required=True, type=int, help="GitHub Actions run ID.")
    parser.add_argument("--apply", action="store_true", help="Ask for explicit approval, then apply and verify the exact proposal.")
    parser.add_argument("--test-arg", action="append", help="Test command argument; repeat for each argument. Defaults to pytest.")
    args = parser.parse_args(argv)
    if args.run_id <= 0:
        parser.error("--run-id must be a positive integer.")

    repo_path = Path(args.repo).expanduser().resolve()
    if not repo_path.is_dir():
        print(f"RepoPilot propose-fix error: repository directory does not exist: {repo_path}", file=sys.stderr)
        return 1

    try:
        github_repo = _github_repository(repo_path)
        with GitHubClient() as client:
            run_info = client.get_run(github_repo, args.run_id)
            remote_repo = (run_info.get("repository") or {}).get("full_name")
            if remote_repo and remote_repo.casefold() != github_repo.casefold():
                print(f"Repository mismatch: run belongs to {remote_repo}, but --repo origin is {github_repo}.", file=sys.stderr)
                return 1
            jobs = client.get_jobs(github_repo, args.run_id)
            failed_jobs = [job for job in jobs if job.get("conclusion") == "failure"]
            if not failed_jobs:
                print("No failed jobs were found in this run.", file=sys.stderr)
                return 1

            signals = []
            for job in failed_jobs[:MAX_FAILED_JOBS_TO_INSPECT]:
                job_id = job.get("id")
                if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id <= 0:
                    continue
                logs = client.get_job_logs(github_repo, job_id)
                signals.extend(parse_log(logs))

        if not signals:
            print("No recognized failure signatures were found in the run logs.", file=sys.stderr)
            return 1

        analyses = [analyze_signal(signal) for signal in signals]
        evidence = "\n\n".join(
            f"Failure: {signal.type}: {signal.message}\n"
            f"Root cause: {analysis.cause}\nEvidence: {signal.raw_excerpt}"
            for signal, analysis in zip(signals, analyses)
        )

        old_cwd = Path.cwd()
        try:
            os.chdir(repo_path)
            listing = list_repo_files()
            if not listing.get("success"):
                raise RuntimeError(listing.get("error", "Could not inspect repository."))
            paths = listing["files"]
            candidates: list[str] = []
            for signal in signals:
                if signal.file:
                    normalized = signal.file.replace("\\", "/").lstrip("./")
                    if normalized in paths:
                        candidates.append(normalized)
                    else:
                        basename = Path(normalized).name
                        candidates.extend(p for p in paths if Path(p).name == basename)
            if not candidates:
                candidates = [p for p in paths if Path(p).suffix.lower() in {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java"}][:8]
            source_files = {}
            for path in dict.fromkeys(candidates[:8]):
                result = read_repo_file({"path": path})
                if result.get("success"):
                    source_files[result["path"]] = result["content"]
        finally:
            os.chdir(old_cwd)

        if not source_files:
            raise ValueError("No safe repository source files were found for the failure.")
        provider = GeminiAdapter()
        proposal = generate_patch_proposal(provider, evidence, source_files)
        print("RepoPilot - CI Fix Proposal")
        print(f"Repository: {github_repo}\nRun ID: {args.run_id}")
        print("\nFailure summary:")
        for signal, analysis in zip(signals, analyses):
            print(f"- {signal.type}: {signal.message}; likely cause: {analysis.cause}")
        print(f"\nProposal: {proposal.summary}\n\nRationale:\n{proposal.rationale}")
        print("\nAffected files:\n" + "\n".join(f"- {path}" for path in proposal.files))
        print(f"\nUnified diff:\n{proposal.diff}\n\nRisks:\n{proposal.risks}")
        if args.apply:
            approval = approval_for(proposal, repo_path)
            print("\nApproval is bound to this exact patch and repository state.")
            print(f"Patch SHA-256: {approval.patch_hash}")
            print(f"Repository fingerprint: {approval.repository_fingerprint}")
            print(f"Verification command: {args.test_arg or [sys.executable, '-m', 'pytest', '-q']}")
            if input("Type APPLY to approve this exact change: ").strip() != "APPLY":
                print("Approval rejected; no files were modified.")
                return 1
            report = execute_approved_patch(
                repo_path, proposal, source_files, approval,
                args.test_arg or [sys.executable, "-m", "pytest", "-q"],
            )
            report.update({"repository": github_repo, "run_id": args.run_id,
                           "patch_hash": approval.patch_hash,
                           "repository_fingerprint": approval.repository_fingerprint})
            report_path = repo_path / ".runs" / f"repair-{args.run_id}.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            write_execution_report(report_path, report)
            print(f"\nExecution report: {report_path}")
            print(json.dumps(report, indent=2))
            return 0 if report.get("applied") else 1

        print("\nThis proposal is review-only; no files were modified.")
        return 0
    except ProposalValidationError as exc:
        print(f"RepoPilot proposal validation error: {exc}", file=sys.stderr)
        return 1
    except (GitHubAPIError, ValueError, RuntimeError, OSError) as exc:
        print(f"RepoPilot propose-fix error: {exc}", file=sys.stderr)
        return 1


def diagnose(argv: list[str]) -> int:
    """Diagnose a GitHub Actions run using deterministic analysis."""
    load_dotenv()

    parser = argparse.ArgumentParser(
        prog="repopilot diagnose",
        description=(
            "Diagnose a GitHub Actions workflow run using deterministic "
            "patterns and root-cause analysis."
        ),
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="GitHub repository in owner/repository format.",
    )
    parser.add_argument(
        "--run-id",
        required=True,
        type=int,
        help="GitHub Actions workflow run ID.",
    )
    args = parser.parse_args(argv)

    if args.run_id <= 0:
        parser.error("--run-id must be a positive integer.")

    try:
        with GitHubClient() as client:
            run_info = client.get_run(args.repo, args.run_id)
            jobs = client.get_jobs(args.repo, args.run_id)

            print("\nRepoPilot - CI Failure Diagnosis")
            print("=" * 36)
            print(f"Repository: {args.repo}")
            print(f"Run ID:     {args.run_id}")
            print(f"Workflow:   {run_info.get('name', 'Unknown')}")
            print(f"Status:     {run_info.get('status', 'Unknown')}")
            print(
                f"Conclusion: {run_info.get('conclusion') or 'Pending'}"
            )

            failed_jobs = [
                job for job in jobs
                if job.get("conclusion") == "failure"
            ]

            if not failed_jobs:
                print("\nNo failed jobs were found in this run.")
                return 0

            print(f"\nFailed jobs: {len(failed_jobs)}")
            print(
                f"Inspecting up to {MAX_FAILED_JOBS_TO_INSPECT} "
                "failed jobs."
            )

            all_signals = 0

            for job in failed_jobs[:MAX_FAILED_JOBS_TO_INSPECT]:
                job_id = job.get("id")
                job_name = job.get("name", "Unknown job")

                print(f"\n--- Job: {job_name} (ID: {job_id}) ---")

                if (
                    isinstance(job_id, bool)
                    or not isinstance(job_id, int)
                    or job_id <= 0
                ):
                    print("Skipped: GitHub returned an invalid job ID.")
                    continue

                try:
                    logs = client.get_job_logs(args.repo, job_id)
                except GitHubAPIError as exc:
                    print(f"Could not retrieve job logs: {exc}")
                    continue

                signals = parse_log(logs)

                if not signals:
                    print("No recognized failure signatures found.")
                    continue

                all_signals += len(signals)

                for index, signal in enumerate(signals, start=1):
                    print(f"\nFailure {index}: {signal.type}")
                    print(f"  Message:    {signal.message}")
                    print(f"  Confidence: {signal.confidence:.0%}")

                    if signal.file:
                        location = signal.file
                        if signal.line is not None:
                            location += f":{signal.line}"
                        print(f"  Location:   {location}")

                    print("  Log excerpt:")
                    for line in signal.raw_excerpt.splitlines():
                        print(f"    {line}")

                    # RCA is read-only and uses the parsed signal.
                    analysis = analyze_signal(signal)

                    print("\n  Root-Cause Analysis:")
                    print(f"    Likely cause: {analysis.cause}")
                    print(
                        f"    Component:    "
                        f"{analysis.affected_component}"
                    )
                    print(
                        f"    Confidence:   "
                        f"{analysis.confidence:.0%}"
                    )
                    print(
                        f"    Next step:    "
                        f"{analysis.recommended_action}"
                    )

            print("\n" + "=" * 36)

            if all_signals:
                print(
                    f"Diagnosis complete: {all_signals} "
                    "signal(s) detected."
                )
            else:
                print(
                    "Diagnosis complete: no recognized failure "
                    "signatures were detected in the available logs."
                )

            print(
                "Analysis method: deterministic patterns and RCA "
                "(no LLM used for CI diagnosis)."
            )
            return 0

    except (GitHubAPIError, ValueError) as exc:
        print(f"RepoPilot diagnosis error: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """Preserve the existing RepoPilot agent CLI."""
    argv = sys.argv[1:]

    if argv and argv[0] == "benchmark":
        raise SystemExit(benchmark(argv[1:]))

    if argv and argv[0] == "diagnose":
        raise SystemExit(diagnose(argv[1:]))
    if argv and argv[0] == "propose-fix":
        raise SystemExit(propose_fix(argv[1:]))

    parser = argparse.ArgumentParser(
        description="RepoPilot: a measurable, human-controllable agent."
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Repository directory (defaults to current directory).",
    )
    parser.add_argument("--repair-run-id", type=int, help="Start approval-gated ReAct repair for this GitHub Actions run.")
    parser.add_argument("--github-repo", help="GitHub owner/repository; defaults to the local origin.")
    parser.add_argument("--test-arg", action="append", help="Repeat for each verification command argument.")
    parser.add_argument(
        "question",
        nargs="*",
        help="Question to ask RepoPilot.",
    )

    args = parser.parse_args(argv)
    repo_path = args.repo.resolve()

    if not repo_path.is_dir():
        parser.error(f"Repository directory does not exist: {repo_path}")

    os.chdir(repo_path)

    question = " ".join(args.question).strip()
    if not question:
        question = "Check the current repository status and explain it."

    try:
        provider = GeminiAdapter()
        agent = Agent(provider=provider, max_steps=5)
        print("\nRepoPilot is investigating...\n")

        def approve(presentation: dict[str, Any]) -> bool:
            proposal = presentation["proposal"]
            print("CI evidence and root-cause analysis:")
            for failure in presentation["failures"]:
                print(f"- {failure['type']}: {failure['message']} — {failure['root_cause']}")
                print(f"  Evidence: {failure['evidence']}")
            print(f"\nProposal: {proposal.summary}\n{proposal.rationale}")
            print(f"\nUnified diff:\n{proposal.diff}\nRisks: {proposal.risks}")
            print(f"\nPatch SHA-256: {presentation['patch_hash']}")
            print(f"Repository fingerprint: {presentation['repository_fingerprint']}")
            return input("Type APPLY to approve this exact patch: ").strip() == "APPLY"

        if args.repair_run_id is None:
            print(agent.run(question, approve, args.test_arg))
        else:
            if args.repair_run_id <= 0:
                parser.error("--repair-run-id must be positive.")
            github_repo = args.github_repo or _github_repository(repo_path)

            report = agent.run_repair(
                github_repo, args.repair_run_id, approve, args.test_arg
            )
            print(json.dumps(report, indent=2, default=str))
            print(f"Execution report saved: {report['report_path']}")
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, f"RepoPilot error: {exc}\n")


if __name__ == "__main__":
    main()
