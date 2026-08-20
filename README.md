# Resonance — Coherence Instrument (build 0.2.0)

Local FastAPI brain server for the coherence instrument.

## Run it (Windows)

**Double-click `start_resonance.bat`.**

That runs a self-check, tells you exactly what's wrong if anything is, and starts the server if everything is fine. Then open `http://127.0.0.1:8004` in your browser.

If `start_resonance.bat` opens and closes instantly, try opening a Command Prompt in the folder and running `start_resonance.bat` from there — Windows sometimes closes .bat files too fast to read errors on the very first launch.

## First-time setup

If the launcher tells you packages are missing:

```powershell
pip install fastapi uvicorn numpy pydantic
```

If `pip` isn't found:

```powershell
python -m pip install fastapi uvicorn numpy pydantic
```

Then re-run `start_resonance.bat`.

## Files you need

Every file below must be present in `C:\Users\kyuri\apps\Resonance\`:

```
Resonance\
├── start_resonance.bat          ← double-click this
├── start_resonance.py           ← what the .bat runs
├── resonance_server.py          ← the brain server
├── index.html                   ← default view
├── screening.html               ← playback screening
├── channel_check.wav            ← diagnostic audio file
│
├── knowledge\
│   ├── acoustic.json
│   ├── shapes.json
│   └── trajectories.json
│
├── solver\
│   ├── __init__.py              ← empty, but MUST exist
│   └── core.py                  ← Field Solver
│
├── renderer\
│   ├── __init__.py              ← empty, but MUST exist
│   └── core.py                  ← Audio synthesis
│
├── guard\
│   ├── __init__.py              ← empty, but MUST exist
│   └── core.py                  ← Safety layer
│
└── vector\
    ├── __init__.py              ← empty, but MUST exist
    └── core.py                  ← Congruence vector computation

└── surface\
    ├── __init__.py              ← empty, but MUST exist
    └── core.py                  ← Response surface (rolling averages)

└── hypothesis\
    ├── __init__.py              ← empty, but MUST exist
    └── core.py                  ← Hypothesis generator (candidate explanations)
```

**About the three `core.py` files.** They live in three different folders and are three different files. Python treats each folder as a "package" and `core.py` is the main module inside it. `solver/core.py`, `renderer/core.py`, and `guard/core.py` are completely different code.

**About the `__init__.py` files.** They are empty. They must still exist — Python won't recognize the folders as packages without them.

## Optional files (diagnostic, safe to delete)

```
run_solve.py          Prints all 12 trajectory solutions
test_render.py        Renders 60s of Fear Release, verifies output
test_long_render.py   Renders 3min, verifies phase stability
test_guard.py         Runs 42 guard-layer tests
README.md             This file
CHANGELOG.md          Version history
```

## What's built so far

- **Field Solver** — 12 trajectories, playback-aware, artifact-penalized
- **Knowledge Module** — data-driven, evidence-tiered, swappable
- **Renderer** — deterministic offline synthesis, float32 stereo WAV @ 48 kHz
- **Guard Layer** — invariants 8, 9, 10, 11, 12, 13 as hard code gates (42 tests passing)
- **Server** — FastAPI on port 8004
- **Screening page** — reference level, stereo verification, low-frequency sweep
- **Default view** — destination cards, breath ring, resonance field, mark button
- **Doorway reflection** — bipolar sliders, 40-second ceiling, auto-save

## Data layout (auto-created on first run)

```
data\
├── resonance.sqlite3      Sessions, marks, reflections, hypotheses, guard log
└── renders\               {uuid}.wav + {uuid}.json per render
```

## Not yet built

- Chunked renderer (full 15-min sessions may need more RAM)
- Congruence vector computation from reflection payloads
- Field Steward and authority levels 1–4
- Orycl integration
- Advanced view
- 30-minute and morning check tiers

