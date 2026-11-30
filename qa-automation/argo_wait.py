"""Resolve the selected LB8000 Applications without logging their Helm values."""
from collections import Counter
import json
import subprocess
import time

INFRA_PATH = "automation/gitops/bootstrap-infra"
TENANT_PATH = "automation/gitops/bootstrap-tenant"


def app_readiness(document, participants, release=None):
    """Return the selected Applications, pending reasons and expected revision."""
    expected = [("bootstrap-infra", INFRA_PATH, {"bootstrap-infra"})]
    for user in participants:
        guid = user.removeprefix("user-")
        expected.append((user, TENANT_PATH, {f"bootstrap-{guid}", f"bootstrap-tenant-{guid}"}))
    selected, pending = [], []
    for label, path, names in expected:
        candidates = [app for app in document.get("items", [])
                      if app.get("metadata", {}).get("name") in names
                      and app.get("spec", {}).get("source", {}).get("path") == path
                      and app["spec"]["source"].get("repoURL", "").removesuffix(".git")
                      == "https://github.com/rhpds/agent-antipatterns-lab"]
        if len(candidates) != 1:
            pending.append(f"{label}: expected one Application, found {len(candidates)}")
            continue
        app = candidates[0]
        selected.append(app)
        status = app.get("status") or {}
        sync = status.get("sync") or {}
        health = (status.get("health") or {}).get("status", "Unknown")
        revision = sync.get("revision")
        phase = (status.get("operationState") or {}).get("phase")
        if path == INFRA_PATH and release is None:
            release = revision
        if (sync.get("status") != "Synced" or health != "Healthy" or not release or
                revision != release or app.get("operation") or phase in {"Running", "Terminating", "Failed", "Error"}):
            pending.append(f"{app['metadata']['name']}: sync={sync.get('status', 'Unknown')}, "
                           f"health={health}, operation={phase or 'Unknown'}, expected revision={bool(release and revision == release)}")
    repeated = [name for name, count in Counter(app['metadata']['name'] for app in selected).items() if count > 1]
    if repeated:
        pending.append("Selected participants must map to distinct tenant Applications")
    return {"items": selected}, pending, release


def wait_for_apps(kubeconfig, participants, release=None, *, timeout=1200, interval=15):
    if timeout <= 0 or interval <= 0:
        raise ValueError("Argo wait and poll intervals must be positive")
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = subprocess.run(["oc", "--kubeconfig", kubeconfig, "--request-timeout=10s",
                                     "get", "applications", "-n", "openshift-gitops", "-o", "json"],
                                    text=True, capture_output=True, timeout=15)
            if result.returncode == 0:
                selected, pending, revision = app_readiness(json.loads(result.stdout), participants, release)
            else:
                pending = ["Unable to list Argo CD Applications; check kubeconfig and RBAC"]
        except subprocess.TimeoutExpired:
            pending = ["OpenShift API timed out while listing Argo CD Applications"]
        if not pending:
            return selected, revision
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Argo CD was not ready after {timeout}s: " + "; ".join(pending))
        time.sleep(min(interval, remaining))
