#!/usr/bin/env python3
"""Run the six LB8000 student notebooks under bounded concurrent load."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

RUNNER = Path(__file__).with_name("showroom-run.py")


def run_stage(guids, concurrency, check):
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(check, guid) for guid in guids]
        return [future.result() for future in as_completed(futures)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--guids", nargs="+", required=True, help="Pre-provisioned QA participant GUIDs (without user-)")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--release", required=True, help="Exact commit already synced by Argo CD")
    parser.add_argument("--kubeconfig", default=os.environ.get("LB8000_KUBECONFIG"))
    parser.add_argument("--output", type=Path, required=True, help="Path for the JSON load evidence")
    parser.add_argument("--wait-seconds", type=int, default=1200, help="Maximum Argo readiness wait per check")
    parser.add_argument("--module-timeout-seconds", type=int, default=3600, help="Maximum wall time per participant/module")
    args = parser.parse_args()
    if (not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,52}[a-z0-9])?", guid) for guid in args.guids)
            or len(set(args.guids)) != len(args.guids) or not 2 <= args.concurrency <= len(args.guids)):
        parser.error("supply distinct QA participant GUIDs and concurrency between 2 and the participant count")
    if (not re.fullmatch(r"[0-9a-f]{40}", args.release) or not args.kubeconfig
            or args.wait_seconds <= 0 or args.module_timeout_seconds <= 0):
        parser.error("a full release SHA, kubeconfig and positive timeouts are required")

    report = {"status": "INCOMPLETE", "release": args.release, "concurrency": args.concurrency,
              "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "readiness": [], "modules": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        path = args.output.with_name(args.output.name + ".partial")
        path.write_text(json.dumps(report, indent=2) + "\n")
        path.replace(args.output)

    def check(guid, module=None):
        started = time.monotonic()
        command = [sys.executable, str(RUNNER), "e2e" if module else "healthcheck", "--guid", guid,
                   "--kubeconfig", args.kubeconfig, "--release", args.release,
                   "--wait-seconds", str(args.wait_seconds)]
        if module:
            command += ["--module", str(module)]
        row = {"participant": "user-" + guid, "status": "FAIL"}
        try:
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=args.module_timeout_seconds if module else args.wait_seconds + 210)
            row["status"] = "PASS" if result.returncode == 0 else "FAIL"
            row["detail"] = (result.stdout + result.stderr).strip().splitlines()[-4:]
        except subprocess.TimeoutExpired:
            row["status"] = "TIMEOUT"
            row["detail"] = ["Check exceeded its wall-clock timeout"]
        row["seconds"] = round(time.monotonic() - started, 2)
        print(f"{row['participant']} {f'module {module}' if module else 'readiness'}: "
              f"{row['status']} ({row['seconds']}s)", flush=True)
        return row

    save()
    report["readiness"] = run_stage(args.guids, args.concurrency, check)
    if any(row["status"] != "PASS" for row in report["readiness"]):
        report["status"] = "FAIL"
        save()
        return 1
    for module in range(1, 7):
        # Start the next wave only after all participants finish this notebook.
        rows = run_stage(args.guids, args.concurrency, lambda guid: check(guid, module))
        report["modules"].append({"module": module, "results": rows})
        save()
    passed = all(row["status"] == "PASS" for item in report["modules"] for row in item["results"])
    report["status"] = "PASS" if passed else "FAIL"
    save()
    print(f"{report['status']}: {args.output}", flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
