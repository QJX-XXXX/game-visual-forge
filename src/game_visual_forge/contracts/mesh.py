from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, TypeVar

from .job import _validate_timestamp
from .pathing import normalize_repo_relative_path


_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_SLUG_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_PROVIDER_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SECRET_KEYS = {
    "token",
    "cookie",
    "authorization",
    "api_key",
    "access_key",
    "secret",
    "secret_key",
    "signed_url",
    "base64",
}
_EnumT = TypeVar("_EnumT", bound=StrEnum)

MESH_EXPORT_FORMATS = ("glb", "fbx")
MESH_INPUT_FORMATS = ("glb", "fbx", "obj")
MESH_PIVOT_PRESETS = ("bottom-center", "center")
MESH_ROTATE_Z_VALUES = (0, 90, 180, 270)
MESH_ATTEMPT_STATUSES = (
    "prepared",
    "submitting",
    "running",
    "completed",
    "failed",
    "submission_unknown",
)
REQUIRED_MESH_REVIEW_CHECKS = (
    "silhouette_and_proportions",
    "pbr_texture_cleanliness",
    "origin_and_facing_alignment",
)
REQUIRED_CHARACTER_REVIEW_CHECKS = REQUIRED_MESH_REVIEW_CHECKS + (
    "armpit_and_crotch_clearance",
    "extremity_integrity",
    "rig_pose_compliance",
)


class MeshCategory(StrEnum):
    PROP = "prop"
    ENVIRONMENT = "environment"
    CHARACTER = "character"


class MeshSourceType(StrEnum):
    EXISTING_FILE = "existing-file"
    MCP_HOST = "mcp-host"
    HANDOFF = "handoff"


class MeshSourcePolicy(StrEnum):
    AUTO = "auto"
    EXISTING_FILE = "existing-file"
    IMAGE_TO_3D = "image-to-3d"
    TEXT_TO_3D = "text-to-3d"


class PoseMode(StrEnum):
    T_POSE = "t-pose"
    A_POSE = "a-pose"


class TargetEngine(StrEnum):
    UNITY = "unity"
    UNREAL = "unreal"
    GODOT = "godot"
    GLTF_STANDARD = "gltf-standard"


class ColliderMode(StrEnum):
    NONE = "none"
    BOX = "box"
    CONVEX_HULL = "convex-hull"
    DECIMATED_MESH = "decimated-mesh"


class MeshHostTool(StrEnum):
    BLENDER_MCP = "blender-mcp:generate_3d"
    UNITY_MCP = "unityMCP:generate_model"
    MESHY_MCP = "meshy-mcp"


_DEFAULT_HEIGHT_M = {
    MeshCategory.CHARACTER: 1.75,
    MeshCategory.PROP: 1.0,
    MeshCategory.ENVIRONMENT: 2.5,
}
_DEFAULT_POLY_BUDGET = {
    MeshCategory.CHARACTER: 15000,
    MeshCategory.PROP: 5000,
    MeshCategory.ENVIRONMENT: 2500,
}
_DEFAULT_COLLIDER = {
    MeshCategory.CHARACTER: ColliderMode.NONE,
    MeshCategory.PROP: ColliderMode.CONVEX_HULL,
    MeshCategory.ENVIRONMENT: ColliderMode.DECIMATED_MESH,
}
_DEFAULT_WINGSPAN = {
    PoseMode.T_POSE: 0.75,
    PoseMode.A_POSE: 0.48,
}


def _require_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    return value


def _require_optional_string(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    return _require_string(value, field_name)


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer")
    if value <= 0:
        raise ValueError(f"{field_name} must be positive")
    return value


def _require_positive_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number")
    result = float(value)
    if result <= 0.0:
        raise ValueError(f"{field_name} must be positive")
    return result


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field_name} must be a boolean")
    return value


def _require_schema_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("schema_version must be an integer")
    if value != 1:
        raise ValueError("schema_version must be 1")
    return value


def _require_enum(value: Any, enum_type: type[_EnumT], field_name: str) -> _EnumT:
    if isinstance(value, enum_type):
        return value
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    try:
        return enum_type(value)
    except ValueError as error:
        raise ValueError(f"unsupported {field_name}: {value}") from error


def _require_digest(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not _DIGEST_PATTERN.fullmatch(value):
        raise ValueError(f"{field_name} must be a SHA-256 hex digest")
    return value.lower()


def _scan_safe(value: Any, path: str = "parameters") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in _SECRET_KEYS:
                raise ValueError(f"secret field is not allowed: {path}.{key}")
            _scan_safe(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _scan_safe(child, f"{path}[{index}]")
    elif isinstance(value, str):
        lowered = value.lower()
        if "data:" in lowered and ";base64," in lowered:
            raise ValueError(f"base64 media is not allowed: {path}")
        if "signed" in lowered and "http" in lowered:
            raise ValueError(f"signed URL is not allowed: {path}")


def _canonical_sha256(value: dict[str, Any]) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class CharacterPoseSpec:
    pose_mode: PoseMode = PoseMode.A_POSE
    humanoid_rig_check: bool = True
    allow_robed_skirt: bool = False
    min_wingspan_ratio: float | None = None

    def __post_init__(self) -> None:
        pose_mode = _require_enum(self.pose_mode, PoseMode, "character_spec.pose_mode")
        object.__setattr__(self, "pose_mode", pose_mode)
        _require_bool(self.humanoid_rig_check, "character_spec.humanoid_rig_check")
        _require_bool(self.allow_robed_skirt, "character_spec.allow_robed_skirt")
        ratio = self.min_wingspan_ratio
        if ratio is None:
            ratio = _DEFAULT_WINGSPAN[pose_mode]
        else:
            ratio = _require_positive_float(ratio, "character_spec.min_wingspan_ratio")
            if ratio > 1.5:
                raise ValueError("character_spec.min_wingspan_ratio must be <= 1.5")
        object.__setattr__(self, "min_wingspan_ratio", ratio)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pose_mode": self.pose_mode.value,
            "humanoid_rig_check": self.humanoid_rig_check,
            "allow_robed_skirt": self.allow_robed_skirt,
            "min_wingspan_ratio": self.min_wingspan_ratio,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CharacterPoseSpec":
        if not isinstance(value, dict):
            raise TypeError("character_spec must be an object")
        return cls(
            pose_mode=_require_enum(value.get("pose_mode", PoseMode.A_POSE.value), PoseMode, "character_spec.pose_mode"),
            humanoid_rig_check=_require_bool(value.get("humanoid_rig_check", True), "character_spec.humanoid_rig_check"),
            allow_robed_skirt=_require_bool(value.get("allow_robed_skirt", False), "character_spec.allow_robed_skirt"),
            min_wingspan_ratio=value.get("min_wingspan_ratio"),
        )


@dataclass(frozen=True)
class MeshRequest:
    schema_version: int
    asset_id: str
    category: MeshCategory
    prompt: str
    output_dir: str = ""
    source_policy: MeshSourcePolicy = MeshSourcePolicy.AUTO
    target_height_m: float | None = None
    pivot_preset: str = "bottom-center"
    rotate_z_deg: int = 0
    target_engine: TargetEngine = TargetEngine.UNITY
    poly_budget_tris: int | None = None
    collider_mode: ColliderMode | None = None
    export_formats: tuple[str, ...] | None = None
    character_spec: CharacterPoseSpec | None = None
    concept_image_path: str | None = None

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.asset_id, "asset_id")
        if not _SLUG_PATTERN.fullmatch(self.asset_id):
            raise ValueError("asset_id must be a lowercase slug")
        category = _require_enum(self.category, MeshCategory, "category")
        object.__setattr__(self, "category", category)
        _require_string(self.prompt, "prompt")
        out_dir = self.output_dir or f"outputs/{self.asset_id}"
        object.__setattr__(
            self,
            "output_dir",
            normalize_repo_relative_path(out_dir, field_name="output_dir"),
        )
        object.__setattr__(
            self,
            "source_policy",
            _require_enum(self.source_policy, MeshSourcePolicy, "source_policy"),
        )
        height = (
            _DEFAULT_HEIGHT_M[category]
            if self.target_height_m is None
            else _require_positive_float(self.target_height_m, "target_height_m")
        )
        object.__setattr__(self, "target_height_m", height)
        if self.pivot_preset not in MESH_PIVOT_PRESETS:
            raise ValueError(f"pivot_preset must be one of {MESH_PIVOT_PRESETS}")
        if isinstance(self.rotate_z_deg, bool) or self.rotate_z_deg not in MESH_ROTATE_Z_VALUES:
            raise ValueError(f"rotate_z_deg must be one of {MESH_ROTATE_Z_VALUES}")
        engine = _require_enum(self.target_engine, TargetEngine, "target_engine")
        object.__setattr__(self, "target_engine", engine)
        budget = (
            _DEFAULT_POLY_BUDGET[category]
            if self.poly_budget_tris is None
            else _require_positive_int(self.poly_budget_tris, "poly_budget_tris")
        )
        object.__setattr__(self, "poly_budget_tris", budget)
        collider = (
            _DEFAULT_COLLIDER[category]
            if self.collider_mode is None
            else _require_enum(self.collider_mode, ColliderMode, "collider_mode")
        )
        object.__setattr__(self, "collider_mode", collider)
        formats = (
            ("glb", "fbx") if engine is TargetEngine.UNITY else ("glb",)
        ) if self.export_formats is None else tuple(self.export_formats)
        if not isinstance(formats, tuple) or not formats:
            raise ValueError("export_formats must not be empty")
        cleaned_formats: list[str] = []
        for item in formats:
            fmt = _require_string(item, "export_formats").lower()
            if fmt not in MESH_EXPORT_FORMATS:
                raise ValueError(f"unsupported export format: {fmt}")
            if fmt not in cleaned_formats:
                cleaned_formats.append(fmt)
        object.__setattr__(self, "export_formats", tuple(cleaned_formats))
        if category is MeshCategory.CHARACTER:
            if self.character_spec is None:
                raise ValueError("character_spec is required when category is character")
            if not isinstance(self.character_spec, CharacterPoseSpec):
                raise TypeError("character_spec must be CharacterPoseSpec")
        elif self.character_spec is not None:
            raise ValueError("character_spec is only allowed when category is character")
        if self.concept_image_path is not None:
            object.__setattr__(
                self,
                "concept_image_path",
                normalize_repo_relative_path(self.concept_image_path, field_name="concept_image_path"),
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "category": self.category.value,
            "prompt": self.prompt,
            "output_dir": self.output_dir,
            "source_policy": self.source_policy.value,
            "target_height_m": self.target_height_m,
            "pivot_preset": self.pivot_preset,
            "rotate_z_deg": self.rotate_z_deg,
            "target_engine": self.target_engine.value,
            "poly_budget_tris": self.poly_budget_tris,
            "collider_mode": self.collider_mode.value if self.collider_mode else None,
            "export_formats": list(self.export_formats or ()),
            "character_spec": self.character_spec.to_dict() if self.character_spec else None,
            "concept_image_path": self.concept_image_path,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshRequest":
        if not isinstance(value, dict):
            raise TypeError("MeshRequest payload must be an object")
        char_raw = value.get("character_spec")
        char_spec = CharacterPoseSpec.from_dict(char_raw) if char_raw is not None else None
        raw_formats = value.get("export_formats")
        if raw_formats is not None and (not isinstance(raw_formats, (list, tuple)) or isinstance(raw_formats, str)):
            raise TypeError("export_formats must be a list of strings")
        return cls(
            schema_version=value.get("schema_version", 1),
            asset_id=value["asset_id"],
            category=value["category"],
            prompt=value["prompt"],
            output_dir=value.get("output_dir", ""),
            source_policy=value.get("source_policy", MeshSourcePolicy.AUTO.value),
            target_height_m=value.get("target_height_m"),
            pivot_preset=value.get("pivot_preset", "bottom-center"),
            rotate_z_deg=value.get("rotate_z_deg", 0),
            target_engine=value.get("target_engine", TargetEngine.UNITY.value),
            poly_budget_tris=value.get("poly_budget_tris"),
            collider_mode=value.get("collider_mode"),
            export_formats=tuple(raw_formats) if raw_formats is not None else None,
            character_spec=char_spec,
            concept_image_path=value.get("concept_image_path"),
        )


@dataclass(frozen=True)
class MeshPreflightReport:
    schema_version: int
    tier: str
    host: dict[str, Any]
    blender_cli: dict[str, Any]
    api_keys_present: dict[str, bool]
    missing: tuple[str, ...]
    guidance: str

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        if self.tier not in {"tier1_live_mcp", "tier2_headless_cli", "tier3_unprocessed_3d", "tier4_bare"}:
            raise ValueError(f"unsupported tier: {self.tier}")
        if not isinstance(self.host, dict):
            raise TypeError("host must be an object")
        if not isinstance(self.blender_cli, dict):
            raise TypeError("blender_cli must be an object")
        if not isinstance(self.api_keys_present, dict):
            raise TypeError("api_keys_present must be an object")
        _require_string(self.guidance, "guidance")

    @property
    def has_blender(self) -> bool:
        return bool(self.host.get("blender_mcp")) or bool(self.blender_cli.get("supported"))

    @property
    def has_host_generator(self) -> bool:
        return bool(
            self.host.get("blender_mcp")
            or self.host.get("unity_mcp")
            or self.host.get("meshy_mcp")
            or self.host.get("tripo_mcp")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tier": self.tier,
            "host": dict(self.host),
            "blender_cli": dict(self.blender_cli),
            "api_keys_present": {k: bool(v) for k, v in self.api_keys_present.items()},
            "missing": list(self.missing),
            "guidance": self.guidance,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshPreflightReport":
        if not isinstance(value, dict):
            raise TypeError("MeshPreflightReport payload must be an object")
        return cls(
            schema_version=value["schema_version"],
            tier=value["tier"],
            host=dict(value["host"]),
            blender_cli=dict(value["blender_cli"]),
            api_keys_present=dict(value["api_keys_present"]),
            missing=tuple(str(item) for item in value.get("missing", ())),
            guidance=value["guidance"],
        )


@dataclass(frozen=True)
class MeshCostQuote:
    schema_version: int
    provider: str
    amount: str | None
    currency: str | None
    amount_unknown_acknowledged: bool
    notice: str

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.provider, "provider")
        if not _PROVIDER_PATTERN.fullmatch(self.provider):
            raise ValueError("provider must be a lowercase slug")
        _require_bool(self.amount_unknown_acknowledged, "amount_unknown_acknowledged")
        _require_string(self.notice, "notice")
        if (self.amount is None) != (self.currency is None):
            raise ValueError("amount and currency must be provided together or both omitted")
        if self.amount is None and not self.amount_unknown_acknowledged:
            raise ValueError("null amount/currency requires amount_unknown_acknowledged=true")
        if self.amount is not None:
            _require_string(self.amount, "amount")
            _require_string(self.currency, "currency")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "provider": self.provider,
            "amount": self.amount,
            "currency": self.currency,
            "amount_unknown_acknowledged": self.amount_unknown_acknowledged,
            "notice": self.notice,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshCostQuote":
        if not isinstance(value, dict):
            raise TypeError("MeshCostQuote payload must be an object")
        return cls(
            schema_version=value.get("schema_version", 1),
            provider=value["provider"],
            amount=value.get("amount"),
            currency=value.get("currency"),
            amount_unknown_acknowledged=bool(value.get("amount_unknown_acknowledged", False)),
            notice=value["notice"],
        )


@dataclass(frozen=True)
class MeshAttempt:
    schema_version: int
    attempt_id: str
    provider: str
    host_tool: MeshHostTool
    parameters: dict[str, Any]
    request_fingerprint: str
    status: str
    external_job_id: str | None
    binding_sha256: str
    created_at: str
    updated_at: str

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.attempt_id, "attempt_id")
        _require_string(self.provider, "provider")
        if not _PROVIDER_PATTERN.fullmatch(self.provider):
            raise ValueError("provider must be a lowercase slug")
        tool = _require_enum(self.host_tool, MeshHostTool, "host_tool")
        object.__setattr__(self, "host_tool", tool)
        if not isinstance(self.parameters, dict):
            raise TypeError("parameters must be an object")
        _scan_safe(self.parameters)
        object.__setattr__(self, "request_fingerprint", _require_digest(self.request_fingerprint, "request_fingerprint"))
        if self.status not in MESH_ATTEMPT_STATUSES:
            raise ValueError(f"unsupported attempt status: {self.status}")
        if self.external_job_id is not None:
            _require_string(self.external_job_id, "external_job_id")
        object.__setattr__(self, "binding_sha256", _require_digest(self.binding_sha256, "binding_sha256"))
        _validate_timestamp(self.created_at, field_name="created_at")
        _validate_timestamp(self.updated_at, field_name="updated_at")
        expected = self.compute_binding(
            attempt_id=self.attempt_id,
            provider=self.provider,
            host_tool=tool,
            parameters=self.parameters,
            request_fingerprint=self.request_fingerprint,
        )
        if self.binding_sha256 != expected:
            raise ValueError("mesh attempt binding_sha256 mismatch")

    @staticmethod
    def compute_binding(
        *,
        attempt_id: str,
        provider: str,
        host_tool: MeshHostTool,
        parameters: dict[str, Any],
        request_fingerprint: str,
    ) -> str:
        _scan_safe(parameters)
        return _canonical_sha256(
            {
                "schema_version": 1,
                "attempt_id": attempt_id,
                "provider": provider,
                "host_tool": host_tool.value,
                "parameters": parameters,
                "request_fingerprint": request_fingerprint,
            }
        )

    @classmethod
    def create(
        cls,
        *,
        attempt_id: str,
        provider: str,
        host_tool: MeshHostTool,
        parameters: dict[str, Any],
        request_fingerprint: str,
        now: str,
    ) -> "MeshAttempt":
        binding = cls.compute_binding(
            attempt_id=attempt_id,
            provider=provider,
            host_tool=host_tool,
            parameters=parameters,
            request_fingerprint=request_fingerprint,
        )
        return cls(
            schema_version=1,
            attempt_id=attempt_id,
            provider=provider,
            host_tool=host_tool,
            parameters=dict(parameters),
            request_fingerprint=request_fingerprint,
            status="prepared",
            external_job_id=None,
            binding_sha256=binding,
            created_at=now,
            updated_at=now,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "attempt_id": self.attempt_id,
            "provider": self.provider,
            "host_tool": self.host_tool.value,
            "parameters": dict(self.parameters),
            "request_fingerprint": self.request_fingerprint,
            "status": self.status,
            "external_job_id": self.external_job_id,
            "binding_sha256": self.binding_sha256,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshAttempt":
        if not isinstance(value, dict):
            raise TypeError("MeshAttempt payload must be an object")
        return cls(
            schema_version=value["schema_version"],
            attempt_id=value["attempt_id"],
            provider=value["provider"],
            host_tool=_require_enum(value["host_tool"], MeshHostTool, "host_tool"),
            parameters=dict(value["parameters"]),
            request_fingerprint=value["request_fingerprint"],
            status=value["status"],
            external_job_id=value.get("external_job_id"),
            binding_sha256=value["binding_sha256"],
            created_at=value["created_at"],
            updated_at=value["updated_at"],
        )


@dataclass(frozen=True)
class MeshConfirmation:
    schema_version: int
    attempt_id: str
    provider: str
    host_tool: MeshHostTool
    parameters: dict[str, Any]
    quote: MeshCostQuote
    request_fingerprint: str
    confirmed_at: str
    binding_fingerprint: str
    consumed_at: str | None = None

    @staticmethod
    def _binding_payload(
        *,
        attempt_id: str,
        provider: str,
        host_tool: MeshHostTool,
        parameters: dict[str, Any],
        quote: MeshCostQuote,
        request_fingerprint: str,
    ) -> dict[str, Any]:
        _scan_safe(parameters)
        return {
            "attempt_id": attempt_id,
            "provider": provider,
            "host_tool": host_tool.value,
            "parameters": parameters,
            "quote": quote.to_dict(),
            "request_fingerprint": _require_digest(request_fingerprint, "request_fingerprint"),
        }

    @classmethod
    def create(
        cls,
        *,
        attempt: MeshAttempt,
        quote: MeshCostQuote,
        confirmed_at: str,
    ) -> "MeshConfirmation":
        if quote.provider != attempt.provider:
            raise ValueError("quote provider does not match attempt provider")
        _validate_timestamp(confirmed_at, field_name="confirmed_at")
        binding = cls._binding_payload(
            attempt_id=attempt.attempt_id,
            provider=attempt.provider,
            host_tool=attempt.host_tool,
            parameters=attempt.parameters,
            quote=quote,
            request_fingerprint=attempt.request_fingerprint,
        )
        return cls(
            schema_version=1,
            attempt_id=attempt.attempt_id,
            provider=attempt.provider,
            host_tool=attempt.host_tool,
            parameters=dict(attempt.parameters),
            quote=quote,
            request_fingerprint=attempt.request_fingerprint,
            confirmed_at=confirmed_at,
            binding_fingerprint=_canonical_sha256(binding),
            consumed_at=None,
        )

    def assert_authorizes(self, attempt: MeshAttempt) -> None:
        if self.consumed_at is not None:
            raise ValueError("confirmation already consumed")
        expected = _canonical_sha256(
            self._binding_payload(
                attempt_id=attempt.attempt_id,
                provider=attempt.provider,
                host_tool=attempt.host_tool,
                parameters=attempt.parameters,
                quote=self.quote,
                request_fingerprint=attempt.request_fingerprint,
            )
        )
        if expected != self.binding_fingerprint:
            raise ValueError("mesh confirmation binding does not match attempt")

    def authorize_attempt(self, attempt: MeshAttempt, *, now: str) -> "MeshConfirmation":
        _validate_timestamp(now, field_name="now")
        self.assert_authorizes(attempt)
        return replace(self, consumed_at=now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "attempt_id": self.attempt_id,
            "provider": self.provider,
            "host_tool": self.host_tool.value,
            "parameters": dict(self.parameters),
            "quote": self.quote.to_dict(),
            "request_fingerprint": self.request_fingerprint,
            "confirmed_at": self.confirmed_at,
            "binding_fingerprint": self.binding_fingerprint,
            "consumed_at": self.consumed_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshConfirmation":
        if not isinstance(value, dict):
            raise TypeError("MeshConfirmation payload must be an object")
        quote = MeshCostQuote.from_dict(value["quote"])
        tool = _require_enum(value["host_tool"], MeshHostTool, "host_tool")
        record = cls(
            schema_version=_require_schema_version(value["schema_version"]),
            attempt_id=_require_string(value["attempt_id"], "attempt_id"),
            provider=_require_string(value["provider"], "provider"),
            host_tool=tool,
            parameters=dict(value["parameters"]),
            quote=quote,
            request_fingerprint=_require_digest(value["request_fingerprint"], "request_fingerprint"),
            confirmed_at=_validate_timestamp(value["confirmed_at"], field_name="confirmed_at"),
            binding_fingerprint=_require_digest(value["binding_fingerprint"], "binding_fingerprint"),
            consumed_at=(
                _validate_timestamp(value["consumed_at"], field_name="consumed_at")
                if value.get("consumed_at") is not None
                else None
            ),
        )
        expected = _canonical_sha256(
            cls._binding_payload(
                attempt_id=record.attempt_id,
                provider=record.provider,
                host_tool=record.host_tool,
                parameters=record.parameters,
                quote=record.quote,
                request_fingerprint=record.request_fingerprint,
            )
        )
        if expected != record.binding_fingerprint:
            raise ValueError("mesh confirmation binding_fingerprint mismatch")
        return record


@dataclass(frozen=True)
class RawMeshRecord:
    schema_version: int
    asset_id: str
    path: str
    sha256: str
    format: str
    origin: str
    ingested_at: str
    source_path: str | None = None
    attempt_id: str | None = None
    external_job_id: str | None = None

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.asset_id, "asset_id")
        object.__setattr__(self, "path", normalize_repo_relative_path(self.path, field_name="path"))
        object.__setattr__(self, "sha256", _require_digest(self.sha256, "sha256"))
        fmt = _require_string(self.format, "format").lower()
        if fmt not in MESH_INPUT_FORMATS:
            raise ValueError(f"unsupported mesh format: {fmt}")
        object.__setattr__(self, "format", fmt)
        if self.origin not in {"existing-file", "mcp-host"}:
            raise ValueError(f"unsupported raw mesh origin: {self.origin}")
        _validate_timestamp(self.ingested_at, field_name="ingested_at")
        if self.source_path is not None:
            _require_string(self.source_path, "source_path")
        if self.attempt_id is not None:
            _require_string(self.attempt_id, "attempt_id")
        if self.external_job_id is not None:
            _require_string(self.external_job_id, "external_job_id")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "path": self.path,
            "sha256": self.sha256,
            "format": self.format,
            "origin": self.origin,
            "ingested_at": self.ingested_at,
            "source_path": self.source_path,
            "attempt_id": self.attempt_id,
            "external_job_id": self.external_job_id,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RawMeshRecord":
        if not isinstance(value, dict):
            raise TypeError("RawMeshRecord payload must be an object")
        return cls(
            schema_version=value["schema_version"],
            asset_id=value["asset_id"],
            path=value["path"],
            sha256=value["sha256"],
            format=value["format"],
            origin=value["origin"],
            ingested_at=value["ingested_at"],
            source_path=value.get("source_path"),
            attempt_id=value.get("attempt_id"),
            external_job_id=value.get("external_job_id"),
        )


@dataclass(frozen=True)
class MeshReviewRecord:
    schema_version: int
    asset_id: str
    category: MeshCategory
    checks: dict[str, bool]
    passed: bool
    reviewer: str
    reviewed_at: str
    notes: str | None = None

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.asset_id, "asset_id")
        cat = _require_enum(self.category, MeshCategory, "category")
        object.__setattr__(self, "category", cat)
        if not isinstance(self.checks, dict) or not self.checks:
            raise TypeError("checks must be a non-empty object")
        for key, val in self.checks.items():
            _require_string(key, "checks key")
            _require_bool(val, f"checks.{key}")
        _require_bool(self.passed, "passed")
        _require_string(self.reviewer, "reviewer")
        _validate_timestamp(self.reviewed_at, field_name="reviewed_at")
        if self.notes is not None:
            _require_string(self.notes, "notes")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "category": self.category.value,
            "checks": dict(self.checks),
            "passed": self.passed,
            "reviewer": self.reviewer,
            "reviewed_at": self.reviewed_at,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MeshReviewRecord":
        if not isinstance(value, dict):
            raise TypeError("MeshReviewRecord payload must be an object")
        return cls(
            schema_version=value["schema_version"],
            asset_id=value["asset_id"],
            category=_require_enum(value["category"], MeshCategory, "category"),
            checks=dict(value["checks"]),
            passed=value["passed"],
            reviewer=value["reviewer"],
            reviewed_at=value["reviewed_at"],
            notes=value.get("notes"),
        )


@dataclass(frozen=True)
class UnityMeshManifest:
    schema_version: int
    asset_id: str
    category: MeshCategory
    target_engine: TargetEngine
    assets: tuple[dict[str, str], ...]
    scale_factor: float
    forward_axis: str
    up_axis: str
    pivot_preset: str
    collider_object_name: str | None
    humanoid_rig_ready: bool
    review_sheet: str | None
    quality_report: str

    def __post_init__(self) -> None:
        _require_schema_version(self.schema_version)
        _require_string(self.asset_id, "asset_id")
        object.__setattr__(self, "category", _require_enum(self.category, MeshCategory, "category"))
        object.__setattr__(self, "target_engine", _require_enum(self.target_engine, TargetEngine, "target_engine"))
        _require_positive_float(self.scale_factor, "scale_factor")
        _require_string(self.forward_axis, "forward_axis")
        _require_string(self.up_axis, "up_axis")
        if self.pivot_preset not in MESH_PIVOT_PRESETS:
            raise ValueError(f"pivot_preset must be one of {MESH_PIVOT_PRESETS}")
        _require_bool(self.humanoid_rig_ready, "humanoid_rig_ready")
        object.__setattr__(self, "quality_report", normalize_repo_relative_path(self.quality_report, field_name="quality_report"))
        if self.review_sheet is not None:
            object.__setattr__(self, "review_sheet", normalize_repo_relative_path(self.review_sheet, field_name="review_sheet"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "asset_id": self.asset_id,
            "category": self.category.value,
            "target_engine": self.target_engine.value,
            "assets": [dict(item) for item in self.assets],
            "scale_factor": self.scale_factor,
            "forward_axis": self.forward_axis,
            "up_axis": self.up_axis,
            "pivot_preset": self.pivot_preset,
            "collider_object_name": self.collider_object_name,
            "humanoid_rig_ready": self.humanoid_rig_ready,
            "review_sheet": self.review_sheet,
            "quality_report": self.quality_report,
        }
