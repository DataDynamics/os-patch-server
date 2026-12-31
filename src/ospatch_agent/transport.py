import json
import urllib.error
import urllib.request


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__("HTTP {}: {}".format(status, message))
        self.status = status


class Client:
    def __init__(self, server, token=None):
        self.server = server.rstrip("/")
        self.token = token
        # 내부 서버에 직접 접속한다. 환경 변수의 프록시 설정은 사용하지 않는다.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body, timeout=30):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(
            self.server + path, data=json.dumps(body).encode("utf-8"),
            headers=headers, method=method,
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, _error_message(exc))
        return json.loads(data.decode("utf-8")) if data else None


def _error_message(exc):
    try:
        return json.loads(exc.read().decode("utf-8"))["detail"]
    except (OSError, ValueError, KeyError, TypeError):
        return exc.reason
