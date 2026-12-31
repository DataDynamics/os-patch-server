# OS Patch Server

폐쇄망의 CentOS 7, Rocky 8/9/10 서버에 보안 패치를 일괄 적용하는 서버와 Agent.
설계는 [design/architecture.md](design/architecture.md)를 참고한다.

현재 구현 범위는 **M1(Agent 등록, 승인, 인벤토리)**, **M2(한 서버의 패치 미리 보기, 설치, 이력)**, **M3(미러, ISO, RPM 파일 반입과 배포)**, **M4(일괄 배포, 재부팅)**이다.

## 아키텍처

![OS Patch Server 아키텍처: 외부 RPM을 폐쇄망으로 반입하고, TUI와 HTTP API로 작업을 관리하며, 대상 서버의 Agent와 Runner가 yum/dnf로 패치를 설치하는 구조](design/images/architecture.png)

외부에서 준비한 미러·ISO·RPM을 반입해 변경 불가능한 스냅샷으로 보관한다. 관리자는 SSH로 Patch Server에 접속해 TUI에서 점검과 배포를 승인한다.
대상 서버의 Agent가 HTTP long-poll로 작업을 받고 결과를 보고하며, yum/dnf가 Patch Server의 RPM을 내려받는다. 대상 서버에 인바운드 포트를 열 필요가 없다.
등록 정보와 작업 이력은 SQLite에, 점검·작업 결과 리포트는 `report/`에 저장한다.

## 디렉터리

| 경로 | 내용 |
|---|---|
| `bin/` | 설치, 실행, 상태 확인 스크립트 |
| `config/config.yaml` | Server와 TUI 설정 |
| `src/` | 소스 코드, systemd unit, 테스트 |
| `package/` | 폐쇄망 설치용 wheel, Agent 설치 파일, OS 패키지 |
| `design/` | 설계 문서 |
| `db/` | SQLite DB 파일. Git 제외 |
| `repo/` | 반입한 RPM(`config.yaml`의 `repo.path`). Git 제외 |
| `report/` | 작업이 끝날 때마다 만드는 리포트. Git 제외 |
| `log/` | `server.log`(서버 로그, 크기별 자동 교체), `console.log`(시작 오류). Git 제외 |
| `var/` | 실행 중 생성되는 파일(백업, PID, 가상환경). Git 제외 |

## Server 설치

`package/README.md`에 따라 파일을 준비하고, Python 3.12를 설치한 뒤 진행한다. DB는 SQLite를 사용하므로 별도로 설치하지 않는다.

```bash
bin/server-install.sh
bin/server-start.sh
bin/tui.sh
```

TUI에는 로그인이 없다. 관리자 기능은 Patch Server 자신에서 온 접속만 허용하므로, SSH로 접속해 실행한다. 다른 주소를 허용하려면 `config.yaml`의 `admin.allowed_cidrs`에 추가한다.

| 스크립트 | 기능 |
|---|---|
| `server-start.sh`, `server-stop.sh`, `server-restart.sh` | 시작(DB 스키마 갱신 포함), 중지, 재시작 |
| `server-status.sh` | 상태 확인. 종료 코드 0 정상, 1 응답 이상, 3 중지 |
| `tui.sh` | 관리 화면 |
| `server-repo.sh` | RPM 반입, 스냅샷 목록과 삭제 |
| `server-audit.sh` | 감사 로그를 CSV로 출력. 예: `bin/server-audit.sh --since 2027-01-01 --until 2027-01-31 > audit.csv` |
| `server-backup.sh`, `server-restore.sh` | DB와 설정의 백업, 복구 |
| `server-install.sh` | 폐쇄망 설치 |
| `download-packages.sh`, `build-agent.sh` | 외부 PC에서 wheel 다운로드, Agent 설치 파일(`tar.gz`) 생성 |

## Agent 설치

```bash
tar xzf ospatch-agent-0.5.0.tar.gz
sudo bash ospatch-agent-0.5.0/bin/agent-install.sh --server http://<Patch Server>:11111
```

`bin/build-agent.sh`로 만든 `package/agent/ospatch-agent-<버전>.tar.gz`를 대상 서버로 옮겨 실행한다. RPM을 쓰지 않으며 CentOS 7과 Rocky 8/9/10에 같은 파일을 쓴다. 설치, 등록, 시작과 재부팅 후 자동 시작 설정까지 한 번에 한다.

- **CentOS 7:** OS 패키지 `python3`가 먼저 설치되어 있어야 한다(`package/README.md` 참고). Rocky는 OS에 포함된 Python을 쓴다.
- **업데이트:** 새 파일을 풀고 `--server` 없이 같은 스크립트를 실행한다. 등록 정보는 유지된다. 패치 작업이 진행 중이면 업데이트하지 않는다.
- **RPM으로 설치한 0.3.0 이하:** 같은 방법으로 업데이트하면 이전 RPM을 제거하고 전환한다.

설치 후 스크립트는 대상 서버의 `/usr/lib/ospatch-agent/bin/`에 있다.

| 스크립트 | 기능 |
|---|---|
| `agent-start.sh` | 시작. 재부팅 후 자동 시작도 함께 설정 |
| `agent-stop.sh` | 중지. 재부팅하면 다시 시작되며, 계속 꺼 두려면 `--disable` 사용 |
| `agent-restart.sh` | 재시작 |
| `agent-recover.sh` | 설치 중 전원이 끊긴 서버의 RPM DB 복구 |
| `agent-uninstall.sh` | 제거. 등록 정보, 작업 기록, 로그까지 지우려면 `--purge` 사용 |
| `agent-status.sh` | 버전, 등록 여부, 실행 상태. 종료 코드 0 실행 중, 3 중지 또는 미설치 |

Agent는 대상 서버의 `/var/log/ospatch/`에 로그를 남긴다. root만 읽을 수 있고, 파일마다 10MB가 차면 교체해 이전 파일을 5개까지 보관한다.

| 파일 | 내용 |
|---|---|
| `agent.log` | 시작과 중지, Patch Server 접속 상태, 작업 접수와 보고. `journalctl -u ospatch-agent`로도 볼 수 있다 |
| `job.log` | 패치 작업의 조건, 진행 단계, 실제로 바뀐 패키지의 이전/이후 버전, 결과 |

yum/dnf의 상세 출력은 작업별로 `/var/lib/ospatch/jobs/<작업 ID>/output.log`에 있다.

TUI에서 서버를 선택하고 `a`로 승인하면 인벤토리가 수집된다.

## RPM 반입

반입한 RPM은 변경되지 않는 **스냅샷**이 된다. 같은 스냅샷을 쓰면 개발에서 확인한 버전이 운영에도 그대로 설치된다. Patch Server에 `rpm` 명령이 있어야 한다.

```bash
# 배포판 ISO (root 권한 필요)
sudo bin/server-repo.sh import Rocky-9.4-x86_64-dvd.iso --os rocky --version 9 --name rocky9-base
# 미러 디렉터리 (하위의 repodata를 모두 찾는다)
bin/server-repo.sh import /mnt/usb/rocky9 --os rocky --version 9 --name rocky9-20270105
# 사내 RPM. 서명이 없어도 된다
bin/server-repo.sh import ./rpms --os any --version any --name inhouse-1

bin/server-repo.sh list
bin/server-repo.sh delete rocky9-base
```

미러는 인터넷에 연결된 같은 버전의 OS에서 메타데이터까지 받는다.

```bash
dnf reposync --download-metadata --repoid baseos --repoid appstream -p /mnt/usb/rocky9    # Rocky 8 이상
reposync -l -m --download-metadata -r base -r updates -p /mnt/usb/centos7                 # CentOS 7
```

- 파일마다 SHA-256을 메타데이터와 비교하고, 손상되거나 빠진 파일이 있으면 반입하지 않는다.
- **증분 반입:** 새 메타데이터와 새로 추가된 RPM만 옮겨도 된다. 이전에 반입해 아직 삭제하지 않은 스냅샷의 RPM은 자동으로 재사용한다.
- `--newest-only`로 최신 버전만 받았다면 메타데이터에 있는 옛 버전이 없으므로 `--allow-missing`을 붙인다.
- 같은 RPM은 스냅샷 수와 관계없이 한 번만 저장한다. 스냅샷 이름은 삭제해도 다시 쓸 수 없다.
- 사내 RPM을 다시 빌드했으면 Release 값을 올린다. 버전이 같고 내용이 다르면 반입하지 않는다.
- 반입한 RPM은 11111 포트에 접속할 수 있는 모든 서버가 인증 없이 내려받을 수 있다.

## 패치 설치

TUI에서 서버를 선택하고 `p`를 누른다.

1. 대상(전체, 보안만, 지정 패키지 업데이트 또는 새로 설치), 사용할 스냅샷, 제외할 패키지를 정한다. 설치하지 않고 변경 목록만 계산한다.
2. 목록을 확인하고 `u`를 누르면 설치한다. 그사이 서버나 repo가 바뀌어 내용이 달라지면 설치하지 않는다.
3. 결과와 실제로 바뀐 패키지는 작업 이력(`j`)에 남고, 설치 로그는 `o`로 본다.

- 스냅샷을 선택하면 스냅샷만 사용한다. 서버에 설정된 repo를 함께 쓰려면 repo ID를 적는다. 둘 다 비우면 서버에서 활성화된 repo를 모두 사용한다.
- GPG 검증은 이 작업에서만 끄며 서버의 repo 설정은 바꾸지 않는다.
- 사용할 repo 중 접속되지 않는 것이 하나라도 있으면 실패한다. 폐쇄망에서는 스냅샷이나 내부 repo ID를 지정한다.
- 재부팅이 필요하면 표시만 한다. 재부팅은 아래의 재부팅 기능으로 따로 실행한다.
- CentOS 7은 보안 권고 정보가 없어 "보안 업데이트만"을 쓸 수 없다.
- 스냅샷과 새로 설치 기능은 Agent 0.3.0 이상, 그 외에는 0.2.0 이상이 필요하다. 대상 서버의 작업 기록은 `/var/lib/ospatch/jobs/`에 있다.

### 정밀 점검

미리 보기는 변경 목록만 계산한다. 조건 입력 화면에서 **정밀 점검**을 선택하면 RPM을 내려받아 설치 시험까지 하고, 설치는 하지 않는다. 일괄 배포에서도 쓸 수 있으며 점검에 실패한 서버에는 설치하지 않는다. Agent 0.5.0 이상이 필요하다.

- 확인하는 것: RPM 다운로드와 손상 여부, 다른 패키지와의 파일 충돌, rpm 의존성, 디스크 공간(`/boot` 포함)
- 확인하지 못하는 것: 설치 스크립트의 오류, 설치 후 서비스 동작
- 업데이트가 많으면 몇 분 걸릴 수 있다. 내려받은 RPM은 대상 서버의 `/var/cache`에 남아 설치할 때 다시 쓰이고, 설치에 성공하면 지워진다. 설치하지 않기로 했다면 대상 서버에서 `dnf clean packages`(CentOS 7은 `yum clean packages`)로 지운다.

## 리포트

작업이 끝나면 대상 서버들의 결과를 모아 HTML 파일 하나로 `report/`에 만든다. 브라우저만 있으면 열 수 있고, 인쇄하거나 PDF로 저장할 수 있다. 작업 결과, 서버별 상태와 실패 원인, 재부팅이 필요한 서버, 변경된 패키지의 이전 버전과 새 버전이 들어간다.

| 만드는 시점 | 파일 이름 |
|---|---|
| 일괄 배포의 점검이 끝나 승인을 기다릴 때 | `<시각>-<배포 이름>-점검-<ID>.html` |
| 일괄 배포가 완료되거나 종료되었을 때 | `<시각>-<배포 이름>-결과-<ID>.html` |
| 서버 한 대의 설치, 재부팅, 정밀 점검이 끝났을 때 | `<시각>-<서버> <작업>-결과(또는 점검)-<ID>.html` |

- 배포를 도중에 종료하면 이미 설치를 시작한 서버의 결과까지 기다린 뒤에 만든다. 연락이 끊긴 서버는 "결과 확인 안 됨"으로 넣고, 나중에 결과가 오면 같은 파일을 갱신한다.
- 파일을 만들지 못하면(디스크 부족 등) 만들 때까지 다시 시도한다. 파일 이름은 TUI의 배포 화면과 작업 화면에도 나온다.
- 리포트는 자동으로 지우지 않으며 백업에도 들어가지 않는다.

## 재부팅

TUI에서 서버를 선택하고 `e`를 누른다. Agent 0.4.0 이상이 필요하다.

부팅이 끝나면(최소 1분) Agent가 상태를 확인해 결과를 남긴다. 다음은 실패로 기록한다.

| 실패 코드 | 뜻 |
|---|---|
| `SERVICES_FAILED` | 재부팅 전에는 없던 실패한 서비스가 있다 |
| `KERNEL_MISMATCH` | 기본값으로 지정된 커널이 아닌 다른 커널로 부팅했다 |
| `PKG_MANAGER_BUSY` | 다른 RPM 작업이 진행 중이라 재부팅하지 않았다 |
| `REBOOT_NOT_STARTED` | 재부팅을 요청했지만 10분이 지나도 재부팅되지 않았다 |

부팅하지 못해 연락이 끊긴 서버는 15분(기본값) 뒤 **알 수 없음**으로 표시된다. 서버를 복구해 Agent가 다시 접속하면 결과가 정해진다.

## 설치 중 전원이 끊겼을 때

서버가 다시 부팅되면 작업은 `INTERRUPTED` 실패로 기록된다. RPM DB와 설치하던 파일이 손상되었을 수 있어, 복구하기 전에는 그 서버에 다시 패치하지 않는다(`RECOVERY_NEEDED`).

1. 대상 서버에서 복구 스크립트를 실행한다. RPM DB를 설치 직전 상태로 되돌린다. 재부팅하지 않는다.
   ```bash
   sudo bash /usr/lib/ospatch-agent/bin/agent-recover.sh
   ```
2. TUI에서 같은 조건으로 미리 보기부터 다시 실행해 설치한다. 바뀌던 패키지가 모두 새로 설치되어 상태가 맞춰진다.

- 부팅은 됐지만 네트워크가 연결되지 않으면 콘솔로 로그인해 1번을 실행한 뒤 네트워크를 다시 시작한다(CentOS 7은 `systemctl restart network`, 그 외에는 `systemctl restart NetworkManager`). 라이브러리 목록이 비어 서비스가 시작되지 못한 경우이며 스크립트가 다시 만든다.
- Agent는 설치 직전의 RPM DB를 작업 폴더에 백업하고, 작업이 결과까지 기록되면 지운다. 백업할 공간이 없으면 설치하지 않는다.
- 복구 스크립트는 손상된 DB를 지우지 않고 `<RPM DB 경로>.broken-<시각>`으로 옮긴다. 확인한 뒤 지운다.
- 전원이 끊긴 시점에 따라 서버가 부팅하지 못할 수도 있다. 중요한 서버는 VM 스냅샷이나 백업을 먼저 만든다.

## 일괄 배포

TUI 서버 목록에서 `space`로 서버를 고르고(`m`은 화면에 보이는 서버 모두) `b`를 누른다.

1. 이름, 패치 조건, 카나리 서버, 재부팅 여부, 동시 설치 수, 허용할 실패 수를 정하면 서버마다 변경 목록을 계산한다.
2. 상태가 **승인 대기**가 되면 `v`로 전체 패키지 목록을, `enter`로 서버별 목록을 확인하고 `u`로 승인한다.
3. 카나리에 먼저 설치하고 멈춘다. 서비스를 확인한 뒤 `y`로 재개하면 나머지에 설치한다.

진행 중인 배포와 지난 배포는 `g`로 본다. TUI나 Patch Server를 껐다 켜도 이어서 진행된다.

- **자동 중단:** 카나리는 1대만 실패해도, 그 뒤에는 허용한 수를 넘게 실패하면 멈춘다. 연락이 끊긴 서버(기본 15분)도 실패로 센다. 재개하면 그때까지의 실패는 확인한 것으로 본다.
- **재부팅:** 하지 않음(기본값), 필요한 서버만, 설치한 서버 모두 중에서 고른다. 설치에 성공한 서버만 재부팅하며, 재부팅 후 확인까지 끝나야 다음 서버로 넘어간다. 재부팅에 실패한 서버도 자동 중단 기준에 포함한다.
- 중단하거나 종료하면 아직 전달하지 않은 작업은 회수한다. 이미 설치를 시작한 서버는 끝까지 진행한다.
- 꺼져 있는 서버는 변경 목록 계산을 막으므로 `x`로 제외하거나 기한(기본 60분)이 지나기를 기다린다.
- OS가 섞여 있으면 OS별 스냅샷을 함께 선택한다. 서버마다 맞는 스냅샷만 사용하고, 맞는 것이 없는 서버는 제외한다.
- 실패한 서버는 자동으로 재시도하지 않는다. 원인을 해결한 뒤 새 배포를 만든다.
- 클러스터를 구성하는 서버는 서로 다른 노드가 동시에 설치되지 않도록 따로 묶어 동시 설치 수를 1로 한다.

## 테스트

```bash
PYTHONPATH=src python3 -m pytest src/tests
```

HTTP API 테스트는 `package/requirements.txt`의 패키지가 있어야 실행되며, 없으면 건너뛴다.

## 백업과 복구

```bash
bin/server-backup.sh                          # var/backup/ospatch-<시각>.tar.gz, 실행 중에도 가능
bin/server-backup.sh --dir /backup --keep 30  # 다른 위치에 저장하고 최근 30개만 유지

bin/server-stop.sh
bin/server-restore.sh var/backup/ospatch-<시각>.tar.gz
bin/server-start.sh
```

- 백업에는 DB와 `config.yaml`이 들어간다. RPM을 저장한 `repo/`는 크기가 커서 들어가지 않으므로 따로 보관한다. 복구할 때 RPM이 없는 스냅샷을 알려 준다.
- `--with-config`를 붙이면 `config.yaml`도 백업한 내용으로 바꾼다. 이전 파일은 `var/backup/replaced-<시각>/`에 남는다.
- 복구 직후 패치가 저절로 시작되지 않도록, 대기 중이던 작업은 취소하고 실행 중이던 일괄 배포는 일시 중단한다. 이미 시작했던 설치는 대상 서버에서 끝나는 대로 결과가 반영된다.
- 백업 이후의 변경은 사라진다. 그사이 폐기한 서버가 있으면 다시 처리한다.
