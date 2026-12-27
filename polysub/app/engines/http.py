"""本機 HTTP 呼叫：只連 127.0.0.1，明確不走系統代理（06 #10）。"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class EngineError(RuntimeError):
    pass


def post_json(url: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    return _send(req, timeout)


def get_json(url: str, timeout: float = 3.0) -> dict:
    return _send(urllib.request.Request(url, method="GET"), timeout)


def _send(req, timeout: float) -> dict:
    try:
        with _opener.open(req, timeout=timeout) as r:
            body = r.read()
    except (socket.timeout, TimeoutError) as e:
        raise TimeoutError(f"{req.full_url} 逾時（{timeout:.0f} 秒）") from e
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        raise EngineError(f"{req.full_url} HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise TimeoutError(f"{req.full_url} 逾時") from e
        raise EngineError(f"{req.full_url} 無法連線：{e.reason}") from e
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as e:
        raise EngineError(f"{req.full_url} 回傳的不是 JSON") from e
