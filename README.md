# Class Quality Assessor

Rates a recorded 8x8 online chess class as **Poor / Average / Good / Excellent** and
explains the rating with timestamped, verifiable observations (with video thumbnails).

**Live app:** https://class-quality-ai-gsmi5fqfgso9taipwbf6py.streamlit.app/
(protected by an access code, shared with the submission, so the API quota cannot be abused).
No code? Paste your own API key in the sidebar instead: Gemini (free, recommended,
watches the video), Groq (free), OpenAI, Anthropic Claude, or any OpenAI-compatible
endpoint. Your key is kept only for your browser session, is sent only to that provider,
and never unlocks the app's own keys.

## How it works

```
recording (+ optional Zoom .vtt)
 ├─ local (no AI): duration, dead-air detection, speaker/turn metrics from the VTT
 ├─ AI judge (pluggable):
 │    Gemini     – watches a compressed copy of the video + audio natively   (default)
 │    Groq, OpenAI, Anthropic Claude, custom OpenAI-compatible endpoint –
 │               speech-to-text (Groq/OpenAI Whisper, or the .vtt) + vision model on
 │               sampled frames + text judge; Claude and custom endpoints need the .vtt
 │    → 1–5 score per rubric criterion, each with timestamped evidence (validated JSON)
 └─ deterministic scoring: weighted score → label, plus hard caps for setup defects
```

The rubric (`classq/rubric.py`) is derived from the organiser's reviewer notes:
opening & rapport, individual engagement, energy & warmth, teaching clarity, closure &
homework, and visual/AV setup (8x8 branded background, tutor face visible, camera on,
lighting). The model only scores criteria; **the label is computed in code**
(`classq/scoring.py`), so it is auditable and stable.

## Run locally

Requires Python 3.11+. ffmpeg is bundled via `imageio-ffmpeg`.

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; use `source .venv/bin/activate` elsewhere
pip install -r requirements-dev.txt
cp .env.example .env              # add GEMINI_API_KEY and/or GROQ_API_KEY
streamlit run app.py
```

Free keys: Google AI Studio (Gemini) and console.groq.com (Groq).

### Evaluate on the labelled samples

```bash
python -m scripts.evaluate "/path/to/class recordings" --provider gemini
python -m scripts.evaluate "/path/to/class recordings" --provider gemini --no-vtt
python -m scripts.evaluate "/path/to/class recordings" --rescore   # retune thresholds on cache
```

Expects label subfolders (`excellent`, `good`, `average`, `weak`, `quality issue`);
prints per-class results, exact / within-one-tier agreement and a confusion matrix.
Results are cached in `eval_results/` (gitignored).

### Tests

```bash
pytest && ruff check .
```

## Deploy (Streamlit Community Cloud)

1. At https://share.streamlit.io, **Create app** from this repo: branch `main`,
   main file `app.py`, Python 3.12.
2. Under **Advanced settings -> Secrets**, add (top-level keys become env vars):

   ```toml
   GEMINI_API_KEY = "..."
   ACCESS_CODE = "..."      # optional; gates the UI
   # GROQ_API_KEY = "..."   # optional fallback provider
   ```

Free-tier notes: the app sleeps after inactivity (first load takes ~30 s), and memory
is limited, so for very large recordings (300 MB+) prefer the **Link** tab, which
streams the download to disk instead of holding the upload in memory.

A `Dockerfile` (port 7860) is included for container hosts such as Hugging Face
Docker Spaces or Cloud Run.

## Configuration

All settings are environment variables (see `classq/config.py`):

| Provider | Key | Model settings |
|---|---|---|
| Gemini | `GEMINI_API_KEY` | `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS`, `GEMINI_VIDEO_FPS` |
| Groq | `GROQ_API_KEY` | `GROQ_JUDGE_MODEL`, `GROQ_VISION_MODEL`, `GROQ_ASR_MODEL` |
| OpenAI | `OPENAI_API_KEY` | `OPENAI_MODEL` (default `gpt-5-mini`), `OPENAI_ASR_MODEL` |
| Anthropic | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` (default `claude-opus-5-5`), `ANTHROPIC_EFFORT` |
| Custom | `CUSTOM_API_KEY` | `CUSTOM_BASE_URL`, `CUSTOM_MODEL`, `CUSTOM_ASR_MODEL`, `CUSTOM_JSON_MODE` |

General: `DEFAULT_PROVIDER`, `FRAME_SAMPLES`, `TRANSCRIPT_CHAR_BUDGET`, `SILENCE_MIN_SEC`,
`MAX_UPLOAD_MB`, `ACCESS_CODE`. Custom endpoints must be public `https://` URLs unless
`ALLOW_PRIVATE_ENDPOINTS=true` (for a local Ollama; never enable it on a public host).

## Data handling

- Recordings are never committed (`.gitignore`) and never persisted by the app: each
  request uses a temp dir deleted before the report renders.
- Files uploaded to Gemini are deleted immediately after the assessment.
- **Free-tier caveat:** Google's free Gemini API tier may use inputs to improve its
  products. Confirm with the organiser that this is acceptable for recordings of
  children, or use a paid / no-retention tier.

## Project layout

| Path | Responsibility |
|---|---|
| `app.py` | Streamlit UI (thin) |
| `classq/pipeline.py` | Orchestration |
| `classq/rubric.py` | Criteria, weights, calibration anchors, prompts |
| `classq/scoring.py` | Score → label, setup caps |
| `classq/providers/` | `gemini_judge.py` (native video); `frames_judge.py` (ASR + frames + judge) with `openai_compat.py` / `anthropic_backend.py` backends; contract in `base.py` |
| `classq/media.py` | ffmpeg: compression, silence detection, frames |
| `classq/transcript.py` | VTT parsing, engagement metrics, budgeted rendering |
| `classq/fetch.py` | Link download (Drive support, size cap, SSRF guard) |
| `scripts/evaluate.py` | Agreement against labelled samples |
