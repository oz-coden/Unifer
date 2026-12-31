"""Lazy host operations. Only the interpreter thread starts and observes tasks."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlsplit
import json

from diagnostics import Fault, Unsupported


def fixture_host(path):
    responses = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(responses, dict) or any(not isinstance(v, str) for v in responses.values()):
        raise ValueError("responses must be a JSON object mapping URLs to strings")

    def lookup(url):
        if url not in responses:
            raise Fault("NetworkError")
        return responses[url]
    return lookup


def https_host(allowed):
    """Permit only exact URLs supplied by the host. No redirects or ambient credentials."""
    targets = {}
    for url in allowed:
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.fragment or not url.isascii() or any(ord(c) <= 32 for c in url)):
            raise ValueError("expected an absolute ASCII HTTPS URL without credentials or fragment")
        path = parts.path or "/"
        targets[url] = (parts.hostname, parts.port, path + ("?" + parts.query if parts.query else ""))

    def fetch(url):
        if url not in targets:
            raise Fault("PermissionDenied")
        host, port, path = targets[url]
        conn = HTTPSConnection(host, port, timeout=5)
        try:
            conn.request("GET", path, headers={"Accept": "text/plain"})
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise Fault("NetworkError")
                data = response.read(1048577)
                if len(data) > 1048576:
                    raise Fault("NetworkError")
                return data.decode("utf-8")
        finally:
            conn.close()
    return fetch


class Task:
    def __init__(self, url):
        self.url = url
        self.future = None
        self.observed = False


class TaskScope:
    def __init__(self, fetch):
        self.fetch = fetch
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="unifer")
        self.started = []

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        self.pool.shutdown(wait=True, cancel_futures=kind is not None)
        if kind is None:
            for task in self.started:
                if not task.observed and task.future.exception() is not None:
                    raise Unsupported("unobserved task failure: " + str(task.future.exception()))

    def read(self, url):
        try:
            text = self.fetch(url)
        except (OSError, HTTPException, UnicodeError) as exc:
            raise Fault("NetworkError") from exc
        if not isinstance(text, str):
            raise Unsupported("fetchText host must return a string")
        return text

    def start(self, task):
        if not isinstance(task, Task):
            raise Unsupported("expected a task")
        if self.fetch is None:
            raise Unsupported("Network host unavailable")
        if task.future is None:
            task.future = self.pool.submit(self.read, task.url)
            self.started.append(task)
        return task

    def wait(self, task):
        self.start(task)
        task.observed = True
        return task.future.result()
