"""A workbench keeps working after the lab's branch moves on (acceptance/lab/workbench-behind-branch.feature).

The lab-files part of the workbench's setup step is run for real against a local git
repository standing in for GitHub. The startup probe is run with the network replaced by
stubs, so it can be pointed at a cluster that serves only one model endpoint.
"""
import json
import socket
import subprocess
import textwrap
import urllib.request

import pytest

from charts import of_kind, render

SRC = "/opt/app-root/src"
BEGIN, END = "# lab-files: begin", "# lab-files: end"


def workbench(*sets):
    (notebook,) = of_kind(render("bootstrap-tenant", "labRepoRef=test", *sets), "Notebook")
    return notebook["spec"]["template"]["spec"]


def lab_files_script(src):
    """The setup step's lab-files section, with the workbench's home moved to src."""
    init = next(c for c in workbench()["initContainers"] if c["name"] == "lab-setup")
    script = init["args"][0]
    assert BEGIN in script and END in script, "the setup step lost its lab-files markers"
    body = script[script.index(BEGIN):script.index(END)]
    return "set -euo pipefail\n" + body.replace(SRC, str(src))


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def upstream(tmp_path):
    """A repository with a 'test' branch holding the agent, like the lab's GitHub repo."""
    work = tmp_path / "upstream-work"
    (work / "agent").mkdir(parents=True)
    (work / "agent" / "requirements.txt").write_text("openai\n")
    (work / "agent" / "config.toml").write_text("base_url = 'endpoint-a'\n")
    git("init", "-q", "-b", "test", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "seed", cwd=work)
    git("add", ".", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "release", cwd=work)
    return work


def new_commit(upstream):
    (upstream / "agent" / "new.txt").write_text("newer lab files\n")
    git("add", ".", cwd=upstream)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "newer", cwd=upstream)
    return git("rev-parse", "HEAD", cwd=upstream)


def start(src, upstream):
    """Run the setup step's lab-files section as the workbench would on (re)start."""
    src.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "LAB_REPO_URL": f"file://{upstream}", "LAB_REPO_REF": "test", "HOME": str(src)}
    return subprocess.run(["bash", "-c", lab_files_script(src)], env=env, capture_output=True, text=True)


def lab_files(src):
    return src / "agent-antipatterns-lab"


def started_behind(tmp_path, upstream):
    src = tmp_path / "home"
    first = start(src, upstream)
    assert first.returncode == 0, first.stderr
    started_at = git("rev-parse", "HEAD", cwd=lab_files(src))
    (lab_files(src) / "agent" / "config.toml").write_text("base_url = 'endpoint-b'\n")  # the participant's edit
    new_commit(upstream)
    return src, started_at, start(src, upstream)


def test_restart_after_branch_moves_on(tmp_path, upstream):
    """Scenario: A workbench restarts after its branch gets a new commit"""
    src, started_at, restart = started_behind(tmp_path, upstream)
    assert restart.returncode == 0, restart.stderr
    assert git("rev-parse", "HEAD", cwd=lab_files(src)) == started_at
    assert (lab_files(src) / "agent" / "config.toml").read_text() == "base_url = 'endpoint-b'\n"
    assert "behind" in restart.stderr and "'test'" in restart.stderr


def test_restart_never_replaces_lab_files(tmp_path, upstream):
    """Scenario: A restarted workbench never replaces the participant's lab files on its own"""
    src, _, restart = started_behind(tmp_path, upstream)
    assert restart.returncode == 0, restart.stderr
    assert not (lab_files(src) / "agent" / "new.txt").exists()
    assert sorted(p.name for p in src.iterdir() if p.name.startswith("agent-antipatterns-lab")) == [
        "agent-antipatterns-lab"
    ], "the old lab files were moved aside or copied"
    assert (lab_files(src) / "agent" / "config.toml").read_text() == "base_url = 'endpoint-b'\n"


def test_new_workbench_gets_newest_lab_files(tmp_path, upstream):
    """Scenario: A new workbench gets the branch's newest lab files"""
    newest = new_commit(upstream)
    src = tmp_path / "home"
    first = start(src, upstream)
    assert first.returncode == 0, first.stderr
    assert git("rev-parse", "HEAD", cwd=lab_files(src)) == newest
    assert "behind" not in first.stderr


def run_probe(served, monkeypatch, capsys):
    """Run the workbench's startup probe against a cluster serving only `served` endpoints."""
    spec = workbench("pgvector.enabled=false", "rbac.mlflow=false")
    command = spec["containers"][0]["startupProbe"]["exec"]["command"][-1]
    code = textwrap.dedent(command.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0])
    asked = []

    def getaddrinfo(host, *args, **kwargs):
        if host.endswith(".svc") and host.split("-predictor")[0] not in served:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    class Reply:
        status = 200

        def __init__(self, body):
            self.body = body

        def read(self, *a):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(url, timeout=None):
        url = getattr(url, "full_url", url)
        asked.append(url)
        host = url.split("//", 1)[1].split("/", 1)[0].split(":", 1)[0]
        getaddrinfo(host)
        return Reply(json.dumps({"data": [{"id": "qwen3"}]}).encode() if "/v1/models" in url else b"{}")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(SystemExit) as stopped:
        exec(compile(code + "\nraise SystemExit(0)\n", "<startup probe>", "exec"), {"__name__": "__main__"})
    return stopped.value.code, asked


def test_dev_cluster_with_one_gpu_gets_a_working_workbench(monkeypatch, capsys):
    """Scenario: A dev cluster with one GPU still gets a working workbench"""
    code, asked = run_probe({"qwen3-8b-a"}, monkeypatch, capsys)
    assert code in (0, None), f"the probe kept waiting: {code}"
    models = [u for u in asked if "/v1/models" in u]
    assert models == ["http://qwen3-8b-a-predictor.llm-serving.svc:8080/v1/models"]


def test_probe_still_waits_for_a_served_endpoint_that_is_not_ready(monkeypatch, capsys):
    """The skip is only for endpoints the cluster doesn't serve, not for ones still starting."""
    spec = workbench("pgvector.enabled=false", "rbac.mlflow=false")
    command = spec["containers"][0]["startupProbe"]["exec"]["command"][-1]
    code = textwrap.dedent(command.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0])

    def urlopen(url, timeout=None):
        if "/v1/models" in url:
            raise ConnectionRefusedError("model server still loading")
        return type("R", (), {"status": 200, "__enter__": lambda s: s, "__exit__": lambda s, *a: False})()

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(SystemExit) as stopped:
        exec(compile(code + "\nraise SystemExit(0)\n", "<startup probe>", "exec"), {"__name__": "__main__"})
    assert stopped.value.code and "Waiting for" in str(stopped.value.code)
