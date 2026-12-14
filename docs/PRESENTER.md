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
   running after the browser closes. Built: `backend/services/kaggle_dispatch.py`, selected with
   `PRESENTER_ENGINE=kaggle`. Design below.

### Kaggle dispatcher: design

The goal is GPU speed with nothing left open: no Colab tab, no PC, no card. A free Kaggle account
gets 30 GPU-hours a week (P100 or 2xT4 per session), and a "Save & Run All" kernel keeps running
after the browser closes, for up to about 9 hours.

**What it needs from Mohammed.** One Kaggle API token, created in his own account (Settings -> API
-> Create New Token), stored as the repo secrets `KAGGLE_USERNAME` and `KAGGLE_KEY`. The account
stays his; nothing else is shared.

**What the repo sends.** Per render, the dispatcher (a sibling of `services/github_dispatch.py`)
takes the TTS audio of the presenter scenes plus the portrait, base64s them into a generated
`kaggle/presenter_job/kernel.py` built from a checked-in template, and writes a
`kernel-metadata.json` with `enable_gpu: true`, `enable_internet: true` and the private
`sadtalker-engine` dataset attached (SadTalker code plus the 1.5 GB of checkpoints, uploaded once,
so no run downloads them). Then `kaggle kernels push -p kaggle/presenter_job`.

**What happens inside the kernel.** Decode the audio and portrait, run SadTalker per scene with the
same flags the CPU path uses (`--size 256 --preprocess crop --still`), write `clip_<scene>.mp4`
into `/kaggle/working`. About 7 minutes for 40 seconds of speech on a T4.

**Where the clip comes back.** The dispatcher polls `kaggle kernels status` every 30 seconds. On
`complete` it runs `kaggle kernels output <kernel> -p work_dir`, which pulls `/kaggle/working`
down, and hands the clips to the normal assembler. Nothing is published anywhere public.

**When the run fails.**
- Kernel status `error`: pull the kernel log, keep its last 40 lines on the job record, fall back
  to the cartoon avatar and finish the video.
- GPU quota exhausted: Kaggle reports it in the log; fall back to the cartoon and note the quota
  reset on the job record. A quota failure must never leave a job stuck.
- Timeout: hard cap of 25 minutes per render (a 40-second review needs about 7). On timeout the
  dispatcher stops polling and falls back. The Kaggle CLI cannot cancel a running kernel, so that
  kernel runs to completion in the background and its output is simply never fetched; it costs
  quota, not correctness.
- Push rejected (bad token, renamed dataset): record the Kaggle error and fall back. The presenter
  engine is never the reason a video fails.
- One kernel per job at a time; the existing job queue already serialises renders.

**What it costs.** Zero. 30 GPU-hours a week is roughly 250 reviews at 7 minutes each.

**Turning it on.** Four environment variables and nothing else:

```
PRESENTER_ENGINE=kaggle
KAGGLE_USERNAME=<from kaggle.json>
KAGGLE_KEY=<from kaggle.json>
KAGGLE_ENGINE_DATASET=<your-user>/sadtalker-engine
```

Optional: `KAGGLE_POLL_INTERVAL_SEC` (default 30) and `KAGGLE_KERNEL_TIMEOUT_SEC` (default 1500).
Without credentials the engine reports itself unavailable and the cartoon avatar is used, so a
half-configured deployment cannot break a render.

**The one-time dataset.** The `sadtalker-engine` dataset has to exist once: the SadTalker repo plus
its `checkpoints/` (the 1.5 GB the CPU path downloads on every run). The token is enough to create
it, no browser sign-in:

```
kaggle datasets create -p /path/to/SadTalker      # first time
kaggle datasets version -p /path/to/SadTalker -m "engine refresh"
```

`kaggle_dispatch.create_engine_dataset(dir)` writes the `dataset-metadata.json` and runs whichever
of those two is needed, so this is one function call. After that every render just attaches it.

**What the dataset may contain, and its licence.** SadTalker's own code and its model release are
Apache-2.0; the project states it removed the non-commercial restriction it carried earlier. Its
checkpoint folder, however, also holds files from other projects that SadTalker does not relicense:
`checkpoints/BFM` (the Basel Face Model, academic / non-commercial upstream), `checkpoints/hub`
(face-alignment detector weights) and `gfpgan/weights`. Uploading those into a dataset is
redistribution, which is a sharper question than using them locally.

So the upload carries the Kaggle licence `other` with an explicit description, never a permissive
licence, and `create_engine_dataset()` refuses to upload at all while any of those three
directories is present. None of them is needed to render: the run uses the repository code,
`checkpoints/SadTalker_V0.0.2_256.safetensors` and `checkpoints/mapping_00109-model.pth.tar`
(`--still` selects that mapping net), and facexlib downloads its own detector weights on first use,
as the probe run did. Those weights are fetched by the library at runtime rather than
redistributed here, so the engine directory is trimmed to SadTalker's own files.
`preflight_engine_dir()` also refuses an engine that is missing any of those four files, because a
dataset short one of them fails only after it has burned a run. A generated `NOTICE.md` names every
third-party component, the upstream source, and the fact that nothing of the owner's is in the
dataset.

**Kernel privacy.** The generated kernel embeds the portrait and the scene audio, so its source
must stay private. `kernel-metadata.json` sets `is_private` to `true` explicitly rather than
relying on a default, and the first real push must be checked on the Kaggle page: if the notebook
is not private, stop and do not run it again until that is fixed.

**Quota guard.** A kernel that times out cannot be cancelled from the CLI, so it keeps running and
spending his 30 GPU-hours a week. The dispatcher records the outcome of every kernel in
`data/presenter/kaggle_state.json`: consecutive timeouts and the GPU-hours a timeout burned (the
time waited, which is a lower bound on what the kernel actually used). After
`KAGGLE_MAX_CONSECUTIVE_TIMEOUTS` (default 2) timeouts in a row it stops dispatching altogether and
says so, so a broken job cannot eat the week's allowance. `KAGGLE_RESET=1` clears the streak.

**What is not decided yet.** Whether the clips come back through `kernels output` (simplest) or a
versioned dataset (survives a kernel timeout), and whether to keep a warm kernel between jobs
(faster, burns quota). Both are implementation choices, not blockers.

## Responsible use

The portrait is AI-generated, and the video keeps the `AI-GENERATED` badge. Do not swap in a real
person's photo without their consent, and do not present the review as a real customer
experience.
