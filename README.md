# DS2 Vector Aggregator 설치 및 운영

**한국어** · [English](README.en.md)

Terraform으로 LKE와 Object Storage를 준비한다. Helm의 `LoadBalancer` Service에 NodeBalancer IPv4가 할당되면 설치 스크립트가 A 레코드를 안내한다. 고객 DNS 담당자가 A 레코드를 등록하고, cert-manager는 DNS-01 검증에 필요한 TXT와 TLS 인증서의 발급·갱신을 처리한다.

신규 설치의 기본값은 `integrated` 프로파일이다. NodeBalancer가 NGINX 두 대로 TCP 443을 전달한다. NGINX는 내부 `aggregator-vector` Service를 통해 Vector와 안전 축소 사이드카에 연결한다. KEDA는 내부 Prometheus에서 부하를 조회하고 OpenKruise StatefulSet의 복제 수를 조정한다. [공통 설치 값](deploy/values/customer.yaml) · [운영 주의 사항](#운영-주의-사항) · [시험 결과](TEST_RESULTS.md)

같은 네임스페이스의 별도 수집기 Service로 전달할 때는 `customer.local.yaml`에 `ingressProxy.upstream.serviceName`과 `ingressProxy.upstream.port`를 지정한다. 설치 스크립트는 Helm 업그레이드에도 이 값을 사용한다. 일반 통합 설치에서는 두 값을 생략하고 릴리스가 만든 `aggregator-vector` Service를 사용한다.

## 기본 사양과 산정 근거

| 항목 | 고객 기본값 |
| --- | --- |
| 신규 표준 LKE | Shared CPU 8GB `g6-standard-4` 두 대로 시작한다. 노드당 공유 vCPU 4개와 RAM 8GB다. 워커 노드와 수집기 Pod 수는 각각 2~5개이며 노드마다 수집기 한 대를 배치한다. [Linode 인스턴스 사양](https://www.akamai.com/cloud/pricing/cpu) |
| 수집기 | Vector와 안전 축소 사이드카의 합산 요청은 파드당 CPU `600m`, 메모리 `640Mi`다. |
| 수집기 PVC | 대당 `200Gi`. Vector 버퍼 상한은 `160GiB`다. 나머지 약 `40Gi`는 파일 시스템 여유 공간과 안전 축소 체크포인트에 사용한다. |
| Prometheus | 1개, 요청 CPU `500m`과 메모리 `1Gi`, 별도 `20Gi` PVC. 15초 간격으로 수집하며 14일 또는 TSDB 샘플 블록 16GB 한도를 적용한다. |
| 그 외 구성 | OpenKruise 및 KEDA 컨트롤러와 NGINX 두 대는 같은 워커를 사용한다. Grafana는 별도 설치 또는 고객 Grafana를 사용한다. |
| 초기 PVC 합계 | `2 × 200Gi + 20Gi = 420Gi`. 축소 후 수집기 PVC를 보존하므로 다시 사용하거나 승인된 절차로 정리할 때까지 볼륨 비용이 이어진다. |

평균 `4,630 hits/s`를 두 수집기에 균등 배분하면 대당 `2,315 hits/s`다. `3,000 hits/s`는 약 30% 여유를 둔 설계 목표다. 이 처리량을 지속할 수 있다는 가정에서 피크 `18,230 hits/s`에는 7대가 필요하며, 피크 중 수집기 한 대가 가용하지 않은 경우 8대가 필요하다. 짧은 피크에는 워커 초기화와 PVC 연결 시간이 영향을 준다. 대당 처리량과 부하 분산은 실제 DS2 배치 형상으로 확인한다.

표본의 압축 해제 후 평균 `2.6 kB/줄`과 `1 hit = 1줄` 가정에서 `3,000 hits/s`는 약 `7.8 MB/s`다. 빈 `160GiB` 버퍼에 해당하는 이론상 적체량은 약 6시간이다. 기본 체크포인트 모드는 축소 시점의 수락·저장 완료 건수와 파드·PVC 식별 정보를 작은 파일에 저장한다. 실제 가용 버퍼 시간은 로그 크기, 파일 시스템 사용량 및 업로드 처리량으로 확인한다. [Vector 디스크 버퍼](https://vector.dev/docs/architecture/buffering-model/)

기존 LKE를 사용하면 해당 워커 풀의 유형과 증설 한도를 운영자가 설정한다. 기존 PVC 확장은 Linode CSI 오프라인 확장 절차를 따른다. [Linode CSI 배포와 볼륨 확장](https://linode.github.io/linode-blockstorage-csi-driver/docs/deployment.html)

## 설치 입력

공개 저장소를 복제하거나 배포 압축 파일을 풀고 프로젝트 폴더에서 시작한다. 설치용 PC에 Terraform 1.9 이상(2.0 미만), Helm 3, Python 3.10 이상을 준비한다. LKE 1.36에는 kubectl `v1.36.x`, LKE 1.37에는 `v1.37.x`를 사용한다. DNS와 인증서 점검에는 `dig`, `openssl`을 사용한다. Terraform provider와 컨테이너 이미지를 가져올 수 있는 네트워크가 필요하다. `customer`는 배포본에서 설정 파일을 찾는 데 사용하는 값이다. 클러스터, 버킷, 네임스페이스의 실제 이름은 각 설정 항목에 입력한다.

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

`.env`의 `LINODE_TOKEN`에 설치할 계정의 API 토큰을 입력한다. `./scripts/account`의 출력 UUID를 `terraform.local.json`의 `target.account_euuid`에 넣는다. DS2의 Basic 인증에는 `DS2_USERNAME`과 `DS2_PASSWORD`를 입력하고, DS2 목적지에도 같은 값을 쓴다. 설치기가 `.env`를 읽으며, 터미널에 이미 설정된 값이 있으면 그 값을 우선한다. 실제 `.env`는 설치 담당자만 접근할 수 있게 하고 Git이나 배포 압축 파일에 넣지 않는다.

| `.env`의 Object Storage 항목 | 입력값 |
| --- | --- |
| `bucket_name` | Cloud Manager의 버킷 이름. 새 버킷이면 만들 이름. |
| `endpoint` | 버킷의 Object Storage 주소. 예시 `https://jp-osa-3.linodeobjects.com`. |
| `access_key` | 대상 버킷의 `Read/Write` 권한이 있는 Linode Access Key. |
| `secret_key` | 위 Access Key와 함께 발급받은 Linode Secret Key. |

설치기는 `endpoint`로 Linode에서 버킷 리전을 확인하고 버킷과 주소를 Terraform과 Helm에 전달한다. 버킷을 새로 만드는 경우 `bucket_name`과 `endpoint`를 먼저 입력한다. 버킷이 생성되면 대상 버킷으로 제한한 키를 발급받아 `access_key`와 `secret_key`에 입력한다. [Linode Object Storage 키 관리](https://techdocs.akamai.com/cloud-computing/docs/manage-access-keys)

| 입력 위치 | 고객에게 받을 값 |
| --- | --- |
| `terraform.local.json` | Linode 계정 EUUID, LKE 리전, 클러스터 이름과 Kubernetes 버전, 워커 타입과 `worker_autoscaler` 범위, 방화벽·Control Plane ACL 선택, 버킷 보관 정책. `existing_cluster_id`는 기존 LKE의 숫자 ID 또는 신규 생성 시 `null`. `existing_bucket`은 기존 버킷을 사용하면 `true`, 새 버킷을 만들면 `false`. |
| `connection.local.json` | kubeconfig 기본 경로 `.runtime/customer/kubeconfig`, context, namespace, `ingest_host`에 DS2가 접속할 공개 FQDN, Terraform 상태 방식과 필요한 경우 전용 HTTPS backend URL |
| `customer.local.yaml` | `stream`에 지정할 로그 보관 경로 이름(기본값 `ds2-logs`), 필요한 노드 선택 조건, `basicSecret`, `s3Secret`, `tlsSecret` 참조, `certificate.issuerRef`와 필요 시 `certificate.acme` |
| DNS 및 인증서 | 권한 DNS 공급자와 영역, A 레코드를 등록할 담당자, ACME 연락처, 검증 TXT를 생성·삭제할 권한이 있는 DNS API 자격 증명의 Secret 참조 또는 기존 Issuer의 종류와 이름 |

`connection.local.json`에서 Terraform 상태를 저장할 위치를 설정한다. HTTPS 저장소를 쓰면 `state_backend`를 `http`로 두고 `/aggregator-customer`로 끝나는 전용 HTTPS URL을 넣는다. `<state_url>/lock`의 `POST`와 `DELETE`로 잠금과 해제를 제공하는 저장소를 사용하고 backend 인증은 운영 환경에서 주입한다. 템플릿의 기본값 `state_backend: "local"`과 `state_url: null`은 상태를 설치 PC에 저장한다. 상태 파일 `.runtime/customer/terraform.tfstate`와 저장된 plan은 설치 담당자만 접근하도록 제한하고 상태 파일을 백업한다.

`register-secrets`는 DS2 인증 정보와 Object Storage 키를 각각 Kubernetes Secret으로 등록한다. Helm 값에는 Secret 이름을 입력한다. cert-manager를 사용할 때는 발급 전에 비어 있는 새 `tlsSecret` 이름을 선택한다. 템플릿의 `REPLACE_…`, `.invalid`, 문서용 IP와 예시 자원 이름을 검토하고 실제 설정값으로 채운다.

## 네트워크 옵션

고객 환경은 자체 Linode 계정과 Terraform 상태에서 시작한다. Cloud Firewall 연결과 Kubernetes API 접근 제어는 독립적으로 선택한다.

| 항목 | 사용 | 미사용 |
| --- | --- | --- |
| Control Plane ACL | Terraform 입력의 `control_plane_acl_enabled`를 `true`로 두고 `api_ipv4_cidrs`에 관리자의 승인된 IPv4 CIDR을 넣는다. 기본값은 `true`다. | 신규 표준 LKE에서 `control_plane_acl_enabled: false`, `api_ipv4_cidrs: []`를 지정한다. 이 경우 LKE의 IP 기반 API 접근 제한이 해제되고 Kubernetes 인증·권한은 계속 적용된다. |
| Cloud Firewall 연결 | 기존 고객 방화벽 ID를 사용한다. 신규 표준 LKE에서는 연결 설정의 `firewall_label`, `worker_firewall_after_create_id`와 Helm의 `nodeBalancerFirewallId`를 지정한다. 두 ID는 같은 방화벽을 가리켜야 한다. | 연결 설정의 두 방화벽 값을 `null`로 두고, Helm에서 `nodeBalancerFirewallId`를 생략한다. 고객 계정이나 플랫폼의 기본 방화벽 정책이 적용될 수 있다. |

통합 프로파일에서 자동 증설·교체된 워커의 방화벽은 계정 기본 방화벽 또는 고객이 관리하는 LKE Cloud Firewall Controller로 자동 연결한다. `worker_firewall_after_create_id`는 고정형 설치에서 지원한다. 고정형 설치에서는 Terraform apply가 새 워커의 방화벽을 연결하고 배포 전에 연결을 검증한다. 교체된 워커의 연결이 필요할 때는 `./scripts/protect-workers --env customer`를 실행한다. 고객이 워커의 조직 태그를 원하는 경우 Terraform 입력의 `additional_tags`에 지정한다.

기존 LKE의 ID를 넘기면 워커 풀과 방화벽, control plane 정책은 고객이 관리한다. `worker_autoscaler`를 `null`로 두고, Terraform 밖에서 선택한 풀의 자동확장을 구성한다. `nodeSelector`는 신규 노드를 포함해 같은 풀에서 유지되는 라벨을 사용한다. NodeBalancer에는 승인된 `nodeBalancerFirewallId`를 사용할 수 있다. [LKE 방화벽](https://techdocs.akamai.com/cloud-computing/docs/lke-network-firewall-details)

고정형 표준 LKE에서 같은 방화벽을 NodeBalancer에 직접 연결하는 방식도 선택할 수 있다. `connection.local.json`에 `nodebalancer_firewall_manual: true`와 `worker_firewall_after_create_id`, `firewall_label`을 지정하고 Helm의 `nodeBalancerFirewallId`는 생략한다. `expose`에서 IP가 할당되면 해당 IP의 NodeBalancer에 고객 Cloud Firewall을 연결하고 `expose`를 다시 실행해 연결을 검증한다. 이 모드에서 방화벽 미연결 상태는 첫 `expose`의 검증 오류로 표시된다. `deploy` 전에 다시 검증을 통과해야 한다.

통합 프로파일에서 NodeBalancer 방화벽을 별도로 연결할 때는 `nodebalancer_firewall_manual_id`에 승인된 ID를 입력하고 Helm의 `nodeBalancerFirewallId`를 생략한다. `expose`에서 나온 IP의 NodeBalancer에 방화벽을 붙인 뒤 같은 명령으로 연결을 검증한다. 워커 방화벽 자동 연결은 별도로 구성한다.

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

Terraform 적용 뒤 새 LKE의 kubeconfig를 받으려면 `./scripts/prepare-kubeconfig`를 실행한다. 설치기가 Linode API로 파일을 내려받으려면 LKE Read/Write 토큰과 해당 클러스터 관리자 역할이 필요하다. 기존 LKE를 사용한다면 관리자가 제공한 파일의 절대 경로를 `./scripts/prepare-kubeconfig --source "/path/to/supplied-kubeconfig.yaml"`에 지정한다. [Akamai kubeconfig API](https://techdocs.akamai.com/linode-api/reference/get-lke-cluster-kubeconfig)

설치기는 파일의 API 주소를 대상 LKE와 대조하고, 설치 폴더의 `.runtime/customer/kubeconfig`에 저장한다. 파일의 접속 이름은 `connection.local.json`의 `context`와 일치한다. kubeconfig 경로를 변경한 경우 상대 경로는 설치 폴더를 기준으로 해석한다.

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

Reloader는 고객 네임스페이스에서 실행한다. 이미 해당 네임스페이스에 설치되어 있으면 `certificate.reloaderDeployment`에 실제 Deployment 이름을 지정한다. 통합 프로파일에서 Reloader는 NGINX를 순차 재시작한다. 사이드카는 바뀐 Secret에서 다음 연결에 사용할 인증서를 읽으므로 수집기 파드가 유지된다. [cert-manager Helm 설치](https://cert-manager.io/docs/installation/helm/) · [Reloader Helm 설정](https://docs.stakater.com/reloader/latest/reference/helm-values.html)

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

## 3. 운영 발급과 통합 프로파일 설치

`expose`가 준비한 네임스페이스에 Basic과 S3 writer Secret을 만든다. 기본 Secret 이름은 `ds2-ingest-basic`, `ds2-archive-writer`이며, 입력 이름을 바꿨으면 같은 이름을 사용한다. `kubectl get storageclass`에서 `storageClass`에 지정한 클래스의 PV 회수 정책이 `Retain`인지 확인한다. 고객 DNS에 A 레코드가 반영된 뒤 실행한다. 관리형 TLS를 사용하는 신규 설치에서 `deploy`는 먼저 같은 Helm 릴리스에 Issuer 참조와 `Certificate`를 적용한다. `Certificate`가 `Ready`이고 TLS Secret에 인증서와 키가 준비되면 같은 Service에 NGINX와 내부 수집기를 연결하고 Prometheus를 배포한다. 설치 스크립트는 OpenKruise 1.9.2와 KEDA 2.21.0을 Helm으로 준비한다. 호환되는 기존 설치가 있으면 CRD와 외부 지표 API를 검사해 사용한다. 설치에는 클러스터 범위의 Helm 및 CRD 권한이 필요하다. 대상 Kubernetes 버전은 고객 승인 전 두 도구의 지원 범위와 통합 시험으로 확인한다. 실행 중인 관리형 StatefulSet에서 재실행하면 수집기를 끄는 단계를 건너뛴다.

```sh
./scripts/register-secrets --env customer
./scripts/deploy --env customer --profile integrated
./scripts/verify --env customer
```

`register-secrets`는 `.env`의 값으로 배포에 필요한 Secret을 만들고, 이미 있는 Secret은 필요한 항목만 확인한다. `verify`는 공개 DNS와 실제 서버 인증서가 TLS Secret과 일치하는지 검증한다. `smoke`는 DS2 인증 정보로 테스트 로그를 보내고, `.env`의 Object Storage 키로 대상 객체를 조회하고 다운로드한다. 테스트마다 새 `run-id`를 쓰고, 같은 입력을 다시 대조할 때는 기존 `run-id`로 `reconcile`을 실행한다.

```sh
./scripts/smoke --env customer --run-id baseline-001
./scripts/reconcile --env customer --run-id baseline-001 --timeout 390
```

`.runtime/customer/runs/<run-id>/responses.jsonl`의 HTTP `200`으로 수집기 수신을 확인하고, 같은 실행의 `report.json`에서 Object Storage 저장본 대조 결과를 확인한다. HTTP `200` 이후에도 Vector는 배치를 모으거나 업로드를 재시도할 수 있다.

DS2의 Custom HTTPS 수신점은 `https://<고객 수신 FQDN>/ds2`다. Helm의 `path`를 바꿨으면 변경한 경로를 사용한다. 통합 프로파일의 Object Storage 경로는 `ds2/<stream>/ingest_date=YYYY-MM-DD/hour=HH/collector=<pod-uid>/`이며 파티션 시각은 UTC다. 고객용 통합형과 고정형은 `5`초(`batchSeconds`) 또는 `50,000,000`바이트(`batchBytes`) 중 먼저 충족되는 조건으로 배치를 전송한다. 수집기별로 배치하므로 같은 시간대에 여러 `.log.gz` 객체가 생길 수 있다.

기존 수동 TLS 설치는 `certificate.enabled: false`와 현재 `tlsSecret`으로 관리한다. 그 설치를 자동 갱신으로 넘길 때는 현재 인증서, Secret 소유권, 새 `Certificate`로의 전환을 별도 변경으로 계획한다.

기존 고정형 설치는 `deploy/values/customer-fixed.yaml`과 `worker_autoscaler: null`로 유지할 수 있다. 새 통합형은 별도 네임스페이스에서 설치한다. 기존 고정형 릴리스의 수신점이나 PVC를 전환할 때는 고정형 버퍼를 비우고 수신 전환을 별도로 계획한다.

## 운영 주의 사항

### 중복이 발생할 수 있는 경우

로그 보관은 장애 복구 과정에서 발생할 수 있는 재시도 중복을 허용한다. 다음 두 구간에서 같은 로그가 다시 저장될 수 있다. [Vector 전달 보장](https://vector.dev/docs/architecture/guarantees/#delivery-guarantees) · [재시도 시험 결과](TEST_RESULTS.md#장애와-재시도)

- **DS2 → 수집기.** 수집기가 요청을 처리한 뒤 DS2가 성공 응답을 받지 못하면 DS2가 같은 요청을 다시 보낼 수 있다. NGINX는 업스트림 `502`·`504`를 `503`으로 반환한다.
- **Vector → Object Storage.** 저장소가 PUT을 완료했지만 Vector가 성공 응답을 받지 못한 상태에서 Vector가 재시작하면, PVC에서 복구한 로그가 새 객체 키로 다시 올라갈 수 있다. 이 경우 서로 다른 `.log.gz` 파일에 같은 줄이 들어간다.

수집기마다 독립적으로 배치하므로 같은 시간 파티션에 여러 `.log.gz` 파일이 생기는 것은 정상이다. 정확한 건수 집계가 필요한 소비자는 원본에 재전송 후에도 유지되는 이벤트 식별자가 있는지 확인하고, 그 식별자로 중복을 처리한다. 파일 이름이나 시간대만으로 로그 중복 여부를 판정할 수 없다.

### 저장 장애와 축소 보류

- **장기 저장 장애와 PVC 사용량을 감시한다.** 고객 통합 프로파일의 체크포인트 모드는 S3 `403 AccessDenied`를 재시도한다. 버킷·리전·S3 writer 권한을 확인하고, 권한 복구 뒤 장애 시간대의 누락 여부를 대조한다. 버퍼가 차면 입력을 대기시키는 `block` 정책으로 수신 지연이나 실패가 생길 수 있으므로 버퍼 사용량, PVC 여유 공간과 S3 오류를 함께 확인한다. 보존된 PVC에는 스토리지 비용이 계속 발생한다. [Vector S3 재시도 정책](https://vector.dev/docs/reference/configuration/sinks/aws_s3/#retry_strategy) · [Vector 디스크 버퍼](https://vector.dev/docs/architecture/buffering-model/)
- **축소 보류 원인을 확인한다.** 기본 체크포인트 모드는 수락 건수와 저장 완료 건수를 비교해 삭제를 보류하거나 해제한다. `PreparingDelete`가 지속되면 `ds2_collector_scale_down_blocked`, 사이드카 로그, Vector 버퍼 지표와 해당 파드의 저장 객체를 확인한다. 저장 대조가 끝날 때까지 PVC를 보존한다.
- **수신 상한을 실제 DS2 배치와 대조한다.** 사이드카의 요청당 상한은 gzip 8MiB, 압축 해제 32MiB, 로그 50,000건이다. 트래픽 전환 전에 실제 DS2 배치가 이 상한을 넘지 않는지 확인한다.

## 갱신 확인과 문제 해결

cert-manager의 `status.renewalTime`으로 다음 갱신 일정, `status.revision`과 `status.notAfter`로 발급 결과를 확인한다. 갱신 시 NGINX가 순차 교체되고, 수집기는 기존 파드와 PVC를 유지하며 새 인증서를 읽는다. 갱신 전후 파드와 PVC UID, 제공 인증서 지문, 합성 로그의 저장 결과를 확인한다. 고객 모니터링에 공개 인증서 만료와 `Certificate` 발급 실패를 연결한다.

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get certificate aggregator \
  -o custom-columns=NAME:.metadata.name,REVISION:.status.revision,RENEWAL:.status.renewalTime,EXPIRES:.status.notAfter
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" rollout status deployment/aggregator-ingress --timeout=10m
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
| Secret 갱신 뒤 공개 주소에 이전 인증서가 표시됨 | Reloader 및 NGINX Deployment 상태, Secret 투영 파일과 사이드카 로그를 확인한다. `verify`로 공개 HTTPS를 다시 검사한다. |
| NodeBalancer IPv4가 교체됨 | `expose`로 새 값을 읽어 고객 A 레코드를 갱신한 뒤 `verify`한다. 수신 도메인이 같으면 인증서 갱신은 기존 DNS-01 구성으로 계속된다. |

## LKE에서 실행 중인 Grafana 접속

통합 프로파일에 Prometheus가 포함된다. 고객이 운영하는 Grafana를 사용하면 인증된 내부 경로를 통해 이 Prometheus를 데이터 소스로 연결한다. 별도 대시보드 서버가 필요한 경우 고객 운영 범위에서 설치한다.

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

## 자동확장과 Prometheus 확인

`deploy/values/customer.yaml`에서 수집기 한 대당 초기 목표는 인증된 `5 POST/s` 또는 gzip `3,000,000 bytes/s`다. gzip 목표는 `3,000 hits/s × 1,000 bytes/hit` 가정으로 계산했다. 실제 POST 크기와 압축 비율을 확인해 두 임계값을 조정한다. KEDA는 2분 평균을 사용한다. 누락된 시계열이나 실패한 스크레이프는 빈 결과를 만들고 축소를 보류한다. 축소는 30분 안정화 뒤 한 번에 한 대씩 요청한다. OpenKruise는 해당 수집기를 Ready에서 제외하고, 사이드카가 저장 완료와 버퍼 소진을 확인한 뒤 제거하도록 제어한다. LKE 워커 자동축소는 수집기 파드가 사라질 때까지 해당 노드를 건너뛴다. [KEDA ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/)

```sh
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" get scaledobject,hpa,pod,pvc
kubectl --context "$DS2_CONTEXT" -n "$DS2_NAMESPACE" port-forward --address 127.0.0.1 service/aggregator-prometheus 9090:9090
```

[Prometheus 로컬 UI](http://127.0.0.1:9090)에서 `up{job="ds2-collectors"}`, `ds2_collector_draining`, `rate(ds2_intake_compressed_bytes_total[2m])`를 확인한다. 저장 오류나 집계 불일치로 축소가 대기 중이면 사이드카 로그와 Prometheus 경보 사유를 확인하고 PVC를 보존한다. 트래픽 전환 전 인수 시험에서는 DS2 응답, 저장 대조, 워커 자동 증설·축소를 함께 기록한다.

### PVC 체크포인트 기반 안전 축소

고객 통합 프로파일은 공개 사이드카 `v0.3.0`과 `safeScaleDown.mode: checkpoint`를 사용한다. 체크포인트는 축소를 시작할 때 수락·저장 완료 건수와 파드·PVC 식별 정보를 저장한다. 기존 `journal` 릴리스에서 전환할 때는 이전 버퍼를 비우고 저장본을 대조한 뒤, 새 PVC로 시작한 새 릴리스에 수신을 넘긴다. 이전 PVC와 장부는 대조와 원복 기간이 끝날 때까지 보존한다.

집계 모드에서는 Vector가 `403`을 재시도한다. 유효 집계가 없거나, 재시작 후 전송 건수가 맞지 않거나, 폐기 지표가 감지되면 삭제를 보류한다. 일부 배치가 저장된 직후 두 컨테이너가 모두 재시작하면 저장이 완료됐더라도 보류가 남을 수 있다. `ds2_collector_scale_down_blocked`와 `DS2CollectorScaleDownBlocked` 경보에서 사유를 확인하고, PVC를 보존한 상태에서 저장본을 대조한다. 사이드카에는 S3 reader Secret이 필요하지 않으며 운영자의 `reconcile`에는 대상 접두사 조회 권한이 계속 필요하다.

## GitHub 저장소와 GHCR 이미지 게시

공개 승인을 받은 뒤 전달 압축 파일을 푼 디렉터리의 내용을 GitHub 저장소의 루트에 올린다. `.github/workflows/`, `.gitignore`, `infra/.terraform.lock.hcl`도 포함한다. `.env`, kubeconfig, Terraform 상태·plan, 환경별 실제 입력 파일과 원본 로그는 고객 환경에서 관리한다. 프로젝트 코드에 재사용·수정·재배포 권한을 주려면 권리자가 라이선스를 선택해 저장소 루트에 `LICENSE`를 추가한다. [GitHub 저장소 라이선스](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

이미지 게시 작업은 소스 저장소 관리자가 릴리스 버전마다 한 번 수행한다. 같은 버전을 설치하는 고객은 공유받은 이미지 digest를 각자의 Helm 입력에 지정한다. 고객별 도메인, 버킷, 리전은 설치 입력에서 바꾼다. 운영 중 이미지나 수집기 설정을 변경할 때는 기존 PVC의 저장 대조와 롤아웃을 먼저 검증한다. 다음 파드가 PVC를 인수하려면 이전 파드의 저장 완료가 체크포인트에 기록돼 있어야 한다.

1. 기본 브랜치에 `.github/workflows/publish-collector-drain.yml`이 있는 상태에서 **Actions → Build and publish collector-drain → Run workflow**를 선택한다. `version`에는 `v1.0.0` 형식의 새 버전을 입력한다. 기본값인 `publish=false`는 `linux/amd64` 이미지를 빌드하고 컨테이너 안에서 사이드카 단위 시험을 실행한다. [GitHub Actions 수동 실행](https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/manually-running-a-workflow)
2. 이미지 게시 승인을 받으면 `publish=true`로 실행한다. 빌드와 시험에 성공한 이미지를 `ghcr.io/<저장소 소유자>/collector-drain:<version>`에 게시한다. 워크플로는 GitHub가 제공하는 `GITHUB_TOKEN`을 사용한다. 이미 같은 이름의 패키지가 있다면 패키지 설정에서 이 저장소의 Actions에 쓰기 권한을 부여한다. 게시된 이미지의 `ghcr.io/.../collector-drain@sha256:...` 경로는 실행 **Summary**에서 확인한다. [GitHub Container Registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [GitHub 패키지의 Actions 권한](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#ensuring-workflow-access-to-your-package)
3. GHCR 패키지의 공개 여부는 GitHub 저장소와 별도로 확인한다. 패키지가 `Private`이고 공개 승인을 받았다면 **Package settings → Change visibility → Public**에서 설정한다. 공개 전환 뒤에는 비공개로 되돌릴 수 없다. [GitHub 패키지 공개 설정](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

## LKE에서 사이드카 이미지 다운로드

통합 프로파일은 공개 버전 `v0.3.0`의 다음 고정 이미지 주소를 사용한다. 고객이 이미지를 게시하는 워크플로를 실행할 필요 없이 설치 시 LKE 워커에서 받는다. [공통 Helm 값](deploy/values/customer.yaml) · [공개 GHCR 패키지](https://github.com/hyoon2007/ds2-log-aggregator/pkgs/container/collector-drain)

```text
ghcr.io/hyoon2007/collector-drain@sha256:f1af015cc5e247b654a37a759d02908d5681f65ba43b93384d45f2e41c08954e
```

공개 GHCR 이미지의 digest를 자동 안전 축소용 Helm 오버레이의 `safeScaleDown.image`에 지정하면 LKE 워커가 `ghcr.io`에서 인증 없이 내려받는다. 기본 `integrated` 프로파일에 공개 이미지 digest가 들어 있다. 현재 워크플로의 대상이 `linux/amd64`이므로 이 이미지를 쓸 워커의 `kubernetes.io/arch`가 `amd64`인지 확인한다. [GitHub 공개 이미지 다운로드](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [Kubernetes 컨테이너 이미지](https://kubernetes.io/docs/concepts/containers/images/)

고객 환경 적용을 승인받은 뒤에는 실제 클러스터 context와 격리 릴리스의 namespace를 사용한다. Pod가 생성되면 `describe`의 Events에서 `Pulled` 또는 `ImagePullBackOff`를, `get`으로 컨테이너별 `imageID`를 확인한다. 다운로드가 실패하면 워커의 `ghcr.io` 접근, 패키지 공개 상태, digest와 이미지 아키텍처를 확인한다.

```sh
kubectl --context "$DS2_CONTEXT" get nodes -L kubernetes.io/arch
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" describe pod "$DRAIN_POD"
kubectl --context "$DS2_CONTEXT" -n "$DRAIN_NAMESPACE" get pod "$DRAIN_POD" \
  -o 'jsonpath={range .status.containerStatuses[*]}{.name}{"\t"}{.imageID}{"\n"}{end}'
```

## 로컬 검증 결과

통합 프로파일은 2026-12-12 KST에 로컬 Kind Kubernetes 1.36.4에서 검증했다. Helm lint·렌더링, Terraform 모의 계획 5건, Python 단위 시험 26건과 Kubernetes 서버 측 dry-run을 통과했다. OpenKruise 수집기 두 대가 서로 다른 노드에서 준비됐고 Prometheus 20Gi PVC와 수집기 200Gi PVC 두 개가 바인딩됐다. NGINX를 통해 합성 gzip POST 8건이 모두 HTTP 200을 반환했다. 모의 S3의 `.log.gz` 객체 2개에서 24줄을 대조해 누락·중복·내용 변경 0건을 확인했다. Prometheus는 수집기 두 대를 모두 관측했다. 로컬 시험에서는 디스크에 맞춰 Vector 버퍼만 300MB로 줄였으며 실제 LKE, 고객 DNS, 고객 장기 트래픽 검증은 승인 후 진행한다.

고정형의 이전 시험은 2026-12-11 KST에 Helm 3.15.3, kind 0.30.0의 Kubernetes 1.32.8, cert-manager 1.19.6, Reloader Helm 차트 2.2.21, Vector 0.63.0으로 검증했다.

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
  --kube-version 1.36.4 --set-string certificate.dnsName=logs.customer.example,ingressProxy.upstreamServerName=logs.customer.example
python tests/local_smoke.py --vector /path/to/vector --evidence-dir /tmp/ds2-customer-validation
```

위 Terraform 테스트는 모의 provider를 사용한다. 로컬 스모크 시험에는 차트와 같은 Vector 버전의 호스트 실행 파일과 OpenSSL이 필요하다. 고객 DNS API의 실제 TXT 생성·삭제, Let’s Encrypt 스테이징 검증, 고객 NodeBalancer의 공개 수신 확인은 고객 입력과 별도 적용 승인을 받은 뒤 실행한다.

## 문서 유지 관리

한국어판을 기준으로 설치 절차나 시험 결과가 바뀌는 PR에서 두 언어를 함께 갱신한다. DNS-01 설정과 이미지 digest는 공통 Helm 예제에서 수정한다. [English README](README.en.md) · [영문 시험 결과](TEST_RESULTS.en.md)
