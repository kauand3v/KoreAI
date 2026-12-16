"""Isolated code execution: run untrusted Python in a throwaway gVisor container.

Code written by a model is never run in the backend process or on its host.
:class:`DockerSandbox` runs it with ``docker run`` in a new container per
call, under the gVisor runtime (``runsc``) by default, with:

- no network (``--network none``) and no host files: a read-only root file
  system and a small in-memory ``/tmp``, all discarded when the call ends;
- an unprivileged user, every Linux capability dropped and
  ``no-new-privileges``;
- memory (no swap), CPU and process-count limits;
- a wall-clock time limit, after which the container is killed;
- capped code size and captured output;
- no implicit image pull (``--pull never``): the operator pulls the image.

The docker command line gets a minimal environment (``PATH``, ``HOME`` and the
``DOCKER_*`` connection variables), never the backend's secrets. The image
only needs ``python3``.

Settings (environment variables):

- ``SANDBOX_ENABLED`` (default ``true``): offer the ``sandbox.run_python``
  tool (still granted to no agent unless the tools file says so). ``false``
  removes it. There is no way to run code outside the sandbox.
- ``SANDBOX_RUNTIME`` (``runsc``), ``SANDBOX_IMAGE`` (``python:3.12-slim``),
  ``SANDBOX_TIMEOUT_SECONDS`` (10), ``SANDBOX_MEMORY_MB`` (256),
  ``SANDBOX_CPUS`` (1), ``SANDBOX_PIDS_LIMIT`` (64),
  ``SANDBOX_MAX_CODE_CHARS`` (20000), ``SANDBOX_MAX_OUTPUT_CHARS`` (8000),
  ``SANDBOX_MAX_CONCURRENT`` (2).

Time limits alone are not a security boundary: the isolation comes from
gVisor and the container settings above, and the host's Docker and gVisor
installation must be validated independently.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

#: Variables the docker command line may see; nothing else from the backend's environment.
_DOCKER_ENV = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
)
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
_RUNTIME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: Exit status of ``docker run`` when Docker itself failed (not the code).
_DOCKER_FAILED = 125
_READ_CHUNK = 65_536


class SandboxSettings(BaseModel):
    enabled: bool = True
    runtime: str = Field(default="runsc", pattern=_RUNTIME.pattern)
    image: str = Field(default="python:3.12-slim", pattern=_IMAGE.pattern)
    timeout_seconds: float = Field(default=10.0, gt=0, le=300)
    memory_mb: int = Field(default=256, ge=32, le=8192)
    cpus: float = Field(default=1.0, gt=0, le=16)
    pids_limit: int = Field(default=64, ge=8, le=4096)
    max_code_chars: int = Field(default=20_000, ge=100, le=200_000)
    max_output_chars: int = Field(default=8_000, ge=200, le=200_000)
    max_concurrent: int = Field(default=2, ge=1, le=32)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SandboxSettings:
        env = os.environ if env is None else env
        keys = {
            "enabled": "SANDBOX_ENABLED",
            "runtime": "SANDBOX_RUNTIME",
            "image": "SANDBOX_IMAGE",
            "timeout_seconds": "SANDBOX_TIMEOUT_SECONDS",
            "memory_mb": "SANDBOX_MEMORY_MB",
            "cpus": "SANDBOX_CPUS",
            "pids_limit": "SANDBOX_PIDS_LIMIT",
            "max_code_chars": "SANDBOX_MAX_CODE_CHARS",
            "max_output_chars": "SANDBOX_MAX_OUTPUT_CHARS",
            "max_concurrent": "SANDBOX_MAX_CONCURRENT",
        }
        values = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        return cls.model_validate(values)


class SandboxResult(BaseModel):
    #: Exit status of the program; ``None`` when it was killed at the time limit.
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    #: True when stdout or stderr was longer than the limit and was cut.
    truncated: bool = False
    duration_ms: float


class SandboxError(Exception):
    """The sandbox could not run the code (Docker or the runtime unavailable, bad input).

    The message is shown to the model, so it never includes host details
    beyond what is needed to fix the configuration.
    """


ProcessFactory = Callable[..., Awaitable[Any]]


class DockerSandbox:
    def __init__(
        self,
        settings: SandboxSettings | None = None,
        *,
        create_process: ProcessFactory = asyncio.create_subprocess_exec,
        env: Mapping[str, str] | None = None,
    ):
        self.settings = settings or SandboxSettings()
        self._create = create_process
        source = os.environ if env is None else env
        self._env = {k: source[k] for k in _DOCKER_ENV if source.get(k)}
        self._slots: asyncio.Semaphore | None = None
        self._slots_loop: asyncio.AbstractEventLoop | None = None

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slots_loop is not loop:
            self._slots = asyncio.Semaphore(self.settings.max_concurrent)
            self._slots_loop = loop
        return self._slots

    def run_command(self, name: str) -> list[str]:
        """The ``docker run`` command for a container called ``name``."""
        s = self.settings
        memory = f"{s.memory_mb}m"
        return [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--pull",
            "never",
            "--name",
            name,
            "--runtime",
            s.runtime,
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=64m",  # noqa: S108 - inside the container
            "--workdir",
            "/tmp",  # noqa: S108 - inside the container
            "--user",
            "65534:65534",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--memory",
            memory,
            "--memory-swap",
            memory,
            "--cpus",
            f"{s.cpus:g}",
            "--pids-limit",
            str(s.pids_limit),
            "--ulimit",
            "nofile=256:256",
            s.image,
            "python3",
            "-I",
            "-",
        ]

    async def run_python(self, code: str) -> SandboxResult:
        """Run ``code`` (read from standard input by ``python3 -``) and return its output."""
        if not code.strip():
            raise SandboxError("there is no code to run")
        if len(code) > self.settings.max_code_chars:
            raise SandboxError(
                f"the code has {len(code)} characters, the limit is {self.settings.max_code_chars}"
            )
        async with self._semaphore():
            return await self._run(code)

    async def _run(self, code: str) -> SandboxResult:
        name = f"koreai-sandbox-{uuid.uuid4().hex[:16]}"
        started = time.perf_counter()
        try:
            process = await self._create(
                *self.run_command(name),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._env,
            )
        except FileNotFoundError:
            raise SandboxError("the sandbox is not available: docker is not installed") from None
        limit = self.settings.max_output_chars
        timed_out = False
        try:
            stdout, stderr, _ = await asyncio.wait_for(
                asyncio.gather(
                    _read_capped(process.stdout, limit),
                    _read_capped(process.stderr, limit),
                    _feed(process, code),
                ),
                timeout=self.settings.timeout_seconds,
            )
            exit_code = await process.wait()
        except TimeoutError:
            timed_out = True
            await self._kill(name, process)
            stdout, stderr, exit_code = (b"", False), (b"", False), None
        except BaseException:
            # Cancelled (e.g. by the tool time limit): never leave the container running.
            await self._kill(name, process)
            raise
        duration_ms = (time.perf_counter() - started) * 1000
        out_bytes, out_cut = stdout
        err_bytes, err_cut = stderr
        err_text = err_bytes.decode("utf-8", errors="replace")
        if exit_code == _DOCKER_FAILED:
            raise SandboxError(_docker_problem(err_text, self.settings))
        logger.info(
            "sandbox run exit_code=%s timed_out=%s duration_ms=%.0f",
            exit_code,
            timed_out,
            duration_ms,
        )
        return SandboxResult(
            exit_code=exit_code,
            stdout=out_bytes.decode("utf-8", errors="replace")[:limit],
            stderr=err_text[:limit],
            timed_out=timed_out,
            truncated=out_cut or err_cut,
            duration_ms=duration_ms,
        )

    async def _kill(self, name: str, process: Any) -> None:
        """Stop the container (removed by ``--rm``) and the docker client process."""
        try:
            killer = await self._create(
                "docker",
                "kill",
                name,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=self._env,
            )
            await asyncio.wait_for(killer.wait(), timeout=10)
        except Exception:
            logger.warning("sandbox container could not be killed name=%s", name)
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except Exception:
            logger.warning("sandbox docker client did not exit name=%s", name)


async def _feed(process: Any, code: str) -> None:
    try:
        process.stdin.write(code.encode("utf-8"))
        await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the program exited without reading everything
    finally:
        process.stdin.close()


async def _read_capped(stream: Any, limit_chars: int) -> tuple[bytes, bool]:
    """Read ``stream`` to its end, keeping at most about ``limit_chars`` characters."""
    limit = limit_chars * 4  # UTF-8 characters take at most 4 bytes
    kept = bytearray()
    cut = False
    while chunk := await stream.read(_READ_CHUNK):
        room = limit - len(kept)
        if room > 0:
            kept += chunk[:room]
        if len(chunk) > room:
            cut = True
    text_cut = len(kept.decode("utf-8", errors="replace")) > limit_chars
    return bytes(kept), cut or text_cut


def _docker_problem(stderr: str, settings: SandboxSettings) -> str:
    text = stderr.lower()
    if "runtime" in text and ("unknown" in text or "invalid" in text or "not" in text):
        return f"the sandbox is not available: runtime {settings.runtime!r} is not installed"
    if "no such image" in text or "unable to find image" in text or "pull access" in text:
        return f"the sandbox is not available: image {settings.image!r} is not present"
    if "cannot connect" in text or "daemon running" in text or "permission denied" in text:
        return "the sandbox is not available: cannot reach the Docker daemon"
    return "the sandbox could not start the container"
