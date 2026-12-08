from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.mesh import (
    MESH_EXPORT_FORMATS,
    MeshCategory,
    MeshRequest,
    MeshReviewRecord,
    RawMeshRecord,
    REQUIRED_CHARACTER_REVIEW_CHECKS,
    REQUIRED_MESH_REVIEW_CHECKS,
    TargetEngine,
    UnityMeshManifest,
)
from game_visual_forge.contracts.pathing import normalize_repo_relative_path
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import load_job, save_job, transition_job
from game_visual_forge.processing.images import sha256_file


_REQUIRED_POSE_CHECK_IDS = (
    "feet_grounded",
    "wingspan_ratio",
    "bilateral_symmetry_x",
    "leg_separation",
    "arm_torso_separation",
)
_REQUIRED_RENDER_VIEWS = ("front", "side", "back", "top")


def _resolve_artifact_path(rel_or_abs: str, *, out_dir: Path, repo_root: Path) -> Path:
    candidate = Path(rel_or_abs)
    if candidate.is_absolute():
        return candidate.resolve()
    from_out = (out_dir / candidate).resolve()
    if from_out.exists():
        return from_out
    return (repo_root / candidate).resolve()


def assess_mesh_normalization(
    request: MeshRequest,
    raw_mesh: RawMeshRecord,
    normalize_report: dict[str, Any],
    *,
    repo_root: Path,
    out_dir: Path,
) -> dict[str, Any]:
    """Run deterministic hard-gate checks against a Blender normalization report."""
    root = Path(repo_root).resolve()
    base_out = Path(out_dir).resolve()
    gates: list[dict[str, Any]] = []

    def add_gate(gate_id: str, passed: bool, message: str, detail: Any = None) -> None:
        entry: dict[str, Any] = {
            "id": gate_id,
            "passed": bool(passed),
            "message": message,
        }
        if detail is not None:
            entry["detail"] = detail
        gates.append(entry)

    report_status = normalize_report.get("status")
    add_gate(
        "report_status",
        report_status == "ok",
        "normalization report completed successfully"
        if report_status == "ok"
        else f"normalization report status is {report_status!r}",
    )

    input_sha = normalize_report.get("input_sha256")
    if input_sha is not None:
        add_gate(
            "raw_mesh_hash",
            str(input_sha).lower() == raw_mesh.sha256.lower(),
            "normalized input SHA-256 matches raw mesh"
            if str(input_sha).lower() == raw_mesh.sha256.lower()
            else "normalized input SHA-256 does not match raw mesh",
        )

    metrics = normalize_report.get("metrics") or {}
    visual_tris = metrics.get("visual_tris")
    tris_ok = isinstance(visual_tris, int) and not isinstance(visual_tris, bool) and 0 < visual_tris <= request.poly_budget_tris
    add_gate(
        "poly_budget",
        tris_ok,
        f"visual_tris={visual_tris} within budget {request.poly_budget_tris}"
        if tris_ok
        else f"visual_tris={visual_tris} exceeds budget {request.poly_budget_tris}",
        {"visual_tris": visual_tris, "budget": request.poly_budget_tris},
    )

    actual_height = metrics.get("actual_height_m")
    height_err = None
    height_ok = False
    if isinstance(actual_height, (int, float)) and not isinstance(actual_height, bool) and actual_height > 0:
        height_err = abs(float(actual_height) - request.target_height_m) / request.target_height_m
        height_ok = height_err <= 0.01
    add_gate(
        "target_height",
        height_ok,
        f"height={actual_height}m within 1% of {request.target_height_m}m"
        if height_ok
        else f"height={actual_height}m outside 1% tolerance of {request.target_height_m}m",
        {"actual_height_m": actual_height, "target_height_m": request.target_height_m, "relative_error": height_err},
    )

    pivot = metrics.get("pivot_offset_m")
    pivot_ok = (
        isinstance(pivot, list)
        and len(pivot) == 3
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(float(v)) <= 0.002 for v in pivot)
    )
    add_gate(
        "pivot_origin",
        pivot_ok,
        "pivot is within 0.002m of origin"
        if pivot_ok
        else f"pivot_offset_m={pivot} exceeds 0.002m tolerance",
        {"pivot_offset_m": pivot},
    )

    scale_applied = metrics.get("scale_applied") is True
    rotation_applied = metrics.get("rotation_applied") is True
    add_gate(
        "transforms_applied",
        scale_applied and rotation_applied,
        "scale and rotation transforms are applied"
        if (scale_applied and rotation_applied)
        else "unapplied scale or rotation transforms remain",
        {"scale_applied": scale_applied, "rotation_applied": rotation_applied},
    )

    missing_textures = metrics.get("missing_textures")
    tex_ok = isinstance(missing_textures, int) and not isinstance(missing_textures, bool) and missing_textures == 0
    add_gate(
        "textures_complete",
        tex_ok,
        "no missing image textures"
        if tex_ok
        else f"missing_textures={missing_textures}",
        {"missing_textures": missing_textures},
    )

    exports_raw = normalize_report.get("exports") or []
    exports_by_fmt: dict[str, dict[str, Any]] = {}
    for item in exports_raw:
        if isinstance(item, dict) and item.get("format") in MESH_EXPORT_FORMATS:
            exports_by_fmt[str(item["format"]).lower()] = item
    missing_export_formats: list[str] = []
    bad_export_hashes: list[str] = []
    verified_exports: list[dict[str, Any]] = []
    for fmt in request.export_formats or ():
        entry = exports_by_fmt.get(fmt)
        if not entry or not entry.get("path") or not entry.get("sha256"):
            missing_export_formats.append(fmt)
            continue
        resolved = _resolve_artifact_path(str(entry["path"]), out_dir=base_out, repo_root=root)
        if not resolved.is_file() or sha256_file(resolved) != str(entry["sha256"]).lower():
            bad_export_hashes.append(fmt)
            continue
        verified_exports.append(dict(entry))
    exports_ok = not missing_export_formats and not bad_export_hashes
    add_gate(
        "exports_verified",
        exports_ok,
        "all requested export files exist and match SHA-256"
        if exports_ok
        else f"missing={missing_export_formats}, hash_mismatch={bad_export_hashes}",
        {"missing": missing_export_formats, "hash_mismatch": bad_export_hashes},
    )

    renders_raw = normalize_report.get("renders") or {}
    missing_renders: list[str] = []
    bad_render_hashes: list[str] = []
    verified_renders: dict[str, dict[str, str]] = {}
    for view in _REQUIRED_RENDER_VIEWS:
        entry = renders_raw.get(view)
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("sha256"):
            missing_renders.append(view)
            continue
        resolved = _resolve_artifact_path(str(entry["path"]), out_dir=base_out, repo_root=root)
        if not resolved.is_file() or sha256_file(resolved) != str(entry["sha256"]).lower():
            bad_render_hashes.append(view)
            continue
        verified_renders[view] = {"path": str(entry["path"]), "sha256": str(entry["sha256"]).lower()}
    renders_ok = not missing_renders and not bad_render_hashes
    add_gate(
        "renders_verified",
        renders_ok,
        "all 4 orthographic review renders exist and match SHA-256"
        if renders_ok
        else f"missing={missing_renders}, hash_mismatch={bad_render_hashes}",
        {"missing": missing_renders, "hash_mismatch": bad_render_hashes},
    )

    if request.category is MeshCategory.CHARACTER and request.character_spec is not None:
        pose_checks_raw = normalize_report.get("pose_checks") or []
        by_id = {
            str(item["id"]): item
            for item in pose_checks_raw
            if isinstance(item, dict) and "id" in item
        }
        missing_pose: list[str] = []
        failed_pose: list[str] = []
        if request.character_spec.humanoid_rig_check:
            for check_id in _REQUIRED_POSE_CHECK_IDS:
                if check_id not in by_id:
                    missing_pose.append(check_id)
        for check_id, item in by_id.items():
            if item.get("enabled", True) and item.get("passed") is not True:
                failed_pose.append(check_id)
        pose_ok = not missing_pose and not failed_pose
        add_gate(
            "character_pose_gates",
            pose_ok,
            "all enabled character T/A-Pose checks passed"
            if pose_ok
            else f"missing={missing_pose}, failed={failed_pose}",
            {"missing": missing_pose, "failed": failed_pose, "checks": pose_checks_raw},
        )

    failed_gates = [gate["id"] for gate in gates if not gate["passed"]]
    return {
        "schema_version": 1,
        "asset_id": request.asset_id,
        "category": request.category.value,
        "status": "passed" if not failed_gates else "failed",
        "hard_gates": gates,
        "failed_gates": failed_gates,
        "metrics": dict(metrics),
        "exports": verified_exports,
        "renders": verified_renders,
        "review_sheet": normalize_report.get("review_sheet"),
        "collider_object_name": normalize_report.get("collider_object_name"),
        "textures": list(normalize_report.get("textures") or []),
        "warnings": list(normalize_report.get("warnings") or []),
    }


def record_mesh_review(
    request_path: Path,
    raw_mesh_path: Path,
    normalization_path: Path,
    checks_path: Path,
    *,
    repo_root: Path,
    out_path: Path,
    now: str,
) -> dict[str, Any]:
    del repo_root  # reserved for consistency with CLI signature
    request = load_json(Path(request_path), MeshRequest.from_dict)
    raw_mesh = load_json(Path(raw_mesh_path), RawMeshRecord.from_dict)
    if raw_mesh.asset_id != request.asset_id:
        raise ForgeError(
            ErrorCode.INVALID_REQUEST,
            "raw mesh asset_id does not match request",
            recoverable=True,
        )
    norm_payload = load_json(Path(normalization_path))
    if norm_payload.get("status") not in {"ok", "passed"}:
        raise ForgeError(
            ErrorCode.QUALITY_FAILED,
            "cannot record visual review for failed normalization",
            recoverable=True,
            context={"status": norm_payload.get("status")},
        )

    raw_checks = load_json(Path(checks_path))
    if not isinstance(raw_checks, dict):
        raise TypeError("checks payload must be a JSON object")
    if "checks" in raw_checks and isinstance(raw_checks["checks"], dict):
        checks_map = dict(raw_checks["checks"])
        reviewer = str(raw_checks.get("reviewer") or "user")
        notes = raw_checks.get("notes")
    else:
        checks_map = dict(raw_checks)
        reviewer = "user"
        notes = None

    required_keys = (
        REQUIRED_CHARACTER_REVIEW_CHECKS
        if request.category is MeshCategory.CHARACTER
        else REQUIRED_MESH_REVIEW_CHECKS
    )
    missing = [key for key in required_keys if key not in checks_map]
    failed = [key for key, value in checks_map.items() if value is not True]
    if missing or failed:
        raise ForgeError(
            ErrorCode.QUALITY_FAILED,
            "mesh visual review failed or is missing required checks",
            recoverable=True,
            context={"missing": missing, "failed": failed},
        )

    record = MeshReviewRecord(
        schema_version=1,
        asset_id=request.asset_id,
        category=request.category,
        checks={str(k): bool(v) for k, v in checks_map.items()},
        passed=True,
        reviewer=reviewer,
        reviewed_at=now,
        notes=str(notes) if notes is not None else None,
    )
    dump_json(Path(out_path), record.to_dict())
    return record.to_dict()


def _engine_axes(engine: TargetEngine) -> tuple[str, str]:
    if engine is TargetEngine.UNITY:
        return ("-Z", "Y")
    if engine is TargetEngine.UNREAL:
        return ("+X", "Z")
    return ("+Z", "Y")


def validate_and_publish_mesh(
    request_path: Path,
    raw_mesh_path: Path,
    normalization_path: Path,
    review_path: Path,
    *,
    repo_root: Path,
    final_dir: Path,
    state_path: Path,
    now: str,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    norm_file = Path(normalization_path).resolve()
    out_dir = norm_file.parent
    final = Path(final_dir).resolve()

    request = load_json(Path(request_path), MeshRequest.from_dict)
    raw_mesh = load_json(Path(raw_mesh_path), RawMeshRecord.from_dict)
    normalize_report = load_json(norm_file)
    review = load_json(Path(review_path), MeshReviewRecord.from_dict)
    state = load_job(Path(state_path))

    if review.asset_id != request.asset_id or not review.passed:
        raise ForgeError(
            ErrorCode.QUALITY_FAILED,
            "mesh visual review did not pass for this asset",
            recoverable=True,
        )
    required_keys = (
        REQUIRED_CHARACTER_REVIEW_CHECKS
        if request.category is MeshCategory.CHARACTER
        else REQUIRED_MESH_REVIEW_CHECKS
    )
    if any(review.checks.get(key) is not True for key in required_keys):
        raise ForgeError(
            ErrorCode.QUALITY_FAILED,
            "mesh visual review is missing passing required checks",
            recoverable=True,
        )

    quality_report = assess_mesh_normalization(
        request,
        raw_mesh,
        normalize_report,
        repo_root=root,
        out_dir=out_dir,
    )
    if quality_report["status"] != "passed":
        raise ForgeError(
            ErrorCode.QUALITY_FAILED,
            "mesh hard quality gates failed",
            recoverable=True,
            context={"failed_gates": quality_report["failed_gates"]},
        )

    final.mkdir(parents=True, exist_ok=True)
    published_assets: list[dict[str, str]] = []
    published_rel_paths: list[str] = []

    def _copy_to_final(src_rel_or_abs: str, dest_subpath: str) -> tuple[Path, str]:
        src = _resolve_artifact_path(src_rel_or_abs, out_dir=out_dir, repo_root=root)
        dest = (final / dest_subpath).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src != dest:
            shutil.copy2(src, dest)
        digest = sha256_file(dest)
        if dest.is_relative_to(root):
            published_rel_paths.append(
                normalize_repo_relative_path(dest.relative_to(root).as_posix(), field_name="artifact_paths")
            )
        return dest, digest

    for export in quality_report["exports"]:
        fmt = str(export["format"]).lower()
        dest_name = f"{request.asset_id}.{fmt}"
        _, digest = _copy_to_final(str(export["path"]), dest_name)
        published_assets.append(
            {
                "role": "mesh",
                "format": fmt,
                "path": dest_name,
                "sha256": digest,
            }
        )

    for idx, tex in enumerate(quality_report.get("textures") or []):
        tex_path = str(tex.get("path") or "")
        if not tex_path:
            continue
        resolved_tex = _resolve_artifact_path(tex_path, out_dir=out_dir, repo_root=root)
        if resolved_tex.is_file():
            tex_dest = f"textures/{resolved_tex.name}"
            _, digest = _copy_to_final(tex_path, tex_dest)
            published_assets.append(
                {
                    "role": f"texture-{idx}",
                    "format": resolved_tex.suffix.lstrip(".").lower() or "png",
                    "path": tex_dest,
                    "sha256": digest,
                }
            )

    for view, info in quality_report["renders"].items():
        _copy_to_final(info["path"], f"renders/{view}.png")

    review_sheet_final: str | None = None
    if quality_report.get("review_sheet"):
        sheet_src = _resolve_artifact_path(str(quality_report["review_sheet"]), out_dir=out_dir, repo_root=root)
        if sheet_src.is_file():
            _copy_to_final(str(quality_report["review_sheet"]), "renders/review-sheet.png")
            review_sheet_final = "renders/review-sheet.png"

    quality_file = final / "quality-report.json"
    review_file = final / "mesh-review.json"
    manifest_file = final / "unity-mesh-manifest.json"
    dump_json(quality_file, quality_report)
    dump_json(review_file, review.to_dict())

    forward_axis, up_axis = _engine_axes(request.target_engine)
    manifest = UnityMeshManifest(
        schema_version=1,
        asset_id=request.asset_id,
        category=request.category,
        target_engine=request.target_engine,
        assets=tuple(published_assets),
        scale_factor=1.0,
        forward_axis=forward_axis,
        up_axis=up_axis,
        pivot_preset=request.pivot_preset,
        collider_object_name=quality_report.get("collider_object_name"),
        humanoid_rig_ready=bool(
            request.category is MeshCategory.CHARACTER
            and request.character_spec is not None
            and request.character_spec.humanoid_rig_check
        ),
        review_sheet=review_sheet_final,
        quality_report="quality-report.json",
    )
    dump_json(manifest_file, manifest.to_dict())

    for meta_file in (quality_file, review_file, manifest_file):
        if meta_file.resolve().is_relative_to(root):
            published_rel_paths.append(
                normalize_repo_relative_path(meta_file.resolve().relative_to(root).as_posix(), field_name="artifact_paths")
            )

    if state.status is JobStatus.VERIFYING:
        completed = transition_job(state, JobStatus.COMPLETED, now=now)
        completed = replace(completed, artifact_paths=tuple(dict.fromkeys(published_rel_paths)))
        save_job(Path(state_path), completed)
        state = completed

    return {
        "schema_version": 1,
        "status": state.status.value,
        "asset_id": request.asset_id,
        "final_dir": str(final),
        "quality_report": quality_report,
        "unity_manifest": manifest.to_dict(),
    }
