# 폐쇄망 설치 파일

| 디렉터리 | 내용 | 준비 방법 |
|---|---|---|
| `wheels/` | Server와 TUI용 Python wheel (x86_64, Python 3.12) | `bin/download-packages.sh` |
| `agent/` | Agent 설치 파일(`tar.gz`). CentOS 7, Rocky 8/9/10 공용 | `bin/build-agent.sh` |
| `rpms/` | OS 패키지 RPM | 아래 참고 |

`requirements.in`은 직접 쓰는 의존성, `requirements.txt`는 버전을 고정한 전체 목록이다.
파일은 용량이 커서 Git에 넣지 않는다. 준비한 뒤 프로젝트 디렉터리 전체를 매체로 반입한다.

## wheel 준비

인터넷 또는 사내 PyPI 미러에 접속되는 PC에서 실행한다. pip에 설정된 저장소를 그대로 사용한다.

```bash
bin/download-packages.sh
```

폐쇄망에서 손상 여부를 확인하려면 `cd package/wheels && sha256sum -c SHA256SUMS`를 실행한다.

## OS 패키지 준비

대상과 **같은 OS 버전**의 외부 서버에서 받아 `rpms/` 아래에 OS별로 둔다.
이미 설치된 의존성도 포함하도록 `--alldeps`를 사용한다.

```bash
# Patch Server (EL9)의 Python 3.12: 제공 여부는 사용하는 마이너 버전에서 확인한다
dnf download --resolve --alldeps --destdir rpms/server python3.12
# CentOS 7 대상 서버: Agent에 python3가 필요하다
repotrack -a x86_64 -p rpms/centos7 python3
```

폐쇄망에서는 `sudo dnf install --nogpgcheck ./*.rpm`(CentOS 7은 `yum`)으로 설치한다.
