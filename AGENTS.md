# AI Food Reviewer Engine: agent rules

Goal: maintain and complete the AI Food Reviewer Engine described in MASTER_PROMPT.md (React + FastAPI + FFmpeg, deployable on Render free tier and GitHub Actions, 100% free stack). MASTER_PROMPT.md is the binding spec: follow it exactly, every file in full, no placeholders, no TODO.

- Plan first: write docs/plan.md (technical plan + file tree), then build phase by phase.
- Subagents write the code: backend. tester verifies. The primary agent only delegates and reviews.
- Local runtime is Python 3.10+ and Node 18+; ffmpeg is installed in the sandbox.
- Test loop: install deps, run pytest, run the app, then drive the review-generation flow through the api MCP server (scripts/api_mcp.py) and scripts/simulate.py. Do not claim a step works without test output or MCP output.
- After every small step: `git add -A && git commit && git push origin main` and append to docs/progress.md. Push after EVERY commit; the workspace can be reset without warning.
- Never commit secrets. .env.example carries placeholders only. GROQ_API_KEY stays in env/Secrets only.
- Everything must stay free by default: Groq free tier, Edge-TTS/gTTS, OSM Nominatim, Render free, GitHub Actions free minutes.
