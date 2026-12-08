from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from tests._bootstrap import ROOT
from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.jobs import load_job
from game_visual_forge.processing.mesh import (
    ingest_mesh_source,
    normalize_mesh,
    plan_mesh_request,
    preflight_mesh_environment,
    route_mesh_command,
)
from game_visual_forge.quality.mesh import record_mesh_review, validate_and_publish_mesh


def _load_blender_module():
    script_path = ROOT / "skills" / "forge-3d-asset" / "scripts" / "blender_normalize.py"
    spec = importlib.util.spec_from_file_location("forge_blender_normalize", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _box_tris(xmin: float, xmax: float, ymin: float, ymax: float, zmin: float, zmax: float):
    v = [
        (xmin, ymin, zmin),
        (xmax, ymin, zmin),
        (xmax, ymax, zmin),
        (xmin, ymax, zmin),
        (xmin, ymin, zmax),
        (xmax, ymin, zmax),
        (xmax, ymax, zmax),
        (xmin, ymax, zmax),
    ]
    quads = [
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    ]
    tris = []
    for a, b, c, d in quads:
        tris.append((v[a], v[b], v[c]))
        tris.append((v[a], v[c], v[d]))
    return tris


def _tpose_humanoid(z_offset: float = 0.0, *, fused_legs: bool = False):
    tris = []
    if fused_legs:
        tris.extend(_box_tris(-0.20, 0.20, -0.10, 0.10, 0.0 + z_offset, 0.80 + z_offset))
    else:
        tris.extend(_box_tris(-0.20, -0.05, -0.10, 0.10, 0.0 + z_offset, 0.80 + z_offset))
        tris.extend(_box_tris(0.05, 0.20, -0.10, 0.10, 0.0 + z_offset, 0.80 + z_offset))
    # Torso & head
    tris.extend(_box_tris(-0.25, 0.25, -0.12, 0.12, 0.80 + z_offset, 1.45 + z_offset))
    tris.extend(_box_tris(-0.12, 0.12, -0.12, 0.12, 1.45 + z_offset, 1.75 + z_offset))
    # T-pose arms
    tris.extend(_box_tris(-0.85, -0.25, -0.06, 0.06, 1.30 + z_offset, 1.42 + z_offset))
    tris.extend(_box_tris(0.25, 0.85, -0.06, 0.06, 1.30 + z_offset, 1.42 + z_offset))
    return tris


def _by_id(checks):
    return {item["id"]: item for item in checks}


class MeshBlenderScriptLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_blender_module()

    def test_tpose_humanoid_passes_all_pose_checks(self) -> None:
        checks = _by_id(self.mod.evaluate_pose(_tpose_humanoid(), {"pose_mode": "t-pose", "humanoid_rig_check": True}))
        for check_id in ("feet_grounded", "wingspan_ratio", "bilateral_symmetry_x", "leg_separation", "arm_torso_separation"):
            self.assertTrue(checks[check_id]["passed"], f"{check_id} failed: {checks[check_id]}")

    def test_armpit_webbing_fails_arm_torso_separation(self) -> None:
        tris = _tpose_humanoid()
        tris.extend(_box_tris(-0.85, 0.85, -0.05, 0.05, 0.90, 1.42))
        checks = _by_id(self.mod.evaluate_pose(tris, {"pose_mode": "t-pose", "humanoid_rig_check": True}))
        self.assertFalse(checks["arm_torso_separation"]["passed"])

    def test_fused_legs_fail_unless_robed_skirt_allowed(self) -> None:
        tris = _tpose_humanoid(fused_legs=True)
        strict = _by_id(self.mod.evaluate_pose(tris, {"pose_mode": "t-pose", "humanoid_rig_check": True}))
        self.assertFalse(strict["leg_separation"]["passed"])

        robed = _by_id(
            self.mod.evaluate_pose(
                tris,
                {"pose_mode": "t-pose", "humanoid_rig_check": True, "allow_robed_skirt": True},
            )
        )
        self.assertFalse(robed["leg_separation"]["enabled"])
        self.assertTrue(robed["leg_separation"]["passed"])

    def test_apose_humanoid_passes(self) -> None:
        tris = []
        tris.extend(_box_tris(-0.20, -0.05, -0.10, 0.10, 0.0, 0.80))
        tris.extend(_box_tris(0.05, 0.20, -0.10, 0.10, 0.0, 0.80))
        tris.extend(_box_tris(-0.25, 0.25, -0.12, 0.12, 0.80, 1.45))
        tris.extend(_box_tris(-0.12, 0.12, -0.12, 0.12, 1.45, 1.75))
        tris.extend(_box_tris(-0.55, -0.40, -0.06, 0.06, 0.85, 1.40))
        tris.extend(_box_tris(0.40, 0.55, -0.06, 0.06, 0.85, 1.40))
        checks = _by_id(self.mod.evaluate_pose(tris, {"pose_mode": "a-pose", "humanoid_rig_check": True}))
        for check_id in ("feet_grounded", "wingspan_ratio", "bilateral_symmetry_x", "leg_separation", "arm_torso_separation"):
            self.assertTrue(checks[check_id]["passed"], f"{check_id} failed: {checks[check_id]}")

    def test_ungrounded_feet_and_asymmetry_fail(self) -> None:
        floating = _tpose_humanoid(z_offset=0.05)
        checks_float = _by_id(self.mod.evaluate_pose(floating, {"pose_mode": "t-pose"}))
        self.assertFalse(checks_float["feet_grounded"]["passed"])

        asym = _tpose_humanoid()
        asym.extend(_box_tris(0.30, 0.85, -0.25, 0.25, 0.80, 1.45))
        checks_asym = _by_id(self.mod.evaluate_pose(asym, {"pose_mode": "t-pose"}))
        self.assertFalse(checks_asym["bilateral_symmetry_x"]["passed"])

    @unittest.skipUnless(os.environ.get("FORGE_BLENDER_EXECUTABLE"), "FORGE_BLENDER_EXECUTABLE not set")
    def test_headless_blender_cli_smoke(self) -> None:
        blender_exe = Path(os.environ["FORGE_BLENDER_EXECUTABLE"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Copy skills/forge-3d-asset/scripts/blender_normalize.py into temp repo layout
            script_dest = root / "skills" / "forge-3d-asset" / "scripts" / "blender_normalize.py"
            script_dest.parent.mkdir(parents=True, exist_ok=True)
            script_dest.write_text(
                (ROOT / "skills" / "forge-3d-asset" / "scripts" / "blender_normalize.py").read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            # Synthetic off-center 2m cube OBJ
            obj_path = root / "cube.obj"
            obj_path.write_text(
                "\n".join(
                    [
                        "v 1.0 1.0 2.0",
                        "v 3.0 1.0 2.0",
                        "v 3.0 3.0 2.0",
                        "v 1.0 3.0 2.0",
                        "v 1.0 1.0 4.0",
                        "v 3.0 1.0 4.0",
                        "v 3.0 3.0 4.0",
                        "v 1.0 3.0 4.0",
                        "f 1 4 3 2",
                        "f 5 6 7 8",
                        "f 1 2 6 5",
                        "f 2 3 7 6",
                        "f 3 4 8 7",
                        "f 4 1 5 8",
                    ]
                ),
                encoding="utf-8",
            )

            work = root / "outputs" / "crate"
            work.mkdir(parents=True, exist_ok=True)
            req_path = work / "request.json"
            preflight_path = work / "preflight.json"
            decision_path = work / "decision.json"
            raw_path = work / "raw-mesh.json"
            state_path = work / "job-state.json"
            checks_path = work / "checks.json"
            review_path = work / "review.json"
            final_dir = root / "final" / "crate"

            dump_json(
                req_path,
                {
                    "schema_version": 1,
                    "asset_id": "crate-prop",
                    "category": "prop",
                    "prompt": "wooden crate",
                    "source_policy": "existing-file",
                    "target_height_m": 1.0,
                },
            )
            plan_mesh_request(req_path, work, now="2026-12-08T00:00:00Z")
            preflight_mesh_environment(None, blender_executable=blender_exe, out_path=preflight_path, env={})
            route_mesh_command(req_path, preflight_path, out_path=decision_path, state_path=state_path, now="2026-12-08T00:00:05Z")
            ingest_mesh_source(req_path, decision_path, obj_path, repo_root=root, out_path=raw_path, state_path=state_path, now="2026-12-08T00:00:10Z")

            norm_result = normalize_mesh(
                req_path,
                raw_path,
                mode="cli",
                blender_executable=blender_exe,
                repo_root=root,
                out_dir=work,
                state_path=state_path,
                now="2026-12-08T00:01:00Z",
            )
            self.assertEqual(norm_result["status"], "passed", norm_result)
            report = load_json(Path(norm_result["normalize_report_path"]))
            self.assertAlmostEqual(report["metrics"]["actual_height_m"], 1.0, places=3)
            self.assertTrue(all(abs(v) <= 0.002 for v in report["metrics"]["pivot_offset_m"]))
            for view in ("front", "side", "back", "top"):
                self.assertTrue((work / report["renders"][view]["path"]).is_file())
            self.assertEqual({e["format"] for e in report["exports"]}, {"glb", "fbx"})

            dump_json(
                checks_path,
                {
                    "silhouette_and_proportions": True,
                    "pbr_texture_cleanliness": True,
                    "origin_and_facing_alignment": True,
                },
            )
            record_mesh_review(
                req_path,
                raw_path,
                Path(norm_result["normalize_report_path"]),
                checks_path,
                repo_root=root,
                out_path=review_path,
                now="2026-12-08T00:01:30Z",
            )
            published = validate_and_publish_mesh(
                req_path,
                raw_path,
                Path(norm_result["normalize_report_path"]),
                review_path,
                repo_root=root,
                final_dir=final_dir,
                state_path=state_path,
                now="2026-12-08T00:02:00Z",
            )
            self.assertEqual(published["status"], "completed")
            self.assertIs(load_job(state_path).status, JobStatus.COMPLETED)
            self.assertTrue((final_dir / "unity-mesh-manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
