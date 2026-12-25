from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from game_visual_forge.contracts.audio import AudioRequest
from game_visual_forge.contracts.audio_provider import (
    AudioAttemptStatus,
    AudioCandidateRecord,
    AudioGenerationAttempt,
    AudioGenerationResult,
    AudioProviderPreflight,
)
from game_visual_forge.contracts.provider import ProviderCommand
from game_visual_forge.contracts.serialization import dump_json
from game_visual_forge.errors import ErrorCode, ForgeError
from game_visual_forge.jobs.fingerprints import fingerprint_request
from game_visual_forge.providers.stdio import run_utf8_json_process


def _argv(executable: Path, command: ProviderCommand, python_executable: Path | None) -> list[str]:
    if executable.suffix.lower() == ".py":
        return [str(python_executable or Path(sys.executable)), str(executable), command.value]
    return [str(executable), command.value]


def _run(
    executable: Path,
    command: ProviderCommand,
    payload: dict[str, Any],
    *,
    timeout_seconds: int = 120,
    python_executable: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    try:
        result = run_utf8_json_process(
            _argv(executable, command, python_executable),
            payload,
            timeout_seconds=timeout_seconds,
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider command timed out", recoverable=True, context={"command": command.value, "outcome": "generation_unknown"}) from error
    except UnicodeDecodeError as error:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider returned invalid UTF-8", recoverable=True, context={"command": command.value, "outcome": "generation_unknown"}) from error
    except OSError as error:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider executable is unavailable", recoverable=True, context={"command": command.value}) from error
    if result.returncode != 0:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider command failed", recoverable=True, context={"command": command.value, "returncode": result.returncode, "stderr": result.stderr[-1000:]})
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider returned invalid JSON", recoverable=True, context={"command": command.value, "outcome": "generation_unknown"}) from error
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider returned an invalid response", recoverable=True, context={"command": command.value})
    return value


def run_audio_provider_models(
    executable: Path,
    payload: dict[str, Any],
    *,
    python_executable: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return _run(executable, ProviderCommand.MODELS, payload, python_executable=python_executable, environment=environment)


def run_audio_provider_preflight(
    executable: Path,
    payload: dict[str, Any],
    *,
    python_executable: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> AudioProviderPreflight:
    return AudioProviderPreflight.from_dict(
        _run(executable, ProviderCommand.PREFLIGHT, payload, python_executable=python_executable, environment=environment)
    )


def _persist_attempt(attempt_path: Path, attempt: AudioGenerationAttempt) -> None:
    attempt_path.parent.mkdir(parents=True, exist_ok=True)
    dump_json(attempt_path, attempt.to_dict())


def generate_audio_candidates(
    request: AudioRequest,
    attempt_path: Path,
    executable: Path,
    output_dir: Path,
    source: Any | None,
    now: str,
    *,
    python_executable: Path | None = None,
    environment: Mapping[str, str] | None = None,
    provider: str = "stable-audio-local",
    model_id: str | None = None,
    repo_root: Path | None = None,
    timeout_seconds: int | None = None,
) -> AudioGenerationResult:
    resolved_model = model_id or ("codex-sound" if provider == "codex-cli" else "small-sfx")
    effective_timeout = timeout_seconds if timeout_seconds is not None else (300 if provider == "codex-cli" else 120)
    fingerprint = fingerprint_request(request.to_dict())
    output_dir.mkdir(parents=True, exist_ok=True)
    attempt_root = attempt_path if attempt_path.suffix == "" else attempt_path.parent
    attempt_root.mkdir(parents=True, exist_ok=True)
    candidates: list[AudioCandidateRecord] = []
    attempt_paths: list[str] = []
    seed_base = int(fingerprint[:8], 16)
    source_path = getattr(source, "path", None) if source is not None else None
    continuation_state_abs = None
    if request.continuation_state_path is not None:
        base_root = repo_root.resolve() if repo_root is not None else output_dir.resolve()
        continuation_state_abs = str((base_root / request.continuation_state_path).resolve())
    for index in range(request.candidate_count):
        candidate_id = f"candidate-{index + 1:02d}"
        seed = (seed_base + index) % (2**31)
        raw_relative = f"raw/{candidate_id}.wav"
        output_path = output_dir / raw_relative
        attempt_file = attempt_root / f"{candidate_id}.json"
        parameters: dict[str, Any] = {
            "prompt": request.prompt,
            "duration_seconds": request.duration_seconds,
            "source_path": source_path,
            "continuation_state_path": request.continuation_state_path,
            "edit_start_seconds": request.edit_start_seconds,
            "edit_end_seconds": request.edit_end_seconds,
            "source_duration_seconds": getattr(source, "duration_seconds", None),
            "join_guard_ms": request.join_guard_ms,
        }
        attempt = AudioGenerationAttempt(
            1,
            candidate_id,
            fingerprint,
            resolved_model,
            request.mode,
            seed,
            parameters,
            AudioAttemptStatus.PREPARED,
            now,
            now,
            provider=provider,
        )
        _persist_attempt(attempt_file, attempt)
        attempt_paths.append(str(attempt_file))
        attempt = attempt.replace(status=AudioAttemptStatus.RUNNING, updated_at=now)
        _persist_attempt(attempt_file, attempt)
        payload: dict[str, Any] = {
            "schema_version": 1,
            "provider": provider,
            "model_id": resolved_model,
            "mode": request.mode.value,
            "prompt": request.prompt,
            "duration_seconds": request.duration_seconds,
            "seed": seed,
            "output_path": str(output_path),
            "source_path": source_path,
            "continuation_state_path": continuation_state_abs,
            "redraw_strength": request.redraw_strength,
            "edit_start_seconds": request.edit_start_seconds,
            "edit_end_seconds": request.edit_end_seconds,
            "source_duration_seconds": getattr(source, "duration_seconds", None),
            "join_guard_ms": request.join_guard_ms,
        }
        try:
            response = _run(
                executable,
                ProviderCommand.GENERATE,
                payload,
                timeout_seconds=effective_timeout,
                python_executable=python_executable,
                environment=environment,
            )
            if not output_path.is_file() or output_path.stat().st_size <= 44:
                raise ForgeError(ErrorCode.PROVIDER_UNAVAILABLE, "audio provider produced no usable output", recoverable=True, context={"outcome": "generation_unknown"})
            digest = hashlib.sha256(output_path.read_bytes()).hexdigest()
            completed_parameters = dict(attempt.parameters)
            provider_metrics = response.get("audio_metrics")
            if isinstance(provider_metrics, dict):
                completed_parameters["provider_metrics"] = provider_metrics
            dat_relative: str | None = None
            raw_dat = response.get("continuation_state_path")
            if isinstance(raw_dat, str) and Path(raw_dat).is_file():
                try:
                    dat_relative = Path(raw_dat).resolve().relative_to(output_dir.resolve()).as_posix()
                except ValueError:
                    dat_relative = f"raw/{candidate_id}.dat"
                    shutil.copy2(Path(raw_dat), output_dir / dat_relative)
            completed = attempt.replace(parameters=completed_parameters, status=AudioAttemptStatus.COMPLETED, updated_at=now, output_path=raw_relative, output_sha256=digest)
            _persist_attempt(attempt_file, completed)
            candidates.append(
                AudioCandidateRecord(
                    1,
                    candidate_id,
                    candidate_id,
                    seed,
                    raw_relative,
                    digest,
                    continuation_state_path=dat_relative,
                    provider=provider,
                )
            )
        except ForgeError as error:
            unknown = error.context.get("outcome") == "generation_unknown"
            status = AudioAttemptStatus.GENERATION_UNKNOWN if unknown else AudioAttemptStatus.FAILED
            failed_parameters = dict(attempt.parameters)
            failed_parameters["failure"] = {
                "code": error.code.value,
                "message": error.message,
                "context": dict(error.context),
            }
            failed = attempt.replace(
                parameters=failed_parameters,
                status=status,
                updated_at=now,
                error_code=("generation_unknown" if unknown else "provider_failed"),
            )
            _persist_attempt(attempt_file, failed)
    return AudioGenerationResult(1, fingerprint, request.mode, tuple(candidates), tuple(attempt_paths), provider=provider)


def ingest_audio_candidates(
    request: AudioRequest,
    attempt_path: Path,
    output_dir: Path,
    candidate_paths: Sequence[Path],
    now: str,
    *,
    provider: str,
    model_id: str | None = None,
    continuation_state_paths: Sequence[Path | None] = (),
) -> AudioGenerationResult:
    if not candidate_paths:
        raise ValueError("at least one candidate WAV path is required")
    if continuation_state_paths and len(continuation_state_paths) != len(candidate_paths):
        raise ValueError("continuation_state_paths must match candidate_paths count when provided")
    resolved_model = model_id or ("codex-sound" if provider == "agent-native" else provider)
    fingerprint = fingerprint_request(request.to_dict())
    output_dir.mkdir(parents=True, exist_ok=True)
    attempt_root = attempt_path if attempt_path.suffix == "" else attempt_path.parent
    attempt_root.mkdir(parents=True, exist_ok=True)
    seed_base = int(fingerprint[:8], 16)
    candidates: list[AudioCandidateRecord] = []
    attempt_paths: list[str] = []
    for index, source_wav in enumerate(candidate_paths):
        resolved_source = Path(source_wav).resolve()
        if not resolved_source.is_file() or resolved_source.stat().st_size <= 44:
            raise FileNotFoundError(f"candidate audio is missing or empty: {resolved_source}")
        candidate_id = f"candidate-{index + 1:02d}"
        seed = (seed_base + index) % (2**31)
        raw_relative = f"raw/{candidate_id}.wav"
        target_wav = (output_dir / raw_relative).resolve()
        target_wav.parent.mkdir(parents=True, exist_ok=True)
        if resolved_source != target_wav:
            shutil.copy2(resolved_source, target_wav)
        digest = hashlib.sha256(target_wav.read_bytes()).hexdigest()

        dat_relative: str | None = None
        if continuation_state_paths and continuation_state_paths[index] is not None:
            resolved_dat = Path(continuation_state_paths[index]).resolve()
            if not resolved_dat.is_file() or resolved_dat.stat().st_size == 0:
                raise FileNotFoundError(f"continuation state is missing or empty: {resolved_dat}")
            dat_relative = f"raw/{candidate_id}.dat"
            target_dat = (output_dir / dat_relative).resolve()
            if resolved_dat != target_dat:
                shutil.copy2(resolved_dat, target_dat)

        attempt_file = attempt_root / f"{candidate_id}.json"
        attempt = AudioGenerationAttempt(
            1,
            candidate_id,
            fingerprint,
            resolved_model,
            request.mode,
            seed,
            {
                "prompt": request.prompt,
                "duration_seconds": request.duration_seconds,
                "ingested_from": resolved_source.name,
                "continuation_state_path": dat_relative,
            },
            AudioAttemptStatus.COMPLETED,
            now,
            now,
            output_path=raw_relative,
            output_sha256=digest,
            provider=provider,
        )
        _persist_attempt(attempt_file, attempt)
        attempt_paths.append(str(attempt_file))
        candidates.append(
            AudioCandidateRecord(
                1,
                candidate_id,
                candidate_id,
                seed,
                raw_relative,
                digest,
                continuation_state_path=dat_relative,
                provider=provider,
            )
        )
    return AudioGenerationResult(1, fingerprint, request.mode, tuple(candidates), tuple(attempt_paths), provider=provider)
