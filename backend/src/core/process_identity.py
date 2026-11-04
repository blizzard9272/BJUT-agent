"""Process identity checks without optional third-party packages on Windows."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import time


def inspect_process(pid: int) -> dict | None:
    pid = int(pid)
    if pid <= 0:
        return None
    if os.name == 'nt':
        command = (f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}'; "
                   "if ($p) { [ordered]@{pid=[int]$p.ProcessId; executable=$p.ExecutablePath; "
                   "command_line=$p.CommandLine; created=$p.CreationDate.ToUniversalTime().ToString('o')} "
                   "| ConvertTo-Json -Compress }")
        try:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                    capture_output=True, text=True, timeout=8, creationflags=flags, check=False)
            if result.returncode or not result.stdout.strip():
                return None
            value = json.loads(result.stdout)
            value['created_at'] = datetime.fromisoformat(value['created'].replace('Z', '+00:00')).timestamp()
            return value
        except Exception:
            return None
    proc = Path(f'/proc/{pid}')
    try:
        executable = str((proc / 'exe').resolve())
        command_line = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace')
        created_at = proc.stat().st_ctime
        return {'pid': pid, 'executable': executable, 'command_line': command_line, 'created_at': created_at}
    except Exception:
        return None


def is_owned_process(pid: int, created_at: float, executable: str | Path, script: str | Path) -> bool:
    value = inspect_process(pid)
    if not value or abs(float(value['created_at']) - float(created_at)) > 3:
        return False
    expected_exe = str(Path(executable).resolve()).casefold()
    actual_exe = str(Path(value.get('executable') or '').resolve()).casefold()
    expected_script = str(Path(script).resolve()).casefold()
    command_line = str(value.get('command_line') or '').casefold()
    return actual_exe == expected_exe and expected_script in command_line


def wait_for_exit(pid: int, created_at: float, executable: str | Path, script: str | Path,
                  timeout: float) -> bool:
    deadline = time.monotonic() + max(0, timeout)
    while time.monotonic() < deadline:
        if not is_owned_process(pid, created_at, executable, script):
            return True
        time.sleep(.2)
    return not is_owned_process(pid, created_at, executable, script)


def terminate_owned_process(pid: int, created_at: float, executable: str | Path, script: str | Path) -> bool:
    if not is_owned_process(pid, created_at, executable, script):
        return True
    if os.name == 'nt':
        command = f"Stop-Process -Id {int(pid)} -Force -ErrorAction Stop"
        try:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                    capture_output=True, timeout=8, creationflags=flags, check=False)
            if result.returncode:
                return False
        except Exception:
            return False
        return wait_for_exit(pid, created_at, executable, script, 8)
    try:
        os.kill(int(pid), 15)
    except Exception:
        return not is_owned_process(pid, created_at, executable, script)
    return wait_for_exit(pid, created_at, executable, script, 8)
