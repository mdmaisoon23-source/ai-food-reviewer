# Realistic human presenter

The videos used to star a cartoon. This is what replaced it, what it costs, and what it
honestly looks like.

## What the character was

`backend/services/characters.py` draws each character with Pillow primitives: an ellipse for the
head, arcs for eyes and mouth, a pieslice for hair, a rounded rectangle for the shirt.
`FrameRenderer.render` in `backend/services/video_assembler.py` picks one of four drawn mouth
shapes per frame from the voiceover loudness envelope. There is no photograph, no 3D model and no
video anywhere in the pipeline: the "dummy" is a flat vector drawing whose mouth opens on loud
syllables.

## What replaces it

A photoreal portrait (`backend/assets/characters/presenter.png`, an AI-generated fictional person
so no real likeness is involved) animated so it actually speaks the Tamil or English voiceover.
The clip is composited as a face-cam inset on the scenes named in `PRESENTER_SCENES` (default
`intro,verdict`); the rest of the video stays on B-roll and captions, which is better editing and
much cheaper to render.

The cartoon is still the default and the fallback. If the engine is missing, slow, broken or the
portrait is absent, the video renders exactly as before.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `PRESENTER_ENGINE` | `avatar` | `avatar`, `sadtalker` (this machine) or `worker` (free-GPU worker) |
| `PRESENTER_SCENES` | `intro,verdict` | Scenes the presenter appears in |
| `PRESENTER_PORTRAIT` | `backend/assets/characters/presenter.png` | Portrait to animate; falls back to `PORTRAIT_PATH` |
| `PRESENTER_SIZE` | `256` | SadTalker render size (256 or 512) |
| `PRESENTER_ENHANCER` | empty | `gfpgan` sharpens the face and multiplies render time |
| `PRESENTER_SPEEDUP` | `1` | Render on sped-up audio then slow the clip back; `2` halves the compute and gives a 12.5 fps presenter |
| `PRESENTER_TIMEOUT` | `21600` | Per-clip timeout in seconds |
| `SADTALKER_DIR` | `/tmp/SadTalker` | Where SadTalker is cloned |
| `PRESENTER_CMD` | empty | Override the engine command; placeholders `{image} {audio} {outdir}` |
| `TALKING_HEAD_URL` | empty | Free-GPU worker base URL (`colab/head_worker.py`) |

`PRESENTER_ENGINE=sadtalker` on GitHub Actions, with a portrait, is the whole configuration.

## The engines, and why these

| Engine | Licence | Runs on | Reality |
| --- | --- | --- | --- |
| SadTalker | Apache-2.0 (repo) | CPU or GPU | Photo + audio to a talking head with head motion and blinks. GPU: 11 s clip in ~113 s on a free Colab T4. CPU: our own run on a free Actions runner did 3 s of speech in 535 s, about 3 minutes of compute per second of speech. |
| LivePortrait | MIT | GPU | Better motion, but audio-driven lip-sync needs a separate motion model (JoyVASA), which is diffusion and far slower on CPU. |
| MuseTalk | MIT | GPU | Good mouth quality, needs a source video, mouth only. |
| LatentSync | Apache-2.0 | GPU | Diffusion; minutes per second even on a GPU. |
| Wav2Lip | Non-commercial | CPU | The only model that is comfortable on a CPU, and the weights are trained on LRS2: the authors state commercial use is "strictly prohibited". Excluded on purpose. |

Timings are from the SadTalker project's own hardware guide (updated 25 November 2026) and were
reproduced on the free GitHub Actions runner; see `docs/evidence/presenter/timings.json`.

## Cost and time

- Cost: zero. SadTalker is Apache-2.0, the models are free downloads, and the render runs on the
  free GitHub Actions runner (public repo) or on a free Colab T4.
- CPU-only free hosting: measured at 535 s for a 3-second clip on the free runner, so about
  3 minutes of compute per second of presenter (the SadTalker project reports a slower 2-vCPU
  machine at ~7.5 minutes per second). A 10-second presenter is roughly 30 minutes of runner
  time: fine as an unattended batch job, not usable for a 50-second review with the presenter on
  screen throughout.
- Free GPU: about 10x faster than real time, so a 40-second review takes roughly 7 minutes.

## Rendering on a free GPU

The app itself cannot run this. Render's free plan is 512 MB and a fraction of a CPU; it serves
the UI and dispatches work elsewhere.

1. **GitHub Actions (works today, slow).** Set `PRESENTER_ENGINE=sadtalker` in the workflow and
   dispatch `Generate Review`. The presenter step installs SadTalker, caches the 1.5 GB of
   checkpoints, and renders on the runner. Expect ~75 minutes for a 10-second presenter.
2. **Colab free T4 (fast, needs a tab open).** `colab/head_worker_colab.ipynb` installs SadTalker
   on a T4 and exposes it over a tunnel; set `TALKING_HEAD_URL` and `TALKING_HEAD_TOKEN` and the
   app uses it through `PRESENTER_ENGINE=worker`. No card, no billing, but the session has to be
   started by hand and dies when the tab closes.
3. **Kaggle notebooks (fast, unattended).** Free GPU hours, and a "Save & Run All" kernel keeps
   running after the browser closes. Needs a Kaggle API token in the repo secrets and a small
   dispatcher. Not built yet.

## Responsible use

The portrait is AI-generated, and the video keeps the `AI-GENERATED` badge. Do not swap in a real
person's photo without their consent, and do not present the review as a real customer
experience.
