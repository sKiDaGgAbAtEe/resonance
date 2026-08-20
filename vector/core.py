"""
Congruence Vector — [R, M, E, I, K, X, P]

Turns reflection payloads and session context into the vector the guard
already knows how to consume. Where sensors don't exist yet, phenomenology
alone sources the axes. That's a deliberate choice: the spec (§7.5) says
subjective report is not the soft part; sensors add another observer, they
don't replace the primary one.

The seven axes (v2 §7.2):
    R   Regulation      can the system settle without collapsing
    M   Mobility        can states be moved between rather than stuck in
    E   Embodiment      more present in the body
    I   Integration     do layers move together
    K   Trajectory      did the declared movement occur
    X   Mismatch        do channels disagree
    P   Persistence     does organization remain after the anchor
                        (computed only when delayed reflection exists)

Every axis returns (value, confidence). Value in [-1, 1] for phenomenological
axes, [0, 1] for K and X. Confidence in [0, 1] and reflects how much data
we actually had to work with. A high-confidence 0.0 is very different from
a low-confidence 0.0.

Fail-soft: any missing data returns (None, 0.0) for that axis rather than
raising. The guard is designed for VitalsSnapshot with optional fields.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import json
import math
import time


# ─────────────────────────────────────────────────────────────────────────
# Types
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class AxisReading:
    """One axis of the congruence vector."""
    value: Optional[float]
    confidence: float
    sources: List[str] = field(default_factory=list)
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CongruenceVector:
    """The full seven-axis reading for one session."""
    R: AxisReading                    # regulation
    M: AxisReading                    # mobility
    E: AxisReading                    # embodiment
    I: AxisReading                    # integration
    K: AxisReading                    # trajectory congruence
    X: AxisReading                    # mismatch
    P: AxisReading                    # persistence
    computed_at: float = field(default_factory=time.time)

    def to_vitals_dict(self) -> Dict[str, Any]:
        """Shape the vector into the fields the guard's VitalsSnapshot wants."""
        return {
            "R": self.R.value,
            "M": self.M.value,
            "E": self.E.value,
            "I": self.I.value,
            "K": self.K.value,
            "X": self.X.value,
            # trend fields are for mid-session guard reads and aren't
            # populated from post-session reflection alone
            "agency_trend": None,
            "embodiment_trend": None,
            "physiology_trend": None,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            axis: {"value": r.value, "confidence": r.confidence,
                   "sources": r.sources, "detail": r.detail}
            for axis, r in [("R", self.R), ("M", self.M), ("E", self.E),
                            ("I", self.I), ("K", self.K), ("X", self.X),
                            ("P", self.P)]
        } | {"computed_at": self.computed_at}


# ─────────────────────────────────────────────────────────────────────────
# Axis extractors
# ─────────────────────────────────────────────────────────────────────────

# Which bipolar axes from the doorway feed into which congruence axis.
# Values in the payload are already in [-1, 1] where +1 is the right label.
# Mapping (doorway axis, sign): sign is +1 if right-side is the positive
# direction for the congruence axis, -1 if we should flip.
DOORWAY_AXIS_MAP = {
    "body":      ("E", +1),   # contracted <-> expanded  -> higher = more embodied? see below
    "attention": ("M", +1),   # foggy <-> clear
    "emotion":   ("M", +1),   # closed <-> accessible
    "agency":    ("I", +1),   # less myself <-> more myself
    "field":    ("I", +1),   # fragmented <-> integrated
}
# Note: 'body' contracted↔expanded is not perfectly Embodiment. It's closer
# to a fused signal — expansion often correlates with reduced defensive
# contraction, which is what E is about at a first pass. When cardiac data
# arrives, E will source from breath and posture directly. Until then, this
# is the best proxy the doorway provides.


def _weighted_mean(values: List[Tuple[float, float]]) -> Tuple[Optional[float], float]:
    """Weighted mean of (value, weight) pairs. Returns (mean, total_weight)."""
    if not values:
        return None, 0.0
    total_w = sum(w for _, w in values)
    if total_w <= 0:
        return None, 0.0
    v = sum(x * w for x, w in values) / total_w
    return v, total_w


def _axis_from_doorway(
    payload_axes: Dict[str, float],
    target_axis: str,
) -> Tuple[Optional[float], float, List[str]]:
    """Pull all doorway drags that feed a given congruence axis."""
    contribs: List[Tuple[float, float]] = []
    sources: List[str] = []
    for doorway_key, (target, sign) in DOORWAY_AXIS_MAP.items():
        if target != target_axis:
            continue
        if doorway_key not in payload_axes:
            continue
        v = payload_axes[doorway_key] * sign
        # each drag counts fully; multiple drags into one axis average
        contribs.append((v, 1.0))
        sources.append(f"doorway.{doorway_key}")
    mean, _ = _weighted_mean(contribs)
    conf = min(1.0, 0.4 + 0.3 * len(contribs))  # 0.4 with 0 axes, 0.7 with 1, 1.0 with 2+
    if not contribs:
        conf = 0.0
    return mean, conf, sources


def _extract_R(session: Dict[str, Any], reflections: List[Dict[str, Any]]
               ) -> AxisReading:
    """Regulation: settling without collapse. Without sensors, we read this
    as the composite of body-relaxation and absence-of-braced-language in
    the reflection. Body axis from doorway is the primary source."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    if not tier1:
        return AxisReading(None, 0.0, [], {})

    axes = tier1.get("payload", {}).get("axes", {})
    contribs: List[Tuple[float, float]] = []
    sources: List[str] = []

    if "body" in axes:
        # contracted (-1) reads as low regulation, expanded (+1) as high
        contribs.append((axes["body"], 1.0))
        sources.append("doorway.body")

    # Note text can shift R up or down, but only if we can trust extraction.
    # For now: no NLP; note is stored but not scored.
    mean, _ = _weighted_mean(contribs)
    conf = 0.4 if contribs else 0.0
    return AxisReading(mean, conf, sources, {"note": "sensor-free reading"})


def _extract_M(session: Dict[str, Any], reflections: List[Dict[str, Any]]
               ) -> AxisReading:
    """Mobility: can states move. Attention and emotion axes from doorway
    both feed here — clear attention and accessible emotion are the
    phenomenology of a system that can transition."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    if not tier1:
        return AxisReading(None, 0.0, [], {})
    axes = tier1.get("payload", {}).get("axes", {})
    value, conf, sources = _axis_from_doorway(axes, "M")
    return AxisReading(value, conf, sources, {})


def _extract_E(session: Dict[str, Any], reflections: List[Dict[str, Any]]
               ) -> AxisReading:
    """Embodiment: presence in the body. Best proxy from doorway alone is
    the body axis. When cardiac data arrives, this becomes the composite of
    breath rhythm coherence and postural settling; until then, one drag."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    if not tier1:
        return AxisReading(None, 0.0, [], {})
    axes = tier1.get("payload", {}).get("axes", {})
    if "body" not in axes:
        return AxisReading(None, 0.0, [], {})
    return AxisReading(
        value=axes["body"], confidence=0.5,
        sources=["doorway.body"],
        detail={"note": "will source from cardiac when sensors added"},
    )


def _extract_I(session: Dict[str, Any], reflections: List[Dict[str, Any]]
               ) -> AxisReading:
    """Integration: layers moving together. Agency (self-continuity) and
    field (fragmented↔integrated) are the phenomenology of this."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    if not tier1:
        return AxisReading(None, 0.0, [], {})
    axes = tier1.get("payload", {}).get("axes", {})
    value, conf, sources = _axis_from_doorway(axes, "I")
    return AxisReading(value, conf, sources, {})


def _extract_K(
    session: Dict[str, Any],
    reflections: List[Dict[str, Any]],
    trajectory_config: Dict[str, Any],
) -> AxisReading:
    """Trajectory congruence: did the declared movement occur.

    This is the axis whose definition changes per-trajectory (v2 §2.3):
        K_fear   = containment gained + fear mobility + reintegration
        K_repair = downshift + embodiment + persistence
        K_exit   = old-pattern loosening + tolerable mobilization + new center

    Without a per-trajectory K definition file yet, we use a generic proxy:
    the mean of the axes the trajectory's gravity says should move toward
    positive. Grounded trajectories look for higher R and E; open trajectories
    look for higher M. This is a placeholder; the proper K sourcing is
    per-trajectory declared movement definitions."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    if not tier1:
        return AxisReading(None, 0.0, [], {})
    axes = tier1.get("payload", {}).get("axes", {})

    gravity = trajectory_config.get("gravity", {})
    qualifier = gravity.get("qualifier", "")

    contribs: List[Tuple[float, float]] = []
    sources: List[str] = []

    if qualifier == "grounded":
        # look for body relaxation and integration
        for k in ("body", "agency", "field"):
            if k in axes:
                contribs.append((axes[k], 1.0))
                sources.append(f"doorway.{k}")
    elif qualifier == "open":
        # look for attention clarity and emotion accessibility
        for k in ("attention", "emotion", "field"):
            if k in axes:
                contribs.append((axes[k], 1.0))
                sources.append(f"doorway.{k}")
    elif qualifier == "mobile":
        # look for attention and emotion, but weight less strongly
        for k in ("attention", "emotion"):
            if k in axes:
                contribs.append((axes[k], 1.0))
                sources.append(f"doorway.{k}")
    else:
        # generic fallback
        for k, v in axes.items():
            contribs.append((v, 0.5))
            sources.append(f"doorway.{k}")

    mean, _ = _weighted_mean(contribs)
    if mean is None:
        return AxisReading(None, 0.0, [], {})

    # remap to [0, 1] since K is "did the movement happen" not directionality
    # a negative mean means the movement went the wrong direction, but the
    # magnitude of that is meaningful
    k_value = max(0.0, min(1.0, (mean + 1.0) / 2.0))
    conf = min(1.0, 0.3 + 0.2 * len(contribs))
    return AxisReading(
        value=k_value, confidence=conf, sources=sources,
        detail={"qualifier": qualifier,
                "note": "using gravity-qualifier proxy; per-trajectory K definitions pending"},
    )


def _extract_X(
    session: Dict[str, Any],
    reflections: List[Dict[str, Any]],
    congruence_partial: Dict[str, AxisReading],
) -> AxisReading:
    """Mismatch: do channels disagree.

    Without sensors, the mismatch signal is limited to within-phenomenology
    disagreement — e.g., high embodiment paired with low integration,
    or high regulation with low agency. That last one is the sedation-drift
    precursor (spec §7.4).

    Returns [0, 1] where 0 = channels agree, 1 = strong disagreement.
    """
    R = congruence_partial.get("R")
    E = congruence_partial.get("E")
    I = congruence_partial.get("I")

    # signature 1: settling (high R and E) with low integration (agency down)
    # this is the sedation drift precursor
    drift = 0.0
    if R and E and I and R.value is not None and I.value is not None:
        if R.value > 0.3 and I.value < -0.1:
            drift = min(1.0, R.value - I.value)

    # signature 2: high mobility paired with fragmentation (attention scattered
    # not integrated) — this is agitation reading as movement
    M = congruence_partial.get("M")
    scatter = 0.0
    if M and I and M.value is not None and I.value is not None:
        if M.value > 0.4 and I.value < -0.2:
            scatter = min(1.0, M.value - I.value - 0.4)

    x_value = max(drift, scatter)
    conf = 0.4 if (R and R.value is not None and I and I.value is not None) else 0.1

    detail = {}
    if drift > 0.2:
        detail["drift_signature"] = round(drift, 3)
    if scatter > 0.2:
        detail["scatter_signature"] = round(scatter, 3)

    return AxisReading(x_value, conf, ["computed"], detail)


def _extract_P(
    session: Dict[str, Any],
    reflections: List[Dict[str, Any]],
    ledger: Optional[Dict[str, float]] = None,
) -> AxisReading:
    """Persistence: does organization remain after the anchor.

    Computed only when a delayed reflection (tier ≥ 2) exists. `ledger`
    optionally supplies a pre-session baseline; without it we compare tier 2+
    against tier 1 directly, which tells us if the state held or dissipated.

    P is deliberately overweighted in the objective function (v2 §4.6),
    but we don't do that weighting here — that's the Steward's job. Here
    we just report the axis honestly."""
    tier1 = next((r for r in reflections if r.get("tier") == 1), None)
    delayed = [r for r in reflections if r.get("tier", 0) >= 2]
    if not tier1 or not delayed:
        return AxisReading(None, 0.0, [], {"note": "no delayed reflection yet"})

    # take the most recent delayed
    latest = max(delayed, key=lambda r: r.get("captured_at", 0))

    axes1 = tier1.get("payload", {}).get("axes", {})
    axes2 = latest.get("payload", {}).get("axes", {})

    # per-axis: did the state persist?
    contribs: List[Tuple[float, float]] = []
    for k in set(axes1) & set(axes2):
        v1, v2 = axes1[k], axes2[k]
        # if tier1 was positive and tier2 still positive, that's persistence
        # if tier1 was positive and tier2 is now negative, that's dissipation
        # scale: how much of the direction remained
        if abs(v1) < 0.1:
            continue  # no signal to persist
        persist = v2 / v1 if v1 != 0 else 0
        # clip: perfect retention = 1, dissipation to zero = 0, reversal = negative
        persist = max(-1.0, min(1.0, persist))
        contribs.append((persist, abs(v1)))  # weight by tier 1 magnitude

    mean, total_w = _weighted_mean(contribs)
    if mean is None:
        return AxisReading(None, 0.1, [], {"note": "insufficient overlap"})

    delay_hours = (latest.get("captured_at", 0) - tier1.get("captured_at", 0)) / 3600.0
    return AxisReading(
        value=mean, confidence=min(1.0, 0.3 + 0.1 * len(contribs)),
        sources=[f"tier1", f"tier{latest.get('tier')}"],
        detail={"delay_hours": round(delay_hours, 2),
                "axes_compared": len(contribs)},
    )


# ─────────────────────────────────────────────────────────────────────────
# Top-level: compute the whole vector
# ─────────────────────────────────────────────────────────────────────────

def compute_vector(
    session: Dict[str, Any],
    reflections: List[Dict[str, Any]],
    trajectory_config: Dict[str, Any],
) -> CongruenceVector:
    """Compute [R, M, E, I, K, X, P] from a session and its reflections.

    - session: the sessions table row as a dict
    - reflections: list of reflection dicts, each with .tier, .captured_at,
      .payload (with .axes and .note)
    - trajectory_config: the trajectory contract dict (from trajectories.json)
    """
    R = _extract_R(session, reflections)
    M = _extract_M(session, reflections)
    E = _extract_E(session, reflections)
    I = _extract_I(session, reflections)
    K = _extract_K(session, reflections, trajectory_config)

    partial = {"R": R, "M": M, "E": E, "I": I, "K": K}
    X = _extract_X(session, reflections, partial)
    P = _extract_P(session, reflections)

    return CongruenceVector(R=R, M=M, E=E, I=I, K=K, X=X, P=P)


# ─────────────────────────────────────────────────────────────────────────
# Convenience for the store
# ─────────────────────────────────────────────────────────────────────────

def vector_row(v: CongruenceVector, session_id: str,
               predicted: Optional[str] = None,
               reported: Optional[str] = None) -> Dict[str, Any]:
    """Flatten to the row shape the congruence_vectors table expects."""
    def val(a: AxisReading) -> Optional[float]:
        return a.value if a.value is not None else None
    return {
        "session_id": session_id,
        "R": val(v.R), "M": val(v.M), "E": val(v.E),
        "I": val(v.I), "K": val(v.K), "X": val(v.X), "P": val(v.P),
        "predicted": predicted, "reported": reported,
    }
