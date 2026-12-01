# StudyMate — Real-time AI Tutor

A minimal FastAPI application with static browser files. There is no Node, Vite, Next.js, database, login, or paid AI API requirement.

## Run locally

```bash
python -m venv .venv
# Windows PowerShell: .venv\\Scripts\\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` (Windows PowerShell: `Copy-Item .env.example .env`) and add an OpenRouter key if you want general-topic LLM tutoring and photo OCR. Then run:

```bash
uvicorn backend.main:app --reload
```

Open http://127.0.0.1:8000. Without an OpenRouter key, supported linear/quadratic equations and calculus questions use deterministic SymPy fallback lessons. Add an OpenRouter key for general-subject explanations and photo OCR. The configured default is `openrouter/free`; the backend calls the OpenRouter Chat Completions endpoint only.

## Architecture and methods

- `backend/main.py`: FastAPI JSON APIs, OpenRouter chat-completions/OCR, Edge TTS WebSockets, Python verification orchestration, context-aware Q&A and lesson WebSocket state machine.
- `backend/solver.py`: dynamic SymPy steps for linear and quadratic equations, calculus verification, graph intersections, an AST-validated 3-second Python subprocess, spoken/caption/LaTeX beat generation and lesson-position state.
- `frontend/index.html`, `frontend/app.js`, `frontend/styles.css`: plain static HTML/CSS/JS with CDN KaTeX, JSXGraph and Mermaid; a native canvas drawing overlay; persistent board blocks; safe arithmetic graph-expression parser; browser speech recognition and microphone-energy interruption.
- Voice output uses `edge-tts` (`en-US-AriaNeural`, `ta-IN-PallaviNeural`) with browser `speechSynthesis` fallback. Voice input uses the browser Web Speech API where supported.

## Verification and tests

```bash
pytest -q
```

The tests cover dynamic linear/quadratic/calculus verification, the `2x + 6 = 14` graph intersection, Python sandbox restrictions and timeout, Python calculation verification, Edge TTS adapter behavior, WebSocket interruption/exact resume, understanding-check advancement, OpenRouter verification/context injection, and frontend source-level regression checks.

The sandbox is a restricted subprocess with an AST allowlist and timeout, not a hardened operating-system container. Do not expose it to untrusted public traffic without additional OS-level isolation (e.g. seccomp/container limits).

## Limits

OpenRouter free-model availability and Edge TTS require internet access. Browser speech recognition support varies by browser and operating system. Browser speech synthesis fallback depends on installed voices. The deterministic SymPy fallback focuses on one-variable linear/quadratic equations, derivatives and indefinite integrals; broader subjects use the configured free LLM. Session state is in memory and is cleared when the server restarts; it is suitable for a local demo, not a multi-worker production deployment.
