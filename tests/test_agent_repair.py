import subprocess
import sys

from repopilot.core.agent import Agent
from repopilot.patches.proposal import PatchProposal


class _Provider:
    model = "fixture"

    def chat(self, messages):
        return "{}"

    def chat_with_tools(self, messages, tools):
        return {"text": "", "tool_calls": []}


class _RepairToolProvider(_Provider):
    def __init__(self):
        self.called = False

    def chat_with_tools(self, messages, tools):
        if not self.called:
            self.called = True
            assert any(tool["name"] == "repair_ci_run" for tool in tools)
            return {"text": "I will prepare the repair.", "tool_calls": [{
                "id": "repair-1", "name": "repair_ci_run",
                "arguments": {"github_repo": "owner/project", "run_id": 77},
            }]}
        return {"text": "Repair workflow finished.", "tool_calls": []}


class _GitHub:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def get_run(self, repo, run_id):
        return {"id": run_id, "repository": {"full_name": repo}}

    def get_jobs(self, repo, run_id):
        return [{"id": 1, "name": "tests", "conclusion": "failure"}]

    def get_job_logs(self, repo, job_id):
        return "ModuleNotFoundError: No module named 'example'"


def _init_repo(path):
    path.mkdir()
    (path / "app.py").write_bytes(b"value = 1\n")
    subprocess.run(["git", "init", "--quiet"], cwd=path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", "--all"], cwd=path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--quiet", "-m", "fixture"], cwd=path, check=True)


def _proposal():
    return PatchProposal(
        "Fix fixture", "Use expected value", "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n",
        "Fixture risk only", ("app.py",),
    )


def _configure(monkeypatch, root):
    import repopilot.core.agent as agent_module

    _init_repo(root)
    monkeypatch.chdir(root)
    monkeypatch.setattr(agent_module, "GitHubClient", _GitHub)
    monkeypatch.setattr(agent_module, "generate_patch_proposal", lambda *args: _proposal())
    return Agent(_Provider())


def test_react_repair_pauses_and_rejection_does_not_modify(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    agent = _configure(monkeypatch, root)
    prompts = []
    report = agent.run_repair("owner/project", 77, lambda prompt: prompts.append(prompt) or False)
    assert report["status"] == "rejected"
    assert len(prompts) == 1
    assert prompts[0]["failures"][0]["root_cause"]
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_react_repair_applies_only_after_approval(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    agent = _configure(monkeypatch, root)
    report = agent.run_repair(
        "owner/project", 77, lambda prompt: prompt["patch_hash"].startswith("0") is False,
        [sys.executable, "-c", "from pathlib import Path; assert Path('app.py').read_text() == 'value = 2\\n'"],
    )
    assert report["status"] == "completed", report
    assert report["applied"] is True


def test_react_repair_rejects_state_changed_during_approval(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    agent = _configure(monkeypatch, root)

    def stale(_prompt):
        (root / "app.py").write_text("value = 3\n", encoding="utf-8")
        return True

    report = agent.run_repair("owner/project", 77, stale)
    assert report["status"] == "stale_approval"
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 3\n"


def test_normal_react_loop_can_request_repair_but_human_decides(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    _configure(monkeypatch, root)
    agent = Agent(_RepairToolProvider())
    decisions = []
    answer = agent.run("Investigate and repair CI run 77", lambda view: decisions.append(view) or False)
    assert answer == "Repair workflow finished."
    assert len(decisions) == 1
    assert decisions[0]["run_id"] == 77
    assert (root / "app.py").read_text(encoding="utf-8") == "value = 1\n"
