from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .pathing import normalize_repo_relative_path
from ..jobs.fingerprints import fingerprint_request


_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a number")
    return float(value)


def _optional_path(value: Any, field: str) -> str | None:
    return None if value is None else normalize_repo_relative_path(_string(value, field), field_name=field)


class AudioGenerationMode(StrEnum):
    TEXT_TO_AUDIO = "text-to-audio"
    REDRAW = "redraw"
    INPAINT = "inpaint"
    CONTINUE = "continue"


class AudioProviderKind(StrEnum):
    AGENT_NATIVE = "agent-native"
    CODEX_CLI = "codex-cli"
    EXISTING_FILE = "existing-file"
    STABLE_AUDIO_LOCAL = "stable-audio-local"


LAST_RESORT_FALLBACK_WARNING = (
    "Local Stable Audio 3 small-sfx produces noticeably lower SFX fidelity and is strictly a "
    "last-resort fallback when native Sound, Codex CLI, or user-supplied audio cannot fulfill the request."
)


@dataclass(frozen=True)
class AgentAudioCapabilities:
    supported: bool
    operations: tuple[str, ...]
    provider_name: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.supported, bool):
            raise TypeError("supported must be a boolean")
        if not isinstance(self.operations, tuple) or not all(isinstance(item, str) for item in self.operations):
            raise TypeError("operations must be a tuple of strings")
        if self.provider_name is not None and (not isinstance(self.provider_name, str) or not self.provider_name.strip()):
            raise ValueError("provider_name must be a non-empty string when provided")

    def supports(self, operation: str) -> bool:
        if not isinstance(operation, str) or not operation.strip():
            raise ValueError("operation must be a non-empty string")
        return self.supported and operation in self.operations

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "supported": self.supported,
            "operations": list(self.operations),
        }
        if self.provider_name is not None:
            payload["provider_name"] = self.provider_name
        return payload

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AgentAudioCapabilities":
        if not isinstance(value, dict):
            raise TypeError("AgentAudioCapabilities payload must be an object")
        return cls(
            supported=bool(value.get("supported", False)),
            operations=tuple(str(item) for item in value.get("operations", ())),
            provider_name=value.get("provider_name"),
        )


class AudioUsageProfile(StrEnum):
    UI = "ui"
    ONE_SHOT = "one-shot"
    SCENE = "scene"
    LOOPING_AMBIENCE = "looping-ambience"


class AudioSpatialMode(StrEnum):
    TWO_D = "2d"
    THREE_D = "3d"


class AudioIntakeStatus(StrEnum):
    NEEDS_USER_INPUT = "needs_user_input"
    NEEDS_USER_CONFIRMATION = "needs_user_confirmation"
    PLANNED = "planned"


class AudioQuestionGroup(StrEnum):
    SOUND = "sound"
    MODE_AND_SOURCE = "mode-and-source"
    DELIVERY = "delivery"


@dataclass(frozen=True)
class AudioRequest:
    schema_version: int
    asset_id: str
    mode: AudioGenerationMode
    prompt: str
    output_dir: str
    duration_seconds: float
    usage_profile: AudioUsageProfile
    spatial_mode: AudioSpatialMode
    loop: bool
    candidate_count: int
    source_path: str | None = None
    continuation_state_path: str | None = None
    redraw_strength: float | None = None
    edit_start_seconds: float | None = None
    edit_end_seconds: float | None = None
    join_guard_ms: int = 20
    loop_analysis_ms: int = 50
    loop_crossfade_ms: int = 20
    unity_project_path: str | None = None
    unity_generated_root: str | None = None
    unity_import_requested: bool = False
    unity_scene_placement_requested: bool = False
    audio_source_name: str | None = None
    volume: float = 1.0
    play_on_awake: bool = False
    min_distance: float = 1.0
    max_distance: float = 25.0

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        if not isinstance(self.asset_id, str) or not _SLUG.fullmatch(self.asset_id):
            raise ValueError("asset_id must be a lowercase slug")
        _string(self.prompt, "prompt")
        object.__setattr__(self, "output_dir", normalize_repo_relative_path(self.output_dir, field_name="output_dir"))
        if not isinstance(self.mode, AudioGenerationMode):
            raise TypeError("mode must be AudioGenerationMode")
        if not isinstance(self.usage_profile, AudioUsageProfile):
            raise TypeError("usage_profile must be AudioUsageProfile")
        if not isinstance(self.spatial_mode, AudioSpatialMode):
            raise TypeError("spatial_mode must be AudioSpatialMode")
        if not isinstance(self.loop, bool):
            raise TypeError("loop must be a boolean")
        duration = _number(self.duration_seconds, "duration_seconds")
        if not 0 < duration <= 120:
            raise ValueError("duration_seconds must be greater than 0 and no greater than 120")
        object.__setattr__(self, "duration_seconds", duration)
        if isinstance(self.candidate_count, bool) or not isinstance(self.candidate_count, int):
            raise TypeError("candidate_count must be an integer")
        if not 1 <= self.candidate_count <= 8:
            raise ValueError("candidate_count must be between 1 and 8")
        if self.source_path is not None:
            object.__setattr__(self, "source_path", _optional_path(self.source_path, "source_path"))
        if self.continuation_state_path is not None:
            object.__setattr__(
                self,
                "continuation_state_path",
                _optional_path(self.continuation_state_path, "continuation_state_path"),
            )
            if self.mode is not AudioGenerationMode.CONTINUE:
                raise ValueError("continuation_state_path is only valid for continue")
        if self.mode is AudioGenerationMode.TEXT_TO_AUDIO and self.source_path is not None:
            raise ValueError("text-to-audio must not provide source_path")
        if self.mode is not AudioGenerationMode.TEXT_TO_AUDIO and self.source_path is None:
            raise ValueError("source_path is required for redraw, inpaint, and continue")
        if self.mode is AudioGenerationMode.INPAINT:
            if self.edit_start_seconds is None or self.edit_end_seconds is None:
                raise ValueError("edit start and edit end are required for inpaint")
        elif self.edit_start_seconds is not None or self.edit_end_seconds is not None:
            raise ValueError("edit bounds are only valid for inpaint")
        if self.edit_start_seconds is not None:
            start = _number(self.edit_start_seconds, "edit_start_seconds")
            end = _number(self.edit_end_seconds, "edit_end_seconds")
            if start < 0 or end <= start:
                raise ValueError("edit bounds must be non-negative and ordered")
            object.__setattr__(self, "edit_start_seconds", start)
            object.__setattr__(self, "edit_end_seconds", end)
        if self.redraw_strength is not None:
            strength = _number(self.redraw_strength, "redraw_strength")
            if not 0 < strength <= 1:
                raise ValueError("redraw_strength must be in (0, 1]")
            object.__setattr__(self, "redraw_strength", strength)
        elif self.mode is AudioGenerationMode.REDRAW:
            object.__setattr__(self, "redraw_strength", 0.5)
        for field in ("join_guard_ms", "loop_analysis_ms", "loop_crossfade_ms"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field} must be a non-negative integer")
        for field in ("unity_project_path", "unity_generated_root"):
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, _optional_path(value, field))
        if not isinstance(self.unity_import_requested, bool) or not isinstance(self.unity_scene_placement_requested, bool):
            raise TypeError("Unity request flags must be booleans")
        if self.unity_scene_placement_requested and not self.unity_import_requested:
            raise ValueError("unity_import_requested is required for scene placement")
        if self.audio_source_name is not None:
            _string(self.audio_source_name, "audio_source_name")
        volume = _number(self.volume, "volume")
        if not 0 <= volume <= 1:
            raise ValueError("volume must be in [0, 1]")
        object.__setattr__(self, "volume", volume)
        minimum = _number(self.min_distance, "min_distance")
        maximum = _number(self.max_distance, "max_distance")
        if minimum <= 0 or maximum <= minimum:
            raise ValueError("distance values must be positive and ordered")
        object.__setattr__(self, "min_distance", minimum)
        object.__setattr__(self, "max_distance", maximum)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "mode": self.mode.value,
            "prompt": self.prompt,
            "output_dir": self.output_dir,
            "duration_seconds": self.duration_seconds,
            "usage_profile": self.usage_profile.value,
            "spatial_mode": self.spatial_mode.value,
            "loop": self.loop,
            "candidate_count": self.candidate_count,
            "source_path": self.source_path,
            "redraw_strength": self.redraw_strength,
            "edit_start_seconds": self.edit_start_seconds,
            "edit_end_seconds": self.edit_end_seconds,
            "join_guard_ms": self.join_guard_ms,
            "loop_analysis_ms": self.loop_analysis_ms,
            "loop_crossfade_ms": self.loop_crossfade_ms,
            "unity_project_path": self.unity_project_path,
            "unity_generated_root": self.unity_generated_root,
            "unity_import_requested": self.unity_import_requested,
            "unity_scene_placement_requested": self.unity_scene_placement_requested,
            "audio_source_name": self.audio_source_name,
            "volume": self.volume,
            "play_on_awake": self.play_on_awake,
            "min_distance": self.min_distance,
            "max_distance": self.max_distance,
        }
        if self.continuation_state_path is not None:
            payload["continuation_state_path"] = self.continuation_state_path
        return payload

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AudioRequest":
        if not isinstance(value, dict):
            raise TypeError("AudioRequest payload must be an object")
        mode = AudioGenerationMode(value["mode"])
        count = value.get("candidate_count")
        if count is None:
            count = 3 if mode in {AudioGenerationMode.TEXT_TO_AUDIO, AudioGenerationMode.REDRAW} else 1
        return cls(
            schema_version=int(value["schema_version"]),
            asset_id=_string(value["asset_id"], "asset_id"),
            mode=mode,
            prompt=_string(value["prompt"], "prompt"),
            output_dir=_string(value["output_dir"], "output_dir"),
            duration_seconds=value["duration_seconds"],
            usage_profile=AudioUsageProfile(value["usage_profile"]),
            spatial_mode=AudioSpatialMode(value["spatial_mode"]),
            loop=value.get("loop", False),
            candidate_count=count,
            source_path=value.get("source_path"),
            continuation_state_path=value.get("continuation_state_path"),
            redraw_strength=value.get("redraw_strength"),
            edit_start_seconds=value.get("edit_start_seconds"),
            edit_end_seconds=value.get("edit_end_seconds"),
            join_guard_ms=value.get("join_guard_ms", 20),
            loop_analysis_ms=value.get("loop_analysis_ms", 50),
            loop_crossfade_ms=value.get("loop_crossfade_ms", 20),
            unity_project_path=value.get("unity_project_path"),
            unity_generated_root=value.get("unity_generated_root"),
            unity_import_requested=value.get("unity_import_requested", False),
            unity_scene_placement_requested=value.get("unity_scene_placement_requested", False),
            audio_source_name=value.get("audio_source_name"),
            volume=value.get("volume", 1.0),
            play_on_awake=value.get("play_on_awake", False),
            min_distance=value.get("min_distance", 1.0),
            max_distance=value.get("max_distance", 25.0),
        )


@dataclass(frozen=True)
class AudioIntakeAssessment:
    status: AudioIntakeStatus
    request: AudioRequest | None = None
    missing_groups: tuple[AudioQuestionGroup, ...] = ()
    confirmation_summary: str = ""
    confirmation_sha256: str = ""


@dataclass(frozen=True)
class AudioRouteDecision:
    schema_version: int
    request_fingerprint: str
    selected_provider: str
    requires_user_action: bool
    requires_paid_confirmation: bool
    reason: str
    fallback_only: bool = False
    recommended_action: str | None = None
    quality_warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "request_fingerprint": self.request_fingerprint,
            "selected_provider": self.selected_provider,
            "requires_user_action": self.requires_user_action,
            "requires_paid_confirmation": self.requires_paid_confirmation,
            "reason": self.reason,
            "fallback_only": self.fallback_only,
            "recommended_action": self.recommended_action,
            "quality_warning": self.quality_warning,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AudioRouteDecision":
        return cls(
            schema_version=int(value["schema_version"]),
            request_fingerprint=str(value["request_fingerprint"]),
            selected_provider=str(value["selected_provider"]),
            requires_user_action=bool(value["requires_user_action"]),
            requires_paid_confirmation=bool(value["requires_paid_confirmation"]),
            reason=str(value["reason"]),
            fallback_only=bool(value.get("fallback_only", False)),
            recommended_action=value.get("recommended_action"),
            quality_warning=value.get("quality_warning"),
        )


@dataclass(frozen=True)
class AudioSourceRecord:
    schema_version: int
    path: str
    sha256: str
    codec_name: str
    sample_rate: int
    channels: int
    channel_layout: str | None
    sample_format: str
    duration_seconds: float
    request_fingerprint: str

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        object.__setattr__(self, "path", normalize_repo_relative_path(self.path, field_name="path"))
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("sha256 must be a SHA-256 hex digest")
        if self.sample_rate <= 0 or self.channels not in {1, 2} or self.duration_seconds <= 0:
            raise ValueError("audio source metadata is invalid")
        if not self.codec_name or not self.sample_format:
            raise ValueError("audio source codec and sample format are required")
        if not re.fullmatch(r"[0-9a-f]{64}", self.request_fingerprint):
            raise ValueError("request_fingerprint must be a SHA-256 hex digest")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "path": self.path,
            "sha256": self.sha256,
            "codec_name": self.codec_name,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "channel_layout": self.channel_layout,
            "sample_format": self.sample_format,
            "duration_seconds": self.duration_seconds,
            "request_fingerprint": self.request_fingerprint,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AudioSourceRecord":
        return cls(
            schema_version=int(value["schema_version"]),
            path=str(value["path"]),
            sha256=str(value["sha256"]),
            codec_name=str(value["codec_name"]),
            sample_rate=int(value["sample_rate"]),
            channels=int(value["channels"]),
            channel_layout=value.get("channel_layout"),
            sample_format=str(value["sample_format"]),
            duration_seconds=float(value["duration_seconds"]),
            request_fingerprint=str(value["request_fingerprint"]),
        )


@dataclass(frozen=True)
class AudioProcessedArtifact:
    schema_version: int
    candidate_id: str
    wav_path: str
    waveform_path: str
    spectrum_path: str
    request_fingerprint: str

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        for field in ("wav_path", "waveform_path", "spectrum_path"):
            object.__setattr__(self, field, normalize_repo_relative_path(getattr(self, field), field_name=field))
        if not re.fullmatch(r"[0-9a-f]{64}", self.request_fingerprint):
            raise ValueError("request_fingerprint must be a SHA-256 hex digest")

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AudioProcessedArtifact":
        return cls(1, str(value["candidate_id"]), str(value["wav_path"]), str(value["waveform_path"]), str(value["spectrum_path"]), str(value["request_fingerprint"]))


@dataclass(frozen=True)
class AudioProcessingResult:
    schema_version: int
    request_fingerprint: str
    artifacts: tuple[AudioProcessedArtifact, ...]
    staging_dir: str

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        if not re.fullmatch(r"[0-9a-f]{64}", self.request_fingerprint):
            raise ValueError("request_fingerprint must be a SHA-256 hex digest")
        object.__setattr__(self, "staging_dir", normalize_repo_relative_path(self.staging_dir, field_name="staging_dir"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "request_fingerprint": self.request_fingerprint,
            "artifacts": [item.__dict__ for item in self.artifacts],
            "staging_dir": self.staging_dir,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AudioProcessingResult":
        return cls(1, str(value["request_fingerprint"]), tuple(AudioProcessedArtifact.from_dict(item) for item in value.get("artifacts", [])), str(value["staging_dir"]))


def canonical_audio_confirmation_summary(request: AudioRequest) -> str:
    return json.dumps(request.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def audio_confirmation_sha256(request: AudioRequest) -> str:
    return hashlib.sha256(canonical_audio_confirmation_summary(request).encode("utf-8")).hexdigest()


def _missing_groups(raw: dict[str, Any]) -> tuple[AudioQuestionGroup, ...]:
    missing: list[AudioQuestionGroup] = []
    if not all(raw.get(key) not in (None, "") for key in ("prompt", "duration_seconds", "usage_profile", "spatial_mode")):
        missing.append(AudioQuestionGroup.SOUND)
    if not raw.get("mode"):
        missing.append(AudioQuestionGroup.MODE_AND_SOURCE)
    else:
        try:
            mode = AudioGenerationMode(raw["mode"])
        except ValueError:
            missing.append(AudioQuestionGroup.MODE_AND_SOURCE)
        else:
            if mode is not AudioGenerationMode.TEXT_TO_AUDIO and not raw.get("source_path"):
                missing.append(AudioQuestionGroup.MODE_AND_SOURCE)
            if mode is AudioGenerationMode.INPAINT and (raw.get("edit_start_seconds") is None or raw.get("edit_end_seconds") is None):
                if AudioQuestionGroup.MODE_AND_SOURCE not in missing:
                    missing.append(AudioQuestionGroup.MODE_AND_SOURCE)
    if not raw.get("output_dir"):
        missing.append(AudioQuestionGroup.DELIVERY)
    return tuple(missing)


def assess_audio_intake(raw: dict[str, Any], confirmed_sha256: str | None = None) -> AudioIntakeAssessment:
    missing = _missing_groups(raw)
    if missing:
        return AudioIntakeAssessment(status=AudioIntakeStatus.NEEDS_USER_INPUT, missing_groups=missing)
    request = AudioRequest.from_dict(raw)
    summary = canonical_audio_confirmation_summary(request)
    digest = audio_confirmation_sha256(request)
    status = AudioIntakeStatus.PLANNED if confirmed_sha256 == digest else AudioIntakeStatus.NEEDS_USER_CONFIRMATION
    return AudioIntakeAssessment(status=status, request=request, confirmation_summary=summary, confirmation_sha256=digest)


def _required_native_operation(request: AudioRequest) -> str:
    if request.mode is AudioGenerationMode.TEXT_TO_AUDIO:
        return "text-to-audio"
    if request.mode is AudioGenerationMode.CONTINUE and request.continuation_state_path:
        return "continue-signed-state"
    return request.mode.value


def _native_supports_request(native: AgentAudioCapabilities | None, request: AudioRequest) -> bool:
    if native is None or not native.supported:
        return False
    operation = _required_native_operation(request)
    if operation == "continue-signed-state":
        return native.supports("continue-signed-state") or native.supports("continue")
    return native.supports(operation)


def _is_unsigned_local_wav_edit(request: AudioRequest) -> bool:
    if request.mode in {AudioGenerationMode.REDRAW, AudioGenerationMode.INPAINT}:
        return True
    return request.mode is AudioGenerationMode.CONTINUE and request.continuation_state_path is None


def _preflight_provider(preflight: Any | None) -> str | None:
    if preflight is None:
        return None
    provider = getattr(preflight, "provider", None)
    return str(provider) if isinstance(provider, str) and provider else None


def _codex_preflight_ready(preflight: Any | None) -> bool:
    if preflight is None:
        return False
    provider = _preflight_provider(preflight)
    if provider not in {None, AudioProviderKind.CODEX_CLI.value}:
        return False
    return bool(getattr(preflight, "available", False))


def route_audio(
    request: AudioRequest,
    preflight: Any | None = None,
    *,
    native_capabilities: AgentAudioCapabilities | None = None,
    selected_provider: str | AudioProviderKind | None = None,
    allow_fallback: bool = False,
    codex_preflight: Any | None = None,
) -> AudioRouteDecision:
    digest = fingerprint_request(request.to_dict())
    selection = (
        selected_provider
        if isinstance(selected_provider, AudioProviderKind)
        else (AudioProviderKind(selected_provider) if selected_provider is not None else None)
    )
    resolved_codex = codex_preflight
    if resolved_codex is None and _preflight_provider(preflight) == AudioProviderKind.CODEX_CLI.value:
        resolved_codex = preflight
    resolved_stable = preflight if _preflight_provider(preflight) in {None, AudioProviderKind.STABLE_AUDIO_LOCAL.value} else None

    if selection is AudioProviderKind.EXISTING_FILE:
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.EXISTING_FILE.value,
            False,
            False,
            "user-selected-existing-file",
        )

    if selection is AudioProviderKind.AGENT_NATIVE:
        if _native_supports_request(native_capabilities, request):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.AGENT_NATIVE.value,
                False,
                False,
                "agent-native-audio-ready",
            )
        if _is_unsigned_local_wav_edit(request) and native_capabilities is not None and native_capabilities.supports("text-to-audio"):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.AGENT_NATIVE.value,
                True,
                False,
                "native-edit-unsupported-recommend-regenerate",
                fallback_only=False,
                recommended_action="regenerate-with-sound",
                quality_warning=(
                    "Native Sound does not edit external or unsigned local WAV files. "
                    "Prefer regenerating a fresh take with Sound (or extending from a matching Sound .dat state). "
                    + LAST_RESORT_FALLBACK_WARNING
                ),
            )
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.AGENT_NATIVE.value,
            True,
            False,
            "agent-native-audio-unavailable",
            recommended_action="use-codex-cli-or-existing-wav",
        )

    if selection is AudioProviderKind.CODEX_CLI:
        if _is_unsigned_local_wav_edit(request):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.CODEX_CLI.value,
                True,
                False,
                "codex-edit-unsupported-recommend-regenerate",
                recommended_action="regenerate-with-sound",
                quality_warning=(
                    "Codex Sound does not edit external or unsigned local WAV files. "
                    "Prefer regenerating a fresh take via Codex Sound (or extending from a matching Sound .dat state). "
                    + LAST_RESORT_FALLBACK_WARNING
                ),
            )
        if _codex_preflight_ready(resolved_codex):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.CODEX_CLI.value,
                False,
                False,
                "codex-cli-sound-ready",
            )
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.CODEX_CLI.value,
            True,
            False,
            "codex-cli-preflight-required",
            recommended_action="configure-codex-cli-or-run-in-codex",
        )

    if selection is AudioProviderKind.STABLE_AUDIO_LOCAL:
        if not allow_fallback:
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.STABLE_AUDIO_LOCAL.value,
                True,
                False,
                "last-resort-fallback-confirmation-required",
                fallback_only=True,
                recommended_action="confirm-last-resort-fallback",
                quality_warning=LAST_RESORT_FALLBACK_WARNING,
            )
        if resolved_stable is None or not getattr(resolved_stable, "available", False):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.STABLE_AUDIO_LOCAL.value,
                True,
                False,
                "provider-preflight-required",
                fallback_only=True,
                recommended_action="configure-stable-audio-fallback",
                quality_warning=LAST_RESORT_FALLBACK_WARNING,
            )
        if not getattr(resolved_stable, "model_local", False):
            return AudioRouteDecision(
                1,
                digest,
                AudioProviderKind.STABLE_AUDIO_LOCAL.value,
                True,
                False,
                "local-model-required",
                fallback_only=True,
                recommended_action="download-stable-audio-fallback-model",
                quality_warning=LAST_RESORT_FALLBACK_WARNING,
            )
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.STABLE_AUDIO_LOCAL.value,
            False,
            False,
            "last-resort-local-small-sfx-ready",
            fallback_only=True,
            quality_warning=LAST_RESORT_FALLBACK_WARNING,
        )

    # Automatic primary routing: native Sound first, then Codex CLI bridge; never auto-select Small-SFX.
    if _native_supports_request(native_capabilities, request):
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.AGENT_NATIVE.value,
            False,
            False,
            "agent-native-audio-ready",
        )

    if _is_unsigned_local_wav_edit(request):
        recommended_provider = (
            AudioProviderKind.AGENT_NATIVE.value
            if (native_capabilities is not None and native_capabilities.supports("text-to-audio"))
            else (
                AudioProviderKind.CODEX_CLI.value
                if _codex_preflight_ready(resolved_codex)
                else AudioProviderKind.AGENT_NATIVE.value
            )
        )
        return AudioRouteDecision(
            1,
            digest,
            recommended_provider,
            True,
            False,
            "local-wav-edit-recommend-regenerate-before-fallback",
            fallback_only=False,
            recommended_action="regenerate-with-sound",
            quality_warning=(
                "Codex Sound does not support redraw, inpaint, or unsigned-WAV continuation on arbitrary local WAVs. "
                "Prefer regenerating fresh takes with Sound (or extending from a matching Sound .dat state). "
                "Only pass --selection stable-audio-local --allow-fallback if no primary path works and you accept lower quality."
            ),
        )

    if _codex_preflight_ready(resolved_codex):
        return AudioRouteDecision(
            1,
            digest,
            AudioProviderKind.CODEX_CLI.value,
            False,
            False,
            "codex-cli-sound-ready",
        )

    return AudioRouteDecision(
        1,
        digest,
        AudioProviderKind.AGENT_NATIVE.value,
        True,
        False,
        "primary-audio-provider-unavailable",
        fallback_only=False,
        recommended_action="use-codex-sound-or-codex-cli-or-existing-wav",
        quality_warning=(
            "No primary audio provider (host native Sound or Codex CLI bridge) is available. "
            "Run in Codex with Sound enabled, preflight Codex CLI (--provider codex-cli), supply an existing WAV "
            "(--selection existing-file), or explicitly opt into the lower-quality local fallback "
            "(--selection stable-audio-local --allow-fallback)."
        ),
    )
