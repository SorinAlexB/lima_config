from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from opencrs_lima.manifest import ManifestError, load_manifest, select_modules, topological_order


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "modules.json"


class ManifestTests(unittest.TestCase):
    def test_live_manifest_loads(self) -> None:
        manifest = load_manifest(MANIFEST)
        ids = [module["id"] for module in manifest["modules"]]
        self.assertEqual(
            ids,
            [
                "commons",
                "zeratool_lib",
                "dataset",
                "attack_surface_approximation",
                "vulnerability_detection",
                "vulnerability_analytics",
                "automatic_exploit_generation",
                "signature_generation",
                "vm_tracers",
                "network_listener",
                "nist_c_test_suite",
                "opencrs_dataset",
            ],
        )
        branches = {module["id"]: module["branch"] for module in manifest["modules"]}
        self.assertEqual(branches["vulnerability_analytics"], "master")
        self.assertEqual(branches["zeratool_lib"], "master")
        self.assertEqual(branches["signature_generation"], "master")
        self.assertEqual(branches["commons"], "main")
        commons = next(module for module in manifest["modules"] if module["id"] == "commons")
        docker_steps = [step for step in commons["steps"] if step["action"] == "docker_build"]
        self.assertEqual(len(docker_steps), 3)
        for step in docker_steps:
            self.assertEqual(step["workdir"], "module")
            self.assertTrue(any(item.startswith("commons/") for item in step["argv"]))
        actions = {
            step["action"]
            for module in manifest["modules"]
            for step in module["steps"]
        }
        self.assertEqual(actions, {"command", "docker_build", "docker_compose_build", "make"})
        poetry_commands = [
            step["argv"]
            for module in manifest["modules"]
            for step in module["steps"]
            if step["action"] == "command" and "poetry" in step["argv"]
        ]
        self.assertTrue(poetry_commands)
        for argv in poetry_commands:
            self.assertEqual(argv[:4], ["uvx", "--from", "poetry==1.8.5", "poetry"])
        grpc_packages = [
            item
            for module in manifest["modules"]
            for step in module["steps"]
            for item in step.get("argv", [])
            if item.startswith("grpcio-tools")
        ]
        self.assertEqual(grpc_packages, ["grpcio-tools==1.54.2"])
        aeg = next(module for module in manifest["modules"] if module["id"] == "automatic_exploit_generation")
        grpc_install = next(
            step["argv"]
            for step in aeg["steps"]
            if step["action"] == "command" and "grpcio-tools==1.54.2" in step["argv"]
        )
        self.assertIn("setuptools<81", grpc_install)

    def test_dependency_order_places_helpers_first(self) -> None:
        manifest = load_manifest(MANIFEST)
        ordered = [module["id"] for module in topological_order(manifest["modules"])]
        self.assertLess(ordered.index("commons"), ordered.index("dataset"))
        self.assertLess(ordered.index("commons"), ordered.index("vulnerability_analytics"))
        self.assertLess(ordered.index("zeratool_lib"), ordered.index("automatic_exploit_generation"))
        self.assertLess(ordered.index("zeratool_lib"), ordered.index("vulnerability_analytics"))

    def test_optional_dataset_skipped_by_default(self) -> None:
        manifest = load_manifest(MANIFEST)
        enabled, skipped = select_modules(manifest, environ={})
        enabled_ids = [module["id"] for module in enabled]
        skipped_ids = [item["id"] for item in skipped]
        self.assertNotIn("opencrs_dataset", enabled_ids)
        self.assertIn("opencrs_dataset", skipped_ids)

    def test_optional_dataset_enabled_by_env(self) -> None:
        manifest = load_manifest(MANIFEST)
        enabled, skipped = select_modules(manifest, environ={"OPENCRS_INCLUDE_DATASET": "1"})
        self.assertIn("opencrs_dataset", [module["id"] for module in enabled])
        self.assertNotIn("opencrs_dataset", [item["id"] for item in skipped])

    def test_module_selection_includes_dependencies(self) -> None:
        manifest = load_manifest(MANIFEST)
        enabled, _skipped = select_modules(manifest, only=["dataset"], environ={})
        self.assertEqual([module["id"] for module in enabled], ["commons", "dataset"])

    def test_skip_list_disables_module(self) -> None:
        manifest = load_manifest(MANIFEST)
        enabled, skipped = select_modules(manifest, skip=["vm_tracers"], environ={})
        self.assertNotIn("vm_tracers", [module["id"] for module in enabled])
        self.assertIn("vm_tracers", [item["id"] for item in skipped])

    def test_cycle_is_rejected(self) -> None:
        payload = {
            "clone_base": "https://example.invalid",
            "modules": [
                {
                    "id": "a",
                    "repo": "a",
                    "branch": "main",
                    "depends_on": ["b"],
                    "enabled": True,
                    "steps": [],
                },
                {
                    "id": "b",
                    "repo": "b",
                    "branch": "main",
                    "depends_on": ["a"],
                    "enabled": True,
                    "steps": [],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "modules.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ManifestError):
                load_manifest(path)

    def test_unknown_module_selection_fails(self) -> None:
        manifest = load_manifest(MANIFEST)
        with self.assertRaises(ManifestError):
            select_modules(manifest, only=["missing"], environ={})


if __name__ == "__main__":
    unittest.main()
