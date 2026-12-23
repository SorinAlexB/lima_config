from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class ManifestError(ValueError):
    pass


REQUIRED_MODULE_KEYS = ("id", "repo", "branch", "depends_on", "enabled", "steps")
ALLOWED_ACTIONS = {
    "poetry_install",
    "poetry_run",
    "docker_build",
    "docker_compose_build",
    "make",
    "command",
    "ensure_python_module",
}


def load_manifest(path: str | Path) -> dict[str, Any]:
    manifest_path = Path(path)
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ManifestError(f"manifest not found: {manifest_path}") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
    validate_manifest(data)
    return data


def validate_manifest(data: Any) -> None:
    if not isinstance(data, dict):
        raise ManifestError("manifest root must be an object")
    if not isinstance(data.get("clone_base"), str) or not data["clone_base"]:
        raise ManifestError("clone_base must be a non-empty string")
    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        raise ManifestError("modules must be a non-empty list")

    seen: set[str] = set()
    for index, module in enumerate(modules):
        if not isinstance(module, dict):
            raise ManifestError(f"modules[{index}] must be an object")
        for key in REQUIRED_MODULE_KEYS:
            if key not in module:
                raise ManifestError(f"modules[{index}] missing {key}")
        module_id = module["id"]
        if not isinstance(module_id, str) or not module_id:
            raise ManifestError(f"modules[{index}].id must be a non-empty string")
        if module_id in seen:
            raise ManifestError(f"duplicate module id: {module_id}")
        seen.add(module_id)
        if not isinstance(module["repo"], str) or not module["repo"]:
            raise ManifestError(f"{module_id}.repo must be a non-empty string")
        if not isinstance(module["branch"], str) or not module["branch"]:
            raise ManifestError(f"{module_id}.branch must be a non-empty string")
        if not isinstance(module["enabled"], bool):
            raise ManifestError(f"{module_id}.enabled must be a boolean")
        depends_on = module["depends_on"]
        if not isinstance(depends_on, list) or any(not isinstance(item, str) for item in depends_on):
            raise ManifestError(f"{module_id}.depends_on must be a list of strings")
        clone = module.get("clone", {})
        if clone is None:
            clone = {}
        if not isinstance(clone, dict):
            raise ManifestError(f"{module_id}.clone must be an object")
        if "depth" in clone and (not isinstance(clone["depth"], int) or clone["depth"] < 1):
            raise ManifestError(f"{module_id}.clone.depth must be a positive integer")
        steps = module["steps"]
        if not isinstance(steps, list):
            raise ManifestError(f"{module_id}.steps must be a list")
        for step_index, step in enumerate(steps):
            _validate_step(module_id, step_index, step)
        if module.get("optional") and not module.get("enable_env"):
            raise ManifestError(f"{module_id} is optional and requires enable_env")

    for module in modules:
        for dependency in module["depends_on"]:
            if dependency not in seen:
                raise ManifestError(f"{module['id']} depends on unknown module {dependency}")
            if dependency == module["id"]:
                raise ManifestError(f"{module['id']} cannot depend on itself")

    topological_order(modules)


def _validate_step(module_id: str, step_index: int, step: Any) -> None:
    if not isinstance(step, dict):
        raise ManifestError(f"{module_id}.steps[{step_index}] must be an object")
    action = step.get("action")
    if action not in ALLOWED_ACTIONS:
        raise ManifestError(f"{module_id}.steps[{step_index}] has unknown action {action!r}")
    if action in {"poetry_run", "docker_build", "command"}:
        argv = step.get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(item, str) for item in argv):
            raise ManifestError(f"{module_id}.steps[{step_index}].argv must be a non-empty string list")
    if action == "poetry_install":
        if step.get("only") not in {None, "main"}:
            raise ManifestError(f"{module_id}.steps[{step_index}].only must be main when set")
    if action == "ensure_python_module":
        if not isinstance(step.get("module"), str) or not isinstance(step.get("pip_package"), str):
            raise ManifestError(
                f"{module_id}.steps[{step_index}] ensure_python_module requires module and pip_package"
            )


def module_map(modules: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {module["id"]: module for module in modules}


def topological_order(modules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    remaining = {module["id"]: set(module["depends_on"]) for module in modules}
    ordered_ids: list[str] = []
    declared = [module["id"] for module in modules]
    while remaining:
        ready = [module_id for module_id in declared if module_id in remaining and not remaining[module_id]]
        if not ready:
            cycle = ", ".join(sorted(remaining))
            raise ManifestError(f"dependency cycle involving: {cycle}")
        for module_id in ready:
            ordered_ids.append(module_id)
            del remaining[module_id]
            for deps in remaining.values():
                deps.discard(module_id)
    lookup = module_map(modules)
    return [lookup[module_id] for module_id in ordered_ids]


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def select_modules(
    manifest: dict[str, Any],
    only: list[str] | None = None,
    skip: list[str] | None = None,
    environ: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    env = environ if environ is not None else os.environ
    modules = manifest["modules"]
    lookup = module_map(modules)
    requested = list(only or [])
    requested.extend(_split_csv(env.get("OPENCRS_MODULES")))
    skipped = set(skip or [])
    skipped.update(_split_csv(env.get("OPENCRS_SKIP_MODULES")))

    unknown = [module_id for module_id in requested + list(skipped) if module_id not in lookup]
    if unknown:
        raise ManifestError(f"unknown module ids: {', '.join(unknown)}")

    selected_ids: set[str] = set()
    skipped_records: list[dict[str, Any]] = []

    def mark_skip(module: dict[str, Any], reason: str) -> None:
        skipped_records.append({"id": module["id"], "status": "SKIP", "detail": reason})

    candidates = requested if requested else [module["id"] for module in modules]
    pending = list(candidates)
    while pending:
        module_id = pending.pop(0)
        if module_id in selected_ids:
            continue
        module = lookup[module_id]
        selected_ids.add(module_id)
        for dependency in module["depends_on"]:
            if dependency not in selected_ids:
                pending.append(dependency)

    enabled: list[dict[str, Any]] = []
    skipped_ids: set[str] = set()
    for module in topological_order(modules):
        module_id = module["id"]
        if module_id not in selected_ids:
            continue
        if module_id in skipped:
            mark_skip(module, "disabled by skip list")
            skipped_ids.add(module_id)
            continue
        if not module["enabled"]:
            mark_skip(module, "disabled in manifest")
            skipped_ids.add(module_id)
            continue
        if module.get("optional"):
            flag = module["enable_env"]
            flag_value = env.get(flag, "")
            if flag_value.strip().lower() not in {"1", "true", "yes", "on"}:
                mark_skip(module, f"{flag} is not enabled")
                skipped_ids.add(module_id)
                continue
        blocked = [dependency for dependency in module["depends_on"] if dependency in skipped_ids]
        if blocked:
            mark_skip(module, f"dependency skipped: {', '.join(blocked)}")
            skipped_ids.add(module_id)
            continue
        enabled.append(module)

    skipped_records.sort(key=lambda item: [module["id"] for module in modules].index(item["id"]))
    return enabled, skipped_records
