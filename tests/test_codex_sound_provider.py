from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._bootstrap import ROOT  # noqa: F401

from game_visual_forge.contracts.audio_provider import AudioProviderPreflight
from game_visual_forge.providers.stdio import run_utf8_json_process


WRAPPER = ROOT / "skills" / "forge-text-audio" / "scripts" / "providers" / "codex_sound.py"


def load_provider():
    spec = importlib.util.spec_from_file_location("codex_sound_provider_under_test", WRAPPER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_wav(path: Path, seconds: float = 1.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b"\x10\x00\xf0\xff" * int(round(seconds * 44100)))


class CodexSoundProviderTests(unittest.TestCase):
    def test_models_command_reports_codex_sound(self) -> None:
        result = run_utf8_json_process(
            [sys.executable, str(WRAPPER), "models"],
            {"schema_version": 1},
            timeout_seconds=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["provider"], "codex-cli")
        self.assertEqual(value["models"], ["codex-sound"])
        self.assertEqual(value["model_repository"], "openai/audiogen")

    def test_preflight_validates_codex_plugin_and_custom_provider_gate(self) -> None:
        module = load_provider()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_home = root / "codex-home"
            plugin_manifest = fake_home / "plugins" / "cache" / "openai-curated-remote" / "audiogen" / "1.0.25" / ".codex-plugin" / "plugin.json"
            plugin_manifest.parent.mkdir(parents=True)
            plugin_manifest.write_text('{"name":"audiogen"}', encoding="utf-8")
            fake_codex = root / "codex.exe"
            fake_codex.write_bytes(b"fake")
            fake_ffmpeg = root / "ffmpeg.exe"
            fake_ffmpeg.write_bytes(b"fake")
            fake_ffprobe = root / "ffprobe.exe"
            fake_ffprobe.write_bytes(b"fake")

            base_payload = {
                "schema_version": 1,
                "codex_executable": str(fake_codex),
                "codex_home": str(fake_home),
                "ffmpeg_executable": str(fake_ffmpeg),
                "ffprobe_executable": str(fake_ffprobe),
            }

            with patch.object(module, "probe_codex_version", return_value="codex-cli 0.180.0"):
                ok_data = module._preflight(base_payload)
            preflight = AudioProviderPreflight.from_dict(ok_data)
            self.assertTrue(preflight.available)
            self.assertTrue(preflight.audiogen_plugin_cached)
            self.assertEqual(preflight.provider, "codex-cli")
            self.assertEqual(preflight.supported_modes, ("text-to-audio", "continue-signed-state"))

            (fake_home / "config.toml").write_text('model_provider = "custom"\n', encoding="utf-8")
            with patch.object(module, "probe_codex_version", return_value="codex-cli 0.180.0"):
                blocked_data = module._preflight(base_payload)
            self.assertFalse(blocked_data["available"])
            self.assertIn("custom model_provider", blocked_data["reason"])

    def test_generate_rejects_redraw_inpaint_and_unsigned_continue(self) -> None:
        module = load_provider()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for mode in ("redraw", "inpaint", "continue"):
                with self.subTest(mode=mode):
                    with self.assertRaises(ValueError):
                        module._generate(
                            {
                                "schema_version": 1,
                                "mode": mode,
                                "prompt": "iron sword hit",
                                "duration_seconds": 2.0,
                                "seed": 7,
                                "output_path": str(root / f"{mode}.wav"),
                            }
                        )

    def test_generate_runs_codex_exec_and_collects_wav_and_dat(self) -> None:
        module = load_provider()
        captured_cmd: list[str] = []

        def fake_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            work_index = cmd.index("-C") + 1
            work_dir = Path(cmd[work_index])
            write_wav(work_dir / "output.wav", seconds=1.5)
            (work_dir / "output.dat").write_bytes(b"signed-continuation")
            return SimpleNamespace(
                returncode=0,
                stdout=b'{"type":"thread.started","thread_id":"thr_test_123"}\n',
                stderr=b"",
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_codex = root / "codex.exe"
            fake_codex.write_bytes(b"fake")
            out_wav = root / "raw" / "candidate-01.wav"
            with patch.object(module.subprocess, "run", side_effect=fake_run):
                result = module._generate(
                    {
                        "schema_version": 1,
                        "mode": "text-to-audio",
                        "prompt": "crisp wooden UI click",
                        "duration_seconds": 1.5,
                        "seed": 42,
                        "output_path": str(out_wav),
                        "codex_executable": str(fake_codex),
                    }
                )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["provider"], "codex-cli")
            self.assertEqual(result["thread_id"], "thr_test_123")
            self.assertTrue(out_wav.is_file())
            self.assertTrue(out_wav.with_suffix(".dat").is_file())
            self.assertIn("--enable", captured_cmd)
            self.assertIn("remote_plugin", captured_cmd)


if __name__ == "__main__":
    unittest.main()
