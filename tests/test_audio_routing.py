from __future__ import annotations

import types
import unittest

from tests._bootstrap import ROOT  # noqa: F401
from tests.test_audio_contract import valid_audio_request

from game_visual_forge.contracts.audio import AgentAudioCapabilities, AudioRequest
from game_visual_forge.routing.audio import route_audio


CODEX_NATIVE = AgentAudioCapabilities(
    supported=True,
    operations=("text-to-audio", "continue-signed-state"),
    provider_name="codex-sound",
)


class AudioRoutingTests(unittest.TestCase):
    def test_native_sound_is_primary_for_text_to_audio(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        result = route_audio(request, None, native_capabilities=CODEX_NATIVE)
        self.assertFalse(result.requires_user_action)
        self.assertFalse(result.requires_paid_confirmation)
        self.assertFalse(result.fallback_only)
        self.assertEqual(result.selected_provider, "agent-native")
        self.assertEqual(result.reason, "agent-native-audio-ready")

    def test_native_sound_handles_continue_when_signed_state_is_provided(self) -> None:
        request = AudioRequest.from_dict(
            valid_audio_request(
                mode="continue",
                source_path="inputs/base.wav",
                continuation_state_path="inputs/base.dat",
                duration_seconds=4.0,
                candidate_count=1,
            )
        )
        result = route_audio(request, None, native_capabilities=CODEX_NATIVE)
        self.assertFalse(result.requires_user_action)
        self.assertEqual(result.selected_provider, "agent-native")
        self.assertEqual(result.reason, "agent-native-audio-ready")

    def test_non_native_host_uses_ready_codex_cli_bridge_before_fallback(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        codex_preflight = types.SimpleNamespace(provider="codex-cli", available=True)
        result = route_audio(request, None, codex_preflight=codex_preflight)
        self.assertFalse(result.requires_user_action)
        self.assertFalse(result.fallback_only)
        self.assertEqual(result.selected_provider, "codex-cli")
        self.assertEqual(result.reason, "codex-cli-sound-ready")

    def test_stable_audio_is_never_auto_selected_even_when_preflight_is_ready(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        local_preflight = types.SimpleNamespace(provider="stable-audio-local", available=True, model_local=True)
        result = route_audio(request, local_preflight)
        self.assertTrue(result.requires_user_action)
        self.assertNotEqual(result.selected_provider, "stable-audio-local")
        self.assertEqual(result.reason, "primary-audio-provider-unavailable")
        self.assertIn("--allow-fallback", result.quality_warning or "")

    def test_local_wav_edits_recommend_regeneration_instead_of_silent_fallback(self) -> None:
        for mode, extra in (
            ("redraw", {"source_path": "inputs/base.wav", "candidate_count": 3}),
            ("inpaint", {"source_path": "inputs/base.wav", "edit_start_seconds": 0.2, "edit_end_seconds": 0.8, "candidate_count": 1}),
            ("continue", {"source_path": "inputs/base.wav", "duration_seconds": 3.0, "candidate_count": 1}),
        ):
            with self.subTest(mode=mode):
                request = AudioRequest.from_dict(valid_audio_request(mode=mode, **extra))
                local_preflight = types.SimpleNamespace(provider="stable-audio-local", available=True, model_local=True)
                result = route_audio(request, local_preflight, native_capabilities=CODEX_NATIVE)
                self.assertTrue(result.requires_user_action)
                self.assertEqual(result.recommended_action, "regenerate-with-sound")
                self.assertEqual(result.reason, "local-wav-edit-recommend-regenerate-before-fallback")

    def test_explicit_stable_audio_requires_allow_fallback_confirmation(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        local_preflight = types.SimpleNamespace(provider="stable-audio-local", available=True, model_local=True)
        blocked = route_audio(request, local_preflight, selected_provider="stable-audio-local", allow_fallback=False)
        self.assertTrue(blocked.requires_user_action)
        self.assertTrue(blocked.fallback_only)
        self.assertEqual(blocked.selected_provider, "stable-audio-local")
        self.assertEqual(blocked.reason, "last-resort-fallback-confirmation-required")

    def test_explicit_confirmed_fallback_checks_preflight_and_local_model(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        missing = route_audio(request, None, selected_provider="stable-audio-local", allow_fallback=True)
        self.assertTrue(missing.requires_user_action)
        self.assertTrue(missing.fallback_only)
        self.assertEqual(missing.reason, "provider-preflight-required")

        no_model = route_audio(
            request,
            types.SimpleNamespace(provider="stable-audio-local", available=True, model_local=False),
            selected_provider="stable-audio-local",
            allow_fallback=True,
        )
        self.assertTrue(no_model.requires_user_action)
        self.assertEqual(no_model.reason, "local-model-required")

        ready = route_audio(
            request,
            types.SimpleNamespace(provider="stable-audio-local", available=True, model_local=True),
            selected_provider="stable-audio-local",
            allow_fallback=True,
        )
        self.assertFalse(ready.requires_user_action)
        self.assertTrue(ready.fallback_only)
        self.assertEqual(ready.selected_provider, "stable-audio-local")
        self.assertEqual(ready.reason, "last-resort-local-small-sfx-ready")

    def test_existing_file_selection_is_immediately_ready(self) -> None:
        request = AudioRequest.from_dict(valid_audio_request())
        result = route_audio(request, None, selected_provider="existing-file")
        self.assertFalse(result.requires_user_action)
        self.assertEqual(result.selected_provider, "existing-file")
        self.assertEqual(result.reason, "user-selected-existing-file")


if __name__ == "__main__":
    unittest.main()
