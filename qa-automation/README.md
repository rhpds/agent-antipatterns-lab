# Live workshop acceptance

The fast `tests/agent` suite uses a mock model and a real disposable pgvector database. It needs no LLM or GPU. Live acceptance is separate: it uses two real workbenches, the deployed model endpoints, pgvector and MLflow. Verdicts come from recorded behavior, without an LLM judge.

Use a dedicated freshly provisioned workshop with at least two participants; select exactly two for testing. Notebook runs use isolated local clones on the workbench PVC; participant edits are preserved. Executed notebooks stay on the PVC and their paths are returned as evidence.

## Run

Use the project-local environment with `tests/agent/requirements.txt` and `publishing-house/showroom/requirements.txt` installed, plus the existing `oc`, `gh` and Node documentation dependencies. Workbench images must include nbclient, nbformat and a Python Jupyter kernel.

Set these non-secret selectors. The kubeconfig itself stays outside Git and is never copied into a report:

```bash
export LB8000_KUBECONFIG=/path/to/private/kubeconfig
export LB8000_PARTICIPANTS=user-first,user-second
export LB8000_RELEASE=$(git rev-parse origin/test)
export LB8000_RELEASE_PR=123
npm run build --prefix publishing-house/showroom -- --attribute "lab-source-ref=$LB8000_RELEASE"
.venv/bin/python qa-automation/run.py --output .cache/live-e2e
```

For readiness without executing notebooks:

```bash
.venv/bin/python qa-automation/run.py --output .cache/live-healthcheck --readiness-only
```

The Ansible `healthcheck.yml` and `e2e.yml` playbooks invoke the same entry point and inherit these selectors. Set `lab_evidence_dir` to change their output directory. Both modes first poll Argo CD for `bootstrap-infra` and the two selected participants’ tenant Applications. The gate requires `Synced` and `Healthy` at `LB8000_RELEASE`, with no running or failed sync operation. Additional tenants do not block the selected pair. It waits up to 20 minutes, polling every 15 seconds; override the positive second values with `LB8000_ARGO_WAIT_SECONDS` and `LB8000_ARGO_POLL_SECONDS`. On timeout it reports the last app states without exposing Helm values. Readiness success does not certify module completion.

## Run from Showroom

In Showroom dev mode, use the **Healthcheck** and **E2E** buttons. The runtime runner passes its `k8s_kubeconfig` and the current participant’s `guid`; it does not need the full repository or pytest. Healthcheck waits for the infrastructure and this participant’s Argo apps, then checks the workbench checkout and probes both models, the bulletin corpus, and authenticated MLflow. E2E checks readiness once, then runs all six notebooks in isolated workbench directories. Each module is a separate Ansible task: the stream reports its verdict before starting the next module. A failed module does not suppress later verdicts, but fails the overall run. SSE keepalives still protect long-running individual modules. It does not run promotion-policy checks or substitute for the two-participant acceptance command above. Ansible callers can set `lab_argo_wait_seconds` and `lab_argo_poll_seconds` for these Showroom runs.

If Argo is healthy but an existing workbench still has the previous release on its PVC, both paths fail rather than certifying stale content. Use a freshly provisioned workshop for release acceptance; these checks do not replace or delete participant files.

## Load test through each student's Showroom URL

Use the same endpoints as the Showroom buttons. Give each load-test worker a different QA participant’s Showroom base URL and any authentication required by the deployment. Wait for that participant's healthcheck to pass before starting their E2E; run the separate participants in parallel. Each E2E stream runs all six notebooks on that participant's workbench. Do not automatically retry a streaming GET: reconnecting can start another run.

```bash
set -e
for stage in healthcheck e2e; do
  log="${stage}.sse"
  curl --fail-with-body --silent --show-error --no-buffer --max-time 7200 \
    --header 'Accept: text/event-stream' "${SHOWROOM_URL%/}/stream/qa/${stage}" > "$log"
  grep -qx 'data: __DONE__' "$log"
  grep -Fq 'Completed successfully!' "$log"
  if [ "$stage" = e2e ]; then
    for module in 1 2 3 4 5 6; do grep -Fq "Module $module: PASS" "$log"; done
  fi
done
```

HTTP 200 and `__DONE__` alone only mean the stream completed; a failed playbook also sends them. Keep separate logs for each participant plus request timing in the load harness.

## Concurrent student load test from an operator workstation

On a dedicated cluster, use pre-provisioned QA participants whose workbenches and Argo apps match the release. The load runner starts each module for up to `--concurrency` students at once and waits for the whole wave before starting the next module. It saves each participant’s pass/fail/timeout, wall-clock time, and evidence path per module. Start with two; set concurrency to the expected class size only after provisioning that many QA workbenches. This exercises the student notebooks and backend services, not browser login or Showroom navigation.

```bash
python3 qa-automation/load-run.py --guids first second --concurrency 2 \
  --release "$LB8000_RELEASE" --output .cache/lb8000-load.json
```

## Evidence and review

Each invocation writes `report.json` and `review.md`, plus uniquely named pytest JUnit XML when tests run. Missing configuration and unavailable services fail. Module rows require both participants' module checks, readiness and matching rendered documentation. Required incomplete or failed checks cannot produce a ready verdict.

The review index links all six notebooks at the selected commit and their local Showroom guide pages. Build the preview before opening those links. A local build or downloadable CI preview is not proof that a Showroom instance is published.

The full run also verifies the test-to-main release PR and effective branch protection. Until that PR and its required approval/check policy exist, the overall result remains unsuccessful even if individual modules pass. Keep the commit fixed through validation and review; changes require rerunning the checks and renewing approval.

The catalog must point at the verified release before a fresh provision is meaningful. Patching existing Argo Applications proves repair of that workshop, not repeatability from the catalog.

## Repository administrator setup

Use GitHub's native code-owner review requirement. The repository's `.github/CODEOWNERS` names the release reviewer, who must have write access. GitHub reads ownership from the PR's **base branch**, so that file must reach `main` before the first release can rely on the requirement. Establish it through a separately reviewed setup PR, then verify the effective rule before opening or enabling auto-merge on a release. See [GitHub's code-owner documentation](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners).

`main-protection.json` is a proposed administrator input, not an installed rule. It requires the agent and Showroom CI checks plus `live-e2e`, requires owner approval and dismisses stale approvals. Compare it with any existing policy before applying; never overwrite stronger existing restrictions.

After reviewing the policy, a repository administrator can apply it:

```bash
gh api --method PUT repos/rhpds/agent-antipatterns-lab/branches/main/protection --input qa-automation/main-protection.json
```

The administrator must also enable repository auto-merge if automatic merging after approval is desired. The live promotion check reads the actual GitHub policy and the owner file on `main`; committed JSON alone cannot satisfy it. Publish a successful `live-e2e` status only after a complete live run on the exact release commit, retaining its evidence with the release PR. A readiness-only run cannot satisfy that check.
