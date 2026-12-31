# OS Patch Server

폐쇄망의 CentOS 7, Rocky 8/9/10 서버에 보안 패치를 일괄 적용하는 서버와 Agent.
설계는 [design/architecture.md](design/architecture.md)를 참고한다.

현재 구현 범위는 **M1(Agent 등록, 승인, 인벤토리)**이다. 패치 설치 기능은 아직 없다.

## 디렉터리

| 경로 | 내용 |
|---|---|
| `bin/` | 설치, 실행, 상태 확인 스크립트 |
| `config/config.yaml` | Server와 TUI 설정 |
| `src/` | 소스 코드, RPM spec, 테스트 |
| `package/` | 폐쇄망 설치용 wheel, RPM |
| `design/` | 설계 문서 |
| `db/` | SQLite DB 파일. Git 제외 |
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
| `server-backup.sh` | DB 백업. 실행 중에도 가능하며 `var/backup/`에 저장 |
| `server-install.sh` | 폐쇄망 설치 |
| `download-packages.sh`, `build-agent.sh` | 외부 PC에서 wheel 다운로드, Agent RPM 빌드 |

## Agent 설치

```bash
sudo dnf install --nogpgcheck ./ospatch-agent-0.1.0-1.el9.noarch.rpm   # CentOS 7은 yum, el7
sudo ospatch-agent enroll --server http://<Patch Server>:11111
sudo /usr/lib/ospatch-agent/bin/agent-start.sh
```

Agent 스크립트는 RPM과 함께 대상 서버의 `/usr/lib/ospatch-agent/bin/`에 설치된다.

| 스크립트 | 기능 |
|---|---|
| `agent-start.sh` | 시작. 재부팅 후 자동 시작도 함께 설정 |
| `agent-stop.sh` | 중지. 재부팅하면 다시 시작되며, 계속 꺼 두려면 `--disable` 사용 |
| `agent-restart.sh` | 재시작 |
| `agent-status.sh` | 버전, 등록 여부, 실행 상태. 종료 코드 0 실행 중, 3 중지 또는 미설치 |

Agent 로그는 대상 서버에서 `journalctl -u ospatch-agent`로 확인한다.

TUI에서 서버를 선택하고 `a`로 승인하면 인벤토리가 수집된다.

## 테스트

```bash
PYTHONPATH=src python3 -m pytest src/tests
```

HTTP API 테스트는 `package/requirements.txt`의 패키지가 있어야 실행되며, 없으면 건너뛴다.

## 복구

```bash
bin/server-stop.sh
rm -f db/ospatch.db-wal db/ospatch.db-shm
cp var/backup/ospatch-<시각>.db db/ospatch.db
bin/server-start.sh
```
