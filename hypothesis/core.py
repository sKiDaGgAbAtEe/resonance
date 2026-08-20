"""
Hypothesis Generator — Addendum A §3.

Reflection payloads and vector patterns become **competing explanations**,
weighted by confidence, not immediate parameter edits. Nothing acts on a
single session. Only after multiple sessions produce consistent evidence
does a hypothesis graduate — into Adaptive memory, then Identity memory.

Three stages (v2 §4.5, Addendum A §1.1):
    active      < 0.6 confidence — being tested
    graduated   ≥ 0.6, ≥ 3 sessions, ≥ 2 conditions — enters Adaptive memory
    identity    ≥ 0.8, ≥ 8 sessions, ≥ 3 conditions, n_eff ≥ 5 — Identity memory,
                writes to the Grove block

Confidence propagates by MINIMUM, not product (v2 §8.4). Each hypothesis
tracks the weakest link.

Every hypothesis carries:
    - a statement, phrased as a sentence
    - a target: what parameter it wants to change
    - a direction: increase / decrease / avoid
    - confidence: [0, 1]
    - supporting_sessions: list of session_ids providing evidence
    - contradicting_sessions: list of session_ids arguing against it
    - condition_diversity: distinct condition slices seen
    - status: active / graduated / identity / contradicted

The generator does NOT propose parameter changes. It records candidate
explanations. When the Field Steward exists, it reads graduated hypotheses
and proposes changes. When Identity memory writes to the Grove, that's a
separate step. Right now everything just accumulates.
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple
import json
import math
import time
import uuid


# ─────────────────────────────────────────────────────────────────────────
# Types
# ─────────────────────────────────────────────────────────────────────────

class Status(str, Enum):
    ACTIVE = "active"
    GRADUATED = "graduated"     # in Adaptive memory
    IDENTITY = "identity"       # in Identity memory / Grove
    CONTRADICTED = "contradicted"


class Direction(str, Enum):
    INCREASE = "increase"
    DECREASE = "decrease"
    AVOID = "avoid"
    PREFER = "prefer"


# Confidence rules per Addendum A
GRADUATE_TO_ADAPTIVE = {
    "min_confidence": 0.60,
    "min_sessions": 3,
    "min_conditions": 2,
}
GRADUATE_TO_IDENTITY = {
    "min_confidence": 0.80,
    "min_sessions": 8,
    "min_conditions": 3,
    "min_n_effective": 5.0,
}


@dataclass
class Hypothesis:
    """One candidate explanation about this user's response."""
    id: str
    statement: str                              # human-readable
    target: str                                 # parameter or family it addresses
    direction: Direction
    trajectory: Optional[str]                   # trajectory-specific, or None for global
    status: Status
    confidence: float
    supporting_sessions: List[str] = field(default_factory=list)
    contradicting_sessions: List[str] = field(default_factory=list)
    condition_slices_seen: List[str] = field(default_factory=list)
    n_effective: float = 0.0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    origin: str = "vector"                       # vector | correction | manual

    @property
    def n_supporting(self) -> int:
        return len(self.supporting_sessions)

    @property
    def n_contradicting(self) -> int:
        return len(self.contradicting_sessions)

    @property
    def diversity(self) -> int:
        return len(set(self.condition_slices_seen))

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["direction"] = self.direction.value
        return d


# ─────────────────────────────────────────────────────────────────────────
# Correction-language patterns
# ─────────────────────────────────────────────────────────────────────────
#
# Addendum A §3.2: user phenomenology becomes hypothesis SETS, not single
# edits. Each pattern produces multiple competing hypotheses at low initial
# confidence; only accumulated evidence graduates one.

# Each entry: pattern keywords -> list of candidate hypotheses to spawn.
# Every candidate is a partial dict; the generator fills in id, timestamps,
# and starting confidence.

CORRECTION_PATTERNS = [
    # ─── "the upper layer felt detached" ───
    {
        "keywords": ["upper layer", "horizon", "detached", "disconnected",
                     "floating", "not landing"],
        "candidates": [
            dict(statement="Horizon octave is too high",
                 target="horizon.octave", direction=Direction.DECREASE),
            dict(statement="Horizon amplitude is too high",
                 target="horizon.amplitude", direction=Direction.DECREASE),
            dict(statement="Horizon enters too early",
                 target="horizon.entry_time", direction=Direction.DECREASE),
            dict(statement="Foundation persistence is insufficient",
                 target="foundation.persistence", direction=Direction.INCREASE),
        ],
    },

    # ─── "sharp, not clarifying" ───
    {
        "keywords": ["sharp", "harsh", "cutting", "grating", "not clarifying",
                     "abrasive"],
        "candidates": [
            dict(statement="Ratio error on the sharp pair exceeds tolerance",
                 target="ratio.tolerance", direction=Direction.DECREASE),
            dict(statement="Forbidden-band leakage present",
                 target="forbidden_band.check", direction=Direction.INCREASE),
            dict(statement="Carrier octave is too high for this user",
                 target="carrier.octave", direction=Direction.DECREASE),
        ],
    },

    # ─── "the opening was too short" ───
    {
        "keywords": ["opening", "arrival", "too short", "not enough time",
                     "rushed into", "not settled"],
        "candidates": [
            dict(statement="Arrival proportion needs to be longer",
                 target="arrival.proportion", direction=Direction.INCREASE),
            dict(statement="Catalyst enters too aggressively",
                 target="catalyst.entry_rate", direction=Direction.DECREASE),
            dict(statement="This user requires extended containment generally",
                 target="foundation.duration", direction=Direction.INCREASE),
        ],
    },

    # ─── "the beat became intrusive" ───
    {
        "keywords": ["beat", "pulse", "intrusive", "too much", "distracting",
                     "annoying"],
        "candidates": [
            dict(statement="Beat depth exceeds tolerance",
                 target="beat.depth", direction=Direction.DECREASE),
            dict(statement="Acoustic beat mechanism when isochronic tolerated",
                 target="beat.mechanism", direction=Direction.PREFER),
            dict(statement="Duration in this band exceeds tolerance",
                 target="beat.duration", direction=Direction.DECREASE),
        ],
    },

    # ─── "calmer but less present" — SEDATION DRIFT precursor ───
    {
        "keywords": ["calmer but", "less present", "distant", "numb",
                     "checked out", "floating away", "not myself"],
        "candidates": [
            dict(statement="SEDATION DRIFT PRECURSOR: pattern of pleasantness "
                          "without embodiment. Guard invariant 11 territory.",
                 target="_precursor.sedation_drift", direction=Direction.AVOID),
            dict(statement="Foundation floor is set too low for this user",
                 target="foundation.floor", direction=Direction.INCREASE),
            dict(statement="Catalyst never actually engaged the material",
                 target="catalyst.engagement", direction=Direction.INCREASE),
        ],
    },

    # ─── "the silence was the strongest part" ───
    {
        "keywords": ["silence", "quiet part", "after", "when it ended"],
        "candidates": [
            dict(statement="Silence proportion is too short",
                 target="silence.proportion", direction=Direction.INCREASE),
            dict(statement="Horizon solo is holding attention that should be released",
                 target="horizon.solo_duration", direction=Direction.DECREASE),
            dict(statement="This user integrates in absence rather than presence",
                 target="_style.absence_integrator", direction=Direction.PREFER),
        ],
    },

    # ─── "back feels straighter" — postural response ───
    {
        "keywords": ["straighter", "posture", "spine", "shoulders",
                     "opened up", "settled into body"],
        "candidates": [
            dict(statement="Low-frequency carrier is reaching postural muscles",
                 target="_response.postural", direction=Direction.PREFER),
            dict(statement="Foundation family suits this user's grounding",
                 target="foundation.family", direction=Direction.PREFER),
        ],
    },
]


def match_correction(note: str) -> List[Dict[str, Any]]:
    """Given a user's note text, return all candidate hypothesis templates
    whose keywords appear. A note that mentions both "sharp" and "not landing"
    spawns candidates from both pattern groups.
    """
    if not note:
        return []
    note_lower = note.lower()
    matches = []
    for pattern in CORRECTION_PATTERNS:
        if any(kw in note_lower for kw in pattern["keywords"]):
            matches.extend(pattern["candidates"])
    return matches


# ─────────────────────────────────────────────────────────────────────────
# Vector-pattern signals
# ─────────────────────────────────────────────────────────────────────────
#
# Even without correction text, the vector itself can spawn candidates:
# a strong X flag suggests the mismatch signature; a low E on a grounded
# trajectory suggests the foundation isn't reaching. These come in as
# hypotheses with ORIGIN='vector' and lower initial confidence than
# correction-language hypotheses.

def hypotheses_from_vector(
    session_id: str,
    trajectory: str,
    vector: Dict[str, Optional[float]],
    trajectory_config: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Read a session's congruence vector and produce candidate hypotheses.
    Returns partial dicts; the generator fills in the rest.
    """
    candidates = []
    gravity = trajectory_config.get("gravity", {}).get("qualifier", "")

    R, M, E, I, K, X, P = [vector.get(k) for k in "RMEIKXP"]

    # ─── sedation drift signature (X flags it, but re-detect for the hypothesis)
    if R is not None and I is not None and R > 0.3 and I < -0.1:
        candidates.append(dict(
            statement=f"Sedation drift signature: R={R:.2f} while I={I:.2f}. "
                      f"Foundation likely too dominant, or catalyst didn't engage.",
            target="_signature.sedation_drift",
            direction=Direction.AVOID,
            trajectory=trajectory,
        ))

    # ─── grounded trajectory but low embodiment
    if gravity == "grounded" and E is not None and E < -0.2:
        candidates.append(dict(
            statement=f"Grounded gravity failed to produce embodiment (E={E:.2f}). "
                      f"Low carriers may not be reaching this user's body.",
            target="foundation.family",
            direction=Direction.PREFER,
            trajectory=trajectory,
        ))

    # ─── open trajectory but low mobility
    if gravity == "open" and M is not None and M < -0.2:
        candidates.append(dict(
            statement=f"Open gravity failed to produce mobility (M={M:.2f}). "
                      f"Catalyst may need more amplitude or longer engagement.",
            target="catalyst.amplitude",
            direction=Direction.INCREASE,
            trajectory=trajectory,
        ))

    # ─── strong K, high I — trajectory landed as declared
    if K is not None and I is not None and K > 0.75 and I > 0.5:
        candidates.append(dict(
            statement=f"Trajectory landed cleanly (K={K:.2f}, I={I:.2f}). "
                      f"This configuration works for this user.",
            target="_configuration.effective",
            direction=Direction.PREFER,
            trajectory=trajectory,
        ))

    # ─── high mismatch specifically
    if X is not None and X > 0.4:
        candidates.append(dict(
            statement=f"Cross-channel mismatch detected (X={X:.2f}). "
                      f"Phenomenology axes disagree with each other; "
                      f"trajectory may be wrong for this user's state.",
            target="_flag.high_mismatch",
            direction=Direction.AVOID,
            trajectory=trajectory,
        ))

    return candidates


# ─────────────────────────────────────────────────────────────────────────
# The generator
# ─────────────────────────────────────────────────────────────────────────

class HypothesisGenerator:
    """Reads reflections and vectors; writes hypotheses.

    Confidence update rule per Addendum §1.2: hypotheses update on evidence
    magnitude, condition diversity, and consistency. A hypothesis that keeps
    getting supported across DIFFERENT conditions climbs faster than one
    getting supported across the same condition.
    """

    def __init__(self, conn):
        self.conn = conn
        self._ensure_schema()

    def _ensure_schema(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS hyp (
                id TEXT PRIMARY KEY,
                statement TEXT NOT NULL,
                target TEXT NOT NULL,
                direction TEXT NOT NULL,
                trajectory TEXT,
                status TEXT NOT NULL,
                confidence REAL NOT NULL,
                supporting_sessions TEXT NOT NULL,
                contradicting_sessions TEXT NOT NULL,
                condition_slices TEXT NOT NULL,
                n_effective REAL NOT NULL,
                origin TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_hyp_status ON hyp(status);
            CREATE INDEX IF NOT EXISTS idx_hyp_traj ON hyp(trajectory, status);
        """)
        self.conn.commit()

    # ─── candidate matching ────────────────────────────────────────────

    def _find_matching_hypothesis(
        self, candidate: Dict[str, Any], trajectory: Optional[str],
    ) -> Optional[Hypothesis]:
        """Does a hypothesis with the same target and direction already exist
        for this trajectory (or globally)? If so we update; otherwise create."""
        rows = self.conn.execute(
            "SELECT * FROM hyp WHERE target = ? AND direction = ? "
            "AND (trajectory = ? OR (trajectory IS NULL AND ? IS NULL))",
            (candidate["target"], candidate["direction"].value
             if isinstance(candidate["direction"], Direction)
             else candidate["direction"],
             trajectory, trajectory),
        ).fetchall()
        for row in rows:
            return self._row_to_hypothesis(row)
        return None

    def _row_to_hypothesis(self, row) -> Hypothesis:
        return Hypothesis(
            id=row["id"], statement=row["statement"], target=row["target"],
            direction=Direction(row["direction"]),
            trajectory=row["trajectory"], status=Status(row["status"]),
            confidence=row["confidence"],
            supporting_sessions=json.loads(row["supporting_sessions"]),
            contradicting_sessions=json.loads(row["contradicting_sessions"]),
            condition_slices_seen=json.loads(row["condition_slices"]),
            n_effective=row["n_effective"], origin=row["origin"],
            created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def _save(self, h: Hypothesis):
        self.conn.execute(
            "INSERT OR REPLACE INTO hyp "
            "(id, statement, target, direction, trajectory, status, confidence, "
            " supporting_sessions, contradicting_sessions, condition_slices, "
            " n_effective, origin, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (h.id, h.statement, h.target, h.direction.value, h.trajectory,
             h.status.value, h.confidence,
             json.dumps(h.supporting_sessions),
             json.dumps(h.contradicting_sessions),
             json.dumps(h.condition_slices_seen),
             h.n_effective, h.origin, h.created_at, h.updated_at),
        )
        self.conn.commit()

    # ─── ingestion ─────────────────────────────────────────────────────

    def ingest(
        self,
        session_id: str,
        trajectory: str,
        vector: Dict[str, Optional[float]],
        reflection_note: str = "",
        condition_slice: str = "default",
        trajectory_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ingest one session's evidence. Returns summary of what happened."""
        trajectory_config = trajectory_config or {}

        # gather candidate hypotheses from both channels
        correction_matches = match_correction(reflection_note)
        vector_matches = hypotheses_from_vector(
            session_id, trajectory, vector, trajectory_config,
        )
        all_candidates = correction_matches + vector_matches

        spawned, reinforced = 0, 0
        for c in all_candidates:
            existing = self._find_matching_hypothesis(
                c, c.get("trajectory") or trajectory,
            )
            if existing:
                # session already supported this hypothesis? no double-count
                if session_id in existing.supporting_sessions:
                    continue
                existing.supporting_sessions.append(session_id)
                if condition_slice not in existing.condition_slices_seen:
                    existing.condition_slices_seen.append(condition_slice)
                existing.n_effective = self._effective_n(
                    existing.condition_slices_seen,
                )
                existing.confidence = self._compute_confidence(existing)
                existing.updated_at = time.time()
                existing.status = self._promote_status(existing)
                self._save(existing)
                reinforced += 1
            else:
                # correction hypotheses start higher than vector-only
                origin = "correction" if c in correction_matches else "vector"
                initial_conf = 0.25 if origin == "correction" else 0.15
                new = Hypothesis(
                    id=str(uuid.uuid4()),
                    statement=c["statement"],
                    target=c["target"],
                    direction=c["direction"] if isinstance(c["direction"], Direction)
                              else Direction(c["direction"]),
                    trajectory=c.get("trajectory") or trajectory,
                    status=Status.ACTIVE,
                    confidence=initial_conf,
                    supporting_sessions=[session_id],
                    contradicting_sessions=[],
                    condition_slices_seen=[condition_slice],
                    n_effective=1.0,
                    origin=origin,
                )
                self._save(new)
                spawned += 1

        return {
            "candidates_considered": len(all_candidates),
            "spawned": spawned,
            "reinforced": reinforced,
        }

    def _effective_n(self, condition_slices: List[str]) -> float:
        """Diverse conditions count more. Repeated same-slice observations
        contribute less."""
        distinct = len(set(condition_slices))
        total = len(condition_slices)
        # sqrt of total, scaled by diversity: 3 sessions across 3 conditions
        # give n_eff=3; 3 sessions in 1 condition give n_eff ≈ 1.7
        diversity_bonus = math.sqrt(distinct / max(1, total))
        return math.sqrt(total) * (0.5 + 0.5 * diversity_bonus) * math.sqrt(distinct)

    def _compute_confidence(self, h: Hypothesis) -> float:
        """Confidence rises with evidence and diversity. Falls when
        contradicted. Never exceeds 0.95 without Identity-tier evidence."""
        n_sup = len(h.supporting_sessions)
        n_con = len(h.contradicting_sessions)
        diversity = len(set(h.condition_slices_seen))

        if n_sup == 0:
            return 0.0
        support_ratio = n_sup / (n_sup + 2 * n_con)  # contradictions count double

        # base confidence rises with sqrt(n_sup) and diversity
        base = min(0.9, 0.2 + 0.15 * math.sqrt(n_sup) + 0.10 * diversity)

        return round(base * support_ratio, 3)

    def _promote_status(self, h: Hypothesis) -> Status:
        """Check graduation criteria. A hypothesis can move up but only
        Identity graduation writes anywhere else (the Grove); the enum
        change is the record."""
        if len(h.contradicting_sessions) > len(h.supporting_sessions) / 2:
            return Status.CONTRADICTED

        n_sup = len(h.supporting_sessions)
        diversity = len(set(h.condition_slices_seen))

        if (h.confidence >= GRADUATE_TO_IDENTITY["min_confidence"]
                and n_sup >= GRADUATE_TO_IDENTITY["min_sessions"]
                and diversity >= GRADUATE_TO_IDENTITY["min_conditions"]
                and h.n_effective >= GRADUATE_TO_IDENTITY["min_n_effective"]):
            return Status.IDENTITY

        if (h.confidence >= GRADUATE_TO_ADAPTIVE["min_confidence"]
                and n_sup >= GRADUATE_TO_ADAPTIVE["min_sessions"]
                and diversity >= GRADUATE_TO_ADAPTIVE["min_conditions"]):
            return Status.GRADUATED

        return Status.ACTIVE

    # ─── reading ───────────────────────────────────────────────────────

    def list(self, status: Optional[Status] = None,
             trajectory: Optional[str] = None) -> List[Hypothesis]:
        q = "SELECT * FROM hyp WHERE 1=1"
        params = []
        if status:
            q += " AND status = ?"
            params.append(status.value)
        if trajectory:
            q += " AND (trajectory = ? OR trajectory IS NULL)"
            params.append(trajectory)
        q += " ORDER BY confidence DESC, updated_at DESC"
        rows = self.conn.execute(q, params).fetchall()
        return [self._row_to_hypothesis(row) for row in rows]

    def summary(self) -> Dict[str, Any]:
        counts = {}
        for status in Status:
            n = self.conn.execute(
                "SELECT COUNT(*) as c FROM hyp WHERE status = ?",
                (status.value,),
            ).fetchone()["c"]
            counts[status.value] = n
        return counts
