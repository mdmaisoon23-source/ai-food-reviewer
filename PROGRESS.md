# Build progress

## 2026-12-08
- Build continuation kicked off (Instinct task agent), per Mohammed's instruction: master prompt from Claude, build with OpenCode subagents, push after every step, completely free stack.
- Verified write access to this repo with the existing vault "GitHub token".

## 2026-12-14
- Realistic human presenter (Instinct task agent), at Mohammed's request: the cartoon avatar is replaced by a photoreal portrait lip-synced to the voiceover.
  - `backend/services/presenter.py`: engine behind `PRESENTER_ENGINE` (`avatar` | `sadtalker` | `worker`), presenter-scene selection, per-clip fallback to the cartoon, optional render-on-sped-up-audio speedup.
  - `video_assembler.py`: presenter inset overlaid only during its own scene, cartoon suppressed there; old `TALKING_HEAD_URL/CMD` configs still work.
  - `backend/assets/characters/presenter.png`: AI-generated fictional portrait (no real likeness).
  - `docs/PRESENTER.md`: licence table, real timings (SadTalker CPU ~85 min per 11.3 s at 256 px on 2 vCPU, ~113 s on a free Colab T4), and the free-GPU options.
  - Wav2Lip is deliberately not used: its weights are non-commercial only.
- Kaggle free-GPU dispatcher (Instinct task agent): `backend/services/kaggle_dispatch.py` renders the presenter scenes on Mohammed's own free Kaggle GPU. One kernel per render (portrait and scene audio inlined as base64), `kaggle kernels push` / `status` / `output`, clips pulled back into the job, and a fallback to the cartoon avatar on every failure branch: no credentials, push rejected, kernel error, timeout, missing or empty clips, download failure. Engine selected with `PRESENTER_ENGINE=kaggle`; `KAGGLE_USERNAME`, `KAGGLE_KEY` and `KAGGLE_ENGINE_DATASET` configure it. 20 unit tests in `tests/test_kaggle_dispatch.py`, no network. Default is still the cartoon avatar.
- Kaggle quota guard and engine-dataset helper: `kaggle_dispatch.create_engine_dataset()` creates or versions the private `sadtalker-engine` dataset through the CLI (token only, no browser sign-in), and every kernel outcome is recorded in `data/presenter/kaggle_state.json`. After `KAGGLE_MAX_CONSECUTIVE_TIMEOUTS` (default 2) timeouts in a row the dispatcher refuses to push rather than spending the week's GPU allowance; `KAGGLE_RESET=1` clears it. 7 more tests.
- Kaggle preflight before any upload: `kernel-metadata.json` sets `is_private` explicitly (the kernel embeds the portrait and scene audio), and `create_engine_dataset()` now refuses to upload while third-party weights with unclear terms are in the engine directory (`checkpoints/BFM`, `checkpoints/hub`, `gfpgan/weights`). The dataset carries Kaggle licence `other` with a description naming Apache-2.0 for SadTalker and the third-party components, plus a generated `NOTICE.md`, and `dataset-metadata.json` states `isPrivate: true` rather than relying on Kaggle's default. 7 more tests.
