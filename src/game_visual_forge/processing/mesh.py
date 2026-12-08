from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from game_visual_forge.contracts.job import JobState, JobStatus
from game_visual_forge.contracts.mesh import (
    MESH_INPUT_FORMATS,
    MeshCategory,
    MeshPreflightReport,
    MeshRequest,
    RawMeshRecord,
)
from game_visual_forge.contracts.pathing import normalize_repo_relative_path
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import fingerprint_request, load_job, save_job, transition_job
from game_visual_forge.processing.images import sha256_file
from game_visual_forge.quality.mesh import assess_mesh_normalization
from game_visual_forge.routing.mesh import build_mesh_prompt_package, route_mesh


_BLENDER_VERSION_RE = re.compile(r"Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)
_MIN_BLENDER_VERSION = (3, 6)


def _repo_root_from_module() -> Path:
    return Path(__file__).resolve().parents[3]


def _blender_script_path(repo_root: Path) -> Path:
    return (Path(repo_root).resolve() / "skills" / "forge-3d-asset" / "scripts" / "blender_normalize.py").resolve()


def _parse_blender_version(output: str) -> tuple[str | None, bool]:
    match = _BLENDER_VERSION_RE.search(output or "")
    if not match:
        return None, False
    major, minor = int(match.group(1)), int(match.group(2))
    patch = int(match.group(3)) if match.group(3) else 0
    version_str = f"{major}.{minor}.{patch}"
    return version_str, (major, minor) >= _MIN_BLENDER_VERSION


def discover_blender_executable(
    explicit_path: Path | None = None,
    *,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    glob_fn: Callable[[str], list[str]] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Read-only probe for a local Blender CLI >= 3.6."""
    eff_env = os.environ if env is None else env
    eff_which = shutil.which if which is None else which
    eff_glob = glob.glob if glob_fn is None else glob_fn
    eff_run = subprocess.run if runner is None else runner

    candidates: list[str] = []
    if explicit_path is not None:
        candidates.append(str(explicit_path))
    env_blender = eff_env.get("BLENDER_EXECUTABLE")
    if env_blender:
        candidates.append(env_blender)
    which_blender = eff_which("blender")
    if which_blender:
        candidates.append(which_blender)
    for pattern in (
        "C:/Program Files/Blender Foundation/Blender*/blender.exe",
        "/Applications/Blender.app/Contents/MacOS/Blender",
        "/usr/bin/blender",
    ):
        for hit in sorted(eff_glob(pattern), reverse=True):
            candidates.append(hit)

    seen: set[str] = set()
    for raw in candidates:
        if raw in seen:
            continue
        seen.add(raw)
        path_obj = Path(raw)
        if not path_obj.is_file():
            continue
        try:
            proc = eff_run(
                [str(path_obj), "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        version_str, supported = _parse_blender_version((proc.stdout or "") + "\n" + (proc.stderr or ""))
        if proc.returncode == 0 and version_str is not None:
            return {
                "path": str(path_obj),
                "version": version_str,
                "supported": supported,
            }
    return {"path": None, "version": None, "supported": False}


def preflight_mesh_environment(
    capabilities_path: Path | None = None,
    *,
    blender_executable: Path | None = None,
    out_path: Path | None = None,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    glob_fn: Callable[[str], list[str]] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Perform strictly read-only environment discovery for forge-3d-asset."""
    eff_env = os.environ if env is None else env
    raw_caps = load_json(Path(capabilities_path)) if capabilities_path else {}
    if not isinstance(raw_caps, dict):
        raise TypeError("capabilities JSON must be an object")

    host = {
        "blender_mcp": bool(raw_caps.get("blender_mcp", False)),
        "unity_mcp": bool(raw_caps.get("unity_mcp", False)),
        "meshy_mcp": bool(raw_caps.get("meshy_mcp", False)),
        "tripo_mcp": bool(raw_caps.get("tripo_mcp", False)),
        "native_image": [str(item) for item in (raw_caps.get("native_image") or [])],
    }
    blender_cli = discover_blender_executable(
        blender_executable,
        env=eff_env,
        which=which,
        glob_fn=glob_fn,
        runner=runner,
    )
    api_keys_present = {
        "meshy": bool((eff_env.get("MESHY_API_KEY") or "").strip()),
        "tripo": bool((eff_env.get("TRIPO_API_KEY") or "").strip()),
    }

    has_blender = host["blender_mcp"] or bool(blender_cli["supported"])
    has_host_gen = any(host[k] for k in ("blender_mcp", "unity_mcp", "meshy_mcp", "tripo_mcp"))
    has_any_3d = has_host_gen or any(api_keys_present.values())

    if host["blender_mcp"]:
        tier = "tier1_live_mcp"
    elif blender_cli["supported"]:
        tier = "tier2_headless_cli"
    elif has_any_3d:
        tier = "tier3_unprocessed_3d"
    else:
        tier = "tier4_bare"

    missing: list[str] = []
    if not has_blender:
        missing.append("blender-mcp or Blender CLI >= 3.6")
    if not has_host_gen:
        missing.append("host 3D generator MCP (blender-mcp, unityMCP, or meshy-mcp)")

    if tier == "tier1_live_mcp":
        guidance = "Live blender-mcp detected. Full interactive generation, normalization, and 4-view look review are available."
    elif tier == "tier2_headless_cli":
        guidance = "Headless Blender CLI >= 3.6 detected. Normalization and 4-view rendering work locally; supply an existing mesh, use a connected 3D MCP, or export an offline handoff bundle."
    elif tier == "tier3_unprocessed_3d":
        guidance = "A 3D generation route exists, but neither blender-mcp nor Blender CLI >= 3.6 was found. Normalize via guided setup or offline handoff before final validation."
    else:
        guidance = (
            "Bare environment detected (no Blender MCP/CLI >= 3.6 and no connected 3D generator MCP). "
            "Offer the user three choices without installing anything automatically: "
            "(1) authorize guided setup, (2) generate an offline handoff bundle (`mesh handoff`), "
            "or (3) provide an existing mesh once Blender is available."
        )

    report = MeshPreflightReport(
        schema_version=1,
        tier=tier,
        host=host,
        blender_cli=blender_cli,
        api_keys_present=api_keys_present,
        missing=tuple(missing),
        guidance=guidance,
    ).to_dict()
    if out_path is not None:
        dump_json(Path(out_path), report)
    return report


def plan_mesh_request(request_path: Path, out_dir: Path, *, now: str) -> dict[str, Any]:
    request = load_json(Path(request_path), MeshRequest.from_dict)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    fingerprint = fingerprint_request(request.to_dict())
    prompts = build_mesh_prompt_package(request)
    plan = {
        "schema_version": 1,
        "status": "planned",
        "created_at": now,
        "request_fingerprint": fingerprint,
        "request": request.to_dict(),
        "prompt_package": prompts,
        "references": [
            "skills/forge-3d-asset/references/character-pose-and-quality.md",
            "skills/forge-3d-asset/references/blender-and-mcp-workflow.md",
        ],
    }
    state = JobState(
        schema_version=1,
        job_id=f"job-{request.asset_id}",
        asset_id=request.asset_id,
        status=JobStatus.PLANNED,
        created_at=now,
        updated_at=now,
        request_fingerprint=fingerprint,
    )
    dump_json(out / "mesh-plan.json", plan)
    save_job(out / "job-state.json", state)
    return plan


def route_mesh_command(
    request_path: Path,
    preflight_path: Path,
    *,
    selection: str | None = None,
    backend: str | None = None,
    out_path: Path,
    state_path: Path,
    now: str,
) -> dict[str, Any]:
    request = load_json(Path(request_path), MeshRequest.from_dict)
    preflight = load_json(Path(preflight_path), MeshPreflightReport.from_dict)
    decision = route_mesh(request, preflight, selection=selection, backend=backend)
    dump_json(Path(out_path), decision)

    state_file = Path(state_path)
    if state_file.is_file():
        state = load_job(state_file)
        if state.status is JobStatus.NEEDS_USER_ACTION:
            state = transition_job(replace(state, provider=None), JobStatus.READY, now=now)
        if decision["status"] in {"needs_user_action", "blocked"}:
            if state.status in {JobStatus.PLANNED, JobStatus.READY}:
                state = transition_job(state, JobStatus.NEEDS_USER_ACTION, now=now)
        elif decision["selected_source"] in {"existing-file", "handoff"}:
            if state.status is JobStatus.PLANNED:
                state = transition_job(replace(state, provider=None), JobStatus.READY, now=now)
        save_job(state_file, state)
    return decision


def ingest_mesh_source(
    request_path: Path,
    decision_path: Path,
    mesh_path: Path,
    *,
    attempt_path: Path | None = None,
    repo_root: Path,
    out_path: Path,
    state_path: Path,
    now: str,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    request = load_json(Path(request_path), MeshRequest.from_dict)
    decision = load_json(Path(decision_path))
    source_type = decision.get("selected_source")
    out_file = Path(out_path).resolve()
    state = load_job(Path(state_path))

    if source_type == "mcp-host":
        if attempt_path is not None:
            attempt = load_json(Path(attempt_path))
            if attempt.get("status") != "completed":
                raise ForgeError(
                    ErrorCode.INVALID_REQUEST,
                    "mcp-host attempt must be completed before ingest",
                    recoverable=True,
                )
        raw_src = Path(mesh_path) if Path(mesh_path).is_absolute() else (root / mesh_path)
        raw_src = raw_src.resolve()
        if not raw_src.is_file():
            raise ForgeError(ErrorCode.IO_ERROR, f"mesh file not found: {mesh_path}", recoverable=True)
        ext = raw_src.suffix.lower().lstrip(".")
        if ext not in MESH_INPUT_FORMATS:
            raise ForgeError(ErrorCode.INVALID_REQUEST, f"unsupported mesh format: {raw_src.suffix}", recoverable=True)
        raw_dir = out_file.parent / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        dest = (raw_dir / f"{request.asset_id}-raw.{ext}").resolve()
        if raw_src != dest:
            shutil.copy2(raw_src, dest)
        if not dest.is_relative_to(root):
            raise ForgeError(ErrorCode.INVALID_REQUEST, "ingested mesh must reside inside repo_root", recoverable=False)
        rel = normalize_repo_relative_path(dest.relative_to(root).as_posix(), field_name="raw_mesh.path")
        record = RawMeshRecord(
            schema_version=1,
            asset_id=request.asset_id,
            path=rel,
            sha256=sha256_file(dest),
            format=ext,
            origin="mcp-host",
            ingested_at=now,
            source_path=str(mesh_path),
            attempt_id=attempt_path.name if attempt_path else None,
        )
        dump_json(out_file, record.to_dict())
        if state.status is JobStatus.READY:
            save_job(Path(state_path), transition_job(state, JobStatus.RUNNING, now=now))
        return record.to_dict()

    if source_type != "existing-file":
        raise ForgeError(
            ErrorCode.INVALID_REQUEST,
            f"mesh ingest supports existing-file or mcp-host decisions, got {source_type!r}",
            recoverable=True,
        )

    src = Path(mesh_path) if Path(mesh_path).is_absolute() else (root / mesh_path)
    src = src.resolve()
    if not src.is_file():
        raise ForgeError(ErrorCode.IO_ERROR, f"mesh file not found: {mesh_path}", recoverable=True)
    ext = src.suffix.lower().lstrip(".")
    if ext not in MESH_INPUT_FORMATS:
        raise ForgeError(ErrorCode.INVALID_REQUEST, f"unsupported mesh format: {src.suffix}", recoverable=True)

    raw_dir = out_file.parent / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = (raw_dir / f"{request.asset_id}-raw.{ext}").resolve()
    if src != dest:
        shutil.copy2(src, dest)
    if not dest.is_relative_to(root):
        raise ForgeError(ErrorCode.INVALID_REQUEST, "ingested mesh must reside inside repo_root", recoverable=False)

    rel = normalize_repo_relative_path(dest.relative_to(root).as_posix(), field_name="raw_mesh.path")
    record = RawMeshRecord(
        schema_version=1,
        asset_id=request.asset_id,
        path=rel,
        sha256=sha256_file(dest),
        format=ext,
        origin="existing-file",
        ingested_at=now,
        source_path=str(mesh_path),
    )
    dump_json(out_file, record.to_dict())
    if state.status is JobStatus.PLANNED:
        state = transition_job(replace(state, provider=None), JobStatus.READY, now=now)
    if state.status is JobStatus.READY:
        save_job(Path(state_path), transition_job(state, JobStatus.RUNNING, now=now))
    return record.to_dict()


def _build_normalize_config(
    request: MeshRequest,
    raw_mesh: RawMeshRecord | None,
    *,
    repo_root: Path,
    out_dir: Path,
    live_session: bool,
) -> dict[str, Any]:
    input_abs: str | None = None
    input_sha: str | None = None
    if raw_mesh is not None:
        input_abs = str((Path(repo_root).resolve() / raw_mesh.path).resolve())
        input_sha = raw_mesh.sha256
    return {
        "schema_version": 1,
        "asset_id": request.asset_id,
        "category": request.category.value,
        "input_path": input_abs,
        "input_sha256": input_sha,
        "out_dir": str(Path(out_dir).resolve()),
        "target_height_m": request.target_height_m,
        "pivot_preset": request.pivot_preset,
        "rotate_z_deg": request.rotate_z_deg,
        "target_engine": request.target_engine.value,
        "poly_budget_tris": request.poly_budget_tris,
        "collider_mode": request.collider_mode.value if request.collider_mode else "none",
        "export_formats": list(request.export_formats or ()),
        "character_spec": request.character_spec.to_dict() if request.character_spec else None,
        "live_session": live_session,
    }


def _stitch_review_sheet(report: dict[str, Any], *, out_dir: Path) -> str | None:
    renders = report.get("renders") or {}
    views = ("front", "side", "back", "top")
    if not all(isinstance(renders.get(v), dict) and renders[v].get("path") for v in views):
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    paths = {v: (out_dir / str(renders[v]["path"])).resolve() for v in views}
    if not all(p.is_file() for p in paths.values()):
        return None

    tiles: dict[str, Image.Image] = {}
    try:
        for view, path in paths.items():
            with Image.open(path) as img:
                tiles[view] = img.convert("RGBA")
        w, h = next(iter(tiles.values())).size
        sheet = Image.new("RGBA", (w * 2, h * 2), (128, 128, 128, 255))
        positions = {
            "front": (0, 0),
            "side": (w, 0),
            "back": (0, h),
            "top": (w, h),
        }
        labels = {
            "front": "FRONT (-Y/+Z)",
            "side": "RIGHT (+X)",
            "back": "BACK (+Y)",
            "top": "TOP (+Z)",
        }
        draw = ImageDraw.Draw(sheet)
        for view, pos in positions.items():
            sheet.paste(tiles[view], pos)
            draw.rectangle([pos[0] + 8, pos[1] + 8, pos[0] + 150, pos[1] + 28], fill=(20, 20, 20, 190))
            draw.text((pos[0] + 14, pos[1] + 12), labels[view], fill=(245, 245, 245, 255))
        sheet_rel = "renders/review-sheet.png"
        sheet_path = (out_dir / sheet_rel).resolve()
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(sheet_path)
        return sheet_rel
    finally:
        for img in tiles.values():
            img.close()


def normalize_mesh(
    request_path: Path,
    raw_mesh_path: Path,
    *,
    mode: str,
    blender_executable: Path | None = None,
    report_path: Path | None = None,
    repo_root: Path,
    out_dir: Path,
    state_path: Path,
    now: str,
) -> dict[str, Any]:
    if mode not in {"cli", "prepare-mcp", "ingest-mcp"}:
        raise ValueError(f"unsupported normalize mode: {mode}")

    root = Path(repo_root).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    request = load_json(Path(request_path), MeshRequest.from_dict)
    raw_mesh = load_json(Path(raw_mesh_path), RawMeshRecord.from_dict)

    config_file = out / "normalize-config.json"
    default_report_file = Path(report_path).resolve() if report_path else (out / "normalize-report.json")
    script_path = _blender_script_path(root)

    if mode == "prepare-mcp":
        cfg = _build_normalize_config(request, raw_mesh, repo_root=root, out_dir=out, live_session=True)
        dump_json(config_file, cfg)
        snippet = (
            f"import runpy; ns = runpy.run_path(r\"{script_path}\"); "
            f"ns[\"run_from_config_path\"](r\"{config_file}\", r\"{default_report_file}\", live_session=True)"
        )
        return {
            "schema_version": 1,
            "mode": "prepare-mcp",
            "config_path": str(config_file),
            "report_path": str(default_report_file),
            "snippet": snippet,
        }

    if mode == "cli":
        probe = discover_blender_executable(blender_executable)
        if not probe.get("path") or not probe.get("supported"):
            raise ForgeError(
                ErrorCode.DEPENDENCY_MISSING,
                "Blender CLI >= 3.6 is required for headless normalization",
                recoverable=True,
                context={"blender_cli": probe},
            )
        cfg = _build_normalize_config(request, raw_mesh, repo_root=root, out_dir=out, live_session=False)
        dump_json(config_file, cfg)
        proc = subprocess.run(
            [
                str(probe["path"]),
                "--background",
                "--factory-startup",
                "-noaudio",
                "--python-exit-code",
                "1",
                "--python",
                str(script_path),
                "--",
                "--config",
                str(config_file),
                "--report",
                str(default_report_file),
            ],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
        if not default_report_file.is_file():
            raise ForgeError(
                ErrorCode.PROCESSING_FAILED,
                "Blender normalization did not produce a report",
                recoverable=True,
                context={"returncode": proc.returncode, "stderr_tail": (proc.stderr or "")[-1000:]},
            )
        normalize_report = load_json(default_report_file)
        if proc.returncode != 0 and normalize_report.get("status") == "ok":
            normalize_report["status"] = "failed"
    else:
        if report_path is None or not default_report_file.is_file():
            raise ForgeError(
                ErrorCode.IO_ERROR,
                "normalize --mode ingest-mcp requires an existing --report file",
                recoverable=True,
            )
        normalize_report = load_json(default_report_file)

    review_sheet_rel = _stitch_review_sheet(normalize_report, out_dir=out)
    normalize_report["review_sheet"] = review_sheet_rel
    dump_json(default_report_file, normalize_report)

    quality_report = assess_mesh_normalization(
        request,
        raw_mesh,
        normalize_report,
        repo_root=root,
        out_dir=out,
    )
    dump_json(out / "quality-report.json", quality_report)

    state_file = Path(state_path)
    if state_file.is_file():
        state = load_job(state_file)
        if quality_report["status"] == "passed":
            if state.status in {JobStatus.RUNNING, JobStatus.NEEDS_ATTENTION}:
                state = transition_job(state, JobStatus.VERIFYING, now=now)
        else:
            if state.status is JobStatus.RUNNING:
                state = transition_job(
                    state,
                    JobStatus.NEEDS_ATTENTION,
                    now=now,
                    error_code=ErrorCode.QUALITY_FAILED.value,
                )
            elif state.status is JobStatus.NEEDS_ATTENTION:
                state = replace(state, updated_at=now, error_code=ErrorCode.QUALITY_FAILED.value)
        save_job(state_file, state)

    return {
        "schema_version": 1,
        "mode": mode,
        "status": quality_report["status"],
        "normalize_report_path": str(default_report_file),
        "quality_report_path": str(out / "quality-report.json"),
        "quality_report": quality_report,
    }


def create_mesh_handoff(
    request_path: Path,
    preflight_path: Path,
    *,
    concept_image: Path | None = None,
    repo_root: Path,
    out_dir: Path,
    state_path: Path,
    now: str,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    request = load_json(Path(request_path), MeshRequest.from_dict)
    preflight = load_json(Path(preflight_path), MeshPreflightReport.from_dict)
    handoff_dir = (Path(out_dir).resolve() / "offline-handoff").resolve()
    handoff_dir.mkdir(parents=True, exist_ok=True)

    script_src = _blender_script_path(root)
    script_dest = handoff_dir / "blender_normalize.py"
    if script_src.is_file():
        shutil.copy2(script_src, script_dest)

    cfg = _build_normalize_config(request, None, repo_root=root, out_dir=handoff_dir / "out", live_session=False)
    cfg["out_dir"] = "out"
    dump_json(handoff_dir / "normalize-config.json", cfg)

    prompts = build_mesh_prompt_package(request)
    dump_json(handoff_dir / "prompt-package.json", prompts)

    copied_concept: str | None = None
    if concept_image is not None:
        src_img = Path(concept_image) if Path(concept_image).is_absolute() else (root / concept_image)
        src_img = src_img.resolve()
        if not src_img.is_file():
            raise ForgeError(ErrorCode.IMAGE_UNREADABLE, f"concept image not found: {concept_image}", recoverable=True)
        dest_img = handoff_dir / f"concept-image{src_img.suffix.lower()}"
        shutil.copy2(src_img, dest_img)
        copied_concept = dest_img.name

    handoff_md = "\n".join(
        [
            f"# Offline 3D Handoff Bundle: {request.asset_id}",
            "",
            f"- **Category**: `{request.category.value}`",
            f"- **Target Height**: `{request.target_height_m}m` | **Pivot**: `{request.pivot_preset}` | **Poly Budget**: `{request.poly_budget_tris}` tris",
            f"- **Detected Environment Tier**: `{preflight.tier}`",
            "",
            "## Step 1: Generate Mesh in Meshy / Tripo Web UI",
            "",
            *(["Upload `concept-image` included in this folder for Image-to-3D." if copied_concept else "Use Text-to-3D or create a clean front-view concept image first."]),
            "",
            "**Positive Prompt:**",
            "```text",
            prompts["mesh_prompt"],
            "```",
            "",
            "**Negative Prompt:**",
            "```text",
            prompts["negative_prompt"],
            "```",
            "",
            "## Step 2: Normalize Locally in Blender",
            "",
            "Download the `.glb` / `.fbx` file into this folder (e.g., `downloaded.glb`), then run:",
            "",
            "```bash",
            "blender --background --factory-startup --python blender_normalize.py -- --config normalize-config.json --input <downloaded.glb> --out-dir out",
            "```",
            "",
            "This writes normalized exports, 4 orthographic review renders, and `normalize-report.json` inside `out/`.",
            "",
        ]
    )
    (handoff_dir / "HANDOFF.md").write_text(handoff_md, encoding="utf-8")

    state_file = Path(state_path)
    if state_file.is_file():
        state = load_job(state_file)
        if state.status in {JobStatus.PLANNED, JobStatus.READY}:
            save_job(state_file, transition_job(state, JobStatus.NEEDS_USER_ACTION, now=now))

    return {
        "schema_version": 1,
        "status": "needs_user_action",
        "asset_id": request.asset_id,
        "handoff_dir": str(handoff_dir),
        "concept_image": copied_concept,
        "command": "blender --background --factory-startup --python blender_normalize.py -- --config normalize-config.json --input <downloaded.glb> --out-dir out",
    }
