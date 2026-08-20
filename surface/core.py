"""
Response Surface — the personal model's numeric layer.

Per Addendum A §1.1 and v2 §4.5, the response surface holds numeric
patterns about *this user*, updated with per-timescale λ weighting.
Language work goes elsewhere (Orycl); this is the store the Steward
consults during live playback, and the store that feeds Level 1 advisories.

Three timescales (v2 §4.5):
    Session   λ=0.60   this session's live state
    Adaptive  λ=0.15   recent-session patterns (weeks)
    Identity  λ=0.02   stable truths (months)

Nothing here decides anything. This is the ledger. The Steward reads it
and proposes; the guard decides whether proposals are allowed.

Effective sample size (Addendum A §1.1) discounts near-identical repeats:
nine sessions run on anxious weekday evenings contribute roughly the
evidence of four. This prevents the model from learning `n_effective`
from `n_raw` alone.
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple
import math
import time


# ─────────────────────────────────────────────────────────────────────────
# Timescale constants
# ─────────────────────────────────────────────────────────────────────────

LAMBDA = {
    "session":  0.60,
    "adaptive": 0.15,
    "identity": 0.02,
}

# how strongly to discount repeats when computing effective n
SIMILARITY_KAPPA = 3.0

# minimum sessions before a rolling average is considered meaningful
MIN_SESSIONS_FOR_ADVISORY = 3


# ─────────────────────────────────────────────────────────────────────────
# Types
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class ConditionVector:
    """A summary of the conditions under which a session ran. Used for
    effective-n calculation — two sessions with similar condition vectors
    count less than two sessions with different conditions."""
    hour_of_day: Optional[int] = None       # 0-23
    day_of_week: Optional[int] = None       # 0-6, Monday=0
    duration_sec: Optional[float] = None
    policy: Optional[str] = None
    # future: pre-session state, sleep debt, etc.

    def similarity(self, other: "ConditionVector") -> float:
        """0.0 (nothing in common) to 1.0 (identical)."""
        score, weight = 0.0, 0.0

        if self.hour_of_day is not None and other.hour_of_day is not None:
            # hour: within 3 hours = similar, 12 hours apart = opposite
            diff = min(abs(self.hour_of_day - other.hour_of_day),
                       24 - abs(self.hour_of_day - other.hour_of_day))
            score += max(0, 1 - diff / 6) * 0.3
            weight += 0.3

        if self.day_of_week is not None and other.day_of_week is not None:
            # weekday vs weekend is the biggest cut here
            same_side = (self.day_of_week < 5) == (other.day_of_week < 5)
            score += (0.7 if same_side else 0.3) * 0.2
            weight += 0.2

        if self.duration_sec is not None and other.duration_sec is not None:
            # duration: within 20% = similar
            ratio = min(self.duration_sec, other.duration_sec) / \
                    max(self.duration_sec, other.duration_sec, 1)
            score += ratio * 0.2
            weight += 0.2

        if self.policy is not None and other.policy is not None:
            score += (1.0 if self.policy == other.policy else 0.0) * 0.3
            weight += 0.3

        if weight == 0:
            return 0.5   # unknown similarity — neither penalize nor reward
        return score / weight


@dataclass
class SessionObservation:
    """One session's contribution to the surface."""
    session_id: str
    trajectory: str
    at: float                          # unix time
    condition: ConditionVector
    R: Optional[float] = None
    M: Optional[float] = None
    E: Optional[float] = None
    I: Optional[float] = None
    K: Optional[float] = None
    X: Optional[float] = None
    P: Optional[float] = None

    def axis(self, key: str) -> Optional[float]:
        return getattr(self, key, None)


@dataclass
class AxisSummary:
    """One axis, at one timescale, for one trajectory."""
    axis: str
    timescale: str
    trajectory: str
    ewma: Optional[float] = None           # exponentially weighted mean
    ewma_sq: Optional[float] = None        # for variance
    n_raw: int = 0
    n_effective: float = 0.0
    updated_at: float = 0.0

    @property
    def variance(self) -> Optional[float]:
        if self.ewma is None or self.ewma_sq is None or self.n_raw < 2:
            return None
        v = self.ewma_sq - self.ewma ** 2
        return max(0.0, v)

    @property
    def std(self) -> Optional[float]:
        var = self.variance
        return math.sqrt(var) if var is not None else None

    @property
    def confidence(self) -> float:
        """Confidence tracks effective n, not raw n. Nine identical sessions
        do not produce high confidence."""
        # asymptote at ~n_eff=15
        return min(1.0, self.n_effective / 15.0)


@dataclass
class TrajectoryProfile:
    """Everything the surface holds about one trajectory for this user."""
    trajectory: str
    axes: Dict[str, Dict[str, AxisSummary]]   # axis -> timescale -> summary
    # per-condition-slice profiles could go here later

    def get(self, axis: str, timescale: str) -> Optional[AxisSummary]:
        return self.axes.get(axis, {}).get(timescale)


# ─────────────────────────────────────────────────────────────────────────
# The store
# ─────────────────────────────────────────────────────────────────────────

class ResponseSurface:
    """The response surface. Backed by an SQLite connection but exposes
    axis-and-timescale-shaped operations to the rest of the system.

    Not thread-safe on the SQLite side; use one instance per request.
    """

    def __init__(self, conn):
        self.conn = conn
        self._ensure_schema()

    def _ensure_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS surface (
                trajectory TEXT NOT NULL,
                axis TEXT NOT NULL,
                timescale TEXT NOT NULL,
                ewma REAL,
                ewma_sq REAL,
                n_raw INTEGER DEFAULT 0,
                n_effective REAL DEFAULT 0,
                updated_at REAL,
                PRIMARY KEY (trajectory, axis, timescale)
            );

            CREATE TABLE IF NOT EXISTS surface_observations (
                session_id TEXT PRIMARY KEY,
                trajectory TEXT NOT NULL,
                at REAL NOT NULL,
                condition TEXT NOT NULL,
                axes TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_obs_traj
                ON surface_observations(trajectory, at DESC);
        """)
        self.conn.commit()

    # ─── writing ───────────────────────────────────────────────────────

    def ingest(self, obs: SessionObservation) -> Dict[str, Any]:
        """Absorb one session's observation into all three timescales."""
        # dedupe: if this session_id has already been ingested, skip
        already = self.conn.execute(
            "SELECT 1 FROM surface_observations WHERE session_id = ?",
            (obs.session_id,),
        ).fetchone()
        if already:
            return {"ingested": False, "reason": "already present"}

        # persist the raw observation for later similarity lookups
        import json
        self.conn.execute(
            "INSERT INTO surface_observations "
            "(session_id, trajectory, at, condition, axes) VALUES (?, ?, ?, ?, ?)",
            (obs.session_id, obs.trajectory, obs.at,
             json.dumps(asdict(obs.condition)),
             json.dumps({k: getattr(obs, k) for k in "RMEIKXP"})),
        )

        # compute similarity to recent obs of the same trajectory for n_eff
        similarity_discount = self._similarity_discount(obs)

        updated = {}
        for axis in "RMEIKXP":
            v = obs.axis(axis)
            if v is None:
                continue
            for timescale in ("session", "adaptive", "identity"):
                lam = LAMBDA[timescale]
                summary = self._update_summary(
                    obs.trajectory, axis, timescale, v, lam,
                    similarity_discount, obs.at,
                )
                updated[f"{axis}.{timescale}"] = summary.ewma

        self.conn.commit()
        return {
            "ingested": True,
            "similarity_discount": round(similarity_discount, 3),
            "updated_axes": updated,
        }

    def _similarity_discount(self, obs: SessionObservation) -> float:
        """Compute the effective contribution weight for this observation
        based on how similar it is to previous observations of the same
        trajectory. n_eff = 1 / (1 + κ * mean_similarity)."""
        import json
        rows = self.conn.execute(
            "SELECT condition FROM surface_observations "
            "WHERE trajectory = ? AND session_id != ? "
            "ORDER BY at DESC LIMIT 20",
            (obs.trajectory, obs.session_id),
        ).fetchall()
        if not rows:
            return 1.0

        similarities = []
        for row in rows:
            other = ConditionVector(**json.loads(row["condition"]))
            similarities.append(obs.condition.similarity(other))

        # penalize by mean similarity to recent same-trajectory obs
        mean_sim = sum(similarities) / len(similarities)
        return 1.0 / (1.0 + SIMILARITY_KAPPA * mean_sim)

    def _update_summary(
        self, trajectory: str, axis: str, timescale: str,
        value: float, lam: float, discount: float, at: float,
    ) -> AxisSummary:
        """Apply the EWMA update at the given timescale."""
        row = self.conn.execute(
            "SELECT * FROM surface WHERE trajectory=? AND axis=? AND timescale=?",
            (trajectory, axis, timescale),
        ).fetchone()

        if row is None or row["ewma"] is None:
            ewma = value
            ewma_sq = value * value
            n_raw = 1
            n_effective = discount
        else:
            effective_lambda = lam * discount
            ewma = (1 - effective_lambda) * row["ewma"] + effective_lambda * value
            ewma_sq = (1 - effective_lambda) * row["ewma_sq"] + \
                       effective_lambda * (value * value)
            n_raw = row["n_raw"] + 1
            n_effective = row["n_effective"] + discount

        self.conn.execute(
            "INSERT OR REPLACE INTO surface "
            "(trajectory, axis, timescale, ewma, ewma_sq, "
            " n_raw, n_effective, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (trajectory, axis, timescale, ewma, ewma_sq,
             n_raw, n_effective, at),
        )
        return AxisSummary(
            axis=axis, timescale=timescale, trajectory=trajectory,
            ewma=ewma, ewma_sq=ewma_sq, n_raw=n_raw,
            n_effective=n_effective, updated_at=at,
        )

    # ─── reading ───────────────────────────────────────────────────────

    def profile(self, trajectory: str) -> TrajectoryProfile:
        """All axes at all timescales for one trajectory."""
        rows = self.conn.execute(
            "SELECT * FROM surface WHERE trajectory = ?",
            (trajectory,),
        ).fetchall()
        axes: Dict[str, Dict[str, AxisSummary]] = {}
        for row in rows:
            axis = row["axis"]
            ts = row["timescale"]
            axes.setdefault(axis, {})[ts] = AxisSummary(
                axis=axis, timescale=ts, trajectory=trajectory,
                ewma=row["ewma"], ewma_sq=row["ewma_sq"],
                n_raw=row["n_raw"], n_effective=row["n_effective"],
                updated_at=row["updated_at"],
            )
        return TrajectoryProfile(trajectory=trajectory, axes=axes)

    def all_profiles(self) -> List[TrajectoryProfile]:
        rows = self.conn.execute(
            "SELECT DISTINCT trajectory FROM surface"
        ).fetchall()
        return [self.profile(r["trajectory"]) for r in rows]

    def summary_json(self, trajectory: Optional[str] = None) -> Dict[str, Any]:
        """Return a JSON-serializable summary suitable for the UI."""
        profiles = ([self.profile(trajectory)] if trajectory
                    else self.all_profiles())
        out = {}
        for p in profiles:
            out[p.trajectory] = {}
            for axis, timescales in p.axes.items():
                out[p.trajectory][axis] = {}
                for ts, s in timescales.items():
                    out[p.trajectory][axis][ts] = {
                        "ewma": round(s.ewma, 3) if s.ewma is not None else None,
                        "std": round(s.std, 3) if s.std is not None else None,
                        "n_raw": s.n_raw,
                        "n_effective": round(s.n_effective, 2),
                        "confidence": round(s.confidence, 2),
                    }
        return out


# ─────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────

def condition_from_session(session_row: Dict[str, Any]) -> ConditionVector:
    """Build a ConditionVector from a session row. Timestamps use LOCAL time."""
    started_at = session_row["started_at"]
    lt = time.localtime(started_at)
    return ConditionVector(
        hour_of_day=lt.tm_hour,
        day_of_week=lt.tm_wday,
        duration_sec=session_row.get("duration_sec"),
        policy=session_row.get("policy"),
    )


def observation_from_session_and_vector(
    session_row: Dict[str, Any],
    vector_row: Dict[str, Any],
) -> SessionObservation:
    """Build a SessionObservation from a session row + its vector row."""
    return SessionObservation(
        session_id=session_row["id"],
        trajectory=session_row["trajectory"],
        at=session_row["started_at"],
        condition=condition_from_session(session_row),
        R=vector_row.get("R"), M=vector_row.get("M"),
        E=vector_row.get("E"), I=vector_row.get("I"),
        K=vector_row.get("K"), X=vector_row.get("X"),
        P=vector_row.get("P"),
    )
