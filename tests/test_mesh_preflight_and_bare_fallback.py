from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._bootstrap import ROOT  # noqa: F401
from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.serialization import dump_json
from game_visual_forge.jobs import load_job
from game_visual_forge.processing.mesh import (
    create_mesh_handoff,
    plan_mesh_request,
    preflight_mesh_environment,
)


class MeshPreflightAndBareFallbackTests(unittest.TestCase):
    def test_bare_preflight_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            caps = Path(tmp) / "caps.json"
            caps.write_text("{}", encoding="utf-8")
            report = preflight_mesh_environment(
                caps,
                env={},
                which=lambda _name: None,
                glob_fn=lambda _pat: [],
            )
            self.assertEqual(report["tier"], "tier4_bare")
            self.assertEqual(report["api_keys_present"], {"meshy": False, "tripo": False})
            self.assertFalse(report["blender_cli"]["supported"])

            secret_val = "msy_super_secret_token_value"
            report_with_key = preflight_mesh_environment(
                caps,
                env={"MESHY_API_KEY": secret_val},
                which=lambda _name: None,
                glob_fn=lambda _pat: [],
            )
            self.assertEqual(report_with_key["tier"], "tier3_unprocessed_3d")
            self.assertEqual(report_with_key["api_keys_present"], {"meshy": True, "tripo": False})
            self.assertNotIn(secret_val, json.dumps(report_with_key))

    def test_preflight_discovers_supported_and_unsupported_blender(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_blender = tmp_dir / "blender.exe"
            fake_blender.write_text("stub", encoding="utf-8")
            caps = tmp_dir / "caps.json"
            caps.write_text("{}", encoding="utf-8")

            def fake_run_old(cmd, **_kwargs):
                return subprocess.CompletedProcess(cmd, 0, stdout="Blender 3.5.1\n", stderr="")

            old_report = preflight_mesh_environment(
                caps,
                env={},
                which=lambda name: str(fake_blender) if name == "blender" else None,
                glob_fn=lambda _pat: [],
                runner=fake_run_old,
            )
            self.assertEqual(old_report["tier"], "tier4_bare")
            self.assertEqual(old_report["blender_cli"]["version"], "3.5.1")
            self.assertFalse(old_report["blender_cli"]["supported"])

            def fake_run_new(cmd, **_kwargs):
                return subprocess.CompletedProcess(cmd, 0, stdout="Blender 4.2.3\n", stderr="")

            new_report = preflight_mesh_environment(
                caps,
                env={},
                which=lambda name: str(fake_blender) if name == "blender" else None,
                glob_fn=lambda _pat: [],
                runner=fake_run_new,
            )
            self.assertEqual(new_report["tier"], "tier2_headless_cli")
            self.assertEqual(new_report["blender_cli"]["version"], "4.2.3")
            self.assertTrue(new_report["blender_cli"]["supported"])

    def test_handoff_writes_offline_bundle_and_sets_needs_user_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            req_path = work / "request.json"
            preflight_path = work / "preflight.json"
            concept_path = work / "concept.png"
            concept_path.write_bytes(b"png-stub")
            out_dir = work / "out"

            dump_json(
                req_path,
                {
                    "schema_version": 1,
                    "asset_id": "forest-lantern",
                    "category": "prop",
                    "prompt": "mossy iron forest lantern",
                },
            )
            plan_mesh_request(req_path, out_dir, now="2026-12-08T00:00:00Z")
            preflight_mesh_environment(
                None,
                out_path=preflight_path,
                env={},
                which=lambda _n: None,
                glob_fn=lambda _p: [],
            )

            result = create_mesh_handoff(
                req_path,
                preflight_path,
                concept_image=concept_path,
                repo_root=ROOT,
                out_dir=out_dir,
                state_path=out_dir / "job-state.json",
                now="2026-12-08T00:01:00Z",
            )
            handoff_dir = Path(result["handoff_dir"])
            self.assertTrue((handoff_dir / "blender_normalize.py").is_file())
            self.assertTrue((handoff_dir / "normalize-config.json").is_file())
            self.assertTrue((handoff_dir / "prompt-package.json").is_file())
            self.assertTrue((handoff_dir / "HANDOFF.md").is_file())
            self.assertTrue((handoff_dir / "concept-image.png").is_file())
            self.assertIs(load_job(out_dir / "job-state.json").status, JobStatus.NEEDS_USER_ACTION)


if __name__ == "__main__":
    unittest.main()
