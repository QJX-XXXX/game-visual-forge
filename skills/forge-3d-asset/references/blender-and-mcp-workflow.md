# Blender & Host-MCP 3D Workflow

## 1. Host-MCP Paid Generation Protocol

Direct REST API adapters are planned for a later version (`mesh route --backend api` returns `unsupported_capability`). Supported v1 generators run through host MCP tools (`blender-mcp:generate_3d`, `unityMCP:generate_model`, `meshy-mcp`).

1. **Concept Approval First**: For `image-to-3d`, generate or ingest a clean isolated 2D concept image (prefer transparent PNG via `forge-2d-sprite` / `rembg`) and obtain user approval before preparing a 3D attempt.
2. **Prepare & Quote**:
   ```bash
   python skills/forge-3d-asset/scripts/run.py mesh provider prepare \
     --request outputs/<id>/mesh-request.json \
     --decision outputs/<id>/route-decision.json \
     --concept-image outputs/<id>/concept.png \
     --repo-root . --out outputs/<id>/mesh-attempt.json \
     --state outputs/<id>/job-state.json --now 2026-12-08T00:00:00Z
   ```
3. **One-Time Confirmation Lock**:
   Show the user the exact provider, host tool, parameters, and credit estimate, create `quote.json`, and run `mesh provider confirm`.
   Before calling the MCP tool, atomically consume the confirmation:
   ```bash
   python skills/forge-3d-asset/scripts/run.py mesh provider consume-mcp-confirmation \
     --attempt outputs/<id>/mesh-attempt.json \
     --confirmation outputs/<id>/mesh-confirmation.json \
     --state outputs/<id>/job-state.json --now 2026-12-08T00:00:01Z
   ```
4. **Record & Recover (`job_id` Binding)**:
   - Immediately after the MCP call returns a pending handle, run `mesh provider record-mcp-job --status running --external-job-id <id>`.
   - If the call times out or leaves status uncertain, run `mesh provider record-mcp-job --status unknown` and resume polling the persisted `external_job_id`. **Never resubmit a new paid generation for an in-flight or `submission_unknown` attempt.**
   - When `blender-mcp:generate_3d` imports an object directly into the live Blender scene without creating a local file, export it via `execute_blender_code` using `export_raw_objects(object_names, out_path)` in `skills/forge-3d-asset/scripts/blender_normalize.py`, then run `mesh provider record-mcp-job --status completed --downloaded-mesh <glb>`.

## 2. Dual-Mode Blender Normalization

### Headless CLI (`tier2_headless_cli` or CLI fallback)
```bash
python skills/forge-3d-asset/scripts/run.py mesh normalize \
  --request outputs/<id>/mesh-request.json \
  --raw-mesh outputs/<id>/raw-mesh.json \
  --mode cli --repo-root . --out-dir outputs/<id> \
  --state outputs/<id>/job-state.json --now 2026-12-08T00:05:00Z
```

### Live `blender-mcp` (`tier1_live_mcp`)
1. Run `mesh normalize --mode prepare-mcp` to emit `normalize-config.json` and the `execute_blender_code` snippet.
2. Execute the snippet in `blender-mcp`. The script isolates everything in `ForgeAsset_<asset_id>` and `_ForgeRenderRig_<asset_id>`, looks up shader nodes strictly via `node.type == "BSDF_PRINCIPLED"` and `"TEX_IMAGE"`, and restores scene visibility, render settings, camera, and selection in a `finally` block.
3. Inspect the 4 orthographic PNGs (and optional `blender-mcp` `look` captures), then run `mesh normalize --mode ingest-mcp --report <normalize-report.json>`.

## 3. Canonical Facing & Engine Export Conventions

- **Canonical front**: Blender `-Y`. If a source mesh faces another cardinal direction, set `rotate_z_deg` (`0`, `90`, `180`, `270`) in `MeshRequest`.
- **Unity FBX**: `axis_forward='-Z'`, `axis_up='Y'`, `apply_scale_options='FBX_SCALE_ALL'`, `bake_space_transform=True`, `path_mode='COPY'`, `embed_textures=True`.
- **GLB**: `export_format='GLB'`, `export_yup=True`.
- **Colliders**: `COL_<asset_id>` (box) or `UCX_<asset_id>` (convex-hull / decimated-mesh), excluded from beauty renders and included in exports.
