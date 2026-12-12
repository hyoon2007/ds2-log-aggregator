# DS2 Vector Aggregator 설치 및 운영

**한국어** · [English](README.en.md)

Terraform으로 LKE와 Object Storage를 준비한다. Helm의 `LoadBalancer` Service에 NodeBalancer IPv4가 할당되면 설치 스크립트가 A 레코드를 안내한다. 고객 DNS 담당자가 A 레코드를 등록하고, cert-manager는 DNS-01 검증에 필요한 TXT와 TLS 인증서의 발급·갱신을 처리한다.

신규 표준 LKE의 기본 프로파일은 Linode Shared CPU 4GB 워커 2대에 Vector 수집기를 한 대씩 배치한다. 각 수집기는 `200Gi` PVC를 사용한다. 수집기와 워커의 자동확장은 기본값에서 꺼져 있다. [시험 결과와 미검증 항목](TEST_RESULTS.md)

## 기본 사양과 산정 근거

| 항목 | 고객 기본값 |
| --- | --- |
| 신규 LKE 워커 | `g6-standard-2` 2대. 대당 공유 vCPU 2개와 RAM 4 GB를 제공한다. [Linode 인스턴스 사양](https://techdocs.akamai.com/linode-api/reference/get-linode-type) |
| Vector | 워커당 1대. 컨테이너 자원 요청은 `500m` CPU와 `512Mi` 메모리이고 제한은 CPU `2`와 메모리 `2Gi`다. |
| PVC와 버퍼 | 수집기당 `pvcGiB: 200`으로 Kubernetes에 `200Gi`를 요청한다. `bufferBytes: 171798691840`은 `160GiB`로, PVC의 80%를 Vector 디스크 버퍼에 할당하고 나머지 `40GiB`를 파일시스템과 기타 사용량에 남긴다. |

평균 `4,630 hits/s`를 두 수집기에 균등 배분하면 대당 `2,315 hits/s`다. 대당 `3,000 hits/s`는 이 평균에 약 30% 여유를 둔 설계 목표다. 피크 `18,230 hits/s`를 처리하려면 별도로 확장 구성을 갖추고, 파드별 유입 쏠림과 증설 지연을 반영해 검증한다. 이 수치들은 Shared CPU 4GB의 용량을 산정하기 위한 가정이다.

검증에 사용한 48줄 표본에서 압축 해제 후 한 줄은 평균 약 2.6 kB였다. `hit`당 한 줄을 가정하면 대당 `3,000 hits/s`에서 약 7.8 MB/s가 쌓인다. 처음에 버퍼가 비어 있고 Object Storage 업로드가 완전히 중단되면 `160GiB`는 약 6시간 분량이다. 실제 버퍼가 차는 시간은 레코드 크기, Vector의 버퍼 메타데이터와 기존 적체량에 따라 달라진다. [Vector 디스크 버퍼](https://vector.dev/docs/architecture/buffering-model/)

안전 축소 사이드카, OpenKruise, KEDA, Prometheus와 Grafana는 이 기본 사양의 용량 산정에서 제외했다. 안전 축소를 켜면 수집기마다 사이드카가 추가된다. 사이드카의 기본 자원 요청은 `100m` CPU와 `128Mi` 메모리이고 제한은 CPU `1`과 메모리 `512Mi`다. OpenKruise와 KEDA 컨트롤러, Prometheus 수집·보존, Grafana를 같은 워커에서 운영할 때는 CPU·RAM과 디스크를 별도로 산정한다. [수집기 자동확장 설정](#수집기-자동확장-설정) · [LKE에서 실행 중인 Grafana 접속](#lke에서-실행-중인-grafana-접속)

이 값은 신규 설치에 적용하는 기본값이다. 기존 LKE를 재사용하는 경우 워커 유형과 용량은 기존 노드 풀에서 확인한다. 기존 수집기의 PVC를 늘리는 경우 Linode CSI의 오프라인 확장 절차를 별도로 따른다. [Linode CSI 배포와 볼륨 확장](https://linode.github.io/linode-blockstorage-csi-driver/docs/deployment.html)

## 설치 입력

압축을 풀고 `ds2-log-aggregator/`에서 시작한다. 설치용 PC에 Terraform 1.9 이상(2.0 미만), Helm 3, 대상 LKE 버전과 호환되는 kubectl, Python 3.10 이상을 준비한다. DNS와 인증서 점검에는 `dig`, `openssl`을 사용한다. Terraform provider와 컨테이너 이미지를 가져올 수 있는 네트워크가 필요하다. 환경 식별자 `customer`를 유지하고 클러스터·버킷·네임스페이스의 이름은 고객이 선택한다.

```sh
cp infra/environments/customer/terraform.tfvars.example.json infra/environments/customer/terraform.local.json
cp infra/environments/customer/connection.example.json infra/environments/customer/connection.local.json
cp deploy/values/customer.yaml deploy/values/customer.local.yaml
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r scripts/requirements.txt
```

| 입력 위치 | 고객에게 받을 값 |
| --- | --- |
| `terraform.local.json` | Linode 계정 EUUID, 리전, 클러스터 이름과 Kubernetes 버전, 워커 타입, 방화벽·Control Plane ACL 선택, Object Storage 버킷·리전·endpoint와 보관 정책. `existing_cluster_id`는 기존 LKE의 숫자 ID 또는 신규 생성 시 `null`. `existing_bucket`은 기존 버킷을 사용하면 `true`, 새 버킷을 만들면 `false`. |
| `connection.local.json` | 전용 kubeconfig의 절대 경로, context, namespace, `ingest_host`에 DS2가 접속할 공개 FQDN, Terraform 상태 방식과 필요한 경우 전용 HTTPS backend URL |
| `customer.local.yaml` | 버킷·HTTPS endpoint·S3 서명 리전, `stream`에 지정할 로그 보관 경로 이름(기본값 `ds2-logs`), 필요한 노드 선택 조건, `basicSecret`, `s3Secret`, `tlsSecret` 참조, `certificate.issuerRef`와 필요 시 `certificate.acme` |
| DNS 및 인증서 | 권한 DNS 공급자와 영역, A 레코드를 등록할 담당자, ACME 연락처, 검증 TXT를 생성·삭제할 권한이 있는 DNS API 자격 증명의 Secret 참조 또는 기존 Issuer의 종류와 이름 |

설치용 셸에 고객 계정의 `LINODE_TOKEN`을 주입한다. HTTPS 상태 저장소를 쓰면 `state_backend`를 `http`로 두고 `/aggregator-customer`로 끝나는 전용 HTTPS URL을 넣는다. `<state_url>/lock`의 `POST`와 `DELETE`로 잠금과 해제를 제공하는 저장소를 사용하고 backend 인증은 운영 환경에서 주입한다. 로컬 상태를 쓰면 `state_backend`를 `local`, `state_url`을 `null`로 설정한다. 상태는 `.runtime/customer/terraform.tfstate`에 저장되며 고객이 백업과 접근 권한을 관리한다. 상태 파일과 저장된 plan에는 인증 정보가 포함될 수 있으므로 접근을 제한한다.

Vector용 Basic Secret에는 `username`·`password`, S3 writer Secret에는 `access_key`·`secret_key`를 준비한다. 비밀 값은 고객의 비밀 저장소와 Kubernetes Secret에 두고 Helm 값에는 Secret 이름을 입력한다. cert-manager를 사용할 때는 발급 전에 비어 있는 새 `tlsSecret` 이름을 선택한다. 템플릿의 `REPLACE_…`, `.invalid`, 문서용 IP와 예시 자원 이름을 검토하고 실제 설정값으로 채운다.

## 네트워크 옵션

고객 환경은 자체 Linode 계정과 Terraform 상태에서 시작한다. Cloud Firewall 연결과 Kubernetes API 접근 제어는 독립적으로 선택한다.

| 항목 | 사용 | 미사용 |
| --- | --- | --- |
| Control Plane ACL | Terraform 입력의 `control_plane_acl_enabled`를 `true`로 두고 `api_ipv4_cidrs`에 관리자의 승인된 IPv4 CIDR을 넣는다. 기본값은 `true`다. | 신규 표준 LKE에서 `control_plane_acl_enabled: false`, `api_ipv4_cidrs: []`를 지정한다. 이 경우 LKE의 IP 기반 API 접근 제한이 해제되고 Kubernetes 인증·권한은 계속 적용된다. |
| Cloud Firewall 연결 | 기존 고객 방화벽 ID를 사용한다. 신규 표준 LKE에서는 연결 설정의 `firewall_label`, `worker_firewall_after_create_id`와 Helm의 `nodeBalancerFirewallId`를 지정한다. 두 ID는 같은 방화벽을 가리켜야 한다. | 연결 설정의 두 방화벽 값을 `null`로 두고, Helm에서 `nodeBalancerFirewallId`를 생략한다. 고객 계정이나 플랫폼의 기본 방화벽 정책이 적용될 수 있다. |

표준 LKE에서 Cloud Firewall을 선택한 경우 Terraform apply가 새 워커의 방화벽을 연결하고, 배포 전에 워커 연결을 검증한다. 교체된 워커의 연결이 필요할 때는 `./scripts/protect-workers --env customer`를 실행한다. 고객이 워커의 조직 태그를 원하는 경우 Terraform 입력의 `additional_tags`에 지정한다.

기존 LKE의 ID를 넘기면 그 클러스터의 control plane 정책과 워커 방화벽은 고객이 관리한다. NodeBalancer에만 고객 방화벽을 지정하려면 Helm의 `nodeBalancerFirewallId`를 사용한다.

신규 표준 LKE에서 같은 방화벽을 NodeBalancer에 직접 연결하는 방식도 선택할 수 있다. `connection.local.json`에 `nodebalancer_firewall_manual: true`와 `worker_firewall_after_create_id`, `firewall_label`을 지정하고 Helm의 `nodeBalancerFirewallId`는 생략한다. `expose`에서 IP가 할당되면 해당 IP의 NodeBalancer에 고객 Cloud Firewall을 연결하고 `expose`를 다시 실행해 연결을 검증한다. 이 모드에서 방화벽 미연결 상태는 첫 `expose`의 검증 오류로 표시된다. `deploy` 전에 다시 검증을 통과해야 한다.

DNS-01에는 인바운드 TCP 80이 필요 없다. 승인된 DS2 및 검증 출발지에서 TCP 443으로 수신 주소에 접속할 수 있어야 한다. 클러스터의 cert-manager는 ACME와 DNS 공급자 API에 HTTPS로 접속하고 검증 레코드를 DNS에서 조회할 수 있어야 한다. CAA 정책을 사용하는 영역에서는 `letsencrypt.org` 발급 허용을 확인한다. [Let’s Encrypt DNS-01](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge)

## 1. NodeBalancer와 A 레코드

먼저 고객 계정과 Terraform plan을 확인한다. 적용 승인을 받은 뒤 `PLAN_FILE`에 직전 plan이 출력한 절대 경로를 지정한다.

```sh
./scripts/preflight --env customer
./scripts/plan --env customer
```

```sh
PLAN_FILE=/absolute/path/to/approved.tfplan
./scripts/apply --env customer --plan-file "$PLAN_FILE"
```

Terraform 적용 뒤 고객 LKE의 kubeconfig를 내려받아 `connection.local.json`의 절대 경로에 저장한다. 파일에 있는 context 이름으로 `connection.local.json`의 `context`를 채운다. 아래 환경 변수는 값을 실제 입력과 맞춘다. `expose`가 수신 네임스페이스와 Service를 준비한다.

```sh
export KUBECONFIG=/secure/customer/kubeconfig
export DS2_CONTEXT=ds2-collector
export DS2_NAMESPACE=ds2-collector
export INGEST_HOST=logs.customer.example
export TLS_SECRET_NAME=ds2-ingest-tls
./scripts/expose --env customer
```

`expose`는 Helm으로 Service를 먼저 설치하고 NodeBalancer IPv4가 할당되면 아래 형식으로 안내한다. 기존 Service가 있으면 IP를 다시 읽는다. A 레코드 등록 뒤 확인한 공개 주소는 출력된 IPv4와 일치해야 한다. 기존 AAAA 레코드는 같은 NodeBalancer로 연결되는 경우에만 사용한다.

```text
DNS record  logs.customer.example.  A  203.0.113.10
```

DNS 관리 화면이 `customer.example`을 자동으로 붙이면 이름에는 `logs`를 입력한다. 등록 뒤 전체 도메인으로 조회한다.

```sh
dig +short "$INGEST_HOST" A
dig +short "$INGEST_HOST" AAAA
```

## 2. cert-manager와 Reloader 준비

고객 클러스터에 cert-manager가 있으면 운영자가 승인한 설치를 재사용한다. 신규 설치는 클러스터 관리자가 Kubernetes 버전에 맞는 cert-manager 버전을 선택해 설치한다. 아래 명령에서 `KUBECONFIG`, `DS2_CONTEXT`, `DS2_NAMESPACE`는 `connection.local.json`과 일치시킨다. 버전 변수에는 고객이 검토한 고정 버전을 지정한다.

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

Reloader는 고객 네임스페이스에서 실행한다. 이미 해당 네임스페이스에 설치되어 있으면 `certificate.reloaderDeployment`에 실제 Deployment 이름을 지정한다. Vector StatefulSet은 `tlsSecret` 이름을 지정해 그 Secret이 갱신될 때 순차 재시작한다. [cert-manager Helm 설치](https://cert-manager.io/docs/installation/helm/) · [Reloader Helm 설정](https://docs.stakater.com/reloader/latest/reference/helm-values.html)

### DNS-01 Issuer 선택

- 기존 Issuer를 재사용할 때는 `certificate.issuerRef.kind`를 `Issuer` 또는 `ClusterIssuer`로 지정하고 이름을 입력한다. 설치 스크립트는 Let’s Encrypt 운영 ACME 서버와 DNS-01 solver 구성을 확인한다. namespaced `Issuer`는 Vector와 같은 namespace에 둔다.
- 차트에서 Issuer를 만들 때는 `issuerRef.kind: Issuer`로 설정하고 `certificate.acme`에 연락처, ACME 계정 키를 저장할 Secret 이름, 고객 DNS 공급자의 `dns01` 설정을 넣는다. Cloudflare 예제의 `tlsSecret`과 `certificate`를 `deploy/values/customer.local.yaml`에 반영하고, 실제 공급자의 solver 형식과 Secret 이름에 맞게 수정한다. [공통 DNS-01 Helm 예제](examples/dns01.yaml)

운영 DNS 영역의 쓰기 권한을 제공하기 어려우면 `_acme-challenge.<수신 도메인>`을 별도 검증용 DNS 영역으로 CNAME 위임하고 `dns01`에 `cnameStrategy: Follow`를 설정한다. DNS API 자격 증명의 범위는 실제 TXT를 관리할 영역으로 제한한다. [cert-manager DNS-01 공급자와 위임](https://cert-manager.io/docs/configuration/acme/dns01/)

### 운영 발급 전 스테이징 시험

고객 승인 후 같은 DNS-01 solver로 별도 스테이징 `Issuer`를 준비한다. `spec.acme.server`는 `https://acme-staging-v02.api.letsencrypt.org/directory`로 지정하고, 계정 키와 테스트 인증서에는 운영과 별도 Secret 이름을 사용한다. `Certificate`의 `issuerRef`는 스테이징 Issuer를, `dnsNames`는 승인된 시험 도메인을 가리킨다. 최초 발급에서 `Challenge`의 DNS-01 성공과 `Certificate`의 `Ready`를 확인하고, `cmctl renew`를 사용한 재발급 시험에서 `status.revision`이 증가하는지 본다. 스테이징 인증서는 스테이징 시험에 사용한다. [Let’s Encrypt 스테이징](https://letsencrypt.org/docs/staging-environment/) · [cert-manager 갱신](https://cert-manager.io/docs/usage/certificate/#reissuance-triggered-by-user-actions)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" wait \
  --for=condition=Ready certificate/ds2-dns01-staging --timeout=10m
cmctl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" renew ds2-dns01-staging
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate ds2-dns01-staging -w
```

## 3. 운영 발급과 Vector 배포

`expose`가 준비한 네임스페이스에 Basic 및 S3 writer Secret을 만든다. 기본 Secret 이름은 `ds2-ingest-basic`과 `ds2-archive-writer`이며, 입력 이름을 바꿨으면 같은 이름을 사용한다. `kubectl get storageclass`에서 `storageClass`에 지정한 클래스의 PV 회수 정책이 `Retain`인지 확인한다. 고객 DNS에 A 레코드가 반영된 뒤 실행한다. 관리형 TLS를 사용하는 신규 설치에서 `deploy`는 먼저 같은 Helm 릴리스에 Issuer 참조와 `Certificate`를 적용한다. `Certificate`가 `Ready`이고 TLS Secret에 인증서와 키가 준비되면 같은 Service에 Vector를 올린다. 실행 중인 관리형 StatefulSet에서 재실행하면 수집기를 끄는 단계를 건너뛴다.

```sh
./scripts/deploy --env customer --profile fixed
./scripts/verify --env customer
```

`verify`는 공개 DNS와 실제 서버 인증서가 TLS Secret과 일치하는지 검증한다. `smoke`에는 시험용 Basic 자격 증명 `DS2_USERNAME`, `DS2_PASSWORD`와 Python SDK가 읽을 수 있는 고객 S3 읽기 프로파일 `AWS_PROFILE`을 주입한다. 읽기 권한은 대상 접두사의 객체 목록과 다운로드에 사용한다. 시험마다 새 `run-id`를 쓰고, 같은 입력을 다시 대조할 때는 기존 `run-id`로 `reconcile`을 실행한다.

```sh
./scripts/smoke --env customer --run-id baseline-001
./scripts/reconcile --env customer --run-id baseline-001 --timeout 390
```

DS2의 Custom HTTPS 수신점은 `https://<고객 수신 FQDN>/ds2`다. Helm의 `path`를 바꿨으면 변경한 경로를 사용한다. `.runtime/customer/runs/<run-id>/`의 `responses.jsonl`에 요청 응답을, `report.json`에 저장본 대조를 기록한다. Object Storage 경로는 `ds2/<stream>/ingest_date=YYYY-MM-DD/hour=HH/`이며 파티션 시각은 UTC다. `50,000,000`바이트 또는 `300`초가 기본 배치 기준이며, 수집기별로 배치하므로 같은 시간대에 여러 `.log.gz` 객체가 생성될 수 있다.

기존 수동 TLS 설치는 `certificate.enabled: false`와 현재 `tlsSecret`으로 관리한다. 그 설치를 자동 갱신으로 넘길 때는 현재 인증서, Secret 소유권, 새 `Certificate`로의 전환을 별도 변경으로 계획한다.

### 선택 사항 · NGINX 오류 응답 처리

기본값은 NodeBalancer에서 Vector로 직접 전달한다. NGINX가 업스트림 `502`·`504`를 `503`으로 변환하도록 구성할 때는 먼저 `ingressProxy.enabled: true`, `ingressProxy.routeTraffic: false`를 설정하고 같은 `deploy`를 실행한다. 두 NGINX 파드의 Ready와 독립 TLS·전송 시험을 확인하고 `ingressProxy.routeTraffic: true`로 다시 배포한다. 공개 Service의 선택자가 NGINX로 전환된다. 이 구성에서 프로세스가 원본을 보존한 뒤 응답이 끊기고 송신기가 같은 요청을 재시도하면 중복 저장이 가능하다. [재시도 시험 결과](TEST_RESULTS.md#장애와-재시도)

## 갱신 확인과 문제 해결

cert-manager의 `status.renewalTime`으로 다음 갱신 일정, `status.revision`과 `status.notAfter`로 발급 결과를 확인한다. 갱신 시 Reloader가 TLS Secret 변경을 감지하면 StatefulSet이 한 파드씩 교체되며 기존 PVC를 계속 사용한다. 갱신 시험에서는 교체 전후 PVC UID, 파드별 인증서 일련번호, 허용된 네트워크의 공개 TLS 검사, 새 합성 로그의 저장 결과를 확인한다. 고객 모니터링에 공개 인증서 만료와 `Certificate` 발급 실패를 연결한다.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate aggregator \
  -o custom-columns=NAME:.metadata.name,REVISION:.status.revision,RENEWAL:.status.renewalTime,EXPIRES:.status.notAfter
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" rollout status statefulset/aggregator --timeout=10m
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get pvc \
  -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,PV:.spec.volumeName
./scripts/verify --env customer
```

파드별 확인이 필요하면 별도 터미널에서 `pod/aggregator-0`과 `pod/aggregator-1`로 각각 포트 포워딩하고, 각 파드가 제공하는 공개 인증서 지문을 TLS Secret의 공개 인증서 지문과 비교한다. 아래 예시의 `TLS_SECRET_NAME`에는 Helm의 `tlsSecret`을 넣는다.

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

| 증상 | 확인 방법 |
| --- | --- |
| `expose`에서 IP가 대기 중 | `kubectl describe service aggregator`로 LKE CCM 이벤트와 고객 방화벽 설정을 확인한다. IP 할당 뒤 `expose`를 다시 실행한다. |
| DNS 주소가 다름 | `dig`로 공개 DNS의 A·AAAA와 고객 권한 DNS 응답을 비교한다. 대상 IPv4를 확인하고 TTL 이후 `deploy`를 다시 실행한다. |
| 인증서가 `Ready` 대기 시간을 넘김 | 고객 namespace에서 `kubectl describe certificate aggregator`와 `kubectl get certificaterequests,orders,challenges`를 본다. DNS API 권한, TXT 전파, CAA와 CNAME 위임 설정을 확인한다. 수정한 뒤 같은 설치 명령을 재실행한다. |
| Secret 갱신 뒤 공개 주소에 이전 인증서가 표시됨 | Reloader Deployment 상태·로그와 StatefulSet 이벤트를 확인한다. 각 파드의 TLS 응답을 확인하고 필요 시 같은 StatefulSet을 순차 재시작한 뒤 `verify`한다. |
| NodeBalancer IPv4가 교체됨 | `expose`로 새 값을 읽어 고객 A 레코드를 갱신한 뒤 `verify`한다. 수신 도메인이 같으면 인증서 갱신은 기존 DNS-01 구성으로 계속된다. |

## LKE에서 실행 중인 Grafana 접속

`fixed` 설치는 Vector 수집기 두 대를 배포한다. 모니터링에는 고객 LKE에 별도로 구성한 Prometheus와 Grafana 또는 고객이 이미 운영하는 인스턴스를 사용한다. Grafana 파드 하나에서 Prometheus의 데이터 소스를 통해 여러 노드와 수집기의 지표를 볼 수 있다.

Grafana를 LKE의 내부 `ClusterIP` Service로 운영하는 경우, 관리용 PC에서 Kubernetes API에 접근할 수 있고 대상 네임스페이스의 Service 조회 및 포트 포워딩 권한이 있으면 아래와 같이 접속한다. `KUBECONFIG`와 `DS2_CONTEXT`는 고객 클러스터 설정을 사용한다. 예제의 네임스페이스와 Service 이름을 실제 값으로 바꾸고, `GRAFANA_SERVICE_PORT`에는 조회한 Service의 HTTP 포트(`spec.ports[].port`)를 지정한다.

```sh
GRAFANA_NAMESPACE=monitoring
GRAFANA_SERVICE=grafana
kubectl --context "$DS2_CONTEXT" -n "$GRAFANA_NAMESPACE" get service "$GRAFANA_SERVICE"

GRAFANA_SERVICE_PORT=80
KUBECTL_PORT_FORWARD_WEBSOCKETS=true kubectl --context "$DS2_CONTEXT" \
  -n "$GRAFANA_NAMESPACE" port-forward --address 127.0.0.1 \
  "service/$GRAFANA_SERVICE" "3000:$GRAFANA_SERVICE_PORT"
```

포트 포워딩 명령을 실행한 PC에서 터미널을 열어둔 상태로 [Grafana 브라우저 화면](http://127.0.0.1:3000)을 열고 고객 Grafana 계정으로 로그인한다. PC의 `127.0.0.1:3000`은 `kubectl` 터널의 로컬 접속 주소다. Grafana는 LKE에서 실행된다. 로컬 포트 3000을 사용 중이면 명령의 왼쪽 포트를 `13000` 등으로 바꾸고 브라우저에서도 같은 포트를 사용한다. [Kubernetes 포트 포워딩](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_port-forward/)

여러 운영자가 포트 포워딩 없이 접속해야 하면 고객의 사내 VPN 또는 애플리케이션 접근 게이트웨이에서 Grafana Service로 이어지는 경로를 구성한다. 고객 내부 DNS 이름, HTTPS, 사용자 인증과 열람 권한을 적용하고 운영자 접속 경로는 DS2 로그 수신 주소와 분리한다.

### 수집기 자동확장 설정

기본 설치는 수집기 두 대를 사용한다. KEDA 연결은 별도 Helm 입력에서 `autoscaling.enabled`와 `autoscaling.keda.enabled`로 켠다. Prometheus 주소는 `autoscaling.keda.serverAddress`에 지정한다. `posts`와 `compressedBytes` 각각에 초당 전체 부하를 반환하는 PromQL 쿼리와 수집기 한 대의 목표값을 지정한다. 수집기 사이드카는 `drain-metrics` 포트에서 `ds2_intake_posts_total`과 `ds2_intake_compressed_bytes_total`을 제공한다. 요청 수는 인증된 POST의 응답 시점에 기록하며, 압축 바이트는 실제로 끝까지 읽은 gzip 본문의 크기를 집계한다.

KEDA 쿼리에서는 정상적으로 관측한 무부하에 값 0을, 관측 실패에는 빈 결과나 오류를 반환하도록 구성한다. `safeScaleDown.enabled`와 `autoscaling.keda.scaleDown.enabled`를 켜는 검증 프로파일은 별도 `ClusterIP` 릴리스에서 기존 TLS Secret을 사용한다. OpenKruise, `safeScaleDown.readerSecret` 및 OCI 레지스트리에서 당겨올 사이드카 이미지가 필요하다. 이미지 빌드 소스는 `services/collector-drain/Dockerfile`에 있다. 고객이 승인한 레지스트리에 빌드 결과를 등록하고 `safeScaleDown.image`에 digest 참조를 지정한다. 이 프로파일은 고정형 공개 설치와 별도로 검증하며, 실제 목표값과 안정화 시간은 설치 환경에서 확인한다. [KEDA ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/)

## GitHub 저장소와 GHCR 이미지 게시

공개 승인을 받은 뒤 전달 압축 파일을 푼 디렉터리의 내용을 GitHub 저장소의 루트에 올린다. `.github/workflows/`, `.gitignore`, `infra/.terraform.lock.hcl`도 포함한다. `.env`, kubeconfig, Terraform 상태·plan, 환경별 실제 입력 파일과 원본 로그는 고객 환경에서 관리한다. 프로젝트 코드에 재사용·수정·재배포 권한을 주려면 권리자가 라이선스를 선택해 저장소 루트에 `LICENSE`를 추가한다. [GitHub 저장소 라이선스](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

이미지 게시 작업은 소스 저장소 관리자가 릴리스 버전마다 한 번 수행한다. 같은 버전을 설치하는 고객은 공유받은 이미지 digest를 각자의 Helm 입력에 지정한다. 고객별 도메인, 버킷, 리전은 설치 입력에서 바꾼다. 이미 설치한 고객은 Helm의 이미지 digest를 바꿀 때 새 버전으로 전환한다.

1. 기본 브랜치에 `.github/workflows/publish-collector-drain.yml`이 있는 상태에서 **Actions → Build and publish collector-drain → Run workflow**를 선택한다. `version`에는 `v1.0.0` 형식의 새 버전을 입력한다. 기본값인 `publish=false`는 `linux/amd64` 이미지를 빌드하고 컨테이너 안에서 사이드카 단위 시험을 실행한다. [GitHub Actions 수동 실행](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/manually-running-a-workflow)
2. 이미지 게시 승인을 받으면 `publish=true`로 실행한다. 빌드와 시험에 성공한 이미지를 `ghcr.io/<저장소 소유자>/collector-drain:<version>`에 게시한다. 워크플로는 GitHub가 제공하는 `GITHUB_TOKEN`을 사용한다. 이미 같은 이름의 패키지가 있다면 패키지 설정에서 이 저장소의 Actions에 쓰기 권한을 부여한다. 게시된 이미지의 `ghcr.io/.../collector-drain@sha256:...` 경로는 실행 **Summary**에서 확인한다. [GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [GitHub 패키지의 Actions 권한](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#ensuring-workflow-access-to-your-package)
3. GHCR 패키지의 공개 여부는 GitHub 저장소와 별도로 확인한다. 패키지가 `Private`이고 공개 승인을 받았다면 **Package settings → Change visibility → Public**에서 설정한다. 공개 전환 뒤에는 비공개로 되돌릴 수 없다. [GitHub 패키지 공개 설정](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

## LKE에서 사이드카 이미지 다운로드

공개 버전 `v0.1.0`의 고정 이미지 주소는 공통 Helm 예제의 `safeScaleDown.image`에 있다. 이 예제는 기존 TLS Secret을 사용하는 격리 `ClusterIP` 릴리스의 사이드카 설정이다. KEDA 자동 축소를 켜려면 위의 수집기 자동확장 설정도 적용한다. [공통 안전 축소 Helm 예제](examples/safe-scale-down.yaml) · [공개 GHCR 패키지](https://github.com/hyoon2007/ds2-log-aggregator/pkgs/container/collector-drain)

공개 GHCR 이미지의 digest를 자동 안전 축소용 Helm 오버레이의 `safeScaleDown.image`에 지정하면 LKE 워커가 `ghcr.io`에서 인증 없이 내려받는다. 기본 `fixed` 프로파일에서는 사이드카가 비활성화돼 있다. 현재 워크플로의 대상이 `linux/amd64`이므로 이 이미지를 쓸 워커의 `kubernetes.io/arch`가 `amd64`인지 확인한다. [GitHub 공개 이미지 다운로드](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [Kubernetes 컨테이너 이미지](https://kubernetes.io/docs/concepts/containers/images/)

고객 환경 적용을 승인받은 뒤에는 실제 클러스터 context와 격리 릴리스의 namespace를 사용한다. Pod가 생성되면 `describe`의 Events에서 `Pulled` 또는 `ImagePullBackOff`를, `get`으로 컨테이너별 `imageID`를 확인한다. 다운로드가 실패하면 워커의 `ghcr.io` 접근, 패키지 공개 상태, digest와 이미지 아키텍처를 확인한다.

```sh
kubectl --context "$DS2_CONTEXT" get nodes -L kubernetes.io/arch
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" describe pod "$DRAIN_POD"
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" get pod "$DRAIN_POD" \
  -o 'jsonpath={range .status.containerStatuses[*]}{.name}{"\t"}{.imageID}{"\n"}{end}'
```

## 로컬 검증 결과

2026-12-11 KST에 Helm 3.15.3, kind 0.30.0의 Kubernetes 1.32.8, cert-manager 1.19.6, Reloader Helm 차트 2.2.21, Vector 0.63.0으로 검증했다.

| 검증 | 결과 |
| --- | --- |
| 스크립트 단위 시험 | 전체 14개 통과. 고객 A 레코드 문구와 IPv4 선택, Service 재사용과 IP 대기, 다른 IP 차단, 인증서 `Ready` 이후 수집기 배포, 발급 실패 및 배포 재실행을 검증했다. |
| Helm과 Terraform | Helm strict lint·template 양성 6개와 잘못된 입력 거절 3개 통과. 고객 인증서 관리 모드와 기존 수동 TLS 모드를 렌더링했다. 모든 고객 단계에서 두 Service의 명세가 동일했다. Terraform `fmt -check -recursive infra`를 통과했다. |
| 로컬 Kubernetes와 DNS-01 매니페스트 | cert-manager 웹훅을 적용한 서버 측 dry-run에서 운영 Let’s Encrypt DNS-01 `Issuer`와 `Certificate`가 모두 검증을 통과했다. Service만 설치한 단계, 인증서가 준비된 단계, 실제 Vector 두 파드가 준비된 단계를 같은 Helm 릴리스에서 확인했다. 실행 중인 StatefulSet에 인증서 초기 단계가 다시 적용되는 요청은 서버 측 Helm dry-run에서 거절됐다. |
| 인증서 갱신과 Vector 적용 | 로컬 자체서명 Issuer에서 `cmctl` 강제 갱신과 시험 인증서의 예약 시각을 앞당긴 자동 갱신으로 인증서 revision `1 → 2 → 3`을 확인했다. 두 번 모두 `aggregator-1`, `aggregator-0` 순으로 교체됐다. 관측 중 Ready 파드는 최소 한 대였다. PVC UID와 PV 이름이 유지됐고, 양쪽 파드가 매번 새 TLS Secret과 동일한 인증서를 제공했다. |
| 루프백 데이터 경로 | Vector와 모의 S3의 시간·크기 배치 시험에서 각각 gzip POST 8건이 HTTP 200을 반환했다. 두 실행에서 각각 24줄을 보관했으며 원본 대비 누락·중복·내용 변경은 0건이었다. |

로컬 단위 시험과 루프백 시험은 아래처럼 다시 실행할 수 있다. `evidence-dir`에는 아직 생성되지 않은 경로를 지정한다.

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

위 Terraform 테스트는 모의 provider를 사용한다. 로컬 스모크 시험에는 차트와 같은 Vector 버전의 호스트 실행 파일과 OpenSSL이 필요하다. 고객 DNS API의 실제 TXT 생성·삭제, Let’s Encrypt 스테이징 검증, 고객 NodeBalancer의 공개 수신 확인은 고객 입력과 별도 적용 승인을 받은 뒤 실행한다.

## 문서 유지 관리

한국어판을 기준으로 설치 절차나 시험 결과가 바뀌는 PR에서 두 언어를 함께 갱신한다. DNS-01 설정과 이미지 digest는 공통 Helm 예제에서 수정한다. [English README](README.en.md) · [영문 시험 결과](TEST_RESULTS.en.md)
