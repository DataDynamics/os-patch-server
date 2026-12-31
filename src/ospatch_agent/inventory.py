import configparser
import glob
import os
import re
import socket
import subprocess

from . import __version__

RPM_FORMAT = r"%{NAME}\t%|EPOCH?{%{EPOCH}}:{0}|\t%{VERSION}\t%{RELEASE}\t%{ARCH}\n"


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read().strip()


def _run(args, timeout):
    env = dict(os.environ, LC_ALL="C")
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=timeout, env=env,
    )


def machine_id():
    value = _read("/etc/machine-id")
    if not re.match(r"^[0-9a-f]{32}$", value):
        raise RuntimeError("/etc/machine-id가 비어 있거나 올바르지 않습니다")
    return value


def parse_os_release(text):
    values = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("\"'")
    return values


def os_info():
    release = parse_os_release(_read("/etc/os-release"))
    os_id = release.get("ID", "unknown")
    version = release.get("VERSION_ID", "unknown")
    if os_id == "centos" and os.path.exists("/etc/centos-release"):
        # CentOS 7의 os-release에는 마이너 버전이 없다.
        match = re.search(r"\d+(\.\d+)+", _read("/etc/centos-release"))
        if match:
            version = match.group(0)
    return {"os_id": os_id, "os_version": version, "arch": os.uname().machine}


def identity():
    return dict(os_info(), hostname=socket.gethostname(), agent_version=__version__)


def parse_packages(text):
    packages = []
    for line in text.splitlines():
        name, epoch, version, release, arch = line.split("\t")
        if name == "gpg-pubkey":
            continue
        packages.append({
            "name": name, "epoch": int(epoch), "version": version,
            "release": release, "arch": arch,
        })
    return packages


def packages():
    result = _run(["rpm", "-qa", "--qf", RPM_FORMAT], 300)
    # RPM DB가 손상되면 rpm이 일부만 출력하고도 성공으로 끝나므로 오류 출력까지 본다.
    errors = [line for line in result.stderr.splitlines() if line.startswith("error:")]
    if result.returncode != 0 or errors:
        raise RuntimeError("rpm -qa 실패: " + ("\n".join(errors) or result.stderr.strip())[:300])
    return parse_packages(result.stdout)


def mask_credentials(url):
    return re.sub(r"(://)[^/@\s]+@", r"\1***@", url)


def repos(directory="/etc/yum.repos.d"):
    found = []
    for path in sorted(glob.glob(os.path.join(directory, "*.repo"))):
        parser = configparser.RawConfigParser(strict=False)
        try:
            parser.read(path, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError, OSError):
            # 잘못된 repo 파일 하나 때문에 전체 수집을 실패시키지 않는다.
            continue
        for section in parser.sections():
            if section == "main":
                continue
            options = dict(parser.items(section))
            url = (options.get("baseurl") or options.get("mirrorlist")
                   or options.get("metalink") or "")
            enabled = options.get("enabled", "1").strip().lower()
            found.append({
                "id": section, "name": options.get("name", "")[:500],
                "enabled": enabled in ("1", "yes", "true", "on"),
                "url": mask_credentials(url)[:4000],
            })
    return found


def reboot_required():
    """(필요 여부, 판단 근거). 판단할 수 없으면 필요 여부는 None이다."""
    try:
        result = _run(["needs-restarting", "-r"], 120)
        output = result.stdout.lower()
        # 명령 오류도 종료 코드 1이므로 안내 문구까지 확인한다.
        if result.returncode == 0:
            # 설치 시각과 부팅 시각만 비교하므로, 재부팅했지만 옛 커널로 부팅한 경우를 놓친다.
            kernel = default_kernel()
            if kernel and kernel != os.uname().release:
                return True, "기본 커널({})로 부팅하지 않음".format(kernel)
            return False, "needs-restarting"
        if result.returncode == 1 and "reboot is required" in output:
            return True, "needs-restarting"
    except (OSError, subprocess.TimeoutExpired):
        pass
    newest = newest_kernel()
    if newest:
        return newest != os.uname().release, "커널 비교(최근 설치: {})".format(newest)
    return None, "판단 불가: needs-restarting과 커널 패키지가 없음"


def boot_id():
    return _read("/proc/sys/kernel/random/boot_id")


def newest_kernel():
    for name in ("kernel-core", "kernel"):
        result = _run(
            ["rpm", "-q", name, "--qf", "%{INSTALLTIME} %{VERSION}-%{RELEASE}.%{ARCH}\n"], 60)
        if result.returncode == 0:
            rows = [line.split(" ", 1) for line in result.stdout.splitlines()]
            return max(rows, key=lambda row: int(row[0]))[1]
    return None


def default_kernel():
    """다음 부팅에 사용할 커널. 알 수 없으면 None이다."""
    try:
        result = _run(["grubby", "--default-kernel"], 60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    name = os.path.basename(result.stdout.strip())
    return name[len("vmlinuz-"):] if result.returncode == 0 and name.startswith("vmlinuz-") else None


def collect():
    required, reason = reboot_required()
    return dict(
        identity(),
        kernel=os.uname().release,
        boot_id=boot_id(),
        reboot_required=required, reboot_reason=reason,
        repos=repos(), packages=packages(),
    )
