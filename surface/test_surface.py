"""Response surface tests."""
import sys, time, sqlite3, json
sys.path.insert(0, "/mnt/user-data/outputs/resonance")

from surface.core import (
    ResponseSurface, SessionObservation, ConditionVector,
    condition_from_session, observation_from_session_and_vector,
    LAMBDA, SIMILARITY_KAPPA,
)


def fresh_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def make_obs(sid, traj, when, axes=None, condition=None):
    axes = axes or {}
    condition = condition or ConditionVector(
        hour_of_day=10, day_of_week=0, duration_sec=900, policy="none"
    )
    return SessionObservation(
        session_id=sid, trajectory=traj, at=when, condition=condition,
        R=axes.get("R"), M=axes.get("M"), E=axes.get("E"),
        I=axes.get("I"), K=axes.get("K"), X=axes.get("X"),
        P=axes.get("P"),
    )


results = []
def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    results.append((status, name, detail))
    print(f"  {status}  {name}" + (f"  ({detail})" if detail and not condition else ""))


# ─────────────────────────────────────────────────────────────────────
print("\ningesting first observation")
# ─────────────────────────────────────────────────────────────────────

conn = fresh_conn()
s = ResponseSurface(conn)

r = s.ingest(make_obs("s1", "deep_repair", time.time(),
                       axes={"R": 0.6, "E": 0.6, "I": 0.55, "K": 0.78}))
check("first ingest succeeds", r["ingested"])
check("first obs gets full weight (discount=1.0)",
      r["similarity_discount"] == 1.0)

p = s.profile("deep_repair")
check("R present after ingest",
      "R" in p.axes and p.axes["R"]["session"].ewma == 0.6)
check("all three timescales seeded",
      set(p.axes["R"].keys()) == {"session", "adaptive", "identity"})


# ─────────────────────────────────────────────────────────────────────
print("\nrepeat ingest is a no-op")
# ─────────────────────────────────────────────────────────────────────

r = s.ingest(make_obs("s1", "deep_repair", time.time(), axes={"R": 0.9}))
check("dedupe by session_id", not r["ingested"])
p = s.profile("deep_repair")
check("R unchanged after dedupe", p.axes["R"]["session"].ewma == 0.6)


# ─────────────────────────────────────────────────────────────────────
print("\ntimescale behavior — session moves fast, identity slow")
# ─────────────────────────────────────────────────────────────────────

# add a second observation with a very different value at a different time
conn2 = fresh_conn()
s2 = ResponseSurface(conn2)

s2.ingest(make_obs("a1", "deep_repair", 1000.0, axes={"R": 0.2},
                    condition=ConditionVector(hour_of_day=10, day_of_week=0,
                                              duration_sec=900, policy="a")))
s2.ingest(make_obs("a2", "deep_repair", 2000.0, axes={"R": 0.8},
                    condition=ConditionVector(hour_of_day=18, day_of_week=3,
                                              duration_sec=1200, policy="b")))

p = s2.profile("deep_repair")
session_r = p.axes["R"]["session"].ewma
identity_r = p.axes["R"]["identity"].ewma
check(f"session R shifted meaningfully toward 0.8 (fast)",
      session_r > 0.35, f"got {session_r:.3f}")
check(f"identity R barely moved from 0.2 (slow)",
      identity_r < 0.3, f"got {identity_r:.3f}")
check(f"session > identity when new value > old",
      session_r > identity_r)


# ─────────────────────────────────────────────────────────────────────
print("\neffective sample size — repeats count less")
# ─────────────────────────────────────────────────────────────────────

conn3 = fresh_conn()
s3 = ResponseSurface(conn3)

# ingest three near-identical sessions
same_cond = ConditionVector(hour_of_day=21, day_of_week=1,
                             duration_sec=900, policy="hermetic")
for i in range(3):
    s3.ingest(make_obs(f"same{i}", "fear_release", 1000.0 + i,
                       axes={"R": 0.5},
                       condition=same_cond))

n_similar = s3.profile("fear_release").axes["R"]["adaptive"].n_effective
n_raw = s3.profile("fear_release").axes["R"]["adaptive"].n_raw
check(f"three near-identical: n_raw=3, n_eff < 3",
      n_raw == 3 and n_similar < 2.5,
      f"n_raw={n_raw} n_eff={n_similar:.2f}")

# ingest three diverse sessions
conn4 = fresh_conn()
s4 = ResponseSurface(conn4)
diverse = [
    ConditionVector(hour_of_day=8, day_of_week=1, duration_sec=600, policy="pythag"),
    ConditionVector(hour_of_day=14, day_of_week=3, duration_sec=1500, policy="hermetic"),
    ConditionVector(hour_of_day=22, day_of_week=5, duration_sec=900, policy="vedic"),
]
for i, c in enumerate(diverse):
    s4.ingest(make_obs(f"div{i}", "fear_release", 1000.0 + i,
                       axes={"R": 0.5}, condition=c))

n_diverse = s4.profile("fear_release").axes["R"]["adaptive"].n_effective
check(f"three diverse: n_eff higher than near-identical",
      n_diverse > n_similar,
      f"diverse n_eff={n_diverse:.2f}, similar n_eff={n_similar:.2f}")


# ─────────────────────────────────────────────────────────────────────
print("\nconfidence tracks effective n, not raw n")
# ─────────────────────────────────────────────────────────────────────

sum_same = s3.profile("fear_release").axes["R"]["adaptive"]
sum_diverse = s4.profile("fear_release").axes["R"]["adaptive"]
check("same n_raw=3 but different confidence",
      sum_same.n_raw == sum_diverse.n_raw == 3
      and sum_diverse.confidence > sum_same.confidence,
      f"same conf={sum_same.confidence:.2f}, "
      f"diverse conf={sum_diverse.confidence:.2f}")


# ─────────────────────────────────────────────────────────────────────
print("\ntrajectory isolation — one trajectory doesn't contaminate another")
# ─────────────────────────────────────────────────────────────────────

conn5 = fresh_conn()
s5 = ResponseSurface(conn5)
s5.ingest(make_obs("dr", "deep_repair", 1000.0, axes={"R": 0.9}))
s5.ingest(make_obs("fr", "fear_release", 2000.0, axes={"R": -0.5}))

pr = s5.profile("deep_repair").axes["R"]["session"].ewma
pf = s5.profile("fear_release").axes["R"]["session"].ewma
check("deep_repair unaffected by fear_release",
      pr == 0.9 and pf == -0.5,
      f"dr={pr}, fr={pf}")


# ─────────────────────────────────────────────────────────────────────
print("\nvariance and std")
# ─────────────────────────────────────────────────────────────────────

conn6 = fresh_conn()
s6 = ResponseSurface(conn6)
for i, v in enumerate([0.4, 0.5, 0.6, 0.5, 0.4]):
    s6.ingest(make_obs(f"v{i}", "deep_repair", 1000 + i * 100,
                       axes={"R": v},
                       condition=ConditionVector(
                           hour_of_day=i*4 % 24, day_of_week=i % 7,
                           duration_sec=600 + i*100, policy=f"p{i}"
                       )))

summary = s6.profile("deep_repair").axes["R"]["adaptive"]
check("variance computed after multiple obs",
      summary.variance is not None and summary.variance >= 0,
      f"var={summary.variance}")
check("std ~= sqrt(variance)",
      summary.std is not None and abs(summary.std ** 2 - summary.variance) < 1e-9)


# ─────────────────────────────────────────────────────────────────────
print("\nmissing axes handled gracefully")
# ─────────────────────────────────────────────────────────────────────

conn7 = fresh_conn()
s7 = ResponseSurface(conn7)
# session with only some axes
s7.ingest(make_obs("partial", "deep_repair", 1000.0,
                    axes={"R": 0.5, "E": 0.4}))   # no M/I/K/X/P
p = s7.profile("deep_repair")
check("partial axes: R and E stored",
      "R" in p.axes and "E" in p.axes)
check("partial axes: missing axes not created",
      "M" not in p.axes and "K" not in p.axes)


# ─────────────────────────────────────────────────────────────────────
print("\nsummary_json is UI-ready")
# ─────────────────────────────────────────────────────────────────────

j = s6.summary_json()
check("summary is a dict", isinstance(j, dict))
check("deep_repair key present", "deep_repair" in j)
check("R subkey present", "R" in j["deep_repair"])
check("all three timescales present",
      set(j["deep_repair"]["R"].keys()) == {"session", "adaptive", "identity"})
check("each has n_raw, n_effective, confidence",
      all(k in j["deep_repair"]["R"]["session"]
          for k in ("n_raw", "n_effective", "confidence")))


# ─────────────────────────────────────────────────────────────────────
print("\nyour real session — Deep Repair, felt calm and crisp")
# ─────────────────────────────────────────────────────────────────────

conn_real = fresh_conn()
s_real = ResponseSurface(conn_real)
r = s_real.ingest(make_obs("first_ever", "deep_repair", time.time(),
                            axes={"R": 0.6, "E": 0.6, "I": 0.55,
                                  "K": 0.78, "X": 0.0}))
check("first-ever session ingests cleanly", r["ingested"])

p = s_real.profile("deep_repair")
check("R baseline at first session value",
      p.axes["R"]["session"].ewma == 0.6)
check("confidence still low with n=1",
      p.axes["R"]["adaptive"].confidence < 0.15,
      f"conf={p.axes['R']['adaptive'].confidence}")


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
