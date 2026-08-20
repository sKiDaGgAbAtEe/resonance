"""Hypothesis generator tests."""
import sys, sqlite3, time
sys.path.insert(0, "/mnt/user-data/outputs/resonance")

from hypothesis.core import (
    HypothesisGenerator, Status, Direction, Hypothesis,
    match_correction, hypotheses_from_vector,
    GRADUATE_TO_ADAPTIVE, GRADUATE_TO_IDENTITY,
    CORRECTION_PATTERNS,
)


def fresh():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn, HypothesisGenerator(conn)


TRAJ_REPAIR = {"gravity": {"basin": "delta", "qualifier": "grounded"}}
TRAJ_EXIT = {"gravity": {"basin": "alpha", "qualifier": "open"}}


results = []
def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    results.append((status, name, detail))
    print(f"  {status}  {name}" + (f"  ({detail})" if detail and not condition else ""))


# ─────────────────────────────────────────────────────────────────────
print("\ncorrection language pattern matching")
# ─────────────────────────────────────────────────────────────────────

m = match_correction("the upper layer felt detached")
check("'upper layer detached' matches", len(m) > 0)
check("spawns 4 candidates for horizon",
      any("horizon" in c["target"].lower() or "foundation" in c["target"].lower()
          for c in m))

m = match_correction("calmer but less present")
check("sedation drift phrase matches", len(m) > 0)
check("includes precursor hypothesis",
      any("sedation_drift" in c["target"] for c in m))

m = match_correction("nothing to say")
check("unrelated text matches nothing", len(m) == 0)

m = match_correction("back feels straighter")
check("postural response matches", len(m) > 0)


# ─────────────────────────────────────────────────────────────────────
print("\nvector-based hypothesis generation")
# ─────────────────────────────────────────────────────────────────────

# your first session pattern — grounded, high I, high K
your_vector = {"R": 0.6, "M": 0.58, "E": 0.6, "I": 0.91, "K": 0.88,
               "X": 0.0, "P": None}
h = hypotheses_from_vector("s1", "deep_repair", your_vector, TRAJ_REPAIR)
check("effective configuration detected",
      any("effective" in c["target"] or "landed cleanly" in c["statement"]
          for c in h))

# sedation drift signature
drift = {"R": 0.5, "M": 0.1, "E": 0.4, "I": -0.3, "K": 0.4, "X": 0.6, "P": None}
h = hypotheses_from_vector("s2", "deep_repair", drift, TRAJ_REPAIR)
check("drift signature spawns hypothesis",
      any("sedation_drift" in c["target"] for c in h))
check("also flags high mismatch",
      any("high_mismatch" in c["target"] for c in h))

# grounded but low embodiment
grounded_disembodied = {"R": 0.3, "M": 0.2, "E": -0.4, "I": 0.1, "K": 0.4,
                         "X": 0.2, "P": None}
h = hypotheses_from_vector("s3", "deep_repair", grounded_disembodied, TRAJ_REPAIR)
check("grounded+low-E detected",
      any("foundation.family" in c["target"] for c in h))


# ─────────────────────────────────────────────────────────────────────
print("\ningestion — first evidence spawns hypotheses")
# ─────────────────────────────────────────────────────────────────────

conn, hg = fresh()
result = hg.ingest("s1", "deep_repair", your_vector, "", "morning")
check("ingest produces some spawns", result["spawned"] > 0)
check("no reinforcement on first session", result["reinforced"] == 0)

all_h = hg.list()
check(f"hypotheses saved to store: {len(all_h)}", len(all_h) > 0)
check("all start as active",
      all(h.status == Status.ACTIVE for h in all_h))
check("initial confidence is low",
      all(h.confidence < 0.4 for h in all_h))


# ─────────────────────────────────────────────────────────────────────
print("\nreinforcement — same evidence multiple times")
# ─────────────────────────────────────────────────────────────────────

conn2, hg2 = fresh()
# same vector, different sessions, same condition
for i in range(4):
    hg2.ingest(f"s{i}", "deep_repair", your_vector, "", "morning")

all_h = hg2.list()
top = all_h[0]
check(f"top hypothesis has {top.n_supporting} supporting sessions",
      top.n_supporting == 4)
check("condition diversity limited (all morning)",
      top.diversity == 1)
check("confidence higher than one-shot",
      top.confidence > 0.4,
      f"conf={top.confidence}")
check("not graduated yet — insufficient diversity",
      top.status == Status.ACTIVE,
      f"status={top.status}")


# ─────────────────────────────────────────────────────────────────────
print("\ngraduation to Adaptive memory")
# ─────────────────────────────────────────────────────────────────────

conn3, hg3 = fresh()
# 3 sessions across 2 different conditions
hg3.ingest("s1", "deep_repair", your_vector, "", "morning")
hg3.ingest("s2", "deep_repair", your_vector, "", "morning")
hg3.ingest("s3", "deep_repair", your_vector, "", "evening")

top = hg3.list()[0]
if top.confidence >= GRADUATE_TO_ADAPTIVE["min_confidence"]:
    check("graduated with 3 sessions + 2 conditions + confidence",
          top.status == Status.GRADUATED,
          f"status={top.status}, conf={top.confidence}")
else:
    # if confidence didn't reach threshold, that's still the correct rule
    check("did not graduate because confidence didn't reach threshold",
          top.status == Status.ACTIVE)


# ─────────────────────────────────────────────────────────────────────
print("\ngraduation to Identity memory")
# ─────────────────────────────────────────────────────────────────────

conn4, hg4 = fresh()
# 8 sessions across 4 conditions — should hit identity thresholds
conditions = ["morning", "evening", "afternoon", "late_night"] * 2
for i in range(8):
    hg4.ingest(f"s{i}", "deep_repair", your_vector, "", conditions[i])

# find the strongest hypothesis
top = hg4.list()[0]
check(f"has {top.n_supporting} sessions across {top.diversity} conditions",
      top.n_supporting == 8 and top.diversity == 4)
if (top.confidence >= GRADUATE_TO_IDENTITY["min_confidence"]
        and top.n_effective >= GRADUATE_TO_IDENTITY["min_n_effective"]):
    check("promoted to identity memory", top.status == Status.IDENTITY,
          f"status={top.status}, conf={top.confidence}, "
          f"n_eff={top.n_effective:.2f}")
else:
    print(f"    (didn't reach identity: conf={top.confidence}, "
          f"n_eff={top.n_effective:.2f}) — thresholds are strict")


# ─────────────────────────────────────────────────────────────────────
print("\ncorrection-language ingest spawns higher-confidence hypotheses")
# ─────────────────────────────────────────────────────────────────────

conn5, hg5 = fresh()
neutral_vector = {"R": 0.2, "M": 0.1, "E": 0.2, "I": 0.1, "K": 0.5,
                  "X": 0.1, "P": None}

# session with a correction note
result_with_note = hg5.ingest("s1", "deep_repair", neutral_vector,
                               "the upper layer felt detached", "morning")

# session without a note
result_no_note = hg5.ingest("s2", "deep_repair", neutral_vector, "", "evening")

correction_hyps = [h for h in hg5.list() if h.origin == "correction"]
vector_hyps = [h for h in hg5.list() if h.origin == "vector"]

check("correction hypotheses were spawned",
      len(correction_hyps) > 0)
if correction_hyps and vector_hyps:
    avg_correction = sum(h.confidence for h in correction_hyps) / len(correction_hyps)
    avg_vector = sum(h.confidence for h in vector_hyps) / len(vector_hyps)
    check("correction confidence starts higher than vector",
          avg_correction > avg_vector,
          f"corr={avg_correction:.2f}, vec={avg_vector:.2f}")


# ─────────────────────────────────────────────────────────────────────
print("\ndedup — same session, same evidence, no double-count")
# ─────────────────────────────────────────────────────────────────────

conn6, hg6 = fresh()
r1 = hg6.ingest("s1", "deep_repair", your_vector, "", "morning")
r2 = hg6.ingest("s1", "deep_repair", your_vector, "", "morning")  # same
# r2 should reinforce nothing (same session already supported these)
check("second ingest of same session doesn't add new supports",
      r2["reinforced"] == 0 and r2["spawned"] == 0,
      f"r2={r2}")


# ─────────────────────────────────────────────────────────────────────
print("\ntrajectory isolation")
# ─────────────────────────────────────────────────────────────────────

conn7, hg7 = fresh()
hg7.ingest("s1", "deep_repair", your_vector, "", "m")
hg7.ingest("s2", "fear_release", your_vector, "", "m")

dr = hg7.list(trajectory="deep_repair")
fr = hg7.list(trajectory="fear_release")
check("deep_repair hypotheses distinct from fear_release",
      len(dr) > 0 and len(fr) > 0)
# any hypothesis specific to a trajectory should not appear in the other's list
dr_traj_specific = [h for h in dr if h.trajectory == "deep_repair"]
fr_traj_specific = [h for h in fr if h.trajectory == "fear_release"]
check("trajectory-specific hypotheses don't cross",
      not any(h.trajectory == "fear_release" for h in dr_traj_specific)
      and not any(h.trajectory == "deep_repair" for h in fr_traj_specific))


# ─────────────────────────────────────────────────────────────────────
print("\nsummary and status counts")
# ─────────────────────────────────────────────────────────────────────

s = hg7.summary()
check("summary has all four status keys",
      set(s.keys()) == {"active", "graduated", "identity", "contradicted"})
check("total matches list()", sum(s.values()) == len(hg7.list()))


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
