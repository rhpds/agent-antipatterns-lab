"""The live test entry point must fail honestly before an environment is ready."""
import json
import os
import runpy
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import REPO


def test_argo_wait_retries_until_selected_apps_are_ready(monkeypatch):
    workshop_test = runpy.run_path(str(REPO / "tests/e2e/test_workshop.py"))
    release = "a" * 40
    participants = ["user-alpha", "user-beta"]

    def app(name, chart, *, revision=release, phase="Succeeded"):
        return {"metadata": {"name": name},
                "spec": {"source": {"path": f"automation/gitops/bootstrap-{chart}",
                                     "repoURL": "https://github.com/rhpds/agent-antipatterns-lab.git"}},
                "status": {"sync": {"status": "Synced", "revision": revision},
                           "health": {"status": "Healthy"}, "operationState": {"phase": phase}}}

    infra = app("bootstrap-infra", "infra")
    alpha = app("bootstrap-alpha", "tenant")
    beta = app("bootstrap-tenant-beta", "tenant")
    extra = app("bootstrap-other", "tenant", phase="Failed")
    not_ready = {"items": [infra, app("bootstrap-alpha", "tenant", revision="b" * 40),
                           app("bootstrap-tenant-beta", "tenant", phase="Running"), extra]}
    ready = {"items": [infra, alpha, beta, extra]}
    from argo_wait import app_readiness
    _, problems, _ = app_readiness(not_ready, participants, release)
    assert len(problems) == 2 and "bootstrap-other" not in " ".join(problems)
    snapshots = iter([not_ready, ready])
    delays = []

    def run(args, **kwargs):
        if args[0] == "oc":
            return SimpleNamespace(returncode=0, stdout=json.dumps(next(snapshots)))
        names = [a["metadata"]["name"] for a in json.loads(kwargs["input"])["items"]]
        assert set(names) == {"bootstrap-infra", "bootstrap-alpha", "bootstrap-tenant-beta"}
        return SimpleNamespace(returncode=0, stdout=release[:12], stderr="")

    monkeypatch.setenv("LB8000_ARGO_WAIT_SECONDS", "20")
    monkeypatch.setenv("LB8000_ARGO_POLL_SECONDS", "2")
    monkeypatch.setattr(time, "sleep", delays.append)
    monkeypatch.setattr(subprocess, "run", run)
    workshop_test["synced_applications"].__wrapped__({"participants": participants, "commit": release, "kubeconfig": "unused"})
    assert delays == [2]


def test_argo_wait_reports_missing_apps_after_timeout(monkeypatch):
    workshop_test = runpy.run_path(str(REPO / "tests/e2e/test_workshop.py"))
    ticks = iter([100, 102])
    monkeypatch.setenv("LB8000_ARGO_WAIT_SECONDS", "1")
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout='{"items": []}'))
    with pytest.raises(pytest.fail.Exception, match=r"after 1s: bootstrap-infra: expected one Application, found 0"):
        workshop_test["synced_applications"].__wrapped__({"participants": ["user-alpha", "user-beta"], "commit": "a" * 40, "kubeconfig": "unused"})


@pytest.mark.parametrize("mode, expected", [("healthcheck", []), ("e2e", list(range(1, 7))), ("e2e", [3])])
def test_showroom_qa_uses_only_current_participant(monkeypatch, capsys, mode, expected):
    qa = REPO / "qa-automation"
    monkeypatch.syspath_prepend(str(qa))
    import argo_wait
    release = "a" * 40
    calls = []

    def wait(kubeconfig, participants, expected_release, **kwargs):
        assert expected != [3] and expected_release is None
        assert kubeconfig == "/tmp/runner-config" and participants == ["user-abc12"]
        return {}, release

    def run(args, **kwargs):
        assert args[args.index("-n") + 1] == "user-abc12-app"
        if expected == [3]:
            assert "exec" in args and "module" in args
        if "notebook" in args:
            data = {"metadata": {"annotations": {"opendatahub.io/username": "user-abc12"}}}
        elif "pod" in args:
            data = {"status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        else:
            assert "exec" in args and args[args.index("-") + 2] == release
            data = {"status": "PASS", "checks": ["qwen3-8b-a: HTTP 200", "qwen3-8b-b: HTTP 200",
                                                  "pgvector: 12 bulletin passages", "MLflow: authenticated experiment search succeeded"]}
            if "module" in args:
                number = int(args[-1])
                calls.append(number)
                data.update(module=number, code_cells=1, executed_cells=1, artifact="/workbench/executed.ipynb")
            return SimpleNamespace(returncode=0, stdout="LB8000_EVIDENCE=" + json.dumps(data))
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    monkeypatch.setattr(argo_wait, "wait_for_apps", wait)
    monkeypatch.setattr(subprocess, "run", run)
    argv = ["showroom-run.py", mode, "--guid", "abc12", "--kubeconfig", "/tmp/runner-config"]
    if expected == [3]:
        argv += ["--module", "3", "--after-readiness", "--release", release]
    monkeypatch.setattr(sys, "argv", argv)
    assert runpy.run_path(str(qa / "showroom-run.py"))["main"]() == 0
    assert calls == expected
    if mode == "healthcheck":
        output = capsys.readouterr().out
        for detail in ("owner user-abc12, pod Ready", "qwen3-8b-a: HTTP 200", "qwen3-8b-b: HTTP 200",
                       "pgvector: 12 bulletin passages", "MLflow: authenticated experiment search succeeded"):
            assert detail in output


def test_load_stage_really_overlaps_participants():
    import threading
    runner = runpy.run_path(str(REPO / "qa-automation/load-run.py"))
    barrier = threading.Barrier(2, timeout=5)

    def check(guid):
        barrier.wait()
        return guid

    assert set(runner["run_stage"](["alpha", "beta"], 2, check)) == {"alpha", "beta"}


def test_live_checks_without_environment_write_failure_report(tmp_path):
    """Scenario: Incomplete testing cannot be mistaken for success"""
    output = tmp_path / "evidence"
    env = {key: value for key, value in os.environ.items() if not key.startswith("LB8000_")}
    result = subprocess.run([sys.executable, str(REPO / "qa-automation/run.py"),
                             "--output", str(output)], cwd=REPO,
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert (output / "report.json").exists(), result.stderr
    report = json.loads((output / "report.json").read_text())
    assert report["status"] == "FAIL"
    assert "LB8000_KUBECONFIG" in report["reason"]
    assert len(report["modules"]) == 6
    assert all(row["status"] == "INCOMPLETE" for row in report["modules"])


def test_module_cannot_be_ready_when_its_documentation_check_failed(tmp_path, monkeypatch):
    runner = runpy.run_path(str(REPO / "qa-automation/run.py"))
    output = tmp_path / "evidence"
    monkeypatch.setattr(sys, "argv", ["run.py", "--output", str(output)])
    for key, value in {"LB8000_KUBECONFIG": "unused", "LB8000_PARTICIPANTS": "alice,bob",
                       "LB8000_RELEASE": "a" * 40}.items():
        monkeypatch.setenv(key, value)

    def failed_docs(args, **kwargs):
        from pathlib import Path
        junit = Path(args[args.index("--junitxml") + 1])
        junit.write_text('<testsuite><testcase name="test_readiness[0]"/><testcase name="test_readiness[1]"/>'
                         '<testcase name="test_module[0-module-01]"><properties><property name="runtime" '
                         'value="{&quot;artifact&quot;:&quot;/workbench/executed.ipynb&quot;}"/></properties></testcase>'
                         '<testcase name="test_module[1-module-01]"/>'
                         '<testcase name="test_each_module_is_ready_for_david_to_review"><failure message="mirror mismatch"/>'
                         '</testcase></testsuite>')
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(subprocess, "run", failed_docs)
    assert runner["main"]() == 1
    report = json.loads((output / "report.json").read_text())
    assert report["modules"][0]["status"] != "PASS"
    assert report["modules"][0]["evidence"][0].get("runtime") == {"artifact": "/workbench/executed.ipynb"}
