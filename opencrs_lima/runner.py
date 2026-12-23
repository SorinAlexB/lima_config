from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

from opencrs_lima.manifest import select_modules, topological_order
from opencrs_lima.poetry import poetry_bin, poetry_env, poetry_install_args, resolve_python


class StepError(RuntimeError):
    pass


def expand_clone_root(manifest: dict[str, Any], override: str | None = None) -> Path:
    raw = override or os.environ.get("OPENCRS_ROOT") or manifest.get("default_root") or "~/open-crs"
    return Path(os.path.expanduser(raw)).resolve()


def run_modules(
    manifest: dict[str, Any],
    *,
    root: Path | None = None,
    only: list[str] | None = None,
    skip: list[str] | None = None,
    dry_run: bool = False,
    report_dir: Path | None = None,
    executor: Any | None = None,
) -> dict[str, Any]:
    clone_root = root or expand_clone_root(manifest)
    enabled, skipped = select_modules(manifest, only=only, skip=skip)
    results: list[dict[str, Any]] = list(skipped)
    status_by_id = {item["id"]: item["status"] for item in skipped}
    runner = executor or ModuleExecutor(manifest, clone_root, dry_run=dry_run)

    if not dry_run:
        clone_root.mkdir(parents=True, exist_ok=True)

    for module in enabled:
        failed_deps = [
            dependency
            for dependency in module["depends_on"]
            if status_by_id.get(dependency) == "FAIL"
        ]
        skipped_deps = [
            dependency
            for dependency in module["depends_on"]
            if status_by_id.get(dependency) == "SKIP"
        ]
        if failed_deps:
            record = {
                "id": module["id"],
                "status": "FAIL",
                "detail": f"dependency failed: {', '.join(failed_deps)}",
            }
        elif skipped_deps:
            record = {
                "id": module["id"],
                "status": "SKIP",
                "detail": f"dependency skipped: {', '.join(skipped_deps)}",
            }
        else:
            record = runner.run_module(module)
        results.append(record)
        status_by_id[module["id"]] = record["status"]

    ordered_ids = [module["id"] for module in topological_order(manifest["modules"])]
    results.sort(key=lambda item: ordered_ids.index(item["id"]) if item["id"] in ordered_ids else 999)
    report = {
        "root": str(clone_root),
        "dry_run": dry_run,
        "modules": results,
        "failed": [item["id"] for item in results if item["status"] == "FAIL"],
    }
    write_reports(report, report_dir or clone_root, manifest.get("report_basename", "module-report"))
    return report


def write_reports(report: dict[str, Any], directory: Path, basename: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / f"{basename}.json"
    text_path = directory / f"{basename}.txt"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = ["MODULE STATUS DETAIL"]
    for item in report["modules"]:
        detail = item.get("detail", "")
        lines.append(f"{item['id']} {item['status']} {detail}".rstrip())
    summary = (
        f"failed={len(report['failed'])} "
        f"passed={sum(1 for item in report['modules'] if item['status'] == 'PASS')} "
        f"skipped={sum(1 for item in report['modules'] if item['status'] == 'SKIP')}"
    )
    lines.append(summary)
    text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(text_path.read_text(encoding="utf-8"), end="")


class ModuleExecutor:
    def __init__(self, manifest: dict[str, Any], root: Path, dry_run: bool = False) -> None:
        self.manifest = manifest
        self.root = root
        self.dry_run = dry_run
        self.log_dir = root / "logs"

    def run_module(self, module: dict[str, Any]) -> dict[str, Any]:
        module_id = module["id"]
        try:
            self.clone_or_update(module)
            for step in module["steps"]:
                self.run_step(module, step)
            detail = "dry-run" if self.dry_run else "ok"
            return {"id": module_id, "status": "PASS", "detail": detail}
        except Exception as exc:
            return {"id": module_id, "status": "FAIL", "detail": str(exc)}

    def module_dir(self, module: dict[str, Any]) -> Path:
        return self.root / module["repo"]

    def clone_or_update(self, module: dict[str, Any]) -> None:
        destination = self.module_dir(module)
        clone = module.get("clone") or {}
        url = f"{self.manifest['clone_base'].rstrip('/')}/{module['repo']}.git"
        if self.manifest["clone_base"].startswith("/") or self.manifest["clone_base"].startswith("file:"):
            url = f"{self.manifest['clone_base'].rstrip('/')}/{module['repo']}"
        branch = module["branch"]
        depth = clone.get("depth")
        recurse = bool(clone.get("recurse_submodules"))
        if self.dry_run:
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        if (destination / ".git").exists():
            self._git(["-C", str(destination), "remote", "set-url", "origin", url], module["id"])
            fetch = ["-C", str(destination), "fetch", "--prune", "origin"]
            if depth:
                fetch.extend(["--depth", str(depth)])
            self._git(fetch, module["id"])
            self._git(["-C", str(destination), "checkout", branch], module["id"])
            pull = ["-C", str(destination), "pull", "--ff-only", "origin", branch]
            self._git(pull, module["id"])
            if recurse:
                self._git(["-C", str(destination), "submodule", "update", "--init", "--recursive"], module["id"])
            return
        command = ["clone", "--branch", branch]
        if depth:
            command.extend(["--depth", str(depth)])
        if recurse:
            command.append("--recurse-submodules")
        command.extend([url, str(destination)])
        self._git(command, module["id"])

    def run_step(self, module: dict[str, Any], step: dict[str, Any]) -> None:
        if self.dry_run:
            return
        action = step["action"]
        if action == "poetry_install":
            self._poetry_install(module, step)
            return
        if action == "poetry_run":
            self._poetry_run(module, step)
            return
        if action == "ensure_python_module":
            self._ensure_python_module(module, step)
            return
        if action == "docker_build":
            self._run(self._expand_argv(step["argv"]), self._workdir(module, step), module["id"], docker=True)
            return
        if action == "docker_compose_build":
            self._run(["docker", "compose", "build"], self._workdir(module, step), module["id"], docker=True)
            return
        if action == "make":
            argv = ["make", *step.get("args", [])]
            env = os.environ.copy()
            kernel_path = resolve_kernel_path()
            if kernel_path:
                env["KERNEL_PATH"] = kernel_path
            self._run(argv, self._workdir(module, step), module["id"], env=env)
            return
        if action == "command":
            self._run(self._expand_argv(step["argv"]), self._workdir(module, step), module["id"])
            return
        raise StepError(f"unsupported action {action}")

    def _poetry_install(self, module: dict[str, Any], step: dict[str, Any]) -> None:
        poetry = poetry_bin()
        python = resolve_python(step.get("python"))
        workdir = self.module_dir(module)
        self._run([poetry, "env", "use", python], workdir, module["id"], env=poetry_env())
        self._run(poetry_install_args(poetry, step.get("only")), workdir, module["id"], env=poetry_env())

    def _poetry_run(self, module: dict[str, Any], step: dict[str, Any]) -> None:
        poetry = poetry_bin()
        argv = [poetry, "run", *self._expand_argv(step["argv"])]
        self._run(argv, self.module_dir(module), module["id"], env=poetry_env(), docker=True)

    def _ensure_python_module(self, module: dict[str, Any], step: dict[str, Any]) -> None:
        poetry = poetry_bin()
        workdir = self.module_dir(module)
        probe = [poetry, "run", "python3", "-c", f"import {step['module']}"]
        result = subprocess.run(probe, cwd=workdir, env=poetry_env(), capture_output=True, text=True)
        if result.returncode == 0:
            return
        self._run(
            [poetry, "run", "pip", "install", step["pip_package"]],
            workdir,
            module["id"],
            env=poetry_env(),
        )

    def _workdir(self, module: dict[str, Any], step: dict[str, Any]) -> Path:
        workdir = step.get("workdir", "module")
        if workdir == "module":
            return self.module_dir(module)
        if workdir == "parent":
            return self.root
        return self.module_dir(module) / workdir

    def _expand_argv(self, argv: list[str]) -> list[str]:
        mapping = {
            "uid": str(os.getuid()),
            "gid": str(os.getgid()),
            "root": str(self.root),
        }
        expanded = []
        for item in argv:
            value = item
            for key, replacement in mapping.items():
                value = value.replace("{" + key + "}", replacement)
            expanded.append(value)
        return expanded

    def _git(self, args: list[str], module_id: str) -> None:
        self._run(["git", *args], self.root if self.root.exists() else Path.cwd(), module_id)

    def _run(
        self,
        argv: list[str],
        cwd: Path,
        module_id: str,
        env: dict[str, str] | None = None,
        docker: bool = False,
    ) -> None:
        command = argv
        if docker:
            command = self._docker_command(argv)
        log_path = self.log_dir / f"{module_id}.log"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(f"$ {' '.join(command)}\n")
            log_file.flush()
            result = subprocess.run(
                command,
                cwd=cwd,
                env=env or os.environ.copy(),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
            )
        if result.returncode != 0:
            raise StepError(f"{' '.join(argv)} failed with exit {result.returncode}; see {log_path}")

    def _docker_command(self, argv: list[str]) -> list[str]:
        probe = subprocess.run(["docker", "info"], capture_output=True, text=True)
        if probe.returncode == 0:
            return argv
        if shutil.which("sg"):
            return sg_docker_argv(argv)
        return argv


def sg_docker_argv(argv: list[str]) -> list[str]:
    return ["sg", "docker", "-c", shlex.join(argv)]


def resolve_kernel_path() -> str | None:
    existing = os.environ.get("KERNEL_PATH")
    if existing and Path(existing).is_dir():
        return existing
    release = os.uname().release
    candidates = [
        Path(f"/lib/modules/{release}/build"),
        Path(f"/usr/src/linux-headers-{release}"),
    ]
    src = Path("/usr/src")
    if src.is_dir():
        candidates.extend(sorted(path for path in src.glob("linux-headers-*") if path.is_dir()))
    for candidate in candidates:
        if candidate.is_dir():
            return str(candidate)
    return None

