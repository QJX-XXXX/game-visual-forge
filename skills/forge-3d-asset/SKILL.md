---
name: forge-3d-asset
description: "Use when creating, normalizing, validating, or delivering game-ready 3D props, environment pieces, or rig-ready T-pose/A-pose characters from Meshy, Tripo, other 3D generators, or existing GLB/FBX/OBJ meshes through Blender."
---

# Forge 3D Asset

Use `scripts/run.py` to orchestrate read-only 3D preflight, source routing, host-MCP paid confirmation locks, deterministic Blender normalization, rig-ready T-pose/A-pose validation, 4-view visual review, and engine-ready publication.

For Python interpreter or package checks, follow the [Python environment guide](../../install/python-environment.md). Report the actual environment and offer precise manual steps or authorized Agent help.

## Step 0: Read-only preflight and bare-environment handling

Before planning paid generation or calling Blender, run `mesh preflight`:

```bash
python skills/forge-3d-asset/scripts/run.py mesh preflight \
  --capabilities <host-capabilities.json> --out <preflight.json>
```

Never install Blender, Python packages, CLIs, or MCP servers (`pip`, `npx`, `uvx`, `winget`), mutate `PATH`, or print secret API keys without explicit user authorization.

| Tier | Condition | Capabilities |
| --- | --- | --- |
| `tier1_live_mcp` | `blender-mcp` connected | Live generation/ingest, `ForgeAsset_` normalization, `look` 4-view review, export |
| `tier2_headless_cli` | Local Blender `>= 3.6` found | Headless `--background` normalization, 4-view render, export |
| `tier3_unprocessed_3d` | Generator available, no Blender | Generation/handoff only; final `mesh validate` stays blocked until normalized |
| `tier4_bare` | No Blender and no 3D generator | Zero local 3D runtime |

When prerequisites are missing (`tier4_bare` or `tier3_unprocessed_3d` or `route` returns `needs_user_action`), stop automatic execution, present the diagnostic matrix, transition the job to `needs_user_action`, and ask the user to choose one explicit path:

1. **Guided setup (authorization-gated)**: Show official install instructions for the missing tools (`Blender >= 3.6`, `blender-mcp`, or Meshy/Tripo MCP). Separate software setup authorization from account sign-in and paid credits.
2. **Zero-dependency offline handoff (`mesh handoff`)**: Generate a self-contained `offline-handoff/` bundle containing Meshy/Tripo prompts, optional 2D concept image, pre-parameterized `normalize-config.json`, `blender_normalize.py`, and `HANDOFF.md`.
3. **Existing local mesh**: Provide a local `.glb`, `.fbx`, or `.obj` path once Blender is available.

## Step 1: Consolidated intake card

Collect missing parameters in one grouped intake card before routing:
- `asset_id`, `category` (`prop` | `environment` | `character`), and `prompt`
- `source_policy` (`auto` | `existing-file` | `image-to-3d` | `text-to-3d`)
- `target_height_m` (defaults: `1.75` character, `1.0` prop, `2.5` environment), `pivot_preset` (`bottom-center` | `center`), `rotate_z_deg` (`0` | `90` | `180` | `270`)
- `target_engine` (`unity` | `unreal` | `godot` | `gltf-standard`), `poly_budget_tris` (`15000` / `5000` / `2500`), `collider_mode` (`none` / `convex-hull` / `decimated-mesh`), `export_formats` (`glb`, `fbx`)
- For `character`: `character_spec` (`pose_mode`: `a-pose` or `t-pose`, `humanoid_rig_check`, `allow_robed_skirt`)

## Step 2: 2D concept approval and host-MCP paid gate

- For `image-to-3d` without a supplied reference image, generate an isolated orthographic front-view concept image first and get user approval before any 3D credit is spent.
- Direct REST API execution is deferred past v1 (`mesh route --backend api` fails as unsupported). Use `existing-file`, `mcp-host`, or `offline handoff`.
- Before invoking any paid MCP generator (`blender-mcp:generate_3d`, `unityMCP:generate_model`, `meshy-mcp`), display the provider, host tool, non-secret parameters, and cost quote, run `mesh provider confirm`, and run `mesh provider consume-mcp-confirmation` immediately before the MCP call.
- Immediately after the MCP call returns, run `mesh provider record-mcp-job`.
- **Never resubmit** an in-flight or `submission_unknown` generation. If a call times out or returns uncertain status, record `unknown` and poll only the persisted `external_job_id`.
- When `blender-mcp:generate_3d` imports into the live scene without a file on disk, export via `export_raw_objects` in `scripts/blender_normalize.py`, then pass that GLB to `record-mcp-job --status completed --downloaded-mesh <glb>`.

## Step 3: Blender normalization and character T/A-pose rules

- Run `mesh normalize --mode cli` (headless) or `mesh normalize --mode prepare-mcp` followed by `mesh normalize --mode ingest-mcp` (live `blender-mcp`).
- Live sessions must isolate work inside `ForgeAsset_<asset_id>` and `_ForgeRenderRig_<asset_id>`, restore scene visibility and render settings in `finally`, and look up shader nodes strictly by `node.type == "BSDF_PRINCIPLED"` and `"TEX_IMAGE"` (never by localized display name).
- For `character` assets, enforce full-body T-pose/A-pose clearance (`feet_grounded`, `wingspan_ratio`, `bilateral_symmetry_x`, `leg_separation`, and `arm_torso_separation`) so armpit and crotch webbing never pass silently.

## Step 4: 4-view visual review and engine delivery

- Inspect the 4 orthographic renders (`front`, `side`, `back`, `top`) and `review-sheet.png` (when Pillow is installed), then record the structured checks via `mesh record-review`.
- Publish the verified exports, textures, quality report, and `unity-mesh-manifest.json` via `mesh validate`.
- Local publication never modifies a Unity scene automatically. Invoke Unity MCP to import or place assets only when the user explicitly requests Unity Editor placement.

Read [character-pose-and-quality.md](references/character-pose-and-quality.md) for geometric pose thresholds and quality gates, and [blender-and-mcp-workflow.md](references/blender-and-mcp-workflow.md) for host-MCP commands and export settings.
