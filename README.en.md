# DS2 Vector Aggregator installation and operations

[한국어](README.md) · **English**

Terraform provisions LKE and Object Storage. Once the Helm `LoadBalancer` Service receives a NodeBalancer IPv4 address, the installer prints the DNS A record to create. The customer's DNS administrator creates the A record. cert-manager handles the DNS-01 TXT challenge and issues and renews the TLS certificate.

For a new standard LKE cluster, the default profile runs one Vector collector on each of two Linode Shared CPU 4 GB workers. Each collector uses a `200Gi` PVC. Collector autoscaling and worker autoscaling are disabled by default. [Test results and remaining checks](TEST_RESULTS.en.md)

## Baseline sizing and assumptions

| Resource | Customer default |
| --- | --- |
| New LKE workers | Two `g6-standard-2` workers, each with two shared vCPUs and 4 GB of RAM. [Linode instance specifications](https://techdocs.akamai.com/linode-api/reference/get-linode-type) |
| Vector | One collector per worker. The container requests `500m` CPU and `512Mi` memory, with limits of `2` CPU and `2Gi` memory. |
| PVC and buffer | `pvcGiB: 200` requests `200Gi` from Kubernetes for each collector. `bufferBytes: 171798691840` caps the Vector disk buffer at `160GiB`. The remaining `40GiB` is available for filesystem overhead and other disk use. |

An average of `4,630 hits/s` split evenly between two collectors gives `2,315 hits/s` per collector. The design target of `3,000 hits/s` per collector gives about 30% headroom over that average. Handling the `18,230 hits/s` peak requires a separate scaling configuration and validation of uneven traffic and scale-out delays. These numbers are planning estimates for Shared CPU 4 GB.

The 48-line validation sample averaged about 2.6 kB per decompressed line. At one log line per hit, `3,000 hits/s` yields about 7.8 MB/s per collector. With an initially empty buffer and a complete Object Storage upload outage, `160GiB` holds approximately six hours of incoming data. Record size, Vector buffer metadata, and existing backlog affect the time it takes to fill the buffer. [Vector disk buffering](https://vector.dev/docs/architecture/buffering-model/)

The baseline sizing excludes the safe scale-down sidecar, OpenKruise, KEDA, Prometheus, and Grafana. Safe scale-down adds one sidecar per collector. Its defaults are requests of `100m` CPU and `128Mi` memory and limits of `1` CPU and `512Mi` memory. Budget separately for CPU, RAM, and storage when running the OpenKruise and KEDA controllers, Prometheus scraping and retention, and Grafana on the same workers. [Collector autoscaling](#collector-autoscaling) · [Access Grafana on LKE](#access-grafana-on-lke)

These defaults apply to new installations. When reusing LKE, check the type and capacity of the existing node pool. To enlarge an existing collector PVC, follow the separate Linode CSI offline expansion procedure. [Linode CSI deployment and volume expansion](https://linode.github.io/linode-blockstorage-csi-driver/docs/deployment.html)

## Installation inputs

Extract the package and start in `ds2-log-aggregator/`. On the installation workstation, use Terraform 1.9 or later within the 1.x series, Helm 3, a kubectl version compatible with the target LKE cluster, and Python 3.10 or later. DNS and certificate checks use `dig` and `openssl`. The workstation and cluster need access to the Terraform provider and container images, respectively. Keep the `customer` environment identifier and choose the cluster, bucket, and namespace names for your environment.

```sh
cp infra/environments/customer/terraform.tfvars.example.json infra/environments/customer/terraform.local.json
cp infra/environments/customer/connection.example.json infra/environments/customer/connection.local.json
cp deploy/values/customer.yaml deploy/values/customer.local.yaml
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r scripts/requirements.txt
```

| Input file or service | Required values |
| --- | --- |
| `terraform.local.json` | Linode account EUUID, region, cluster name and Kubernetes version, worker type, firewall and control plane ACL options, and the Object Storage bucket, region, endpoint, and retention policy. Set `existing_cluster_id` to the numeric ID of an existing LKE cluster or `null` to create one. Set `existing_bucket` to `true` to reuse a bucket or `false` to create one. |
| `connection.local.json` | Absolute path to the dedicated kubeconfig, context, namespace, and the public FQDN DS2 will use as `ingest_host`. Specify the Terraform state backend and, when using remote state, its dedicated HTTPS URL. |
| `customer.local.yaml` | Bucket, HTTPS endpoint, S3 signing region, archive path name in `stream` (default `ds2-logs`), any required node selectors, the `basicSecret`, `s3Secret`, and `tlsSecret` references, and `certificate.issuerRef` with `certificate.acme` if you create an Issuer. |
| DNS and certificates | Authoritative DNS provider and zone, the administrator who will create the A record, ACME contact details, and either the Secret reference for DNS API credentials that can create and remove challenge TXT records or the kind and name of an existing Issuer. |

Provide the customer account's `LINODE_TOKEN` in the installation shell. For remote state, set `state_backend` to `http` and use a dedicated HTTPS URL ending in `/aggregator-customer`. Choose a backend that supports locking and unlocking through `POST` and `DELETE` at `<state_url>/lock`, and provide its credentials through your operating environment. For local state, set `state_backend` to `local` and `state_url` to `null`. The customer manages access and backups for `.runtime/customer/terraform.tfstate`. Restrict access to state files and saved plans because they can contain credentials.

Create a Basic authentication Secret for Vector with keys `username` and `password`, and an S3 writer Secret with keys `access_key` and `secret_key`. Keep the credential values in the customer's secret store and Kubernetes Secrets, and use the Secret names in Helm values. For cert-manager, choose a new `tlsSecret` name before issuing the certificate. Review every `REPLACE_…` value, `.invalid` hostname, documentation IP, and example resource name before filling in the customer values.

## Network options

Use the customer's own Linode account and Terraform state. Choose independently whether to attach a Cloud Firewall and whether to restrict access to the Kubernetes API with a control plane ACL.

| Option | Enabled | Disabled |
| --- | --- | --- |
| Control plane ACL | Keep `control_plane_acl_enabled` at its default of `true` and add approved administrator IPv4 CIDRs to `api_ipv4_cidrs` in the Terraform inputs. | For a new standard LKE cluster, set `control_plane_acl_enabled: false` and `api_ipv4_cidrs: []`. IP-based API restrictions are removed. Kubernetes authentication and authorization still apply. |
| Cloud Firewall attachment | Use an existing customer firewall. For a new standard LKE cluster, set `firewall_label` and `worker_firewall_after_create_id` in the connection settings and `nodeBalancerFirewallId` in Helm. The two IDs must refer to the same firewall. | Set both firewall connection values to `null` and omit `nodeBalancerFirewallId` from Helm. The customer's account or platform defaults may still apply. |

When you select Cloud Firewall for standard LKE, Terraform apply attaches the firewall to the new workers. Verify the worker attachments before deployment. Use `./scripts/protect-workers --env customer` if replacement workers need the firewall attached. Set `additional_tags` in the Terraform inputs if the customer wants organization tags on workers.

When you supply an existing LKE cluster ID, the customer manages its control plane policy and worker firewalls. To attach the customer firewall only to the NodeBalancer, set `nodeBalancerFirewallId` in Helm.

For a new standard LKE cluster, you can also attach the same firewall to the NodeBalancer manually. Set `nodebalancer_firewall_manual: true`, `worker_firewall_after_create_id`, and `firewall_label` in `connection.local.json`. Omit `nodeBalancerFirewallId` from Helm. Once `expose` assigns an IP, attach the customer Cloud Firewall to the NodeBalancer with that IP. Run `expose` again to verify the attachment. In this mode the first `expose` reports a validation error while the attachment is pending. Pass that validation before running `deploy`.

Allow approved DS2 and verification sources to reach the ingestion address on TCP 443. DNS-01 works with inbound TCP 80 closed. Allow cert-manager to reach ACME and the DNS provider API over HTTPS and to resolve the DNS challenge records. For zones with a CAA policy, check that `letsencrypt.org` is authorized to issue the certificate. [Let’s Encrypt DNS-01](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

## 1. NodeBalancer and the DNS A record

Check the customer account and review the Terraform plan. After approval, set `PLAN_FILE` to the absolute path printed by the plan you just reviewed.

```sh
./scripts/preflight --env customer
./scripts/plan --env customer
```

```sh
PLAN_FILE=/absolute/path/to/approved.tfplan
./scripts/apply --env customer --plan-file "$PLAN_FILE"
```

After Terraform applies the plan, download the customer LKE kubeconfig to the absolute path in `connection.local.json`. Set `context` in that file to a context in the kubeconfig. Set the environment variables below to the actual installation values. `expose` prepares the ingestion namespace and Service.

```sh
export KUBECONFIG=/secure/customer/kubeconfig
export DS2_CONTEXT=ds2-collector
export DS2_NAMESPACE=ds2-collector
export INGEST_HOST=logs.customer.example
export TLS_SECRET_NAME=ds2-ingest-tls
./scripts/expose --env customer
```

`expose` installs the Service through Helm and prints the A record when the NodeBalancer IPv4 address has been assigned. If the Service already exists, it reads its address again. Once the DNS record has propagated, the public A record must match the printed IPv4 address. Keep an existing AAAA record only if it points to the same NodeBalancer.

```text
DNS record  logs.customer.example.  A  203.0.113.10
```

If the DNS management console appends `customer.example` automatically, enter `logs` as the record name. Check the full hostname after creating the record.

```sh
dig +short "$INGEST_HOST" A
dig +short "$INGEST_HOST" AAAA
```

## 2. Prepare cert-manager and Reloader

Reuse an existing cert-manager installation if the cluster administrator has approved it. For a new installation, choose a cert-manager version compatible with the cluster's Kubernetes version. Match `KUBECONFIG`, `DS2_CONTEXT`, and `DS2_NAMESPACE` with `connection.local.json`. Set the version variables to pinned, reviewed versions.

```sh
helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager \
  --version "$CERT_MANAGER_VERSION" --kube-context "$DS2_CONTEXT" \
  --namespace cert-manager --create-namespace --set crds.enabled=true --wait
helm upgrade --install ds2-certificate-reloader reloader \
  --repo https://stakater.github.io/stakater-charts --version "$RELOADER_CHART_VERSION" \
  --kube-context "$DS2_CONTEXT" --namespace "$DS2_NAMESPACE" \
  --set fullnameOverride=ds2-certificate-reloader \
  --set reloader.watchGlobally=false,reloader.ignoreConfigMaps=true,reloader.reloadStrategy=annotations --wait
```

Reloader runs in the customer namespace. If it is already installed there, set `certificate.reloaderDeployment` to the actual Deployment name. The Vector StatefulSet refers to `tlsSecret` and rolls the pods one at a time when that Secret changes. [Install cert-manager with Helm](https://cert-manager.io/docs/installation/helm/) · [Reloader Helm settings](https://docs.stakater.com/reloader/latest/reference/helm-values.html)

### Choose a DNS-01 Issuer

- To reuse an Issuer, set `certificate.issuerRef.kind` to `Issuer` or `ClusterIssuer` and provide its name. The installer checks for the production Let’s Encrypt ACME server and a DNS-01 solver. Place a namespaced `Issuer` in the same namespace as Vector.
- To let the chart create the Issuer, set `issuerRef.kind: Issuer` and provide the contact, ACME account key Secret name, and DNS provider's `dns01` settings under `certificate.acme`. Use the Cloudflare example's `tlsSecret` and `certificate` settings in `deploy/values/customer.local.yaml`, then adjust the solver configuration and Secret names for your provider. [Shared DNS-01 Helm example](examples/dns01.yaml)

If granting write access to the production DNS zone is difficult, use a CNAME to delegate `_acme-challenge.<ingestion-domain>` to a dedicated validation zone and set `cnameStrategy: Follow` under `dns01`. Scope the DNS API credentials to the zone that holds the challenge TXT records. [cert-manager DNS-01 providers and delegation](https://cert-manager.io/docs/configuration/acme/dns01/)

### Test with staging before production issuance

After customer approval, create a separate staging `Issuer` using the same DNS-01 solver. Set `spec.acme.server` to `https://acme-staging-v02.api.letsencrypt.org/directory`. Use separate Secret names for the staging account key and staging certificate. Point the `Certificate` resource's `issuerRef` to the staging Issuer and put an approved test domain in `dnsNames`. For initial issuance, check that the DNS-01 `Challenge` succeeds and the `Certificate` is `Ready`. When testing reissuance with `cmctl renew`, verify that `status.revision` increases. Use the staging certificate for staging tests. [Let’s Encrypt staging](https://letsencrypt.org/docs/staging-environment/) · [cert-manager reissuance](https://cert-manager.io/docs/usage/certificate/#reissuance-triggered-by-user-actions)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" wait \
  --for=condition=Ready certificate/ds2-dns01-staging --timeout=10m
cmctl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" renew ds2-dns01-staging
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate ds2-dns01-staging -w
```

## 3. Issue the production certificate and deploy Vector

Create the Basic authentication and S3 writer Secrets in the namespace prepared by `expose`. The default names are `ds2-ingest-basic` and `ds2-archive-writer`. If you changed them in your inputs, use the selected names. Run `kubectl get storageclass` to check that the class named in `storageClass` uses the `Retain` PV reclaim policy. Run the commands below after the customer's A record has propagated. On a new managed-TLS installation, `deploy` configures the Issuer reference and `Certificate` in the same Helm release. Once the `Certificate` is `Ready` and the TLS Secret holds the certificate and key, it deploys Vector behind the same Service. On a rerun against a running managed StatefulSet, it skips the stage that would disable the collectors.

```sh
./scripts/deploy --env customer --profile fixed
./scripts/verify --env customer
```

`verify` checks public DNS and confirms that the server presents the certificate stored in the TLS Secret. For `smoke`, supply the test Basic authentication credentials `DS2_USERNAME` and `DS2_PASSWORD` and set `AWS_PROFILE` to a customer S3 read profile that the Python SDK can use. The profile needs to list and download objects under the target prefix. Use a new `run-id` for each test. Pass the existing `run-id` to `reconcile` to compare the same input again.

```sh
./scripts/smoke --env customer --run-id baseline-001
./scripts/reconcile --env customer --run-id baseline-001 --timeout 390
```

Set the DS2 Custom HTTPS destination to `https://<customer-ingestion-FQDN>/ds2`. If you changed the Helm `path`, use that path. Under `.runtime/customer/runs/<run-id>/`, `responses.jsonl` records request responses and `report.json` records the comparison with archived data. The Object Storage path is `ds2/<stream>/ingest_date=YYYY-MM-DD/hour=HH/`, and the partition uses UTC. Batches use a default threshold of `50,000,000` bytes or `300` seconds. Each collector batches separately, so several `.log.gz` objects can share an hourly partition.

For an existing manual TLS installation, set `certificate.enabled: false` and use the current `tlsSecret`. Before switching to automatic renewal, plan the transition for the current certificate, Secret ownership, and the new `Certificate` resource.

### Optional NGINX error handling

By default, NodeBalancer sends traffic directly to Vector. To have NGINX translate upstream `502` and `504` into `503`, first set `ingressProxy.enabled: true` and `ingressProxy.routeTraffic: false`, then run the same `deploy` command. Confirm both NGINX pods are Ready and pass independent TLS and delivery checks. Set `ingressProxy.routeTraffic: true` and deploy again. The public Service then selects NGINX. If a collector preserves the payload but the response is lost, the sender can retry and the archived data can contain duplicates. [Retry test results](TEST_RESULTS.en.md#failures-and-retries)

## Renewal checks and troubleshooting

Read `status.renewalTime` for the next scheduled renewal and `status.revision` and `status.notAfter` for issuance details. Reloader detects changes to the TLS Secret and rolls StatefulSet pods one at a time while the pods continue using their PVCs. To test renewal, compare PVC UIDs before and after the rollout, check each pod's certificate serial number, check public TLS from an approved network, and verify that a new synthetic request reaches Object Storage. Add alerts for the public certificate expiry and `Certificate` issuance failures to customer monitoring.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate aggregator \
  -o custom-columns=NAME:.metadata.name,REVISION:.status.revision,RENEWAL:.status.renewalTime,EXPIRES:.status.notAfter
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" rollout status statefulset/aggregator --timeout=10m
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get pvc \
  -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,PV:.spec.volumeName
./scripts/verify --env customer
```

For per-pod checks, port-forward to `pod/aggregator-0` and `pod/aggregator-1` in separate terminals. Compare the fingerprint each pod presents with the public certificate stored in the TLS Secret. Set `TLS_SECRET_NAME` to the Helm `tlsSecret` value.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" port-forward pod/aggregator-0 18443:8443
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" port-forward pod/aggregator-1 28443:8443
```

```sh
for port in 18443 28443; do
  openssl s_client -connect "127.0.0.1:$port" -servername "$INGEST_HOST" </dev/null |
    openssl x509 -noout -serial -sha256 -fingerprint
done
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get secret "$TLS_SECRET_NAME" \
  -o 'jsonpath={.data.tls\.crt}' | openssl base64 -d -A |
  openssl x509 -noout -serial -sha256 -fingerprint
```

| Symptom | What to check |
| --- | --- |
| `expose` is waiting for an IP | Use `kubectl describe service aggregator` to inspect LKE CCM events and review the customer firewall settings. Run `expose` again after IP assignment. |
| DNS points to a different address | Use `dig` to compare public A and AAAA answers with the authoritative DNS response. Confirm the expected IPv4 address and rerun `deploy` after the DNS TTL has passed. |
| The certificate does not become `Ready` in time | In the customer namespace, run `kubectl describe certificate aggregator` and `kubectl get certificaterequests,orders,challenges`. Check DNS API permissions, TXT propagation, CAA records, and CNAME delegation. Fix the problem and rerun the installation command. |
| The public endpoint still serves the old certificate after a Secret update | Check Reloader Deployment status and logs plus StatefulSet events. Check each pod's TLS response. If needed, roll the same StatefulSet one pod at a time and rerun `verify`. |
| The NodeBalancer IPv4 address changes | Run `expose` to read the new address, update the customer's A record, then run `verify`. If the hostname stays the same, certificate renewal continues with the existing DNS-01 configuration. |

## Access Grafana on LKE

The `fixed` profile deploys two Vector collectors. For monitoring, use Prometheus and Grafana installed separately in customer LKE or the customer's existing instances. One Grafana pod can display metrics for multiple nodes and collectors using Prometheus as its data source.

For a Grafana instance exposed by an internal `ClusterIP` Service, use port forwarding from an administrative workstation that can reach the Kubernetes API and has permission to read Services and port-forward in the target namespace. Use the customer's `KUBECONFIG` and `DS2_CONTEXT`. Replace the example namespace and Service name with the actual values. Set `GRAFANA_SERVICE_PORT` to the Service's HTTP port in `spec.ports[].port`.

```sh
GRAFANA_NAMESPACE=monitoring
GRAFANA_SERVICE=grafana
kubectl --context "$DS2_CONTEXT" -n "$GRAFANA_NAMESPACE" get service "$GRAFANA_SERVICE"

GRAFANA_SERVICE_PORT=80
KUBECTL_PORT_FORWARD_WEBSOCKETS=true kubectl --context "$DS2_CONTEXT" \
  -n "$GRAFANA_NAMESPACE" port-forward --address 127.0.0.1 \
  "service/$GRAFANA_SERVICE" "3000:$GRAFANA_SERVICE_PORT"
```

Keep the port-forward terminal open, then open Grafana on the same workstation and log in with a customer Grafana account. `127.0.0.1:3000` is the workstation's end of the `kubectl` tunnel. Grafana runs in LKE. If local port 3000 is already in use, change the left-hand port in the command to a free port such as 13000 and use it in your browser. [Open Grafana](http://127.0.0.1:3000) · [Kubernetes port forwarding](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_port-forward/)

If several operators need access without port forwarding, route the customer's VPN or application access gateway to the Grafana Service. Use a customer internal DNS name, HTTPS, authentication, and viewer permissions. Keep the operator access path separate from the DS2 ingestion endpoint.

### Collector autoscaling

The default installation uses two collectors. To enable KEDA, set `autoscaling.enabled` and `autoscaling.keda.enabled` in a separate Helm overlay. Set `autoscaling.keda.serverAddress` to the Prometheus address. For `posts` and `compressedBytes`, specify a PromQL query returning aggregate load per second and the target value for one collector. The collector sidecar exposes `ds2_intake_posts_total` and `ds2_intake_compressed_bytes_total` on `drain-metrics`. It counts an authenticated POST when responding and counts compressed bytes for gzip bodies read to completion.

Configure healthy KEDA queries to return zero when idle, and an empty result or error when metrics are unavailable. The tested profile that enables `safeScaleDown.enabled` and `autoscaling.keda.scaleDown.enabled` uses a separate `ClusterIP` release with an existing TLS Secret. It requires OpenKruise, `safeScaleDown.readerSecret`, and a sidecar image available from an OCI registry. Build the image from `services/collector-drain/Dockerfile`, publish it to a customer-approved registry, and set `safeScaleDown.image` to its digest. Verify this profile separately from the fixed public installation and check thresholds and stabilization windows in the target environment. [KEDA ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/)

## Publish the image through GitHub and GHCR

After approval to publish, upload the extracted package contents to the GitHub repository root. Include `.github/workflows/`, `.gitignore`, and `infra/.terraform.lock.hcl`. Keep `.env`, kubeconfigs, Terraform state and plans, actual environment inputs, and raw logs in the customer environment. To grant reuse, modification, or redistribution rights for project code, the rights holder chooses a license and adds `LICENSE` at the repository root. [Licensing a GitHub repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

The source repository maintainer publishes the image once per release. Customers installing the same version use its shared digest in their own Helm inputs. Set each customer's domain, bucket, and region in their installation inputs. An existing installation switches versions when its Helm image digest changes.

1. With `.github/workflows/publish-collector-drain.yml` on the default branch, select **Actions → Build and publish collector-drain → Run workflow**. Enter a new version in the form `v1.0.0`. The default `publish=false` builds a `linux/amd64` image and runs the sidecar unit tests inside the container. [Run a GitHub Actions workflow manually](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/manually-running-a-workflow)
2. After image publication is approved, run with `publish=true`. This publishes the built and tested image to `ghcr.io/<repository-owner>/collector-drain:<version>` using the workflow's `GITHUB_TOKEN`. If a package with that name already exists, grant this repository's Actions write access in the package settings. Copy the published `ghcr.io/.../collector-drain@sha256:...` reference from the run **Summary**. [GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [GitHub package access for Actions](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#ensuring-workflow-access-to-your-package)
3. Check GHCR package visibility separately from GitHub repository visibility. If the package is `Private` and you have approval to make it public, use **Package settings → Change visibility → Public**. A public package cannot be made private again. [GitHub package visibility settings](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

## Pull the sidecar image on LKE

The shared Helm example pins the public `v0.1.0` image in `safeScaleDown.image`. The example configures the sidecar for an isolated `ClusterIP` release with an existing TLS Secret. To enable KEDA-driven scale-down, also follow the collector autoscaling settings above. [Shared safe scale-down Helm example](examples/safe-scale-down.yaml) · [Public GHCR package](https://github.com/hyoon2007/ds2-log-aggregator/pkgs/container/collector-drain)

When the public GHCR digest is set in `safeScaleDown.image`, LKE workers pull it from `ghcr.io` without authentication. The sidecar is disabled in the default `fixed` profile. The workflow targets `linux/amd64`, so make sure the workers using this image have `kubernetes.io/arch` set to `amd64`. [Pull public GitHub container images](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [Kubernetes container images](https://kubernetes.io/docs/concepts/containers/images/)

After the customer deployment is approved, use the actual cluster context and the isolated release namespace. Once the pod is created, use `describe` to look for `Pulled` or `ImagePullBackOff` in Events and use `get` to check the `imageID` of each container. If the pull fails, check worker connectivity to `ghcr.io`, package visibility, the digest, and the image architecture.

```sh
kubectl --context "$DS2_CONTEXT" get nodes -L kubernetes.io/arch
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" describe pod "$DRAIN_POD"
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" get pod "$DRAIN_POD" \
  -o 'jsonpath={range .status.containerStatuses[*]}{.name}{"\t"}{.imageID}{"\n"}{end}'
```

## Local validation results

Validation ran on December 11, 2026 KST with Helm 3.15.3, kind 0.30.0 running Kubernetes 1.32.8, cert-manager 1.19.6, Reloader Helm chart 2.2.21, and Vector 0.63.0.

| Check | Result |
| --- | --- |
| Installer unit tests | All 14 passed. They covered customer A record output and IPv4 selection, reusing the Service and waiting for its IP, rejecting unexpected IPs, deploying collectors after the certificate became `Ready`, issuance failures, and deployment reruns. |
| Helm and Terraform | Six valid Helm strict lint and template cases and three invalid input cases passed. Both customer managed certificates and existing manual TLS configurations rendered. Both Service specifications stayed identical across customer installation stages. `terraform fmt -check -recursive infra` passed. |
| Local Kubernetes and DNS-01 manifests | The production Let’s Encrypt DNS-01 `Issuer` and `Certificate` passed a server-side dry run with the cert-manager webhook. Within the same Helm release, validation covered the Service-only stage, certificate readiness, and readiness of both Vector pods. A server-side dry run rejected an attempt to reapply certificate staging over a running StatefulSet. |
| Certificate renewal and Vector rollout | Forced renewal with `cmctl` and an automatic renewal after moving the scheduled time earlier advanced the local self-signed certificate revision from `1` to `2` to `3`. Both rollouts replaced `aggregator-1` before `aggregator-0`. At least one pod stayed Ready during observation. PVC UIDs and PV names stayed the same, and both pods presented the certificate in the updated TLS Secret after each renewal. |
| Loopback data path | Eight gzip POSTs returned HTTP 200 in each Vector and mock S3 test for batching by time and by size. Each run archived 24 lines with zero missing, duplicate, or modified records. |

Run the local unit and loopback checks again using the commands below. Choose an `evidence-dir` that does not yet exist.

```sh
python -m pip install -r tests/requirements.txt
KUBECONFIG=/dev/null python -m unittest discover -s tests -p 'test_*.py'
PYTHONPATH=services/collector-drain python -m unittest discover -s tests/drain -p 'test_*.py'
terraform fmt -check -recursive infra
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform -chdir=infra test
helm lint --strict deploy/charts/aggregator -f deploy/values/customer.yaml \
  --kube-version 1.32.8 --set-string certificate.dnsName=logs.customer.example
python tests/local_smoke.py --vector /path/to/vector --evidence-dir /tmp/ds2-customer-validation
```

The Terraform tests use a mock provider. The local smoke test requires a host Vector binary matching the chart version and OpenSSL. Verify customer DNS API TXT creation and removal, Let’s Encrypt staging, and public access to the customer NodeBalancer after receiving customer inputs and separate deployment approval.

## Maintaining the documentation

Use the Korean version as the source of truth. When installation steps or test results change, update both languages in the same pull request. Update the DNS-01 configuration and image digest in the shared Helm examples. [한국어 README](README.md) · [English test results](TEST_RESULTS.en.md)
