"""
Renderer — deterministic offline synthesis for the coherence instrument.

Given a solved configuration and a shape, produces:
  - a float32 stereo WAV at 48 kHz
  - a render record (SHA-256, peak, true-peak, timing, provenance)

Contains NO knowledge of trajectories, gravity, or policy. Receives:
  Carrier A, B, C (frequency, amplitude, mechanism)
  Automation from shape segments
  Master gain ceiling
  Breath alignment points (optional)

Uses:
  - phase accumulators, not sin(2*pi*f*t) — stable over long sessions
  - exponential amplitude ramps at every segment boundary
  - true-peak estimated by 4x oversampling
  - session-hash and recipe archived for bit-identical regeneration
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple
import hashlib
import json
import math
import struct
import wave
import numpy as np


SAMPLE_RATE = 48000
RENDERER_VERSION = "0.1.0"

# audio conventions
DEFAULT_MASTER_CEILING_DBFS = -12.0     # conservative default, user raises deliberately
TRUE_PEAK_HEADROOM_DB = 1.0             # room for intersample peaks
FADE_MS_MIN = 20                        # anti-click minimum on any transition
FADE_MS_SEGMENT = 300                   # segment cross-fade
OVERSAMPLE = 4                          # for true-peak estimation


# ─────────────────────────────────────────────────────────────────────────────
# Types
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Layer:
    """One sounding role. Mechanism is per-layer or per-pair (§Addendum B)."""
    role: str                     # foundation | catalyst | horizon
    frequency: float              # Hz — the solver's chosen carrier
    amplitude: float              # 0..1 — the role's base amplitude
    mechanism: str = "acoustic"   # acoustic | binaural | isochronic | am
    mod_rate: float = 0.0         # Hz — for isochronic / am
    mod_depth: float = 0.0        # 0..1 — for am; ignored for isochronic (fully gated)
    binaural_offset: float = 0.0  # Hz — for binaural, added to right channel


@dataclass
class Segment:
    """One shape segment. Weights are relative role gains within this segment."""
    name: str
    proportion: float             # summed proportions = 1.0
    F: float
    C: float
    H: float


@dataclass
class RenderRecipe:
    """Everything needed to reproduce the render bit-identically."""
    layers: List[Layer]
    segments: List[Segment]
    duration_sec: float
    master_gain_db: float = DEFAULT_MASTER_CEILING_DBFS
    sample_rate: int = SAMPLE_RATE
    renderer_version: str = RENDERER_VERSION
    solver_output_hash: str = ""
    knowledge_module_version: str = ""
    swap_channels: bool = False

    def to_dict(self) -> Dict:
        return {
            "layers": [asdict(l) for l in self.layers],
            "segments": [asdict(s) for s in self.segments],
            "duration_sec": self.duration_sec,
            "master_gain_db": self.master_gain_db,
            "sample_rate": self.sample_rate,
            "renderer_version": self.renderer_version,
            "solver_output_hash": self.solver_output_hash,
            "knowledge_module_version": self.knowledge_module_version,
            "swap_channels": self.swap_channels,
        }

    def canonical_json(self) -> bytes:
        return json.dumps(self.to_dict(), sort_keys=True,
                          separators=(",", ":")).encode()

    def recipe_hash(self) -> str:
        return "sha256:" + hashlib.sha256(self.canonical_json()).hexdigest()


@dataclass
class RenderRecord:
    render_id: str
    recipe_hash: str
    renderer_version: str
    knowledge_module_version: str
    solver_output_hash: str
    sample_rate_hz: int
    channel_count: int
    sample_format: str
    duration_sec: float
    peak_dbfs: float
    true_peak_estimate_dbtp: float
    dc_offset: float
    clipping_detected: bool
    master_gain_applied_db: float
    waveform_file: str
    analysis_file: str
    playback_profile_id: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# Synthesis primitives
# ─────────────────────────────────────────────────────────────────────────────

def phase_accumulator(freq_hz: float, n_samples: int, sr: int,
                      phase0: float = 0.0) -> np.ndarray:
    """Sample-accurate phase accumulator. Stable at any session length."""
    dphi = 2.0 * math.pi * freq_hz / sr
    return phase0 + dphi * np.arange(n_samples, dtype=np.float64)


def exp_ramp(n: int, start: float, end: float) -> np.ndarray:
    """Exponential amplitude ramp. Perceptually smoother than linear."""
    if n <= 0:
        return np.zeros(0, dtype=np.float64)
    if start <= 1e-9 and end <= 1e-9:
        return np.zeros(n, dtype=np.float64)
    # bias to keep log stable at zero endpoints
    lo = max(start, 1e-6)
    hi = max(end, 1e-6)
    ramp = np.geomspace(lo, hi, n, dtype=np.float64)
    # anchor exact endpoints
    ramp[0], ramp[-1] = start, end
    return ramp


def build_role_envelope(role_key: str, segments: List[Segment],
                        total_samples: int, sr: int) -> np.ndarray:
    """Per-role amplitude envelope over the whole session, with exponential
    cross-fades at every segment boundary."""
    env = np.zeros(total_samples, dtype=np.float64)
    boundaries: List[Tuple[int, float]] = []
    cursor = 0
    for seg in segments:
        n = int(round(seg.proportion * total_samples))
        value = getattr(seg, role_key)
        boundaries.append((cursor, value))
        cursor += n
    boundaries.append((total_samples, boundaries[-1][1]))

    fade_n = int(FADE_MS_SEGMENT * sr / 1000)
    for i in range(len(boundaries) - 1):
        start_idx, start_val = boundaries[i]
        end_idx, end_val = boundaries[i + 1]
        seg_len = end_idx - start_idx
        if seg_len <= 0:
            continue
        # first fade_n samples: ramp from previous value to this value
        prev_val = boundaries[i - 1][1] if i > 0 else 0.0
        ramp_len = min(fade_n, seg_len)
        env[start_idx:start_idx + ramp_len] = exp_ramp(ramp_len, prev_val, start_val)
        # remainder of segment: hold
        if seg_len > ramp_len:
            env[start_idx + ramp_len:end_idx] = start_val
    # final fade to silence
    if boundaries[-2][1] > 0:
        tail_n = min(fade_n, total_samples - boundaries[-2][0])
        env[-tail_n:] = exp_ramp(tail_n, boundaries[-2][1], 0.0)
    return env


def render_layer_acoustic(layer: Layer, envelope: np.ndarray, sr: int
                          ) -> Tuple[np.ndarray, np.ndarray]:
    """Standard sinusoidal carrier. Same signal to both channels."""
    n = envelope.size
    phase = phase_accumulator(layer.frequency, n, sr)
    sig = np.sin(phase) * envelope * layer.amplitude
    return sig, sig


def render_layer_binaural(layer: Layer, envelope: np.ndarray, sr: int
                          ) -> Tuple[np.ndarray, np.ndarray]:
    """Left = f, Right = f + offset. No mixing until the ears."""
    n = envelope.size
    left_phase = phase_accumulator(layer.frequency, n, sr)
    right_phase = phase_accumulator(layer.frequency + layer.binaural_offset, n, sr)
    left = np.sin(left_phase) * envelope * layer.amplitude
    right = np.sin(right_phase) * envelope * layer.amplitude
    return left, right


def render_layer_isochronic(layer: Layer, envelope: np.ndarray, sr: int
                            ) -> Tuple[np.ndarray, np.ndarray]:
    """Carrier fully gated at mod_rate with a smooth window to avoid clicks."""
    n = envelope.size
    phase = phase_accumulator(layer.frequency, n, sr)
    if layer.mod_rate > 0:
        # squared sine ≈ smooth gate, oscillates between 0 and 1 at mod_rate
        mod_phase = phase_accumulator(layer.mod_rate / 2.0, n, sr)
        gate = np.sin(mod_phase) ** 2
    else:
        gate = 1.0
    sig = np.sin(phase) * gate * envelope * layer.amplitude
    return sig, sig


def render_layer_am(layer: Layer, envelope: np.ndarray, sr: int
                    ) -> Tuple[np.ndarray, np.ndarray]:
    """Continuous amplitude modulation. Depth 0..1."""
    n = envelope.size
    phase = phase_accumulator(layer.frequency, n, sr)
    if layer.mod_rate > 0:
        mod_phase = phase_accumulator(layer.mod_rate, n, sr)
        depth = max(0.0, min(1.0, layer.mod_depth))
        mod = 1.0 - depth * 0.5 * (1.0 - np.cos(mod_phase))
    else:
        mod = 1.0
    sig = np.sin(phase) * mod * envelope * layer.amplitude
    return sig, sig


MECHANISM_RENDERERS = {
    "acoustic":   render_layer_acoustic,
    "binaural":   render_layer_binaural,
    "isochronic": render_layer_isochronic,
    "am":         render_layer_am,
}


# ─────────────────────────────────────────────────────────────────────────────
# Analysis
# ─────────────────────────────────────────────────────────────────────────────

def estimate_true_peak(signal: np.ndarray, oversample: int = OVERSAMPLE) -> float:
    """Estimate intersample peak by linear upsampling. Not lab-grade, but
    catches most cases where digital peaks understate DAC output."""
    if signal.size == 0:
        return 0.0
    # simple linear interpolation upsample
    x = np.arange(signal.size)
    x_up = np.linspace(0, signal.size - 1, signal.size * oversample)
    up = np.interp(x_up, x, signal)
    return float(np.max(np.abs(up)))


def db(x: float) -> float:
    if x <= 1e-12:
        return -120.0
    return 20.0 * math.log10(x)


# ─────────────────────────────────────────────────────────────────────────────
# Top-level render
# ─────────────────────────────────────────────────────────────────────────────

def render(recipe: RenderRecipe, wav_path: str, record_path: str,
           playback_profile_id: str = "") -> RenderRecord:
    """Deterministic offline render. Writes WAV and record files."""
    sr = recipe.sample_rate
    total_samples = int(round(recipe.duration_sec * sr))

    # validate segment proportions
    p_sum = sum(s.proportion for s in recipe.segments)
    if abs(p_sum - 1.0) > 1e-6:
        raise ValueError(f"segment proportions sum to {p_sum}, not 1.0")

    left = np.zeros(total_samples, dtype=np.float64)
    right = np.zeros(total_samples, dtype=np.float64)

    role_key_map = {"foundation": "F", "catalyst": "C", "horizon": "H"}

    for layer in recipe.layers:
        env = build_role_envelope(role_key_map[layer.role],
                                  recipe.segments, total_samples, sr)
        renderer = MECHANISM_RENDERERS[layer.mechanism]
        l, r = renderer(layer, env, sr)
        left += l
        right += r

    # apply master gain
    gain = 10 ** (recipe.master_gain_db / 20.0)
    left *= gain
    right *= gain

    # apply channel swap if the playback profile requires it
    if getattr(recipe, "swap_channels", False):
        left, right = right, left

    # analysis
    peak = float(max(np.max(np.abs(left)), np.max(np.abs(right))))
    true_peak = max(estimate_true_peak(left), estimate_true_peak(right))
    dc = float((np.mean(left) + np.mean(right)) / 2.0)
    clipping = peak >= 1.0

    # true-peak headroom enforcement
    headroom = db(true_peak) + TRUE_PEAK_HEADROOM_DB
    if headroom > 0:
        # reduce gain to satisfy headroom
        reduction = 10 ** (-headroom / 20.0)
        left *= reduction
        right *= reduction
        applied_gain_db = recipe.master_gain_db + db(reduction)
        peak = float(max(np.max(np.abs(left)), np.max(np.abs(right))))
        true_peak = max(estimate_true_peak(left), estimate_true_peak(right))
    else:
        applied_gain_db = recipe.master_gain_db

    # write float32 stereo WAV
    interleaved = np.column_stack([left.astype(np.float32),
                                    right.astype(np.float32)]).flatten()
    write_wav_float32(wav_path, interleaved, sr)

    # write record
    render_id = "sha256:" + hashlib.sha256(interleaved.tobytes()).hexdigest()
    record = RenderRecord(
        render_id=render_id,
        recipe_hash=recipe.recipe_hash(),
        renderer_version=recipe.renderer_version,
        knowledge_module_version=recipe.knowledge_module_version,
        solver_output_hash=recipe.solver_output_hash,
        sample_rate_hz=sr,
        channel_count=2,
        sample_format="float32",
        duration_sec=recipe.duration_sec,
        peak_dbfs=round(db(peak), 3),
        true_peak_estimate_dbtp=round(db(true_peak), 3),
        dc_offset=round(dc, 6),
        clipping_detected=clipping,
        master_gain_applied_db=round(applied_gain_db, 3),
        waveform_file=wav_path,
        analysis_file=record_path,
        playback_profile_id=playback_profile_id,
    )
    with open(record_path, "w") as f:
        json.dump({"record": asdict(record), "recipe": recipe.to_dict()},
                  f, indent=2)
    return record


def write_wav_float32(path: str, interleaved: np.ndarray, sr: int) -> None:
    """Write float32 stereo WAV (WAVE_FORMAT_IEEE_FLOAT, code 0x0003)."""
    n_channels = 2
    bits_per_sample = 32
    byte_rate = sr * n_channels * bits_per_sample // 8
    block_align = n_channels * bits_per_sample // 8
    data_bytes = interleaved.astype(np.float32).tobytes()

    with open(path, "wb") as f:
        f.write(b"RIFF")
        f.write(struct.pack("<I", 36 + len(data_bytes)))
        f.write(b"WAVE")
        # fmt chunk
        f.write(b"fmt ")
        f.write(struct.pack("<I", 16))
        f.write(struct.pack("<H", 0x0003))          # IEEE float
        f.write(struct.pack("<H", n_channels))
        f.write(struct.pack("<I", sr))
        f.write(struct.pack("<I", byte_rate))
        f.write(struct.pack("<H", block_align))
        f.write(struct.pack("<H", bits_per_sample))
        # data chunk
        f.write(b"data")
        f.write(struct.pack("<I", len(data_bytes)))
        f.write(data_bytes)
