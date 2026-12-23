from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def poetry_bin() -> str:
    found = shutil.which("poetry")
    if found:
        return found
    home_poetry = Path.home() / ".local" / "bin" / "poetry"
    if home_poetry.exists():
        return str(home_poetry)
    raise FileNotFoundError("poetry is not installed")


def poetry_supports_only(poetry: str) -> bool:
    result = subprocess.run(
        [poetry, "install", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    help_text = f"{result.stdout}\n{result.stderr}"
    return "--only" in help_text


def poetry_install_args(poetry: str, only: str | None) -> list[str]:
    args = [poetry, "install"]
    if only == "main":
        if poetry_supports_only(poetry):
            args.extend(["--only", "main"])
        else:
            args.append("--no-dev")
    return args


def resolve_python(version: str | None) -> str:
    if not version:
        return shutil.which("python3") or "python3"
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    if Path(uv).exists() or shutil.which("uv"):
        result = subprocess.run(
            [uv if Path(uv).exists() else "uv", "python", "find", version],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    candidate = shutil.which(f"python{version}")
    if candidate:
        return candidate
    raise FileNotFoundError(f"Python {version} is not available")


def poetry_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(base or os.environ)
    env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    local_bin = str(Path.home() / ".local" / "bin")
    path = env.get("PATH", "")
    if local_bin not in path.split(":"):
        env["PATH"] = f"{local_bin}:{path}" if path else local_bin
    return env
