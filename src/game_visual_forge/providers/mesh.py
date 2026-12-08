from __future__ import annotations

import shutil
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from game_visual_forge.contracts.job import JobStatus
from game_visual_forge.contracts.mesh import (
    MESH_INPUT_FORMATS,
    MeshAttempt,
    MeshCategory,
    MeshConfirmation,
    MeshCostQuote,
    MeshHostTool,
    MeshRequest,
    RawMeshRecord,
)
from game_visual_forge.contracts.pathing import normalize_repo_relative_path
from game_visual_forge.contracts.serialization import dump_json, load_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs import fingerprint_request, load_job, save_job, transition_job
from game_visual_forge.jobs.transitions import select_image_source
from game_visual_forge.processing.images import sha256_file
from game_visual_forge.providers.image_http import file_lock, repo_path
from game_visual_forge.routing.mesh import build_mesh_prompt_package


def _resolve_existing_path(path: Path, repo_root: Path) -> Path:
    if path.is_absolute():
        return path.resolve()
    candidate = (repo_root.resolve() / path).resolve()
    if candidate.exists():
        return candidate
    return path.resolve()


def _load_state_and_prepare(state_path: Path, provider: str, now: str) -> None:
    state = load_job(state_path)
    if state.status is JobStatus.NEEDS_USER_ACTION:
        state = transition_job(replace(state, provider=None), JobStatus.READY, now=now)
    updated = select_image_source(state, provider, now=now)
    save_job(state_path, updated)


def prepare_mesh_attempt(
    request_path: Path,
    decision_path: Path,
    out_path: Path,
    *,
    repo_root: Path,
    now: str,
    concept_image_path: Path | None = None,
    parameters_path: Path | None = None,
    model: str | None = None,
    provider: str | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    request = load_json(Path(request_path), MeshRequest.from_dict)
    fingerprint = fingerprint_request(request.to_dict())
    decision = load_json(Path(decision_path))
    if (
        decision.get("request_fingerprint") != fingerprint
        or decision.get("selected_source") != "mcp-host"
        or decision.get("requires_user_selection")
        or not decision.get("requires_paid_confirmation")
    ):
        raise ForgeError(
            ErrorCode.INVALID_REQUEST,
            "mesh source decision is not an approved mcp-host route for this request",
            recoverable=True,
        )

    host_tool = MeshHostTool(str(decision["host_tool"]))
    parameters: dict[str, Any] = load_json(Path(parameters_path)) if parameters_path else {}
    if not isinstance(parameters, dict):
        raise TypeError("parameters must be a JSON object")

    chosen_provider = (
        provider
        or parameters.pop("provider", None)
        or ("meshy" if host_tool is MeshHostTool.MESHY_MCP else "meshy")
    )

    prompts = build_mesh_prompt_package(request)
    eff_concept = concept_image_path or (
        Path(request.concept_image_path) if request.concept_image_path else None
    )
    if eff_concept is not None:
        resolved_concept = _resolve_existing_path(eff_concept, root)
        if not resolved_concept.is_file():
            raise ForgeError(
                ErrorCode.IMAGE_UNREADABLE,
                f"concept image not found: {eff_concept}",
                recoverable=True,
            )
        if not resolved_concept.is_relative_to(root):
            raise ForgeError(
                ErrorCode.INVALID_REQUEST,
                "concept image must reside inside the repository root",
                recoverable=True,
            )
        parameters["concept_image_path"] = normalize_repo_relative_path(
            resolved_concept.relative_to(root).as_posix(),
            field_name="concept_image_path",
        )
        parameters["concept_image_sha256"] = sha256_file(resolved_concept)

    parameters.setdefault("prompt", prompts["mesh_prompt"])
    if model is not None:
        parameters["model"] = model
    if request.category is MeshCategory.CHARACTER and request.character_spec is not None:
        parameters.setdefault("pose_mode", request.character_spec.pose_mode.value)
    parameters.setdefault("quality", "standard")
    parameters.setdefault("target_polycount", request.poly_budget_tris)

    attempt = MeshAttempt.create(
        attempt_id=f"mesh-{request.asset_id}-{uuid.uuid4().hex[:12]}",
        provider=str(chosen_provider),
        host_tool=host_tool,
        parameters=parameters,
        request_fingerprint=fingerprint,
        now=now,
    )
    dump_json(Path(out_path), attempt.to_dict())
    if state_path is not None and Path(state_path).is_file():
        _load_state_and_prepare(Path(state_path), attempt.provider, now)
    return attempt.to_dict()


def confirm_mesh_attempt(
    attempt_path: Path,
    quote_path: Path,
    out_path: Path,
    *,
    now: str,
    state_path: Path | None = None,
) -> dict[str, Any]:
    attempt = load_json(Path(attempt_path), MeshAttempt.from_dict)
    if attempt.status != "prepared":
        raise ForgeError(
            ErrorCode.CONFIRMATION_STALE,
            f"cannot confirm attempt in status {attempt.status}",
            recoverable=False,
            context={"attempt_id": attempt.attempt_id, "status": attempt.status},
        )
    quote = load_json(Path(quote_path), MeshCostQuote.from_dict)
    confirmation = MeshConfirmation.create(attempt=attempt, quote=quote, confirmed_at=now)
    dump_json(Path(out_path), confirmation.to_dict())
    if state_path is not None and Path(state_path).is_file():
        state = load_job(Path(state_path))
        if state.status is JobStatus.AWAITING_CONFIRMATION:
            save_job(Path(state_path), transition_job(state, JobStatus.READY, now=now))
    return confirmation.to_dict()


def _build_host_tool_arguments(attempt: MeshAttempt) -> dict[str, Any]:
    params = dict(attempt.parameters)
    if attempt.host_tool is MeshHostTool.BLENDER_MCP:
        args: dict[str, Any] = {
            "provider": attempt.provider if attempt.provider in {"tripo", "hunyuan3d", "hyper3d", "meshy"} else "auto",
            "quality": params.get("quality", "standard"),
        }
        if params.get("concept_image_path"):
            args["image"] = params["concept_image_path"]
        else:
            args["prompt"] = params["prompt"]
        if params.get("pose_mode") and args["provider"] == "meshy":
            args["pose_mode"] = params["pose_mode"]
        return args
    if attempt.host_tool is MeshHostTool.UNITY_MCP:
        args = {
            "action": "generate",
            "provider": attempt.provider,
            "mode": "image" if params.get("concept_image_path") else "text",
            "prompt": params.get("prompt"),
            "format": "glb",
            "texture": True,
        }
        if params.get("concept_image_path"):
            args["image_path"] = params["concept_image_path"]
        return args
    return {
        "prompt": params.get("prompt"),
        "image_path": params.get("concept_image_path"),
        "pose_mode": params.get("pose_mode"),
        "target_polycount": params.get("target_polycount"),
    }


def consume_mcp_confirmation(
    attempt_path: Path,
    confirmation_path: Path,
    *,
    now: str,
    state_path: Path | None = None,
) -> dict[str, Any]:
    attempt_file = Path(attempt_path)
    confirmation_file = Path(confirmation_path)
    with file_lock(attempt_file):
        attempt = load_json(attempt_file, MeshAttempt.from_dict)
        confirmation = load_json(confirmation_file, MeshConfirmation.from_dict)
        if attempt.status in {"submitting", "running", "submission_unknown", "completed"}:
            raise ForgeError(
                ErrorCode.CONFIRMATION_STALE,
                "mesh attempt already started or completed; resume the existing job instead of resubmitting",
                recoverable=True,
                context={
                    "attempt_id": attempt.attempt_id,
                    "status": attempt.status,
                    "external_job_id": attempt.external_job_id,
                },
            )
        if attempt.status != "prepared":
            raise ForgeError(
                ErrorCode.CONFIRMATION_STALE,
                f"cannot consume confirmation for attempt in status {attempt.status}",
                recoverable=False,
                context={
                    "attempt_id": attempt.attempt_id,
                    "status": attempt.status,
                    "external_job_id": attempt.external_job_id,
                },
            )
        if confirmation.consumed_at is not None:
            raise ForgeError(
                ErrorCode.CONFIRMATION_STALE,
                "mesh confirmation has already been consumed; resume the existing job instead of resubmitting",
                recoverable=True,
                context={
                    "attempt_id": attempt.attempt_id,
                    "status": attempt.status,
                    "external_job_id": attempt.external_job_id,
                },
            )
        try:
            consumed = confirmation.authorize_attempt(attempt, now=now)
        except ValueError as error:
            raise ForgeError(
                ErrorCode.CONFIRMATION_STALE,
                str(error),
                recoverable=False,
                context={
                    "attempt_id": attempt.attempt_id,
                    "status": attempt.status,
                    "external_job_id": attempt.external_job_id,
                },
            ) from error

        updated_attempt = replace(attempt, status="submitting", updated_at=now)
        if state_path is not None and Path(state_path).is_file():
            state = load_job(Path(state_path))
            save_job(Path(state_path), transition_job(state, JobStatus.SUBMITTING, now=now))
        dump_json(confirmation_file, consumed.to_dict())
        dump_json(attempt_file, updated_attempt.to_dict())

    return {
        "schema_version": 1,
        "proceed": True,
        "attempt_id": updated_attempt.attempt_id,
        "status": updated_attempt.status,
        "provider": updated_attempt.provider,
        "host_tool": updated_attempt.host_tool.value,
        "arguments": _build_host_tool_arguments(updated_attempt),
    }


def _store_downloaded_mesh(
    downloaded_mesh: Path,
    *,
    root: Path,
    raw_dir: Path,
    asset_id: str,
) -> tuple[str, str, str]:
    src = downloaded_mesh if downloaded_mesh.is_absolute() else (root / downloaded_mesh)
    src = src.resolve()
    if not src.is_file():
        raise ForgeError(
            ErrorCode.IO_ERROR,
            f"downloaded mesh does not exist: {downloaded_mesh}",
            recoverable=True,
        )
    ext = src.suffix.lower().lstrip(".")
    if ext not in MESH_INPUT_FORMATS:
        raise ForgeError(
            ErrorCode.INVALID_REQUEST,
            f"unsupported downloaded mesh format: {src.suffix}",
            recoverable=True,
        )
    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = (raw_dir / f"{asset_id}-raw.{ext}").resolve()
    if src != dest:
        shutil.copy2(src, dest)
    if not dest.is_relative_to(root):
        raise ForgeError(
            ErrorCode.INVALID_REQUEST,
            "raw mesh destination must reside inside the repository root",
            recoverable=False,
        )
    rel = normalize_repo_relative_path(dest.relative_to(root).as_posix(), field_name="raw_mesh.path")
    return rel, sha256_file(dest), ext


def record_mcp_job(
    attempt_path: Path,
    *,
    status: str,
    repo_root: Path,
    now: str,
    external_job_id: str | None = None,
    downloaded_mesh: Path | None = None,
    state_path: Path | None = None,
    raw_out_path: Path | None = None,
) -> dict[str, Any]:
    if status not in {"running", "completed", "failed", "unknown"}:
        raise ValueError(f"unsupported mcp job status: {status}")
    root = Path(repo_root).resolve()
    attempt_file = Path(attempt_path)

    with file_lock(attempt_file):
        attempt = load_json(attempt_file, MeshAttempt.from_dict)
        if attempt.status == "prepared":
            raise ForgeError(
                ErrorCode.CONFIRMATION_REQUIRED,
                "confirmation must be consumed before recording an MCP job",
                recoverable=True,
            )
        if attempt.status == "completed":
            if external_job_id and attempt.external_job_id and external_job_id != attempt.external_job_id:
                raise ForgeError(
                    ErrorCode.INVALID_REQUEST,
                    "cannot re-record completed attempt for a different external_job_id",
                    recoverable=False,
                    context={
                        "existing_job_id": attempt.external_job_id,
                        "new_job_id": external_job_id,
                    },
                )
            if status != "completed":
                raise ForgeError(
                    ErrorCode.INVALID_REQUEST,
                    "cannot transition a completed attempt back to non-completed status",
                    recoverable=False,
                )

        if (
            attempt.external_job_id
            and external_job_id
            and external_job_id != attempt.external_job_id
        ):
            raise ForgeError(
                ErrorCode.INVALID_REQUEST,
                "external_job_id conflicts with previously recorded job handle",
                recoverable=False,
                context={
                    "existing_job_id": attempt.external_job_id,
                    "new_job_id": external_job_id,
                },
            )

        effective_job_id = external_job_id or attempt.external_job_id
        raw_record_dict: dict[str, Any] | None = None

        if status == "completed":
            if downloaded_mesh is None:
                raise ForgeError(
                    ErrorCode.INVALID_REQUEST,
                    "--downloaded-mesh is required when status=completed",
                    recoverable=True,
                )
            asset_id = (
                load_job(Path(state_path)).asset_id
                if state_path is not None and Path(state_path).is_file()
                else attempt.attempt_id
            )
            out_raw_json = Path(raw_out_path) if raw_out_path else (attempt_file.parent / "raw-mesh.json")
            raw_dir = out_raw_json.parent / "raw"
            rel_path, digest, fmt = _store_downloaded_mesh(
                Path(downloaded_mesh),
                root=root,
                raw_dir=raw_dir,
                asset_id=asset_id,
            )
            raw_record = RawMeshRecord(
                schema_version=1,
                asset_id=asset_id,
                path=rel_path,
                sha256=digest,
                format=fmt,
                origin="mcp-host",
                ingested_at=now,
                source_path=str(downloaded_mesh),
                attempt_id=attempt.attempt_id,
                external_job_id=effective_job_id,
            )
            raw_record_dict = raw_record.to_dict()
            dump_json(out_raw_json, raw_record_dict)

        mapped_status = "submission_unknown" if status == "unknown" else status
        updated_attempt = replace(
            attempt,
            status=mapped_status,
            external_job_id=effective_job_id,
            updated_at=now,
        )
        dump_json(attempt_file, updated_attempt.to_dict())

        if state_path is not None and Path(state_path).is_file():
            state = load_job(Path(state_path))
            if status in {"running", "completed"}:
                if state.status in {JobStatus.SUBMITTING, JobStatus.SUBMISSION_UNKNOWN}:
                    next_state = transition_job(
                        state,
                        JobStatus.RUNNING,
                        now=now,
                        external_task_id=effective_job_id,
                    )
                elif state.status is JobStatus.RUNNING:
                    next_state = replace(
                        state,
                        updated_at=now,
                        external_task_id=effective_job_id or state.external_task_id,
                    )
                else:
                    raise ValueError(f"cannot record running/completed job from {state.status.value}")
            elif status == "unknown":
                target = (
                    JobStatus.SUBMISSION_UNKNOWN
                    if state.status is JobStatus.SUBMITTING
                    else JobStatus.GENERATION_UNKNOWN
                )
                next_state = transition_job(
                    state,
                    target,
                    now=now,
                    external_task_id=effective_job_id,
                    error_code=ErrorCode.SUBMISSION_UNKNOWN.value,
                )
            else:
                next_state = transition_job(
                    state,
                    JobStatus.FAILED,
                    now=now,
                    external_task_id=effective_job_id,
                    error_code=ErrorCode.PROVIDER_UNAVAILABLE.value,
                )
            save_job(Path(state_path), next_state)

    result: dict[str, Any] = {
        "schema_version": 1,
        "attempt": updated_attempt.to_dict(),
    }
    if raw_record_dict is not None:
        result["raw_mesh"] = raw_record_dict
    return result


def show_mesh_attempt(attempt_path: Path) -> dict[str, Any]:
    return load_json(Path(attempt_path), MeshAttempt.from_dict).to_dict()
