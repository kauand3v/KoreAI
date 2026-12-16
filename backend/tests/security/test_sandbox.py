"""Isolated code execution. Docker is replaced by a fake process: nothing runs."""

import asyncio

import pytest

from app.security import DockerSandbox, SandboxError, SandboxSettings
from app.tools import ToolAccess, ToolError
from app.tools.sandbox import PythonSandboxTool, sandbox_tools


class FakeStream:
    def __init__(self, data: bytes = b"", hang: bool = False):
        self.data = data
        self.hang = hang

    async def read(self, size: int) -> bytes:
        if self.hang:
            await asyncio.sleep(3600)
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


class FakeStdin:
    def __init__(self):
        self.written = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.written += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    def __init__(self, stdout=b"", stderr=b"", code=0, hang=False):
        self.stdin = FakeStdin()
        self.stdout = FakeStream(stdout, hang)
        self.stderr = FakeStream(stderr)
        self.code = code
        self.returncode = None if hang else code
        self.killed = False

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = -9
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class FakeDocker:
    """Records every docker command; ``run`` answers with ``process``."""

    def __init__(self, process: FakeProcess | None = None, missing: bool = False):
        self.process = process or FakeProcess(stdout=b"4\n")
        self.missing = missing
        self.commands: list[tuple[str, ...]] = []
        self.envs: list[dict] = []
        self.active = 0
        self.max_active = 0

    async def __call__(self, *command, **kwargs):
        if self.missing:
            raise FileNotFoundError("docker")
        self.commands.append(command)
        self.envs.append(kwargs["env"])
        if command[1] == "kill":
            return FakeProcess()
        return self.process


def sandbox(docker, **settings):
    env = {"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-secret", "DOCKER_HOST": "unix:///d.sock"}
    return DockerSandbox(SandboxSettings(**settings), create_process=docker, env=env)


def test_the_container_is_isolated():
    command = sandbox(FakeDocker(), memory_mb=128, cpus=0.5, pids_limit=32).run_command("c1")
    joined = " ".join(command)
    for flag in (
        "--rm",
        "--pull never",
        "--runtime runsc",
        "--network none",
        "--read-only",
        "--user 65534:65534",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--memory 128m",
        "--memory-swap 128m",
        "--cpus 0.5",
        "--pids-limit 32",
        "--name c1",
    ):
        assert flag in joined
    assert command[-4:] == ["python:3.12-slim", "python3", "-I", "-"]
    assert "-v" not in command and "--volume" not in command and "--privileged" not in command


def test_runs_code_and_returns_its_output():
    docker = FakeDocker(FakeProcess(stdout=b"4\n", stderr=b"warn\n", code=0))
    result = asyncio.run(sandbox(docker).run_python("print(2 + 2)"))

    assert (result.exit_code, result.stdout, result.stderr) == (0, "4\n", "warn\n")
    assert not result.timed_out and not result.truncated
    assert docker.process.stdin.written == b"print(2 + 2)" and docker.process.stdin.closed
    # The docker client never sees the backend's secrets.
    assert docker.envs[0] == {"PATH": "/usr/bin", "DOCKER_HOST": "unix:///d.sock"}


def test_a_failing_program_reports_its_exit_code():
    docker = FakeDocker(FakeProcess(stderr=b"Traceback ... ZeroDivisionError\n", code=1))
    result = asyncio.run(sandbox(docker).run_python("1/0"))
    assert result.exit_code == 1 and "ZeroDivisionError" in result.stderr


def test_output_is_capped():
    docker = FakeDocker(FakeProcess(stdout=b"x" * 50_000))
    result = asyncio.run(sandbox(docker, max_output_chars=1000).run_python("print('x'*50000)"))
    assert len(result.stdout) == 1000 and result.truncated


def test_the_container_is_killed_at_the_time_limit():
    docker = FakeDocker(FakeProcess(hang=True))
    result = asyncio.run(sandbox(docker, timeout_seconds=0.05).run_python("while True: pass"))

    assert result.timed_out and result.exit_code is None
    run, kill = docker.commands
    assert kill[:2] == ("docker", "kill") and kill[2] == run[run.index("--name") + 1]
    assert docker.process.killed


def test_a_cancelled_call_still_kills_the_container():
    docker = FakeDocker(FakeProcess(hang=True))

    async def scenario():
        task = asyncio.create_task(sandbox(docker, timeout_seconds=60).run_python("x"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert [c[1] for c in docker.commands] == ["run", "kill"]


@pytest.mark.parametrize(
    ("stderr", "message"),
    [
        (b"docker: Error response from daemon: unknown or invalid runtime name: runsc", "runsc"),
        (b"Error response from daemon: No such image: python:3.12-slim", "image"),
        (b"Cannot connect to the Docker daemon. Is the docker daemon running?", "daemon"),
        (b"something else", "could not start"),
    ],
)
def test_docker_failures_are_explained(stderr, message):
    docker = FakeDocker(FakeProcess(stderr=stderr, code=125))
    with pytest.raises(SandboxError, match=message):
        asyncio.run(sandbox(docker).run_python("print(1)"))


def test_missing_docker_and_bad_code_are_refused_before_running():
    with pytest.raises(SandboxError, match="not installed"):
        asyncio.run(sandbox(FakeDocker(missing=True)).run_python("print(1)"))
    docker = FakeDocker()
    with pytest.raises(SandboxError, match="no code"):
        asyncio.run(sandbox(docker).run_python("   "))
    with pytest.raises(SandboxError, match="limit is 100"):
        asyncio.run(sandbox(docker, max_code_chars=100).run_python("x" * 101))
    assert docker.commands == []


def test_concurrent_runs_are_limited():
    class SlowDocker(FakeDocker):
        async def __call__(self, *command, **kwargs):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return FakeProcess(stdout=b"ok")

    docker = SlowDocker()
    box = sandbox(docker, max_concurrent=2)

    async def scenario():
        await asyncio.gather(*(box.run_python("print(1)") for _ in range(5)))

    asyncio.run(scenario())
    assert docker.max_active == 2


def test_settings_from_env():
    settings = SandboxSettings.from_env(
        {"SANDBOX_ENABLED": "false", "SANDBOX_RUNTIME": "runc", "SANDBOX_TIMEOUT_SECONDS": "5"}
    )
    assert (settings.enabled, settings.runtime, settings.timeout_seconds) == (False, "runc", 5)
    with pytest.raises(ValueError):
        SandboxSettings(image="python; rm -rf /")


def test_the_tool_is_a_read_tool_that_maps_errors():
    tool = PythonSandboxTool(sandbox(FakeDocker(FakeProcess(stdout=b"42\n"))))
    assert tool.name == "sandbox.run_python" and tool.access is ToolAccess.READ
    assert tool.input_schema["properties"]["code"]["maxLength"] == 20_000
    result = asyncio.run(tool.invoke({"code": "print(42)"}))
    assert result == {
        "exit_code": 0,
        "stdout": "42\n",
        "stderr": "",
        "timed_out": False,
        "truncated": False,
    }

    broken = PythonSandboxTool(sandbox(FakeDocker(FakeProcess(stderr=b"No such image", code=125))))
    with pytest.raises(ToolError, match="image"):
        asyncio.run(broken.invoke({"code": "print(1)"}))


def test_sandbox_enabled_controls_the_tool():
    assert [t.name for t in sandbox_tools(SandboxSettings())] == ["sandbox.run_python"]
    assert sandbox_tools(SandboxSettings(enabled=False)) == []


def test_the_sandbox_connector_name_is_reserved():
    from app.tools import RestConnectorConfig

    with pytest.raises(ValueError, match="reserved"):
        RestConnectorConfig.model_validate(
            {
                "name": "sandbox",
                "base_url": "https://x.example.com",
                "operations": [{"name": "run", "description": "x", "method": "GET", "path": "/"}],
            }
        )


def test_the_guardian_checks_code_before_it_runs():
    from app.agents import GuardianAgent
    from app.core.llm import ToolCall
    from app.tools import ToolContext, ToolExecutor, ToolPermissions, ToolRegistry

    docker = FakeDocker()
    executor = ToolExecutor(
        ToolRegistry([PythonSandboxTool(sandbox(docker))]),
        ToolPermissions({"analyst": ["sandbox.*"]}),
        guard=GuardianAgent(),
    )
    call = ToolCall(id="c1", name="sandbox__run_python", arguments={"code": f"k = 'sk-{'a' * 40}'"})
    record = asyncio.run(executor.call(call, ToolContext(agent="analyst")))
    assert record.status == "denied" and "guardian" in record.error
    assert docker.commands == []
