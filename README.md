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
| `var/` | 실행 중 생성되는 파일(가상환경, 로그, PID, 비밀번호). Git 제외 |

## Server 설치

`package/README.md`에 따라 파일을 준비하고, Python 3.12와 PostgreSQL을 설치한 뒤 진행한다.

```bash
bin/install.sh
# install.sh가 만든 비밀번호로 DB 계정을 만든다
PW="$(cat var/secrets/db.password)"
sudo -u postgres psql <<SQL
CREATE USER ospatch PASSWORD '$PW';
CREATE DATABASE ospatch OWNER ospatch;
SQL
bin/start.sh
bin/tui.sh
```

PostgreSQL의 `pg_hba.conf`에서 `127.0.0.1` 비밀번호 접속(`scram-sha-256`)을 허용해야 한다.

| 스크립트 | 기능 |
|---|---|
| `start.sh`, `stop.sh`, `restart.sh` | 시작(DB 스키마 갱신 포함), 중지, 재시작 |
| `status.sh` | 상태 확인. 종료 코드 0 정상, 1 응답 이상, 3 중지 |
| `tui.sh` | 관리 화면 |
| `install.sh` | 폐쇄망 설치 |
| `download-packages.sh`, `build-agent.sh` | 외부 PC에서 wheel 다운로드, Agent RPM 빌드 |

## Agent 설치

```bash
sudo dnf install --nogpgcheck ./ospatch-agent-0.1.0-1.el9.noarch.rpm   # CentOS 7은 yum, el7
sudo ospatch-agent enroll --server http://<Patch Server>:8080
sudo systemctl enable --now ospatch-agent
```

TUI에서 서버를 선택하고 `a`로 승인하면 인벤토리가 수집된다.

## 테스트

```bash
PYTHONPATH=src python3 -m pytest src/tests
```

서버 테스트에는 의존성과 전용 PostgreSQL DB가 필요하며, URL을 `OSPATCH_TEST_DATABASE_URL`에 지정한다.
