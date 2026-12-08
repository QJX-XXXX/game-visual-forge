# Character Pose & 3D Quality Gates

## Rig-Ready T-Pose / A-Pose Contract (`category == "character"`)

All character assets default to **Rig-Ready static meshes** prepared for Mixamo, AccuRIG, or Unity Humanoid retargeting. Local `bpy` auto-skinning is intentionally excluded in v1.

### Geometric Hard Gates (`blender_normalize.py`)

Evaluated on world-space triangles after scaling to `target_height_m` (default `1.75m`) and aligning `bottom-center` pivot to `(0, 0, 0)`:

| Check ID | Metric | Default Threshold | Failure Meaning |
| --- | --- | --- | --- |
| `feet_grounded` | `abs(min_z)` | `<= 0.005` m | Floating or sunken feet |
| `wingspan_ratio` | `W_x / H` | `t-pose >= 0.75`, `a-pose >= 0.48` | Dropped, crossed, or missing arms |
| `bilateral_symmetry_x` | `abs(centroid_x) / W_x` and `min(A_L, A_R) / max(A_L, A_R)` | `<= 0.08` and `>= 0.78` | Twisted torso or asymmetric stance |
| `leg_separation` | X-clusters in horizontal Z-slices at `0.28H`, `0.34H`, `0.40H` | `>= 2` clusters in `>= 2` slices | Crotch or thigh webbing (`allow_robed_skirt=true` disables) |
| `arm_torso_separation` | `a-pose`: X-clusters at `0.58H`, `0.63H`, `0.68H`; `t-pose`: Z-extent at `x_mid +/- 0.26*W_x` | `a-pose`: `>= 3` clusters in `>= 1` slice; `t-pose`: `0 < Z_extent <= 0.25H` | Armpit webbing / arms fused to ribcage |

Non-humanoid characters may override `min_wingspan_ratio` or set `humanoid_rig_check: false` explicitly during intake.

## Universal Normalization Hard Gates (`quality/mesh.py`)

- `visual_tris <= poly_budget_tris` (defaults: `15000` character, `5000` prop, `2500` environment)
- `abs(actual_height_m - target_height_m) / target_height_m <= 0.01`
- Every component of `pivot_offset_m` within `0.002m`
- `scale_applied == true` and `rotation_applied == true`
- `missing_textures == 0`
- All requested `export_formats` (`glb`, `fbx`) and all 4 orthographic PNG renders (`front`, `side`, `back`, `top`) exist with matching SHA-256 hashes.

## Visual Review Checklist (`mesh record-review`)

Every asset requires `true` on:
- `silhouette_and_proportions`
- `pbr_texture_cleanliness`
- `origin_and_facing_alignment`

Characters additionally require `true` on:
- `armpit_and_crotch_clearance`
- `extremity_integrity`
- `rig_pose_compliance`
