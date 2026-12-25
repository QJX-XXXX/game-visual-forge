from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


PROVIDER_NAME = "codex-cli"
MODEL_ID = "codex-sound"
MODEL_REPOSITORY = "openai/audiogen"
SUPPORTED_MODES = ("text-to-audio", "continue-signed-state")


def _read_json() -> dict[str, Any]:
    raw = getattr(sys.stdin, "buffer", sys.stdin).read()
    value = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    if not isinstance(value, dict):
        raise ValueError("provider payload must be a JSON object")
    return value


def _write_json(value: dict[str, Any]) -> None:
    raw = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    target = getattr(sys.stdout, "buffer", sys.stdout)
    try:
        target.write(raw)
    except TypeError:
        target.write(raw.decode("utf-8"))
    target.flush()


def _tool_path(payload: dict[str, Any], key: str, default: str) -> str | None:
    configured = payload.get(key)
    if configured:
        candidate = Path(str(configured))
        if candidate.is_file():
            return str(candidate)
        return shutil.which(str(configured))
    return shutil.which(default)


def codex_home(payload: dict[str, Any] | None = None) -> Path:
    if payload and payload.get("codex_home"):
        return Path(str(payload["codex_home"]))
    env = os.environ.get("CODEX_HOME")
    if env:
        return Path(env)
    return Path.home() / ".codex"


def resolve_codex_launcher(explicit: str | None = None) -> list[str] | None:
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return [str(candidate)]
        resolved = shutil.which(explicit)
        if resolved:
            return [resolved]
        return None
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            bin_root = Path(local_app, "OpenAI", "Codex", "bin")
            candidates = sorted(
                (p for p in bin_root.glob("*/codex.exe") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                return [str(candidates[0])]
            direct = bin_root / "codex.exe"
            if direct.is_file():
                return [str(direct)]
        exe = shutil.which("codex.exe")
        if exe:
            return [exe]
        cmd_script = shutil.which("codex.cmd")
        if cmd_script:
            return [cmd_script]
    generic = shutil.which("codex")
    if generic:
        if os.name == "nt" and generic.lower().endswith(".ps1"):
            cmd_sibling = Path(generic).with_suffix(".cmd")
            if cmd_sibling.exists():
                return [str(cmd_sibling)]
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", generic]
        return [generic]
    return None


def probe_codex_version(launcher: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            launcher + ["--version"],
            capture_output=True,
            text=False,
            timeout=15,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    return text.splitlines()[0].strip() if text else None


def find_audiogen_plugin(home: Path) -> Path | None:
    remote_dir = home / "plugins" / "cache" / "openai-curated-remote" / "audiogen"
    if remote_dir.is_dir():
        manifests = sorted(
            remote_dir.glob("*/.codex-plugin/plugin.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if manifests:
            return manifests[0]
    plugins_root = home / "plugins"
    if plugins_root.is_dir():
        for manifest in plugins_root.rglob("plugin.json"):
            if manifest.parent.name == ".codex-plugin" and "audiogen" in manifest.parts:
                return manifest
    return None


def inspect_codex_model_provider(home: Path) -> str | None:
    config = home / "config.toml"
    if not config.is_file():
        return None
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            break
        match = re.match(r'^model_provider\s*=\s*"([^"]+)"', line)
        if match:
            return match.group(1)
    return None


def parse_thread_id(jsonl_stdout: bytes) -> str:
    text = jsonl_stdout.decode("utf-8", errors="replace")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        thread_id = event.get("thread_id")
        if isinstance(thread_id, str) and thread_id:
            return thread_id
    return ""


def _preflight(payload: dict[str, Any]) -> dict[str, Any]:
    ffmpeg = _tool_path(payload, "ffmpeg_executable", "ffmpeg")
    ffprobe = _tool_path(payload, "ffprobe_executable", "ffprobe")
    explicit_codex = payload.get("codex_executable")
    launcher = resolve_codex_launcher(str(explicit_codex) if explicit_codex else None)
    codex_version = probe_codex_version(launcher) if launcher else None
    home = codex_home(payload)
    plugin_manifest = find_audiogen_plugin(home)
    audiogen_cached = plugin_manifest is not None
    model_provider = inspect_codex_model_provider(home)

    reasons: list[str] = []
    if not launcher or not codex_version:
        reasons.append("Codex CLI is not installed or failed --version")
    if not audiogen_cached:
        reasons.append("OpenAI Sound (audiogen) plugin is not cached under CODEX_HOME")
    if model_provider == "custom":
        reasons.append(
            "Codex config uses a custom model_provider; OpenAI Sound (connector_openai_audiogen) "
            "requires an authenticated OpenAI/ChatGPT Codex session"
        )
    if not ffmpeg or not ffprobe:
        reasons.append("FFmpeg and FFprobe are required")

    available = bool(
        launcher
        and codex_version
        and audiogen_cached
        and model_provider != "custom"
        and ffmpeg
        and ffprobe
    )
    return {
        "schema_version": 1,
        "provider": PROVIDER_NAME,
        "available": available,
        "python_executable": sys.executable,
        "package": "codex-cli" if codex_version else None,
        "package_version": codex_version,
        "model_id": MODEL_ID,
        "model_repository": MODEL_REPOSITORY,
        "model_local": False,
        "ffmpeg_available": bool(ffmpeg),
        "ffprobe_available": bool(ffprobe),
        "reason": "; ".join(reasons) if reasons else None,
        "codex_executable": launcher[-1] if launcher else None,
        "codex_version": codex_version,
        "audiogen_plugin_cached": audiogen_cached,
        "supported_modes": list(SUPPORTED_MODES),
    }


def _build_instruction(payload: dict[str, Any], work_dir: Path, continuation_state: Path | None) -> str:
    mode = str(payload["mode"])
    duration = round(float(payload["duration_seconds"]), 1)
    seed = int(payload["seed"])
    prompt = str(payload["prompt"]).strip()
    target_wav = work_dir / "output.wav"
    target_dat = work_dir / "output.dat"

    if mode == "text-to-audio":
        tool_directive = (
            f"Use OpenAI Sound (connector_openai_audiogen) `generate_audio` with seconds={duration}, "
            f"seed={seed}, and caption.description describing this non-speech game sound effect or ambience."
        )
    elif mode == "continue":
        assert continuation_state is not None
        source_duration = float(payload.get("source_duration_seconds") or 0.0)
        new_seconds = round(max(0.1, duration - source_duration), 1)
        tool_directive = (
            f"Use OpenAI Sound (connector_openai_audiogen) `extend_audio` with seconds={new_seconds}, "
            f"seed={seed}, and source_state={json.dumps(str(continuation_state))} (omit voice_id)."
        )
    else:
        raise ValueError(f"Codex Sound does not support mode: {mode}")

    return (
        f"{tool_directive}\n"
        "Requirements:\n"
        "- Generate ONLY non-speech sound effects or ambience. No music, no singing, no speech, no dialogue.\n"
        "- NEVER synthesize replacement audio with Python, FFmpeg, DSP, or MIDI code.\n"
        "- If Sound (connector_openai_audiogen) is unavailable, errors, or returns moderation_blocked, "
        "stop immediately without retrying or substituting another tool.\n"
        f"- Save the downloaded unmodified WAV file to {target_wav}.\n"
        f"- If a matching signed .dat continuation file is returned, save it to {target_dat}.\n"
        "- Never print signed download URLs, tokens, or raw task IDs.\n"
        f"Sound brief:\n{prompt}\n"
        "Reply with one short plain-text line once output.wav is saved."
    )


def _find_saved_wav(work_dir: Path) -> Path | None:
    exact = work_dir / "output.wav"
    if exact.is_file() and exact.stat().st_size > 44:
        return exact
    candidates = sorted(
        (path for path in work_dir.rglob("*.wav") if path.is_file() and path.stat().st_size > 44),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _find_saved_dat(work_dir: Path, wav_path: Path) -> Path | None:
    for candidate in (work_dir / "output.dat", wav_path.with_suffix(".dat")):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    dats = sorted(
        (path for path in work_dir.rglob("*.dat") if path.is_file() and path.stat().st_size > 0),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return dats[0] if dats else None


def _generate(payload: dict[str, Any]) -> dict[str, Any]:
    mode = str(payload["mode"])
    if mode not in {"text-to-audio", "continue"}:
        raise ValueError(
            f"Codex Sound does not support {mode}; regenerate fresh takes with text-to-audio or "
            "explicitly confirm the local stable-audio-local last-resort fallback"
        )
    continuation_state: Path | None = None
    if mode == "continue":
        raw_state = payload.get("continuation_state_path")
        if not raw_state:
            raise ValueError(
                "Codex Sound extend_audio requires a matching signed .dat continuation_state_path; "
                "unsigned local WAV files cannot be extended by Codex Sound"
            )
        continuation_state = Path(str(raw_state)).resolve()
        if not continuation_state.is_file():
            raise FileNotFoundError(f"continuation_state_path does not exist: {continuation_state}")

    explicit_codex = payload.get("codex_executable")
    launcher = resolve_codex_launcher(str(explicit_codex) if explicit_codex else None)
    if not launcher:
        raise RuntimeError("Codex CLI executable was not found")

    work_dir = Path(tempfile.mkdtemp(prefix="gvf-codex-sound-"))
    last_message = work_dir / "last-message.txt"
    timeout_seconds = int(payload.get("timeout_seconds", 300))
    instruction = _build_instruction(payload, work_dir, continuation_state)

    cmd = launcher + [
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--json",
        "--enable",
        "apps",
        "--enable",
        "plugins",
        "--enable",
        "remote_plugin",
        "--disable",
        "hooks",
        "-C",
        str(work_dir),
        "-s",
        "workspace-write",
        "-o",
        str(last_message),
    ]
    if payload.get("codex_model"):
        cmd += ["-m", str(payload["codex_model"])]
    if continuation_state is not None:
        cmd += ["--add-dir", str(continuation_state.parent)]
    cmd.append("-")

    try:
        completed = subprocess.run(
            cmd,
            input=instruction.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
        thread_id = parse_thread_id(completed.stdout)
        saved_wav = _find_saved_wav(work_dir)
        if saved_wav is None:
            reply = last_message.read_text(encoding="utf-8", errors="replace").strip() if last_message.is_file() else ""
            stderr_tail = completed.stderr.decode("utf-8", errors="replace")[-800:]
            raise RuntimeError(
                f"Codex Sound did not produce a usable WAV (exit={completed.returncode}, "
                f"thread={thread_id or 'unknown'}): {reply or stderr_tail}"
            )
        output_path = Path(str(payload["output_path"]))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved_wav, output_path)
        saved_dat = _find_saved_dat(work_dir, saved_wav)
        copied_dat: str | None = None
        if saved_dat is not None:
            dat_target = output_path.with_suffix(".dat")
            shutil.copy2(saved_dat, dat_target)
            copied_dat = str(dat_target)
        result: dict[str, Any] = {
            "schema_version": 1,
            "status": "completed",
            "provider": PROVIDER_NAME,
            "model_id": MODEL_ID,
            "path": str(output_path),
            "seed": int(payload["seed"]),
            "thread_id": thread_id,
        }
        if copied_dat is not None:
            result["continuation_state_path"] = copied_dat
        return result
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    payload = _read_json()
    command = sys.argv[1] if len(sys.argv) > 1 else "preflight"
    if command == "models":
        _write_json(
            {
                "schema_version": 1,
                "provider": PROVIDER_NAME,
                "models": [MODEL_ID],
                "model_repository": MODEL_REPOSITORY,
                "supported_modes": list(SUPPORTED_MODES),
            }
        )
        return 0
    if command == "preflight":
        _write_json(_preflight(payload))
        return 0
    if command == "generate":
        _write_json(_generate(payload))
        return 0
    raise ValueError(f"unsupported provider command: {command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:  # noqa: BLE001 - JSON boundary reports failure through stderr
        print(f"codex sound provider failed: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
