# GitOps charts

| Chart | Scope | Installs |
|---|---|---|
| `bootstrap-infra` | once per cluster | operators, OpenShift AI (unless `rhoai.install: false`), GPU, the two vLLM endpoints, MLflow |
| `bootstrap-tenant` | once per participant (`username`) | the `<username>-app` namespace, RBAC, pgvector, the workbench |

## Values files for `bootstrap-infra`

- `values.yaml`: the event layout (one 4× L40S node).
- `values-dev-single-l4.yaml`: a dev cluster with one L4. Only one endpoint runs at a time.
- `values-ai-workloads.yaml`: add this when the RHDP `ai_workloads` role installs OpenShift AI.
- `values-rhdp.yaml`: reuse RHDP's existing OpenShift AI, GPU, NFD and cert-manager operators and operands. The cluster owner must enable `spec.components.mlflowoperator.managementState: Managed` on the **v2** DataScienceCluster before the platform readiness job can succeed. Model serving still requires allocatable GPUs. LB8000's dedicated cluster catalog opts into `rhoai.enableExternalMlflow: true`: a wave-2 Sync hook enables MLflow on the existing `default-dsc` without installing OpenShift AI or taking ownership of the DSC. The hook is disabled by default and does not run in chart-owned mode.

`bootstrap-tenant` has one extra values file, `values-dev.yaml`, for dev environments.

## Release and participant preflight

Before provisioning, fetch the configured origin and check the selected release:

```bash
git fetch origin
python automation/gitops/check-release.py origin/test
```

The selected revision must contain both charts, the agent and all six notebooks. A tag's name is not proof of its contents. Do not move published tags to repair a bad pin: select a new tested release instead. Infrastructure and tenant Applications must select the same release, and the tenant's `labRepoRef` must resolve to that same commit (so must the infrastructure Application's, if it still sets one). Use a branch or tag for `labRepoRef`, because the workbench clones it using `git clone --branch`.

Audit existing Applications without printing their credential-bearing Helm values (requires PyYAML):

```bash
oc get applications -n openshift-gitops -o json | python automation/gitops/check-release.py --applications -
```

For a fresh checkout, fetch the selected branch/tag before auditing. The audit checks source/runtime consistency, not service readiness. A successful audit does not replace the live end-to-end checks.

The tenant chart accepts RHDP's `tenant.user.name` directly. A standalone deployment must supply `username`. If both are supplied they must agree. Missing or conflicting identities stop rendering; there is no shared `user1` fallback.

In the owning AgnosticV catalog, use the RHDP values overlay for infrastructure, set `labRepoRef` for the tenant chart and set `ocp4_workload_gitops_bootstrap_health_ignore: false`. Apply the notebook ignore rules below before enabling that failure behavior. These catalog settings must be committed in AgnosticV; changing a live Application or this repository does not update the catalog's source pin.

## Readiness is part of each Argo Application

`bootstrap-infra` has a managed readiness Job after the model and MLflow manifests. It waits for the MLflow `Available` condition and an HTTP response from `/v1/models` on each enabled endpoint. A managed Job contributes to Application health; a fire-and-forget hook alone would not. `bootstrap.serviceReadiness.timeoutSeconds` bounds the wait, including cold image pulls. The Job logs which dependencies are still pending.

`bootstrap-tenant` verifies that the stored checkout matches `labRepoRef` and requires the pgvector corpus to load before starting JupyterLab. A workbench startup probe checks JupyterLab, the configured model endpoints, pgvector, and authenticated MLflow from the workbench itself. A managed Job then waits for that participant’s Ready pod with the expected startup probe and lab ref. Other tenants do not block it. Configure standalone or single-model installs with `workbench.readiness.modelEndpoints`; change `workbench.readiness.timeoutSeconds` to tune the deadline. Use immutable tags for repeatable rollouts. If a workbench still has an older checkout on its PVC, preserve the participant’s changes and refresh the checkout explicitly; startup does not reset learner files.

No extra wait loops are needed in AgnosticV. The catalog can use the existing bootstrap role’s wait as a handoff gate if it requires a successful result. If it ignores that result, Argo will still surface startup failures, but the catalog may hand out the environment before it is ready.

## Which branch an environment clones

The participant's workbench clones this repo when it starts. It clones `labRepoRef`: the
branch the environment's catalog item deploys from. That is `test` for the test environment
and `main` for the event (#88). The tenant chart has no default, so an environment that
doesn't set it fails to render and says why. `bootstrap-infra` clones nothing, so it ignores
the setting.

- **RHDP catalog items** pass it in `ocp4_workload_gitops_bootstrap_helm_values` for the
  tenant Application, from the branch they deploy:
  `labRepoRef: "{{ ocp4_workload_gitops_bootstrap_repo_revision }}"`.
- **Dev environments** use `values-dev.yaml` (`bootstrap-tenant`), which sets `dev`.

## How RHDP deploys these charts

AgnosticD's `ocp4_workload_gitops_bootstrap` role (`rhpds/core_workloads`) creates the Argo CD Applications from a fixed template:

- one Application for `bootstrap-infra`;
- one per participant for `bootstrap-tenant`, named `bootstrap-tenant-<GUID>`, in the `tenants` project.

The tenant Application template:

- uses `syncPolicy.automated` with `prune: false, selfHeal: false`, and `RespectIgnoreDifferences=true`;
- has no field for extra annotations, so its compare options can't be set per lab;
- injects `deployer.domain`, `deployer.apiUrl` and `deployer.guid` into the Helm values.

After creating it, the role's `tasks/workload.yml` runs two waits:

1. **"Wait until bootstrap ArgoCD application is healthy and synced".** It polls the Application every 10 s, up to `ocp4_workload_gitops_bootstrap_health_retries` times (default 60, so about 10 minutes), for Healthy **and** Synced. It runs with `ignore_errors: ocp4_workload_gitops_bootstrap_health_ignore`, default `true`, so when it runs out of retries the role logs the error and **carries on**.
2. After a 60 s pause, it checks only *child* Applications labelled `app.kubernetes.io/instance=<bootstrap name>`. This chart creates none, so the check passes at once.

`ocp4_workload_gitops_bootstrap_application_sync_required` and `..._health_required` appear in the role's defaults, but no task reads them.

## What the RHDP Argo CD instance needs: ignore the notebook webhook's additions

**Why.** The OpenShift AI notebook webhook adds these to the workbench Notebook, all identified by name:

- the `kube-rbac-proxy` container;
- nine env vars on the workbench container (`MLFLOW_*`, CA-bundle variables);
- the volume mounts and volumes `trusted-ca`, `runtime-images`, `kube-rbac-proxy-config` and `kube-rbac-proxy-tls-certificates`;
- `serviceAccountName`.

Argo CD counts them as drift. On a tenant Application built from RHDP's template, the Notebook stays `OutOfSync` forever, so the role's first wait never succeeds:

- **With the role's defaults,** every participant's provisioning **stalls for about 10 minutes** on that wait, logs an ignored error, and then continues. The environment works, but slower, and the Application shows `OutOfSync` permanently, which hides any real drift.
- **If the catalog sets `ocp4_workload_gitops_bootstrap_health_ignore: false`,** that wait fails and so does provisioning.

With `selfHeal: false` there is no re-apply loop; the loop only appears with self-heal on.

**The fix: one AgnosticV variable for the RHDP GitOps role** (`ocp4_workload_openshift_gitops`). It becomes the instance's `resourceIgnoreDifferences` and ignores only those named items, so the workbench container's own settings are still compared:

```yaml
ocp4_workload_openshift_gitops_ignore_differences: |
  resourceIdentifiers:
  - group: kubeflow.org
    kind: Notebook
    customization:
      jqPathExpressions:
      - .spec.template.spec.containers[] | select(.name == "kube-rbac-proxy")
      - .spec.template.spec.containers[].env[]? | select(.name | test("^(MLFLOW_K8S_INTEGRATION|MLFLOW_TRACKING_AUTH|MLFLOW_TRACKING_URI|PIP_CERT|REQUESTS_CA_BUNDLE|SSL_CERT_FILE|PIPELINES_SSL_SA_CERTS|KF_PIPELINES_SSL_SA_CERTS|GIT_SSL_CAINFO)$"))
      - .spec.template.spec.containers[].volumeMounts[]? | select(.name == "trusted-ca" or .name == "runtime-images")
      - .spec.template.spec.volumes[]? | select(.name | test("^(trusted-ca|runtime-images|kube-rbac-proxy-config|kube-rbac-proxy-tls-certificates)$"))
      - .spec.template.spec.serviceAccountName
```

**Verified** on OpenShift GitOps 1.22.1 with OpenShift AI 3.5.1, 2026-10-14, using a tenant Application copied from the role's template (`bootstrap-tenant-<guid>`, same sync policy and ignore rules):

| Instance setting | Tenant Application |
|---|---|
| none (as RHDP ships it) | `OutOfSync` / Healthy, Notebook only, permanently; 1 sync, no loop |
| the variable above, added to a live Application | `Synced` / Healthy within one refresh, stable |
| the variable above, Application created fresh | `Synced` / Healthy after 31 s, and still Synced once the workbench was running |

**Alternatives:**

- Lowering `ocp4_workload_gitops_bootstrap_health_retries` shortens the stall, but it also shortens the wait for a tenant that is still genuinely starting, and the Application still shows `OutOfSync`.
- `ocp4_workload_gitops_bootstrap_application_sync_required: false` does nothing: no task reads it.
- `argocd.argoproj.io/compare-options: ServerSideDiff=true,IncludeMutationWebhook=true` on the Application also works (verified). RHDP's Application template can't carry it, though. Argo CD reads compare options from the Application, not from the resource.

**Side effect of `RespectIgnoreDifferences=true`:** after the first sync, a later Git change to the ignored fields won't be applied. None of them is set by this chart.

## Sync waves

The chart orders its sync waves so that a sync completes on a `WaitForFirstConsumer` storage class. Each PersistentVolumeClaim is in the same wave as the pod that mounts it.
