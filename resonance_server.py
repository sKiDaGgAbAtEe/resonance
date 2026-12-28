"""
Resonance brain server — port 8004.

Endpoints follow the pattern established by Clio (8001), Sage (8002), Hana (8003).
Registers with surface_registry, shares one MemoryNet via /turn with Orycl.
"""

from __future__ import annotations
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import hashlib
import json
import os
import sqlite3
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from solver.core import KnowledgeModule, FieldSolver, ROLES
from renderer.core import (
    RenderRecipe, Layer, Segment, render,
    SAMPLE_RATE, DEFAULT_MASTER_CEILING_DBFS,
)
from guard.core import (
    guard, RejectionCode, Decision,
    SessionSnapshot, VitalsSnapshot, UserCeilings, DurationLedger,
)
from vector.core import compute_vector, vector_row, CongruenceVector
from surface.core import (
    ResponseSurface, observation_from_session_and_vector,
)
from hypothesis.core import HypothesisGenerator, Status as HypStatus

# ─────────────────────────────────────────────────────────────────────────────
# Paths (Windows target — resolves via APPS_ROOT env or falls back to CWD)
# ─────────────────────────────────────────────────────────────────────────────

import os
APPS_ROOT = os.environ.get("RESONANCE_ROOT", str(Path(__file__).resolve().parent))
ROOT = Path(APPS_ROOT)
KNOWLEDGE_DIR = ROOT / "knowledge"
# On Railway, use /data volume for persistence. Locally, use ROOT/data.
DATA_DIR = Path(os.environ.get("RESONANCE_DATA",
    "/data" if Path("/data").exists() and os.environ.get("RAILWAY_ENVIRONMENT") else str(ROOT / "data")))
RENDERS_DIR = DATA_DIR / "renders"
DATA_DIR.mkdir(parents=True, exist_ok=True)
RENDERS_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "resonance.sqlite3"
KNOWLEDGE_VERSION = "0.1.0"
RENDERER_VERSION = "0.1.0"


# ─────────────────────────────────────────────────────────────────────────────
# Persistent store — structured, local, sub-second reads (Addendum §11.1)
# ─────────────────────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    trajectory TEXT NOT NULL,
    started_at REAL NOT NULL,
    duration_sec REAL NOT NULL,
    playback_profile_id TEXT,
    solver_state TEXT NOT NULL,
    render_record TEXT,
    completed INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS marks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    elapsed_sec REAL NOT NULL,
    segment TEXT,
    config_snapshot TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS reflections (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    tier INTEGER NOT NULL,
    captured_at REAL NOT NULL,
    payload TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS congruence_vectors (
    session_id TEXT PRIMARY KEY,
    R REAL, M REAL, E REAL, I REAL, K REAL, X REAL, P REAL,
    predicted TEXT,
    reported TEXT,
    FOREIGN KEY (session_id) REFERENCES sessions(id)
);

CREATE TABLE IF NOT EXISTS hypotheses (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    statement TEXT NOT NULL,
    confidence REAL NOT NULL,
    evidence_count INTEGER DEFAULT 0,
    effective_n REAL DEFAULT 0,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS playback_profiles (
    id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS user_ceilings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    max_master_gain_db REAL NOT NULL,
    max_session_duration_sec REAL NOT NULL,
    max_daily_duration_sec REAL NOT NULL,
    max_weekly_duration_sec REAL NOT NULL,
    adaptation_frozen INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS guard_log (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    at REAL NOT NULL,
    proposal TEXT NOT NULL,
    decision TEXT NOT NULL,
    code TEXT,
    invariant INTEGER,
    reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_traj ON sessions(trajectory, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_marks_session ON marks(session_id);
CREATE INDEX IF NOT EXISTS idx_reflections_session ON reflections(session_id);
"""


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# ─────────────────────────────────────────────────────────────────────────────
# App state
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="Resonance", version="0.1.0")

_km: Optional[KnowledgeModule] = None
_solver: Optional[FieldSolver] = None
_shapes: Optional[Dict] = None
_trajs: Optional[Dict] = None


def solver() -> FieldSolver:
    global _km, _solver, _shapes, _trajs
    if _solver is None:
        _km = KnowledgeModule(str(KNOWLEDGE_DIR / "acoustic.json"))
        _shapes = json.load(open(KNOWLEDGE_DIR / "shapes.json"))
        _trajs = json.load(open(KNOWLEDGE_DIR / "trajectories.json"))
        _solver = FieldSolver(_km, _shapes)
    return _solver


# ─────────────────────────────────────────────────────────────────────────────
# Health / registry
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {
        "surface": "resonance",
        "port": 8004,
        "version": "0.1.0",
        "renderer_version": RENDERER_VERSION,
        "knowledge_version": KNOWLEDGE_VERSION,
        "trajectories": len(_load_trajs()),
        "ok": True,
    }


@app.get("/registry")
def registry_entry():
    return {
        "surface": "resonance",
        "scene": "session",
        "weight_profile": "somatic",
        "endpoints": {
            "solve": "/solve/{trajectory}",
            "render": "/render",
            "session_create": "/sessions",
            "session_get": "/sessions/{id}",
            "mark": "/sessions/{id}/mark",
            "reflection": "/sessions/{id}/reflection",
            "profile_set": "/playback_profile",
            "trajectories": "/trajectories",
        },
    }


def _load_trajs() -> Dict:
    solver()
    return _trajs


# ─────────────────────────────────────────────────────────────────────────────
# Solve
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/trajectories")
def list_trajectories():
    trajs = _load_trajs()
    return {
        key: {
            "name": t["name"],
            "question": t.get("question", ""),
            "gravity": t["gravity"],
            "shape": t["shape"],
            "families": [t["roles"][r]["family"] for r in ROLES],
        }
        for key, t in trajs.items()
    }


@app.get("/solve/{trajectory}")
def solve_trajectory(trajectory: str, top: int = 3, playback_profile: str = ""):
    trajs = _load_trajs()
    if trajectory not in trajs:
        raise HTTPException(404, f"unknown trajectory: {trajectory}")
    traj = dict(trajs[trajectory])

    if playback_profile:
        conn = get_db()
        row = conn.execute(
            "SELECT profile FROM playback_profiles WHERE id = ?",
            (playback_profile,),
        ).fetchone()
        conn.close()
        if row:
            traj["_playback"] = json.loads(row["profile"])

    configs = solver().solve(traj, top=top)
    if not configs:
        raise HTTPException(422, "no valid configuration for this trajectory")

    return {
        "trajectory": trajectory,
        "results": [_serialize_config(c) for c in configs],
    }


def _serialize_config(c) -> Dict:
    return {
        "assignments": {
            r: {
                "family": c.assignments[r].family,
                "frequency": c.assignments[r].value,
                "deviation": c.assignments[r].deviation,
                "label": c.assignments[r].label,
            }
            for r in ROLES
        },
        "amplitudes": c.detail["amplitudes"],
        "relations": {
            f"{a[0].upper()}-{b[0].upper()}": {
                "diff": v["diff"],
                "band": v["band"],
                "ratio": v["ratio"],
                "eps": v["eps"],
                "target": list(v["target"]),
                "ratio_scored": v["ratio_scored"],
                "flags": v.get("flags", []),
            }
            for (a, b), v in c.detail["relations"].items()
        },
        "landing_band": c.detail["landing_band"],
        "landing_native": c.detail["landing_native"],
        "landing_requires_mechanism": c.detail.get("landing_requires_mechanism"),
        "field_type": c.detail["field_type"],
        "scores": c.scores,
        "X_beat": c.detail["X_beat"],
        "confidence": c.detail["confidence"],
        "rejections": [{"severity": s, "code": code} for s, code in c.rejections],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Render
# ─────────────────────────────────────────────────────────────────────────────

class RenderRequest(BaseModel):
    trajectory: str
    duration_sec: float = 900.0
    master_gain_db: float = DEFAULT_MASTER_CEILING_DBFS
    playback_profile_id: str = ""
    config_rank: int = 0                    # 0 = top pick


@app.post("/render")
def render_endpoint(req: RenderRequest):
    trajs = _load_trajs()
    if req.trajectory not in trajs:
        raise HTTPException(404, f"unknown trajectory: {req.trajectory}")
    traj = dict(trajs[req.trajectory])

    if req.playback_profile_id:
        conn = get_db()
        row = conn.execute(
            "SELECT profile FROM playback_profiles WHERE id = ?",
            (req.playback_profile_id,),
        ).fetchone()
        conn.close()
        if row:
            traj["_playback"] = json.loads(row["profile"])

    configs = solver().solve(traj, top=req.config_rank + 1)
    if len(configs) <= req.config_rank:
        raise HTTPException(422, "no configuration at that rank")
    cfg = configs[req.config_rank]

    solver_state = {
        "trajectory": req.trajectory,
        "values": {r: cfg.v(r) for r in ROLES},
        "amplitudes": cfg.detail["amplitudes"],
        "scores": cfg.scores,
        "landing": cfg.detail.get("landing_requires_mechanism"),
        "rank": req.config_rank,
    }
    solver_hash = "sha256:" + hashlib.sha256(
        json.dumps(solver_state, sort_keys=True).encode()
    ).hexdigest()

    layers = _build_layers(cfg)
    segments = [
        Segment(s["name"], s["p"], s["F"], s["C"], s["H"])
        for s in _shapes[traj["shape"]]["segments"]
    ]
    recipe = RenderRecipe(
        layers=layers, segments=segments,
        duration_sec=req.duration_sec, master_gain_db=req.master_gain_db,
        sample_rate=SAMPLE_RATE, solver_output_hash=solver_hash,
        knowledge_module_version=KNOWLEDGE_VERSION,
    )

    render_id = str(uuid.uuid4())
    wav_path = str(RENDERS_DIR / f"{render_id}.wav")
    rec_path = str(RENDERS_DIR / f"{render_id}.json")

    record = render(recipe, wav_path, rec_path, req.playback_profile_id)

    return {
        "render_id": render_id,
        "record": {
            "peak_dbfs": record.peak_dbfs,
            "true_peak_dbtp": record.true_peak_estimate_dbtp,
            "master_gain_applied_db": record.master_gain_applied_db,
            "duration_sec": record.duration_sec,
            "clipping": record.clipping_detected,
        },
        "config": _serialize_config(cfg),
        "solver_hash": solver_hash,
        "wav_url": f"/audio/{render_id}.wav",
    }


def _build_layers(cfg) -> List[Layer]:
    amps = cfg.detail["amplitudes"]
    landing_rate = cfg.detail.get("landing_requires_mechanism")
    layers = []
    for r in ROLES:
        a = cfg.assignments[r]
        mech = "acoustic"
        mod_rate = 0.0
        if r == "horizon" and landing_rate:
            mech = "isochronic"
            mod_rate = landing_rate
        layers.append(Layer(role=r, frequency=a.value, amplitude=amps[r],
                            mechanism=mech, mod_rate=mod_rate))
    return layers


@app.get("/audio/{filename}")
def serve_audio(filename: str):
    path = RENDERS_DIR / filename
    if not path.exists() or not path.name.endswith(".wav"):
        raise HTTPException(404)
    return FileResponse(str(path), media_type="audio/wav")


# ─────────────────────────────────────────────────────────────────────────────
# Sessions
# ─────────────────────────────────────────────────────────────────────────────

class SessionCreate(BaseModel):
    trajectory: str
    render_id: str
    duration_sec: float
    playback_profile_id: str = ""


@app.post("/sessions")
def create_session(req: SessionCreate):
    rec_path = RENDERS_DIR / f"{req.render_id}.json"
    if not rec_path.exists():
        raise HTTPException(404, "render not found")
    with open(rec_path) as f:
        render_meta = json.load(f)

    sid = str(uuid.uuid4())
    conn = get_db()
    conn.execute(
        "INSERT INTO sessions (id, trajectory, started_at, duration_sec, "
        "playback_profile_id, solver_state, render_record) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sid, req.trajectory, time.time(), req.duration_sec,
         req.playback_profile_id,
         json.dumps(render_meta["recipe"]),
         json.dumps(render_meta["record"])),
    )
    conn.commit()
    conn.close()
    return {"session_id": sid}


@app.get("/sessions/{sid}")
def get_session(sid: str):
    conn = get_db()
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404)
    marks = [dict(r) for r in conn.execute(
        "SELECT * FROM marks WHERE session_id = ? ORDER BY elapsed_sec", (sid,)
    )]
    reflections = [dict(r) for r in conn.execute(
        "SELECT * FROM reflections WHERE session_id = ? ORDER BY captured_at",
        (sid,)
    )]
    vec = conn.execute(
        "SELECT * FROM congruence_vectors WHERE session_id = ?", (sid,)
    ).fetchone()
    conn.close()
    return {
        "session": dict(row),
        "marks": marks,
        "reflections": reflections,
        "congruence_vector": dict(vec) if vec else None,
    }


@app.post("/sessions/{sid}/complete")
def mark_session_complete(sid: str):
    """Called by the UI when the audio finishes its full declared duration.
    Sessions that were ended early stay at completed=0."""
    conn = get_db()
    result = conn.execute(
        "UPDATE sessions SET completed = 1 WHERE id = ?", (sid,)
    )
    conn.commit()
    conn.close()
    if result.rowcount == 0:
        raise HTTPException(404, "session not found")
    return {"completed": True}


class MarkCreate(BaseModel):
    elapsed_sec: float
    segment: str = ""
    config_snapshot: Dict[str, Any]


@app.post("/sessions/{sid}/mark")
def create_mark(sid: str, req: MarkCreate):
    mid = str(uuid.uuid4())
    conn = get_db()
    conn.execute(
        "INSERT INTO marks (id, session_id, elapsed_sec, segment, "
        "config_snapshot) VALUES (?, ?, ?, ?, ?)",
        (mid, sid, req.elapsed_sec, req.segment,
         json.dumps(req.config_snapshot)),
    )
    conn.commit()
    conn.close()
    return {"mark_id": mid}


class ReflectionCreate(BaseModel):
    tier: int
    payload: Dict[str, Any]


@app.post("/sessions/{sid}/reflection")
def create_reflection(sid: str, req: ReflectionCreate):
    rid = str(uuid.uuid4())
    conn = get_db()
    conn.execute(
        "INSERT INTO reflections (id, session_id, tier, captured_at, "
        "payload) VALUES (?, ?, ?, ?, ?)",
        (rid, sid, req.tier, time.time(), json.dumps(req.payload)),
    )
    conn.commit()

    # ── compute the congruence vector from all reflections so far ──
    # Every new reflection triggers a full recompute — including a
    # persistence axis that only appears once tier >= 2 data exists.
    session_row = conn.execute(
        "SELECT * FROM sessions WHERE id = ?", (sid,)
    ).fetchone()
    if session_row:
        reflections = [
            {
                "tier": r["tier"],
                "captured_at": r["captured_at"],
                "payload": json.loads(r["payload"]),
            }
            for r in conn.execute(
                "SELECT tier, captured_at, payload FROM reflections "
                "WHERE session_id = ? ORDER BY captured_at",
                (sid,),
            ).fetchall()
        ]
        trajs = _load_trajs()
        traj_cfg = trajs.get(session_row["trajectory"], {})

        try:
            v = compute_vector(dict(session_row), reflections, traj_cfg)
            row = vector_row(v, sid)

            # only write if a phenomenological axis has real content; X/P
            # are derived and can be non-None even for empty reflections
            phenom_axes = ("R", "M", "E", "I", "K")
            if any(row[k] is not None for k in phenom_axes):
                conn.execute(
                    "INSERT OR REPLACE INTO congruence_vectors "
                    "(session_id, R, M, E, I, K, X, P, predicted, reported) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (row["session_id"], row["R"], row["M"], row["E"],
                     row["I"], row["K"], row["X"], row["P"],
                     row["predicted"], row["reported"]),
                )
                conn.commit()

                # feed the response surface with this observation
                try:
                    surface = ResponseSurface(conn)
                    obs = observation_from_session_and_vector(
                        dict(session_row), row,
                    )
                    surface.ingest(obs)
                except Exception as e:
                    print(f"surface ingest failed for session {sid}: {e}")

                # feed the hypothesis generator
                try:
                    hg = HypothesisGenerator(conn)
                    # use hour-of-day bucket as condition slice for now
                    hour = int(time.localtime(session_row["started_at"]).tm_hour)
                    if hour < 6:
                        slice_ = "late_night"
                    elif hour < 12:
                        slice_ = "morning"
                    elif hour < 18:
                        slice_ = "afternoon"
                    else:
                        slice_ = "evening"

                    # pull note from the most recent reflection
                    latest_note = ""
                    for r in reversed(reflections):
                        note = r.get("payload", {}).get("note", "")
                        if note:
                            latest_note = note
                            break

                    hg.ingest(
                        session_id=sid,
                        trajectory=session_row["trajectory"],
                        vector={k: row[k] for k in "RMEIKXP"},
                        reflection_note=latest_note,
                        condition_slice=slice_,
                        trajectory_config=traj_cfg,
                    )
                except Exception as e:
                    print(f"hypothesis ingest failed for session {sid}: {e}")
        except Exception as e:
            # never let vector computation block reflection storage
            print(f"vector compute failed for session {sid}: {e}")

    conn.close()
    return {"reflection_id": rid}


# ─────────────────────────────────────────────────────────────────────────────
# Playback profile
# ─────────────────────────────────────────────────────────────────────────────

class PlaybackProfileIn(BaseModel):
    id: Optional[str] = None
    profile: Dict[str, Any]


@app.post("/playback_profile")
def set_playback_profile(req: PlaybackProfileIn):
    pid = req.id or str(uuid.uuid4())
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO playback_profiles (id, profile, created_at) "
        "VALUES (?, ?, ?)",
        (pid, json.dumps(req.profile), time.time()),
    )
    conn.commit()
    conn.close()
    return {"profile_id": pid}


@app.get("/playback_profile/{pid}")
def get_playback_profile(pid: str):
    conn = get_db()
    row = conn.execute(
        "SELECT profile FROM playback_profiles WHERE id = ?", (pid,)
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(404)
    return json.loads(row["profile"])


@app.get("/sessions/{sid}/vector")
def get_vector(sid: str):
    """Return the computed congruence vector for a session, if any."""
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM congruence_vectors WHERE session_id = ?", (sid,)
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(404, "no vector computed yet")
    return dict(row)


@app.get("/history")
def history(limit: int = 20):
    """Recent sessions with their vectors, for the history view."""
    conn = get_db()
    rows = conn.execute(
        "SELECT s.id, s.trajectory, s.started_at, s.duration_sec, s.completed, "
        "       v.R, v.M, v.E, v.I, v.K, v.X, v.P "
        "FROM sessions s "
        "LEFT JOIN congruence_vectors v ON s.id = v.session_id "
        "ORDER BY s.started_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/vectors/cleanup")
def cleanup_vectors():
    """Remove vector rows and surface entries that came from empty reflections.
    A vector where every phenomenological axis is None represents no
    real measurement and should not affect the response surface."""
    conn = get_db()
    ghosts = conn.execute(
        "SELECT session_id FROM congruence_vectors "
        "WHERE R IS NULL AND M IS NULL AND E IS NULL "
        "AND I IS NULL AND K IS NULL"
    ).fetchall()

    ghost_ids = [g["session_id"] for g in ghosts]
    for gid in ghost_ids:
        conn.execute("DELETE FROM congruence_vectors WHERE session_id = ?", (gid,))
        # also remove from surface observations so surface stays honest
        conn.execute("DELETE FROM surface_observations WHERE session_id = ?", (gid,))

    conn.commit()
    conn.close()
    return {
        "ghost_vectors_removed": len(ghost_ids),
        "note": ("surface EWMAs may include contributions from removed ghosts; "
                 "run /surface/rebuild to recompute from scratch if needed"),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Station → trajectory table (knowledge/station_map.json): one copy, read by
# the /orycl reference block and by Practice via GET /station_map.
# ─────────────────────────────────────────────────────────────────────────────

_NUMBER_WORDS = {12: "TWELVE", 13: "THIRTEEN", 14: "FOURTEEN", 15: "FIFTEEN", 16: "SIXTEEN"}


def _station_map() -> Dict:
    with open(KNOWLEDGE_DIR / "station_map.json", encoding="utf-8") as f:
        return json.load(f)


def _station_table_text() -> str:
    """The trajectory section of the Orycl reference block, built from the JSON."""
    m = _station_map()
    unique = {t["name"] for s in m["stations"] for t in s["trajectories"]}
    n = _NUMBER_WORDS.get(len(unique), str(len(unique)))
    out = [f"THE {n} TRAJECTORIES (only these exist):"]
    for i, s in enumerate(m["stations"]):
        if i:
            out.append("")
        out.append(f"  Station {s['station']} ({s['label']}):")
        for t in s["trajectories"]:
            out.append(f"    {t['name'].ljust(21)} — {t['for']}")
    out += ["", "AMBIGUOUS — ask before prescribing:"]
    out += [f"  {a['case']}: {a['ask']}" for a in m["ambiguous"]]
    out += [""] + m["rules"]
    return "\n".join(out)


@app.get("/station_map")
def station_map():
    """The station → trajectory table, for Practice and any other caller."""
    return _station_map()


@app.get("/surface/rebuild")
def rebuild_surface():
    """Wipe the surface and rebuild from all real vectors. Use after /vectors/cleanup."""
    conn = get_db()
    surface = ResponseSurface(conn)          # creates the surface tables if they don't exist yet
    conn.execute("DELETE FROM surface")
    conn.execute("DELETE FROM surface_observations")
    conn.commit()
    rows = conn.execute(
        "SELECT s.id, s.trajectory, s.started_at, s.duration_sec, "
        "       v.R, v.M, v.E, v.I, v.K, v.X, v.P "
        "FROM sessions s "
        "INNER JOIN congruence_vectors v ON s.id = v.session_id "
        "ORDER BY s.started_at"
    ).fetchall()
    count = 0
    for row in rows:
        session_row = {
            "id": row["id"], "trajectory": row["trajectory"],
            "started_at": row["started_at"], "duration_sec": row["duration_sec"],
        }
        vec_row = {k: row[k] for k in "RMEIKXP"}
        obs = observation_from_session_and_vector(session_row, vec_row)
        result = surface.ingest(obs)
        if result["ingested"]:
            count += 1
    conn.close()
    return {"rebuilt_from": count}


@app.get("/vectors/backfill")
def backfill_vectors():
    """Compute vectors for any session that has a reflection but no vector.
    Idempotent — safe to run any time. Existing vectors are preserved."""
    conn = get_db()

    # find sessions with at least one reflection but no vector row
    rows = conn.execute(
        "SELECT DISTINCT s.* "
        "FROM sessions s "
        "INNER JOIN reflections r ON s.id = r.session_id "
        "LEFT JOIN congruence_vectors v ON s.id = v.session_id "
        "WHERE v.session_id IS NULL "
        "ORDER BY s.started_at"
    ).fetchall()

    trajs = _load_trajs()
    computed = 0
    skipped = 0

    for session_row in rows:
        sid = session_row["id"]
        reflections = [
            {
                "tier": r["tier"],
                "captured_at": r["captured_at"],
                "payload": json.loads(r["payload"]),
            }
            for r in conn.execute(
                "SELECT tier, captured_at, payload FROM reflections "
                "WHERE session_id = ? ORDER BY captured_at",
                (sid,),
            ).fetchall()
        ]
        traj_cfg = trajs.get(session_row["trajectory"], {})

        try:
            v = compute_vector(dict(session_row), reflections, traj_cfg)
            row = vector_row(v, sid)

            # only write if at least one PHENOMENOLOGICAL axis has a value.
            # X and P are computed from other axes — an X of 0.0 with everything
            # else None means nothing was measured, not that channels agreed.
            phenom_axes = ("R", "M", "E", "I", "K")
            if any(row[k] is not None for k in phenom_axes):
                conn.execute(
                    "INSERT OR REPLACE INTO congruence_vectors "
                    "(session_id, R, M, E, I, K, X, P, predicted, reported) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (row["session_id"], row["R"], row["M"], row["E"],
                     row["I"], row["K"], row["X"], row["P"],
                     row["predicted"], row["reported"]),
                )
                computed += 1

                # also feed the response surface
                try:
                    surface = ResponseSurface(conn)
                    obs = observation_from_session_and_vector(
                        dict(session_row), row,
                    )
                    surface.ingest(obs)
                except Exception as e:
                    print(f"surface ingest during backfill failed for {sid}: {e}")
            else:
                skipped += 1
        except Exception as e:
            print(f"vector backfill failed for {sid}: {e}")
            skipped += 1

    conn.commit()
    conn.close()
    return {
        "sessions_with_reflections_but_no_vector": len(rows),
        "vectors_computed": computed,
        "skipped_empty_reflections": skipped,
    }


@app.get("/surface")
def get_surface(trajectory: str = ""):
    """Response surface — rolling averages per trajectory, per timescale."""
    conn = get_db()
    surface = ResponseSurface(conn)
    result = surface.summary_json(trajectory or None)
    conn.close()
    return result


@app.get("/surface/backfill")
def backfill_surface():
    """Reingest all past sessions with vectors. Idempotent — the surface
    dedupes on session_id. Useful after upgrading, or to rebuild the
    surface from scratch."""
    conn = get_db()
    surface = ResponseSurface(conn)
    rows = conn.execute(
        "SELECT s.id, s.trajectory, s.started_at, s.duration_sec, "
        "       v.R, v.M, v.E, v.I, v.K, v.X, v.P "
        "FROM sessions s "
        "INNER JOIN congruence_vectors v ON s.id = v.session_id "
        "ORDER BY s.started_at"
    ).fetchall()
    count = 0
    for row in rows:
        session_row = {
            "id": row["id"], "trajectory": row["trajectory"],
            "started_at": row["started_at"], "duration_sec": row["duration_sec"],
        }
        vec_row = {k: row[k] for k in "RMEIKXP"}
        obs = observation_from_session_and_vector(session_row, vec_row)
        result = surface.ingest(obs)
        if result["ingested"]:
            count += 1
    conn.close()
    return {"backfilled": count, "total_scanned": len(rows)}


@app.get("/hypotheses")
def list_hypotheses(status: str = "", trajectory: str = "",
                     limit: int = 50):
    """List candidate hypotheses about this user. Status filter accepts
    active | graduated | identity | contradicted."""
    conn = get_db()
    hg = HypothesisGenerator(conn)
    status_enum = HypStatus(status) if status else None
    hyps = hg.list(status=status_enum, trajectory=trajectory or None)
    conn.close()
    return [h.to_dict() for h in hyps[:limit]]


@app.get("/hypotheses/summary")
def hypotheses_summary():
    """Counts by status."""
    conn = get_db()
    hg = HypothesisGenerator(conn)
    s = hg.summary()
    conn.close()
    return s


@app.get("/hypotheses/backfill")
def backfill_hypotheses():
    """Feed the hypothesis generator with all past vectors + reflection notes.
    Idempotent — the generator dedupes on (session_id, target, direction)."""
    conn = get_db()
    hg = HypothesisGenerator(conn)
    trajs = _load_trajs()

    rows = conn.execute(
        "SELECT s.id, s.trajectory, s.started_at, "
        "       v.R, v.M, v.E, v.I, v.K, v.X, v.P "
        "FROM sessions s "
        "INNER JOIN congruence_vectors v ON s.id = v.session_id "
        "ORDER BY s.started_at"
    ).fetchall()

    total_spawned, total_reinforced = 0, 0
    for row in rows:
        # get the most recent note for this session
        note_row = conn.execute(
            "SELECT payload FROM reflections WHERE session_id = ? "
            "ORDER BY captured_at DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        note = ""
        if note_row:
            note = json.loads(note_row["payload"]).get("note", "")

        hour = int(time.localtime(row["started_at"]).tm_hour)
        slice_ = ("late_night" if hour < 6 else "morning" if hour < 12
                  else "afternoon" if hour < 18 else "evening")

        result = hg.ingest(
            session_id=row["id"],
            trajectory=row["trajectory"],
            vector={k: row[k] for k in "RMEIKXP"},
            reflection_note=note,
            condition_slice=slice_,
            trajectory_config=trajs.get(row["trajectory"], {}),
        )
        total_spawned += result["spawned"]
        total_reinforced += result["reinforced"]

    conn.close()
    return {
        "sessions_scanned": len(rows),
        "hypotheses_spawned": total_spawned,
        "hypotheses_reinforced": total_reinforced,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Adaptation — every parameter change proposal runs through the guard
# ─────────────────────────────────────────────────────────────────────────────

def _load_ceilings(conn: sqlite3.Connection) -> Tuple[UserCeilings, bool]:
    """Load the user's ceilings and freeze state. Returns defaults if unset."""
    row = conn.execute(
        "SELECT * FROM user_ceilings WHERE id = 1"
    ).fetchone()
    if not row:
        return UserCeilings(), False
    return UserCeilings(
        max_master_gain_db=row["max_master_gain_db"],
        max_session_duration_sec=row["max_session_duration_sec"],
        max_daily_duration_sec=row["max_daily_duration_sec"],
        max_weekly_duration_sec=row["max_weekly_duration_sec"],
    ), bool(row["adaptation_frozen"])


def _load_ledger(conn: sqlite3.Connection) -> DurationLedger:
    """Sum audible time already accumulated today and this week."""
    now = time.time()
    day_ago = now - 86400.0
    week_ago = now - 604800.0
    today = conn.execute(
        "SELECT COALESCE(SUM(duration_sec), 0) as s "
        "FROM sessions WHERE started_at >= ? AND completed = 1",
        (day_ago,),
    ).fetchone()["s"]
    week = conn.execute(
        "SELECT COALESCE(SUM(duration_sec), 0) as s "
        "FROM sessions WHERE started_at >= ? AND completed = 1",
        (week_ago,),
    ).fetchone()["s"]
    return DurationLedger(today_sec=today, this_week_sec=week)


class UserCeilingsIn(BaseModel):
    max_master_gain_db: float
    max_session_duration_sec: float
    max_daily_duration_sec: float
    max_weekly_duration_sec: float


@app.post("/ceilings")
def set_ceilings(req: UserCeilingsIn):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO user_ceilings "
        "(id, max_master_gain_db, max_session_duration_sec, "
        " max_daily_duration_sec, max_weekly_duration_sec) "
        "VALUES (1, ?, ?, ?, ?)",
        (req.max_master_gain_db, req.max_session_duration_sec,
         req.max_daily_duration_sec, req.max_weekly_duration_sec),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/ceilings")
def get_ceilings():
    conn = get_db()
    c, frozen = _load_ceilings(conn)
    conn.close()
    return {
        "max_master_gain_db": c.max_master_gain_db,
        "max_session_duration_sec": c.max_session_duration_sec,
        "max_daily_duration_sec": c.max_daily_duration_sec,
        "max_weekly_duration_sec": c.max_weekly_duration_sec,
        "adaptation_frozen": frozen,
    }


class FreezeIn(BaseModel):
    frozen: bool


@app.post("/freeze")
def set_freeze(req: FreezeIn):
    """Invariant 10 — user may freeze adaptation from the default view."""
    conn = get_db()
    # ensure row exists
    conn.execute(
        "INSERT OR IGNORE INTO user_ceilings "
        "(id, max_master_gain_db, max_session_duration_sec, "
        " max_daily_duration_sec, max_weekly_duration_sec) "
        "VALUES (1, -6.0, 1800, 3600, 10800)"
    )
    conn.execute(
        "UPDATE user_ceilings SET adaptation_frozen = ? WHERE id = 1",
        (1 if req.frozen else 0,),
    )
    conn.commit()
    conn.close()
    return {"frozen": req.frozen}


class AdaptationProposal(BaseModel):
    session_id: str
    proposal: Dict[str, Any]
    session_snapshot: Dict[str, Any]
    vitals_snapshot: Dict[str, Any] = {}
    origin: str = "steward"                  # steward | orycl | correction


@app.post("/adapt")
def propose_adaptation(req: AdaptationProposal):
    """Every proposed parameter change goes through this. The guard runs
    on every call. Rejections are logged whether or not the caller retries.

    User corrections (origin='correction') bypass the freeze check per
    invariant 5 — a correction from the user IS the user, and invariant 10
    exists to stop the system, not to stop the user."""
    conn = get_db()
    ceilings, frozen = _load_ceilings(conn)
    ledger = _load_ledger(conn)

    # user corrections skip the freeze gate (invariant 5 > invariant 10 here)
    effective_freeze = frozen and req.origin != "correction"

    session = SessionSnapshot(**req.session_snapshot)
    vitals = VitalsSnapshot(**req.vitals_snapshot)

    decision: Decision = guard(
        proposed=req.proposal,
        session=session,
        vitals=vitals,
        ceilings=ceilings,
        ledger=ledger,
        frozen=effective_freeze,
    )

    log_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO guard_log "
        "(id, session_id, at, proposal, decision, code, invariant, reason) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (log_id, req.session_id, time.time(),
         json.dumps(req.proposal),
         "allow" if decision.allow else "reject",
         decision.code.value if decision.code else None,
         decision.invariant,
         decision.reason),
    )
    conn.commit()
    conn.close()

    return {
        "allowed": decision.allow,
        "code": decision.code.value if decision.code else None,
        "invariant": decision.invariant,
        "reason": decision.reason,
        "log_id": log_id,
    }


@app.get("/guard_log")
def read_guard_log(session_id: str = "", limit: int = 50):
    """Every guard decision is retrievable. Rejections are the primary
    training signal for the Steward and the primary transparency channel
    for the user."""
    conn = get_db()
    if session_id:
        rows = conn.execute(
            "SELECT * FROM guard_log WHERE session_id = ? "
            "ORDER BY at DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM guard_log ORDER BY at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ─────────────────────────────────────────────────────────────────────────────
# Static screening page
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/")
def default_view():
    path = ROOT / "index.html"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(str(path), media_type="text/html")


@app.get("/screening")
def screening_page():
    path = ROOT / "screening.html"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(str(path), media_type="text/html")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8004))
    uvicorn.run(app, host="0.0.0.0", port=port)
