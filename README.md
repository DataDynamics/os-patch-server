# OS Patch Server

폐쇄망 서버의 보안 패치를 일괄 적용하는 Server와 Agent입니다.

- **지원 OS:** CentOS 7, Rocky 8/9/10
- **사용자 매뉴얼:** [docs/manual.md](docs/manual.md)
- **설계 문서:** [design/architecture.md](design/architecture.md)

현재 구현 범위:

- **M1:** Agent 등록·승인, 인벤토리 수집
- **M2:** 서버별 패치 미리 보기·설치·이력
- **M3:** 미러·ISO·RPM 반입과 배포
- **M4:** 일괄 배포, 재부팅

## 아키텍처

![OS Patch Server 아키텍처: 외부 RPM을 폐쇄망으로 반입하고, TUI와 HTTP API로 작업을 관리하며, 대상 서버의 Agent와 Runner가 yum/dnf로 패치를 설치하는 구조](design/images/architecture.png)

- 외부 미러·ISO·RPM을 반입해 변경 불가능한 스냅샷으로 보관합니다.
- 관리자는 SSH로 접속해 TUI에서 점검과 배포를 승인합니다.
- Agent는 HTTP long-poll로 작업을 받고 결과를 보고합니다.
- yum/dnf는 Patch Server에서 RPM을 내려받습니다.
- 대상 서버에는 인바운드 포트를 열지 않아도 됩니다.
- 등록 정보와 작업 이력은 SQLite에 저장합니다.
- 점검·작업 결과 리포트는 `report/`에 저장합니다.

## 주요 화면

전체 화면과 사용 방법은 [사용자 매뉴얼](docs/manual.md)에 있습니다.

**서버 목록:** 연결 상태, 승인 여부, OS, 재부팅 필요 여부를 한 화면에서 확인합니다.

![서버 목록. 5대가 승인을 기다리고 있다](docs/images/manual/main-pending.png)

**패치 미리 보기:** 설치하기 전에 바뀔 패키지와 버전을 확인합니다.

![web-01의 변경 목록. 패키지 86개](docs/images/manual/plan-result.png)

**일괄 배포:** 카나리 서버에 먼저 설치하고 나머지 서버로 넘어갑니다.

![카나리 web-02에 설치하는 중](docs/images/manual/campaign-canary.png)

**결과 리포트:** 서버별 결과와 변경된 패키지를 HTML 파일로 남깁니다.

![일괄 배포 결과 리포트](docs/images/manual/report.png)

## 디렉터리

| 경로 | 내용 |
|---|---|
| `bin/` | 설치, 실행, 상태 확인 스크립트 |
| `config/config.yaml` | Server와 TUI 설정 |
| `src/` | 소스 코드, systemd unit, 테스트 |
| `package/` | 폐쇄망 설치용 wheel, Agent 설치 파일, OS 패키지 |
| `docs/` | 사용자 매뉴얼 |
| `design/` | 설계 문서 |
| `db/` | SQLite DB 파일. Git 제외 |
| `repo/` | 반입한 RPM(`config.yaml`의 `repo.path`). Git 제외 |
| `report/` | 작업별 결과 리포트. Git 제외 |
| `log/` | `server.log`(서버 로그, 크기별 자동 교체), `console.log`(시작 오류). Git 제외 |
| `var/` | 실행 중 생성되는 파일(백업, PID, 가상환경). Git 제외 |

## Server 설치

설치 준비:

- [package/README.md](package/README.md)에 따라 파일을 준비합니다.
- Python 3.12를 설치합니다.
- DB는 SQLite를 사용합니다. 별도 설치는 필요 없습니다.

```bash
bin/server-install.sh
bin/server-start.sh
bin/tui.sh
```

- TUI에는 로그인이 없습니다.
- 관리자 기능은 Patch Server 자체 접속만 허용합니다. SSH로 접속해 TUI를 실행합니다.
- 다른 주소는 `config.yaml`의 `admin.allowed_cidrs`에 추가합니다.

| 스크립트 | 기능 |
|---|---|
| `server-start.sh`, `server-stop.sh`, `server-restart.sh` | 시작(DB 스키마 갱신 포함), 중지, 재시작 |
| `server-status.sh` | 상태 확인. 종료 코드 0 정상, 1 응답 이상, 3 중지 |
| `tui.sh` | 관리 화면 |
| `server-repo.sh` | RPM 반입, 스냅샷 목록과 삭제 |
| `server-audit.sh` | 감사 로그를 CSV로 출력 |
| `server-backup.sh`, `server-restore.sh` | DB와 설정의 백업, 복구 |
| `server-install.sh` | 폐쇄망 설치 |
| `download-packages.sh`, `build-agent.sh` | 외부 PC에서 wheel 다운로드, Agent 설치 파일(`tar.gz`) 생성 |

감사 로그 출력 예:

```bash
bin/server-audit.sh --since 2027-01-01 --until 2027-01-31 > audit.csv
```

## Agent 설치

- `bin/build-agent.sh`로 Agent 설치 파일을 만듭니다.
- `package/agent/ospatch-agent-<버전>.tar.gz`를 대상 서버로 옮깁니다.
- 대상 서버에서 아래 명령을 실행합니다.

```bash
tar xzf ospatch-agent-0.5.0.tar.gz
sudo bash ospatch-agent-0.5.0/bin/agent-install.sh --server http://<Patch Server>:11111
```

- RPM 대신 `tar.gz`를 사용합니다. 지원 OS 모두 같은 파일을 씁니다.
- 설치·등록·시작·재부팅 후 자동 시작을 한 번에 설정합니다.

설치·업데이트 조건:

- **CentOS 7:** OS 패키지 `python3`를 먼저 설치합니다. `package/README.md`를 참고합니다.
- **Rocky:** OS에 포함된 Python을 사용합니다.
- **업데이트:** 새 파일을 풀고 `--server` 없이 같은 설치 스크립트를 실행합니다.
- 업데이트해도 등록 정보는 유지됩니다.
- 패치 작업 중에는 Agent를 업데이트하지 않습니다.
- RPM으로 설치한 0.3.0 이하도 같은 방법으로 전환합니다. 이전 RPM은 자동 제거됩니다.

설치 후 스크립트는 대상 서버의 `/usr/lib/ospatch-agent/bin/`에 있습니다.

| 스크립트 | 기능 |
|---|---|
| `agent-start.sh` | 시작. 재부팅 후 자동 시작도 함께 설정 |
| `agent-stop.sh` | 중지. 재부팅하면 다시 시작되며, 계속 꺼 두려면 `--disable` 사용 |
| `agent-restart.sh` | 재시작 |
| `agent-recover.sh` | 설치 중 전원이 끊긴 서버의 RPM DB 복구 |
| `agent-uninstall.sh` | 제거. 등록 정보, 작업 기록, 로그까지 지우려면 `--purge` 사용 |
| `agent-status.sh` | 버전, 등록 여부, 실행 상태. 종료 코드 0 실행 중, 3 중지 또는 미설치 |

Agent 로그:

- **경로:** 대상 서버의 `/var/log/ospatch/`
- **읽기 권한:** root만 허용
- **보관:** 파일별 10MB마다 교체, 이전 파일 최대 5개 유지

| 파일 | 내용 |
|---|---|
| `agent.log` | 시작·중지, 서버 접속 상태, 작업 접수·보고 |
| `job.log` | 패치 조건·진행 단계·결과, 변경된 패키지의 이전/이후 버전 |

- Agent 로그는 `journalctl -u ospatch-agent`로도 확인합니다.
- yum/dnf 상세 출력은 `/var/lib/ospatch/jobs/<작업 ID>/output.log`에 저장합니다.

TUI에서 서버를 선택하고 `a`로 승인하면 인벤토리가 수집됩니다.

## RPM 반입

- 반입한 RPM은 변경 불가능한 **스냅샷**으로 보관합니다.
- 같은 스냅샷을 쓰면 개발·운영에 같은 버전을 설치합니다.
- Patch Server에 `rpm` 명령이 필요합니다.

```bash
# 배포판 ISO (root 권한 필요)
sudo bin/server-repo.sh import Rocky-9.4-x86_64-dvd.iso --os rocky --version 9 --name rocky9-base
# 미러 디렉터리 (하위 repodata 전체 검색)
bin/server-repo.sh import /mnt/usb/rocky9 --os rocky --version 9 --name rocky9-20270105
# 사내 RPM (미서명 허용)
bin/server-repo.sh import ./rpms --os any --version any --name inhouse-1

bin/server-repo.sh list
bin/server-repo.sh delete rocky9-base
```

미러는 인터넷에 연결된 같은 버전의 OS에서 메타데이터까지 받습니다.

```bash
dnf reposync --download-metadata --repoid baseos --repoid appstream -p /mnt/usb/rocky9    # Rocky 8 이상
reposync -l -m --download-metadata -r base -r updates -p /mnt/usb/centos7                 # CentOS 7
```

- **검증:** 파일별 SHA-256을 메타데이터와 비교합니다. 손상·누락 파일이 있으면 반입하지 않습니다.
- **증분 반입:** 새 메타데이터와 추가된 RPM만 옮겨도 됩니다.
- 삭제하지 않은 기존 스냅샷의 RPM은 자동 재사용합니다.
- `--newest-only`로 받았다면 반입 시 `--allow-missing`을 붙입니다. 메타데이터의 옛 버전이 빠져 있기 때문입니다.
- 같은 RPM은 스냅샷 수와 관계없이 한 번만 저장합니다.
- 스냅샷 이름은 삭제 후에도 재사용할 수 없습니다.
- 사내 RPM을 다시 빌드할 때는 Release 값을 올립니다.
- 버전이 같고 내용이 다른 RPM은 반입하지 않습니다.
- 11111 포트에 접속 가능한 서버는 인증 없이 RPM을 내려받을 수 있습니다.

## 패치 설치

TUI에서 서버를 선택하고 `p`를 누릅니다.

1. 패치 대상, 스냅샷, 제외할 패키지를 정합니다.
2. 설치 없이 계산한 변경 목록을 확인합니다.
3. `u`로 설치합니다. 서버나 repo 변경으로 목록이 달라졌다면 설치하지 않습니다.
4. `j`로 결과와 변경된 패키지를, `o`로 설치 로그를 확인합니다.

패치 대상:

- 전체 업데이트
- 보안 업데이트만
- 지정 패키지 업데이트
- 새 패키지 설치

repo 선택:

- 스냅샷만 선택하면 해당 스냅샷만 사용합니다.
- 서버의 repo도 함께 쓰려면 repo ID를 입력합니다.
- 둘 다 비우면 서버에서 활성화된 모든 repo를 사용합니다.
- 사용할 repo에 하나라도 접속하지 못하면 작업이 실패합니다.
- 폐쇄망에서는 스냅샷이나 내부 repo ID를 지정합니다.

참고 사항:

- GPG 검증은 해당 작업에서만 끕니다. 서버의 repo 설정은 유지합니다.
- 재부팅 필요 여부만 표시합니다. 재부팅은 별도로 실행합니다.
- CentOS 7은 보안 권고 정보가 없어 "보안 업데이트만"을 지원하지 않습니다.
- **Agent 버전:** 스냅샷·새 패키지 설치는 0.3.0 이상, 그 외는 0.2.0 이상
- **작업 기록:** 대상 서버의 `/var/lib/ospatch/jobs/`

### 정밀 점검

- 기본 미리 보기는 변경 목록만 계산합니다.
- 조건 입력 화면에서 **정밀 점검**을 선택하면 RPM 다운로드와 설치 시험도 진행합니다.
- 실제 패키지는 설치하지 않습니다.
- 일괄 배포에서도 사용할 수 있습니다. 점검에 실패한 서버에는 설치하지 않습니다.
- Agent 0.5.0 이상이 필요합니다.

점검 범위:

- RPM 다운로드와 손상 여부
- 다른 패키지와의 파일 충돌
- rpm 의존성
- 디스크 공간(`/boot` 포함)

주의 사항:

- 설치 스크립트 오류와 설치 후 서비스 동작은 확인하지 못합니다.
- 업데이트가 많으면 몇 분 걸릴 수 있습니다.
- 내려받은 RPM은 대상 서버의 `/var/cache`에 보관합니다.
- 설치 시 RPM을 재사용하고, 설치에 성공하면 삭제합니다.
- 설치하지 않을 경우 대상 서버에서 `dnf clean packages`로 직접 삭제합니다.
- CentOS 7에서는 `yum clean packages`를 사용합니다.

## 리포트

- 작업 완료 시 서버별 결과를 HTML 파일 하나로 만듭니다.
- **저장 위치:** `report/`
- 브라우저에서 열거나 인쇄·PDF 저장할 수 있습니다.

포함 내용:

- 작업 결과
- 서버별 상태와 실패 원인
- 재부팅이 필요한 서버
- 변경된 패키지의 이전/이후 버전

| 만드는 시점 | 파일 이름 |
|---|---|
| 일괄 배포의 점검이 끝나 승인을 기다릴 때 | `<시각>-<배포 이름>-점검-<ID>.html` |
| 일괄 배포가 완료되거나 종료되었을 때 | `<시각>-<배포 이름>-결과-<ID>.html` |
| 서버 한 대의 설치, 재부팅, 정밀 점검이 끝났을 때 | `<시각>-<서버> <작업>-결과(또는 점검)-<ID>.html` |

- 배포를 도중에 종료해도 이미 시작한 설치 결과를 기다린 뒤 리포트를 만듭니다.
- 연락이 끊긴 서버는 "결과 확인 안 됨"으로 표시합니다.
- 뒤늦게 결과가 오면 같은 파일을 갱신합니다.
- 디스크 부족 등으로 파일 생성에 실패하면 성공할 때까지 재시도합니다.
- 파일 이름은 TUI의 배포·작업 화면에서도 확인합니다.
- 리포트는 자동 삭제하지 않습니다. 백업에도 포함하지 않습니다.

## 재부팅

재부팅은 기본으로 **비활성화**되어 있습니다. 사용하려면 `config/config.yaml`을 바꾸고 Patch Server를 재시작합니다.

```yaml
reboot:
  enabled: true
```

`false`이거나 항목이 없을 때:

- TUI, 관리자 API, 일괄 배포 어디에서도 재부팅할 수 없습니다. TUI에는 메뉴가 보이지만 실행되지 않습니다.
- 대기 중인 재부팅은 Server를 시작할 때 취소합니다.
- 진행 중인 일괄 배포는 재부팅 없이 설치만 계속합니다. 나중에 `true`로 바꿔도 그 배포에서는 재부팅하지 않습니다.
- Agent가 이미 받은 재부팅은 취소할 수 없습니다.
- 대상 서버에 직접 접속해 재부팅하는 것은 막지 않습니다.

사용 방법:

- TUI에서 서버를 선택하고 `e`를 누릅니다.
- Agent 0.4.0 이상이 필요합니다.
- 부팅 후 최소 1분이 지나면 Agent가 상태를 확인하고 결과를 남깁니다.

실패로 기록하는 경우:

| 실패 코드 | 뜻 |
|---|---|
| `SERVICES_FAILED` | 재부팅 전에는 없던 실패한 서비스가 있습니다 |
| `KERNEL_MISMATCH` | 기본값으로 지정된 커널이 아닌 다른 커널로 부팅했습니다 |
| `PKG_MANAGER_BUSY` | 다른 RPM 작업이 진행 중이라 재부팅하지 않았습니다 |
| `REBOOT_NOT_STARTED` | 재부팅을 요청했지만 10분이 지나도 재부팅되지 않았습니다 |

- 부팅하지 못해 연락이 끊기면 기본 15분 뒤 **알 수 없음**으로 표시합니다.
- 서버 복구 후 Agent가 다시 접속하면 결과를 확정합니다.

## 설치 중 전원이 끊겼을 때

- 서버가 다시 부팅되면 작업은 `INTERRUPTED` 실패로 기록됩니다.
- RPM DB와 설치 중이던 파일이 손상되었을 수 있습니다.
- 복구 전에는 해당 서버에 패치할 수 없습니다(`RECOVERY_NEEDED`).

1. 대상 서버에서 복구 스크립트를 실행합니다.

   ```bash
   sudo bash /usr/lib/ospatch-agent/bin/agent-recover.sh
   ```

   - RPM DB를 설치 직전 상태로 복구합니다.
   - 서버는 재부팅하지 않습니다.

2. TUI에서 같은 조건으로 미리 보기와 설치를 다시 실행합니다.

   - 설치 중이던 패키지가 모두 다시 설치되어 상태가 맞춰집니다.

부팅 후 네트워크가 연결되지 않는 경우:

- 콘솔로 로그인해 위 복구 스크립트를 실행합니다.
- 비어 있는 라이브러리 목록 때문에 서비스가 시작되지 못한 경우, 스크립트가 목록을 복구합니다.
- **CentOS 7:** `systemctl restart network`로 네트워크를 다시 시작합니다.
- **그 외 OS:** `systemctl restart NetworkManager`를 실행합니다.

복구 시 참고 사항:

- Agent는 설치 직전 RPM DB를 작업 폴더에 백업합니다.
- 작업 결과까지 기록하면 해당 백업을 삭제합니다.
- 백업 공간이 부족하면 설치하지 않습니다.
- 손상된 DB는 `<RPM DB 경로>.broken-<시각>`으로 옮깁니다. 확인 후 직접 삭제합니다.
- 전원이 끊긴 시점에 따라 부팅하지 못할 수 있습니다.
- 중요한 서버는 패치 전에 VM 스냅샷이나 백업을 만듭니다.

## 일괄 배포

TUI 서버 목록에서 시작합니다.

- `space`: 서버 선택
- `m`: 화면에 보이는 서버 모두 선택
- `b`: 일괄 배포 시작

배포 절차:

1. 배포 조건을 입력하면 서버별 변경 목록을 계산합니다.
2. **승인 대기** 상태에서 패키지 목록을 확인합니다.
3. `u`로 승인하면 카나리에 먼저 설치하고 멈춥니다.
4. 서비스를 확인한 뒤 `y`로 재개하면 나머지 서버에 설치합니다.

배포 조건:

- 배포 이름과 패치 조건
- 카나리 서버
- 재부팅 여부
- 동시 설치 수
- 허용할 실패 수

조회:

- `v`: 전체 패키지 목록
- `enter`: 서버별 패키지 목록
- `g`: 진행 중인 배포와 지난 배포
- TUI나 Patch Server를 재시작해도 배포는 이어서 진행됩니다.

자동 중단:

- 카나리는 1대만 실패해도 멈춥니다.
- 이후에는 허용한 실패 수를 넘으면 멈춥니다.
- 기본 15분 동안 연락이 끊긴 서버도 실패로 셉니다.
- 재개하면 그때까지의 실패는 확인한 것으로 처리합니다.

재부팅:

- **선택:** 하지 않음(기본값), 필요한 서버만, 설치한 서버 모두
- `reboot.enabled`가 `false`면 "하지 않음"만 사용할 수 있습니다. [재부팅](#재부팅)을 참고합니다.
- 설치에 성공한 서버만 재부팅합니다.
- 재부팅 후 상태 확인까지 끝나야 다음 서버로 넘어갑니다.
- 재부팅 실패도 자동 중단 기준에 포함합니다.

운영 시 참고 사항:

- 중단·종료 시 아직 전달하지 않은 작업은 회수합니다.
- 이미 설치를 시작한 서버는 끝까지 진행합니다.
- 꺼진 서버는 변경 목록 계산을 막습니다. `x`로 제외하거나 기한(기본 60분)을 기다립니다.
- OS가 섞여 있으면 OS별 스냅샷을 함께 선택합니다.
- 서버마다 맞는 스냅샷만 사용합니다. 맞는 스냅샷이 없는 서버는 제외합니다.
- 실패한 서버는 자동 재시도하지 않습니다. 원인 해결 후 새 배포를 만듭니다.
- 클러스터 서버는 따로 묶고 동시 설치 수를 1로 설정합니다. 노드 간 동시 설치를 피하기 위해서입니다.

## 테스트

```bash
PYTHONPATH=src python3 -m pytest src/tests
```

- HTTP API 테스트에는 `package/requirements.txt`의 패키지가 필요합니다.
- 필요한 패키지가 없으면 해당 테스트는 건너뜁니다.

## 백업과 복구

```bash
bin/server-backup.sh                          # var/backup/ospatch-<시각>.tar.gz, 실행 중에도 가능
bin/server-backup.sh --dir /backup --keep 30  # 다른 위치에 저장하고 최근 30개만 유지

bin/server-stop.sh
bin/server-restore.sh var/backup/ospatch-<시각>.tar.gz
bin/server-start.sh
```

백업 범위:

- DB와 `config.yaml`을 포함합니다.
- 용량이 큰 `repo/`는 제외합니다. RPM은 별도로 보관합니다.
- 복구 시 RPM이 없는 스냅샷을 알려 줍니다.

설정 복구:

- 복구 명령에 `--with-config`를 붙이면 `config.yaml`도 복구합니다.
- 기존 설정 파일은 `var/backup/replaced-<시각>/`에 보관합니다.

복구 후 처리:

- 패치가 자동으로 시작되지 않도록 대기 작업을 취소합니다.
- 실행 중이던 일괄 배포는 일시 중단합니다.
- 이미 시작한 설치는 대상 서버에서 완료되는 대로 결과를 반영합니다.
- 백업 이후 변경 사항은 사라집니다.
- 백업 이후 폐기한 서버는 다시 폐기 처리합니다.
