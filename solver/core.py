"""
Field Solver — domain-independent constraint satisfaction engine.

Contains NO knowledge of frequency, sound, or acoustics. Operates on:
  - families      : sets of candidate values related by a transform
  - relations     : pairwise quantities computed between candidates
  - weights       : role amplitudes varying over shape segments
  - constraints   : predicates over the above

Swap the KnowledgeModule and the same engine solves for light, temperature,
tactile stimulation, or anything else expressible as families + relations.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from itertools import product
from typing import Any, Dict, List, Optional, Tuple
import json
import math

ROLES = ("foundation", "catalyst", "horizon")

SEVERITY = {
    "fatal": 0,
    "unsafe": 1,
    "incoherent": 2,
    "suboptimal": 3,
    "style": 4,
}


# ─────────────────────────────────────────────────────────────────────────────
# Knowledge module
# ─────────────────────────────────────────────────────────────────────────────

class KnowledgeModule:
    """Wraps a knowledge JSON. The only place domain facts live."""

    def __init__(self, path: str):
        with open(path) as f:
            self.k = json.load(f)
        self.ident = self.k["identity"]
        self.bands = self.k["bands"]
        self.families = self.k["families"]
        self._inherited = self._derive_inherited()

    def _derive_inherited(self) -> Dict[float, int]:
        """Differences recurring across >= min_pairs family pairs are artifacts
        of how the family set was constructed, not design decisions. They carry
        no distinguishing information because they appear library-wide."""
        cfgk = self.k.get("inherited_difference", {})
        if not cfgk.get("enabled", True):
            return {}
        min_pairs = cfgk.get("min_pairs", 3)
        tol = cfgk.get("tolerance", 0.5)
        noms = sorted(f["nominal"] for f in self.families.values())
        counts: Dict[float, int] = {}
        for i in range(len(noms)):
            for j in range(i + 1, len(noms)):
                d = round(noms[j] - noms[i], 3)
                for key in list(counts):
                    if abs(key - d) <= tol:
                        counts[key] += 1
                        break
                else:
                    counts[d] = 1
        return {d: c for d, c in counts.items() if c >= min_pairs}

    def inherited_match(self, diff: float) -> Optional[Tuple[float, int]]:
        """Does this difference descend from an inherited one by octave scaling?
        Returns (source_difference, pair_count) or None."""
        if diff <= 0:
            return None
        tol = self.k.get("inherited_difference", {}).get("tolerance", 0.5)
        for src, cnt in self._inherited.items():
            n = 0
            v = src
            while v >= diff - tol and n <= 8:
                if abs(v - diff) <= tol * max(1.0, v / src):
                    return (src, cnt)
                v /= 2.0
                n += 1
        return None

    # -- identity ------------------------------------------------------------

    def candidates(self, family_key: str) -> List[float]:
        """All transform-members of a family inside the working range."""
        nominal = self.families[family_key]["nominal"]
        ratio = self.ident["transform_ratio"]
        lo, hi = self.ident["working_range"]
        out, n = [], -12
        while n <= 12:
            v = nominal * (ratio ** n)
            if lo <= v <= hi:
                out.append(round(v, 4))
            n += 1
        return sorted(out)

    @property
    def budget(self) -> float:
        return self.ident["neighborhood_budget"]

    # -- relations -----------------------------------------------------------

    @staticmethod
    def difference(a: float, b: float) -> float:
        return abs(b - a)

    @staticmethod
    def ratio(a: float, b: float) -> float:
        lo, hi = (a, b) if a <= b else (b, a)
        return hi / lo

    def band(self, diff: float) -> str:
        for b in self.bands:
            if b["lo"] <= diff < b["hi"]:
                return b["name"]
        return self.bands[-1]["name"]

    def band_range(self, name: str) -> Tuple[float, float]:
        for b in self.bands:
            if b["name"] == name:
                return b["lo"], b["hi"]
        raise KeyError(name)

    @staticmethod
    def octave_reduce(r: float) -> Tuple[float, int]:
        span = 0
        while r >= 2.0 - 1e-9:
            r /= 2.0
            span += 1
        return r, span

    def ratio_error(self, r: float) -> Tuple[float, Tuple[int, int], int]:
        """Octave-reduced match. A 6:1 is a fifth spanning two octaves."""
        if self.k.get("octave_reduce_ratios", True):
            rr, span = self.octave_reduce(r)
        else:
            rr, span = r, 0
        best, best_t = 1e9, (0, 0)
        for p, q in self.k["ratio_targets"]:
            e = abs(rr - p / q)
            if e < best:
                best, best_t = e, (p, q)
        return best, best_t, span

    def stage_match(self, family_key: str, role: str) -> float:
        want = self.k["role_stages"][role]
        return self.families[family_key].get("stages", {}).get(want, 0.0)

    def family_confidence(self, family_key: str) -> float:
        return self.families[family_key].get("confidence", 0.5)


# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Assignment:
    role: str
    family: str
    value: float
    deviation: float = 0.0     # fractional detune from nearest transform member

    @property
    def label(self) -> str:
        d = f" ({self.deviation*100:+.1f}%)" if abs(self.deviation) > 1e-9 else ""
        return f"{self.family} family @ {self.value:.2f}{d}"


@dataclass
class Config:
    assignments: Dict[str, Assignment]
    rejections: List[Tuple[str, str]] = field(default_factory=list)   # (severity, code)
    scores: Dict[str, float] = field(default_factory=dict)
    detail: Dict[str, Any] = field(default_factory=dict)

    def v(self, role: str) -> float:
        return self.assignments[role].value

    @property
    def worst_severity(self) -> Optional[str]:
        if not self.rejections:
            return None
        return min((s for s, _ in self.rejections), key=lambda s: SEVERITY[s])

    @property
    def renderable(self) -> bool:
        w = self.worst_severity
        return w is None or SEVERITY[w] >= SEVERITY["suboptimal"]


# ─────────────────────────────────────────────────────────────────────────────
# Solver
# ─────────────────────────────────────────────────────────────────────────────

class FieldSolver:
    def __init__(self, km: KnowledgeModule, shapes: Dict[str, Any]):
        self.km = km
        self.shapes = shapes

    # -- enumeration ---------------------------------------------------------

    def enumerate(self, traj: Dict[str, Any]) -> List[Config]:
        km = self.km
        roles = traj["roles"]
        cand = {r: km.candidates(roles[r]["family"]) for r in ROLES}

        out: List[Config] = []
        for f, c, h in product(cand["foundation"], cand["catalyst"], cand["horizon"]):
            # role stratification: foundation lowest, horizon highest
            if not (f < c < h):
                continue
            base = {
                "foundation": Assignment("foundation", roles["foundation"]["family"], f),
                "catalyst":   Assignment("catalyst",   roles["catalyst"]["family"],   c),
                "horizon":    Assignment("horizon",    roles["horizon"]["family"],    h),
            }
            out.append(Config(assignments=dict(base)))

            # targeted detune: try to land assigned-tension pairs inside their band
            for at in traj.get("tension_budget", {}).get("assigned_tension", []):
                tuned = self._detune_to_band(base, at["pair"], at["band"])
                if tuned:
                    out.append(tuned)

            # targeted detune: try to land any pair inside gravity's basin
            g = traj["gravity"]["basin"]
            for pair in (("foundation", "catalyst"),
                         ("catalyst", "horizon"),
                         ("foundation", "horizon")):
                tuned = self._detune_to_band(base, list(pair), g)
                if tuned:
                    out.append(tuned)
        return out

    def _detune_to_band(self, base: Dict[str, Assignment],
                        pair: List[str], band: str) -> Optional[Config]:
        """Move the upper member of `pair` so the difference lands mid-band."""
        km = self.km
        try:
            lo, hi = km.band_range(band)
        except KeyError:
            return None
        a, b = pair
        va, vb = base[a].value, base[b].value
        low, high_role = (a, b) if va < vb else (b, a)
        v_low = base[low].value
        v_high = base[high_role].value
        # scan the band for any achievable target inside the detune budget,
        # preferring the one requiring the smallest deviation
        best = None
        steps = 40
        for i in range(steps + 1):
            target = lo + (hi - lo) * (i / steps)
            if target <= 0:
                continue
            desired = v_low + target
            dev = desired / v_high - 1.0
            if abs(dev) > km.budget:
                continue
            if best is None or abs(dev) < abs(best[1]):
                best = (desired, dev)
        if best is None:
            return None
        desired, dev = best
        new = {k: Assignment(v.role, v.family, v.value, v.deviation)
               for k, v in base.items()}
        new[high_role] = Assignment(high_role, base[high_role].family,
                                    round(desired, 4), round(dev, 6))
        # re-check stratification after detune
        if not (new["foundation"].value < new["catalyst"].value < new["horizon"].value):
            return None
        return Config(assignments=new)

    # -- scoring -------------------------------------------------------------

    def score(self, cfg: Config, traj: Dict[str, Any]) -> Config:
        km = self.km
        shape = self.shapes[traj["shape"]]
        tb = traj.get("tension_budget", {})
        pairs = [("foundation", "catalyst"), ("catalyst", "horizon"),
                 ("foundation", "horizon")]

        # --- relations
        rel = {}
        for a, b in pairs:
            d = km.difference(cfg.v(a), cfg.v(b))
            r = km.ratio(cfg.v(a), cfg.v(b))
            eps, tgt, span = km.ratio_error(r)
            rel[(a, b)] = {
                "diff": d, "band": km.band(d), "ratio": r,
                "eps": eps, "target": tgt, "span": span,
                "ratio_scored": d >= km.k["ratio_suppression_below"],
            }
        cfg.detail["relations"] = rel

        # --- C_s  semantic direction
        cs = sum(km.stage_match(traj["roles"][r]["family"], r) for r in ROLES) / 3.0
        cfg.scores["C_s"] = cs

        # --- C_r  ratio coherence (suppressed pairs excluded)
        scored = [v for v in rel.values() if v["ratio_scored"]]
        if scored:
            ceil = km.k["ratio_error_ceiling"]
            cr = sum(max(0.0, 1.0 - v["eps"] / ceil) for v in scored) / len(scored)
        else:
            cr = 1.0
        cfg.scores["C_r"] = cr

        # --- base role amplitudes from declared ranges (or trajectory override)
        ar = km.k["amplitude_ranges"]
        amp_base = traj.get("amplitudes") or {
            r: round(sum(ar[r]) / 2.0, 3) for r in ROLES
        }
        cfg.detail["amplitudes"] = amp_base

        # --- C_b  beat-purpose congruence, amplitude-weighted per segment
        assigned = {tuple(sorted(a["pair"])): a["band"]
                    for a in tb.get("assigned_tension", [])}
        forbidden = set(tb.get("forbidden_bands", []))
        activating = {"attention", "beta_high", "gamma"}

        total_w, good_w, X_beat = 0.0, 0.0, 0.0
        for seg in shape["segments"]:
            if seg["F"] == seg["C"] == seg["H"] == 0:
                continue
            amps = {r: amp_base[r] * seg[k]
                    for r, k in zip(ROLES, ("F", "C", "H"))}
            for (a, b), v in rel.items():
                B = amps[a] * amps[b] * seg["p"]
                if B <= 0:
                    continue
                total_w += B
                band = v["band"]
                key = tuple(sorted((a, b)))
                inh = km.inherited_match(v["diff"])
                doing_work = (key in assigned and assigned[key] == band) or \
                             band == traj["gravity"]["basin"]
                if inh and not doing_work:
                    src, cnt = inh
                    scale = km.k.get("inherited_difference", {}).get("penalty", 1.2)
                    X_beat += B * scale * min(1.0, cnt / 6.0)
                    v.setdefault("flags", []).append(f"inherited {src:g}Hz x{cnt}")
                    continue
                if band in forbidden:
                    X_beat += B * 2.0
                elif key in assigned and assigned[key] == band:
                    good_w += B * 1.0
                elif band == traj["gravity"]["basin"]:
                    good_w += B * 1.0
                elif band in ("interval", "drift"):
                    good_w += B * 0.6           # neutral: not a slow pulse
                elif band in activating:
                    X_beat += B * 1.0           # unassigned activation
                else:
                    good_w += B * 0.5
        cfg.scores["C_b"] = (good_w / total_w) if total_w else 0.0
        cfg.detail["X_beat"] = (X_beat / total_w) if total_w else 0.0

        # --- C_a  amplitude-role coherence: in declared ranges and ordered
        ca = 1.0
        for r in ROLES:
            lo_a, hi_a = ar[r]
            if not (lo_a <= amp_base[r] <= hi_a):
                ca -= 0.3
        if not (amp_base["foundation"] > amp_base["catalyst"] > amp_base["horizon"]):
            ca -= 0.4
            cfg.rejections.append(("incoherent", "EQUAL_AUTHORITY"))
        cfg.scores["C_a"] = max(0.0, ca)

        # --- C_t  temporal-sequence coherence
        segs = shape["segments"]
        last_sounding = None
        for s in segs:
            if s["F"] or s["C"] or s["H"]:
                last_sounding = s
        ct = 1.0
        ic = traj.get("integration_criteria", {})
        if ic.get("catalyst_withdrawal") == "required" and last_sounding["C"] > 0:
            ct -= 0.5
            cfg.rejections.append(("incoherent", "NO_CATALYST_EXIT"))
        if not any(s["F"] == s["C"] == s["H"] == 0 for s in segs):
            ct -= 0.3
        cfg.scores["C_t"] = max(0.0, ct)

        # --- gravity landing
        basin = traj["gravity"]["basin"]
        amps = {r: amp_base[r] * last_sounding[k]
                for r, k in zip(ROLES, ("F", "C", "H"))}
        dom, dom_B = None, 0.0
        for (a, b), v in rel.items():
            B = amps[a] * amps[b]
            if B > dom_B:
                dom, dom_B = v["band"], B
        cfg.detail["landing_band"] = dom
        cfg.detail["landing_native"] = (dom == basin)
        # any pair landing in the basin at all counts partially
        in_basin = any(v["band"] == basin for v in rel.values())
        if dom == basin:
            cfg.scores["C_g"] = 1.0
        elif in_basin:
            cfg.scores["C_g"] = 0.6
        else:
            cfg.scores["C_g"] = 0.25          # reachable only via mechanism
        if dom != basin:
            lo, hi = km.band_range(basin)
            cfg.detail["landing_requires_mechanism"] = round((lo + hi) / 2.0, 2)

        # --- playback profile: stimulus validity
        pb = traj.get("_playback")
        if pb:
            band = pb.get("usable_band", {})
            lo_p, hi_p = band.get("low_hz", 0.0), band.get("high_hz", 1e9)
            mod = cfg.detail.get("landing_requires_mechanism") or 0.0
            worst = None
            for r in ROLES:
                v = cfg.v(r)
                # sidebands from any modulation applied to this role
                for f_ in (v, v - mod, v + mod) if mod else (v,):
                    if f_ <= 0:
                        continue
                    if f_ < lo_p or f_ > hi_p:
                        worst = ("fatal", "PLAYBACK_OUT_OF_RANGE")
                    elif f_ < lo_p * 1.15 or f_ > hi_p * 0.87:
                        worst = worst or ("suboptimal", "PLAYBACK_LEVEL_INSUFFICIENT")
            if worst:
                cfg.rejections.append(worst)
            if pb.get("distortion_status", "unknown") == "unknown" and \
               min(cfg.v(r) for r in ROLES) < lo_p * 1.5:
                cfg.rejections.append(("suboptimal", "PLAYBACK_DISTORTION_UNKNOWN"))
            if traj.get("mechanism_hint") == "binaural" and not pb.get("verified_stereo"):
                cfg.rejections.append(("incoherent", "STEREO_PATH_UNVERIFIED"))

        # --- register fit (playback reality)
        reg = km.k.get("role_registers", {})
        creg, off = 1.0, []
        for r in ROLES:
            if r not in reg:
                continue
            lo_r, hi_r = reg[r]
            v = cfg.v(r)
            if v < lo_r:
                creg -= min(0.5, (lo_r - v) / lo_r); off.append(f"{r} low")
            elif v > hi_r:
                creg -= min(0.5, (v - hi_r) / hi_r); off.append(f"{r} high")
        cfg.scores["C_reg"] = max(0.0, creg)
        if off:
            cfg.detail["register"] = ", ".join(off)

        # --- grounding floor
        gr = traj.get("grounding_requirement", {})
        floor = gr.get("foundation_floor", 0.0)
        sounding = [s for s in segs if s["F"] or s["C"] or s["H"]]
        if sounding and min(s["F"] for s in sounding) < floor:
            cfg.rejections.append(("unsafe", "GROUNDING_FLOOR"))

        # --- spectral / field type
        min_ratio = min(v["ratio"] for v in rel.values())
        min_diff = min(v["diff"] for v in rel.values())
        if min_diff <= km.k["spacing"]["fused_max_hz"]:
            ftype = "transitional" if max(v["diff"] for v in rel.values()) > 50 else "fused"
        elif min_ratio >= km.k["spacing"]["layered_min_ratio"]:
            ftype = "layered"
        else:
            ftype = "transitional"
        cfg.detail["field_type"] = ftype
        declared = traj.get("field_type")
        if declared and declared != ftype:
            cfg.rejections.append(("suboptimal", "FIELD_TYPE_MISMATCH"))
        elif not declared and ftype == "fused":
            # F/C/H implies role stratification; a fully fused field cannot
            # express it (spec v2 5.8)
            cfg.rejections.append(("incoherent", "FIELD_TYPE_MISMATCH"))

        # --- ratio ceiling
        for (a, b), v in rel.items():
            if v["ratio_scored"] and v["eps"] > tb.get("ratio_error_max", 0.06):
                cfg.rejections.append(("suboptimal", "HIGH_RATIO_ERROR"))
                break

        # --- identity void
        for r in ROLES:
            if abs(cfg.assignments[r].deviation) > km.budget + 1e-9:
                cfg.rejections.append(("fatal", "IDENTITY_VOID"))

        # --- unassigned tension penalty
        X = cfg.detail["X_beat"]
        if X > 0.35:
            cfg.rejections.append(("incoherent", "UNASSIGNED_TENSION"))

        # --- composite
        w = dict({"C_s": 0.10, "C_r": 0.10, "C_b": 0.26, "C_a": 0.07,
                  "C_t": 0.13, "C_g": 0.20, "C_reg": 0.14, "X": 0.30},
                 **traj.get("weights", {}))
        comps = ("C_s", "C_r", "C_b", "C_a", "C_t", "C_g", "C_reg")
        num = sum(w[k] for k in comps)
        C = sum(w[k] * cfg.scores[k] for k in comps) / num
        C -= w["X"] * X
        cfg.scores["C_triad"] = round(max(0.0, min(1.0, C)), 4)

        # --- confidence: min over knowledge and solver quality
        kconf = min(km.family_confidence(traj["roles"][r]["family"]) for r in ROLES)
        sconf = cfg.scores["C_triad"]
        if any(s in ("suboptimal",) for s, _ in cfg.rejections):
            sconf *= 0.9
        cfg.detail["confidence"] = {
            "knowledge": round(kconf, 2),
            "solver": round(sconf, 2),
            "prediction": round(min(kconf, sconf), 2),
            "limiter": "knowledge" if kconf <= sconf else "solver",
        }
        return cfg

    # -- top level -----------------------------------------------------------

    def solve(self, traj: Dict[str, Any], top: int = 3) -> List[Config]:
        cfgs = [self.score(c, traj) for c in self.enumerate(traj)]
        ok = [c for c in cfgs if c.renderable]
        ok.sort(key=lambda c: c.scores["C_triad"], reverse=True)
        # de-duplicate identical value triples
        seen, uniq = set(), []
        for c in ok:
            key = tuple(round(c.v(r), 3) for r in ROLES)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)
        return uniq[:top]
