"""Verify that a plain manual launch reuses an instance started with a custom data dir."""
from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXE = os.environ.get("REPERTORIUM_EXE", "").strip()


def launch_args(*args: str) -> list[str]:
    if EXE:
        return [EXE, *args]
    return [sys.executable, "-m", "repertorium", *args]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def registry_file() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or str(pathlib.Path.home() / ".local" / "state")
    return pathlib.Path(base) / "Repertorium" / "instances.json"


def entries() -> list[str]:
    try:
        data = json.loads(registry_file().read_text(encoding="utf-8"))
        return [str(x) for x in data.get("instances") or []]
    except (OSError, ValueError, AttributeError):
        return []


def wait_for_runtime(data_dir: pathlib.Path, timeout: float = 20) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            rt = json.loads((data_dir / "runtime.json").read_text(encoding="utf-8"))
            with urllib.request.urlopen("http://127.0.0.1:%s/api/v1/health" % rt["port"], timeout=1) as r:
                if r.status == 200:
                    return rt
        except Exception:
            pass
        time.sleep(0.2)
    raise AssertionError("instance did not become healthy")


def main() -> int:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    with tempfile.TemporaryDirectory(prefix="repertorium-single-") as temp:
        base = pathlib.Path(temp)
        data_dir = base / "instance-a"
        manual_cwd = base / "manual-cwd"
        manual_cwd.mkdir()
        manual_default_root = (pathlib.Path(EXE).resolve().parent if EXE else manual_cwd) / "repertorium-data"
        manual_default_existed = manual_default_root.exists()
        port = free_port()
        p1 = subprocess.Popen(
            launch_args("--data-dir", str(data_dir), "--port", str(port), "--no-browser"),
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            rt = wait_for_runtime(data_dir)
            if not EXE:
                assert rt["pid"] == p1.pid, "runtime PID does not belong to the launched instance"
                # PyInstaller one-file mode has a bootloader parent plus the actual server child;
                # health + runtime ownership are verified end-to-end for the frozen test.
            runtime_text = str((data_dir / "runtime.json").resolve())
            assert runtime_text in entries(), "explicitly started instance was not registered for launcher reuse"
            p2 = subprocess.run(
                launch_args("--no-browser"),
                cwd=manual_cwd, env=env, timeout=20, capture_output=True, text=True,
            )
            assert p2.returncode == 0, "plain manual launch failed: %s" % (p2.stderr or p2.stdout)[-500:]
            assert manual_default_root.exists() == manual_default_existed, \
                "plain manual launch created a default repertorium-data directory while reusing an instance"
            assert not (manual_default_root / "runtime.json").exists(), \
                "plain manual launch created a second instance/runtime"
            with urllib.request.urlopen("http://127.0.0.1:%s/api/v1/health" % rt["port"], timeout=2) as r:
                assert r.status == 200
            # The same explicit data dir still uses the normal reuse path.
            p_same = subprocess.run(
                launch_args("--data-dir", str(data_dir), "--no-browser"),
                cwd=ROOT, env=env, timeout=20, capture_output=True, text=True,
            )
            assert p_same.returncode == 0 and (data_dir / "runtime.json").exists(), \
                "launch with the same explicit data dir should reuse the running instance"
            quit_result = subprocess.run(
                launch_args("--data-dir", str(data_dir), "--quit"),
                cwd=ROOT, env=env, timeout=20, capture_output=True, text=True,
            )
            assert quit_result.returncode == 0
            p1.wait(timeout=20)
            assert runtime_text not in entries(), "exited instance was not unregistered"
            print("SINGLE_INSTANCE_OK", {"origin": rt["origin"], "pid": rt["pid"], "same_runtime_reused": True})
            return 0
        finally:
            if (data_dir / "runtime.json").exists():
                try:
                    subprocess.run(launch_args("--data-dir", str(data_dir), "--quit"),
                                   cwd=ROOT, env=env, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass
            try:
                p1.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p1.terminate()
                try:
                    p1.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p1.kill()


if __name__ == "__main__":
    raise SystemExit(main())
