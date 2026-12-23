from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from opencrs_lima.manifest import ManifestError, load_manifest
from opencrs_lima.runner import ModuleExecutor, resolve_python


ROOT = Path(__file__).resolve().parents[1]


def uvx_bin() -> str:
    found = shutil.which("uvx")
    if found:
        return found
    home_uvx = Path.home() / ".local" / "bin" / "uvx"
    if home_uvx.exists():
        return str(home_uvx)
    raise FileNotFoundError("uvx is not installed")


class ToolchainTests(unittest.TestCase):
    def test_poetry_module_is_removed(self) -> None:
        self.assertFalse((ROOT / "opencrs_lima" / "poetry.py").exists())
        runner = (ROOT / "opencrs_lima" / "runner.py").read_text(encoding="utf-8")
        manifest = (ROOT / "opencrs_lima" / "manifest.py").read_text(encoding="utf-8")
        provision = (ROOT / "provision.sh").read_text(encoding="utf-8")
        self.assertNotIn("poetry", runner)
        self.assertNotIn("poetry", manifest)
        self.assertNotIn("poetry", provision)

    def test_lima_probes_require_docker_and_uv(self) -> None:
        lima = yaml.safe_load((ROOT / "opencrs.yaml").read_text(encoding="utf-8"))
        probe_text = json.dumps(lima["probes"])
        self.assertIn("docker", probe_text)
        self.assertIn("buildx", probe_text)
        self.assertIn("uv", probe_text)
        self.assertNotIn("poetry", probe_text)
        result = subprocess.run(
            ["python3", str(ROOT / "scripts" / "validate-yaml.py")],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_poetry_actions_are_rejected(self) -> None:
        payload = {
            "clone_base": "https://example.invalid",
            "modules": [
                {
                    "id": "alpha",
                    "repo": "alpha",
                    "branch": "main",
                    "depends_on": [],
                    "enabled": True,
                    "steps": [{"action": "poetry_install", "python": "3.10"}],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modules.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ManifestError):
                load_manifest(path)

    def test_grpc_tools_protoc_imports_with_setuptools_lt_81(self) -> None:
        uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
        result = subprocess.run(
            [
                uv,
                "run",
                "--python",
                "3.10",
                "--with",
                "grpcio-tools==1.54.2",
                "--with",
                "setuptools<81",
                "python",
                "-c",
                "import grpc_tools.protoc",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_uvx_poetry_shim_runs(self) -> None:
        result = subprocess.run(
            [uvx_bin(), "--from", "poetry==1.8.5", "poetry", "--version"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Poetry", result.stdout)
        self.assertIn("1.8.5", result.stdout)

    def test_python_placeholder_expands_with_uv(self) -> None:
        uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
        install = subprocess.run(
            [uv, "python", "install", "3.10"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(install.returncode, 0, install.stderr)
        python = resolve_python("3.10")
        self.assertTrue(Path(python).exists())
        executor = ModuleExecutor({"clone_base": "https://example.invalid", "modules": []}, ROOT)
        expanded = executor._expand_argv(["uvx", "poetry", "env", "use", "{python:3.10}"])
        self.assertEqual(expanded[-1], python)
        self.assertNotIn("{python:3.10}", expanded)


if __name__ == "__main__":
    unittest.main()
