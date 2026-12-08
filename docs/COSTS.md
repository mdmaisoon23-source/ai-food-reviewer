# Costs and Free-Tier Limits

The AI Food Reviewer Engine is designed to run **100% free by default** using zero-cost cloud services and open-source software.

## External Dependencies & Cost Table

| Service / Tool | Purpose | Requires API Key? | Free Tier Limits (Approximate / Subject to Change) | Fallback / Behavior on Limit |
|---|---|---|---|---|
| **Groq API** | LLM script generation | Optional (`GROQ_API_KEY`) | Generous free tier token limits on `openai/gpt-oss-120b` | Falls back automatically to local deterministic template scripts |
| **Edge-TTS** | Primary high-quality voiceover | No | Free public Microsoft Edge speech synthesis API | Falls back to `gTTS`, then `espeak-ng`, then silent wav |
| **gTTS** (Google TTS) | Secondary voiceover fallback | No | Public unauthenticated endpoint | Falls back to `espeak-ng` or silent wav |
| **OpenStreetMap Nominatim** | Place lookup & geocoding | No | Policy: max 1 request/sec, descriptive User-Agent required | Falls back gracefully to raw user text (does not fail pipeline) |
| **Render Web Service** | App hosting & web UI | No | Free tier: 512 MB RAM, ephemeral disk, sleeps after 15m idle | Cold start delay (~30-60s) handled by frontend auto-retry |
| **GitHub Actions** | Cloud rendering workflow | No | Public repositories: Free unlimited runner minutes (2,000 mins/mo for private repos) | Runs locally on Render web service or can delegate via Actions |
| **SQLite** | Local job store & queue | No | Unlimited local file storage | Subject to size cap and retention purging |

## Zero-Cost Guarantee

With all optional API keys (`GROQ_API_KEY`, `GITHUB_TOKEN_DISPATCH`) unset:
- The backend boots successfully.
- Scripts generate via robust local templates.
- Voiceovers synthesize via Edge-TTS / gTTS / espeak / stub.
- Videos assemble correctly via Pillow and FFmpeg.
- All offline tests pass with 100% success rate.
