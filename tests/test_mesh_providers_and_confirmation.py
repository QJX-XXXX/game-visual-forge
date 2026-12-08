from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests._bootstrap import ROOT  # noqa: F401
from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import load_job
from game_visual_forge.processing.mesh import (
    plan_mesh_request,
    preflight_mesh_environment,
    route_mesh_command,
)
from game_visual_forge.providers.mesh import (
    confirm_mesh_attempt,
    consume_mcp_confirmation,
    prepare_mesh_attempt,
    record_mcp_job,
)


class MeshProvidersAndConfirmationTests(unittest.TestCase):
    def _setup_mcp_flow(self, root: Path):
        work = root / "outputs" / "sword"
        work.mkdir(parents=True, exist_ok=True)
        req_path = work / "request.json"
        caps_path = work / "caps.json"
        preflight_path = work / "preflight.json"
        decision_path = work / "decision.json"
        state_path = work / "job-state.json"

        dump_json(
            req_path,
            {
                "schema_version": 1,
                "asset_id": "runic-sword",
                "category": "prop",
                "prompt": "ornate runic steel sword",
            },
        )
        dump_json(caps_path, {"blender_mcp": True})
        plan_mesh_request(req_path, work, now="2026-12-08T00:00:00Z")
        preflight_mesh_environment(
            caps_path,
            out_path=preflight_path,
            env={},
            which=lambda _n: None,
            glob_fn=lambda _p: [],
        )
        route_mesh_command(
            req_path,
            preflight_path,
            out_path=decision_path,
            state_path=state_path,
            now="2026-12-08T00:00:10Z",
        )
        return work, req_path, decision_path, state_path

    def test_confirmation_is_one_time_and_unknown_status_blocks_resubmit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work, req_path, decision_path, state_path = self._setup_mcp_flow(root)
            attempt_path = work / "attempt.json"
            quote_path = work / "quote.json"
            conf_path = work / "confirmation.json"

            prepare_mesh_attempt(
                req_path,
                decision_path,
                attempt_path,
                repo_root=root,
                now="2026-12-08T00:00:20Z",
                state_path=state_path,
            )
            self.assertIs(load_job(state_path).status, JobStatus.AWAITING_CONFIRMATION)

            dump_json(
                quote_path,
                {
                    "schema_version": 1,
                    "provider": "meshy",
                    "amount": "20",
                    "currency": "credits",
                    "amount_unknown_acknowledged": False,
                    "notice": "Meshy standard generation costs 20 credits",
                },
            )
            confirm_mesh_attempt(
                attempt_path,
                quote_path,
                conf_path,
                now="2026-12-08T00:00:30Z",
                state_path=state_path,
            )
            self.assertIs(load_job(state_path).status, JobStatus.READY)

            gate = consume_mcp_confirmation(
                attempt_path,
                conf_path,
                now="2026-12-08T00:00:40Z",
                state_path=state_path,
            )
            self.assertTrue(gate["proceed"])
            self.assertEqual(gate["host_tool"], "blender-mcp:generate_3d")
            self.assertIs(load_job(state_path).status, JobStatus.SUBMITTING)

            # Record unknown timeout first
            record_mcp_job(
                attempt_path,
                status="unknown",
                external_job_id="meshy-job-99",
                repo_root=root,
                now="2026-12-08T00:01:00Z",
                state_path=state_path,
            )
            self.assertIs(load_job(state_path).status, JobStatus.SUBMISSION_UNKNOWN)

            # Second consume must fail as CONFIRMATION_STALE and surface external_job_id
            with self.assertRaises(ForgeError) as err:
                consume_mcp_confirmation(
                    attempt_path,
                    conf_path,
                    now="2026-12-08T00:01:10Z",
                    state_path=state_path,
                )
            self.assertIs(err.exception.code, ErrorCode.CONFIRMATION_STALE)
            self.assertEqual(err.exception.context["external_job_id"], "meshy-job-99")

            # Resume polling same job and complete with downloaded mesh
            glb_src = root / "generated.glb"
            glb_src.write_bytes(b"glTF-dummy-payload")
            completed = record_mcp_job(
                attempt_path,
                status="completed",
                external_job_id="meshy-job-99",
                downloaded_mesh=glb_src,
                repo_root=root,
                now="2026-12-08T00:02:00Z",
                state_path=state_path,
            )
            self.assertEqual(completed["attempt"]["status"], "completed")
            self.assertEqual(completed["raw_mesh"]["origin"], "mcp-host")
            self.assertIs(load_job(state_path).status, JobStatus.RUNNING)

            # Re-recording completed for a different external_job_id is rejected
            with self.assertRaises(ForgeError) as mismatch:
                record_mcp_job(
                    attempt_path,
                    status="completed",
                    external_job_id="meshy-job-other",
                    downloaded_mesh=glb_src,
                    repo_root=root,
                    now="2026-12-08T00:02:10Z",
                    state_path=state_path,
                )
            self.assertIs(mismatch.exception.code, ErrorCode.INVALID_REQUEST)
            self.assertEqual(load_json(conf_path)["consumed_at"], "2026-12-08T00:00:40Z")


if __name__ == "__main__":
    unittest.main()
