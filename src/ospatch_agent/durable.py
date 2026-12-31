# -*- coding: utf-8 -*-
"""설치한 파일을 디스크에 확실히 기록한다. EL7에서는 Python 2로 실행되므로 2와 3에서 모두 동작해야 한다.

rpm은 설치한 파일을 fsync하지 않지만 RPM DB는 fsync한다. 이 틈에 전원이 끊기면 설치된 것으로
기록된 패키지의 파일이 0바이트로 남고 다시 설치되지도 않는다.
"""
import ctypes
import os
import time

_libc = ctypes.CDLL(None, use_errno=True)
INTERVAL = 0.1
DIRECTORIES = ("/", "/usr", "/etc", "/var", "/opt", "/boot", "/boot/efi")


class Flusher(object):
    """설치 진행 상황을 받을 때마다 호출한다.

    패키지를 시작할 때와 푸는 도중에도 기록해, 한 번에 기다릴 양과 전원 차단에 취약한 시간을 줄인다.
    """

    def __init__(self):
        self._next = 0

    def progress(self, done, total):
        # 끝났을 때는 RPM DB에 기록되기 직전이므로 간격과 관계없이 기록한다.
        started = time.time()
        if (total and done == total) or started >= self._next:
            flush()
            finished = time.time()
            # 디스크가 바쁜 서버에서는 간격을 늘려, 도중 기록에 쓰는 시간을 전체의 약 20%로 묶는다.
            self._next = finished + max(INTERVAL, (finished - started) * 4)


def flush():
    """패키지가 설치되는 파일 시스템만 기록한다. 데이터 디스크까지 기다리게 하지 않는다."""
    done = set()
    for path in DIRECTORIES:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            device = os.fstat(fd).st_dev
            if device not in done:
                done.add(device)
                _libc.syncfs(fd)
        finally:
            os.close(fd)
