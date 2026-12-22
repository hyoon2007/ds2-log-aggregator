# DS2 Vector Aggregator installation and operations

The interactive installer provisions or reuses an LKE cluster and Object Storage bucket, walks you through DNS and TLS, and verifies delivery before you connect DS2. Use the same installation prompts on either platform.

| Platform | Installer download | Run from the extracted folder | Word guide downloads |
| --- | --- | --- | --- |
| macOS and glibc-based Linux | [Installer TAR.GZ](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-log-aggregator-installer.tar.gz) | `./install` in a terminal | [한국어](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-install-ko-macos-linux.docx), [English](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-install-en-macos-linux.docx) |
| Windows 11 x64 test build (Intel or AMD) | [Test ZIP](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-log-aggregator-installer-windows-x64.zip) | `.\install.cmd` in PowerShell | [한국어](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-install-ko-windows.docx), [English](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.22.1/ds2-install-en-windows.docx) |

Use the v2026.12.22.1 installer with the matching Word guide. The installer uses the performance defaults described below. [Release v2026.12.22.1](https://github.com/hyoon2007/ds2-log-aggregator/releases/tag/v2026.12.22.1)

The Windows test build uses native Windows tools and needs no WSL. Package integrity, shared installer tests, and the isolated receiver and storage path were checked. End-to-end installation on Windows hardware or a Windows VM remains unverified. [Windows instructions](README.windows.md)

The installer prepares Python 3.12, Terraform 1.9.8, Helm 3.19.0, and kubectl for the selected LKE version. It saves progress in your user directory. The installation is complete when the test POSTs receive HTTP 200 and the saved `.log.gz` records match the test inputs. See [DNS and HTTPS certificates](#dns-and-https-certificates) to choose the certificate mode.

Extract the archive and run the launcher shown in the table. Follow the matching Word guide and use its SHA-256 value to check that the download is intact. For manual installation from a Git checkout, start at [Installation inputs](#installation-inputs).

## DNS and HTTPS certificates

In either certificate mode, the DNS administrator creates the **A record** that maps the ingestion hostname to the NodeBalancer IPv4 address displayed by the installer. **DNS-01** verifies control of the domain through a TXT record at `_acme-challenge.<hostname>`. [Let’s Encrypt DNS-01 challenge](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

- **Manual DNS-01.** The installer displays the TXT name and value. The DNS administrator adds the record and returns to the installer to continue. Before expiry, reopen the saved installation, choose **Renew the manual HTTPS certificate?**, and add the new TXT record. After issuance, the installer updates the TLS Secret and restarts NGINX.
- **Automatic DNS-01 with cert-manager.** cert-manager uses the DNS provider’s API to create and remove the challenge TXT record and manages certificate issuance and renewal.

For automatic DNS-01, choose a setup option in the installer.

| Option | What to prepare and enter |
| --- | --- |
| **Configure Cloudflare DNS** | Enter the DNS zone, a Let’s Encrypt contact email, and a Cloudflare API token with DNS Edit and Zone Read access for the zone. You can also provide the name and key of an existing Kubernetes Secret in the collector namespace. The installer creates the namespaced `Issuer` and configures it to use Cloudflare for the TXT challenge. [Cloudflare DNS-01 setup](https://cert-manager.io/docs/configuration/acme/dns01/cloudflare/) |
| **Use an existing DNS-01 Issuer or ClusterIssuer** | Ask the cluster administrator to prepare a production Let’s Encrypt issuer that uses DNS-01 for all its solvers. It can use a provider such as Akamai DNS or Amazon Route 53. Enter the resource kind and name, for example `ClusterIssuer` and `letsencrypt-dns01`. An `Issuer` must be in the collector namespace. A `ClusterIssuer` is cluster-scoped and can be referenced from multiple namespaces. [Issuer scope](https://cert-manager.io/docs/concepts/issuer/#namespaces) · [Supported DNS providers](https://cert-manager.io/docs/configuration/acme/dns01/#supported-dns01-providers) |

An `Issuer` or `ClusterIssuer` is a cert-manager resource that specifies the certificate authority and how to authorize domain validation, including the DNS API configuration. If the DNS administrator can edit TXT records but DNS API access is unavailable, choose manual DNS-01.

## Deployment overview

The default for new installations is the `integrated` profile. The NodeBalancer forwards TCP 443 to two NGINX replicas. NGINX reaches the collector pods through the internal `aggregator-vector` Service. Each collector pod runs Vector and the safe scale-down sidecar. KEDA reads Prometheus metrics to set the desired number of collector pods. [Shared installation values](deploy/values/customer.yaml) · [Operational cautions](#operational-cautions) · [Test results](TEST_RESULTS.en.md)

DS2 connects to NGINX over public HTTPS on TCP 443. In the customer installer and `deploy/values/customer.yaml`, `ingressProxy.upstreamProtocol` defaults to `http` for the connection from NGINX to the collector's internal Service. The chart creates a NetworkPolicy that allows ingress to collector TCP 8443 from the installation's NGINX pods in the same namespace. The cluster network plugin must enforce NetworkPolicy. In an existing namespace, check that other policies selecting the collectors do not also grant access to TCP 8443. [Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)

## Baseline sizing and assumptions

| Item | Customer default |
| --- | --- |
| LKE worker nodes | Two Shared CPU 8 GB nodes (`g6-standard-4`, four shared vCPUs each). LKE can scale the node pool from two to five nodes. [Linode instance plans](https://www.akamai.com/cloud/pricing/cpu) |
| Collector pods | KEDA scales from two to five pods, with at most one collector pod from the release per worker node. Vector and the sidecar request `600m` CPU and `640Mi` memory per pod. |
| Collector storage | One `200Gi` PVC per pod, with up to `160GiB` for Vector's disk buffer. |
| Prometheus | One pod requests `500m` CPU and `1Gi` memory, uses a `20Gi` PVC, and scrapes every 15 seconds. Retention uses the first of two thresholds, 14 days or 16 GiB (`16GB` in the flag). The size calculation includes the write-ahead log and current data chunks. [Prometheus storage](https://prometheus.io/docs/prometheus/latest/storage/#operational-aspects) |
| Initial PVC capacity | `2 × 200Gi + 20Gi = 420Gi`. Collector PVCs persist after scale-down and incur charges until removed. |

The design peak is **1,000 POSTs/s total**. The [isolated performance results](#isolated-performance-results) cover single-pod capacity and a separate two-to-four-pod scale-up trial.

CPU and memory requests are used for pod placement. Account for NGINX, KEDA, OpenKruise, LKE system pods, and optional add-ons when checking each node's allocatable capacity. Grafana is managed separately. Use actual DS2 POST rates, record sizes, and disk buffer growth when sizing for peak traffic and storage outages. [Kubernetes node allocatable capacity](https://kubernetes.io/docs/tasks/administer-cluster/reserve-compute-resources/#node-allocatable) · [Vector disk buffering](https://vector.dev/docs/architecture/buffering-model/)

For an existing LKE cluster, the operator manages worker types and autoscaling limits. Follow the Linode CSI offline procedure for existing PVC expansion. [Linode CSI deployment and volume expansion](https://linode.github.io/linode-blockstorage-csi-driver/docs/deployment.html)

## Installation inputs

Run this section and the numbered CLI steps from the root of a GitHub source checkout. Use Terraform 1.9 or later within the 1.x series, Helm 3, and Python 3.10 or later. Use kubectl `v1.36.x` for LKE 1.36 and `v1.37.x` for LKE 1.37. The DNS and certificate examples use `dig` and `openssl`. The workstation needs access to the Terraform provider and the cluster needs access to container images. Keep the `customer` configuration key to locate the files. Enter the actual cluster, bucket, and namespace names in those files.

```sh
umask 077
[ -e .env ] || cp .env.example .env
chmod 600 .env
cp infra/environments/customer/terraform.tfvars.example.json infra/environments/customer/terraform.local.json
cp infra/environments/customer/connection.example.json infra/environments/customer/connection.local.json
cp deploy/values/customer.yaml deploy/values/customer.local.yaml
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r scripts/requirements.txt
```

Set `LINODE_TOKEN` in `.env`. Run `./scripts/account` and copy its output to `target.account_euuid` in `terraform.local.json`. Set `DS2_USERNAME` and `DS2_PASSWORD` to the same Basic authentication values used in the DS2 destination. In the source CLI, variables already set in the terminal take precedence over `.env`. The interactive installer uses the selected installation's `.env` and gives precedence to new credentials entered at its prompts. Restrict access to `.env` and keep it out of Git and release archives.

| Object Storage field in `.env` | Value |
| --- | --- |
| `bucket_name` | Existing Linode bucket name, or the name to use for a new bucket. |
| `endpoint` | The Object Storage address for the bucket, for example `https://jp-osa-3.linodeobjects.com`. |
| `access_key` | Linode Access Key with Read/Write access to the bucket. |
| `secret_key` | Linode Secret Key issued with that Access Key. |

The installer resolves the bucket region through Linode and passes the bucket and endpoint to Terraform and Helm. For a new bucket with the source CLI, set `bucket_name` and `endpoint` first. After Terraform creates the bucket, create a bucket-scoped key and enter `access_key` and `secret_key`. In the interactive installer, you can approve creation of a bucket-scoped key or enter an existing key. [Manage Linode Object Storage access keys](https://techdocs.akamai.com/cloud-computing/docs/manage-access-keys)

| Input file or service | Required values |
| --- | --- |
| `terraform.local.json` | Linode account EUUID, LKE region, cluster name and Kubernetes version, worker type and `worker_autoscaler` bounds, firewall and control plane ACL options, and bucket retention policy. Set `existing_cluster_id` to the numeric ID of an existing LKE cluster or `null` to create one. Set `existing_bucket` to `true` to reuse a bucket or `false` to create one. |
| `connection.local.json` | Default kubeconfig path `.runtime/customer/kubeconfig`, context, namespace, and the public FQDN DS2 will use as `ingest_host`. Specify the Terraform state backend and, when using remote state, its dedicated HTTPS URL. |
| `customer.local.yaml` | Archive path name in `stream` (default `ds2-logs`), any required node selectors, the `basicSecret`, `s3Secret`, and `tlsSecret` references, and `certificate.issuerRef` with `certificate.acme` if you create an Issuer. |
| DNS and certificates | Authoritative DNS provider and zone, the administrator who will create the A record, ACME contact details, and either the Secret reference for DNS API credentials that can create and remove challenge TXT records or the kind and name of an existing Issuer. |

Set the Terraform state location in `connection.local.json`. For remote state, set `state_backend` to `http` and use a dedicated HTTPS URL ending in `/aggregator-customer`. The backend must support locking and unlocking through `POST` and `DELETE` at `<state_url>/lock`. Provide its credentials through your operating environment. The template defaults to `state_backend: "local"` and `state_url: null`, which stores Terraform state on the workstation. Restrict access to `.runtime/customer/terraform.tfstate` and saved plans. Back up the state file.

`register-secrets` creates Kubernetes Secrets for the DS2 credentials and Object Storage key. Use Secret names in Helm values. For cert-manager, choose a new `tlsSecret` name before issuing the certificate. Review every `REPLACE_…` value, `.invalid` hostname, documentation IP, and example resource name before filling in the customer values.

## Network options

Use the customer's own Linode account and Terraform state. Choose independently whether to attach a Cloud Firewall and whether to restrict access to the Kubernetes API with a control plane ACL.

| Option | Enabled | Disabled |
| --- | --- | --- |
| Control plane ACL | Keep `control_plane_acl_enabled` at its default of `true` and add approved administrator IPv4 CIDRs to `api_ipv4_cidrs` in the Terraform inputs. | For a new standard LKE cluster, set `control_plane_acl_enabled: false` and `api_ipv4_cidrs: []`. IP-based API restrictions are removed. Kubernetes authentication and authorization still apply. |
| Cloud Firewall attachment | In `infra/environments/customer/connection.local.json`, set `cloud_firewall_id` to the numeric ID of the approved firewall. Set `LINODE_FIREWALL_TOKEN` in `.env`. | Keep `cloud_firewall_id` at its default of `null`. The installer skips attachment. Existing account firewall settings remain in effect. |

During `expose`, Kubernetes provisions the NodeBalancer. The installer then attaches and verifies the firewall through the Linode API. The `firewall-sync` Deployment applies the same firewall to initial, additional, and replacement workers in the selected LKE node pool. Collectors and NGINX wait for confirmation on their worker before starting. If a resource already has a different firewall, the installer preserves the attachment and reports the conflict. Account defaults and firewall rules are managed separately. [Cloud Firewall attachment API](https://techdocs.akamai.com/linode-api/reference/post-firewall-device)

Issue the dedicated firewall token in the installation account. Grant **Account, LKE, and Linodes Read Only** and **Firewalls Read/Write**. The issuing user also needs permission to attach the approved firewall (`create_firewall_device`). Give the installation token (`LINODE_TOKEN`) **Firewalls and NodeBalancers Read Only** for verification. To rotate the dedicated token, update `.env` and rerun `expose`. [Manage API tokens](https://techdocs.akamai.com/cloud-computing/docs/manage-personal-access-tokens)

Allow approved DS2 and verification sources to reach the ingestion address on TCP 443. DNS-01 works with inbound TCP 80 closed. Allow cert-manager to reach ACME and the DNS provider API over HTTPS and to resolve the DNS challenge records. For zones with a CAA policy, check that `letsencrypt.org` is authorized to issue the certificate. [Let’s Encrypt DNS-01](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

With the source CLI, add a top-level setting such as `nodePort: 30443` alongside `stream` in `deploy/values/customer.local.yaml` when setting `cloud_firewall_id`. The interactive installer prompts for this port when attaching a firewall and defaults to `30443`. Use the worker NodePort allowed from the NodeBalancer backend range (`192.168.255.0/24`). Preflight reports a missing or blocked worker port. The public HTTPS port is 443. The firewall also needs to allow LKE's internal worker and control plane traffic. [LKE network and firewall configuration](https://techdocs.akamai.com/cloud-computing/docs/lke-network-firewall-details)

When checking public ingest capacity, account for the NodeBalancer's default limit of 20 new TCP connections per second from each client IP. DS2 traffic with connection reuse can send multiple POSTs on a connection. [LKE LoadBalancer annotations](https://techdocs.akamai.com/cloud-computing/docs/get-started-with-load-balancing-on-an-lke-cluster#annotations-reference)

If the approved firewall contains public ICMP rules, list their names in `public_icmp_rules` in `connection.local.json`. Preflight accepts named, approved ICMP rules and reports any other inbound rule that accepts all IPv4 or IPv6 sources. Restrict the source ranges of the reported rules in Cloud Manager before retrying. Earlier configuration files with one `public_icmp_rule` value continue to work.

For an existing LKE cluster, keep `worker_autoscaler` set to `null` and manage the selected pool's autoscaling in LKE. If there are several node pools, use a persistent `nodeSelector` label to select one collector pool, including newly added and replacement nodes.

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

After applying the Terraform plan, run `./scripts/prepare-kubeconfig` to download the kubeconfig for a new LKE cluster. The Linode API requires an LKE Read/Write token and the cluster administrator role. For an existing LKE cluster, use the kubeconfig provided by its administrator with `./scripts/prepare-kubeconfig --source "/path/to/supplied-kubeconfig.yaml"`. [Akamai kubeconfig API](https://techdocs.akamai.com/linode-api/reference/get-lke-cluster-kubeconfig)

The installer verifies the cluster API address, saves the file to `.runtime/customer/kubeconfig` by default, and applies the `context` from `connection.local.json`. Relative kubeconfig paths are resolved from the installation folder.

```sh
connection_value() {
  python -c 'import json,sys
with open(sys.argv[1], encoding="utf-8-sig") as f:
    print(json.load(f)[sys.argv[2]])' \
    infra/environments/customer/connection.local.json "$1"
}
export KUBECONFIG="$(connection_value kubeconfig)"
export DS2_CONTEXT="$(connection_value context)"
export DS2_NAMESPACE="$(connection_value namespace)"
export INGEST_HOST="$(connection_value ingest_host)"
export TLS_SECRET_NAME=ds2-ingest-tls
./scripts/expose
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

## 2. Prepare TLS for the source CLI

### Automatic DNS-01 with cert-manager

The interactive installer prepares cert-manager and Reloader when you choose automatic DNS-01. To set up this mode with the source CLI, use the commands below. Reuse an existing cert-manager installation if the cluster administrator has approved it. For a new installation, choose a version compatible with the cluster's Kubernetes version. Match `KUBECONFIG`, `DS2_CONTEXT`, and `DS2_NAMESPACE` with `connection.local.json`. Set the version variables to pinned, reviewed versions.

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

Reloader runs in the customer namespace. If it is already installed there, set `certificate.reloaderDeployment` to the actual Deployment name. Reloader rolls NGINX when `tlsSecret` changes so that the public endpoint presents the renewed certificate. [Install cert-manager with Helm](https://cert-manager.io/docs/installation/helm/) · [Reloader Helm settings](https://docs.stakater.com/reloader/latest/reference/helm-values.html)

### Choose a DNS-01 Issuer

- To reuse an issuer, set `certificate.issuerRef.kind` to `Issuer` or `ClusterIssuer` and provide its name. The installer checks for the production Let’s Encrypt ACME server and requires every configured solver to use DNS-01. Place a namespaced `Issuer` in the collector namespace.
- To let the chart create the Issuer, set `issuerRef.kind: Issuer` and provide the contact, ACME account key Secret name, and DNS provider's `dns01` settings under `certificate.acme`. Use the Cloudflare example's `tlsSecret` and `certificate` settings in `deploy/values/customer.local.yaml`, then adjust the solver configuration and Secret names for your provider. [Shared DNS-01 Helm example](examples/dns01.yaml)

If granting write access to the production DNS zone is difficult, use a CNAME to delegate `_acme-challenge.<ingestion-domain>` to a dedicated validation zone and set `cnameStrategy: Follow` under `dns01`. Scope the DNS API credentials to the zone that holds the challenge TXT records. [cert-manager DNS-01 providers and delegation](https://cert-manager.io/docs/configuration/acme/dns01/)

### Test with staging before production issuance

For an approved DNS integration test, create a separate staging `Issuer` and `Certificate` directly in cert-manager. The interactive installer expects a production Let’s Encrypt issuer. Set the staging issuer’s `spec.acme.server` to `https://acme-staging-v02.api.letsencrypt.org/directory` and configure the same DNS-01 solver. Use separate Secret names for the staging account key and staging certificate. Point the `Certificate` resource's `issuerRef` to the staging issuer and put an approved test domain in `dnsNames`. For initial issuance, check that the DNS-01 `Challenge` succeeds and the `Certificate` is `Ready`. When testing reissuance with `cmctl renew`, verify that `status.revision` increases. [Let’s Encrypt staging](https://letsencrypt.org/docs/staging-environment/) · [cert-manager reissuance](https://cert-manager.io/docs/usage/certificate/#reissuance-triggered-by-user-actions)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" wait \
  --for=condition=Ready certificate/ds2-dns01-staging --timeout=10m
cmctl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" renew ds2-dns01-staging
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate ds2-dns01-staging -w
```

### Use a certificate and key already issued

Set `certificate.enabled: false` in `deploy/values/customer.local.yaml` and set `tlsSecret` to the Kubernetes TLS Secret name. Set `TLS_SECRET_NAME` to that same value. Reuse an existing Secret that holds the intended certificate and key, or create one after `expose` has prepared the namespace.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" create secret tls "$TLS_SECRET_NAME" \
  --cert=/path/to/fullchain.pem --key=/path/to/privkey.pem
```

## 3. Issue the production certificate and deploy the integrated profile

Run the commands below after the customer's A record has propagated. `register-secrets` creates or checks the Basic authentication and S3 writer Secrets in the namespace prepared by `expose`. The default Secret names are `ds2-ingest-basic` and `ds2-archive-writer`. Run `kubectl get storageclass` to check that the class named in `storageClass` uses the `Retain` PV reclaim policy.

For a new deployment using cert-manager, `deploy` configures the issuer reference and `Certificate` in the Helm release, then waits for the certificate before deploying NGINX, collector pods, and Prometheus. A rerun skips the certificate-only stage once the StatefulSet exists. The installer uses OpenKruise 1.9.2 and KEDA 2.21.0, and checks CRDs and the external metrics API when reusing an existing installation. Helm and CRD operations require cluster-wide privileges.

```sh
./scripts/register-secrets --env customer
./scripts/deploy --env customer --profile integrated
./scripts/verify --env customer
```

`verify` checks public DNS and the HTTPS connection. In cert-manager mode it also compares the public certificate with the certificate in the TLS Secret. `smoke` sends test records with the DS2 credentials and uses the Object Storage key to compare the saved records. Use a new `run-id` for each test. Pass the original ID to `reconcile` to compare the same inputs again.

```sh
./scripts/smoke --env customer --run-id baseline-001
./scripts/reconcile --env customer --run-id baseline-001 --timeout 390
```

Use HTTP `200` in `.runtime/customer/runs/<run-id>/responses.jsonl` to confirm that the collector accepted the request. Check the same run's `report.json` for the comparison with the Object Storage archive. After HTTP `200`, Vector may still be batching records or retrying the upload.

Set the DS2 Custom HTTPS destination to `https://<customer-ingestion-FQDN>/ds2`. If you changed the Helm `path`, use that path. The integrated profile stores logs under `ds2/<stream>/ingest_date=YYYY-MM-DD/hour=HH/collector=<pod-uid>/`. The default fixed profile ends its prefix at `hour=HH/`. Both use UTC for their partitions.

Both profiles flush a batch at 5 seconds or 50,000,000 bytes, whichever comes first. Vector applies the size threshold to events before serialization and compression. Each collector pod batches separately, so several `.log.gz` objects can share an hourly partition. [Vector S3 batch settings](https://vector.dev/docs/reference/configuration/sinks/aws_s3/#batch)

Before switching an existing manual TLS installation to automatic renewal, plan the transition for the current certificate, Secret ownership, and the new `Certificate` resource.

An existing fixed installation may keep using `deploy/values/customer-fixed.yaml` and `worker_autoscaler: null`. Install the integrated profile in a separate namespace. Plan to empty the fixed collectors' buffers and switch the endpoint before replacing an existing fixed deployment.

## Operational cautions

### When duplicate records can appear

The archive permits duplicates from retries during recovery. The same records can be stored again at two points in the pipeline. [Vector delivery guarantees](https://vector.dev/docs/architecture/guarantees/#delivery-guarantees) · [Retry test results](TEST_RESULTS.en.md#failures-and-retries)

- **DS2 to collector.** If the collector processes a request and DS2 misses the success response, DS2 can resend that request. NGINX returns `503` for upstream `502` and `504` responses.
- **Vector to Object Storage.** If Object Storage finishes a PUT and Vector restarts before it receives the success response, Vector can replay the records from the PVC under a new object key. The same records can then appear in different `.log.gz` files.

Each collector batches independently, so several `.log.gz` objects in one hourly partition are normal. Consumers that need exact counts should check whether the source provides event identifiers that survive retries and use those identifiers to deduplicate. File names and hourly partitions alone cannot identify duplicate records.

### Storage failures and scale-down holds

- **Monitor prolonged storage failures and PVC usage.** The customer integrated profile retries S3 `403 AccessDenied` in checkpoint mode. Check the bucket, region, and S3 writer permissions, then reconcile the records for the outage window after restoring access. The `block` policy waits for buffer space, so a full buffer can delay or fail intake requests. Monitor buffer usage, free PVC space, and S3 errors together. Retained PVCs continue to incur storage charges. [Vector S3 retry policy](https://vector.dev/docs/reference/configuration/sinks/aws_s3/#retry_strategy) · [Vector disk buffering](https://vector.dev/docs/architecture/buffering-model/)
- **Investigate a blocked scale-down.** The default checkpoint mode compares accepted and delivered counts to decide when to release the deletion hold. When a pod stays in `PreparingDelete`, check `ds2_collector_scale_down_blocked`, the sidecar logs, Vector's disk buffer metrics, and the objects written by the pod. Retain the PVC until archive reconciliation is complete.
- **Check intake using actual DS2 batches.** Sidecar v0.4.0 streams the gzip body to Vector and tracks in-flight requests during safe scale-down. The default profile leaves the sidecar admission cap disabled, sets the intake TCP backlog to 128, and uses Vector's native request and decompression limits. Check large batches and bursts before switching traffic.

### Cut over to a separate collector release

Use these settings when keeping the existing NGINX release and switching it to a new collector release in the same namespace.

1. On the new collector release, use `ingressProxy.upstreamProtocol: http` and set `ingressProxy.additionalProxyRelease` to the Helm release name of the existing NGINX. This allows its NGINX pods to reach the new collectors on TCP 8443. Verify NetworkPolicy enforcement before switching traffic.
2. In the existing NGINX release's `customer.local.yaml`, set `ingressProxy.upstream.serviceName` and `ingressProxy.upstream.port` to the new collector's internal Service name and port, normally `<collector-release>-vector` on `8443`. If the existing release defaults to HTTPS for its upstream connections, set `ingressProxy.upstream.protocol` to `http` for the new backend. Helm uses these values on upgrade.

## Renewal checks and troubleshooting

### Automatic renewal with cert-manager

Read `status.renewalTime` for the next scheduled renewal and `status.revision` and `status.notAfter` for issuance details. Reloader rolls NGINX when the TLS Secret changes. Monitor certificate expiry and `Certificate` issuance failures.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate aggregator \
  -o custom-columns=NAME:.metadata.name,REVISION:.status.revision,RENEWAL:.status.renewalTime,EXPIRES:.status.notAfter
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" rollout status deployment/aggregator-ingress --timeout=10m
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get pvc \
  -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,PV:.spec.volumeName
./scripts/verify --env customer
```

### Check the certificate served by NGINX

Use this check after either certificate renewal method. It also lets you check that a manually renewed certificate matches the TLS Secret. Set `INGEST_HOST` to the public ingestion hostname and `TLS_SECRET_NAME` to the Helm `tlsSecret` value. Compare the two fingerprints, then send a test request and confirm that its records reach Object Storage.

```sh
openssl s_client -connect "$INGEST_HOST:443" -servername "$INGEST_HOST" </dev/null |
  openssl x509 -noout -serial -sha256 -fingerprint
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get secret "$TLS_SECRET_NAME" \
  -o 'jsonpath={.data.tls\.crt}' | openssl base64 -d -A |
  openssl x509 -noout -serial -sha256 -fingerprint
```

| Symptom | What to check |
| --- | --- |
| `expose` is waiting for an IP | Use `kubectl describe service aggregator` to inspect LKE CCM events and review the customer firewall settings. Run `expose` again after IP assignment. |
| DNS points to a different address | Use `dig` to compare public A and AAAA answers with the authoritative DNS response. Confirm the expected IPv4 address and rerun `deploy` after the DNS TTL has passed. |
| The certificate does not become `Ready` in time | In the customer namespace, run `kubectl describe certificate aggregator` and `kubectl get certificaterequests,orders,challenges`. Check DNS API permissions, TXT propagation, CAA records, and CNAME delegation. Fix the problem and rerun the installation command. |
| The public endpoint still serves the old certificate after a Secret update | Check the NGINX rollout and mounted Secret. For automatic renewal, check Reloader as well. Compare the public and Secret fingerprints. |
| The NodeBalancer IPv4 address changes | Run `expose` to read the new address, update the customer's A record, then run `verify`. If the hostname stays the same, certificate renewal continues with the existing DNS-01 configuration. |

## Access Grafana on LKE

The integrated profile includes Prometheus. Connect the customer's Grafana to it through an authenticated internal route, or install Grafana separately as part of the customer's monitoring setup.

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

## Check autoscaling and Prometheus

KEDA uses two-minute averages of authenticated POSTs and gzip bytes received. The customer defaults per collector pod are **250 POSTs/s** and **4,700,000 gzip bytes/s (4.7 MB/s)**. Either metric can request more pods. [Customer Helm values](deploy/values/customer.yaml) · [KEDA ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/)

When a required metric query is unavailable, the Horizontal Pod Autoscaler (HPA) skips scale-down. It uses a 30-minute scale-down stabilization window and allows at most one pod removal per 180 seconds. OpenKruise marks the selected collector pod unready and holds deletion until the sidecar confirms delivery and an empty buffer. The LKE autoscaler keeps the worker node while that collector pod remains on it. [Kubernetes HPA](https://kubernetes.io/docs/concepts/workloads/autoscaling/horizontal-pod-autoscale/#algorithm-details)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get scaledobject,hpa,pod,pvc
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" port-forward --address 127.0.0.1 service/aggregator-prometheus 9090:9090
```

In the local Prometheus UI, inspect `up{job="ds2-collectors"}`, `ds2_collector_draining`, and `rate(ds2_intake_compressed_bytes_total[2m])`. If storage failures or count mismatches block scale-down, inspect the sidecar logs and the Prometheus alert reason. Retain the PVC while reconciling the archive. [Open Prometheus](http://127.0.0.1:9090)

### Isolated performance results

The December 2026 trials used synthetic gzip requests of about 18.6 kB and Shared CPU 8 GB workers. Both used HTTPS to NGINX and internal HTTP to the collectors.

| Trial | Load and HTTP result | Object Storage verification |
| --- | --- | --- |
| Single collector pod | **600 POSTs/s** for 10 minutes. All 360,000 requests returned HTTP 200. | All 6,480,000 log lines matched the inputs. |
| KEDA scale-up from two to four collector pods | **1,000 POSTs/s total** for 10 minutes. All 600,000 requests returned HTTP 200. The third pod was Ready at 87 seconds and the fourth at 139 seconds. All four served traffic by 155 seconds. | All 10,800,000 log lines matched the inputs. |

Both trials recorded zero HTTP 503s and zero missing, duplicate, or changed lines at the rates shown. The scale-up trial used four available workers and a private NGINX endpoint. Validate the public NodeBalancer path and worker provisioning time in the [pre-production load test](#pre-production-load-test).

The customer profile uses the intake settings from these trials. Reproduce the tests under customer traffic before production.

| Setting | Customer installer default | Helm value |
| --- | --- | --- |
| Internal HTTP idle connections per NGINX worker | 128 connections with an 8-second idle timeout | `ingressProxy.upstreamKeepaliveConnections`, `ingressProxy.upstreamKeepaliveTimeoutSeconds` |
| Collector TCP 8443 listen backlog | 256 | `safeScaleDown.intakeBacklog` |
| NGINX container CPU limit | 500m | `ingressProxy.cpuLimit` |
| Safe scale-down sidecar CPU limit | 1.5 vCPU (1500m) | `safeScaleDown.cpuLimit` |

Vector uses a 5-second or 50,000,000-byte batch and allows up to five S3 PUT requests per second with two concurrent requests per collector pod.

### Starting targets to validate before production

At 18.6 kB per gzip POST, 250 POSTs/s is about 4.65 MB/s of compressed data per pod. At 1,000 POSTs/s, four ready pods average 250 POSTs/s each with an even split. Use the customer's compressed request sizes, traffic split, and bursts to check both targets and decide how many collectors should be ready before peak traffic.

### Pre-production load test

1. **Prepare the test.** From outside LKE, send authenticated gzip requests through the public HTTPS endpoint of an isolated deployment. Match the planned NodeBalancer settings, Helm profile, worker type, and Object Storage setup. Use test records with unique IDs and the expected DS2 mix of request sizes and connection reuse.
2. **Check scale-up and bursts.** Start with two ready collector pods and the chart defaults. Vary the POST rate and gzip size separately to check that each target can drive scale-up. Hold each step through the two-minute metric window and record when HPA requests more pods and when the new pods start accepting requests. Repeat using the expected DS2 bursts and delivery interval. Measure worker provisioning separately by starting with two workers and allowing the LKE node pool to scale.
3. **Check peak capacity.** Start with five ready pods and send 1,000 POSTs/s for at least 10 minutes, or longer if the expected peak lasts longer. If the service must carry peak traffic after losing one pod, repeat with four ready pods. Record the actual send rate, per-pod traffic, HTTP 200s, 503s, timeouts, and p95 response time. Agree on the acceptable error rate and latency before the test.
4. **Verify storage and decide.** Compare the IDs and content of the stored `.log.gz` records with what was sent. Report missing, duplicate, and changed records alongside the HTTP results. Check S3 PUT errors and confirm the disk buffer returns to its pre-test level. Use the results to confirm the targets and decide how many pods must be ready before directing customer traffic to the deployment.

### PVC checkpoint-based scale-down

The customer integrated profile uses public sidecar `v0.4.0` and `safeScaleDown.mode: checkpoint`. The checkpoint records accepted and delivered counts and the pod and PVC identities when scale-down begins. To migrate an existing `journal` release, drain the old buffers and reconcile the archive before switching ingestion to a new release with fresh PVCs. Preserve the old PVCs and journals until reconciliation and the rollback window are complete.

In checkpoint mode, Vector retries S3 `403` responses. The sidecar holds deletion when it lacks a valid checkpoint, when delivery counts cannot be reconciled after a restart, or when it sees discarded events. If both containers restart after some batches were stored, deletion can remain on hold after all records reach Object Storage. Check `ds2_collector_scale_down_blocked` and the `DS2CollectorScaleDownBlocked` alert for the reason, and preserve the PVC while verifying the archive. The sidecar no longer needs an S3 reader Secret in checkpoint mode. The operator's `reconcile` command still needs read access to the target prefix.

## Publish the image through GitHub and GHCR

The repository maintainer publishes each sidecar version once from the GitHub source repository using the workflow below. Keep `.env`, kubeconfigs, Terraform state and plans, actual environment inputs, and raw logs in the customer environment. To grant reuse, modification, or redistribution rights for project code, the rights holder chooses a license and adds `LICENSE` at the repository root. [Licensing a GitHub repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

Customers installing the same sidecar version use its shared digest in their own Helm inputs. Set each customer's domain, bucket, and region in their installation inputs. Before changing the image or collector settings in a running installation, validate archive reconciliation and the rollout with the existing PVCs. A replacement pod adopts a PVC once the previous pod has verified delivery in its checkpoint.

1. With `.github/workflows/publish-collector-drain.yml` on the default branch, select **Actions → Build and publish collector-drain → Run workflow**. Enter a new version in the form `v1.0.0`. The default `publish=false` builds a `linux/amd64` image and runs the sidecar unit tests inside the container. [Run a GitHub Actions workflow manually](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/manually-running-a-workflow)
2. After image publication is approved, run with `publish=true`. This publishes the built and tested image to `ghcr.io/<repository-owner>/collector-drain:<version>` using the workflow's `GITHUB_TOKEN`. If a package with that name already exists, grant this repository's Actions write access in the package settings. Copy the published `ghcr.io/.../collector-drain@sha256:...` reference from the run **Summary**. [GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [GitHub package access for Actions](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#ensuring-workflow-access-to-your-package)
3. Check GHCR package visibility separately from GitHub repository visibility. If the package is `Private` and you have approval to make it public, use **Package settings → Change visibility → Public**. A public package cannot be made private again. [GitHub package visibility settings](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

## Pull the sidecar image on LKE

The integrated profile pins public version `v0.4.0` at the following address. LKE pulls the image during installation. Customers can install without running the publishing workflow. [Shared Helm values](deploy/values/customer.yaml) · [Public GHCR package](https://github.com/hyoon2007/ds2-log-aggregator/pkgs/container/collector-drain)

```text
ghcr.io/hyoon2007/collector-drain@sha256:4c373477e4eefce8a938394682a51f4f88fe99d03d72e4af4eb9834eef618b0e
```

When the public GHCR digest is set in `safeScaleDown.image`, LKE workers pull it from `ghcr.io` without authentication. The default `integrated` profile includes the public image digest. The workflow targets `linux/amd64`, so make sure the workers using this image have `kubernetes.io/arch` set to `amd64`. [Pull public GitHub container images](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [Kubernetes container images](https://kubernetes.io/docs/concepts/containers/images/)

After the customer deployment is approved, use the actual cluster context and the isolated release namespace. Once the pod is created, use `describe` to look for `Pulled` or `ImagePullBackOff` in Events and use `get` to check the `imageID` of each container. If the pull fails, check worker connectivity to `ghcr.io`, package visibility, the digest, and the image architecture.

```sh
kubectl --context "$DS2_CONTEXT" get nodes -L kubernetes.io/arch
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" describe pod "$DRAIN_POD"
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" get pod "$DRAIN_POD" \
  -o 'jsonpath={range .status.containerStatuses[*]}{.name}{"\t"}{.imageID}{"\n"}{end}'
```

## Local validation results

### Release `v2026.12.22.1`

- Both packages passed Helm lint and rendering on Kubernetes 1.36 and 1.37 in both certificate modes. The rendered manifests use the customer autoscaling, connection reuse, listen backlog and CPU defaults. The pinned NGINX 1.30 image passed its configuration check. All 71 deployment and installer tests passed.
- The four Word guides list the SHA-256 for their matching archive. The Windows 11 x64 ZIP is a test build pending end-to-end validation on Windows hardware or a VM. [Release notes](https://github.com/hyoon2007/ds2-log-aggregator/releases/tag/v2026.12.22.1)

### Release `v2026.12.22`

- Both packages passed Helm lint and rendering on Kubernetes 1.36 and 1.37 in manual and automatic certificate modes. The rendered KEDA targets were 100 POSTs/s and 3,000,000 gzip bytes/s per pod, with a range of two to five pods. All 70 shared installer and deployment tests passed.
- Windows 11 x64 remains a test build pending end-to-end validation. Validate the installed thresholds with the [pre-production load test](#pre-production-load-test) before applying them to a running deployment. [Release validation notes](https://github.com/hyoon2007/ds2-log-aggregator/releases/tag/v2026.12.22)

### Release `v2026.12.21.2`

- Both installer packages passed Helm lint and rendering for Kubernetes 1.36 and 1.37 with manual and automatic certificate settings. The macOS and Linux launchers passed isolated tests through plan review. Windows is a test build pending end-to-end validation on Windows hardware or a VM. [Release validation notes](https://github.com/hyoon2007/ds2-log-aggregator/releases/tag/v2026.12.21.2)
- The HTTPS intake and internal HTTP path returned HTTP 200 and saved all 12 test records unchanged to a local S3 fixture. In a local Kubernetes test, collector TCP 8443 was reachable by a probe with the expected NGINX label in the collector namespace. Probes with an unrelated label or from another namespace were blocked.
- The local automatic renewal test used RFC2136 and Pebble. The Cloudflare configuration passed a server-side dry run. Live issuance and renewal with the customer's DNS provider remain separate acceptance checks.

### Earlier validation

Integrated-profile validation ran on December 12, 2026 KST on local Kind Kubernetes 1.36.4. Helm lint and rendering, five mock Terraform plans, 26 Python unit tests, and a Kubernetes server-side dry run passed. Two OpenKruise collectors became ready on distinct nodes. The 20Gi Prometheus claim and two 200Gi collector claims bound. Eight synthetic gzip POSTs through NGINX returned HTTP 200. All 24 lines in two `.log.gz` objects in mock S3 matched, with zero missing, duplicate, or changed records. Prometheus scraped both collectors. The local host required a reduced 300MB Vector buffer for this test. Real LKE, customer DNS, and sustained customer traffic validation require separate approval.

Earlier fixed-profile validation ran on December 11, 2026 KST with Helm 3.15.3, kind 0.30.0 running Kubernetes 1.32.8, cert-manager 1.19.6, Reloader Helm chart 2.2.21, and Vector 0.63.0.

| Check | Result |
| --- | --- |
| Installer unit tests | All 14 passed. They covered customer A record output and IPv4 selection, reusing the Service and waiting for its IP, rejecting unexpected IPs, deploying collectors after the certificate became `Ready`, issuance failures, and deployment reruns. |
| Helm and Terraform | Six valid Helm strict lint and template cases and three invalid input cases passed. Both customer managed certificates and existing manual TLS configurations rendered. Both Service specifications stayed identical across customer installation stages. `terraform fmt -check -recursive infra` passed. |
| Local Kubernetes and DNS-01 manifests | The production Let’s Encrypt DNS-01 `Issuer` and `Certificate` passed a server-side dry run with the cert-manager webhook. Within the same Helm release, validation covered the Service-only stage, certificate readiness, and readiness of both Vector pods. A server-side dry run rejected an attempt to reapply certificate staging over a running StatefulSet. |
| Certificate renewal and Vector rollout | Forced renewal with `cmctl` and an automatic renewal after moving the scheduled time earlier advanced the local self-signed certificate revision from `1` to `2` to `3`. Both rollouts replaced `aggregator-1` before `aggregator-0`. At least one pod stayed Ready during observation. PVC UIDs and PV names stayed the same, and both pods presented the certificate in the updated TLS Secret after each renewal. |
| Loopback data path | Eight gzip POSTs returned HTTP 200 in each Vector and mock S3 test for batching by time and by size. Each run archived 24 lines with zero missing, duplicate, or modified records. |

Run the local unit and loopback checks again from the source checkout using the commands below. Choose an `evidence-dir` that does not yet exist.

```sh
python -m pip install -r tests/requirements.txt
KUBECONFIG=/dev/null python -m unittest discover -s tests -p 'test_*.py'
PYTHONPATH=services/collector-drain python -m unittest discover -s tests/drain -p 'test_*.py'
terraform fmt -check -recursive infra
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform -chdir=infra test
helm lint --strict deploy/charts/aggregator -f deploy/values/customer.yaml \
  --kube-version 1.36.4 --set-string certificate.dnsName=logs.customer.example,ingressProxy.upstreamServerName=logs.customer.example
python tests/local_smoke.py --vector /path/to/vector --evidence-dir /tmp/ds2-customer-validation
```

The Terraform tests use a mock provider. The local smoke test requires a host Vector binary matching the chart version and OpenSSL. Verify customer DNS API TXT creation and removal, Let’s Encrypt staging, and public access to the customer NodeBalancer after receiving customer inputs and separate deployment approval.

## Maintaining the documentation

Build the installer archives from the source checkout with Python 3 and an internet connection.

```sh
python3 installer/terminal/package.py
python3 installer/terminal/package.py --windows
```

Update the Korean and English Word guides together when installer prompts, the shared Helm profile, or archive checksums change. Keep historical test results tied to their tested versions. [English test results](TEST_RESULTS.en.md), [한국어 테스트 결과](TEST_RESULTS.md)
