# DS2 로그 수집기 Windows 설치

함께 받은 **DS2 로그 수집기 설치 가이드 (Windows)**를 열고 PowerShell에서 진행합니다. Windows용 Terraform, Helm 3, kubectl, Python을 사용합니다.

프로젝트 폴더에서 Python 가상 환경을 만든 뒤 설치기의 명령을 확인합니다.

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
py -3.13 -m venv .venv
$Python = Join-Path $PWD '.venv\Scripts\python.exe'
& $Python -m pip install -r scripts/requirements.txt
& $Python ./scripts/aggregator --help
```

설치 담당자만 접근할 수 있는 폴더에서 `.env`를 사용합니다. `LINODE_TOKEN`을 입력하고 `& $Python ./scripts/aggregator account`를 실행해 설치할 계정의 EUUID를 확인합니다. 버킷 설정에는 `bucket_name`, `endpoint`, `access_key`, `secret_key`를 입력합니다. DS2 인증에는 DS2 목적지와 같은 `DS2_USERNAME`과 `DS2_PASSWORD`를 입력합니다.

설정 파일 작성 후 실행하는 사전 점검은 다음과 같습니다.

```powershell
& $Python ./scripts/aggregator preflight
```

같은 방식으로 `plan`, `apply`, `expose`, `register-secrets`, `deploy`, `verify`, `smoke`를 실행합니다. 각 단계에 필요한 값과 확인 방법은 Windows 설치 가이드에 있습니다.
