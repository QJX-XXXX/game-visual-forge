from __future__ import annotations

from typing import Any

from game_visual_forge.contracts.audio import (
    AgentAudioCapabilities,
    AudioProviderKind,
    AudioRequest,
    AudioRouteDecision,
    route_audio as _route_audio,
)


def route_audio(
    request: AudioRequest,
    preflight: Any | None = None,
    *,
    native_capabilities: AgentAudioCapabilities | None = None,
    selected_provider: str | AudioProviderKind | None = None,
    allow_fallback: bool = False,
    codex_preflight: Any | None = None,
) -> AudioRouteDecision:
    return _route_audio(
        request,
        preflight,
        native_capabilities=native_capabilities,
        selected_provider=selected_provider,
        allow_fallback=allow_fallback,
        codex_preflight=codex_preflight,
    )


__all__ = ["AgentAudioCapabilities", "AudioProviderKind", "route_audio"]
