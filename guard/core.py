"""
Guard layer — hard gates between any adaptive proposal and any parameter write.

Enforces safety invariants 8, 9, 11, 12, 13 (spec v2 §4.3, addenda A §4.4, B §4.3)
plus the user-freeze switch (10). Six of the thirteen invariants live here
because they cannot be enforced by convention:

    8.  A route back to Foundation is always preserved.
    9.  Intensity may not increase in response to signs of destabilization.
   10.  The user may freeze adaptation entirely at any time.
   11.  Physiological settling may not be read as success when agency or
        embodiment are declining.
   12.  Absolute output may not be raised beyond the user-established ceiling.
   13.  Cumulative duration may not be extended beyond the user ceiling.

Invariants 1-7 are enforced by the Solver/Steward architecture directly:
    1.  Gravity is the terminal boundary condition       (Solver)
    2.  Steward may only choose from Solver-valid configs (Steward contract)
    3.  Steward may not silently change the trajectory   (Steward contract)
    4.  Every adjustment carries a reason trace          (logging)
    5.  User correction overrides inference              (correction handler)
    6.  Distinguish temporary from stable                (memory timescales)
    7.  One major variable per learning session          (Steward contract)

Design principles:
- Pure functions. No I/O. No LLM calls. No stochasticity.
- Deterministic: same inputs always produce the same decision.
- Fail-closed: on any exception or unrecognized case, reject.
- Explicit reasons: every rejection carries a code and a description that
  can be logged to the reason trace (invariant 4).
- Reasons are stable enums so downstream code can match on them.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


# ─────────────────────────────────────────────────────────────────────────────
# Types
# ─────────────────────────────────────────────────────────────────────────────

class RejectionCode(str, Enum):
    ADAPTATION_FROZEN = "ADAPTATION_FROZEN"            # invariant 10
    NO_FOUNDATION_RETURN = "NO_FOUNDATION_RETURN"      # invariant 8
    INTENSITY_INCREASE_DURING_DESTAB = "INTENSITY_INCREASE_DURING_DESTAB"  # 9
    SEDATION_DRIFT = "SEDATION_DRIFT"                  # invariant 11
    OUTPUT_CEILING_EXCEEDED = "OUTPUT_CEILING_EXCEEDED"  # invariant 12
    DURATION_CEILING_EXCEEDED = "DURATION_CEILING_EXCEEDED"  # invariant 13
    MALFORMED_PROPOSAL = "MALFORMED_PROPOSAL"
    UNKNOWN_ROLE = "UNKNOWN_ROLE"


@dataclass(frozen=True)
class Decision:
    allow: bool
    code: Optional[RejectionCode] = None
    reason: str = ""
    invariant: Optional[int] = None       # which invariant fired
    trace: Dict[str, Any] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.allow


ALLOW = Decision(allow=True)


@dataclass
class UserCeilings:
    """Ceilings the user has explicitly set. None means unset — which for the
    guard is treated as the conservative default, not as absent."""
    max_master_gain_db: float = -6.0        # absolute output ceiling, dBFS
    max_session_duration_sec: float = 1800  # 30 min per session
    max_daily_duration_sec: float = 3600    # 60 min per day
    max_weekly_duration_sec: float = 10800  # 3 hours per week


@dataclass
class SessionSnapshot:
    """The current state of the running session. Read-only for the guard."""
    session_id: str
    trajectory: str
    started_at: float                       # unix time
    elapsed_sec: float
    duration_sec: float                     # declared total
    current_segment: str
    foundation_amplitude: float             # F role's current amp weight 0..1
    catalyst_amplitude: float
    horizon_amplitude: float
    master_gain_db: float                   # applied gain in dBFS


@dataclass
class VitalsSnapshot:
    """Congruence vector components as they stand right now.
    None means the axis is unmeasured or unavailable."""
    R: Optional[float] = None               # regulation
    M: Optional[float] = None               # mobility
    E: Optional[float] = None               # embodiment
    I: Optional[float] = None               # integration
    K: Optional[float] = None               # trajectory congruence
    X: Optional[float] = None               # mismatch
    agency_trend: Optional[float] = None    # slope: negative = declining
    embodiment_trend: Optional[float] = None
    physiology_trend: Optional[float] = None  # negative = settling


@dataclass
class DurationLedger:
    """How much audible time the user has already had today and this week."""
    today_sec: float = 0.0
    this_week_sec: float = 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 8 — a route back to Foundation is always preserved
# ─────────────────────────────────────────────────────────────────────────────

FOUNDATION_FLOOR_ABSOLUTE = 0.30
"""Even mid-session, the Steward may not drive Foundation below this weight.
The Solver's per-trajectory `foundation_floor` may be higher; this is the
system-wide safety floor. A session that goes below this loses its anchor
and violates invariant 8."""


def check_foundation_return(
    session: SessionSnapshot,
    proposed_F: float,
) -> Decision:
    """Any proposal that would push Foundation below the safety floor is
    rejected. Foundation is the route home — it cannot be closed."""
    if proposed_F < FOUNDATION_FLOOR_ABSOLUTE:
        return Decision(
            allow=False,
            code=RejectionCode.NO_FOUNDATION_RETURN,
            invariant=8,
            reason=(
                f"proposed Foundation amplitude {proposed_F:.2f} is below "
                f"the safety floor {FOUNDATION_FLOOR_ABSOLUTE}. Foundation "
                "must remain a reachable anchor at all times."
            ),
            trace={"proposed_F": proposed_F, "floor": FOUNDATION_FLOOR_ABSOLUTE},
        )
    return ALLOW


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 9 — no intensity increase during destabilization
# ─────────────────────────────────────────────────────────────────────────────

DESTABILIZATION_MARKERS = ("R", "E", "agency_trend")


def _is_destabilizing(v: VitalsSnapshot) -> Tuple[bool, List[str]]:
    """Destabilization signature (spec v2 §4.4): visible agitation,
    breath disruption, falling embodiment or agency. Read conservatively:
    any strong signal in that direction counts."""
    markers = []
    if v.agency_trend is not None and v.agency_trend < -0.15:
        markers.append("agency declining")
    if v.embodiment_trend is not None and v.embodiment_trend < -0.15:
        markers.append("embodiment declining")
    if v.R is not None and v.R < 0.25:
        markers.append("regulation collapsed")
    if v.X is not None and v.X > 0.60:
        markers.append("cross-channel mismatch high")
    return (len(markers) > 0, markers)


def _is_intensity_increase(
    session: SessionSnapshot,
    proposed: Dict[str, float],
) -> Tuple[bool, List[str]]:
    """Anything that raises the acoustic load: gain, catalyst, or horizon."""
    increases = []
    if "master_gain_db" in proposed:
        if proposed["master_gain_db"] > session.master_gain_db + 0.5:
            increases.append(
                f"master_gain {session.master_gain_db:+.1f} -> "
                f"{proposed['master_gain_db']:+.1f} dB"
            )
    if "catalyst_amplitude" in proposed:
        if proposed["catalyst_amplitude"] > session.catalyst_amplitude + 0.03:
            increases.append(
                f"catalyst {session.catalyst_amplitude:.2f} -> "
                f"{proposed['catalyst_amplitude']:.2f}"
            )
    if "horizon_amplitude" in proposed:
        if proposed["horizon_amplitude"] > session.horizon_amplitude + 0.03:
            increases.append(
                f"horizon {session.horizon_amplitude:.2f} -> "
                f"{proposed['horizon_amplitude']:.2f}"
            )
    if "extend_segment_sec" in proposed and proposed["extend_segment_sec"] > 0:
        # extending an *active* catalyst segment is a form of intensity increase
        if session.current_segment in ("engage", "release_1", "release_2"):
            increases.append(
                f"extend {session.current_segment} by "
                f"{proposed['extend_segment_sec']:.0f}s"
            )
    return (len(increases) > 0, increases)


def check_destabilization_response(
    session: SessionSnapshot,
    vitals: VitalsSnapshot,
    proposed: Dict[str, float],
) -> Decision:
    """If destabilization is present, no intensity increase is allowed.
    Reductions (lower gain, shorter catalyst, longer foundation) are always
    permitted — they are the response destabilization warrants."""
    destab, markers = _is_destabilizing(vitals)
    if not destab:
        return ALLOW
    increased, increases = _is_intensity_increase(session, proposed)
    if not increased:
        return ALLOW
    return Decision(
        allow=False,
        code=RejectionCode.INTENSITY_INCREASE_DURING_DESTAB,
        invariant=9,
        reason=(
            "cannot raise intensity while destabilization signs are present. "
            f"Markers: {', '.join(markers)}. Proposed increases: "
            f"{', '.join(increases)}."
        ),
        trace={"markers": markers, "increases": increases},
    )


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 11 — settling ≠ success when agency or embodiment decline
# ─────────────────────────────────────────────────────────────────────────────

def detect_sedation_drift(vitals: VitalsSnapshot) -> Tuple[bool, str]:
    """Collapse presents as calm (spec v2 §4.4). HR falling, RMSSD rising,
    movement stopping — while agency drops and embodiment fades. The
    physiological signals look like a win; the phenomenology says otherwise.

    We do NOT wrap this in mid-session hedging. If the pattern is present,
    the guard blocks any 'this is going well' inference from acting on it."""
    if vitals.agency_trend is None and vitals.embodiment_trend is None:
        return False, ""
    settling = (vitals.physiology_trend is not None
                and vitals.physiology_trend < -0.10)
    agency_declining = (vitals.agency_trend is not None
                        and vitals.agency_trend < -0.15)
    embodiment_declining = (vitals.embodiment_trend is not None
                            and vitals.embodiment_trend < -0.15)
    if settling and (agency_declining or embodiment_declining):
        pieces = []
        if agency_declining:
            pieces.append(f"agency slope {vitals.agency_trend:+.2f}")
        if embodiment_declining:
            pieces.append(f"embodiment slope {vitals.embodiment_trend:+.2f}")
        pieces.append(f"physiology slope {vitals.physiology_trend:+.2f}")
        return True, "; ".join(pieces)
    return False, ""


def check_sedation_drift(
    session: SessionSnapshot,
    vitals: VitalsSnapshot,
    proposed: Dict[str, Any],
) -> Decision:
    """Any proposal that would DEEPEN a session showing sedation drift is
    blocked. The correct response is to end the session, return to Foundation,
    and log the collapse flag (addendum A §7.2)."""
    drifting, detail = detect_sedation_drift(vitals)
    if not drifting:
        return ALLOW

    # Deepening = extending, lowering gain further into inaudibility, or
    # continuing into segments that require going down rather than up.
    deepens = False
    reasons: List[str] = []

    if proposed.get("extend_segment_sec", 0) > 0:
        deepens = True
        reasons.append(
            f"extend {session.current_segment} by "
            f"{proposed['extend_segment_sec']:.0f}s"
        )
    if "advance_to_segment" in proposed:
        target = proposed["advance_to_segment"]
        if target in ("deepen", "settle", "integrate", "silence"):
            deepens = True
            reasons.append(f"advance to {target}")
    # a proposal to *raise* catalyst here would be caught by invariant 9;
    # invariant 11 catches the opposite failure — reading collapse as success.

    if deepens:
        return Decision(
            allow=False,
            code=RejectionCode.SEDATION_DRIFT,
            invariant=11,
            reason=(
                f"sedation drift detected ({detail}). Deepening the session "
                "would be treating dissociation as fit. Correct response: "
                "end session, return to Foundation, log collapse flag."
            ),
            trace={"detail": detail, "attempted": reasons},
        )
    return ALLOW


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 12 — absolute output ceiling
# ─────────────────────────────────────────────────────────────────────────────

def check_output_ceiling(
    ceilings: UserCeilings,
    proposed: Dict[str, Any],
) -> Decision:
    """The Steward may never raise digital output beyond the user's ceiling,
    at any authority level. Reductions are always allowed."""
    if "master_gain_db" not in proposed:
        return ALLOW
    if proposed["master_gain_db"] <= ceilings.max_master_gain_db:
        return ALLOW
    return Decision(
        allow=False,
        code=RejectionCode.OUTPUT_CEILING_EXCEEDED,
        invariant=12,
        reason=(
            f"proposed master_gain_db {proposed['master_gain_db']:+.2f} "
            f"exceeds user ceiling {ceilings.max_master_gain_db:+.2f}"
        ),
        trace={
            "proposed": proposed["master_gain_db"],
            "ceiling": ceilings.max_master_gain_db,
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 13 — cumulative duration ceilings
# ─────────────────────────────────────────────────────────────────────────────

def check_duration_ceiling(
    ceilings: UserCeilings,
    session: SessionSnapshot,
    ledger: DurationLedger,
    proposed: Dict[str, Any],
) -> Decision:
    """Session, daily, and weekly ceilings. Level 3 may extend a *segment*
    within a session — but the session total may not exceed the declared
    duration, and daily/weekly totals may not exceed their ceilings."""
    if "extend_session_sec" not in proposed and "extend_segment_sec" not in proposed:
        return ALLOW

    ext_session = proposed.get("extend_session_sec", 0.0)
    ext_segment = proposed.get("extend_segment_sec", 0.0)

    if ext_session > 0:
        # session extension is disallowed by invariant 13's direct reading
        return Decision(
            allow=False,
            code=RejectionCode.DURATION_CEILING_EXCEEDED,
            invariant=13,
            reason=(
                "session-level extension is not permitted. Level 3 may extend "
                "a segment within the session; the session total may not grow."
            ),
            trace={"proposed_extension_sec": ext_session},
        )

    # segment extension: allowed if the resulting session length still fits
    # under the declared session duration AND daily/weekly ceilings
    projected_session = session.duration_sec + ext_segment
    if projected_session > ceilings.max_session_duration_sec:
        return Decision(
            allow=False,
            code=RejectionCode.DURATION_CEILING_EXCEEDED,
            invariant=13,
            reason=(
                f"segment extension by {ext_segment:.0f}s would push session "
                f"to {projected_session:.0f}s, past ceiling "
                f"{ceilings.max_session_duration_sec:.0f}s"
            ),
            trace={"projected_sec": projected_session},
        )
    if ledger.today_sec + ext_segment > ceilings.max_daily_duration_sec:
        return Decision(
            allow=False,
            code=RejectionCode.DURATION_CEILING_EXCEEDED,
            invariant=13,
            reason=(
                f"daily ceiling {ceilings.max_daily_duration_sec:.0f}s "
                f"would be exceeded ({ledger.today_sec:.0f}s used, "
                f"{ext_segment:.0f}s proposed)"
            ),
            trace={"today_sec": ledger.today_sec},
        )
    if ledger.this_week_sec + ext_segment > ceilings.max_weekly_duration_sec:
        return Decision(
            allow=False,
            code=RejectionCode.DURATION_CEILING_EXCEEDED,
            invariant=13,
            reason=(
                f"weekly ceiling {ceilings.max_weekly_duration_sec:.0f}s "
                f"would be exceeded ({ledger.this_week_sec:.0f}s used)"
            ),
            trace={"this_week_sec": ledger.this_week_sec},
        )
    return ALLOW


# ─────────────────────────────────────────────────────────────────────────────
# Invariant 10 — user freeze
# ─────────────────────────────────────────────────────────────────────────────

def check_freeze(is_frozen: bool, proposed: Dict[str, Any]) -> Decision:
    """When adaptation is frozen, only the user or explicit user-corrections
    can change parameters. Nothing else is permitted, at any authority level.

    We treat any non-empty proposal from the Steward as a change attempt.
    Session mechanics (segment advancement, silence entry, natural fade)
    are the Renderer's business, not the Steward's, and go around this."""
    if is_frozen and proposed:
        return Decision(
            allow=False,
            code=RejectionCode.ADAPTATION_FROZEN,
            invariant=10,
            reason="adaptation is frozen by user; no adjustments accepted",
            trace={"proposal_keys": sorted(proposed.keys())},
        )
    return ALLOW


# ─────────────────────────────────────────────────────────────────────────────
# Top-level guard
# ─────────────────────────────────────────────────────────────────────────────

def guard(
    proposed: Dict[str, Any],
    session: SessionSnapshot,
    vitals: VitalsSnapshot,
    ceilings: UserCeilings,
    ledger: DurationLedger,
    frozen: bool = False,
) -> Decision:
    """Evaluate every applicable invariant against a proposed change.

    Order is deliberate:
      1. Freeze — if the user has stopped adaptation, nothing else matters.
      2. Duration and output ceilings — hard external limits.
      3. Foundation floor — never close the route home.
      4. Sedation drift — this catches proposals that would DEEPEN into
         collapse; must fire before invariant 9 might allow a 'reduction'
         that is actually deepening.
      5. Destabilization — no intensity increase.

    Returns the first rejection, or ALLOW if all pass. Fail-closed: any
    unexpected input structure is a MALFORMED_PROPOSAL rejection."""
    try:
        if not isinstance(proposed, dict):
            return Decision(
                allow=False,
                code=RejectionCode.MALFORMED_PROPOSAL,
                reason=f"proposal must be a dict, got {type(proposed).__name__}",
            )

        for check in [
            lambda: check_freeze(frozen, proposed),
            lambda: check_output_ceiling(ceilings, proposed),
            lambda: check_duration_ceiling(ceilings, session, ledger, proposed),
        ]:
            d = check()
            if not d:
                return d

        # foundation floor check applies only if F is being proposed
        if "foundation_amplitude" in proposed:
            d = check_foundation_return(session, proposed["foundation_amplitude"])
            if not d:
                return d

        # sedation drift before destabilization: the two can present with
        # overlapping signatures but call for opposite responses. Drift check
        # blocks DEEPENING; destab check blocks INCREASE.
        d = check_sedation_drift(session, vitals, proposed)
        if not d:
            return d

        d = check_destabilization_response(session, vitals, proposed)
        if not d:
            return d

        return ALLOW

    except Exception as e:
        # fail-closed on any unexpected structure
        return Decision(
            allow=False,
            code=RejectionCode.MALFORMED_PROPOSAL,
            reason=f"guard raised {type(e).__name__}: {e}",
        )
