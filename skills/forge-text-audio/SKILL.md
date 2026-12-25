---
name: forge-text-audio
description: "Generate, validate, and deliver explicitly requested game sound effects and ambience using host-native Sound (such as Codex Sound) first, optional Codex CLI bridge or user-supplied WAVs next, and local Stable Audio 3 Small-SFX strictly as a last-resort fallback, with Unity AudioClip integration. Use only when the user explicitly asks for non-speech game audio; do not trigger for visual-only work, dialogue, voice-over, songs, or complete musical scores."
---

# Forge Text Audio

Use this Skill only when the user explicitly requests a game sound effect, UI sound, action sound, ambience, or non-verbal creature sound. Do not add audio as a side effect of map, sprite, or video work. Reject dialogue, speech, voice-over, songs, and complete musical scores instead of silently selecting another provider.

## Provider priority

1. **Primary (`agent-native`)**: Prefer the host Agent's native Sound / text-to-audio tool first, such as Codex / ChatGPT Sound (`connector_openai_audiogen`: `generate_audio` for `text-to-audio`, and `extend_audio` for `continue` when a matching signed `.dat` continuation state is supplied). Never auto-route to local Stable Audio 3 when a primary route is available or missing.
2. **Secondary (`codex-cli` or `existing-file`)**: When the current host Agent lacks native Sound tools, run a read-only `audio sfx provider preflight --provider codex-cli` to check whether a local Codex CLI with the Sound (`audiogen`) plugin can bridge generation through `scripts/providers/codex_sound.py`, or let the user supply existing WAV candidate(s) (`--selection existing-file`) generated in Codex or another primary tool.
3. **Last-resort fallback only (`stable-audio-local`)**: Local Stable Audio 3 `small-sfx` produces noticeably lower SFX fidelity and **must never be chosen as the primary or default provider**. Use it only when no higher-quality native or external route can fulfill the request AND the user explicitly confirms the degraded fallback (`--selection stable-audio-local --allow-fallback`).
4. **Local-WAV editing boundary (`redraw`, `inpaint`, or unsigned-WAV `continue`)**: Codex Sound does not edit external or unsigned local WAV files (`extend_audio` only accepts signed `.dat` states created by Sound). Always advise the user to regenerate fresh takes with Sound (or continue from a matching `.dat`) first; fall back to `stable-audio-local` only if the user explicitly insists on local audio-to-audio editing and confirms the quality trade-off.

## Workflow

For Python interpreter/package issues, use the
[Python environment guide](../../install/python-environment.md). Report the
actual environment and offer precise manual steps or authorized Agent help.
This permits scoped Python setup after user authorization; it does not replace
provider setup or personal license acceptance.

1. Group intake questions into sound, mode/source, and delivery. Ask for one consolidated request confirmation. Support `text-to-audio`, `redraw`, `inpaint`, and `continue` (with optional `continuation_state_path` for Sound `.dat` continuation).
2. Preserve the user's original request and build an English SFX/ambience prompt package (strictly non-speech, no music). Use three candidates for text generation and redraw, and one candidate for inpainting and continuation unless the confirmed request overrides the count.
3. Run `audio sfx plan` and `audio sfx route` with the host's actual advertised audio capabilities (`--capabilities`) and, when non-native, an optional read-only `codex-cli` preflight (`--codex-preflight`). Never auto-select `stable-audio-local`. If no primary route is ready or the user requested an unsigned local-WAV edit, stop with `needs_user_action` and present the primary options first; unlock `stable-audio-local` only after explicit user fallback confirmation (`--selection stable-audio-local --allow-fallback`) and a passing offline preflight.
4. Generate or collect immutable raw candidates:
   - For `agent-native` (e.g. Codex Sound): invoke `generate_audio` (or `extend_audio` with a signed `.dat`), save each unmodified WAV under `raw/candidate-XX.wav` (keeping task IDs, signed URLs, and `.dat` files private), and register them with `audio sfx ingest-candidates`.
   - For `existing-file`: register user-supplied WAV(s) with `audio sfx ingest-candidates`.
   - For `codex-cli`: run `audio sfx generate` using `scripts/providers/codex_sound.py` over the shared binary UTF-8 JSON protocol.
   - For explicit last-resort `stable-audio-local`: run `audio sfx generate` through `scripts/providers/stable_audio.py` with the repository-local `game-visual-forge.local.json` runtime configuration. Decode provider latents without the official API's destructive output clamp, record peak/overrange metrics, and apply only enough global attenuation to keep the peak at or below -1.0 dBFS without boosting quiet audio.
5. Keep written raw candidates and source audio immutable. Process into a separate staging directory with `audio sfx process`, validate 44,100 Hz, 16-bit signed PCM WAV delivery, conform minor provider rounding without boosting quiet signals, and record SHA-256 hashes, waveform, spectrum, loop evidence, and protected-region evidence. UTF-8 is mandatory for every subprocess because paths, original requests, logs, and Unity names may be non-ASCII.
6. Present playable candidates and require the user's final listening approval. Record exactly these checks: prompt/action match; transient/impact clarity; noise/generation artifacts; unwanted speech/music; spatial/channel suitability; loop/tail quality. Do not publish with a failed or missing check.
7. If Unity delivery is requested, import the approved `unity-audio-manifest.json` with the independent UPM package at `integrations/unity/com.game-visual-forge.audio`. The package imports `AudioClip` assets and does not create or modify scene objects.
8. Only when the user explicitly requests scene placement, use Unity MCP to create or reuse an `AudioSource`, bind the imported clip, apply playback and spatial settings, save the target scene, and verify that unrelated scene roots are unchanged.

## Required safeguards

- Never retry a failed, `moderation_blocked`, or `generation_unknown` attempt automatically, and never synthesize code/DSP/MIDI audio as a substitute for a failed Sound call.
- Never install Codex, Python packages, FFmpeg, or Stable Audio weights without explicit user setup authorization, and never accept model licenses for the user.
- Reject generated one-shots with continuous dense energy and no credible transient-to-tail decay as `dense-noise`; do not present them for listening approval.
- Never treat a local WAV as proof that Unity import or scene placement succeeded.
- Publish WAV only: 44,100 Hz, 16-bit signed PCM, mono or stereo as confirmed. Do not publish MP3, OGG, FLAC, AIFF, or an upsampled 48 kHz copy.
- Use the repository command surface through `scripts/run.py`; do not duplicate business logic in this Skill launcher.

Read [codex-sound-workflow.md](references/codex-sound-workflow.md) for the primary host-native Sound and Codex CLI bridge workflows, [stable-audio-workflow.md](references/stable-audio-workflow.md) for the last-resort local fallback protocol, and [processing-and-quality.md](references/processing-and-quality.md) for deterministic processing and review gates.
