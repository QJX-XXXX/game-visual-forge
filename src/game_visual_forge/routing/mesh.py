from __future__ import annotations

from typing import Any

from game_visual_forge.contracts.mesh import (
    MeshCategory,
    MeshHostTool,
    MeshPreflightReport,
    MeshRequest,
    MeshSourcePolicy,
    MeshSourceType,
    PoseMode,
)
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import fingerprint_request


def build_mesh_prompt_package(request: MeshRequest) -> dict[str, Any]:
    """Build deterministic English 2D concept and 3D generation prompts."""
    if request.category is MeshCategory.CHARACTER:
        assert request.character_spec is not None
        pose_mode = request.character_spec.pose_mode
        if pose_mode is PoseMode.T_POSE:
            pose_clause = (
                "strict symmetrical T-pose, arms straight and horizontal at 90 degrees "
                "from torso, palms facing down with separated fingers"
            )
        else:
            pose_clause = (
                "strict symmetrical A-pose, arms straight and abducted at 35-45 degrees "
                "from torso, palms open with separated fingers"
            )
        common_character = (
            f"full body head-to-toe framing, orthographic front view, bilateral symmetry, "
            f"{pose_clause}, straight legs slightly apart with visible gap between thighs "
            f"and ankles, feet flat on ground, hair and capes kept behind shoulders and "
            f"completely clear of armpits and waist"
        )
        concept_image_prompt = (
            f"{request.prompt}, {common_character}, single isolated character, "
            f"clean uniform diffuse studio lighting, solid neutral light-gray background, "
            f"no cast floor shadows, no perspective distortion, game character turnaround sheet"
        )
        mesh_prompt = (
            f"{request.prompt}, {common_character}, watertight game-ready character mesh, "
            f"clean PBR materials, no base stand or pedestal"
        )
        negative_prompt = (
            "armpit webbing, arms fused to torso, crossed arms, hands in pockets, "
            "legs touching, merged thighs, bent knees, action pose, asymmetric stance, "
            "floating pedestal, floor shadow, cropped head or feet, multiple characters"
        )
        return {
            "schema_version": 1,
            "asset_id": request.asset_id,
            "category": request.category.value,
            "pose_mode": pose_mode.value,
            "concept_image_prompt": concept_image_prompt,
            "mesh_prompt": mesh_prompt,
            "negative_prompt": negative_prompt,
        }

    concept_image_prompt = (
        f"{request.prompt}, single isolated {request.category.value} asset, "
        f"orthographic three-quarter and front clarity, clean neutral diffuse studio lighting, "
        f"solid neutral light-gray background, no cast floor shadows, no perspective distortion, "
        f"no background clutter"
    )
    mesh_prompt = (
        f"{request.prompt}, single isolated game-ready {request.category.value} asset, "
        f"clean silhouette, intact back and underside geometry, crisp PBR textures, "
        f"no floating debris or display base"
    )
    negative_prompt = (
        "multiple objects, background scenery, display plinth, harsh directional shadow, "
        "baked environment reflections, perspective distortion, floating parts"
    )
    return {
        "schema_version": 1,
        "asset_id": request.asset_id,
        "category": request.category.value,
        "pose_mode": None,
        "concept_image_prompt": concept_image_prompt,
        "mesh_prompt": mesh_prompt,
        "negative_prompt": negative_prompt,
    }


def _select_host_tool(preflight: MeshPreflightReport) -> MeshHostTool | None:
    if preflight.host.get("blender_mcp"):
        return MeshHostTool.BLENDER_MCP
    if preflight.host.get("unity_mcp"):
        return MeshHostTool.UNITY_MCP
    if preflight.host.get("meshy_mcp"):
        return MeshHostTool.MESHY_MCP
    return None


def _available_choices(preflight: MeshPreflightReport) -> list[dict[str, str]]:
    choices = [
        {
            "id": "guided_setup",
            "label": "Authorize guided setup of missing Blender / 3D provider tools",
        },
        {
            "id": MeshSourceType.HANDOFF.value,
            "label": "Generate zero-dependency offline handoff bundle (prompts, 2D concept, standalone Blender script)",
        },
        {
            "id": MeshSourceType.EXISTING_FILE.value,
            "label": "Supply an existing local GLB/FBX/OBJ mesh",
        },
    ]
    if preflight.has_host_generator:
        choices.insert(
            0,
            {
                "id": MeshSourceType.MCP_HOST.value,
                "label": "Generate via connected host 3D MCP tool",
            },
        )
    return choices


def route_mesh(
    request: MeshRequest,
    preflight: MeshPreflightReport,
    *,
    selection: str | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Resolve source routing and bare-environment choices without side effects."""
    if backend == "api":
        raise ForgeError(
            ErrorCode.UNSUPPORTED_CAPABILITY,
            "direct API backend is planned for a later version",
            recoverable=True,
            context={"backend": "api"},
        )
    if backend is not None and backend not in {"mcp-host"}:
        raise ValueError(f"unsupported backend: {backend}")

    fingerprint = fingerprint_request(request.to_dict())
    choices = _available_choices(preflight)

    if selection is None:
        if preflight.tier == "tier4_bare":
            return {
                "schema_version": 1,
                "asset_id": request.asset_id,
                "request_fingerprint": fingerprint,
                "status": "needs_user_action",
                "selected_source": None,
                "host_tool": None,
                "requires_user_selection": True,
                "requires_paid_confirmation": False,
                "blocked_reason": "No 3D generator, Blender MCP, or Blender CLI >= 3.6 detected.",
                "choices": choices,
            }
        if request.source_policy is MeshSourcePolicy.EXISTING_FILE:
            selection = MeshSourceType.EXISTING_FILE.value
        elif request.source_policy in {MeshSourcePolicy.IMAGE_TO_3D, MeshSourcePolicy.TEXT_TO_3D}:
            if preflight.has_host_generator:
                selection = MeshSourceType.MCP_HOST.value
            else:
                return {
                    "schema_version": 1,
                    "asset_id": request.asset_id,
                    "request_fingerprint": fingerprint,
                    "status": "needs_user_action",
                    "selected_source": None,
                    "host_tool": None,
                    "requires_user_selection": True,
                    "requires_paid_confirmation": False,
                    "blocked_reason": "Requested 3D generation but no host 3D MCP generator is connected.",
                    "choices": choices,
                }
        else:
            if preflight.has_host_generator:
                selection = MeshSourceType.MCP_HOST.value
            else:
                return {
                    "schema_version": 1,
                    "asset_id": request.asset_id,
                    "request_fingerprint": fingerprint,
                    "status": "needs_user_action",
                    "selected_source": None,
                    "host_tool": None,
                    "requires_user_selection": True,
                    "requires_paid_confirmation": False,
                    "blocked_reason": "Blender is ready, but no 3D generator is connected; choose an existing mesh or offline handoff.",
                    "choices": choices,
                }

    source_type = MeshSourceType(selection)
    if source_type is MeshSourceType.EXISTING_FILE:
        if not preflight.has_blender:
            return {
                "schema_version": 1,
                "asset_id": request.asset_id,
                "request_fingerprint": fingerprint,
                "status": "blocked",
                "selected_source": source_type.value,
                "host_tool": None,
                "requires_user_selection": False,
                "requires_paid_confirmation": False,
                "blocked_reason": "existing-file normalization requires blender-mcp or Blender CLI >= 3.6.",
                "choices": choices,
            }
        return {
            "schema_version": 1,
            "asset_id": request.asset_id,
            "request_fingerprint": fingerprint,
            "status": "ready",
            "selected_source": source_type.value,
            "host_tool": None,
            "requires_user_selection": False,
            "requires_paid_confirmation": False,
            "blocked_reason": None,
            "choices": choices,
        }

    if source_type is MeshSourceType.HANDOFF:
        return {
            "schema_version": 1,
            "asset_id": request.asset_id,
            "request_fingerprint": fingerprint,
            "status": "ready",
            "selected_source": source_type.value,
            "host_tool": None,
            "requires_user_selection": False,
            "requires_paid_confirmation": False,
            "blocked_reason": None,
            "choices": choices,
        }

    # MeshSourceType.MCP_HOST
    host_tool = _select_host_tool(preflight)
    if host_tool is None:
        return {
            "schema_version": 1,
            "asset_id": request.asset_id,
            "request_fingerprint": fingerprint,
            "status": "blocked",
            "selected_source": source_type.value,
            "host_tool": None,
            "requires_user_selection": False,
            "requires_paid_confirmation": False,
            "blocked_reason": "No host 3D generation MCP tool (blender-mcp, unityMCP, or meshy-mcp) is available.",
            "choices": choices,
        }
    generation_mode = (
        "text-to-3d"
        if request.source_policy is MeshSourcePolicy.TEXT_TO_3D
        else "image-to-3d"
    )
    return {
        "schema_version": 1,
        "asset_id": request.asset_id,
        "request_fingerprint": fingerprint,
        "status": "awaiting_confirmation",
        "selected_source": source_type.value,
        "host_tool": host_tool.value,
        "generation_mode": generation_mode,
        "concept_image_recommended": generation_mode == "image-to-3d" and request.concept_image_path is None,
        "normalization_available": preflight.has_blender,
        "requires_user_selection": False,
        "requires_paid_confirmation": True,
        "blocked_reason": None,
        "choices": choices,
    }
