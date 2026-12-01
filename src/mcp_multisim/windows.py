"""Reach Windows from WSL: paths, run folders, PowerShell workers and the COM session."""

import base64
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

PS32 = "/mnt/c/WINDOWS/SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
PS64 = "/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe"
CMD = "/mnt/c/WINDOWS/system32/cmd.exe"
TASKLIST = "/mnt/c/WINDOWS/system32/tasklist.exe"
SUITES = Path("/mnt/c/Program Files (x86)/National Instruments")
MAX_ENCODED_COMMAND = 32000


class MultisimError(RuntimeError):
    """Multisim or one of its workers reported a failure."""


def suite_version() -> str:
    """The Circuit Design Suite version to drive: MCP_MULTISIM_VERSION if set, otherwise the newest one installed."""
    chosen = os.environ.get("MCP_MULTISIM_VERSION")
    if chosen:
        return chosen
    found = [m.group(1) for p in SUITES.glob("Circuit Design Suite */multisim.exe") if (m := re.search(r"Suite (\d+\.\d+)$", p.parent.name))]
    return max(found, key=lambda v: [int(n) for n in v.split(".")], default="14.0")


def multisim_exe() -> str:
    return rf"C:\Program Files (x86)\National Instruments\Circuit Design Suite {suite_version()}\multisim.exe"


def to_windows(path: str | Path) -> str:
    text = str(path)
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return text
    return subprocess.run(["wslpath", "-w", text], capture_output=True, text=True, check=True).stdout.strip()


def to_wsl(path: str | Path) -> Path:
    text = str(path)
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return Path(subprocess.run(["wslpath", "-u", text], capture_output=True, text=True, check=True).stdout.strip())
    return Path(text)


def windows_temp() -> Path:
    out = subprocess.run([CMD, "/c", "echo %TEMP%"], capture_output=True, text=True, cwd="/mnt/c", check=True).stdout
    return to_wsl(out.strip())


@contextmanager
def run_folder():
    """A throwaway folder on the Windows side, because Multisim cannot read WSL paths reliably."""
    folder = windows_temp() / "mcp_multisim" / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def worker_script(name: str) -> str:
    return resources.files("mcp_multisim").joinpath("workers", name).read_text()


def encoded_command(script: str) -> str:
    encoded = base64.b64encode(script.replace("\r", "").encode("utf-16-le")).decode()
    if len(encoded) > MAX_ENCODED_COMMAND:
        raise MultisimError(f"Worker script is too long for a command line ({len(encoded)} characters)")
    return encoded


def powershell_args(exe: str, script: str) -> list[str]:
    return [exe, "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", encoded_command(script)]


def run_powershell(script: str, timeout: float = 30, x86: bool = False) -> str:
    done = subprocess.run(
        powershell_args(PS32 if x86 else PS64, script), capture_output=True, text=True, timeout=timeout, cwd="/mnt/c"
    )
    return done.stdout


def multisim_pids() -> list[int]:
    out = subprocess.run([TASKLIST, "/FI", "IMAGENAME eq multisim.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True, cwd="/mnt/c").stdout
    return [int(m) for m in re.findall(r'^"multisim\.exe","(\d+)"', out, re.M | re.I)]


def stop_worker_tree(ps_pid: int) -> None:
    """Stop one worker and the Multisim it started, identified by parent process. Nothing else is touched."""
    run_powershell(
        f"Get-CimInstance Win32_Process -Filter \"Name='multisim.exe' AND ParentProcessId={ps_pid}\" | "
        f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}; "
        f"Stop-Process -Id {ps_pid} -Force -ErrorAction SilentlyContinue",
        timeout=30,
    )


class WorkerSession:
    """A PowerShell worker that answers JSON requests, one per line, for the length of a tool call."""

    script = ""
    exe = PS64

    def __init__(self, startup_timeout: float = 90):
        self.startup_timeout = startup_timeout
        self.proc = None
        self.ps_pid = None
        self.lines = queue.Queue()
        self.next_id = 0

    def start(self):
        self.proc = subprocess.Popen(
            powershell_args(self.exe, worker_script(self.script)),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd="/mnt/c",
        )
        threading.Thread(target=self._read, daemon=True).start()
        self.ps_pid = self._next_line(self.startup_timeout)["hello"]

    def __enter__(self):
        try:
            self.start()
        except Exception:
            self.close(force=True)
            raise
        return self

    def __exit__(self, *exc):
        self.close(force=isinstance(exc[1], TimeoutError))

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _next_line(self, timeout):
        try:
            while True:
                line = self.lines.get(timeout=timeout)
                if line is None:
                    raise MultisimError("The Multisim worker exited unexpectedly")
                line = line.strip()
                if line.startswith("{"):
                    return json.loads(line)
        except queue.Empty:
            raise TimeoutError(f"Multisim did not answer within {timeout:.0f} s") from None

    def call(self, op: str, timeout: float = 60, **args):
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"id": self.next_id, "op": op, **args}) + "\n")
        self.proc.stdin.flush()
        reply = self._next_line(timeout)
        if not reply.get("ok"):
            detail = reply.get("detail") or ""
            raise MultisimError(f"{op}: {reply.get('error')}" + (f" ({detail})" if detail else ""))
        return reply["result"]

    def close(self, force=False):
        if self.proc is None:
            return
        try:
            if not force:
                self.call("quit", timeout=10)
                self.proc.stdin.close()
                self.proc.wait(timeout=30)
        except Exception:
            force = True
        if force and self.ps_pid:
            stop_worker_tree(self.ps_pid)
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc = None
        self.wait_for_instance_exit()

    def tracked_pids(self) -> list[int]:
        return []

    def wait_for_instance_exit(self, seconds: float = 15):
        """Multisim outlives its worker by a moment, so wait for this session's own instance to go."""
        pids = set(self.tracked_pids())
        deadline = time.monotonic() + seconds
        while pids and time.monotonic() < deadline:
            if not pids & set(multisim_pids()):
                return
            time.sleep(0.25)
        for pid in pids & set(multisim_pids()):
            run_powershell(f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue", timeout=30)


class ComSession(WorkerSession):
    """One hidden Multisim instance, driven through its 32-bit COM server."""

    script = "com_worker.ps1"
    exe = PS32

    def __init__(self, startup_timeout: float = 90):
        super().__init__(startup_timeout)
        self.version = ""
        self.instance_pids = []

    def start(self):
        super().start()
        reply = self.call("connect", timeout=self.startup_timeout)
        self.version = reply["version"]
        self.instance_pids = [int(p) for p in reply.get("multisim_pids") or []]

    def tracked_pids(self):
        return self.instance_pids


class WindowSession(WorkerSession):
    """One visible Multisim instance, driven only by messages posted to its own windows."""

    script = "capture_worker.ps1"
    exe = PS64

    def __init__(self, startup_timeout: float = 90):
        super().__init__(startup_timeout)
        self.instance_pid = None

    def launch(self, path: str | Path, title: str):
        self.instance_pid = int(self.call("launch", timeout=self.startup_timeout, exe=multisim_exe(), path=to_windows(path), title=title)["pid"])

    def tracked_pids(self):
        return [self.instance_pid] if self.instance_pid else []


def hidden_instance_ok() -> dict:
    """Confirm the COM server can be reached, without changing anything."""
    with ComSession() as session:
        return {"version": session.version}


def ensure_file(path: str | Path) -> Path:
    resolved = to_wsl(path)
    if not resolved.is_file():
        raise FileNotFoundError(f"No such circuit file: {path}")
    return resolved
