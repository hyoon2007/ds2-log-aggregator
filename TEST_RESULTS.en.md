# DS2 Vector Aggregator test results

[한국어](TEST_RESULTS.md) · **English**

**Test period** December 10–11, 2026 KST. These tests used local Kubernetes with mock S3, isolated standard LKE with Linode Object Storage, and a test DataStream 2 stream. Installation and cutover checks in the customer's account are pending customer inputs and deployment approval. [Installation and operations](README.en.md)

Both language versions use the same Helm examples. [DNS-01 example](examples/dns01.yaml) · [Safe scale-down example](examples/safe-scale-down.yaml)

## Measurement method

We recorded when the sender received an HTTP response and when the archived file appeared in Object Storage. We downloaded each `.log.gz` file and compared the SHA-256 of each original record and its occurrence count. For actual DS2 traffic, we identified records by stream ID, request timestamp, and request ID. Storage confirmation times refer to the reported observation windows and depend on batching and storage response times.

## Installation and normal delivery

| Test | Observed result |
| --- | --- |
| Terraform, Helm, and environment checks | Terraform formatting, validation, and mock-provider plans passed, as did Helm linting, Helm rendering, and Kubernetes schema validation. We verified two new fixed workers and a private bucket, reuse of existing resources, and rejection of a mismatched environment, account, API server, or modified plan. |
| DNS-01 and certificate renewal | The production DNS-01 manifests passed a server-side dry run with local cert-manager. A forced renewal and a scheduled renewal advanced the local self-signed Issuer's certificate revision from `1` to `2` to `3`. The collectors rolled one at a time in both renewals and kept their PVCs. |
| Local synthetic gzip delivery | All eight POSTs returned HTTP 200 in each time-based and size-based batching test. The 24 input lines in each test matched the records saved in mock S3. A test with a deliberately altered archive detected missing, duplicate, and modified records. |
| Local replay of archived gzip files | We sent six supplied gzip files to Vector. All six requests returned HTTP 200. All 48 lines matched the records in one `.log.gz` object in mock S3, with zero missing, extra duplicate, or modified records. |
| Normal delivery on LKE | All eight synthetic gzip POSTs to an isolated collector returned HTTP 200. One `.log.gz` object in Linode Object Storage contained all 24 lines, with zero missing, extra duplicate, or modified records. From the first send, the last HTTP 200 arrived after 2.39 seconds and the object was first observed after 302.78 seconds. |
| Actual DS2 ingestion | We found the designated test page marker and request ID in an actual `.log.gz` file. Collector-level batching produced several objects in the same hourly partition. We found zero duplicate records across files within either of the two hourly partitions examined. |

## Failures and retries

### Temporary Object Storage failures

We reproduced `503`, delayed responses, and dropped TCP connections in a test relay. After recovery, Linode Object Storage processed the PUTs. All eight synthetic gzip POSTs in each case returned HTTP 200. All 24 records per case were stored, with zero missing, extra duplicate, or modified records.

| Injected failure | From path recovery to last successful PUT | From path recovery to confirmation of all records |
| --- | ---: | ---: |
| PUT `503` | 2.505 s | 3.578 s |
| Delayed PUT response | 52.395 s | 53.440 s |
| Dropped TCP connection during PUT | 5.366 s | 5.514 s |

### Forced Vector termination and NGINX retries

| Test | What the sender and the archive showed |
| --- | --- |
| Isolated Vector force-killed and restarted with the same PVC | We recovered **all six lines** from the two requests for which the sender received HTTP 200 headers. Full storage was confirmed 15.61 and 55.06 seconds after termination, respectively. Of the nine lines from three requests whose HTTP status never reached the sender, three were stored and **six remained missing after restart and PUT recovery**. There were zero duplicate or modified records. |
| Isolated NGINX with synthetic retries | NGINX returned `503` after the upstream process was killed and `200` after the sender retried the same gzip body. When Vector terminated before generating its first 200, each of the three lines was stored once. When the connection was lost after Vector generated 200, the three lines were stored twice, yielding **three extra duplicate lines**. There were zero missing or modified records. |
| Actual DS2 retry after `503` | The first attempt was blocked before it reached Vector. The same batch arrived once more **1.437 seconds** after the public endpoint returned `503`. We observed HTTP 200 at 1.464 seconds after the first failure. The decompressed bodies of the first attempt and retry matched. The target record appeared once in a real `.log.gz`, with zero missing, extra duplicate, or modified records. |

## Scaling and graceful termination

| Test | Timing and results |
| --- | --- |
| KEDA and Prometheus collector scale-out from 2 to 3 | Once load had exceeded the thresholds for three minutes, the new pod began receiving requests after 23.0 seconds for the POST-rate trigger and 33.5 seconds for the compressed-byte-rate trigger. A single 26-second spike left the deployment at two collectors. All 9,559 records archived in Object Storage matched. |
| Manual scale-down from 2 to 1 with OpenKruise and the sidecar | A new request received HTTP 503, and an in-flight request received HTTP 200. The pod stayed in place while archive reads failed, even after the write had finished. The target records were confirmed in storage 22.20 seconds after PUT recovery, and reconciliation completed 0.83 seconds after read recovery. All six records from the target and remaining collectors matched. |
| KEDA and OpenKruise collector scaling from 2 to 3 to 2 | In isolated LKE, all three collectors were Ready 60.11 seconds after load began. Two collectors were Ready 102.96 seconds after load stopped. After PUT resumed, storage was confirmed in 5.26 seconds and scale-down completed in 16.96 seconds. We reused two 10 GiB PVCs and added one. All 407 records acknowledged with HTTP 200 matched the archive. |
| LKE worker scaling from 1 to 2 to 1 and PVC reattachment | We verified two scale-out and scale-in cycles. From Pending due to insufficient CPU to the new worker becoming Ready, the two runs took 3 min 10 s and 3 min 13 s. From deletion of the third collector to worker removal, they took 11 min 53.53 s and 12 min 29.75 s. The PVC, PV, CSI, and volume identifiers on the second worker matched the records for the original volume. After reattachment, storage was confirmed 8.03 seconds after HTTP 200 for a new POST. All 3,210 records in 555 real `.log.gz` objects matched. |

Across the normal delivery and scale-down paths in this table, there were zero missing, extra duplicate, or modified records among acknowledged records. We observed metrics in Grafana running on LKE. The wait for zero replicas timed out during final worker-test cleanup. After archive reconciliation, we removed the temporary cluster, workers, and test volumes and verified deletion.

## Local validation of the distribution

We extracted the archive to a clean directory and ran Terraform `fmt` and `validate`, four mock plans, Helm `lint` and `template`, and 23 Python unit tests. The Service-only stage rendered two Services. The managed certificate stage rendered two Vector replicas and a `Certificate` resource. The local smoke tests for time-based and size-based batching each produced eight HTTP 200 responses and 24 archived lines. Reconciliation also passed its test with deliberately altered archive data.

We built a local `linux/amd64` sidecar image with the same commands used by GitHub Actions. All three unit tests inside the container passed. Mock GHCR responses verified publish error handling and digest output. Helm rendered the same image reference in the init container and the sidecar.

The GitHub Actions run that published `v0.1.0` also passed all three container tests. We confirmed without GitHub sign-in that the public GHCR tag and pinned digest resolve to the same `linux/amd64` image. Customer LKE pull testing and customer deployment remain on hold. [Publish workflow run](https://github.com/hyoon2007/ds2-log-aggregator/actions/runs/48805060336) · [Public GHCR package](https://github.com/hyoon2007/ds2-log-aggregator/pkgs/container/collector-drain)

## Checks for the customer environment

- Verify the customer account, region, firewall and control plane ACL, authoritative A and ACME TXT records, Let’s Encrypt staging issuance and renewal, and production certificates in that order.
- Measure actual response and storage timing on the customer DS2 test stream, and compare the results with a parallel run on the existing ingestion path. Validate autoscaling thresholds against customer traffic.
- Further testing covers worker VM failure, permanent volume loss, buffer saturation, and a lost response after Object Storage completes a PUT. Automatic PVC and Block Storage deletion and graceful termination down to zero collectors also need separate validation.
