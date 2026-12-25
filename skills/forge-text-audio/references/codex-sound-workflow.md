# Codex Sound and native audio workflow

Primary SFX and ambience generation uses the host Agent's native Sound tool first (`agent-native`), such as OpenAI Sound (`connector_openai_audiogen`) in Codex and ChatGPT, with an optional cross-host Codex CLI bridge (`codex-cli`) or user-supplied WAV ingestion (`existing-file`) when running outside Codex.

## Host-native Codex Sound (`agent-native`)

When the host Agent advertises OpenAI Sound (`connector_openai_audiogen`):

- Declare native capabilities to `audio sfx route --capabilities <caps.json>`:
  ```json
  {
    "supported": true,
    "operations": ["text-to-audio", "continue-signed-state"],
    "provider_name": "codex-sound"
  }
  ```
- For `text-to-audio`, call `generate_audio` with `seconds` in 0.1-second increments, an explicit non-speech `caption.description` (specifying sound source, timing, and listening perspective; no music or vocals), and distinct seeds for each requested candidate.
- For `continue` with a matching signed `.dat` file from an earlier Sound generation (`continuation_state_path`), call `extend_audio` with `source_state` set to that `.dat` path and omit `voice_id`.
- Save each downloaded unmodified WAV as `raw/candidate-XX.wav` (and keep any matching `.dat` private alongside it). Never print signed download URLs, tokens, or raw task IDs.
- Register the immutable candidates into the shared pipeline with:
  ```powershell
  python skills/forge-text-audio/scripts/run.py audio sfx ingest-candidates `
    --request <request.json> --decision <decision.json> `
    --candidate <raw/candidate-01.wav> --candidate <raw/candidate-02.wav> --candidate <raw/candidate-03.wav> `
    --repo-root <repo> --out-dir <run-dir> --state <job-state.json> --now <utc>
  ```
- Continue with the standard `audio sfx process`, `record-review`, and `validate` commands.

### Safety and recovery rules

- Submit each take once. If status is `unknown`, check the original task ID once with `get_audio_result` rather than regenerating.
- If Sound returns `moderation_blocked`, stop immediately; never retry, rephrase, or switch providers to bypass a block.
- Never replace a failed or unavailable Sound call with procedural Python, FFmpeg, or MIDI synthesis.

## Cross-host Codex CLI bridge (`codex-cli`)

When running `forge-text-audio` in a host Agent without native Sound tools (for example, Antigravity or Claude Code), run a non-mutating preflight first:

```powershell
python skills/forge-text-audio/scripts/run.py audio sfx provider preflight --provider codex-cli --out <codex-preflight.json>
```

`scripts/providers/codex_sound.py` checks:

1. A working local `codex` CLI binary (preferring newer Desktop Codex builds on Windows when present).
2. A cached OpenAI Sound (`audiogen`) plugin under `$CODEX_HOME/plugins`.
3. Non-secret config inspection confirming `config.toml` is not locked to a custom third-party `model_provider` that lacks OpenAI's first-party `connector_openai_audiogen`.
4. Local `ffmpeg` and `ffprobe`.

If preflight reports `available: true`, pass `--codex-preflight <codex-preflight.json>` to `audio sfx route` and run `audio sfx generate` to drive `codex exec` in an isolated temporary workspace. If preflight reports `available: false`, ask the user to run inside Codex, authenticate Codex for Sound, or supply WAV candidates via `--selection existing-file`.

## Unsupported local-WAV edits

Codex Sound generates new stereo audio from text and extends only its own signed `.dat` states; it does not support `redraw`, `inpaint`, or unsigned-WAV `continue` on arbitrary local WAV files. When a user asks for those edits:

1. Explain the limitation clearly and recommend regenerating fresh high-fidelity takes with Sound (or using `extend_audio` if a signed `.dat` exists).
2. Only route to `stable-audio-local` if the user explicitly insists on local audio-to-audio editing and confirms the degraded fallback (`--selection stable-audio-local --allow-fallback`).
