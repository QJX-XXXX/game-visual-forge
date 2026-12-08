from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any, Sequence


Vec3 = tuple[float, float, float]
Tri = tuple[Vec3, Vec3, Vec3]


def slice_intervals(
    triangles: Sequence[Tri],
    axis: int,
    value: float,
    project_axis: int,
) -> list[tuple[float, float]]:
    """Intersect triangles with an axis-aligned plane and project onto another axis."""
    plane_v = float(value) + 1e-7
    intervals: list[tuple[float, float]] = []
    for tri in triangles:
        pts: list[float] = []
        for i in range(3):
            a = tri[i]
            b = tri[(i + 1) % 3]
            da = a[axis] - plane_v
            db = b[axis] - plane_v
            if da * db < 0.0:
                t = -da / (b[axis] - a[axis])
                proj = a[project_axis] + t * (b[project_axis] - a[project_axis])
                pts.append(proj)
        if len(pts) >= 2:
            lo = min(pts)
            hi = max(pts)
            intervals.append((lo, hi))
    return intervals


def merge_intervals(
    intervals: Sequence[tuple[float, float]],
    gap: float,
) -> list[tuple[float, float]]:
    """Merge 1D intervals separated by at most `gap`."""
    if not intervals:
        return []
    ordered = sorted((min(lo, hi), max(lo, hi)) for lo, hi in intervals)
    merged: list[tuple[float, float]] = [ordered[0]]
    for lo, hi in ordered[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + gap:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def area_stats(triangles: Sequence[Tri]) -> dict[str, Any]:
    """Compute bounding box, total area, area-weighted X centroid, and L/R surface balance."""
    if not triangles:
        return {
            "total_area": 0.0,
            "centroid_x": 0.0,
            "left_area": 0.0,
            "right_area": 0.0,
            "bbox": (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        }

    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    total_area = 0.0
    weighted_x = 0.0
    left_area = 0.0
    right_area = 0.0

    for v0, v1, v2 in triangles:
        for vx, vy, vz in (v0, v1, v2):
            if vx < min_x:
                min_x = vx
            if vx > max_x:
                max_x = vx
            if vy < min_y:
                min_y = vy
            if vy > max_y:
                max_y = vy
            if vz < min_z:
                min_z = vz
            if vz > max_z:
                max_z = vz

        e1x, e1y, e1z = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
        e2x, e2y, e2z = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
        cx = e1y * e2z - e1z * e2y
        cy = e1z * e2x - e1x * e2z
        cz = e1x * e2y - e1y * e2x
        area = 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
        if area <= 0.0:
            continue
        tri_cx = (v0[0] + v1[0] + v2[0]) / 3.0
        total_area += area
        weighted_x += area * tri_cx
        if tri_cx < -1e-9:
            left_area += area
        elif tri_cx > 1e-9:
            right_area += area
        else:
            left_area += 0.5 * area
            right_area += 0.5 * area

    centroid_x = (weighted_x / total_area) if total_area > 0.0 else 0.0
    return {
        "total_area": total_area,
        "centroid_x": centroid_x,
        "left_area": left_area,
        "right_area": right_area,
        "bbox": (min_x, max_x, min_y, max_y, min_z, max_z),
    }


def evaluate_pose(triangles: Sequence[Tri], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Run deterministic T-Pose / A-Pose rig-readiness checks on normalized world triangles."""
    pose_mode = str(spec.get("pose_mode") or "a-pose").lower()
    humanoid_rig = bool(spec.get("humanoid_rig_check", True))
    allow_skirt = bool(spec.get("allow_robed_skirt", False))
    min_wingspan = spec.get("min_wingspan_ratio")
    if min_wingspan is None:
        min_wingspan = 0.75 if pose_mode == "t-pose" else 0.48
    min_wingspan = float(min_wingspan)

    stats = area_stats(triangles)
    min_x, max_x, _min_y, _max_y, min_z, max_z = stats["bbox"]
    height = max_z - min_z
    width_x = max_x - min_x
    x_mid = 0.5 * (min_x + max_x)
    gap = max(0.004 * height, 1e-4) if height > 0.0 else 1e-4

    # 1. Feet grounded
    grounded_passed = bool(triangles) and abs(min_z) <= 0.005

    # 2. Wingspan ratio
    wingspan_ratio = (width_x / height) if height > 0.0 else 0.0
    wingspan_passed = bool(triangles) and wingspan_ratio >= min_wingspan

    # 3. Bilateral symmetry along X
    centroid_offset = (abs(stats["centroid_x"]) / width_x) if width_x > 0.0 else 1.0
    max_side = max(stats["left_area"], stats["right_area"])
    area_balance = (min(stats["left_area"], stats["right_area"]) / max_side) if max_side > 0.0 else 0.0
    symmetry_passed = bool(triangles) and centroid_offset <= 0.08 and area_balance >= 0.78

    # 4. Leg separation (0.28H, 0.34H, 0.40H)
    leg_enabled = humanoid_rig and not allow_skirt
    leg_counts: list[int] = []
    if leg_enabled and height > 0.0:
        for frac in (0.28, 0.34, 0.40):
            z_val = min_z + frac * height
            clusters = merge_intervals(slice_intervals(triangles, 2, z_val, 0), gap)
            leg_counts.append(len(clusters))
        leg_passed = sum(1 for count in leg_counts if count >= 2) >= 2
    else:
        leg_passed = True

    # 5. Arm-torso separation
    arm_enabled = humanoid_rig
    arm_detail: dict[str, Any] = {"pose_mode": pose_mode}
    if arm_enabled and height > 0.0 and width_x > 0.0:
        if pose_mode == "t-pose":
            left_x = x_mid - 0.26 * width_x
            right_x = x_mid + 0.26 * width_x
            left_clusters = merge_intervals(slice_intervals(triangles, 0, left_x, 2), gap)
            right_clusters = merge_intervals(slice_intervals(triangles, 0, right_x, 2), gap)
            left_ext = sum(hi - lo for lo, hi in left_clusters)
            right_ext = sum(hi - lo for lo, hi in right_clusters)
            max_allowed = 0.25 * height
            arm_passed = (0.0 < left_ext <= max_allowed) and (0.0 < right_ext <= max_allowed)
            arm_detail.update(
                {
                    "left_z_extent": round(left_ext, 5),
                    "right_z_extent": round(right_ext, 5),
                    "max_allowed_z_extent": round(max_allowed, 5),
                }
            )
        else:
            arm_counts: list[int] = []
            for frac in (0.58, 0.63, 0.68):
                z_val = min_z + frac * height
                clusters = merge_intervals(slice_intervals(triangles, 2, z_val, 0), gap)
                arm_counts.append(len(clusters))
            arm_passed = any(count >= 3 for count in arm_counts)
            arm_detail["slice_component_counts"] = arm_counts
    elif not arm_enabled:
        arm_passed = True
    else:
        arm_passed = False

    return [
        {
            "id": "feet_grounded",
            "enabled": True,
            "passed": grounded_passed,
            "value": round(min_z, 5),
            "threshold": "<= 0.005m",
        },
        {
            "id": "wingspan_ratio",
            "enabled": True,
            "passed": wingspan_passed,
            "value": round(wingspan_ratio, 4),
            "threshold": f">= {min_wingspan}",
        },
        {
            "id": "bilateral_symmetry_x",
            "enabled": True,
            "passed": symmetry_passed,
            "value": {"centroid_offset": round(centroid_offset, 4), "area_balance": round(area_balance, 4)},
            "threshold": "centroid_offset <= 0.08 and area_balance >= 0.78",
        },
        {
            "id": "leg_separation",
            "enabled": leg_enabled,
            "passed": leg_passed,
            "value": {"slice_component_counts": leg_counts},
            "threshold": ">= 2 X-components in >= 2 of (0.28H, 0.34H, 0.40H)",
        },
        {
            "id": "arm_torso_separation",
            "enabled": arm_enabled,
            "passed": arm_passed,
            "value": arm_detail,
            "threshold": "z_extent <= 0.25H (t-pose) or >= 3 X-components (a-pose)",
        },
    ]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _select_objects(objs: Sequence[Any], active: Any = None) -> None:
    import bpy

    for obj in bpy.data.objects:
        obj.select_set(False)
    for obj in objs:
        obj.select_set(True)
    if active is not None:
        bpy.context.view_layer.objects.active = active
    elif objs:
        bpy.context.view_layer.objects.active = objs[0]


def export_raw_objects(object_names: Sequence[str], out_path: str | Path) -> str:
    """Export named scene objects from a live Blender session to a GLB file."""
    import bpy

    target = Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    objs = [bpy.data.objects[name] for name in object_names if name in bpy.data.objects]
    if not objs:
        raise ValueError("no matching objects found to export")
    _select_objects(objs)
    bpy.ops.export_scene.gltf(
        filepath=str(target),
        export_format="GLB",
        export_yup=True,
        use_selection=True,
    )
    return str(target)


def _world_triangles_for_meshes(mesh_objs: Sequence[Any]) -> list[Tri]:
    import bpy

    depsgraph = bpy.context.evaluated_depsgraph_get()
    tris: list[Tri] = []
    for obj in mesh_objs:
        eval_obj = obj.evaluated_get(depsgraph)
        mesh = eval_obj.to_mesh()
        try:
            mesh.calc_loop_triangles()
            mat = eval_obj.matrix_world
            verts = [mat @ v.co for v in mesh.vertices]
            for lt in mesh.loop_triangles:
                v0 = verts[lt.vertices[0]]
                v1 = verts[lt.vertices[1]]
                v2 = verts[lt.vertices[2]]
                tris.append(
                    (
                        (float(v0.x), float(v0.y), float(v0.z)),
                        (float(v1.x), float(v1.y), float(v1.z)),
                        (float(v2.x), float(v2.y), float(v2.z)),
                    )
                )
        finally:
            eval_obj.to_mesh_clear()
    return tris


def _combined_bbox(mesh_objs: Sequence[Any]) -> tuple[float, float, float, float, float, float]:
    from mathutils import Vector

    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for obj in mesh_objs:
        for corner in obj.bound_box:
            wc = obj.matrix_world @ Vector(corner)
            min_x = min(min_x, float(wc.x))
            max_x = max(max_x, float(wc.x))
            min_y = min(min_y, float(wc.y))
            max_y = max(max_y, float(wc.y))
            min_z = min(min_z, float(wc.z))
            max_z = max(max_z, float(wc.z))
    if min_x == float("inf"):
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return (min_x, max_x, min_y, max_y, min_z, max_z)


def _import_mesh_file(input_path: Path) -> list[Any]:
    import bpy

    before = set(bpy.data.objects.keys())
    ext = input_path.suffix.lower()
    if ext in {".glb", ".gltf"}:
        bpy.ops.import_scene.gltf(filepath=str(input_path))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(input_path))
    elif ext == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=str(input_path))
        else:
            bpy.ops.import_scene.obj(filepath=str(input_path))
    else:
        raise ValueError(f"unsupported mesh import extension: {ext}")
    return [bpy.data.objects[name] for name in bpy.data.objects.keys() if name not in before]


def _audit_materials_and_textures(mesh_objs: Sequence[Any], *, out_dir: Path) -> tuple[int, list[dict[str, str]]]:
    missing = 0
    textures: list[dict[str, str]] = []
    seen_images: set[str] = set()
    tex_dir = (out_dir / "textures").resolve()

    for obj in mesh_objs:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or not mat.use_nodes or mat.node_tree is None:
                continue
            _ = [n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"]
            for node in mat.node_tree.nodes:
                if node.type != "TEX_IMAGE":
                    continue
                img = getattr(node, "image", None)
                if img is None:
                    missing += 1
                    continue
                w, h = img.size[0], img.size[1]
                if w <= 0 or h <= 0:
                    missing += 1
                    continue
                if img.name not in seen_images:
                    seen_images.add(img.name)
                    if img.packed_file is not None or img.filepath:
                        tex_dir.mkdir(parents=True, exist_ok=True)
                        safe_name = Path(img.filepath).name if img.filepath else f"{img.name}.png"
                        if not safe_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                            safe_name = f"{img.name}.png"
                        dest = tex_dir / safe_name
                        try:
                            orig_fp = img.filepath_raw
                            img.filepath_raw = str(dest)
                            img.save()
                            img.filepath_raw = orig_fp
                            if dest.is_file():
                                textures.append(
                                    {
                                        "name": img.name,
                                        "path": f"textures/{dest.name}",
                                        "sha256": _sha256_file(dest),
                                    }
                                )
                        except Exception:
                            pass
    return missing, textures


def _count_tris(mesh_objs: Sequence[Any]) -> int:
    total = 0
    for obj in mesh_objs:
        obj.data.calc_loop_triangles()
        total += len(obj.data.loop_triangles)
    return total


def _build_collider(mesh_objs: Sequence[Any], *, asset_id: str, mode: str, collection: Any) -> Any | None:
    import bmesh
    import bpy
    from mathutils import Vector

    if mode == "none":
        return None

    min_x, max_x, min_y, max_y, min_z, max_z = _combined_bbox(mesh_objs)
    if mode == "box":
        name = f"COL_{asset_id}"
        bm = bmesh.new()
        verts = [
            bm.verts.new((min_x, min_y, min_z)),
            bm.verts.new((max_x, min_y, min_z)),
            bm.verts.new((max_x, max_y, min_z)),
            bm.verts.new((min_x, max_y, min_z)),
            bm.verts.new((min_x, min_y, max_z)),
            bm.verts.new((max_x, min_y, max_z)),
            bm.verts.new((max_x, max_y, max_z)),
            bm.verts.new((min_x, max_y, max_z)),
        ]
        faces = [
            (0, 3, 2, 1),
            (4, 5, 6, 7),
            (0, 1, 5, 4),
            (1, 2, 6, 5),
            (2, 3, 7, 6),
            (3, 0, 4, 7),
        ]
        for f in faces:
            bm.faces.new([verts[idx] for idx in f])
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        col_obj = bpy.data.objects.new(name, mesh)
        collection.objects.link(col_obj)
        return col_obj

    name = f"UCX_{asset_id}"
    bm = bmesh.new()
    for obj in mesh_objs:
        mat = obj.matrix_world
        step = max(1, len(obj.data.vertices) // 2000) if mode == "convex-hull" else 1
        if mode == "convex-hull":
            verts = obj.data.vertices
            for idx in range(0, len(verts), step):
                bm.verts.new(mat @ verts[idx].co)
        else:
            temp = obj.data.copy()
            temp.transform(mat)
            bm.from_mesh(temp)
            bpy.data.meshes.remove(temp)

    if mode == "convex-hull" and len(bm.verts) >= 4:
        bmesh.ops.convex_hull(bm, input=list(bm.verts))
        for v in list(bm.verts):
            if not v.link_faces:
                bm.verts.remove(v)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    col_obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(col_obj)
    col_obj.data.calc_loop_triangles()
    target_tris = 64 if mode == "convex-hull" else 1000
    tri_count = len(col_obj.data.loop_triangles)
    if tri_count > target_tris:
        _select_objects([col_obj], col_obj)
        mod = col_obj.modifiers.new(name="ColliderDecimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = max(0.01, float(target_tris) / float(tri_count))
        bpy.ops.object.modifier_apply(modifier=mod.name)
    return col_obj


def _available_engines() -> list[str]:
    import bpy

    return [item.identifier for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]


def _render_four_views(
    mesh_objs: Sequence[Any],
    *,
    asset_id: str,
    out_dir: Path,
    rig_collection: Any,
) -> dict[str, dict[str, str]]:
    import bpy
    from mathutils import Vector

    scene = bpy.context.scene
    renders_dir = (out_dir / "renders").resolve()
    renders_dir.mkdir(parents=True, exist_ok=True)

    min_x, max_x, min_y, max_y, min_z, max_z = _combined_bbox(mesh_objs)
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    cz = 0.5 * (min_z + max_z)
    span_x = max_x - min_x
    span_y = max_y - min_y
    span_z = max_z - min_z
    max_span = max(span_x, span_y, span_z, 0.1)
    ortho_scale = max_span * 1.15
    dist = max_span * 3.0

    cam_data = bpy.data.cameras.new(f"_ForgeCam_{asset_id}")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = ortho_scale
    cam_data.clip_start = 0.01
    cam_data.clip_end = max(100.0, dist * 4.0)
    cam_obj = bpy.data.objects.new(f"_ForgeCam_{asset_id}", cam_data)
    rig_collection.objects.link(cam_obj)
    scene.camera = cam_obj

    light_data = bpy.data.lights.new(f"_ForgeSun_{asset_id}", type="SUN")
    light_data.energy = 2.0
    light_obj = bpy.data.objects.new(f"_ForgeSun_{asset_id}", light_data)
    light_obj.rotation_euler = (math.radians(45.0), 0.0, math.radians(-35.0))
    rig_collection.objects.link(light_obj)

    fill_data = bpy.data.lights.new(f"_ForgeFill_{asset_id}", type="SUN")
    fill_data.energy = 1.0
    fill_obj = bpy.data.objects.new(f"_ForgeFill_{asset_id}", fill_data)
    fill_obj.rotation_euler = (math.radians(45.0), 0.0, math.radians(145.0))
    rig_collection.objects.link(fill_obj)

    if scene.world is None:
        scene.world = bpy.data.worlds.new(f"_ForgeWorld_{asset_id}")
    scene.world.use_nodes = True
    bg_nodes = [n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND"]
    if bg_nodes:
        bg_nodes[0].inputs[0].default_value = (0.5, 0.5, 0.5, 1.0)
        bg_nodes[0].inputs[1].default_value = 1.0

    scene.render.resolution_x = 768
    scene.render.resolution_y = 768
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    engines = _available_engines()
    workbench_id = next((e for e in engines if "WORKBENCH" in e), None)
    cycles_id = next((e for e in engines if "CYCLES" in e), None)

    def _configure_workbench() -> None:
        assert workbench_id is not None
        scene.render.engine = workbench_id
        scene.display.shading.light = "STUDIO"
        scene.display.shading.color_type = "TEXTURE"

    def _configure_cycles() -> None:
        if cycles_id:
            scene.render.engine = cycles_id
            scene.cycles.device = "CPU"
            scene.cycles.samples = 16
        elif engines:
            scene.render.engine = engines[0]

    if workbench_id is not None:
        try:
            _configure_workbench()
        except TypeError:
            _configure_cycles()
    else:
        _configure_cycles()

    target = Vector((cx, cy, cz))
    views = {
        "front": Vector((cx, cy - dist, cz)),
        "side": Vector((cx + dist, cy, cz)),
        "back": Vector((cx, cy + dist, cz)),
        "top": Vector((cx, cy, cz + dist)),
    }

    renders: dict[str, dict[str, str]] = {}
    for view_name, cam_pos in views.items():
        cam_obj.location = cam_pos
        direction = (target - cam_pos).normalized()
        up_axis = "Y" if view_name == "top" else "Z"
        cam_obj.rotation_euler = direction.to_track_quat("-Z", up_axis).to_euler()
        out_png = renders_dir / f"{view_name}.png"
        scene.render.filepath = str(out_png)
        try:
            bpy.ops.render.render(write_still=True)
        except Exception:
            _configure_cycles()
            bpy.ops.render.render(write_still=True)
        renders[view_name] = {
            "path": f"renders/{view_name}.png",
            "sha256": _sha256_file(out_png),
        }
    return renders


def run_from_config_path(
    config_path: str | Path,
    report_path: str | Path,
    live_session: bool | None = None,
) -> dict[str, Any]:
    """Execute deterministic Blender normalization, optional T/A-Pose checks, renders, and exports."""
    import bmesh
    import bpy

    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    out_dir = Path(cfg["out_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report_file = Path(report_path).resolve()
    report_file.parent.mkdir(parents=True, exist_ok=True)
    live = bool(cfg.get("live_session", False)) if live_session is None else bool(live_session)

    asset_id = str(cfg["asset_id"])
    category = str(cfg["category"])
    input_path = Path(cfg["input_path"]).resolve()
    target_height = float(cfg["target_height_m"])
    pivot_preset = str(cfg.get("pivot_preset", "bottom-center"))
    rotate_z_deg = int(cfg.get("rotate_z_deg", 0))
    poly_budget = int(cfg["poly_budget_tris"])
    collider_mode = str(cfg.get("collider_mode", "none"))
    export_formats = [str(f).lower() for f in cfg.get("export_formats", ["glb"])]

    scene = bpy.context.scene
    snapshot: dict[str, Any] = {}
    asset_col_name = f"ForgeAsset_{asset_id}"
    rig_col_name = f"_ForgeRenderRig_{asset_id}"

    if live:
        snapshot = {
            "engine": scene.render.engine,
            "res_x": scene.render.resolution_x,
            "res_y": scene.render.resolution_y,
            "res_pct": scene.render.resolution_percentage,
            "file_format": scene.render.image_settings.file_format,
            "camera": scene.camera,
            "active": bpy.context.view_layer.objects.active,
            "selected": [o for o in bpy.data.objects if o.select_get()],
            "hide_render": {o.name: o.hide_render for o in bpy.data.objects},
        }

    def _get_or_create_collection(name: str, *, clear: bool) -> Any:
        col = bpy.data.collections.get(name)
        if col is None:
            col = bpy.data.collections.new(name)
            scene.collection.children.link(col)
        elif clear:
            for obj in list(col.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
        return col

    try:
        asset_col = _get_or_create_collection(asset_col_name, clear=True)
        rig_col = _get_or_create_collection(rig_col_name, clear=True)

        imported = _import_mesh_file(input_path)
        for obj in imported:
            for col in list(obj.users_collection):
                col.objects.unlink(obj)
            asset_col.objects.link(obj)

        mesh_objs = [o for o in imported if o.type == "MESH"]
        for obj in list(imported):
            if obj.type != "MESH":
                if obj.type == "EMPTY":
                    for child in mesh_objs:
                        if child.parent == obj:
                            _select_objects([child], child)
                            bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
                bpy.data.objects.remove(obj, do_unlink=True)

        if not mesh_objs:
            raise ValueError("imported file contains no mesh objects")

        missing_textures, textures = _audit_materials_and_textures(mesh_objs, out_dir=out_dir)

        # Apply rotate_z_deg around world Z
        if rotate_z_deg:
            rad = math.radians(rotate_z_deg)
            for obj in mesh_objs:
                obj.rotation_euler[2] += rad
            _select_objects(mesh_objs)
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

        # Uniformly scale to target_height_m
        min_x, max_x, min_y, max_y, min_z, max_z = _combined_bbox(mesh_objs)
        cur_height = max_z - min_z
        if cur_height <= 1e-8:
            raise ValueError("imported mesh has zero Z height")
        scale_factor = target_height / cur_height
        for obj in mesh_objs:
            obj.location = (obj.location.x * scale_factor, obj.location.y * scale_factor, obj.location.z * scale_factor)
            obj.scale = (obj.scale.x * scale_factor, obj.scale.y * scale_factor, obj.scale.z * scale_factor)
        bpy.context.view_layer.update()

        # Pivot alignment
        min_x, max_x, min_y, max_y, min_z, max_z = _combined_bbox(mesh_objs)
        px = 0.5 * (min_x + max_x)
        py = 0.5 * (min_y + max_y)
        pz = min_z if pivot_preset == "bottom-center" else 0.5 * (min_z + max_z)
        for obj in mesh_objs:
            obj.location = (obj.location.x - px, obj.location.y - py, obj.location.z - pz)
        _select_objects(mesh_objs)
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        bpy.context.view_layer.update()

        # Poly budget enforcement (UV-preserving decimation first)
        warnings: list[str] = []
        visual_tris = _count_tris(mesh_objs)
        if visual_tris > poly_budget:
            ratio = max(0.01, float(poly_budget) / float(visual_tris))
            for obj in mesh_objs:
                _select_objects([obj], obj)
                mod = obj.modifiers.new(name="ForgeDecimateUV", type="DECIMATE")
                mod.decimate_type = "COLLAPSE"
                mod.ratio = ratio
                mod.delimit = {"UV"}
                bpy.ops.object.modifier_apply(modifier=mod.name)
            visual_tris = _count_tris(mesh_objs)
            if visual_tris > poly_budget:
                ratio2 = max(0.01, (0.98 * float(poly_budget)) / float(visual_tris))
                for obj in mesh_objs:
                    _select_objects([obj], obj)
                    mod = obj.modifiers.new(name="ForgeDecimateFallback", type="DECIMATE")
                    mod.decimate_type = "COLLAPSE"
                    mod.ratio = ratio2
                    bpy.ops.object.modifier_apply(modifier=mod.name)
                visual_tris = _count_tris(mesh_objs)
                warnings.append("uv_seam_decimated")

        # Mesh hygiene
        non_manifold_edges = 0
        zero_area_faces = 0
        for obj in mesh_objs:
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            for v in list(bm.verts):
                if not v.link_edges:
                    bm.verts.remove(v)
            for e in list(bm.edges):
                if not e.link_faces:
                    bm.edges.remove(e)
            non_manifold_edges += sum(1 for e in bm.edges if not e.is_manifold)
            zero_area_faces += sum(1 for f in bm.faces if f.calc_area() <= 1e-10)
            bm.to_mesh(obj.data)
            bm.free()
            obj.data.update()

        # Optional collider
        collider_obj = _build_collider(mesh_objs, asset_id=asset_id, mode=collider_mode, collection=asset_col)
        if collider_obj is not None:
            collider_obj.hide_render = True

        # Re-check final metrics
        min_x, max_x, min_y, max_y, min_z, max_z = _combined_bbox(mesh_objs)
        actual_height = max_z - min_z
        if pivot_preset == "bottom-center":
            pivot_offset = [round(0.5 * (min_x + max_x), 6), round(0.5 * (min_y + max_y), 6), round(min_z, 6)]
        else:
            pivot_offset = [round(0.5 * (min_x + max_x), 6), round(0.5 * (min_y + max_y), 6), round(0.5 * (min_z + max_z), 6)]
        scale_applied = all(
            abs(obj.scale.x - 1.0) < 1e-4 and abs(obj.scale.y - 1.0) < 1e-4 and abs(obj.scale.z - 1.0) < 1e-4
            for obj in mesh_objs
        )
        rotation_applied = all(
            abs(obj.rotation_euler.x) < 1e-4 and abs(obj.rotation_euler.y) < 1e-4 and abs(obj.rotation_euler.z) < 1e-4
            for obj in mesh_objs
        )

        # Pose evaluation
        pose_checks: list[dict[str, Any]] = []
        if category == "character" and cfg.get("character_spec"):
            tris = _world_triangles_for_meshes(mesh_objs)
            pose_checks = evaluate_pose(tris, cfg["character_spec"])

        # Hide non-asset objects in live mode before 4-view render
        if live:
            asset_names = {o.name for o in asset_col.objects}
            rig_names = {o.name for o in rig_col.objects}
            for obj in bpy.data.objects:
                if obj.name not in asset_names and obj.name not in rig_names:
                    obj.hide_render = True

        renders = _render_four_views(mesh_objs, asset_id=asset_id, out_dir=out_dir, rig_collection=rig_col)

        # Export normalized assets
        if collider_obj is not None:
            collider_obj.hide_render = False
        export_objs = list(mesh_objs) + ([collider_obj] if collider_obj is not None else [])
        exports_dir = (out_dir / "exports").resolve()
        exports_dir.mkdir(parents=True, exist_ok=True)
        exports: list[dict[str, str]] = []
        for fmt in export_formats:
            _select_objects(export_objs, mesh_objs[0])
            dest = exports_dir / f"{asset_id}.{fmt}"
            if fmt == "glb":
                bpy.ops.export_scene.gltf(
                    filepath=str(dest),
                    export_format="GLB",
                    export_yup=True,
                    use_selection=True,
                )
            elif fmt == "fbx":
                bpy.ops.export_scene.fbx(
                    filepath=str(dest),
                    axis_forward="-Z",
                    axis_up="Y",
                    apply_scale_options="FBX_SCALE_ALL",
                    bake_space_transform=True,
                    path_mode="COPY",
                    embed_textures=True,
                    use_selection=True,
                )
            exports.append(
                {
                    "format": fmt,
                    "path": f"exports/{dest.name}",
                    "sha256": _sha256_file(dest),
                }
            )

        report = {
            "schema_version": 1,
            "status": "ok",
            "asset_id": asset_id,
            "category": category,
            "input_sha256": cfg.get("input_sha256") or _sha256_file(input_path),
            "metrics": {
                "visual_tris": visual_tris,
                "actual_height_m": round(actual_height, 6),
                "bbox_m": [round(max_x - min_x, 6), round(max_y - min_y, 6), round(actual_height, 6)],
                "pivot_offset_m": pivot_offset,
                "scale_applied": scale_applied,
                "rotation_applied": rotation_applied,
                "missing_textures": missing_textures,
                "non_manifold_edges": non_manifold_edges,
                "zero_area_faces": zero_area_faces,
            },
            "collider_object_name": collider_obj.name if collider_obj is not None else None,
            "pose_checks": pose_checks,
            "exports": exports,
            "textures": textures,
            "renders": renders,
            "review_sheet": None,
            "warnings": warnings,
        }
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        return report
    except Exception as exc:
        err_report = {
            "schema_version": 1,
            "status": "failed",
            "asset_id": asset_id,
            "category": category,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }
        report_file.write_text(json.dumps(err_report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        raise
    finally:
        # Remove temporary render rig completely
        rig = bpy.data.collections.get(rig_col_name)
        if rig is not None:
            for obj in list(rig.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.collections.remove(rig)
        if live and snapshot:
            try:
                scene.render.engine = snapshot["engine"]
            except Exception:
                pass
            scene.render.resolution_x = snapshot["res_x"]
            scene.render.resolution_y = snapshot["res_y"]
            scene.render.resolution_percentage = snapshot["res_pct"]
            scene.render.image_settings.file_format = snapshot["file_format"]
            scene.camera = snapshot["camera"]
            for name, was_hidden in snapshot["hide_render"].items():
                if name in bpy.data.objects:
                    bpy.data.objects[name].hide_render = was_hidden
            _select_objects(
                [o for o in snapshot["selected"] if o and o.name in bpy.data.objects],
                snapshot["active"] if snapshot["active"] and snapshot["active"].name in bpy.data.objects else None,
            )


def _cli_main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw_argv:
        raw_argv = raw_argv[raw_argv.index("--") + 1 :]
    parser = argparse.ArgumentParser(description="Normalize 3D game assets inside Blender")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--input", type=Path, help="Optional override for input mesh path")
    parser.add_argument("--out-dir", type=Path, help="Optional override for output directory")
    args = parser.parse_args(raw_argv)

    cfg_path = args.config.resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if args.input is not None:
        cfg["input_path"] = str(args.input.resolve())
    if args.out_dir is not None:
        cfg["out_dir"] = str(args.out_dir.resolve())
    if args.input is not None or args.out_dir is not None:
        effective_cfg = Path(cfg["out_dir"]).resolve() / "effective-normalize-config.json"
        effective_cfg.parent.mkdir(parents=True, exist_ok=True)
        effective_cfg.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        cfg_path = effective_cfg

    report_path = args.report.resolve() if args.report else (Path(cfg["out_dir"]).resolve() / "normalize-report.json")
    try:
        run_from_config_path(cfg_path, report_path)
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
