# Changelog

## Unreleased — station map, surface rebuild, launcher fix

- `knowledge/station_map.json` — the station → trajectory table, one copy. `GET /station_map` serves it (Practice reads it). In the local copy, the `/orycl` reference block is built from it; the text Orycl receives is unchanged, byte for byte.
- `GET /surface/rebuild` — `/vectors/cleanup` pointed here but the route didn't exist. Creates the surface tables first, so it also works on a fresh database.
- `start_resonance.py` — the install message now shows whenever any required package is missing (it only showed for httpx).

## 0.5.0 — Hypothesis generator

Adds the graduation mechanism specified in Addendum A §3.

**New:**
- `hypothesis/core.py` — competing explanations from correction language and vector patterns
- `test_hypothesis.py` — 27 tests, all passing
- Server endpoints:
  - `GET /hypotheses` — list candidates, filter by status/trajectory
  - `GET /hypotheses/summary` — counts by status
  - `GET /hypotheses/backfill` — feed generator from past vectors + notes
- Every reflection now feeds hypotheses in addition to vector + surface

**How it works:**

Correction phrases like *"the upper layer felt detached"* spawn a **set** of competing hypotheses at low confidence — not a single edit. Vector patterns like sedation-drift signatures spawn their own candidates. Repeated evidence across different conditions raises confidence and can graduate a hypothesis to Adaptive memory (0.6 conf, 3 sessions, 2 conditions) or Identity memory (0.8 conf, 8 sessions, 3 conditions, n_effective ≥ 5).

**Confidence updates by minimum, not product** (v2 §8.4). Contradictions count double against supporting evidence.

**Correction hypotheses start higher (0.25) than vector-only (0.15).** Your own words are stronger evidence than pattern detection alone.

**The generator does not act.** It records candidate explanations. When the Field Steward exists it will consult graduated hypotheses. When Identity memory writes to the Grove, that's a separate step. Right now everything just accumulates.

**Correction patterns handled:**
- "the upper layer felt detached" — 4 candidates about horizon/foundation
- "sharp, not clarifying" — 3 candidates about ratio/octave/leakage
- "the opening was too short" — 3 candidates about arrival/catalyst
- "the beat became intrusive" — 3 candidates about depth/mechanism/duration
- "calmer but less present" — sedation drift precursor + 2 alternatives
- "the silence was the strongest part" — silence proportion + 2 style hypotheses
- "back feels straighter" — postural response + foundation family

**Vector patterns handled:**
- sedation drift signature (R high, I low)
- grounded trajectory failing to embody (low E on grounded gravity)
- open trajectory failing to mobilize (low M on open gravity)
- effective configuration signature (high K, high I)
- high mismatch flag (X > 0.4)

## 0.4.0 — Response surface

[previous entry]

Adds the numeric personal model layer (Addendum A §1.1, v2 §4.5).

**New:**
- `surface/core.py` — rolling averages per trajectory across three timescales
- `test_surface.py` — 25 tests, all passing
- Server endpoints:
  - `GET /surface` — full response surface, all trajectories, all axes, all timescales
  - `GET /surface?trajectory=fear_release` — single-trajectory view
  - `GET /surface/backfill` — reingest past sessions (idempotent)
- Every reflection now automatically feeds the surface

**Design properties:**
- **Three timescales:** session (λ=0.60, fast), adaptive (λ=0.15, weeks), identity (λ=0.02, months).
- **Effective sample size:** near-identical sessions count less than diverse ones. Nine anxious weekday evenings contribute like four. Confidence tracks n_effective, not n_raw.
- **Idempotent ingest:** dedupes by session_id; safe to re-run backfill.
- **Fail-soft:** surface ingest failure never blocks reflection storage or vector computation.
- **Trajectory-isolated:** Deep Repair patterns don't contaminate Fear Release patterns.
- **Variance and std tracked** per axis per timescale — the standard deviation of your Regulation on Deep Repair sessions is a number the system knows.

**Similarity dimensions considered for effective-n:**
- hour of day (within 3 hours = similar)
- weekday vs weekend
- session duration (within 20% = similar)
- policy (exact match)

Future extensions: pre-session state, sleep debt, per-condition-slice profiles.

**The surface does not act.** It is the ledger the Steward will consult when it exists. Level 1 advisories will reference this. The guard already benefits — because the vitals it gets are informed by real, aggregated patterns rather than one-shot readings.

## 0.3.0 — Congruence vector

[previous entry...]

Adds the measurement layer specified in v2 §7.

**New:**
- `vector/core.py` — turns reflection payloads into the [R, M, E, I, K, X, P] vector
- `test_vector.py` — 28 tests, all passing
- Server endpoints:
  - `GET /sessions/{id}/vector` — read the computed vector for a session
  - `GET /history?limit=N` — recent sessions with their vectors
- Every reflection triggers automatic vector recomputation
- Persistence axis (P) populates once a tier-2+ reflection arrives

**Axis sourcing (sensor-free, v0.3):**

| Axis | Sourced from |
|---|---|
| R Regulation | doorway.body (contracted↔expanded) |
| M Mobility | doorway.attention + doorway.emotion |
| E Embodiment | doorway.body (will source from cardiac when sensors added) |
| I Integration | doorway.agency + doorway.field |
| K Trajectory | axes weighted by gravity qualifier (grounded/open/mobile) |
| X Mismatch | computed from R/E/I/M patterns; catches drift and scatter |
| P Persistence | tier-2 vs tier-1 per-axis retention |

**Design properties:**
- Every axis returns (value, confidence). Missing data returns (None, 0.0).
- Fail-soft: vector computation never blocks reflection storage.
- Recomputes on every new reflection, so P appears automatically when delayed data arrives.
- X specifically flags the sedation-drift signature (invariant 11 precursor) and the mobility-with-fragmentation signature.
- K is trajectory-aware: the same reflection produces different K depending on declared gravity.

## 0.2.0 — Guard layer

[previous entry...]

Adds the safety layer specified in v2 §4.3, addenda A §4.4, B §4.3.

**New:**
- `guard/core.py` — pure-function guard enforcing invariants 8, 9, 10, 11, 12, 13
- `test_guard.py` — 42 tests, all passing
- Server endpoints:
  - `POST /ceilings` / `GET /ceilings` — user-set output/duration limits
  - `POST /freeze` — invariant 10 user-freeze switch
  - `POST /adapt` — every parameter proposal runs through the guard
  - `GET  /guard_log` — every guard decision retrievable
- Database tables: `user_ceilings`, `guard_log`

**Rejection codes:**

| Code | Invariant | Meaning |
|---|---|---|
| `ADAPTATION_FROZEN` | 10 | User has stopped adaptation |
| `NO_FOUNDATION_RETURN` | 8 | Would push Foundation below safety floor (0.30) |
| `INTENSITY_INCREASE_DURING_DESTAB` | 9 | Cannot raise gain/catalyst/horizon during visible destabilization |
| `SEDATION_DRIFT` | 11 | Cannot deepen a session showing collapse-as-calm signature |
| `OUTPUT_CEILING_EXCEEDED` | 12 | Would exceed user's master gain ceiling |
| `DURATION_CEILING_EXCEEDED` | 13 | Would exceed session/daily/weekly limits |
| `MALFORMED_PROPOSAL` | — | Fail-closed on invalid input |

**Design properties:**
- Pure functions. No I/O, no LLM calls, no stochasticity.
- Fail-closed on any exception.
- Deterministic: same inputs always produce the same decision.
- User corrections (`origin: "correction"`) bypass freeze — invariant 5 outranks 10 for the user themselves.

**Design notes:**
- Sedation drift check runs *before* destabilization check because they share
  overlapping signatures but require opposite responses. Drift blocks
  deepening; destab blocks increase. Order matters.
- Foundation floor is an absolute system safety floor (0.30). Per-trajectory
  `foundation_floor` in the solver may be higher.
- Duration ledger sums audible time from completed sessions only, over
  rolling 24h and 7d windows.

## 0.1.0 — Initial build

Field Solver, Knowledge Module, Renderer, FastAPI server, screening page.
