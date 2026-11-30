#!/usr/bin/env python3
"""Run QA for the current participant from Showroom's sidecar-mounted scripts."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from argo_wait import wait_for_apps


class CheckFailed(Exception):
    pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["healthcheck", "e2e"])
    parser.add_argument("--guid", required=True)
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--wait-seconds", type=int, default=1200)
    parser.add_argument("--poll-seconds", type=int, default=15)
    parser.add_argument("--release", help="Require this exact deployed commit")
    parser.add_argument("--module", type=int, choices=range(1, 7), help="Run just this notebook in E2E mode")
    parser.add_argument("--after-readiness", action="store_true",
                        help="Reuse a successful readiness check for this participant and commit")
    args = parser.parse_args()
    if args.after_readiness and (args.module is None or not args.release):
        parser.error("--after-readiness requires a single --module and an explicit --release")
    if args.module is not None and args.phase != "e2e":
        parser.error("--module is only valid for E2E")
    if args.release and not re.fullmatch(r"[0-9a-f]{40}", args.release):
        parser.error("--release must be a full lowercase commit SHA")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,52}[a-z0-9])?", args.guid):
        parser.error("a valid Showroom guid is required")
    user = "user-" + args.guid
    ns = user + "-app"
    oc = ["oc", "--kubeconfig", args.kubeconfig, "--request-timeout=20s", "-n", ns]
    script = Path(__file__).with_name("workbench-check.py").read_text()

    def kubernetes(*command):
        result = subprocess.run([*oc, *command], capture_output=True, text=True, timeout=25)
        if result.returncode != 0:
            raise CheckFailed("Could not read the participant Notebook or pod; check that a workbench was provisioned")
        return json.loads(result.stdout)

    def check(phase, revision, *options):
        started = time.monotonic()
        result = subprocess.run([*oc, "exec", "-i", "kestrel-agent-0", "-c", "kestrel-agent", "--",
                                 "python", "-", phase, revision, *options], capture_output=True,
                                text=True, input=script, timeout=3600 if phase == "module" else 150)
        marker = next((line.removeprefix("LB8000_EVIDENCE=") for line in result.stdout.splitlines()
                       if line.startswith("LB8000_EVIDENCE=")), None)
        label = f"Module {options[0]}" if options else "Workbench readiness"
        evidence = json.loads(marker) if marker is not None else {}
        if result.returncode or evidence.get("status") != "PASS":
            detail = evidence.get("reason") or "workbench returned no evidence"
            if evidence.get("artifact"):
                detail += f"; artifact: {evidence['artifact']}"
            raise CheckFailed(f"{label}: FAIL ({time.monotonic() - started:.1f}s): {detail}")
        if phase == "module":
            if (str(evidence.get("module")) != options[0] or not evidence.get("code_cells")
                    or evidence.get("executed_cells") != evidence["code_cells"]):
                raise CheckFailed(f"{label}: not all original code cells ran")
            print(f"{label}: PASS ({evidence['executed_cells']} code cells, "
                  f"{time.monotonic() - started:.1f}s, artifact: {evidence['artifact']})", flush=True)
        else:
            print(f"{label}: PASS (checkout matches {revision})", flush=True)
            for detail in evidence["checks"]:
                print(f"  PASS: {detail}", flush=True)

    try:
        revision = args.release
        if not args.after_readiness:
            print(f"Waiting up to {args.wait_seconds}s for LB8000 infrastructure and {user}'s tenant Application", flush=True)
            _, revision = wait_for_apps(args.kubeconfig, [user], args.release,
                                        timeout=args.wait_seconds, interval=args.poll_seconds)
            if not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise CheckFailed("Argo CD did not report a full release commit")
            print(f"Argo CD: Synced and Healthy at {revision}", flush=True)
            notebook = kubernetes("get", "notebook", "kestrel-agent", "-o", "json")
            if notebook["metadata"].get("annotations", {}).get("opendatahub.io/username") != user:
                raise CheckFailed("The workbench owner does not match the Showroom participant")
            pod = kubernetes("get", "pod", "kestrel-agent-0", "-o", "json")
            if not any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", [])):
                raise CheckFailed("The workbench pod is not ready")
            print(f"Participant workbench: PASS (owner {user}, pod Ready)", flush=True)
            check("readiness", revision)
        # The workbench helper always verifies its checkout against this revision.
        if args.phase == "e2e":
            failed = []
            for n in [args.module] if args.module is not None else range(1, 7):
                try:
                    check("module", revision, str(n))
                except CheckFailed as error:
                    print(error, file=sys.stderr, flush=True)
                    failed.append(n)
                except subprocess.TimeoutExpired:
                    print(f"Module {n}: TIMEOUT", file=sys.stderr, flush=True)
                    failed.append(n)
            if failed:
                print(f"FAIL: modules {', '.join(map(str, failed))}", file=sys.stderr)
                return 1
            if args.module is None:
                print("Single-participant E2E passed; this is not the two-participant promotion gate.")
        return 0
    except (CheckFailed, ValueError, TimeoutError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print("FAIL: the OpenShift or workbench check timed out", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
