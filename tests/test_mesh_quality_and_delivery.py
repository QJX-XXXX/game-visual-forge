from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests._bootstrap import ROOT
from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.mesh import MeshRequest, RawMeshRecord
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import load_job
from game_visual_forge.processing.images import sha256_file
from game_visual_forge.processing.mesh import ingest_mesh_source, plan_mesh_request, preflight_mesh_environment, route_mesh_command
from game_visual_forge.quality.mesh import assess_mesh_normalization, record_mesh_review, validate_and_publish_mesh


class MeshQualityAndDeliveryTests(unittest.TestCase):
    def _write_fake_normalized_bundle(self, out_dir: Path, *, raw_sha: str, tris: int = 1200, pose_ok: bool = True) -> dict:
        (out_dir / "exports").mkdir(parents=True, exist_ok=True)
        (out_dir / "renders").mkdir(parents=True, exist_ok=True)
        glb = out_dir / "exports" / "hero.glb"
        fbx = out_dir / "exports" / "hero.fbx"
        glb.write_bytes(b"glb-data")
        fbx.write_bytes(b"fbx-data")
        renders = {}
        for view in ("front", "side", "back", "top"):
            png = out_dir / "renders" / f"{view}.png"
            png.write_bytes(f"png-{view}".encode("utf-8"))
            renders[view] = {"path": f"renders/{view}.png", "sha256": sha256_file(png)}
        return {
            "schema_version": 1,
            "status": "ok",
            "asset_id": "hero",
            "category": "character",
            "input_sha256": raw_sha,
            "metrics": {
                "visual_tris": tris,
                "actual_height_m": 1.75,
                "bbox_m": [1.6, 0.4, 1.75],
                "pivot_offset_m": [0.0, 0.0, 0.0],
                "scale_applied": True,
                "rotation_applied": True,
                "missing_textures": 0,
                "non_manifold_edges": 0,
                "zero_area_faces": 0,
            },
            "collider_object_name": None,
            "pose_checks": [
                {"id": "feet_grounded", "enabled": True, "passed": True},
                {"id": "wingspan_ratio", "enabled": True, "passed": True},
                {"id": "bilateral_symmetry_x", "enabled": True, "passed": True},
                {"id": "leg_separation", "enabled": True, "passed": True},
                {"id": "arm_torso_separation", "enabled": True, "passed": pose_ok},
            ],
            "exports": [
                {"format": "glb", "path": "exports/hero.glb", "sha256": sha256_file(glb)},
                {"format": "fbx", "path": "exports/hero.fbx", "sha256": sha256_file(fbx)},
            ],
            "textures": [],
            "renders": renders,
            "review_sheet": None,
            "warnings": [],
        }

    def test_hard_gates_and_publish_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "outputs" / "hero"
            work.mkdir(parents=True, exist_ok=True)
            req_path = work / "request.json"
            raw_glb = root / "hero_in.glb"
            raw_glb.write_bytes(b"raw-hero")
            preflight_path = work / "preflight.json"
            decision_path = work / "decision.json"
            raw_record_path = work / "raw-mesh.json"
            state_path = work / "job-state.json"
            norm_report_path = work / "normalize-report.json"
            checks_path = work / "checks.json"
            review_path = work / "review.json"
            final_dir = root / "final" / "hero"

            dump_json(
                req_path,
                {
                    "schema_version": 1,
                    "asset_id": "hero",
                    "category": "character",
                    "prompt": "stylized ranger",
                    "source_policy": "existing-file",
                    "character_spec": {"pose_mode": "a-pose"},
                },
            )
            plan_mesh_request(req_path, work, now="2026-12-08T00:00:00Z")
            preflight_mesh_environment(
                None,
                out_path=preflight_path,
                env={},
                which=lambda _n: None,
                glob_fn=lambda _p: [],
            )
            # Force tier1 capabilities for existing-file route
            dump_json(
                preflight_path,
                {
                    "schema_version": 1,
                    "tier": "tier1_live_mcp",
                    "host": {"blender_mcp": True, "unity_mcp": False, "meshy_mcp": False, "tripo_mcp": False, "native_image": []},
                    "blender_cli": {"path": None, "version": None, "supported": False},
                    "api_keys_present": {"meshy": False, "tripo": False},
                    "missing": [],
                    "guidance": "ok",
                },
            )
            route_mesh_command(req_path, preflight_path, out_path=decision_path, state_path=state_path, now="2026-12-08T00:00:05Z")
            raw_dict = ingest_mesh_source(
                req_path,
                decision_path,
                raw_glb,
                repo_root=root,
                out_path=raw_record_path,
                state_path=state_path,
                now="2026-12-08T00:00:10Z",
            )
            req = load_json(req_path, MeshRequest.from_dict)
            raw_rec = RawMeshRecord.from_dict(raw_dict)

            bad_report = self._write_fake_normalized_bundle(work, raw_sha=raw_rec.sha256, tris=20000, pose_ok=False)
            assessed_bad = assess_mesh_normalization(req, raw_rec, bad_report, repo_root=root, out_dir=work)
            self.assertEqual(assessed_bad["status"], "failed")
            self.assertIn("poly_budget", assessed_bad["failed_gates"])
            self.assertIn("character_pose_gates", assessed_bad["failed_gates"])

            good_report = self._write_fake_normalized_bundle(work, raw_sha=raw_rec.sha256, tris=12000, pose_ok=True)
            dump_json(norm_report_path, good_report)
            assessed_good = assess_mesh_normalization(req, raw_rec, good_report, repo_root=root, out_dir=work)
            self.assertEqual(assessed_good["status"], "passed")

            # Advance state to VERIFYING as normalize would
            from game_visual_forge.jobs import save_job, transition_job
            save_job(state_path, transition_job(load_job(state_path), JobStatus.VERIFYING, now="2026-12-08T00:01:00Z"))

            # Incomplete checks must fail record-review
            dump_json(checks_path, {"silhouette_and_proportions": True})
            with self.assertRaises(ForgeError) as err:
                record_mesh_review(
                    req_path,
                    raw_record_path,
                    norm_report_path,
                    checks_path,
                    repo_root=root,
                    out_path=review_path,
                    now="2026-12-08T00:01:10Z",
                )
            self.assertIs(err.exception.code, ErrorCode.QUALITY_FAILED)

            dump_json(
                checks_path,
                {
                    "silhouette_and_proportions": True,
                    "pbr_texture_cleanliness": True,
                    "origin_and_facing_alignment": True,
                    "armpit_and_crotch_clearance": True,
                    "extremity_integrity": True,
                    "rig_pose_compliance": True,
                },
            )
            record_mesh_review(
                req_path,
                raw_record_path,
                norm_report_path,
                checks_path,
                repo_root=root,
                out_path=review_path,
                now="2026-12-08T00:01:20Z",
            )
            published = validate_and_publish_mesh(
                req_path,
                raw_record_path,
                norm_report_path,
                review_path,
                repo_root=root,
                final_dir=final_dir,
                state_path=state_path,
                now="2026-12-08T00:02:00Z",
            )
            self.assertEqual(published["status"], "completed")
            self.assertIs(load_job(state_path).status, JobStatus.COMPLETED)
            self.assertTrue((final_dir / "hero.glb").is_file())
            self.assertTrue((final_dir / "hero.fbx").is_file())
            self.assertTrue((final_dir / "unity-mesh-manifest.json").is_file())
            self.assertTrue(published["unity_manifest"]["humanoid_rig_ready"])

    def test_mesh_cli_help_lists_commands(self) -> None:
        launcher = ROOT / "skills" / "forge-3d-asset" / "scripts" / "run.py"
        mesh_help = subprocess.run([sys.executable, str(launcher), "mesh", "--help"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(mesh_help.returncode, 0, mesh_help.stderr)
        for cmd in ("preflight", "plan", "route", "handoff", "ingest", "normalize", "record-review", "validate", "provider"):
            self.assertIn(cmd, mesh_help.stdout)

        provider_help = subprocess.run([sys.executable, str(launcher), "mesh", "provider", "--help"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(provider_help.returncode, 0, provider_help.stderr)
        for cmd in ("prepare", "confirm", "consume-mcp-confirmation", "record-mcp-job", "show"):
            self.assertIn(cmd, provider_help.stdout)


if __name__ == "__main__":
    unittest.main()
