from __future__ import annotations

from pathlib import Path
from typing import Any

from game_visual_forge.contracts.mesh import MeshSourceType
from game_visual_forge.processing.mesh import (
    create_mesh_handoff,
    ingest_mesh_source,
    normalize_mesh,
    plan_mesh_request,
    preflight_mesh_environment,
    route_mesh_command,
)
from game_visual_forge.providers.mesh import (
    confirm_mesh_attempt,
    consume_mcp_confirmation,
    prepare_mesh_attempt,
    record_mcp_job,
    show_mesh_attempt,
)
from game_visual_forge.quality.mesh import record_mesh_review, validate_and_publish_mesh


def register_mesh_commands(commands: Any) -> None:
    mesh = commands.add_parser("mesh", help="3D mesh asset routing, Blender normalization, and validation")
    mesh_commands = mesh.add_subparsers(dest="mesh_command", required=True)

    preflight = mesh_commands.add_parser("preflight", help="Read-only 3D environment discovery")
    preflight.add_argument("--capabilities", type=Path)
    preflight.add_argument("--blender-executable", type=Path)
    preflight.add_argument("--out", type=Path)

    plan = mesh_commands.add_parser("plan", help="Plan a 3D mesh asset request")
    plan.add_argument("--request", type=Path, required=True)
    plan.add_argument("--out-dir", type=Path, required=True)
    plan.add_argument("--now", required=True)

    route = mesh_commands.add_parser("route", help="Route 3D asset source selection")
    route.add_argument("--request", type=Path, required=True)
    route.add_argument("--preflight", type=Path, required=True)
    route.add_argument("--selection", choices=[item.value for item in MeshSourceType])
    route.add_argument("--backend", choices=("api", "mcp-host"))
    route.add_argument("--out", type=Path, required=True)
    route.add_argument("--state", type=Path, required=True)
    route.add_argument("--now", required=True)

    handoff = mesh_commands.add_parser("handoff", help="Create zero-dependency offline 3D handoff bundle")
    handoff.add_argument("--request", type=Path, required=True)
    handoff.add_argument("--preflight", type=Path, required=True)
    handoff.add_argument("--concept-image", type=Path)
    handoff.add_argument("--repo-root", type=Path, required=True)
    handoff.add_argument("--out-dir", type=Path, required=True)
    handoff.add_argument("--state", type=Path, required=True)
    handoff.add_argument("--now", required=True)

    ingest = mesh_commands.add_parser("ingest", help="Ingest an existing or MCP-downloaded mesh")
    ingest.add_argument("--request", type=Path, required=True)
    ingest.add_argument("--decision", type=Path, required=True)
    ingest.add_argument("--mesh", type=Path, required=True)
    ingest.add_argument("--attempt", type=Path)
    ingest.add_argument("--repo-root", type=Path, required=True)
    ingest.add_argument("--out", type=Path, required=True)
    ingest.add_argument("--state", type=Path, required=True)
    ingest.add_argument("--now", required=True)

    normalize = mesh_commands.add_parser("normalize", help="Normalize mesh via Blender CLI or live MCP")
    normalize.add_argument("--request", type=Path, required=True)
    normalize.add_argument("--raw-mesh", type=Path, required=True)
    normalize.add_argument("--mode", choices=("cli", "prepare-mcp", "ingest-mcp"), required=True)
    normalize.add_argument("--blender-executable", type=Path)
    normalize.add_argument("--report", type=Path)
    normalize.add_argument("--repo-root", type=Path, required=True)
    normalize.add_argument("--out-dir", type=Path, required=True)
    normalize.add_argument("--state", type=Path, required=True)
    normalize.add_argument("--now", required=True)

    review = mesh_commands.add_parser("record-review", help="Record structured 4-view visual inspection")
    review.add_argument("--request", type=Path, required=True)
    review.add_argument("--raw-mesh", type=Path, required=True)
    review.add_argument("--normalization", type=Path, required=True)
    review.add_argument("--checks", type=Path, required=True)
    review.add_argument("--repo-root", type=Path, required=True)
    review.add_argument("--out", type=Path, required=True)
    review.add_argument("--now", required=True)

    validate = mesh_commands.add_parser("validate", help="Validate hard gates and publish final 3D bundle")
    validate.add_argument("--request", type=Path, required=True)
    validate.add_argument("--raw-mesh", type=Path, required=True)
    validate.add_argument("--normalization", type=Path, required=True)
    validate.add_argument("--review", type=Path, required=True)
    validate.add_argument("--repo-root", type=Path, required=True)
    validate.add_argument("--final-dir", type=Path, required=True)
    validate.add_argument("--state", type=Path, required=True)
    validate.add_argument("--now", required=True)

    provider = mesh_commands.add_parser("provider", help="Host-MCP 3D generation confirmation and job recovery")
    provider_commands = provider.add_subparsers(dest="mesh_provider_command", required=True)

    prepare = provider_commands.add_parser("prepare", help="Prepare a host-MCP 3D generation attempt")
    prepare.add_argument("--request", type=Path, required=True)
    prepare.add_argument("--decision", type=Path, required=True)
    prepare.add_argument("--concept-image", type=Path)
    prepare.add_argument("--parameters", type=Path)
    prepare.add_argument("--model")
    prepare.add_argument("--provider")
    prepare.add_argument("--repo-root", type=Path, required=True)
    prepare.add_argument("--out", type=Path, required=True)
    prepare.add_argument("--state", type=Path)
    prepare.add_argument("--now", required=True)

    confirm = provider_commands.add_parser("confirm", help="Create a bound one-time paid confirmation")
    confirm.add_argument("--attempt", type=Path, required=True)
    confirm.add_argument("--quote", type=Path, required=True)
    confirm.add_argument("--out", type=Path, required=True)
    confirm.add_argument("--state", type=Path)
    confirm.add_argument("--now", required=True)

    consume = provider_commands.add_parser(
        "consume-mcp-confirmation",
        help="Atomically consume confirmation before invoking host 3D MCP tool",
    )
    consume.add_argument("--attempt", type=Path, required=True)
    consume.add_argument("--confirmation", type=Path, required=True)
    consume.add_argument("--state", type=Path)
    consume.add_argument("--now", required=True)

    record = provider_commands.add_parser(
        "record-mcp-job",
        help="Record host-MCP job handle, unknown status, failure, or downloaded mesh",
    )
    record.add_argument("--attempt", type=Path, required=True)
    record.add_argument("--status", choices=("running", "completed", "failed", "unknown"), required=True)
    record.add_argument("--external-job-id")
    record.add_argument("--downloaded-mesh", type=Path)
    record.add_argument("--state", type=Path)
    record.add_argument("--out", type=Path)
    record.add_argument("--repo-root", type=Path, required=True)
    record.add_argument("--now", required=True)

    show = provider_commands.add_parser("show", help="Show a persisted mesh generation attempt")
    show.add_argument("--attempt", type=Path, required=True)


def dispatch_mesh_command(args: Any) -> dict[str, Any]:
    cmd = args.mesh_command
    if cmd == "preflight":
        return preflight_mesh_environment(
            args.capabilities,
            blender_executable=args.blender_executable,
            out_path=args.out,
        )
    if cmd == "plan":
        return plan_mesh_request(args.request, args.out_dir, now=args.now)
    if cmd == "route":
        return route_mesh_command(
            args.request,
            args.preflight,
            selection=args.selection,
            backend=args.backend,
            out_path=args.out,
            state_path=args.state,
            now=args.now,
        )
    if cmd == "handoff":
        return create_mesh_handoff(
            args.request,
            args.preflight,
            concept_image=args.concept_image,
            repo_root=args.repo_root,
            out_dir=args.out_dir,
            state_path=args.state,
            now=args.now,
        )
    if cmd == "ingest":
        return ingest_mesh_source(
            args.request,
            args.decision,
            args.mesh,
            attempt_path=args.attempt,
            repo_root=args.repo_root,
            out_path=args.out,
            state_path=args.state,
            now=args.now,
        )
    if cmd == "normalize":
        return normalize_mesh(
            args.request,
            args.raw_mesh,
            mode=args.mode,
            blender_executable=args.blender_executable,
            report_path=args.report,
            repo_root=args.repo_root,
            out_dir=args.out_dir,
            state_path=args.state,
            now=args.now,
        )
    if cmd == "record-review":
        return record_mesh_review(
            args.request,
            args.raw_mesh,
            args.normalization,
            args.checks,
            repo_root=args.repo_root,
            out_path=args.out,
            now=args.now,
        )
    if cmd == "validate":
        return validate_and_publish_mesh(
            args.request,
            args.raw_mesh,
            args.normalization,
            args.review,
            repo_root=args.repo_root,
            final_dir=args.final_dir,
            state_path=args.state,
            now=args.now,
        )
    if cmd == "provider":
        sub = args.mesh_provider_command
        if sub == "prepare":
            return prepare_mesh_attempt(
                args.request,
                args.decision,
                args.out,
                repo_root=args.repo_root,
                now=args.now,
                concept_image_path=args.concept_image,
                parameters_path=args.parameters,
                model=args.model,
                provider=args.provider,
                state_path=args.state,
            )
        if sub == "confirm":
            return confirm_mesh_attempt(
                args.attempt,
                args.quote,
                args.out,
                now=args.now,
                state_path=args.state,
            )
        if sub == "consume-mcp-confirmation":
            return consume_mcp_confirmation(
                args.attempt,
                args.confirmation,
                now=args.now,
                state_path=args.state,
            )
        if sub == "record-mcp-job":
            return record_mcp_job(
                args.attempt,
                status=args.status,
                repo_root=args.repo_root,
                now=args.now,
                external_job_id=args.external_job_id,
                downloaded_mesh=args.downloaded_mesh,
                state_path=args.state,
                raw_out_path=args.out,
            )
        if sub == "show":
            return show_mesh_attempt(args.attempt)
    raise ValueError("unsupported mesh command")
