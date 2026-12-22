"""The model seam.

A worker's only creative act is writing one test file, so that is the whole
interface: give the backend a worktree, a function and its source, get back
Python. Everything the harness does to make that safe (isolation, retries,
gates) sits outside this file, which is why the harness can be tested with no
model at all.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

FENCE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL)


@dataclass
class TestRequest:
    __test__ = False  # not a pytest test class, despite the name
    worktree: Path
    module: str
    function: str
    source: str
    attempt: int = 0
    prior_error: str | None = None
    context: str = ""


class ModelBackend(Protocol):
    name: str

    def write_tests(self, request: TestRequest) -> str: ...


def strip_fences(text: str) -> str:
    match = FENCE.search(text)
    return (match.group(1) if match else text).strip() + "\n"


class ScriptedBackend:
    """A model-shaped fixture, not a model.

    It exists so the harness runs deterministically and offline. Behaviour is a
    plan of per-attempt behaviours keyed by function name::

        plan = {"clamp": ["weak"], "slugify": ["hallucinated", "strong"]}

    Behaviours: ``strong`` (real assertions from cases.json), ``weak`` (passes,
    asserts nothing), ``hallucinated`` (imports a function that does not exist),
    ``artifact_dependent`` (passes only because the worker left a file behind),
    ``broken`` (fails once on purpose). An unlisted function gets ``strong`` when
    cases exist for it and ``weak`` when they do not, which is roughly what a
    model with no context would produce.
    """

    name = "scripted"

    def __init__(self, cases: dict | None = None, plan: dict | None = None):
        self.cases = cases or {}
        self.plan = plan or {}
        self.calls = 0

    @classmethod
    def from_path(cls, cases_path: Path | None, plan: dict | None = None):
        cases = {}
        if cases_path and Path(cases_path).exists():
            cases = json.loads(Path(cases_path).read_text())
        return cls(cases=cases, plan=plan)

    def _behaviour(self, request: TestRequest) -> str:
        plan = self.plan.get(request.function)
        if plan:
            return plan[min(request.attempt, len(plan) - 1)]
        return "strong" if self.cases.get(request.function) else "weak"

    def write_tests(self, request: TestRequest) -> str:
        self.calls = getattr(self, "calls", 0) + 1
        behaviour = self._behaviour(request)
        if behaviour == "artifact_dependent":
            seed = Path(request.worktree) / "data"
            seed.mkdir(exist_ok=True)
            (seed / "seed.txt").write_text("ok\n")
        handler = getattr(self, f"_{behaviour}")
        return handler(request)

    # -- behaviours --------------------------------------------------------
    def _strong(self, request: TestRequest) -> str:
        cases = self.cases.get(request.function) or []
        if not cases:
            return self._weak(request)
        fn = request.function
        needs_pytest = any(
            isinstance(case.get("expected"), float) or case.get("raises") for case in cases
        )
        lines = [f"from {request.module} import {fn}", ""]
        if needs_pytest:
            lines = ["import pytest", "", f"from {request.module} import {fn}", ""]
        for index, case in enumerate(cases):
            args = [repr(arg) for arg in case.get("args", [])]
            args += [f"{key}={value!r}" for key, value in case.get("kwargs", {}).items()]
            call = ", ".join(args)
            lines.append(f"def test_{fn}_{index}():")
            if case.get("raises"):
                lines += [
                    f"    with pytest.raises({case['raises']}):",
                    f"        {fn}({call})",
                ]
            else:
                expected = case["expected"]
                if isinstance(expected, float):
                    lines.append(f"    assert {fn}({call}) == pytest.approx({expected!r})")
                else:
                    lines.append(f"    assert {fn}({call}) == {expected!r}")
            lines.append("")
        return "\n".join(lines)

    def _weak(self, request: TestRequest) -> str:
        return (
            f"from {request.module} import {request.function}\n\n\n"
            f"def test_{request.function}_exists():\n"
            f"    assert callable({request.function})\n"
        )

    def _hallucinated(self, request: TestRequest) -> str:
        return (
            f"from {request.module} import {request.function}_v2\n\n\n"
            f"def test_{request.function}_v2():\n"
            f"    assert {request.function}_v2(1) == 1\n"
        )

    def _artifact_dependent(self, request: TestRequest) -> str:
        return (
            "from pathlib import Path\n\n\n"
            f"from {request.module} import {request.function}\n\n\n"
            f"def test_{request.function}_reads_seed():\n"
            '    assert Path("data/seed.txt").read_text().strip() == "ok"\n'
        )

    def _flaky(self, request: TestRequest) -> str:
        return (
            "from pathlib import Path\n\n\n"
            f"from {request.module} import {request.function}\n\n\n"
            f"def test_{request.function}_is_stable():\n"
            '    marker = Path(".swarmtest_flaky_marker")\n'
            "    assert not marker.exists()\n"
            '    marker.write_text("seen")\n'
            f"    assert callable({request.function})\n"
        )

    def _broken(self, request: TestRequest) -> str:
        return (
            f"from {request.module} import {request.function}\n\n\n"
            f"def test_{request.function}_broken():\n"
            f"    assert {request.function}() is not None\n"
        )


PROMPT = """Write one pytest file for the function below.

Rules:
- import only from {module}
- construct objects with the exact signatures shown; do not invent keyword arguments
- cover normal cases and at least one edge case
- assert concrete values, never `assert True`
- no network, no fixtures from other test files, no files the test writes itself
- output only the Python file

Module imports and class surface (this is the only API that exists):
```python
{context}
```

Function under test: {function}
Attempt: {attempt}
{prior}
```python
{source}
```
"""


class CliBackend:
    """Shell out to a coding CLI (``claude -p``, ``llm``, anything that reads a prompt on stdin).

    The command's stdout is treated as the file, with markdown fences stripped.
    """

    name = "cli"

    def __init__(self, command: str, timeout: float = 300.0):
        self.command = command
        self.timeout = timeout
        self.calls = 0

    def write_tests(self, request: TestRequest) -> str:
        prior = (
            f"Your previous attempt failed. Fix it and do not repeat the mistake:\n{request.prior_error}\n"
            if request.prior_error
            else ""
        )
        prompt = PROMPT.format(
            module=request.module,
            function=request.function,
            attempt=request.attempt,
            prior=prior,
            source=request.source,
            context=request.context or "# no module context available",
        )
        proc = subprocess.run(
            self.command,
            shell=True,
            input=prompt,
            capture_output=True,
            text=True,
            cwd=str(request.worktree),
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"model command failed ({proc.returncode}): {proc.stderr[-2000:]}")
        return strip_fences(proc.stdout)


class RateLimitExhausted(RuntimeError):
    """The provider kept saying 429 after every backoff we were willing to wait."""


class ApiBackend:
    """An OpenAI-compatible chat endpoint, with the rate limit treated as a fact of life.

    A 429 is not a failure: the ticket is not wrong, the day is just full. So this
    backs off, honours ``retry-after`` when the provider sends one, and retries the
    same request. Only when every backoff is spent does it raise, and the swarm puts
    the ticket back untouched rather than spending one of its attempts.
    """

    name = "api"

    def __init__(
        self,
        model: str,
        base_url: str = "https://api.groq.com/openai/v1",
        api_key_env: str = "GROQ_API_KEY",
        max_waits: int = 6,
        timeout: float = 120.0,
        max_seconds_wait: float = 90.0,
        temperature: float = 0.2,
        min_interval: float = 0.0,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.max_waits = max_waits
        self.timeout = timeout
        self.max_seconds_wait = max_seconds_wait
        self.temperature = temperature
        self.calls = 0
        self.min_interval = min_interval
        self._last_call = 0.0
        self._interval_lock = threading.Lock()
        self.requests = 0
        self.limited = 0
        self.waited = 0.0
        self.longest_wait = 0.0
        self.retry_after_seen = []

    def stats(self) -> dict:
        return {
            "backend": self.name,
            "model": self.model,
            "requests": self.requests,
            "rate_limited": self.limited,
            "waited_seconds": round(self.waited, 1),
            "longest_wait_seconds": round(self.longest_wait, 1),
            "retry_after_seconds": self.retry_after_seen[:20],
        }

    def write_tests(self, request: TestRequest) -> str:
        self.calls = getattr(self, "calls", 0) + 1
        import json
        import os
        import time
        import urllib.error
        import urllib.request

        prior = (
            f"Your previous attempt failed. Fix it and do not repeat the mistake:\n{request.prior_error}\n"
            if request.prior_error
            else ""
        )
        prompt = PROMPT.format(
            module=request.module, function=request.function,
            attempt=request.attempt, prior=prior, source=request.source,
            context=request.context or "# no module context available",
        )
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            raise RuntimeError(f"{self.api_key_env} is not set in this environment")
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.temperature,
        }).encode()
        url = f"{self.base_url}/chat/completions"

        waits = 0
        while True:
            if self.min_interval:
                with self._interval_lock:
                    gap = self.min_interval - (time.time() - self._last_call)
                    if gap > 0:
                        time.sleep(gap)
                    self._last_call = time.time()
            self.requests += 1
            req = urllib.request.Request(
                url, data=body,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    # Cloudflare in front of the provider refuses urllib's default UA with a 403
                    "User-Agent": "swarmtest/0.1",
                    "Accept": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode())
                text = payload["choices"][0]["message"]["content"]
                return strip_fences(text)
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500:
                    raise RuntimeError(f"provider said {exc.code}: {exc.read()[:500]!r}") from exc
                self.limited += 1
                waits += 1
                retry_after = exc.headers.get("retry-after") if exc.headers else None
                try:
                    delay = float(retry_after) if retry_after is not None else 2.0 ** waits
                except (TypeError, ValueError):
                    delay = 2.0 ** waits
                self.retry_after_seen.append(round(delay, 1))
                if waits > self.max_waits or delay > self.max_seconds_wait:
                    raise RateLimitExhausted(
                        f"rate limited {waits} times, last wait {delay:.0f}s "
                        f"(requests so far: {self.requests})"
                    ) from exc
                self.waited += delay
                self.longest_wait = max(self.longest_wait, delay)
                time.sleep(delay)
