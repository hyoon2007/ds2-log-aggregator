# DS2 Vector Aggregator installation and operations

The interactive installer provisions or reuses an LKE cluster and Object Storage bucket, walks you through DNS and TLS, and verifies delivery before you connect DS2. Use the same installation prompts on either platform.

| Platform | Installer download | Run from the extracted folder | Word guide downloads |
| --- | --- | --- | --- |
| macOS and glibc-based Linux | [Installer TAR.GZ](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-log-aggregator-installer.tar.gz) | `./install` in a terminal | [한국어](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-install-ko-macos-linux.docx), [English](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-install-en-macos-linux.docx) |
| Windows 11 x64 preview (Intel or AMD) | [Test ZIP](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-log-aggregator-installer-windows-x64.zip) | `.\install.cmd` in PowerShell | [한국어](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-install-ko-windows.docx), [English](https://github.com/hyoon2007/ds2-log-aggregator/releases/download/v2026.12.21.1/ds2-install-en-windows.docx) |

Download a matching installer and guide from [release v2026.12.21.1](https://github.com/hyoon2007/ds2-log-aggregator/releases/tag/v2026.12.21.1). The release notes list the installer checksums.

The Windows test build uses native Windows tools and needs no WSL. Package integrity, shared installer tests, and the isolated receiver and storage path were checked. End-to-end installation on Windows hardware or a Windows VM remains unverified. [Windows instructions](README.windows.md)

The installer prepares Python 3.12, Terraform 1.9.8, Helm 3.19.0, and kubectl for the selected LKE version. It saves progress in your user directory. The installation is complete when the test POSTs receive HTTP 200 and the saved `.log.gz` records match the test inputs. See [DNS and HTTPS certificates](#dns-and-https-certificates) to choose the certificate mode.

Use matching archives and guide checksums. Maintainers can build both archives from this checkout using Python 3 and internet access:

```sh
python3 installer/terminal/package.py
python3 installer/terminal/package.py --windows
```

See the [interactive installer README](installer/terminal/README.md) for the supported flows.

## DNS and HTTPS certificates

In either certificate mode, the DNS administrator creates the **A record** that maps the ingestion hostname to the NodeBalancer IPv4 address displayed by the installer. **DNS-01** verifies control of the domain through a TXT record at `_acme-challenge.<hostname>`. [Let’s Encrypt DNS-01 challenge](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

- **Manual DNS-01.** The installer requests the certificate and displays the TXT name and value. The DNS administrator adds the record and returns to the installer to continue. Before expiry, reopen the completed installation, choose **Renew the manual HTTPS certificate?**, and register the new TXT record when prompted.
- **Automatic DNS-01 with cert-manager.** cert-manager uses the DNS provider’s API to create and remove the challenge TXT record and manages certificate issuance and renewal.

For automatic DNS-01, choose a setup option in the installer.

| Option | What to prepare and enter |
| --- | --- |
| **Configure Cloudflare DNS** | Enter the DNS zone, a Let’s Encrypt contact email, and a Cloudflare API token with DNS Edit and Zone Read access for the zone. You can also provide the name and key of an existing Kubernetes Secret in the collector namespace. The installer creates the namespaced `Issuer` and configures it to use Cloudflare for the TXT challenge. [Cloudflare DNS-01 setup](https://cert-manager.io/docs/configuration/acme/dns01/cloudflare/) |
| **Use an existing DNS-01 Issuer or ClusterIssuer** | Ask the cluster administrator to prepare a production Let’s Encrypt issuer with a DNS-01 solver for your provider and domain, such as Akamai DNS or Amazon Route 53. Enter only the resource kind and name, for example `ClusterIssuer` and `letsencrypt-dns01`. An `Issuer` must be in the collector namespace. A `ClusterIssuer` is cluster-scoped and can be referenced from multiple namespaces. [Issuer scope](https://cert-manager.io/docs/concepts/issuer/#namespaces), [supported DNS providers](https://cert-manager.io/docs/configuration/acme/dns01/#supported-dns01-providers) |

An `Issuer` or `ClusterIssuer` is a cert-manager resource that specifies the certificate authority and how to authorize domain validation, including the DNS API configuration. If the DNS administrator can edit TXT records but DNS API access is unavailable, choose manual DNS-01.

The following sections cover the manual CLI and operating settings. You can also supply a preissued TLS certificate and key when installing directly through the CLI.

The default for new installations is the `integrated` profile. The NodeBalancer forwards TCP 443 to two NGINX replicas. NGINX reaches Vector and the safe scale-down sidecar through the internal `aggregator-vector` Service. KEDA reads metrics from Prometheus and scales the OpenKruise StatefulSet. [Shared installation values](deploy/values/customer.yaml) · [Operational cautions](#operational-cautions) · [Test results](TEST_RESULTS.en.md)

To route to a separate collector Service in the same namespace, set `ingressProxy.upstream.serviceName` and `ingressProxy.upstream.port` in `customer.local.yaml`. The installer uses these values on Helm upgrades. Leave these fields unset for a standard integrated installation to use the release's `aggregator-vector` Service.

The default sidecar supports internal HTTPS and HTTP. To use internal HTTP, set `ingressProxy.upstreamProtocol` to `http` in `customer.local.yaml`. If you run Helm directly, apply the [internal HTTP values overlay](deploy/values/customer-http.yaml) after `customer.yaml`. NGINX receives public traffic over HTTPS. A NetworkPolicy allows access to collector port 8443 from the selected NGINX pods in the same namespace. For a cutover to a separate collector release, set `ingressProxy.upstream.protocol` to `http` on the proxy release and `ingressProxy.additionalProxyRelease` to the existing NGINX release name on the collector release. Verify NetworkPolicy enforcement in the cluster before cutover. [Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)

## Baseline sizing and assumptions

| Item | Customer default |
| --- | --- |
| New standard LKE | Start with two Shared CPU 8GB `g6-standard-4` workers, each with four shared vCPUs and 8GB of RAM. The worker pool and collectors scale between two and five. Each worker hosts one collector. [Linode instance pricing](https://www.akamai.com/cloud/pricing/cpu) |
| Collector | Vector and the safe scale-down sidecar request `600m` CPU and `640Mi` memory combined per pod. |
| Collector PVC | `200Gi` per collector. Vector's buffer limit is `160GiB`. About `40Gi` remains for filesystem headroom and the scale-down checkpoint. |
| Prometheus | One replica requesting `500m` CPU and `1Gi` memory with a separate `20Gi` PVC. Scrapes run every 15 seconds. Retention is limited to 14 days or 16GB of TSDB sample blocks. |
| Other components | OpenKruise, KEDA, and two NGINX replicas share these workers. Use an existing Grafana instance or install it separately. |
| Initial PVC capacity | `2 × 200Gi + 20Gi = 420Gi`. Collector PVCs persist after scale-down, and volume charges continue until the volumes are removed. |

Size for the actual DS2 traffic, POST frequency, and record sizes. Use the measured rate of incoming uncompressed data to estimate how long a `160GiB` buffer can absorb an outage. Allow for actual filesystem usage and the time required to add workers and attach volumes. The checkpoint stores accepted and delivered counts and the pod and PVC identities when scale-down begins. [Vector disk buffering](https://vector.dev/docs/architecture/buffering-model/)

For an existing LKE cluster, the operator manages worker types and autoscaling limits. Follow the Linode CSI offline procedure for existing PVC expansion. [Linode CSI deployment and volume expansion](https://linode.github.io/linode-blockstorage-csi-driver/docs/deployment.html)

## Installation inputs

Clone the repository or extract the archive and start at its root. Use Terraform 1.9 or later within the 1.x series, Helm 3, and Python 3.10 or later. Use kubectl `v1.36.x` for LKE 1.36 and `v1.37.x` for LKE 1.37. DNS and certificate checks use `dig` and `openssl`. The workstation needs access to the Terraform provider and the cluster needs access to container images. Keep `customer` so the installer can locate its configuration files. Set the actual cluster, bucket, and namespace names in those files.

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

Set `LINODE_TOKEN` in `.env`. Run `./scripts/account` and copy its output to `target.account_euuid` in `terraform.local.json`. For Basic authentication, set `DS2_USERNAME` and `DS2_PASSWORD` to the same values you use in the DS2 destination. The installer reads `.env`. Variables already set in the terminal take precedence. Restrict access to `.env` and keep it out of Git and release archives.

| Object Storage field in `.env` | Value |
| --- | --- |
| `bucket_name` | Existing Linode bucket name, or the name to use for a new bucket. |
| `endpoint` | The Object Storage address for the bucket, for example `https://jp-osa-3.linodeobjects.com`. |
| `access_key` | Linode Access Key with Read/Write access to the bucket. |
| `secret_key` | Linode Secret Key issued with that Access Key. |

The installer resolves the bucket region through Linode and passes the bucket and endpoint to Terraform and Helm. For a new bucket, set `bucket_name` and `endpoint` first. After Terraform creates the bucket, create a bucket-scoped key and enter `access_key` and `secret_key`. [Manage Linode Object Storage access keys](https://techdocs.akamai.com/cloud-computing/docs/manage-access-keys)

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

If you set `cloud_firewall_id`, add a top-level setting such as `nodePort: 30443` alongside `stream` in `deploy/values/customer.local.yaml`. Use the TCP port that the firewall allows from the NodeBalancer backends (`192.168.255.0/24`). Preflight stops and reports the configuration file if the port is missing or blocked. The public HTTPS port is 443. [LKE network and firewall configuration](https://techdocs.akamai.com/cloud-computing/docs/lke-network-firewall-details)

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

## 2. Prepare cert-manager and Reloader

The interactive installer prepares cert-manager and Reloader when you choose automatic DNS-01. Use the commands below for a manual CLI setup. Reuse an existing cert-manager installation if the cluster administrator has approved it. For a new installation, choose a version compatible with the cluster's Kubernetes version. Match `KUBECONFIG`, `DS2_CONTEXT`, and `DS2_NAMESPACE` with `connection.local.json`. Set the version variables to pinned, reviewed versions.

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

Reloader runs in the customer namespace. If it is already installed there, set `certificate.reloaderDeployment` to the actual Deployment name. In the integrated profile, Reloader rolls NGINX when `tlsSecret` changes. The sidecars load the new certificate on subsequent TLS connections without restarting the collectors. [Install cert-manager with Helm](https://cert-manager.io/docs/installation/helm/) · [Reloader Helm settings](https://docs.stakater.com/reloader/latest/reference/helm-values.html)

### Choose a DNS-01 Issuer

- To reuse an Issuer, set `certificate.issuerRef.kind` to `Issuer` or `ClusterIssuer` and provide its name. The installer checks for the production Let’s Encrypt ACME server and a DNS-01 solver. Place a namespaced `Issuer` in the same namespace as Vector.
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

## 3. Issue the production certificate and deploy the integrated profile

Create the Basic authentication and S3 writer Secrets in the namespace prepared by `expose`. The default names are `ds2-ingest-basic` and `ds2-archive-writer`. If you changed them in your inputs, use the selected names. Run `kubectl get storageclass` to check that the class named in `storageClass` uses the `Retain` PV reclaim policy. Run the commands below after the customer's A record has propagated. On a new managed-TLS installation, `deploy` configures the Issuer reference and `Certificate` in the same Helm release. Once the `Certificate` is `Ready` and the TLS Secret holds the certificate and key, it deploys NGINX, the internal collectors, and Prometheus behind the same endpoint. The installer installs OpenKruise 1.9.2 and KEDA 2.21.0 via Helm, or uses compatible existing installations after checking CRDs and the external metrics API. Helm and CRD operations require cluster-wide privileges. Confirm the Kubernetes version against both tools' support and integration checks before customer approval. On a rerun against a running managed StatefulSet, it skips the stage that would disable the collectors.

```sh
./scripts/register-secrets --env customer
./scripts/deploy --env customer --profile integrated
./scripts/verify --env customer
```

`register-secrets` uses `.env` to create missing Secrets and checks the required fields in existing Secrets. `verify` checks public DNS and confirms that the server presents the certificate stored in the TLS Secret. `smoke` sends test records using the DS2 credentials and lists and downloads matching objects using the Object Storage key in `.env`. Use a new `run-id` for each test. Pass the existing `run-id` to `reconcile` to compare the same input again.

```sh
./scripts/smoke --env customer --run-id baseline-001
./scripts/reconcile --env customer --run-id baseline-001 --timeout 390
```

Use HTTP `200` in `.runtime/customer/runs/<run-id>/responses.jsonl` to confirm that the collector accepted the request. Check the same run's `report.json` for the comparison with the Object Storage archive. After HTTP `200`, Vector may still be batching records or retrying the upload.

Set the DS2 Custom HTTPS destination to `https://<customer-ingestion-FQDN>/ds2`. If you changed the Helm `path`, use that path. The Object Storage path is `ds2/<stream>/ingest_date=YYYY-MM-DD/hour=HH/collector=<pod-uid>/`, and the partition uses UTC. Both customer profiles send each batch after `5` seconds (`batchSeconds`) or `50,000,000` bytes (`batchBytes`), whichever comes first. Each collector batches separately, so several `.log.gz` objects can share an hourly partition.

For an existing manual TLS installation, set `certificate.enabled: false` and use the current `tlsSecret`. Before switching to automatic renewal, plan the transition for the current certificate, Secret ownership, and the new `Certificate` resource.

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

## Renewal checks and troubleshooting

Read `status.renewalTime` for the next scheduled renewal and `status.revision` and `status.notAfter` for issuance details. Reloader rolls NGINX when the TLS Secret changes. The sidecars serve the new certificate on subsequent connections with the same collector pods and PVCs. To test renewal, compare pod and PVC UIDs, verify certificate fingerprints, and confirm that a new synthetic request reaches Object Storage. Add alerts for the public certificate expiry and `Certificate` issuance failures to customer monitoring.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate aggregator \
  -o custom-columns=NAME:.metadata.name,REVISION:.status.revision,RENEWAL:.status.renewalTime,EXPIRES:.status.notAfter
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" rollout status deployment/aggregator-ingress --timeout=10m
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
| The public endpoint still serves the old certificate after a Secret update | Check Reloader and NGINX Deployment status, the mounted Secret, and sidecar logs. Rerun `verify` to check the public endpoint. |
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

In `deploy/values/customer.yaml`, the initial per-collector targets are `5` authenticated POSTs/s or `3,000,000` gzip bytes/s. The latter assumes `3,000 hits/s × 1,000 bytes/hit`. Tune both when real DS2 batch sizes and compression ratios are available. The KEDA queries average two minutes and treat missing series or failed scrapes as unavailable, which prevents scale-down. After 30 minutes of stabilization, KEDA requests one removal at a time. OpenKruise removes the collector from readiness and holds deletion until the sidecar confirms delivery and an empty buffer. The LKE autoscaler skips the collector's worker until that pod has been removed. [KEDA ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get scaledobject,hpa,pod,pvc
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" port-forward --address 127.0.0.1 service/aggregator-prometheus 9090:9090
```

In the [local Prometheus UI](http://127.0.0.1:9090), inspect `up{job="ds2-collectors"}`, `ds2_collector_draining`, and `rate(ds2_intake_compressed_bytes_total[2m])`. If storage failures or count mismatches block scale-down, inspect the sidecar logs and the Prometheus alert reason. Retain the PVC while reconciling the archive. Record DS2 responses, archive reconciliation, and worker scaling in the acceptance test before directing sustained traffic to the deployment.

### PVC checkpoint-based scale-down

The customer integrated profile uses public sidecar `v0.4.0` and `safeScaleDown.mode: checkpoint`. The checkpoint records accepted and delivered counts and the pod and PVC identities when scale-down begins. To migrate an existing `journal` release, drain the old buffers and reconcile the archive before switching ingestion to a new release with fresh PVCs. Preserve the old PVCs and journals until reconciliation and the rollback window are complete.

In checkpoint mode, Vector retries S3 `403` responses. The sidecar holds deletion when it lacks a valid checkpoint, when delivery counts cannot be reconciled after a restart, or when it sees discarded events. If both containers restart after some batches were stored, deletion can remain on hold after all records reach Object Storage. Check `ds2_collector_scale_down_blocked` and the `DS2CollectorScaleDownBlocked` alert for the reason, and preserve the PVC while verifying the archive. The sidecar no longer needs an S3 reader Secret in checkpoint mode. The operator's `reconcile` command still needs read access to the target prefix.

## Publish the image through GitHub and GHCR

After approval to publish, upload the extracted package contents to the GitHub repository root. Include `.github/workflows/`, `.gitignore`, and `infra/.terraform.lock.hcl`. Keep `.env`, kubeconfigs, Terraform state and plans, actual environment inputs, and raw logs in the customer environment. To grant reuse, modification, or redistribution rights for project code, the rights holder chooses a license and adds `LICENSE` at the repository root. [Licensing a GitHub repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

The source repository maintainer publishes the image once per release. Customers installing the same version use its shared digest in their own Helm inputs. Set each customer's domain, bucket, and region in their installation inputs. Before changing the image or collector settings in a running installation, validate archive reconciliation and the rollout with the existing PVCs. A replacement pod adopts a PVC once the previous pod has verified delivery in its checkpoint.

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

Integrated-profile validation ran on December 12, 2026 KST on local Kind Kubernetes 1.36.4. Helm lint and rendering, five mock Terraform plans, 26 Python unit tests, and a Kubernetes server-side dry run passed. Two OpenKruise collectors became ready on distinct nodes. The 20Gi Prometheus claim and two 200Gi collector claims bound. Eight synthetic gzip POSTs through NGINX returned HTTP 200. All 24 lines in two `.log.gz` objects in mock S3 matched, with zero missing, duplicate, or changed records. Prometheus scraped both collectors. The local host required a reduced 300MB Vector buffer for this test. Real LKE, customer DNS, and sustained customer traffic validation require separate approval.

Earlier fixed-profile validation ran on December 11, 2026 KST with Helm 3.15.3, kind 0.30.0 running Kubernetes 1.32.8, cert-manager 1.19.6, Reloader Helm chart 2.2.21, and Vector 0.63.0.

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
  --kube-version 1.36.4 --set-string certificate.dnsName=logs.customer.example,ingressProxy.upstreamServerName=logs.customer.example
python tests/local_smoke.py --vector /path/to/vector --evidence-dir /tmp/ds2-customer-validation
```

The Terraform tests use a mock provider. The local smoke test requires a host Vector binary matching the chart version and OpenSSL. Verify customer DNS API TXT creation and removal, Let’s Encrypt staging, and public access to the customer NodeBalancer after receiving customer inputs and separate deployment approval.

## Maintaining the documentation

Update the Korean and English Word guides together when installer prompts, the shared Helm profile, or archive checksums change. Keep historical test results tied to their tested versions. [English test results](TEST_RESULTS.en.md), [한국어 테스트 결과](TEST_RESULTS.md)
