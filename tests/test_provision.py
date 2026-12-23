from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_resolve_target_user() -> str:
    text = (ROOT / "provision.sh").read_text(encoding="utf-8")
    start = text.index("resolve_target_user() {")
    depth = 0
    for index, char in enumerate(text[start:], start):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError("resolve_target_user is missing from provision.sh")


def write_executable(path: Path, contents: str) -> None:
    path.write_text(contents, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class ProvisionUserTests(unittest.TestCase):
    def test_lima_cidata_user_uid_501_resolves_without_fallback(self) -> None:
        function = load_resolve_target_user()
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            write_executable(
                bindir / "id",
                "#!/bin/sh\n"
                'if [ "$1" = "-u" ]; then\n'
                "  printf '%s\\n' 0\n"
                "  exit 0\n"
                "fi\n"
                'if [ "$1" = "-un" ]; then\n'
                "  printf '%s\\n' root\n"
                "  exit 0\n"
                "fi\n"
                'exec /usr/bin/id "$@"\n',
            )
            write_executable(
                bindir / "getent",
                "#!/bin/sh\n"
                'if [ "$1" = "passwd" ] && [ "${2:-}" = "lima501" ]; then\n'
                "  printf '%s\\n' 'lima501:x:501:501:Lima User:/home/lima501.guest:/bin/bash'\n"
                "  exit 0\n"
                "fi\n"
                "exit 2\n",
            )
            write_executable(
                bindir / "awk",
                "#!/bin/sh\n"
                'for arg in "$@"; do\n'
                '  if [ "$arg" = "/etc/passwd" ]; then\n'
                "    printf '%s\\n' FALLTHROUGH\n"
                "    exit 0\n"
                "  fi\n"
                "done\n"
                'exec /usr/bin/awk "$@"\n',
            )
            env = os.environ.copy()
            env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
            env["LIMA_CIDATA_USER"] = "lima501"
            env.pop("SUDO_USER", None)
            result = subprocess.run(
                ["bash", "-c", function + "\nresolve_target_user\n"],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "lima501")
        self.assertNotIn("FALLTHROUGH", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_system_packages_include_docker_buildx(self) -> None:
        text = (ROOT / "provision.sh").read_text(encoding="utf-8")
        self.assertIn("docker-buildx", text)
        self.assertIn("DOCKER_BUILDKIT=1", text)


if __name__ == "__main__":
    unittest.main()
