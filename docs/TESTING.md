# Testing Guide

This document outlines how to run the test suite and verify the AI Food Reviewer Engine locally and in CI.

## Prerequisites

- Python 3.10+
- Node.js 18+
- FFmpeg (`ffmpeg -version`)
- espeak-ng (`espeak-ng --version`, optional fallback)
- libraqm0, libharfbuzz0b, libfribidi0 (for Tamil complex-script shaping in Pillow)

## Installing Dependencies

```bash
# Backend runtime and dev dependencies
pip install -r backend/requirements.txt -r backend/requirements-dev.txt

# Frontend dependencies
cd frontend && npm ci
```

## Running Tests

Tests are organized under `tests/` and use `pytest`. They run offline and deterministically by default.

```bash
# Run default offline tests (unit, pipeline, place parser, script generator, tts stub, text layout)
pytest -m "not network"

# Run tiny draft video render tests (requires FFmpeg)
pytest -m render

# Run with coverage report
pytest -m "not network" --cov=backend --cov-report=term-missing

# Run live network tests (requires explicit opt-in and live API keys)
TEST_LIVE_NETWORK=1 pytest -m network
```

## Test Markers (`pytest.ini`)

- `unit`: Fast offline unit tests.
- `render`: Tests that invoke FFmpeg to render tiny draft-profile videos.
- `network`: Tests requiring live external HTTP calls (skipped unless `TEST_LIVE_NETWORK=1`).
- `slow`: Long-running test cases.

## Linting and Type Checking

```bash
# Run Ruff linter across backend code and tests
ruff check .
```
