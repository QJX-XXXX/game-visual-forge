from __future__ import annotations

import unittest

from tests._bootstrap import ROOT  # noqa: F401
from game_visual_forge.contracts.mesh import (
    CharacterPoseSpec,
    ColliderMode,
    MeshAttempt,
    MeshCategory,
    MeshConfirmation,
    MeshCostQuote,
    MeshHostTool,
    MeshPreflightReport,
    MeshRequest,
    PoseMode,
    TargetEngine,
)
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import fingerprint_request
from game_visual_forge.routing.mesh import build_mesh_prompt_package, route_mesh


class MeshContractsAndRoutingTests(unittest.TestCase):
    def _character_request(self) -> MeshRequest:
        return MeshRequest.from_dict(
            {
                "asset_id": "knight-hero",
                "category": "character",
                "prompt": "stylized medieval knight in steel plate",
                "character_spec": {"pose_mode": "t-pose"},
            }
        )

    def _prop_request(self) -> MeshRequest:
        return MeshRequest.from_dict(
            {
                "asset_id": "wooden-chest",
                "category": "prop",
                "prompt": "iron-bound wooden treasure chest",
            }
        )

    def test_category_defaults_and_validation(self) -> None:
        char_req = self._character_request()
        self.assertEqual(char_req.target_height_m, 1.75)
        self.assertEqual(char_req.poly_budget_tris, 15000)
        self.assertIs(char_req.collider_mode, ColliderMode.NONE)
        self.assertEqual(char_req.export_formats, ("glb", "fbx"))
        self.assertIs(char_req.character_spec.pose_mode, PoseMode.T_POSE)
        self.assertEqual(char_req.character_spec.min_wingspan_ratio, 0.75)

        prop_req = self._prop_request()
        self.assertEqual(prop_req.target_height_m, 1.0)
        self.assertEqual(prop_req.poly_budget_tris, 5000)
        self.assertIs(prop_req.collider_mode, ColliderMode.CONVEX_HULL)

        env_req = MeshRequest.from_dict(
            {
                "asset_id": "stone-arch",
                "category": "environment",
                "prompt": "weathered stone arch",
                "target_engine": "gltf-standard",
            }
        )
        self.assertEqual(env_req.target_height_m, 2.5)
        self.assertEqual(env_req.poly_budget_tris, 2500)
        self.assertIs(env_req.collider_mode, ColliderMode.DECIMATED_MESH)
        self.assertEqual(env_req.export_formats, ("glb",))
        self.assertIs(env_req.target_engine, TargetEngine.GLTF_STANDARD)

        with self.assertRaises(ValueError):
            MeshRequest.from_dict({"asset_id": "c", "category": "character", "prompt": "hero"})
        with self.assertRaises(ValueError):
            MeshRequest.from_dict(
                {
                    "asset_id": "p",
                    "category": "prop",
                    "prompt": "barrel",
                    "character_spec": {"pose_mode": "a-pose"},
                }
            )
        with self.assertRaises(ValueError):
            MeshRequest.from_dict(
                {
                    "asset_id": "p",
                    "category": "prop",
                    "prompt": "barrel",
                    "export_formats": ["usdz"],
                }
            )
        with self.assertRaises(ValueError):
            MeshRequest.from_dict(
                {
                    "asset_id": "p",
                    "category": "prop",
                    "prompt": "barrel",
                    "rotate_z_deg": 45,
                }
            )

    def test_cost_quote_and_confirmation_binding(self) -> None:
        with self.assertRaises(ValueError):
            MeshCostQuote.from_dict(
                {
                    "provider": "meshy",
                    "amount": None,
                    "currency": None,
                    "amount_unknown_acknowledged": False,
                    "notice": "Estimated 20 credits",
                }
            )
        quote = MeshCostQuote.from_dict(
            {
                "provider": "meshy",
                "amount": None,
                "currency": None,
                "amount_unknown_acknowledged": True,
                "notice": "User confirmed host MCP credit deduction",
            }
        )
        req = self._prop_request()
        fp = fingerprint_request(req.to_dict())
        attempt = MeshAttempt.create(
            attempt_id="mesh-wooden-chest-1",
            provider="meshy",
            host_tool=MeshHostTool.BLENDER_MCP,
            parameters={"prompt": req.prompt, "quality": "standard"},
            request_fingerprint=fp,
            now="2026-12-08T00:00:00Z",
        )
        conf = MeshConfirmation.create(
            attempt=attempt,
            quote=quote,
            confirmed_at="2026-12-08T00:00:05Z",
        )
        conf.assert_authorizes(attempt)

        tampered = attempt.to_dict()
        tampered["parameters"]["prompt"] = "different prompt"
        with self.assertRaises(ValueError):
            MeshAttempt.from_dict(tampered)

        with self.assertRaises(ValueError):
            MeshAttempt.create(
                attempt_id="mesh-bad",
                provider="meshy",
                host_tool=MeshHostTool.BLENDER_MCP,
                parameters={"api_key": "secret-leak"},
                request_fingerprint=fp,
                now="2026-12-08T00:00:00Z",
            )

    def test_routing_api_unsupported_and_tier4_choices(self) -> None:
        req = self._character_request()
        bare = MeshPreflightReport(
            schema_version=1,
            tier="tier4_bare",
            host={"blender_mcp": False, "unity_mcp": False, "meshy_mcp": False, "tripo_mcp": False, "native_image": []},
            blender_cli={"path": None, "version": None, "supported": False},
            api_keys_present={"meshy": False, "tripo": False},
            missing=("blender-mcp or Blender CLI >= 3.6",),
            guidance="bare",
        )
        with self.assertRaises(ForgeError) as raised:
            route_mesh(req, bare, backend="api")
        self.assertIs(raised.exception.code, ErrorCode.UNSUPPORTED_CAPABILITY)
        self.assertIn("direct API backend is planned for a later version", raised.exception.message)

        decision = route_mesh(req, bare)
        self.assertTrue(decision["requires_user_selection"])
        self.assertEqual(decision["status"], "needs_user_action")
        choice_ids = [c["id"] for c in decision["choices"]]
        self.assertEqual(choice_ids, ["guided_setup", "handoff", "existing-file"])

        blocked_existing = route_mesh(req, bare, selection="existing-file")
        self.assertEqual(blocked_existing["status"], "blocked")
        self.assertTrue(blocked_existing["blocked_reason"])

        live = MeshPreflightReport(
            schema_version=1,
            tier="tier1_live_mcp",
            host={"blender_mcp": True, "unity_mcp": False, "meshy_mcp": False, "tripo_mcp": False, "native_image": ["text-to-image"]},
            blender_cli={"path": None, "version": None, "supported": False},
            api_keys_present={"meshy": False, "tripo": False},
            missing=(),
            guidance="ready",
        )
        mcp_decision = route_mesh(req, live)
        self.assertEqual(mcp_decision["selected_source"], "mcp-host")
        self.assertEqual(mcp_decision["host_tool"], "blender-mcp:generate_3d")
        self.assertTrue(mcp_decision["requires_paid_confirmation"])

    def test_character_prompt_package_enforces_pose_constraints(self) -> None:
        prompts = build_mesh_prompt_package(self._character_request())
        self.assertEqual(prompts["pose_mode"], "t-pose")
        self.assertIn("T-pose", prompts["concept_image_prompt"])
        self.assertIn("gap between thighs", prompts["mesh_prompt"])
        self.assertIn("armpit webbing", prompts["negative_prompt"])


if __name__ == "__main__":
    unittest.main()
