"""Congruence vector tests."""
import sys, time
sys.path.insert(0, "/mnt/user-data/outputs/resonance")

from vector.core import (
    compute_vector, AxisReading, CongruenceVector, vector_row,
    _extract_R, _extract_M, _extract_E, _extract_I, _extract_K,
    _extract_X, _extract_P,
)


def make_reflection(tier: int, axes: dict, note: str = "", captured_at=None):
    return {
        "tier": tier,
        "captured_at": captured_at if captured_at else time.time(),
        "payload": {"axes": axes, "note": note},
    }


TRAJ_REPAIR = {"gravity": {"basin": "delta", "qualifier": "grounded"}}
TRAJ_EXIT = {"gravity": {"basin": "alpha", "qualifier": "open"}}
TRAJ_FOCUS = {"gravity": {"basin": "alpha", "qualifier": "mobile"}}


results = []
def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    results.append((status, name, detail))
    print(f"  {status}  {name}" + (f"  ({detail})" if detail and not condition else ""))


# ─────────────────────────────────────────────────────────────────────
print("\nempty reflections -> None with zero confidence")
# ─────────────────────────────────────────────────────────────────────

v = compute_vector({}, [], TRAJ_REPAIR)
check("R none, conf 0", v.R.value is None and v.R.confidence == 0.0)
check("M none, conf 0", v.M.value is None and v.M.confidence == 0.0)
check("E none, conf 0", v.E.value is None and v.E.confidence == 0.0)
check("I none, conf 0", v.I.value is None and v.I.confidence == 0.0)
check("K none, conf 0", v.K.value is None and v.K.confidence == 0.0)
check("P none, no delayed", v.P.value is None)


# ─────────────────────────────────────────────────────────────────────
print("\nyour first session — Deep Repair, felt calm and crisp")
# ─────────────────────────────────────────────────────────────────────

# simulate what you'd have entered
reflection = make_reflection(1, {
    "body": 0.6,       # expanded, air-crisp
    "attention": 0.5,  # clearer
    "emotion": 0.3,    # somewhat accessible
    "agency": 0.6,     # more myself, straighter back
    "field": 0.5,      # integrated
}, note="back feels straighter, air crisp")

v = compute_vector({}, [reflection], TRAJ_REPAIR)
check(f"R > 0 (body expanded)", v.R.value is not None and v.R.value > 0.3,
      f"got {v.R.value}")
check(f"E > 0 (embodied)", v.E.value is not None and v.E.value > 0.3,
      f"got {v.E.value}")
check(f"I > 0 (agency and field both up)", v.I.value is not None and v.I.value > 0.4,
      f"got {v.I.value}")
check(f"K high for grounded gravity", v.K.value is not None and v.K.value > 0.7,
      f"got {v.K.value}")
check(f"X low (channels agree)", v.X.value < 0.3,
      f"got {v.X.value}")
check(f"P none (no delayed reflection yet)", v.P.value is None)


# ─────────────────────────────────────────────────────────────────────
print("\nsedation drift signature — invariant 11 precursor")
# ─────────────────────────────────────────────────────────────────────

# high body relaxation, but agency dropped
drift_reflection = make_reflection(1, {
    "body": 0.6,       # very expanded (settling)
    "attention": 0.1,
    "emotion": 0.0,
    "agency": -0.4,    # LESS myself
    "field": -0.2,     # fragmenting
})

v = compute_vector({}, [drift_reflection], TRAJ_REPAIR)
check("R positive (settling detected)",
      v.R.value is not None and v.R.value > 0.3)
check("I negative (integration lost)",
      v.I.value is not None and v.I.value < 0)
check("X flags drift signature",
      v.X.value > 0.4,
      f"got X={v.X.value}, detail={v.X.detail}")
check("X detail names it",
      "drift_signature" in v.X.detail)


# ─────────────────────────────────────────────────────────────────────
print("\nchannel scatter — mobility with fragmentation")
# ─────────────────────────────────────────────────────────────────────

scatter = make_reflection(1, {
    "body": 0.0,
    "attention": 0.7,   # very clear
    "emotion": 0.6,     # accessible
    "agency": -0.3,
    "field": -0.5,      # fragmented
})

v = compute_vector({}, [scatter], TRAJ_EXIT)
check("M high", v.M.value > 0.4)
check("I negative", v.I.value < -0.3)
check("X flags scatter", v.X.value > 0.3,
      f"got X={v.X.value}, detail={v.X.detail}")


# ─────────────────────────────────────────────────────────────────────
print("\ntrajectory-aware K")
# ─────────────────────────────────────────────────────────────────────

# same reflection, different gravities -> different K
r = make_reflection(1, {
    "body": 0.6, "attention": -0.2, "emotion": -0.2,
    "agency": 0.5, "field": 0.4,
})
v_grounded = compute_vector({}, [r], TRAJ_REPAIR)   # gravity=grounded
v_open = compute_vector({}, [r], TRAJ_EXIT)          # gravity=open

check("K higher when gravity says grounded and body/agency are up",
      v_grounded.K.value > v_open.K.value,
      f"grounded K={v_grounded.K.value}, open K={v_open.K.value}")


# ─────────────────────────────────────────────────────────────────────
print("\npersistence — delayed reflection")
# ─────────────────────────────────────────────────────────────────────

t1_time = time.time() - 3600
t2_time = time.time()

tier1 = make_reflection(1, {
    "body": 0.6, "agency": 0.5, "field": 0.4,
}, captured_at=t1_time)
tier2 = make_reflection(2, {
    "body": 0.5, "agency": 0.4, "field": 0.4,   # mostly held
}, captured_at=t2_time)

v = compute_vector({}, [tier1, tier2], TRAJ_REPAIR)
check("P positive (state persisted)",
      v.P.value is not None and v.P.value > 0.7,
      f"got P={v.P.value}")

# state dissipated
tier2_gone = make_reflection(2, {
    "body": 0.1, "agency": 0.05, "field": 0.05,
}, captured_at=t2_time)
v2 = compute_vector({}, [tier1, tier2_gone], TRAJ_REPAIR)
check("P low (state dissipated)",
      v2.P.value is not None and v2.P.value < 0.3,
      f"got P={v2.P.value}")

# state reversed
tier2_flip = make_reflection(2, {
    "body": -0.4, "agency": -0.3, "field": -0.2,
}, captured_at=t2_time)
v3 = compute_vector({}, [tier1, tier2_flip], TRAJ_REPAIR)
check("P negative (state reversed)",
      v3.P.value is not None and v3.P.value < 0,
      f"got P={v3.P.value}")


# ─────────────────────────────────────────────────────────────────────
print("\nfail-soft on malformed input")
# ─────────────────────────────────────────────────────────────────────

# missing axes dict entirely
weird = {"tier": 1, "captured_at": time.time(), "payload": {}}
v = compute_vector({}, [weird], TRAJ_REPAIR)
check("no axes: all values None", all(getattr(v, ax).value is None
                                        for ax in ("R", "M", "E", "I", "K")))

# partial axes
partial = make_reflection(1, {"body": 0.5})  # only body
v = compute_vector({}, [partial], TRAJ_REPAIR)
check("partial axes: some values present",
      v.R.value is not None and v.E.value is not None)
check("partial axes: unrelated axes None",
      v.M.value is None,
      f"expected M=None, got {v.M.value}")


# ─────────────────────────────────────────────────────────────────────
print("\nvitals dict shape for guard")
# ─────────────────────────────────────────────────────────────────────

v = compute_vector({}, [reflection], TRAJ_REPAIR)
vitals = v.to_vitals_dict()
check("has R/M/E/I/K/X fields",
      all(k in vitals for k in ("R", "M", "E", "I", "K", "X")))
check("trend fields are None (no mid-session data)",
      all(vitals[k] is None for k in
          ("agency_trend", "embodiment_trend", "physiology_trend")))


# ─────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
passed = sum(1 for s, _, _ in results if s == "PASS")
failed = sum(1 for s, _, _ in results if s == "FAIL")
print(f"  {passed} passed, {failed} failed  ({len(results)} total)")
if failed:
    print("\n  FAILURES:")
    for status, name, detail in results:
        if status == "FAIL":
            print(f"    - {name}  {detail}")
    sys.exit(1)
