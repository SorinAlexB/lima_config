from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from opencrs_lima.cli import main
from opencrs_lima.manifest import load_manifest
from opencrs_lima.runner import ModuleExecutor, run_modules, sg_docker_argv


ROOT = Path(__file__).resolve().parents[1]


def write_manifest(path: Path, clone_base: str, modules: list[dict]) -> None:
    path.write_text(
        json.dumps({"clone_base": clone_base, "default_root": str(path.parent / "work"), "modules": modules}),
        encoding="utf-8",
    )


def init_repo(path: Path, branch: str = "main") -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", branch], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "README").write_text(path.name, encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)


class FakeExecutor:
    def __init__(self, fail_ids: set[str] | None = None) -> None:
        self.fail_ids = fail_ids or set()
        self.ran: list[str] = []

    def run_module(self, module: dict) -> dict:
        self.ran.append(module["id"])
        if module["id"] in self.fail_ids:
            return {"id": module["id"], "status": "FAIL", "detail": "forced failure"}
        return {"id": module["id"], "status": "PASS", "detail": "ok"}


class RunnerTests(unittest.TestCase):
    def test_dry_run_live_manifest(self) -> None:
        manifest = load_manifest(ROOT / "modules.json")
        with tempfile.TemporaryDirectory() as tmp:
            report = run_modules(
                manifest,
                root=Path(tmp) / "open-crs",
                dry_run=True,
                report_dir=Path(tmp),
            )
            statuses = {item["id"]: item["status"] for item in report["modules"]}
            self.assertEqual(statuses["commons"], "PASS")
            self.assertEqual(statuses["opencrs_dataset"], "SKIP")
            self.assertEqual(report["failed"], [])
            self.assertTrue((Path(tmp) / "module-report.txt").exists())
            self.assertIn("commons PASS", (Path(tmp) / "module-report.txt").read_text(encoding="utf-8"))

    def test_failure_propagates_to_dependents(self) -> None:
        manifest = {
            "clone_base": "https://example.invalid",
            "modules": [
                {
                    "id": "commons",
                    "repo": "commons",
                    "branch": "main",
                    "depends_on": [],
                    "enabled": True,
                    "steps": [],
                },
                {
                    "id": "dataset",
                    "repo": "dataset",
                    "branch": "main",
                    "depends_on": ["commons"],
                    "enabled": True,
                    "steps": [],
                },
            ],
        }
        executor = FakeExecutor(fail_ids={"commons"})
        with tempfile.TemporaryDirectory() as tmp:
            report = run_modules(
                manifest,
                root=Path(tmp),
                report_dir=Path(tmp),
                executor=executor,
            )
        statuses = {item["id"]: item["status"] for item in report["modules"]}
        self.assertEqual(statuses["commons"], "FAIL")
        self.assertEqual(statuses["dataset"], "FAIL")
        self.assertEqual(executor.ran, ["commons"])
        self.assertEqual(report["failed"], ["commons", "dataset"])

    def test_clone_and_update_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remotes = tmp_path / "remotes"
            init_repo(remotes / "alpha")
            manifest_path = tmp_path / "modules.json"
            write_manifest(
                manifest_path,
                str(remotes),
                [
                    {
                        "id": "alpha",
                        "repo": "alpha",
                        "branch": "main",
                        "depends_on": [],
                        "enabled": True,
                        "clone": {"recurse_submodules": False},
                        "steps": [
                            {
                                "action": "command",
                                "workdir": "module",
                                "argv": ["python3", "-c", "print('alpha')"],
                            }
                        ],
                    }
                ],
            )
            manifest = load_manifest(manifest_path)
            root = tmp_path / "clones"
            first = run_modules(manifest, root=root, report_dir=tmp_path)
            second = run_modules(manifest, root=root, report_dir=tmp_path)
            self.assertEqual(first["failed"], [])
            self.assertEqual(second["failed"], [])
            self.assertTrue((root / "alpha" / ".git").exists())
            log = (root / "logs" / "alpha.log").read_text(encoding="utf-8")
            self.assertIn("print('alpha')", log)

    def test_shallow_clone_fast_forwards_after_upstream_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remotes" / "dataset"
            init_repo(remote)
            module = {"id": "dataset", "repo": "dataset", "branch": "main", "clone": {"depth": 1}}
            # Git ignores --depth for plain local paths.
            executor = ModuleExecutor({"clone_base": remote.parent.as_uri()}, root / "clones")
            checkout = executor.module_dir(module)

            def upstream_commit(message: str) -> None:
                subprocess.run(
                    ["git", "commit", "--allow-empty", "-m", message],
                    cwd=remote,
                    check=True,
                    capture_output=True,
                )

            def commit_count() -> int:
                return int(subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=checkout))

            upstream_commit("baseline")
            executor.clone_or_update(module)
            self.assertEqual(commit_count(), 1)

            upstream_commit("first update")
            upstream_commit("second update")
            executor.clone_or_update(module)
            self.assertEqual(commit_count(), 3)

    def test_cli_dry_run_and_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = main(
                [
                    "--manifest",
                    str(ROOT / "modules.json"),
                    "--root",
                    str(Path(tmp) / "open-crs"),
                    "--report-dir",
                    tmp,
                    "--dry-run",
                    "--modules",
                    "dataset",
                    "--skip",
                    "opencrs_dataset",
                ]
            )
            self.assertEqual(code, 0)
            text = (Path(tmp) / "module-report.txt").read_text(encoding="utf-8")
            self.assertIn("commons PASS", text)
            self.assertIn("dataset PASS", text)
            self.assertNotIn("vm_tracers PASS", text)

    def test_cli_failure_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            remotes = Path(tmp) / "remotes"
            init_repo(remotes / "broken")
            manifest_path = Path(tmp) / "modules.json"
            write_manifest(
                manifest_path,
                str(remotes),
                [
                    {
                        "id": "broken",
                        "repo": "broken",
                        "branch": "main",
                        "depends_on": [],
                        "enabled": True,
                        "steps": [
                            {
                                "action": "command",
                                "workdir": "module",
                                "argv": ["python3", "-c", "raise SystemExit(7)"],
                            }
                        ],
                    }
                ],
            )
            code = main(
                [
                    "--manifest",
                    str(manifest_path),
                    "--root",
                    str(Path(tmp) / "clones"),
                    "--report-dir",
                    tmp,
                ]
            )
            self.assertEqual(code, 1)
            payload = json.loads((Path(tmp) / "module-report.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["failed"], ["broken"])

    def test_sg_docker_quoting_preserves_shell_metacharacters(self) -> None:
        argv = [
            "python3",
            "-c",
            "import sys; print('\\n'.join(sys.argv[1:]))",
            "$HOME",
            "a b",
            "x;y",
            "foo$bar",
            "`uname`",
            "$(id)",
            'quote"here',
        ]
        command = sg_docker_argv(argv)
        self.assertEqual(command[:3], ["sg", "docker", "-c"])
        reconstructed = subprocess.run(
            ["bash", "-c", command[3]],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(reconstructed.stdout.splitlines(), argv[3:])
        self.assertNotEqual(command[3], " ".join(argv))

    def test_command_step_runs_uvx_poetry_shim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remotes = tmp_path / "remotes"
            init_repo(remotes / "alpha")
            manifest_path = tmp_path / "modules.json"
            write_manifest(
                manifest_path,
                str(remotes),
                [
                    {
                        "id": "alpha",
                        "repo": "alpha",
                        "branch": "main",
                        "depends_on": [],
                        "enabled": True,
                        "clone": {"recurse_submodules": False},
                        "steps": [
                            {
                                "action": "command",
                                "workdir": "module",
                                "argv": [
                                    "uvx",
                                    "--from",
                                    "poetry==1.8.5",
                                    "poetry",
                                    "--version",
                                ],
                            }
                        ],
                    }
                ],
            )
            report = run_modules(load_manifest(manifest_path), root=tmp_path / "clones", report_dir=tmp_path)
            self.assertEqual(report["failed"], [])
            log = (tmp_path / "clones" / "logs" / "alpha.log").read_text(encoding="utf-8")
            self.assertIn("Poetry", log)
            self.assertIn("1.8.5", log)

    def test_make_step_sets_pwd_to_workdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remotes = tmp_path / "remotes"
            init_repo(remotes / "kmod")
            kernel_dir = remotes / "kmod" / "dev" / "kernel-space"
            kernel_dir.mkdir(parents=True)
            (kernel_dir / "Makefile").write_text(
                "all:\n\tprintf '%s\\n' \"$(PWD)\" > pwd.txt\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "dev"], cwd=remotes / "kmod", check=True)
            subprocess.run(
                ["git", "commit", "-m", "makefile"],
                cwd=remotes / "kmod",
                check=True,
                capture_output=True,
            )
            manifest_path = tmp_path / "modules.json"
            write_manifest(
                manifest_path,
                str(remotes),
                [
                    {
                        "id": "kmod",
                        "repo": "kmod",
                        "branch": "main",
                        "depends_on": [],
                        "enabled": True,
                        "clone": {"recurse_submodules": False},
                        "steps": [{"action": "make", "workdir": "dev/kernel-space"}],
                    }
                ],
            )
            report = run_modules(load_manifest(manifest_path), root=tmp_path / "clones", report_dir=tmp_path)
            self.assertEqual(report["failed"], [])
            recorded = (tmp_path / "clones" / "kmod" / "dev" / "kernel-space" / "pwd.txt").read_text(
                encoding="utf-8"
            ).strip()
            self.assertEqual(recorded, str((tmp_path / "clones" / "kmod" / "dev" / "kernel-space").resolve()))


if __name__ == "__main__":
    unittest.main()

