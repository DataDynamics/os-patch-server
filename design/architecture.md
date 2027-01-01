# OS Patch Server 아키텍처

| 항목 | 내용 |
|---|---|
| 상태 | M1~M5 구현. 2차 이후 기능은 미구현. 절에 **(미구현)**으로 표시한 내용은 계획 |
| 작성일 | 2026-12-31 |
| 대상 OS | CentOS 7, Rocky Linux 8 / 9 / 10 (주 대상). RHEL은 호환 대상 |
| 운영 환경 | 폐쇄망 (외부망 접속 불가) |
| 보안 기본값 | TLS, 인증서, 작업 서명, GPG 검증 모두 **비활성화** (12장) |
| 구현 언어 | Python (Server, Agent 모두) |

## 1. 목적과 범위

- 다수의 CentOS/Rocky 서버에 보안 패치와 패키지 업데이트를 원격으로 일괄 적용합니다.
- 작업 결과는 서버별로 기록합니다.

### 1.1 필수 요구사항

| ID | 요구사항 |
|---|---|
| R1 | 모든 대상 서버에 Agent를 설치하며, sudo 권한으로 설치할 수 있습니다 |
| R2 | Server의 명령으로 Agent가 RPM 패치를 설치합니다 |
| R3 | 서버에 이미 설정된 YUM repo를 사용할 수 있습니다 |
| R4 | 한곳에 모아둔 RPM 파일로 업그레이드할 수 있습니다 |
| R5 | 업그레이드 현황과 이력이 서버별로 반드시 남습니다 |
| R6 | EL7, EL8, EL9, EL10을 지원합니다 |
| R7 | 인터넷이 없는 폐쇄망에서 설치, 운영, 업데이트할 수 있습니다 |
| R8 | 서명되지 않은 사내 RPM을 배포할 수 있습니다 |
| R9 | 서명, 인증서, GPG 검증 없이 동작합니다 |

### 1.2 범위 밖

- 메이저 버전 업그레이드(예: EL8 → EL9)
- 범용 원격 셸, 구성 관리(Ansible 등의 대체)
- RHEL 구독 콘텐츠의 수집과 Satellite 연동

### 1.3 가정

- 대상은 수천 대 이하이며, Server 1대로 처리합니다.
- 실제 한계는 부하 시험으로 확인합니다.
- 대상 서버에서 Server의 TCP 11111(설정 가능)으로 나가는 연결이 가능합니다.
- Server와 대상 서버는 접근이 통제된 관리망에 있습니다.
- 통신을 암호화하지 않으므로 이 가정이 보안의 핵심입니다.
- 내부 NTP로 시각을 맞춥니다.
- 동기화한 시각은 작업 만료와 유지보수 시간대 판단에 사용합니다.
- 패치 파일은 외부에서 받아 매체나 망연계로 반입합니다.

## 2. 핵심 설계 결정

| # | 결정 | 이유 |
|---|---|---|
| D1 | Agent가 Server로 접속하는 HTTP long-poll | 대상 서버에 인바운드 포트가 필요 없습니다 |
| D2 | 정해진 작업 타입만 실행하고 임의 명령은 금지 | Server 침해 시 피해 범위를 줄입니다 |
| D3 | 업로드 RPM도 내부 repo로 변환해 yum/dnf로 설치 | 의존성 해결과 이력 처리가 R3과 같아집니다 |
| D4 | Agent는 Python 3.6 호환 문법과 표준 라이브러리만 사용 | OS 기본 Python으로 동작하고 pip이 필요 없습니다 |
| D5 | 설치는 Agent와 분리된 systemd transient unit에서 실행 | Agent가 재시작되거나 업데이트되어도 설치가 끊기지 않습니다 |
| D6 | DB와 작업 큐는 SQLite로 구현 | 별도 구성요소의 설치·관리 불필요. Server 이중화는 어려움 |
| D7 | 패치 소스는 변경 불가능한 스냅샷으로 고정 | 개발에서 검증한 버전을 운영에 그대로 적용합니다 |
| D8 | 서명, 인증서, GPG 검증은 기본 비활성화 | 폐쇄망 운영 단순화와 미서명 사내 RPM 배포. 위험은 12장에 기록 |
| D9 | Agent는 서버별 토큰으로 식별 | 인증서 없이도 이력이 다른 서버와 섞이지 않습니다 |

## 3. 전체 구조

```mermaid
flowchart TB
    subgraph EXT["외부 (인터넷 가능한 PC 또는 서버)"]
        UP["Rocky 미러 / CentOS Vault"]
        COL["ospatch-collector<br/>수집, 번들 생성"]
        UP --> COL
    end

    COL -->|"번들, ISO, RPM<br/>(매체 또는 망연계)"| IMP

    subgraph SRV["폐쇄망: Patch Server"]
        API["ospatch-server<br/>FastAPI, RPM 제공"]
        WK["백그라운드 작업<br/>스케줄, repo 생성, 보고서"]
        IMP["반입, 해시 검사"]
        DB[("SQLite")]
        ST[("RPM 저장소")]
        API --> ST
        API --> DB
        WK --> DB
        IMP --> ST
        IMP --> DB
        WK --> ST
    end

    ADM["관리자: TUI"] -->|HTTP| API

    subgraph HOST["대상 서버: CentOS 7, Rocky 8 ~ 10"]
        AG["ospatch-agent<br/>systemd 서비스"]
        RN["ospatch-runner<br/>transient unit"]
        PM["yum / dnf"]
        AG --> RN --> PM
    end

    AG -->|"HTTP + 토큰: poll, 결과, 로그"| API
    PM -->|"HTTP: RPM 다운로드"| API
```

- Server와 대상 서버는 외부망에 접속하지 않습니다.
- collector는 외부에서 독립적으로 실행하는 도구이며, 없어도 ISO나 RPM 파일을 직접 반입할 수 있습니다.

## 4. 기술 스택

### 4.1 Server

| 영역 | 선택 |
|---|---|
| Server OS | EL9 또는 EL10 |
| Python | 3.12 |
| API | FastAPI, Uvicorn, Pydantic v2 |
| DB | SQLite (Python 내장 `sqlite3`, WAL 모드). 스키마는 번호순 SQL 파일로 관리 |
| 작업 큐 | SQLite 테이블. `BEGIN IMMEDIATE`로 한 번에 하나씩 가져감 |
| 관리 화면 | **TUI** (Textual). SSH 접속만으로 사용하며 관리자 API를 호출 |
| 파일 제공 | Server가 직접 제공. 동시 다운로드가 많으면 nginx를 앞에 추가 |
| repo 도구 | `createrepo_c`(Python wheel), `rpm` 명령 |

- Server의 Python 의존성은 wheel로 묶어 설치 번들에 포함합니다.
- 설치 시 `pip install --no-index`를 사용합니다.

### 4.2 Agent

| 항목 | EL7 | EL8 | EL9 | EL10 |
|---|---|---|---|---|
| 인터프리터 | `/usr/bin/python3` (3.6) | `/usr/libexec/platform-python` (3.6) | `/usr/bin/python3` (3.9) | `/usr/bin/python3` (3.12) |
| 기본 설치 여부 | **아님, `python3` 필요** | 예 | 예 | 예 |
| 패키지 관리자 | yum 3 | dnf 4 | dnf 4 | dnf 4 |
| 패키지 관리자 API | Python 2 `yum` | Python 3 `dnf` | Python 3 `dnf` | Python 3 `dnf` |
| 모듈 패키지 | 없음 | 있음 | 일부 있음 | 없음 |

Agent 호환성 규칙:

- Agent 코드는 Python 3.6에서 동작해야 합니다.
- walrus 연산자, `dataclasses`, `subprocess`의 `capture_output`은 사용하지 않습니다.
- Agent는 모든 EL 버전에 공통인 `tar.gz` 하나로 배포합니다.
- RPM 패키지는 만들지 않습니다.
- 설치 스크립트가 서버에 맞는 Python을 찾습니다.
- CentOS 7의 `python3`는 7.7 이후 repo에서 제공됩니다.
- 폐쇄망용 번들에 필요한 RPM을 포함하고, 7.6 이하에서의 설치 가능 여부는 별도로 시험합니다.
- HTTP 통신과 토큰 인증은 표준 라이브러리만으로 구현합니다.
- `openssl` 명령에 의존하지 않습니다.

## 5. Server 구성요소

| 프로세스 | 역할 | 권한 |
|---|---|---|
| `ospatch-server` | 관리자 API, Agent API, 토큰 확인, RPM 제공, 백그라운드 작업(배포 진행, 만료 처리, 반입, 알림) | 비 root |
| `ospatch-tui` | 관리자가 실행하는 터미널 화면. DB에 직접 접근하지 않음 | 관리자 계정 |

- Server는 한 프로세스로 실행합니다.
- 대기 중인 long-poll을 메모리에서 깨우고 SQLite 쓰기 경합을 줄입니다.
- repo 생성 같은 무거운 작업은 자식 프로세스로 실행합니다.
- Agent의 마지막 연락 시각은 메모리에 모아 30초마다 저장합니다.
- 비정상 종료 시 최대 30초의 연락 시각만 잃으며, 작업 이력은 즉시 저장합니다.
- DB 파일은 로컬 디스크에 둡니다.
- SQLite의 WAL 모드는 네트워크 파일시스템에서 안전하지 않습니다.
- RPM 저장소는 읽기 전용으로 제공합니다.
- 업로드는 관리자 API로만 가능합니다.

### 5.1 설정

- Server와 TUI 설정은 `config/config.yaml` 하나로 관리합니다.
- 알 수 없는 키가 있으면 시작하지 않습니다.
- DB 파일은 `db/ospatch.db`, 로그는 `log/`에 둡니다.
- Agent의 수집 주기 등은 Server가 poll 응답으로 전달합니다.
- 대상 서버에는 접속 주소와 토큰만 둡니다.
- OS 기본 Python에는 YAML 라이브러리가 없어 `agent.conf`는 INI 형식을 씁니다.

## 6. Agent

### 6.1 설치와 등록

```bash
tar xzf ospatch-agent-<버전>.tar.gz
sudo bash ospatch-agent-<버전>/bin/agent-install.sh --server http://patch.example.internal:11111
```

- 설치 스크립트는 파일을 새 디렉터리에 모두 복사한 뒤 이름을 바꿔 교체합니다.
- 패치 작업은 실행 중에 Agent 파일을 읽으므로, 진행 중인 작업이 있으면 교체하지 않습니다.
- RPM DB에 등록되지 않으므로 Agent 자신은 서버 인벤토리에 나타나지 않습니다.

1. Agent가 호스트명, `machine-id`, OS 정보를 보내 등록을 요청합니다.
2. Server가 서버별 무작위 토큰을 발급하고, DB에는 토큰의 해시만 저장합니다.
3. 새 서버는 `승인 대기`로 표시되며, 관리자가 승인하기 전에는 작업을 받지 않습니다.

   - 대량 설치 시 IP 대역별 자동 승인을 설정할 수 있습니다.

4. 이후 Agent는 `Authorization: Bearer <토큰>`으로 자신을 식별합니다.

- VM 복제로 같은 토큰이 여러 서버에서 쓰이면 `machine-id`와 접속 정보를 비교해 관리자에게 알립니다.
- 토큰은 관리자가 폐기하고 재발급할 수 있습니다.

### 6.2 실행 권한

- Agent는 **root 서비스로 실행**합니다.
- dnf 실행을 허용한 sudoers 계정도 임의 RPM의 scriptlet을 실행할 수 있습니다.
- 해당 계정의 권한은 사실상 root와 같습니다.

위험을 제한하는 방법:

- 허용된 작업 타입과 엄격한 인자 검증
- 셸을 거치지 않는 `subprocess` 인자 배열 사용
- 인바운드 포트 없음
- 작업의 대상 서버, 만료 시간, 중복 여부 확인

### 6.3 파일 배치

| 경로 | 내용 |
|---|---|
| `/usr/lib/ospatch-agent/`, `/usr/bin/ospatch-agent` | 프로그램과 관리 스크립트 |
| `/etc/systemd/system/ospatch-agent.service` | systemd unit |
| `/etc/ospatch/agent.conf` | Server 주소, 로컬 정책 |
| `/etc/ospatch/token` | 서버별 인증 토큰 (root 소유, 0600) |
| `/etc/ospatch/hooks.d/` | 서버 관리자가 등록한 전후 스크립트 |
| `/var/log/ospatch/agent.log` | Agent 로그. 10MB마다 교체, 이전 파일 5개 보관 |
| `/var/log/ospatch/job.log` | 작업 진행 단계, 변경된 패키지, 결과 |
| `/var/lib/ospatch/jobs/<job_id>/` | 작업 명세, 이벤트, 로그, 결과. 보고 후 90일 보관 |

- `job.log`는 작업 프로세스가 직접 기록합니다.
- Agent나 Server가 중단되어도 작업 로그는 남습니다.
- 작업 디렉터리의 파일 유무로 진행 상태를 판단합니다.

### 6.4 작업 타입

| 타입 | 동작 |
|---|---|
| `inventory.collect` | OS, 커널, 패키지, repo 정보 수집. poll 응답의 플래그로 전달하며 작업 이력을 만들지 않음 |
| `patch.plan` | 의존성을 계산해 변경 목록 생성(설치하지 않음) |
| `patch.apply` | 승인된 계획 설치 |
| `host.reboot` | 재부팅하고 부팅 후 상태 확인 |
| `agent.upgrade` | Agent 자체 업데이트 |
| `patch.rollback` | 제한된 조건에서의 되돌리기(3차) |

### 6.5 설치 프로세스 분리

```mermaid
sequenceDiagram
    participant S as Server
    participant A as Agent
    participant R as Runner
    participant P as yum/dnf
    A->>S: long-poll
    S-->>A: 작업 명세
    A->>A: 대상, 만료, 중복 확인
    A->>A: 작업 디렉터리에 기록
    A->>R: systemd-run으로 시작
    R->>P: 사전 점검, 다운로드, 설치
    R->>R: result.json 원자적 저장
    A->>S: 이벤트와 로그 전송
    Note over A,R: Agent가 재시작되어도 Runner는 계속 실행
    A->>R: 재시작 후 unit 상태와 result.json 확인
    A->>S: 최종 결과 전송
```

- EL7의 systemd 219에는 `systemd-run --wait`와 `--collect`가 없습니다.
- 네 버전 모두 unit 상태와 결과 파일로 완료를 판단합니다.
- Runner는 필요한 Python 모듈을 시작 시 모두 불러옵니다.
- 실행 중 Python 자체가 업데이트될 수 있기 때문입니다.
- `result.json`은 임시 파일에 쓰고 `fsync` 후 이름을 바꿉니다.

### 6.6 패키지 관리자 어댑터

```python
class PackageManager:
    def plan(self, request): ...        # 변경될 NEVRA 목록 반환
    def download(self, plan): ...
    def apply(self, plan): ...
    def installed_packages(self): ...
    def reboot_required(self): ...
```

- `YumAdapter`(EL7)는 계획 계산에 Python 2용 보조 스크립트를 호출하고 JSON으로 결과를 받습니다.
- `DnfAdapter`(EL8~10)는 별도 프로세스에서 `dnf` Python API로 계획을 계산합니다.
- 계획 계산과 설치는 한 프로세스에서 API로 이어서 실행합니다.
- dnf-automatic, yum-cron과 같은 방식입니다.
- 계획 확인과 실제 설치 사이에 다른 변경이 끼어들지 않습니다.
- 출력은 로그로만 보관합니다.
- 성공 여부는 종료 코드와 **설치 전후 RPM DB 비교**로 판정합니다.

## 7. 통신

### 7.1 Agent API

| 메서드 | 경로 | 용도 |
|---|---|---|
| POST | `/agent/v1/enroll` | 등록, 토큰 발급 (유일하게 토큰 없이 호출) |
| POST | `/agent/v1/poll` | 상태 보고, 작업 수신 (최대 30초 대기) |
| PUT | `/agent/v1/inventory` | 인벤토리 전송 |
| PUT | `/agent/v1/jobs/{id}/report` | 상태 이벤트, 로그 조각, 최종 결과 전송 |

- 이벤트에는 작업별 순번을 붙입니다.
- Server는 `(job_id, seq)`로 중복을 제거하므로 재전송이 안전합니다.
- Agent는 poll마다 끝나지 않은 작업 ID를 알립니다.
- Server는 응답이 유실된 작업을 다시 전달하고, Agent에서 사라진 작업은 `AGENT_LOST_JOB`으로 실패 처리합니다.
- 재연결 시 무작위 지연과 지수 백오프를 적용해 Server 재시작 직후의 동시 접속을 분산합니다.
- Server는 토큰의 host와 요청한 작업의 host가 일치하는지 항상 확인합니다.

### 7.2 작업 명세

```json
{
  "schema": 1,
  "job_id": "7c0e8a52-3f5b-4f0e-9a51-0a4c1b8f7d21",
  "host_id": "f2a1c9d4-6a0b-4a53-8f27-5b1d2e3c4a5f",
  "type": "patch.apply",
  "not_before": "2027-01-10T17:00:00Z",
  "expires_at": "2027-01-10T21:00:00Z",
  "params": {
    "source": {"kind": "snapshot", "snapshot_id": "rocky9-20270105"},
    "plan_sha256": "<승인된 계획의 해시>"
  }
}
```

- 작업 명세에는 서명하지 않습니다.
- `plan_sha256`으로 승인된 변경 목록과 실제 설치 목록을 비교합니다.
- `plan_sha256`은 위조 방지 수단이 아닙니다.
- 만료 시간은 설치를 **시작할 수 있는** 기한입니다.
- 이미 시작한 RPM 트랜잭션은 만료되어도 중단하지 않습니다.

## 8. 패치 소스와 repo 관리

### 8.1 소스 종류

| 종류 | 설명 | 재현성 |
|---|---|---|
| `host_repo` | 서버에 설정된 repo 중 지정한 것을 사용 | 낮음, repo 내용이 바뀔 수 있음 |
| `snapshot` | 반입한 미러나 ISO를 고정한 스냅샷 | 높음 |
| `upload` | 관리자가 올린 RPM 묶음 (미서명 사내 RPM 포함) | 높음 |

- 폐쇄망에서는 `snapshot`과 `upload`를 기본으로 사용합니다.
- 이미 운영 중인 내부 repo가 있으면 `host_repo`도 사용할 수 있습니다.

### 8.2 RPM 업로드 처리

1. 격리 영역에 저장하고 SHA-256을 계산합니다.
2. `rpm -K --nosignature`로 파일 손상 여부를 확인합니다.

   - 서명은 확인하지 않습니다.

3. RPM 헤더에서 이름, 버전, 아키텍처를 확인합니다.

   - 대상 OS와 메이저 버전은 관리자가 지정하며 `any`도 가능합니다.

4. 묶음마다 별도 스냅샷으로 만듭니다.
5. 서명 여부는 차단 조건이 아닌 참고 정보로만 표시합니다.
6. 업로드한 사람, 시각, 해시를 감사 로그에 남깁니다.

- 같은 NEVRA인데 내용이 다른 RPM은 거부합니다.
- 재빌드한 사내 RPM은 Release 값을 올려야 이력과 업그레이드 판단이 정확합니다.
- RPM 의존성은 서버마다 설치된 패키지가 달라 업로드 시점에 완전히 검증할 수 없습니다.
- 최종 확인은 각 서버의 `patch.plan`에서 합니다.

### 8.3 EL 버전별 주의점

EL7 메타데이터:

- 최신 `createrepo_c`의 기본 압축 방식은 EL7 yum이 읽지 못할 수 있습니다.
- 직접 올린 RPM의 메타데이터는 항상 gzip과 sqlite로 만듭니다.
- 미러의 메타데이터는 원본을 그대로 씁니다.

EL8/9 모듈:

- 미러는 모듈 메타데이터까지 함께 가져옵니다.
- 업로드 RPM repo에는 모듈 정보가 없으므로 `module_hotfixes=1`을 적용합니다.
- 활성 스트림과 다른 RPM도 설치될 수 있으니 미리 보기에서 확인합니다.

미서명 RPM:

- `gpgcheck=0`으로 설치합니다.
- RPM 자체의 손상 검사(digest)는 별도로 동작합니다.
- 오래된 도구로 만든 RPM은 EL9/10과 FIPS 환경에서 시험합니다.

배포판 분리:

- CentOS와 Rocky repo는 섞지 않습니다.
- 대상의 `/etc/os-release`와 맞지 않으면 작업을 거부합니다.
- 사내 RPM은 여러 배포판에 허용하도록 지정할 수 있습니다.

### 8.4 대상 서버에서의 적용

1. 작업 명세에 repo 이름과 경로(`/repos/<스냅샷>/<repo>/`)를 넣습니다.
2. Agent가 자신이 접속하는 Server 주소를 경로 앞에 붙입니다.
3. yum/dnf API에 임시 repo로 추가합니다.

- `/etc/yum.repos.d/`는 변경하지 않습니다.
- 스냅샷을 지정하면 서버에 설정된 repo는 따로 적은 것만 사용합니다.
- yum/dnf의 기본 설정을 읽으므로 관리자가 `exclude`로 막아둔 패키지는 업데이트되지 않습니다.
- 서버에 프록시가 설정되어 있어도 Patch Server에는 직접 접속합니다.
- 스냅샷마다 repo 이름이 다르므로 이전 스냅샷의 메타데이터 캐시는 다음 작업에서 지웁니다.
- 스냅샷 조건을 모르는 0.3.0 미만의 Agent에는 작업을 만들지 않습니다.
- 서버의 repo로 잘못 설치되는 것을 막기 위해서입니다.

### 8.5 저장 구조

```
repo/
├── pool/<앞 2자리>/<sha256>     # RPM을 내용별로 한 번만 저장
├── snapshots/<이름>/<repo>/     # Agent에 공개. RPM은 pool의 하드링크
└── staging/                     # 반입 중. 완성된 뒤 snapshots로 이동
```

- `pool`과 `snapshots`는 같은 파일 시스템에 있어야 합니다.
- 스냅샷을 삭제하면 다른 스냅샷이 쓰지 않는 RPM도 지웁니다.
- 진행 중인 작업이 쓰는 스냅샷은 삭제할 수 없습니다.
- 디스크 여유 공간이 1GB 아래로 내려가면 반입을 중단합니다.

## 9. 폐쇄망 운영

### 9.1 반입 방법

| 방법 | 용도 |
|---|---|
| 배포판 ISO | 최초 기준 스냅샷 생성 |
| 미러 디렉터리 | 정기 패치. 외부 PC에서 `reposync`로 메타데이터와 함께 받음 |
| 개별 RPM | 사내 RPM, 긴급 패치 |

Server의 로컬 경로에 파일을 두고 `bin/server-repo.sh import`로 반입합니다.

### 9.2 반입 절차

```mermaid
flowchart LR
    A["외부에서 reposync"] --> B["매체 또는<br/>망연계 반입"]
    B --> C["메타데이터의<br/>SHA-256과 비교"]
    C --> D["새 스냅샷 공개"]
    D --> E["개발 적용 후<br/>같은 스냅샷을 운영에 적용"]
```

- 별도의 번들 형식은 만들지 않습니다.
- repo 메타데이터에 모든 파일의 SHA-256이 이미 있습니다.
- SHA-256은 복사 중 손상이나 누락을 찾는 용도입니다.
- 서명을 확인하지 않으므로 고의로 바꾼 미러는 탐지하지 못합니다.
- 증분 반입은 새 메타데이터와 추가된 RPM만 옮깁니다.
- 이전 스냅샷에도 없는 RPM이 있으면 반입을 거부하며, 관리자가 `--allow-missing`으로 허용할 수 있습니다.
- 중단된 반입을 다시 실행하면 이미 복사한 RPM은 건너뜁니다.
- 검사가 모두 끝난 뒤에만 스냅샷을 공개합니다.
- 부분 반입 상태는 Agent에 노출되지 않습니다.

### 9.3 OS별 패치 출처

| OS | 외부 출처 | 신규 보안 패치 |
|---|---|---|
| CentOS 7 | CentOS Vault (7.9.2009) | **없음.** 2024-06-30 지원 종료 |
| Rocky 8 / 9 / 10 | Rocky 공식 미러 | 지원 기간 동안 제공 |

- collector는 공개 미러만 사용하므로 구독이나 Satellite가 필요 없습니다.
- CentOS 7은 마지막 공개 버전까지만 올릴 수 있습니다.
- 이후 취약점은 상용 연장 지원 RPM이나 자체 빌드 RPM을 `upload`로 배포하거나 OS를 이전해야 합니다.
- UI는 CentOS 7에 **지원 종료**를 표시합니다.
- "적용할 업데이트 없음"이 안전하다는 뜻으로 보이지 않게 합니다.

### 9.4 보안 권고 정보

- Rocky는 미러의 `updateinfo`를 그대로 공개합니다.
- 대상 서버의 dnf가 보안 업데이트를 고릅니다.
- 권고 ID와 CVE를 Server DB에 저장·조회하는 기능은 **(미구현)**입니다.
- CentOS 7 공식 repo와 `upload` RPM에는 권고 정보가 없어 "보안 업데이트만" 조건을 적용할 수 없습니다.
- 전체 업데이트나 패키지 지정 방식을 사용하고, UI에는 **권고 정보 없음**으로 표시합니다.
- 화면에 권고 데이터의 기준일을 항상 표시합니다.
- 데이터는 마지막 반입일까지만 유효합니다.

### 9.5 폐쇄망 배포물

Server 설치 번들에 포함하는 항목:

- Server RPM
- Python 3.12 RPM
- Python wheel
- Agent 설치 파일
- CentOS 7용 `python3`와 의존 RPM
- 설치 문서

## 10. 패치 작업 흐름

### 10.1 일괄 작업(campaign)

1. 대상 서버, 카나리 서버, 패치 조건을 정합니다.

   - 대상은 만들 때 고정합니다.

2. 각 서버에서 `patch.plan`을 실행해 실제 변경 목록을 만듭니다(동시 20대).
3. 검토자가 변경 목록을 확인하고 승인합니다.
4. 카나리에 설치합니다.

   - 모두 성공하면 기본적으로 멈추고 관리자의 확인을 기다립니다.

5. 나머지 서버에 정해진 동시 실행 수만큼 설치합니다.

```mermaid
stateDiagram-v2
    [*] --> PLANNING
    PLANNING --> REVIEW: 계산 완료
    PLANNING --> COMPLETED: 설치할 서버 없음
    REVIEW --> RUNNING: 승인
    RUNNING --> PAUSED: 카나리 완료, 자동 중단, 일시 중단
    PAUSED --> RUNNING: 재개
    RUNNING --> COMPLETED
    PAUSED --> COMPLETED: 남은 서버 없음
    PLANNING --> CANCELLED
    REVIEW --> CANCELLED
    RUNNING --> CANCELLED
    PAUSED --> CANCELLED
```

- 진행 상태는 모두 DB에 있습니다.
- 작업 결과를 받을 때와 30초마다 다음 단계를 판단하므로 Server를 재시작해도 이어집니다.
- 한 서버는 끝나지 않은 일괄 작업 하나에만 들어갈 수 있습니다.
- 끝나지 않은 일괄 작업이 쓰는 스냅샷은 삭제할 수 없습니다.
- 변경이 없거나 설치하지 못한 카나리는 검증한 것으로 보지 않습니다.
- 카나리로 확인한 서버가 없으면 멈춥니다.
- `patch.apply` 직전에 의존성을 다시 계산해 해시를 비교합니다.
- 승인된 계획과 다르면 설치하지 않고 `PLAN_CHANGED` 사유로 실패 처리합니다.
- `host_repo`는 승인 후 내용이 바뀔 수 있으므로 일괄 배포에는 스냅샷을 권장합니다.

### 10.2 작업 상태

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> DISPATCHED
    PENDING --> CANCELLED
    PENDING --> EXPIRED
    DISPATCHED --> PRECHECK
    DISPATCHED --> EXPIRED
    PRECHECK --> DOWNLOADING
    PRECHECK --> FAILED
    DOWNLOADING --> INSTALLING
    DOWNLOADING --> FAILED
    INSTALLING --> VERIFYING
    INSTALLING --> FAILED
    INSTALLING --> UNKNOWN
    PRECHECK --> REBOOTING
    REBOOTING --> VERIFYING
    REBOOTING --> FAILED
    REBOOTING --> UNKNOWN
    VERIFYING --> SUCCEEDED
    VERIFYING --> FAILED
    UNKNOWN --> VERIFYING
    UNKNOWN --> FAILED
    SUCCEEDED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

- 현재 취소는 Agent에 전달하기 전(`PENDING`)에만 가능합니다.
- RPM 트랜잭션을 강제로 종료하면 RPM DB가 손상될 수 있습니다.
- 설치 중 연락이 끊기면 실패로 단정하지 않고 `UNKNOWN`으로 둡니다.
- Agent가 돌아오면 실제 상태로 판정합니다.
- `UNKNOWN`은 배포 중단 기준에서 실패로 계산하고, 자동 재시도하지 않습니다.
- 설치(`patch.apply`)와 재부팅(`host.reboot`)은 별도 작업입니다.
- 설치 작업은 재부팅이 필요해도 `SUCCEEDED`로 끝내고 `reboot_required=true`를 따로 표시합니다.

### 10.3 사전 점검

- 유지보수 시간대와 작업 만료 시간
- `/`, `/var`, `/boot` 여유 공간
- RPM DB 정상 여부, 미완료 트랜잭션, 패키지 관리자 lock
- repo 접근
- OS 계열, 버전, 아키텍처 일치
- 시각 오차
- 서버에 등록된 사전 스크립트 결과

정밀 점검:

- 미리 보기 조건에 `test`를 지정합니다.
- RPM을 내려받아 rpm 시험 트랜잭션을 실행합니다.
- dnf는 `tsflags=test`, yum은 `_doTestTransaction`을 사용합니다.
- RPM DB와 파일은 변경하지 않습니다.
- scriptlet도 실행하지 않습니다.
- 실패하면 `TEST_FAILED` 또는 `DOWNLOAD_FAILED`로 종료합니다.
- 점검에 실패한 서버는 설치 대상에서 제외합니다.
- 설치 작업에는 `test` 조건을 적용하지 않습니다.

### 10.4 재부팅과 검증

재부팅 허용 설정:

- `reboot.enabled`가 `true`일 때만 재부팅합니다. 기본값은 `false`입니다.
- 차단은 Server가 합니다. 재부팅 작업과 재부팅을 포함한 일괄 배포의 생성을 403으로 거부하고, Agent에 전달하기 직전에도 확인합니다.
- `false`로 시작하면 대기 중인 재부팅을 취소하고, 끝나지 않은 일괄 배포의 정책을 `never`로 바꿔 감사 로그에 남깁니다.
- TUI는 `GET /admin/v1/settings`로 Server의 설정을 조회해 안내합니다.
- Agent가 이미 받은 재부팅은 취소하지 못합니다.

재부팅 준비:

- 먼저 RPM 트랜잭션 잠금을 얻습니다.
- 현재 `boot_id`, 기본 커널, 기존 실패 서비스를 `reboot.json`에 기록하고 재부팅합니다.
- 다른 RPM 작업이 진행 중이면 재부팅하지 않습니다.

부팅 후 확인:

- 부팅 후 Agent가 이 기록을 보고 결과를 판정합니다.
- systemd의 부팅이 끝나고 1분이 지난 뒤 확인합니다.
- 부팅이 15분 넘게 끝나지 않으면 경고를 붙이고 판정합니다.
- 재부팅 전후 `/proc/sys/kernel/random/boot_id`를 비교해 실제 재부팅 여부를 확인합니다.
- 부팅한 커널이 기본 커널과 같은지 확인합니다.
- `systemctl --failed`에 새로 추가된 서비스가 없는지 확인합니다.
- 사후 스크립트는 **(미구현)**입니다.

재부팅 정책과 필요 여부:

- 일괄 배포의 재부팅 정책은 `never`, `if_required`, `always` 중에서 선택합니다.
- 필요 여부는 `needs-restarting -r`로 판단합니다.
- 도구가 없으면 실행 중 커널과 설치된 커널을 비교합니다.
- `needs-restarting`은 옛 커널로 부팅한 경우를 놓칠 수 있습니다.
- 실행 중인 커널이 기본 커널과 다르면 재부팅이 필요한 것으로 봅니다.
- 커널 비교만으로는 glibc 등의 변경을 놓칠 수 있어 판단 근거도 기록합니다.

일괄 배포의 완료 기준:

- 일괄 배포에서는 재부팅 확인까지 끝나야 그 서버가 끝난 것으로 봅니다.
- 동시 설치 수와 카나리 판정, 실패 수에 모두 포함합니다.

### 10.5 자동 중단

- 카나리 단계에서는 1대만 실패해도 `PAUSED`로 바꿉니다.
- 이후에는 실패 수가 `max_failures`(기본 0)를 넘으면 `PAUSED`로 바꿉니다.
- 설치와 재부팅의 `FAILED`와 `UNKNOWN`을 실패로 셉니다.
- 시작 기한이 지나 설치하지 않은 서버(`EXPIRED`)는 바뀐 것이 없으므로 세지 않습니다.
- 다만 카나리라면 멈춥니다.
- 중단하면 아직 전달하지 않은 작업을 회수해 설치 대기로 되돌립니다.
- 이미 전달한 서버는 끝까지 진행합니다.
- 재개는 관리자가 직접 합니다.
- 재개할 때까지의 실패는 확인한 것으로 표시해 다시 세지 않습니다.
- 서버 그룹과 클러스터별 동시 작업 수 제한은 **(미구현)**입니다.
- 클러스터는 별도 일괄 작업으로 나누고 동시 실행 수를 1로 합니다.

### 10.6 리포트

1. 배포·작업 상태가 바뀌면 DB 트리거가 `report_queue`에 등록합니다.
2. Server가 대기열을 읽어 HTML 파일을 만듭니다.
3. 파일을 만든 뒤 대기열에서 해당 항목을 삭제합니다.

- 모든 종료 경로에서 리포트를 생성합니다.
- 파일 쓰기에 실패하거나 Server를 재시작해도 처리를 이어갑니다.
- 같은 작업은 같은 파일 이름을 사용합니다.
- 늦게 도착한 결과도 반영합니다.
- Agent가 보낸 값은 모두 HTML 이스케이프합니다.

### 10.7 롤백

자동 롤백은 기본 제공하지 않습니다.

- `yum/dnf history undo`는 이전 RPM이 repo에 있어야 하며, scriptlet이 바꾼 설정이나 데이터는 되돌리지 못합니다.
- 커널 문제는 이전 커널로 부팅해 복구합니다.
- 중요 서버는 패치 전 VM 또는 LVM 스냅샷을 권장합니다.
- 3차 기능으로 일부 패키지의 다운그레이드만 지원하며, glibc와 systemd 같은 핵심 패키지는 제외합니다.

## 11. 데이터 모델

```mermaid
erDiagram
    HOSTS ||--o{ HOST_PACKAGES : has
    HOSTS ||--o{ JOBS : receives
    CAMPAIGNS ||--o{ JOBS : contains
    SNAPSHOTS ||--o{ CAMPAIGNS : source
    JOBS ||--o{ JOB_EVENTS : records
    JOBS ||--o{ JOB_PACKAGE_CHANGES : changes
    JOBS ||--o{ JOB_LOGS : logs
    ADVISORIES ||--o{ ADVISORY_PACKAGES : fixes
```

| 테이블 | 주요 컬럼 |
|---|---|
| `hosts` | id, hostname, os_id, os_version, arch, kernel, boot_id, agent_version, last_seen_at, reboot_required, status |
| `host_groups`, `host_tags` | 그룹(환경, 클러스터), 태그 |
| `host_tokens` | host_id, token_hash, issued_at, revoked_at |
| `host_packages` | host_id, name, epoch, version, release, arch, collected_at |
| `snapshots` | id, kind, os_id, os_major, arch, repos, package_count, size_bytes, created_by, deleted_at |
| `snapshot_rpms` | snapshot_id, nevra, sha256, signed (직접 올린 RPM만) |
| `campaigns` | id, name, state, message, params, parallel, max_failures, pause_after_canary, reboot, canary_done, requested_by, approved_by |
| `campaign_hosts` | campaign_id, host_id, position, canary, plan_job_id, apply_job_id, reboot_job_id, excluded_reason, accepted |
| `jobs` | id, campaign_id, host_id, type, state, failure_code, plan, spec, started_at, finished_at |
| `job_events` | job_id, seq, state, message, agent_time, received_at |
| `job_package_changes` | job_id, name, arch, action, old_evr, new_evr, result, advisory_ids |
| `job_logs` | job_id, seq, stream, 저장 위치, sha256 |
| `external_changes` | host_id, detected_at, 변경 전후 패키지 |
| `advisories`, `advisory_packages` | 권고 ID, CVE, 심각도, 수정 버전 |
| `report_queue`, `reports` | 만들 리포트의 대기열, 만든 파일 이름 |
| `audit_logs` | actor, action, target, before, after, source_ip, created_at |

### 11.1 이력 보존 규칙 (R5)

- 서버 1대에 대한 작업 1건은 `jobs` 1행입니다.
- 대상 목록은 campaign 시작 시 고정합니다.
- `job_events`, `job_package_changes`, `audit_logs`는 추가만 가능합니다.
- UPDATE와 DELETE는 트리거로 막습니다.
- DB 파일에 쓰기 권한이 있는 OS 계정은 트리거를 제거할 수 있습니다.
- DB 파일 권한을 0600으로 제한합니다.
- 백업은 별도 서버에 보관합니다.
- 서버를 폐기해도 행을 지우지 않고 `status=retired`로 바꿉니다.
- 작업 당시의 호스트명과 OS 버전은 작업에 복사해 둡니다.
- 나중에 서버 정보가 바뀌어도 이력은 유지됩니다.
- Agent는 Server가 수신을 확인할 때까지 결과를 로컬에 보관합니다.
- 작업 없이 RPM DB가 바뀌면 `external_changes`에 기록해 수동 패치도 확인할 수 있게 합니다.
- 버전 비교는 문자열 비교가 아닌 RPM의 EVR 규칙을 사용합니다.

보존 기간 기본값:

- **작업 이력·감사 로그:** 무기한
- **상세 로그:** 1년
- 조직 정책에 맞춰 보존 기간을 조정합니다.

## 12. 보안

운영 단순화와 미서명 RPM 배포를 위해 다음 기능을 기본으로 끕니다.

| 기능 | 기본값 | 대신 사용하는 것 |
|---|---|---|
| TLS, 서버/클라이언트 인증서 | 끔 | HTTP, 서버별 토큰 |
| 작업 명세 서명 | 끔 | 대상, 만료, 중복 확인 |
| RPM 및 repo GPG 검증 | 끔 | 파일 손상 검사(SHA-256, digest) |
| 번들 서명 | 끔 | SHA-256 목록 |

### 수용하는 위험

- 관리망 통신을 가로채거나 변조할 수 있는 사람은 Agent 토큰을 탈취할 수 있습니다.
- 작업과 RPM을 변조하면 **대상 서버에서 root 권한으로 코드를 실행할 수 있습니다.**
- 토큰과 SHA-256은 이러한 공격을 막지 못합니다.
- Patch Server나 업로드 권한이 침해되면 모든 대상 서버로 피해가 퍼질 수 있습니다.
- 변조된 RPM이 반입되어도 자동으로 탐지하지 못합니다.

### 필요한 보완 조치

- Patch Server의 11111 포트는 대상 서버 대역과 관리자 단말에서만 접근하도록 방화벽으로 제한합니다.
- 관리망을 일반 업무망과 분리합니다.
- 업로드한 RPM의 해시와 작업자를 기록합니다.
- 임의 명령 실행은 이 설정에서도 제공하지 않습니다.

보안 기능의 추가 설정:

- TLS는 앞단 프록시와 Agent의 `server` 주소 설정으로 나중에 켤 수 있게 합니다.
- GPG 검증은 repo별 `gpgcheck` 설정으로 나중에 켤 수 있게 합니다.
- 작업 서명은 구현하지 않습니다.
- 필요해지면 프로토콜 버전을 올려 작업 서명을 추가합니다.

### 12.1 관리자 권한

- 로그인, 계정, 역할은 두지 않습니다.
- 관리자 API는 접속 IP로만 제한합니다.
- **설정:** `admin.allowed_cidrs`
- **기본값:** Patch Server 자체 접속만 허용

운영 전제:

- Patch Server에 로그인할 수 있는 모든 OS 계정이 관리자 기능을 쓸 수 있으므로, SSH 접속 권한을 관리자에게만 줍니다.
- 감사 로그의 작업자 정보는 TUI를 실행한 OS 계정명을 **그대로 신뢰한 참고값**입니다.
- 사람을 구분하려면 각자의 OS 계정으로 접속합니다.
- 앞단에 프록시를 두면 모든 접속이 프록시 주소로 보이므로 프록시에서 `/admin/` 경로를 차단해야 합니다.

## 13. 장애 처리

| 상황 | 동작 |
|---|---|
| Server 중단 | 설치 중인 작업은 계속되고 결과는 로컬에 보관 후 재전송 |
| Agent 비정상 종료 | systemd가 재시작, Runner 상태를 확인해 이어서 보고 |
| 설치 중 전원 차단 | `INTERRUPTED` 보고. 관리자 복구 전 패치 차단 |
| 재부팅 후 미복귀 | 제한 시간 후 `UNKNOWN`, 관리자 알림, 배포 중단 기준에 반영 |
| Server 디스크 부족 | 새 반입과 업로드 차단, 이력 기록용 공간은 별도 확보 |
| Server 유실 | DB, RPM 저장소, 설정 백업으로 복구 |

설치 중 전원 차단 대응:

- 부팅 후 실제로 변경된 패키지를 비교해 `INTERRUPTED`로 보고합니다.
- 자동 복구는 하지 않습니다.
- rpm은 설치한 파일에 `fsync`를 실행하지 않습니다.
- 패키지를 푸는 동안 `syncfs`로 디스크에 기록합니다.
- 기록 간격은 최소 0.1초이며, 디스크가 느리면 더 길어집니다.
- RPM DB에 기록하기 직전에도 `syncfs`를 실행합니다.
- 이를 통해 파일이 0바이트로 남거나 부팅에 실패하는 손상을 줄입니다.
- 설치 직전에 RPM DB를 백업합니다.
- 중단되면 관리자가 `agent-recover.sh`로 복구한 뒤 다시 패치합니다.
- 복구 전 패치 요청은 `RECOVERY_NEEDED`로 거부합니다.

백업과 복구:

- `bin/server-backup.sh`로 실행 중에도 DB와 `config.yaml`을 백업합니다.
- `bin/server-restore.sh`로 복구합니다.
- DB 파일을 직접 복사하면 WAL의 최신 내용이 빠질 수 있습니다.
- RPM 저장소는 따로 백업합니다.
- 새 DB의 무결성과 버전을 확인한 뒤 기존 DB를 교체합니다.
- 이전 DB는 `var/backup/replaced-<시각>/`에 보관합니다.

복구 시 작업 상태:

- 옛 DB를 복구하면 완료된 작업이 재전달되거나 배포가 자동 재개될 수 있습니다.
- 이를 막기 위해 대기 작업은 취소합니다.
- 이미 시작한 작업은 `UNKNOWN`으로 바꿉니다.
- 실행 중인 배포는 `PAUSED`로 바꿉니다.

## 14. 기능 우선순위

| 단계 | 기능 |
|---|---|
| 1차 | 등록, 인벤토리, 세 가지 패치 소스, 폐쇄망 반입, 계획/적용, 서버별 이력, 단계적 배포, 재부팅, 감사 로그 |
| 2차 | 유지보수 시간대, CVE 조회, 전후 스크립트, 알림, 준수율 보고서 |
| 3차 | 제한적 롤백, 거점별 repo 캐시, kpatch, Server 이중화(필요 시 DB를 PostgreSQL로 전환) |

## 15. 프로젝트 구조

```
os-patch-server/
├── bin/                    # server-*.sh(Patch Server용), agent-*.sh(대상 서버용, Agent 설치 파일에 포함),
│                           # server-start.sh, server-stop.sh, server-status.sh, tui.sh, server-install.sh 등
├── config/config.yaml
├── design/architecture.md
├── package/                # 폐쇄망 설치 파일
│   ├── requirements.txt
│   ├── wheels/             # Python wheel
│   ├── rpms/               # Python 등 OS 패키지
│   └── agent/              # Agent 설치 파일(tar.gz)
├── src/
│   ├── ospatch_server/     # API, 업무 규칙, DB 모델, migration
│   ├── ospatch_tui/
│   ├── ospatch_agent/      # Python 3.6 호환
│   ├── packaging/agent/    # systemd unit
│   └── tests/
├── db/                     # SQLite DB 파일. Git 제외
├── repo/                   # 반입한 RPM과 스냅샷. Git 제외
├── report/                 # 작업이 끝날 때마다 만드는 HTML 리포트. Git 제외
├── log/                    # server.log, console.log. Git 제외
└── var/                    # 실행 중 생성(백업, PID, 가상환경), Git 제외
```

- Server와 Agent는 지원 Python 버전이 다르므로 코드를 직접 공유하지 않습니다.
- Server는 현재와 직전 버전의 Agent 프로토콜을 지원합니다.

## 16. 구현과 검증 계획

| 단계 | 내용 | 완료 기준 |
|---|---|---|
| M1 | 등록, 토큰 인증, 인벤토리 | EL7~10 VM 4종이 등록되고 패키지 목록이 일치 |
| M2 | 단일 서버 계획/적용, 이력 | 설치 중 Agent를 종료해도 결과가 정확히 기록 |
| M3 | 업로드 RPM, 스냅샷, 번들 반입 | 외부 연결을 차단한 VM에서 전체 과정과 미서명 RPM 설치 성공 |
| M4 | 일괄 배포, 재부팅, 자동 중단 | 카나리 실패 시 다음 단계로 진행하지 않음 |
| M5 | TUI 보완, 감사 로그 검색과 CSV, 백업/복구 | 복구 시험 통과 |

시험 환경:

- 단위 시험은 Python 3.6, 3.9, 3.12에서 실행합니다.
- 통합 시험 대상은 CentOS 7.9와 Rocky 8, 9, 10입니다.
- 설치와 재부팅 시험은 컨테이너가 아닌 VM에서 실행합니다.
- 컨테이너로는 커널 업데이트와 재부팅을 검증할 수 없습니다.
- SELinux enforcing 상태를 기본으로 하고 FIPS 모드도 시험합니다.

필수 장애 시험:

- 설치 중 네트워크 차단
- Agent 종료
- 전원 차단
- 디스크 부족
- 손상된 RPM과 번들
- 중복 작업 전달

가장 불확실한 부분은 EL7 호환성과 설치 중단 복구이므로 UI보다 먼저 검증합니다.

## 17. 확인이 필요한 사항

### 결정됨

- EL7에는 CentOS 7이 포함되며, 주 대상은 CentOS와 Rocky입니다.
- 외부망 접속과 Satellite는 없습니다.
- 서명되지 않은 사내 RPM을 배포합니다.
- 서명, 인증서, GPG 검증은 기본으로 끕니다.
- 관리 화면은 Web이 아닌 TUI로 만듭니다.
- DB는 SQLite를 사용합니다.
- Server 이중화는 계획에 없습니다.

### 미정

| # | 질문 | 영향 |
|---|---|---|
| Q1 | CentOS 7의 최소 마이너 버전은 무엇입니까? | Agent용 `python3` 설치 의존성 |
| Q2 | CentOS 8 또는 CentOS Stream도 있습니까? | 별도 채널과 패치 출처 |
| Q3 | 지원 종료된 CentOS 7의 신규 취약점을 어떻게 처리합니까? | 연장 지원, 자체 빌드, OS 이전 |
| Q4 | 외부 미러 수집용 PC가 있습니까? 반입 방식과 용량 제한은 무엇입니까? | collector 필요 여부, 번들 분할 |
| Q5 | 서버 대수, 거점 수, 회선 대역폭은 얼마입니까? | 용량 산정, repo 캐시 필요 시점 |
| Q6 | x86_64 외의 아키텍처가 있습니까? | 미러 용량, 시험 범위 |
| Q7 | 이력 보존 기간과 감사 기준이 있습니까? | 저장 용량, 보고서 형식 |
