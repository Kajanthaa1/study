# Final regression and smoke-test report

## Automated tests

Command: `pytest -q`

Result: **35 passed**.

Coverage includes:
- Dynamic SymPy linear and quadratic equation lessons, including implicit multiplication and quadratic roots.
- Exact calculus verification and graph intersections (including both real intersections for a quadratic graph).
- Restricted Python execution, blocked filesystem/network operations and execution timeout.
- Statistics verification and model-provided programming verification snippets.
- Edge TTS adapter and Tamil voice selection using a fake Edge TTS stream.
- WebSocket understanding-check advancement and interruption/resume at the exact same `(step_idx, beat_idx)`.
- OpenRouter verification payload, language and current-step context propagation.
- Frontend regression checks for persistent board rendering, JSXGraph point arguments, safe graph expression parsing, canvas sizing, Hold-to-Talk, in-lesson OCR, playback speed and TTS understanding checks.

Additional checks: `node --check frontend/app.js` and `python -m compileall -q backend` both passed.

## Live FastAPI smoke test

Started Uvicorn locally and verified HTTP 200 responses for `/`, `/static/app.js`, `/static/styles.css` and `/api/health`.

Verified live `/api/lesson` responses:
- `Solve 2x + 6 = 14 and show it on a graph` → `x = 4`, SymPy verified, graph intersection `(4, 14)`.
- `Solve 5x - 10 = 20` → `x = 6`, SymPy verified.
- `Solve x^2 + 4x + 3 = 0` → `x = -3, x = -1`, SymPy verified.
- `Calculate the mean of 2, 4, 6` → `4`, Python verified.
- Quadratic graph `x^2 + 4x + 3 = 0` → real intersections `(-3, 0)` and `(-1, 0)`.

## Chromium UI smoke test and environment limitation

The Chromium browser executable was available. Direct navigation to the local Uvicorn origin was blocked by the execution environment with `net::ERR_BLOCKED_BY_ADMINISTRATOR`. To still exercise the actual frontend JavaScript in a real Chromium DOM, the HTML/CSS/JS were loaded into a Chromium page with mocked HTTP/WebSocket/TTS/CDN adapters.

That browser run verified lesson transition, beat rendering, pause/interruption and same-beat resume, graph plotting calls and intersection point arguments, canvas backing-store dimensions, student drawing pixels, in-lesson photo OCR populating the Ask box, mobile board ordering, and **zero page/console runtime errors** in the harness.

This is not a full live-browser test against the real local server. The server APIs and WebSocket state machine were tested separately (HTTP smoke test and pytest TestClient). Actual OpenRouter calls, real Edge TTS network audio, physical microphone capture and external CDN availability still require testing from the user's own browser/network with a configured OpenRouter key.
