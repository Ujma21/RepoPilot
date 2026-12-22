# RepoPilot 🤖

**A measurable, human-controllable AI agent for diagnosing and fixing CI failures.**

RepoPilot is a Python-based AI agent designed to inspect repositories, investigate CI failures, and assist with proposed fixes under human supervision. It uses a provider-independent architecture so the underlying language model can be changed without rewriting the agent's core logic.

> **Current status:** Foundation and read-only Git inspection implemented. Automated tests cover agent behavior, tool execution, provider message conversion, tracing, and failure handling. GitHub Actions diagnosis and automated fix generation are planned features.

## 🎯 Project Goals

* Build a lightweight ReAct-style AI agent without depending on a large agent framework.
* Separate agent logic from LLM provider integrations.
* Inspect repository state through controlled tools.
* Record execution events for debugging and evaluation.
* Keep consequential changes under human approval.
* Evaluate agent performance using reproducible test scenarios.

## 🏗️ Architecture

```text
RepoPilot
│
├── CLI
│   └── main.py
│
├── Core
│   ├── agent.py
│   └── tracing.py
│
├── Providers
│   ├── base.py
│   ├── gemini_adapter.py
│   └── ollama_adapter.py
│
├── Tools
│   └── git_tools.py
│
├── Tests
│   ├── test_agent.py
│   ├── test_providers.py
│   ├── test_tools.py
│   └── test_tracing.py
│
└── Evaluation
    └── harness.py
```

*The tree highlights the main project components; some files may be placeholders or under development.*

### Design principles

**Provider independence:** The core agent depends on the `LLMProvider` interface rather than directly importing a provider SDK.

**Controlled tool execution:** The currently implemented `git_status` tool performs read-only Git inspection.

**Observability:** Each run can record structured events, timings, tool outcomes, and an execution summary.

**Human control:** Repository-changing operations are not currently implemented. Future fix-generation and pull-request workflows will require explicit approval and safety checks.

## ⚙️ Technology Stack

| Component            | Technology                     |
| -------------------- | ------------------------------ |
| Language             | Python 3.12+                   |
| LLM integration      | Google Gemini API              |
| Provider abstraction | Custom `LLMProvider` interface |
| Data validation      | Pydantic                       |
| Configuration        | `python-dotenv`                |
| Testing              | pytest                         |
| Version control      | Git                            |
| Trace format         | JSON                           |

## 🚀 Getting Started

### 1. Prerequisites

* Python 3.12 or later
* Git
* A Gemini API key
* A supported Gemini model available to your API account

### 2. Create and activate a virtual environment

**Windows PowerShell:**

```powershell
cd D:\RepoPilot

python -m venv .venv

.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script execution, invoke the virtual environment's Python executable directly instead of changing system execution policies.

### 3. Install dependencies

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 4. Configure environment variables

Copy `.env.example` to `.env` if the example file exists:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and configure your credentials and model:

```dotenv
REPOPILOT_PROVIDER=gemini
GEMINI_API_KEY=your_api_key_here
GEMINI_MODEL=your_supported_model_name
```

Use a model currently available to your API account. Keep `.env` private and never commit your API key.

### 5. Run RepoPilot

Inspect the current repository:

```powershell
.\.venv\Scripts\python.exe -m repopilot.main --repo "D:\RepoPilot" "Check my repository status and explain any changes."
```

You can also inspect another existing local Git repository by replacing the `--repo` path.

The default agent command uses the provider independent ReAct loop and read only repository and CI tools. CI repair proposals are reviewed before any source change.

### Diagnose and propose a CI repair

```powershell
.\.venv\Scripts\python.exe -m repopilot.main diagnose --repo owner/repository --run-id 123456
.\.venv\Scripts\python.exe -m repopilot.main propose-fix --repo D:\Repos\project --run-id 123456
```

The proposal command needs GitHub access and a configured Gemini provider. It reads the repository origin, fetches failed job logs, analyzes recognized signatures, gathers relevant source evidence, and prints a validated diff. It does not apply the diff.

### Apply with explicit approval

```powershell
.\.venv\Scripts\python.exe -m repopilot.main propose-fix --repo D:\Repos\project --run-id 123456 --apply
```

RepoPilot prints the exact patch and fingerprints of the patch and repository state. Type `APPLY` to approve. The default verification command is `python -m pytest -q`; provide a different argument vector with repeated `--test-arg` options, for example `--test-arg .venv\Scripts\python.exe --test-arg -m --test-arg pytest --test-arg -q`. Commands are passed directly without a shell. A changed repository or patch invalidates approval. Application currently requires a clean working tree so unrelated edits remain protected. Failed or timed out verification triggers a reverse patch and is recorded in `.runs/repair-<run-id>.json` and the matching Markdown report.

### Deterministic benchmark

```powershell
.\.venv\Scripts\python.exe -m repopilot.main benchmark --mode deterministic --output .runs\benchmark.json
```

The 50 deterministic cases use isolated temporary Git repositories and exercise signature diagnosis, root cause analysis, diff validation, applicability, approval-bound application, and test verification. One deliberate failed test checks recovery. JSON rates include `metric_details` with numerator and eligible denominator. Recovery is measured only on recovery-eligible scenarios. A metric with no eligible cases is `null`, not a failed zero. Fixture patches test execution machinery and do not measure model-generated patch quality. Deterministic token and cost totals are zero because this mode makes no provider calls.

Optional selectors and baseline comparison:

```powershell
.\.venv\Scripts\python.exe -m repopilot.main benchmark --category dependency --repeat 3 --output .runs\dependencies.json
.\.venv\Scripts\python.exe -m repopilot.main benchmark --baseline .runs\previous.json --output .runs\current.json
```

Optional provider evaluation uses the same selected scenarios and scoring criteria:

```powershell
.\.venv\Scripts\python.exe -m repopilot.main benchmark --mode llm --provider gemini --category dependency --output .runs\gemini.json
.\.venv\Scripts\python.exe -m repopilot.main benchmark --mode llm --provider ollama --scenario dependency-01 --output .runs\ollama.json
.\.venv\Scripts\python.exe -m repopilot.main benchmark --mode llm --provider compare --category dependency --output .runs\comparison.json
```

Gemini reads `GEMINI_API_KEY` and `GEMINI_MODEL`; Ollama reads `OLLAMA_HOST` and `OLLAMA_MODEL` (default host `http://127.0.0.1:11434`). Missing credentials and provider failures are reported as unavailable. Token counts are recorded only when providers return them; cost remains `null` unless a provider reports it. Repair success remains unavailable unless a verification command is supplied using repeated `--test-arg` options. Regression is measured only when a separate, initially passing command is supplied using repeated `--regression-arg` options; a failing regression command causes rollback in the temporary repository. LLM evaluation applies candidate patches only inside disposable temporary Git repositories. Real repository changes always require human approval. Diagnosis is limited to signatures in `src/repopilot/ci/patterns.yaml`.

Start native approval-gated ReAct repair through the normal CLI entry point:

```powershell
.\.venv\Scripts\python.exe -m repopilot.main --repo D:\Repos\project --repair-run-id 123456 --github-repo owner/project --test-arg .\.venv\Scripts\python.exe --test-arg=-m --test-arg pytest --test-arg -q
```

RepoPilot retrieves failed CI logs, classifies and analyzes failures, investigates source files, generates and validates a proposal, then presents its evidence, diff, and approval fingerprints. Only a terminal user response of `APPLY` authorizes execution. Changes to the patch or repository state after presentation make approval stale. Application rejects dirty working trees. Executions are recorded under `.runs/`.

## 🔍 Observability

RepoPilot includes a lightweight tracing component in `src/repopilot/core/tracing.py`.

A run can record:

* LLM interaction counts and durations
* Tool invocation events
* Tool execution results
* Errors encountered during execution
* Overall run duration and event counts

### Trace output

Generated JSON traces are saved under:

```text
.runs/
└── <run_id>.json
```

The `.runs/` directory is excluded from Git through `.gitignore`.

Trace data is intended for debugging and future evaluation. It should not be treated as a complete audit or security guarantee; sensitive data must be handled carefully as tracing evolves.

