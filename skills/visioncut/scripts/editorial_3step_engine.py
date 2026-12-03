"""VisionCut Editorial 3-Step Engine (Pure Python).

Tich hop 3 thuat toan cot loi tu quy trinh bien tap da nguon:
  1. Gom su kien & Cat doan (Center-ROI/Layout/Audio continuity, RMS valley snap,
     stub trim, multi-peak split, dead-middle detection, dong_p95 & diem_tieng)
  2. Cham canh bang Mat AI (4-Beat timestamps, motion-sorted 2x4 sidebar-cropped
     contact sheet luoi_NN.jpg + chi_muc.json, flat rubric validator 10/80/10)
  3. Thuat toan Sap xep canh & Director QA (diem_cuoi, ly_do_loai, Tier 1/2,
     chia bai chong trung lap lien tap, W-Curve 68s + Hook Lockout >=35-45% +
     16:9/9:16 breathing + D1..D6 qa_kich_ban.json)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# Lazy-resolve VisionCut clean-cut helpers without polluting caller sys.path permanently
_CLEAN_CUT_SCRIPTS = Path(__file__).resolve().parents[2] / "clean-cut" / "scripts"
if str(_CLEAN_CUT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_CLEAN_CUT_SCRIPTS))

try:
    from unblur_detector import detect_unblur_box  # type: ignore
except Exception:
    detect_unblur_box = None

try:
    from phash_utils import match_hashes  # type: ignore
except Exception:
    match_hashes = None

_VISIONCUT_SCRIPTS = Path(__file__).resolve().parent
if str(_VISIONCUT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_VISIONCUT_SCRIPTS))

try:
    import hw_guard as _hw_guard  # type: ignore
except Exception:
    _hw_guard = None


# ============================================================================
# SHARED CONSTANTS & PRESETS
# ============================================================================

KHE_HO_MAX = 1.2
NGUONG_CUNG = 0.84
NGUONG_CUNG_TPL = 0.75
NGUONG_KHAC = 0.62
LAYOUT_COMPAT_DX = 0.006
LAYOUT_STATIC_DIFF_DX = 0.030

TOPIC_CUT_PROFILES: Dict[str, Dict[str, Any]] = {
    "full_scene": {
        "dai_min": 2.0,
        "dai_max": 45.0,
        "khe_ho_max": 1.2,
        "pre_pad": 0.3,
        "post_pad": 0.6,
        "allow_multi_peak_split": False,
        "vocal_protect_min": True,
        "dead_middle_min": 6.0,
    },
    "hai_huoc": {
        "dai_min": 2.2,
        "dai_max": 15.0,
        "khe_ho_max": 1.2,
        "pre_pad": 1.8,
        "post_pad": 2.2,
        "allow_multi_peak_split": True,
        "vocal_protect_min": True,
        "dead_middle_min": 4.0,
    },
    "tai_nan_o_to": {
        "dai_min": 2.5,
        "dai_max": 18.0,
        "khe_ho_max": 1.0,
        "pre_pad": 2.2,
        "post_pad": 2.5,
        "allow_multi_peak_split": True,
        "vocal_protect_min": False,
        "dead_middle_min": 4.0,
    },
    "thien_tai": {
        "dai_min": 3.0,
        "dai_max": 22.0,
        "khe_ho_max": 1.2,
        "pre_pad": 2.0,
        "post_pad": 3.0,
        "allow_multi_peak_split": True,
        "vocal_protect_min": False,
        "dead_middle_min": 4.5,
    },
    "may_bay_tau_bien": {
        "dai_min": 3.0,
        "dai_max": 25.0,
        "khe_ho_max": 1.2,
        "pre_pad": 2.5,
        "post_pad": 3.0,
        "allow_multi_peak_split": True,
        "vocal_protect_min": False,
        "dead_middle_min": 5.0,
    },
    "camera_an_ninh": {
        "dai_min": 2.5,
        "dai_max": 18.0,
        "khe_ho_max": 1.0,
        "pre_pad": 2.0,
        "post_pad": 2.5,
        "allow_multi_peak_split": True,
        "vocal_protect_min": False,
        "dead_middle_min": 4.0,
    },
    "dong_vat_hoang_da": {
        "dai_min": 2.5,
        "dai_max": 18.0,
        "khe_ho_max": 1.2,
        "pre_pad": 2.0,
        "post_pad": 2.5,
        "allow_multi_peak_split": True,
        "vocal_protect_min": False,
        "dead_middle_min": 4.5,
    },
    "nhan_qua_karma": {
        "dai_min": 2.5,
        "dai_max": 16.0,
        "khe_ho_max": 1.1,
        "pre_pad": 2.0,
        "post_pad": 2.5,
        "allow_multi_peak_split": True,
        "vocal_protect_min": True,
        "dead_middle_min": 4.0,
    },
}

VALID_CO_FLAGS = {
    "chu",
    "meme",
    "pc",
    "ghep",
    "kho",
    "wm",
    "dinh",
    "h2s",
    "kho2s",
    "tomo",
    "speech",
}

STOCK_CAPTIONS = {
    "wait for it",
    "instant regret",
    "that was close",
    "bro thought he was safe",
    "gone wrong",
    "watch till the end",
    "wait until the end",
    "no way",
    "epic fail",
    "unexpected ending",
    "what could go wrong",
    "play stupid games",
}

SUBJECT_CLUSTERS: Dict[str, Tuple[str, ...]] = {
    "heavy_machinery": ("excavator", "crane", "bulldozer", "backhoe", "loader", "forklift", "tractor", "cement", "dump truck", "scaffold", "concrete", "construction"),
    "vehicle": ("car", "truck", "bike", "motorcycle", "scooter", "bus", "crash", "dashcam", "highway", "tire", "windshield", "xe", "o to", "oto", "tai nan"),
    "water_pool": ("pool", "water", "lake", "river", "ocean", "swim", "boat", "jet ski", "kayak", "wave", "beach", "nuoc", "ho boi", "bien", "song"),
    "animal_pet": ("dog", "cat", "goat", "cow", "horse", "bird", "monkey", "cho", "meo", "de", "bo", "ngua", "chim"),
    "sports_gym": ("gym", "barbell", "treadmill", "soccer", "football", "basketball", "tennis", "golf", "vault", "backflip", "tap ta", "bong"),
    "stairs_ladder": ("stair", "ladder", "roof", "fence", "climb", "ceiling", "balcony", "cau thang", "thang", "mai nha", "hang rao"),
    "bike_skate": ("skateboard", "skate", "bmx", "bicycle", "roller", "trampoline", "atv", "van truot", "xe dap"),
    "home_furniture": ("chair", "sofa", "table", "door", "bed", "kitchen", "glass", "window", "warehouse", "shelf", "ghe", "ban", "cua", "nha"),
    "work_outdoor": ("snow", "ice", "snowplow", "mud", "tree", "geyser", "pipe", "flood", "storm", "tuyet", "bang", "bun", "cay"),
    "fire_explosion": ("fire", "explosion", "spark", "smoke", "extinguisher", "flame", "demolition", "bridge"),
}


def get_topic_profile(topic: str = "hai_huoc") -> Dict[str, Any]:
    """Return segmentation preset for the requested topic name."""
    key = str(topic or "hai_huoc").strip().lower()
    return dict(TOPIC_CUT_PROFILES.get(key, TOPIC_CUT_PROFILES["hai_huoc"]))


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _event_id(ev: Dict[str, Any], fallback: int = 0) -> Any:
    for k in ("id", "canh_id", "uid", "scene_id", "sid"):
        if ev.get(k) is not None:
            return ev[k]
    return fallback


def _event_duration(ev: Dict[str, Any]) -> float:
    for k in ("dai", "sl_dur", "safe_dur", "dur", "duration"):
        if ev.get(k) is not None:
            return float(ev[k])
    return max(0.0, float(ev.get("end", ev.get("end_sec", 0.0))) - float(ev.get("start", ev.get("start_sec", 0.0))))


def _event_bounds(ev: Dict[str, Any]) -> Tuple[float, float]:
    s = ev.get("start", ev.get("start_sec", ev.get("sl_st", ev.get("raw_st", ev.get("bat_dau", 0.0)))))
    s_f = float(s or 0.0)
    e = ev.get("end", ev.get("end_sec", ev.get("raw_et")))
    e_f = float(e) if e is not None else (s_f + _event_duration(ev))
    return s_f, max(s_f, e_f)


def _source_key(ev: Dict[str, Any]) -> str:
    for k in ("vcode", "yt_id", "yid", "vid"):
        if ev.get(k) is not None and str(ev[k]).strip():
            return str(ev[k]).strip().lower()
    raw = (
        ev.get("nguon")
        or ev.get("source_video")
        or ev.get("source")
        or ev.get("source_file")
        or ev.get("file")
        or ev.get("path")
        or "unknown"
    )
    return Path(str(raw)).stem.lower()


def _aspect_kind(ev: Dict[str, Any]) -> str:
    lk = str(ev.get("loai_khung") or "").strip().lower()
    if lk in ("vien_mo", "vertical", "portrait", "9:16"):
        return "vien_mo"
    if lk in ("full", "16:9", "wide", "landscape"):
        return "full"
    if ev.get("has_blur_borders") is True or ev.get("is_pillar") is True:
        return "vien_mo"
    for crop_k in ("final_crop_lr", "crop_lr_pct", "v2_crop_pct", "crop_pct", "cv_crop"):
        val = ev.get(crop_k)
        if val is not None and float(val) > 0.0:
            return "vien_mo"
    box = ev.get("layout_box")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        w_ratio = float(box[2])
        if w_ratio <= 1.0 and w_ratio < 0.88:
            return "vien_mo"
    return "full"


# ============================================================================
# PART 1: GOM SU KIEN & CAT DOAN (Event Bundling & Segment Cutting)
# ============================================================================


def detect_dark_bars(frame_bgr: np.ndarray, luma_thresh: float = 16.0) -> Tuple[bool, Tuple[int, int, int, int]]:
    """Detect solid black letterbox or pillarbox bars on an image frame."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False, (0, 0, 0, 0)
    h, w = frame_bgr.shape[:2]
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)

    col_p90 = np.percentile(gray, 90, axis=0)
    row_p90 = np.percentile(gray, 90, axis=1)

    active_cols = np.where(col_p90 > luma_thresh)[0]
    active_rows = np.where(row_p90 > luma_thresh)[0]
    if len(active_cols) < 16 or len(active_rows) < 16:
        return False, (0, 0, w, h)

    x0, x1 = int(active_cols[0]), int(active_cols[-1]) + 1
    y0, y1 = int(active_rows[0]), int(active_rows[-1]) + 1
    bw, bh = x1 - x0, y1 - y0
    has_bars = (bw < int(w * 0.94)) or (bh < int(h * 0.94))
    return has_bars, (x0, y0, bw, bh)


def extract_active_content_box(frame_bgr: np.ndarray) -> Tuple[bool, Tuple[int, int, int, int], Tuple[float, float, float, float]]:
    """Return active non-sidebar/non-letterbox content box and normalized coords.

    Uses VisionCut's ``unblur_detector.detect_unblur_box`` first, falling back
    to solid dark bar trimming when no blurred pillars are detected.
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False, (0, 0, 0, 0), (0.0, 0.0, 1.0, 1.0)
    h, w = frame_bgr.shape[:2]

    if detect_unblur_box is not None:
        try:
            has_blur, (bx, by, bw, bh), _ratio = detect_unblur_box(frame_bgr, target_res=(w, h))
            if has_blur and bw >= int(w * 0.18) and bw < int(w * 0.96):
                bx = max(0, min(w - 2, int(bx)))
                by = max(0, min(h - 2, int(by)))
                bw = max(2, min(w - bx, int(bw)))
                bh = max(2, min(h - by, int(bh)))
                norm = (bx / w, by / h, (bx + bw) / w, (by + bh) / h)
                return True, (bx, by, bw, bh), norm
        except Exception:
            pass

    has_dark, (dx, dy, dw, dh) = detect_dark_bars(frame_bgr)
    if has_dark and dw >= int(w * 0.18) and dh >= int(h * 0.18):
        norm = (dx / w, dy / h, (dx + dw) / w, (dy + dh) / h)
        return True, (dx, dy, dw, dh), norm

    return False, (0, 0, w, h), (0.0, 0.0, 1.0, 1.0)


def extract_center_roi(
    frame_bgr: np.ndarray,
    active_box: Optional[Tuple[int, int, int, int]] = None,
) -> np.ndarray:
    """Crop sidebars/templates so visual continuity checks inspect only real subject area."""
    if frame_bgr is None or frame_bgr.size == 0:
        return frame_bgr
    h, w = frame_bgr.shape[:2]
    if active_box is not None and active_box[2] > 16 and active_box[3] > 16:
        bx, by, bw, bh = active_box
    else:
        _, (bx, by, bw, bh), _ = extract_active_content_box(frame_bgr)

    # Inset slightly to drop template borders or HUD ticker edges
    if bw >= int(w * 0.94):
        mx = int(w * 0.16)
        my = int(h * 0.08)
        return frame_bgr[my : max(my + 8, h - my), mx : max(mx + 8, w - mx)]

    inset_x = max(2, int(bw * 0.05))
    inset_y = max(2, int(bh * 0.06))
    x0 = max(0, min(w - 8, bx + inset_x))
    x1 = max(x0 + 8, min(w, bx + bw - inset_x))
    y0 = max(0, min(h - 8, by + inset_y))
    y1 = max(y0 + 8, min(h, by + bh - inset_y))
    return frame_bgr[y0:y1, x0:x1]


def compute_hsv_hist(roi_bgr: np.ndarray, h_bins: int = 32, s_bins: int = 32) -> np.ndarray:
    """Compute L1-normalized 2D Hue-Saturation histogram on an ROI crop."""
    if roi_bgr is None or roi_bgr.size == 0:
        return np.zeros((h_bins, s_bins), dtype=np.float32)
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [h_bins, s_bins], [0, 180, 0, 256])
    cv2.normalize(hist, hist, alpha=0.0, beta=1.0, norm_type=cv2.NORM_MINMAX)
    return hist.astype(np.float32)


def compare_hsv_hist(hist_a: Optional[np.ndarray], hist_b: Optional[np.ndarray]) -> float:
    """Return correlation similarity clamped to [0.0, 1.0]."""
    if hist_a is None or hist_b is None or hist_a.size == 0 or hist_b.size == 0:
        return 0.0
    corr = float(cv2.compareHist(hist_a.astype(np.float32), hist_b.astype(np.float32), cv2.HISTCMP_CORREL))
    return max(0.0, min(1.0, corr))


def analyze_audio_pcm(
    samples_f32: np.ndarray,
    sample_rate: int = 16000,
    hop_s: float = 0.05,
) -> Dict[str, Any]:
    """Analyze mono float32 PCM array [-1, 1] for RMS envelope, dBFS, speech ratio, and band vector."""
    if samples_f32 is None or len(samples_f32) == 0 or sample_rate <= 0:
        return {
            "has_audio": False,
            "diem_tieng": 0.0,
            "peak_db": -96.0,
            "rms_db": -96.0,
            "ty_le_thoai": 0.0,
            "hop_s": hop_s,
            "rms_envelope": [],
            "audio_band_vec": [0.0, 0.0, 0.0],
        }

    x = np.asarray(samples_f32, dtype=np.float32).flatten()
    hop_n = max(64, int(round(sample_rate * hop_s)))
    n_hops = max(1, len(x) // hop_n)
    trimmed = x[: n_hops * hop_n].reshape(n_hops, hop_n)
    rms_arr = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)

    overall_rms = float(np.sqrt(np.mean(x * x) + 1e-12))
    overall_peak = float(np.max(np.abs(x)) + 1e-12)
    rms_db = round(20.0 * math.log10(overall_rms), 2)
    peak_db = round(20.0 * math.log10(overall_peak), 2)

    # 3-band spectral energy: low (<300Hz), speech (300-3400Hz), high (>3400Hz)
    win_n = min(len(x), 4096)
    speech_ratios: List[float] = []
    band_totals = np.zeros(3, dtype=np.float64)
    if win_n >= 256:
        freqs = np.fft.rfftfreq(win_n, d=1.0 / sample_rate)
        step = max(win_n, len(x) // 16)
        hann = np.hanning(win_n)
        for pos in range(0, max(1, len(x) - win_n + 1), step):
            seg = x[pos : pos + win_n]
            if len(seg) < win_n:
                break
            power = np.abs(np.fft.rfft(seg * hann)) ** 2
            total_p = float(np.sum(power)) + 1e-12
            low_p = float(np.sum(power[freqs < 300.0]))
            sp_p = float(np.sum(power[(freqs >= 300.0) & (freqs <= 3400.0)]))
            hi_p = float(np.sum(power[freqs > 3400.0]))
            band_totals += np.array([low_p, sp_p, hi_p], dtype=np.float64)
            if float(np.sqrt(np.mean(seg * seg))) > 0.012:
                speech_ratios.append(sp_p / total_p)

    band_sum = float(np.sum(band_totals)) + 1e-12
    band_vec = [round(float(v / band_sum), 4) for v in band_totals]
    ty_le_thoai = round(float(np.mean(speech_ratios)) if speech_ratios else float(band_vec[1] if peak_db > -28 else 0.0), 4)

    # Score diem_tieng 0..100 (loudness + transient dynamism)
    p95_rms = float(np.percentile(rms_arr, 95))
    med_rms = float(np.median(rms_arr))
    loud_norm = _clamp((rms_db + 48.0) / 34.0, 0.0, 1.0)
    peak_norm = _clamp((peak_db + 40.0) / 34.0, 0.0, 1.0)
    transient_norm = _clamp((p95_rms - med_rms) / max(0.02, p95_rms + 1e-6), 0.0, 1.0)
    diem_tieng = round((0.45 * loud_norm + 0.35 * peak_norm + 0.20 * transient_norm) * 100.0, 2)
    if peak_db <= -55.0:
        diem_tieng = 0.0

    return {
        "has_audio": peak_db > -55.0,
        "diem_tieng": diem_tieng,
        "peak_db": peak_db,
        "rms_db": rms_db,
        "ty_le_thoai": ty_le_thoai,
        "hop_s": hop_s,
        "rms_envelope": [round(float(v), 5) for v in rms_arr],
        "audio_band_vec": band_vec,
    }


def extract_pcm_via_ffmpeg(
    video_path: str,
    start_s: Optional[float] = None,
    duration_s: Optional[float] = None,
    sample_rate: int = 16000,
) -> np.ndarray:
    """Decode mono 16kHz float32 PCM from video via ffmpeg without temp artifacts."""
    if not shutil.which("ffmpeg"):
        return np.zeros(0, dtype=np.float32)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start_s is not None and start_s > 0:
        cmd.extend(["-ss", f"{start_s:.3f}"])
    cmd.extend(["-i", str(video_path)])
    if duration_s is not None and duration_s > 0:
        cmd.extend(["-t", f"{duration_s:.3f}"])
    cmd.extend(["-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1"])
    try:
        res = subprocess.run(cmd, capture_output=True, check=False, timeout=90)
        if res.returncode != 0 or not res.stdout:
            return np.zeros(0, dtype=np.float32)
        pcm = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return pcm
    except Exception:
        return np.zeros(0, dtype=np.float32)


def analyze_audio_activity(
    video_path: str,
    start_s: Optional[float] = None,
    duration_s: Optional[float] = None,
    hop_s: float = 0.05,
) -> Dict[str, Any]:
    """Extract and summarize audio energy, peak dB, speech band ratio, and envelope."""
    pcm = extract_pcm_via_ffmpeg(video_path, start_s=start_s, duration_s=duration_s, sample_rate=16000)
    return analyze_audio_pcm(pcm, sample_rate=16000, hop_s=hop_s)


def audio_continuity(aud_a: Optional[Dict[str, Any]], aud_b: Optional[Dict[str, Any]]) -> Tuple[bool, float]:
    """Compare boundary audio loudness & 3-band spectral cosine across two adjacent shots."""
    if not aud_a or not aud_b:
        return False, 0.0
    if not aud_a.get("has_audio", True) and not aud_b.get("has_audio", True):
        return False, 0.0
    vec_a = np.asarray(aud_a.get("audio_band_vec") or [0.0, 0.0, 0.0], dtype=np.float64)
    vec_b = np.asarray(aud_b.get("audio_band_vec") or [0.0, 0.0, 0.0], dtype=np.float64)
    na, nb = float(np.linalg.norm(vec_a)), float(np.linalg.norm(vec_b))
    cos_sim = float(np.dot(vec_a, vec_b) / (na * nb)) if (na > 1e-9 and nb > 1e-9) else 0.0

    rms_a = float(aud_a.get("rms_db", -96.0))
    rms_b = float(aud_b.get("rms_db", -96.0))
    db_diff = abs(rms_a - rms_b)
    db_score = _clamp(1.0 - max(0.0, db_diff - 2.0) / 14.0, 0.0, 1.0)
    score = round(0.65 * cos_sim + 0.35 * db_score, 4)
    return (cos_sim >= 0.82 and db_diff <= 6.5 and score >= 0.72), score


def analyze_visual_motion_p95(
    video_path: str,
    start_s: float,
    end_s: float,
    sample_fps: float = 5.0,
    active_box: Optional[Tuple[int, int, int, int]] = None,
) -> Dict[str, Any]:
    """Compute active-ROI 95th-percentile frame-difference motion (dong_p95) and peak timestamp."""
    dur = max(0.1, float(end_s) - float(start_s))
    n_samples = max(4, min(180, int(round(dur * sample_fps))))
    times = np.linspace(float(start_s) + 0.04, max(float(start_s) + 0.08, float(end_s) - 0.04), n_samples)

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"dong_p95": 0.0, "dinh_giay": round(start_s + 0.62 * dur, 3), "motion_series": []}

    prev_gray: Optional[np.ndarray] = None
    motion_series: List[Tuple[float, float]] = []
    box = active_box
    try:
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            if box is None:
                _, box, _ = extract_active_content_box(frame)
            roi = extract_center_roi(frame, box)
            gray = cv2.resize(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA)
            if prev_gray is not None:
                diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
                motion_series.append((round(float(t), 3), round(diff, 3)))
            prev_gray = gray
    finally:
        cap.release()

    if not motion_series:
        return {"dong_p95": 0.0, "dinh_giay": round(start_s + 0.62 * dur, 3), "motion_series": []}

    vals = np.array([m[1] for m in motion_series], dtype=np.float32)
    p95 = float(np.percentile(vals, 95))
    dong_p95 = round(_clamp(p95 * 4.0, 0.0, 100.0), 2)
    peak_idx = int(np.argmax(vals))
    dinh_giay = float(motion_series[peak_idx][0])
    return {"dong_p95": dong_p95, "dinh_giay": round(dinh_giay, 3), "motion_series": motion_series}


def evaluate_shot_continuity(
    shot_a: Dict[str, Any],
    shot_b: Dict[str, Any],
    max_gap_s: float = KHE_HO_MAX,
) -> Tuple[bool, float, str]:
    """Decide whether two adjacent shots belong to the same continuous incident.

    Combines center-ROI visual similarity, layout/pillarbox compatibility,
    dual-pHash flip-invariant continuation check, and audio spectral continuity.
    """
    gap = float(shot_b["start"]) - float(shot_a["end"])
    if gap > max_gap_s or gap < -0.25:
        return False, 0.0, "gap_exceeded"

    sim_boundary = compare_hsv_hist(shot_a.get("tail_hist"), shot_b.get("head_hist"))
    sim_mid = compare_hsv_hist(shot_a.get("mid_hist"), shot_b.get("mid_hist"))
    if sim_boundary == 0.0 and "boundary_corr" in shot_b:
        sim_boundary = float(shot_b["boundary_corr"])
    if sim_mid == 0.0 and "mid_corr" in shot_b:
        sim_mid = float(shot_b["mid_corr"])
    max_vis = max(sim_boundary, sim_mid)

    # Dual pHash match support (if provided)
    phash_hit = False
    if match_hashes is not None and shot_a.get("tail_phash") is not None and shot_b.get("head_phash") is not None:
        h2 = shot_b["head_phash"]
        h2_orig, h2_flip = h2 if isinstance(h2, (list, tuple)) and len(h2) == 2 else (h2, h2)
        phash_hit, _, _, _ = match_hashes(shot_a["tail_phash"], h2_orig, h2_flip, max_dist=8)

    # Normalized active layout bounds (x0, y0, x1, y1)
    la = shot_a.get("layout_norm") or (0.0, 0.0, 1.0, 1.0)
    lb = shot_b.get("layout_norm") or (0.0, 0.0, 1.0, 1.0)
    wa = max(0.05, float(la[2]) - float(la[0]))
    wb = max(0.05, float(lb[2]) - float(lb[0]))
    dx0 = abs(float(la[0]) - float(lb[0]))
    dw = abs(wa - wb)

    aud_ok, aud_score = audio_continuity(shot_a.get("audio"), shot_b.get("audio"))

    # Layout shift guard: different static sidebars must NOT merge blindly
    if dx0 >= LAYOUT_STATIC_DIFF_DX or dw >= 0.06:
        both_narrow = wa < 0.88 and wb < 0.88
        zoom_transition = (wa < 0.85 and wb >= 0.94) or (wb < 0.85 and wa >= 0.94)
        if both_narrow:
            if sim_boundary >= NGUONG_CUNG and aud_ok:
                return True, round(max_vis, 4), "static_layout_strong_override"
            return False, round(max_vis, 4), "different_static_template"
        if zoom_transition:
            if (max_vis >= NGUONG_KHAC and aud_ok) or sim_boundary >= NGUONG_CUNG_TPL or phash_hit:
                return True, round(max(max_vis, aud_score), 4), "pillarbox_zoom_transition"
            return False, round(max_vis, 4), "layout_mismatch_cut"

    # Standard compatible layout merge rules
    layout_compat = dx0 <= LAYOUT_COMPAT_DX and dw <= 0.015
    if phash_hit:
        return True, round(max(max_vis, 0.90), 4), "phash_continuation"
    if sim_boundary >= NGUONG_KHAC or sim_mid >= NGUONG_CUNG_TPL or max_vis >= NGUONG_CUNG:
        return True, round(max_vis, 4), "visual_continuity"
    if layout_compat and aud_ok and sim_boundary >= 0.52:
        return True, round(0.6 * sim_boundary + 0.4 * aud_score, 4), "audio_layout_continuity"
    return False, round(max_vis, 4), "distinct_scene"


def bundle_shots_into_events(
    shots: Sequence[Dict[str, Any]],
    topic: str = "hai_huoc",
    max_gap_s: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Bundle temporally ordered shots into unified incident events."""
    if not shots:
        return []
    prof = get_topic_profile(topic)
    gap_limit = float(max_gap_s if max_gap_s is not None else prof["khe_ho_max"])
    ordered = sorted(shots, key=lambda s: (float(s["start"]), float(s["end"])))

    events: List[Dict[str, Any]] = []
    cur_group: List[Dict[str, Any]] = [ordered[0]]

    for nxt in ordered[1:]:
        prev = cur_group[-1]
        same_ev, score, reason = evaluate_shot_continuity(prev, nxt, max_gap_s=gap_limit)
        if same_ev:
            cur_group.append({**nxt, "_merge_score": score, "_merge_reason": reason})
        else:
            events.append(_finalize_bundled_group(cur_group, len(events) + 1))
            cur_group = [nxt]

    events.append(_finalize_bundled_group(cur_group, len(events) + 1))
    return events


def _finalize_bundled_group(group: List[Dict[str, Any]], ev_id: int) -> Dict[str, Any]:
    first, last = group[0], group[-1]
    start = float(first["start"])
    end = max(float(s["end"]) for s in group)
    dai = round(max(0.0, end - start), 3)

    dongs = [float(s["dong_p95"]) for s in group if s.get("dong_p95") is not None]
    tiengs = [float((s.get("audio") or {}).get("diem_tieng", s.get("diem_tieng", 0.0))) for s in group]
    peaks_db = [float((s.get("audio") or {}).get("peak_db", s.get("peak_db", -96.0))) for s in group]
    speechs = [float((s.get("audio") or {}).get("ty_le_thoai", s.get("ty_le_thoai", 0.0))) for s in group]

    # Inherit highest-motion shot's peak timestamp when available
    dinh = None
    best_dong = -1.0
    for s in group:
        d = float(s.get("dong_p95") or 0.0)
        if s.get("dinh_giay") is not None and d >= best_dong:
            best_dong = d
            dinh = float(s["dinh_giay"])
    if dinh is None or dinh < start or dinh > end:
        dinh = round(start + 0.62 * dai, 3)

    la = first.get("layout_norm") or (0.0, 0.0, 1.0, 1.0)
    has_blur = bool(any(s.get("has_blur_borders") for s in group) or (float(la[2]) - float(la[0]) < 0.88))

    return {
        "id": ev_id,
        "nguon": first.get("nguon") or first.get("source_video") or first.get("file") or "source",
        "start": round(start, 3),
        "end": round(end, 3),
        "dai": dai,
        "dinh_giay": round(dinh, 3),
        "dong_p95": round(max(dongs) if dongs else 0.0, 2),
        "diem_tieng": round(max(tiengs) if tiengs else 0.0, 2),
        "peak_db": round(max(peaks_db) if peaks_db else -96.0, 2),
        "ty_le_thoai": round(max(speechs) if speechs else 0.0, 4),
        "layout_norm": tuple(round(float(v), 4) for v in la),
        "loai_khung": "vien_mo" if has_blur else "full",
        "has_blur_borders": has_blur,
        "shots_merged": len(group),
    }


def snap_to_audio_valley(
    target_t: float,
    rms_envelope: Sequence[float],
    hop_s: float = 0.05,
    window_s: float = 0.35,
    envelope_start_t: float = 0.0,
    min_t: Optional[float] = None,
    max_t: Optional[float] = None,
) -> float:
    """Snap cut timestamp to lowest RMS audio valley within ±window_s to avoid mid-sound cuts."""
    if not rms_envelope or hop_s <= 0:
        snapped = float(target_t)
    else:
        lo_t = float(target_t) - float(window_s)
        hi_t = float(target_t) + float(window_s)
        if min_t is not None:
            lo_t = max(lo_t, float(min_t))
        if max_t is not None:
            hi_t = min(hi_t, float(max_t))

        i0 = max(0, int(math.floor((lo_t - envelope_start_t) / hop_s)))
        i1 = min(len(rms_envelope) - 1, int(math.ceil((hi_t - envelope_start_t) / hop_s)))
        if i1 < i0:
            snapped = float(target_t)
        else:
            best_idx = min(range(i0, i1 + 1), key=lambda i: (float(rms_envelope[i]), abs((envelope_start_t + i * hop_s) - target_t)))
            snapped = envelope_start_t + best_idx * hop_s

    if min_t is not None:
        snapped = max(float(min_t), snapped)
    if max_t is not None:
        snapped = min(float(max_t), snapped)
    return round(snapped, 3)


def trim_boundary_stubs(shots: Sequence[Dict[str, Any]], min_stub_s: float = 1.35) -> List[Dict[str, Any]]:
    """Trim stray <1.35s flash/transition stubs at head or tail of a shot group."""
    items = list(shots)
    while len(items) > 1 and _event_duration(items[0]) < min_stub_s:
        sim = compare_hsv_hist(items[0].get("tail_hist"), items[1].get("head_hist"))
        if sim < NGUONG_KHAC:
            items.pop(0)
        else:
            break
    while len(items) > 1 and _event_duration(items[-1]) < min_stub_s:
        sim = compare_hsv_hist(items[-2].get("tail_hist"), items[-1].get("head_hist"))
        if sim < NGUONG_KHAC:
            items.pop()
        else:
            break
    return items


def split_around_multi_peaks(
    event: Dict[str, Any],
    motion_series: Sequence[Tuple[float, float]] = (),
    rms_envelope: Sequence[float] = (),
    topic: str = "hai_huoc",
    hop_s: float = 0.05,
) -> List[Dict[str, Any]]:
    """Split an overly long multi-peak compilation block into peak-anchored sub-clips.

    Returns ``[event]`` unchanged when ``allow_multi_peak_split`` is False (e.g. ``full_scene``).
    """
    prof = get_topic_profile(topic)
    start = float(event["start"])
    end = float(event["end"])
    dai = end - start
    if not prof["allow_multi_peak_split"] or dai <= float(prof["dai_max"]):
        return [dict(event)]

    pre_pad = float(prof["pre_pad"])
    post_pad = float(prof["post_pad"])
    min_sep = float(prof["dai_min"]) + 1.5

    # Gather local motion peaks
    peaks: List[Tuple[float, float]] = []
    if len(motion_series) >= 3:
        vals = [v for _, v in motion_series]
        thresh = max(float(np.percentile(vals, 72)), float(np.mean(vals)) * 1.15)
        for idx in range(1, len(motion_series) - 1):
            t_i, v_i = float(motion_series[idx][0]), float(motion_series[idx][1])
            if v_i >= thresh and v_i >= float(motion_series[idx - 1][1]) and v_i >= float(motion_series[idx + 1][1]):
                peaks.append((t_i, v_i))

    # Keep well-separated peaks sorted strongest-first, then sort chronologically
    chosen: List[float] = []
    for t_p, _v in sorted(peaks, key=lambda x: -x[1]):
        if all(abs(t_p - c) >= min_sep for c in chosen):
            chosen.append(t_p)
    chosen.sort()

    if len(chosen) < 2:
        return [dict(event)]

    root_id = _event_id(event, 1)
    out: List[Dict[str, Any]] = []
    prev_end = start
    for idx, p_t in enumerate(chosen):
        raw_s = max(prev_end, p_t - pre_pad)
        next_limit = (chosen[idx + 1] - pre_pad * 0.5) if idx + 1 < len(chosen) else end
        raw_e = min(end, next_limit, p_t + post_pad)
        s_cut = snap_to_audio_valley(raw_s, rms_envelope, hop_s=hop_s, envelope_start_t=start, min_t=prev_end, max_t=p_t - 0.5)
        e_cut = snap_to_audio_valley(raw_e, rms_envelope, hop_s=hop_s, envelope_start_t=start, min_t=p_t + 0.6, max_t=end)
        if e_cut - s_cut < float(prof["dai_min"]):
            continue
        frag = dict(event)
        frag["id"] = f"{root_id}_p{len(out) + 1}"
        frag["start"] = round(s_cut, 3)
        frag["end"] = round(e_cut, 3)
        frag["dai"] = round(e_cut - s_cut, 3)
        frag["dinh_giay"] = round(p_t, 3)
        frag["su_kien_goc_id"] = root_id
        frag["manh_thu"] = len(out) + 1
        out.append(frag)
        prev_end = e_cut

    return out if len(out) >= 2 else [dict(event)]


def detect_dead_middle(
    event: Dict[str, Any],
    motion_series: Sequence[Tuple[float, float]] = (),
    rms_envelope: Sequence[float] = (),
    topic: str = "hai_huoc",
    hop_s: float = 0.05,
    vocal_threshold: float = 0.42,
) -> Optional[Tuple[float, float]]:
    """Detect idle boring middle gap (>4s) between Setup and Climax for optional jump-cut.

    Automatically skips cutting when ``vocal_protect_min`` is active and speech ratio
    suggests a spoken setup/joke in progress.
    """
    prof = get_topic_profile(topic)
    if prof["vocal_protect_min"] and float(event.get("ty_le_thoai", 0.0)) >= vocal_threshold:
        return None

    start = float(event["start"])
    end = float(event["end"])
    dai = end - start
    min_gap = float(prof.get("dead_middle_min", 4.0))
    if dai < (min_gap + 5.0) or not motion_series:
        return None

    # Protect initial 2.5s setup and climax-to-end window
    dinh = float(event.get("dinh_giay") or (start + 0.68 * dai))
    search_lo = start + 2.5
    search_hi = min(end - 2.5, dinh - 1.2)
    if search_hi - search_lo < min_gap:
        return None

    all_vals = [v for _, v in motion_series]
    low_thresh = min(float(np.percentile(all_vals, 30)), 4.5)

    run_start: Optional[float] = None
    best_span: Optional[Tuple[float, float]] = None
    for t, m in motion_series:
        if t < search_lo or t > search_hi:
            continue
        aud_quiet = True
        if rms_envelope and hop_s > 0:
            ai = int((t - start) / hop_s)
            if 0 <= ai < len(rms_envelope):
                aud_quiet = rms_envelope[ai] < 0.04
        if m <= low_thresh and aud_quiet:
            if run_start is None:
                run_start = float(t)
        else:
            if run_start is not None and (float(t) - run_start) >= min_gap:
                span = (run_start, float(t))
                if best_span is None or (span[1] - span[0]) > (best_span[1] - best_span[0]):
                    best_span = span
            run_start = None

    if run_start is not None and (search_hi - run_start) >= min_gap:
        span = (run_start, search_hi)
        if best_span is None or (span[1] - span[0]) > (best_span[1] - best_span[0]):
            best_span = span

    if best_span is None:
        return None

    cs = snap_to_audio_valley(best_span[0] + 0.25, rms_envelope, hop_s=hop_s, envelope_start_t=start, min_t=search_lo, max_t=best_span[1] - 1.0)
    ce = snap_to_audio_valley(best_span[1] - 0.25, rms_envelope, hop_s=hop_s, envelope_start_t=start, min_t=cs + min_gap * 0.7, max_t=search_hi)
    if ce - cs < min_gap * 0.75:
        return None
    return round(cs, 3), round(ce, 3)


# ============================================================================
# FAST-PASS TELEMETRY, DUAL-HASH LEDGER, SURGEON V2 & TOUCHPOINT HELPERS
# ============================================================================


def compute_phash64_hex(img: np.ndarray) -> str:
    """Fast 64-bit DCT perceptual hash encoded as 16-char lowercase hex."""
    if img is None or img.size == 0:
        return "0" * 16
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)[:8, :8].flatten()
    med = float(np.median(dct[1:])) if dct.size > 1 else 0.0
    bits = 0
    for idx, val in enumerate(dct):
        if val > med:
            bits |= 1 << (63 - idx)
    return f"{bits:016x}"


def compute_dual_phash(img: np.ndarray) -> Tuple[str, str]:
    """Return flip-invariant dual hash pair ``(phash_goc, phash_lat)``."""
    if img is None or img.size == 0:
        z = "0" * 16
        return z, z
    flipped = cv2.flip(img, 1)
    return compute_phash64_hex(img), compute_phash64_hex(flipped)


def phash_hamming_hex(h1: str, h2: str) -> int:
    """Hamming distance between two 64-bit hex hashes (0..64)."""
    if not h1 or not h2:
        return 64
    try:
        return (int(str(h1), 16) ^ int(str(h2), 16)).bit_count()
    except ValueError:
        return 64


class DualHashLedger:
    """Lightweight cross-episode dual-hash (original + H-flip) deduplication ledger."""

    def __init__(self, entries: Optional[Sequence[Dict[str, Any]]] = None) -> None:
        self.entries: List[Dict[str, Any]] = [dict(e) for e in (entries or [])]

    @classmethod
    def load(cls, path: str | Path) -> "DualHashLedger":
        p = Path(path)
        if not p.exists():
            return cls()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            rows = data.get("entries", data) if isinstance(data, dict) else list(data)
            return cls(rows if isinstance(rows, list) else [])
        except Exception:
            return cls()

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"entries": self.entries}, ensure_ascii=False, indent=2), encoding="utf-8")

    def match_event(self, ev: Dict[str, Any], max_hamming: int = 8) -> Optional[Dict[str, Any]]:
        pg = str(ev.get("phash_goc") or "")
        pl = str(ev.get("phash_lat") or "")
        if not pg and not pl:
            return None
        for row in self.entries:
            rg = str(row.get("phash_goc") or "")
            rl = str(row.get("phash_lat") or "")
            dists = [
                d
                for a, b in ((pg, rg), (pg, rl), (pl, rg), (pl, rl))
                if a and b
                for d in (phash_hamming_hex(a, b),)
            ]
            if dists and min(dists) <= max_hamming:
                return row
        return None

    def add_events(self, events: Sequence[Dict[str, Any]], episode_tag: str = "") -> None:
        for ev in events:
            pg = str(ev.get("phash_goc") or "")
            pl = str(ev.get("phash_lat") or "")
            if not pg and not pl:
                continue
            self.entries.append(
                {
                    "id": _event_id(ev),
                    "episode": episode_tag or str(ev.get("episode") or ""),
                    "nguon": _source_key(ev),
                    "phash_goc": pg,
                    "phash_lat": pl,
                }
            )


def compute_touchpoint_meta(
    motion_series: Sequence[Tuple[float, float]],
    rms_envelope: Sequence[float] = (),
    lap_series: Sequence[Tuple[float, float]] = (),
    salience_series: Sequence[Tuple[float, float]] = (),
    start_s: float = 0.0,
    dur_s: float = 0.0,
    hop_s: float = 0.05,
) -> Dict[str, Any]:
    """Compute lightweight multi-signal climax touchpoint metadata (~0.1ms)."""
    n_m = len(motion_series)
    if n_m == 0:
        t_def = round(float(start_s) + 0.62 * max(0.2, float(dur_s)), 3)
        return {
            "t_touch": t_def,
            "db_jump": 0.0,
            "peak_rms_db": -96.0,
            "motion_spike": 1.0,
            "visual_clarity": 0.0,
            "pre_clarity": 0.0,
            "post_clarity": 0.0,
            "subject_salience": 0.0,
            "speech_valleys": 0,
            "touch_strength": 0.0,
        }

    m_vals = np.asarray([float(v) for _, v in motion_series], dtype=np.float64)
    m_med = max(1.0, float(np.median(m_vals)))
    rms_arr = np.asarray(rms_envelope or [], dtype=np.float64)

    # Count speech/audio valley transitions
    speech_valleys = 0
    if rms_arr.size >= 4:
        med_r = float(np.median(rms_arr))
        below = rms_arr < max(1e-4, med_r * 0.65)
        for i in range(1, below.size):
            if not below[i - 1] and below[i]:
                speech_valleys += 1

    best_score = -1.0
    best_t = float(motion_series[int(np.argmax(m_vals))][0])
    best_db_jump = 0.0
    best_peak_rms_db = -96.0
    best_spike = 1.0

    for t_i, m_i in motion_series:
        spike = float(m_i) / m_med
        db_jump = 0.0
        peak_rms_db = -96.0
        if rms_arr.size >= 4 and hop_s > 0:
            ai = int(round((float(t_i) - float(start_s)) / hop_s))
            ai = max(0, min(rms_arr.size - 1, ai))
            lo_pre = max(0, ai - int(round(1.0 / hop_s)))
            hi_post = min(rms_arr.size, ai + int(round(0.4 / hop_s)) + 1)
            pre_rms = float(np.mean(rms_arr[lo_pre:max(lo_pre + 1, ai - 1)])) if ai > 0 else float(rms_arr[0])
            post_rms = float(np.max(rms_arr[max(0, ai - 1):hi_post]))
            pre_db = 20.0 * math.log10(max(1e-5, pre_rms))
            peak_rms_db = 20.0 * math.log10(max(1e-5, post_rms))
            db_jump = max(0.0, peak_rms_db - pre_db)
        comb = _clamp(spike / 4.0, 0.0, 1.5) * 0.60 + _clamp(db_jump / 18.0, 0.0, 1.5) * 0.40
        if comb > best_score:
            best_score = comb
            best_t = float(t_i)
            best_db_jump = db_jump
            best_peak_rms_db = peak_rms_db
            best_spike = spike

    pre_laps = [v for t, v in lap_series if t <= best_t]
    post_laps = [v for t, v in lap_series if t >= best_t]
    pre_clarity = _clamp((float(np.mean(pre_laps)) / 350.0) if pre_laps else 0.0, 0.0, 1.0)
    post_clarity = _clamp((float(np.mean(post_laps)) / 350.0) if post_laps else 0.0, 0.0, 1.0)
    visual_clarity = round(0.45 * pre_clarity + 0.55 * post_clarity, 3)
    sal_vals = [v for _, v in salience_series]
    subj_sal = round(_clamp(float(np.mean(sal_vals)) if sal_vals else 0.35, 0.0, 1.0), 3)

    strength = _clamp(
        0.38 * _clamp((best_spike - 1.0) / 3.0, 0.0, 1.0)
        + 0.27 * _clamp(best_db_jump / 16.0, 0.0, 1.0)
        + 0.20 * visual_clarity
        + 0.15 * subj_sal,
        0.0,
        1.0,
    )
    return {
        "t_touch": round(best_t, 3),
        "db_jump": round(best_db_jump, 2),
        "peak_rms_db": round(best_peak_rms_db, 2),
        "motion_spike": round(best_spike, 3),
        "visual_clarity": visual_clarity,
        "pre_clarity": round(pre_clarity, 3),
        "post_clarity": round(post_clarity, 3),
        "subject_salience": subj_sal,
        "speech_valleys": int(speech_valleys),
        "touch_strength": round(strength, 3),
    }


def _rolling_box_mean(arr: np.ndarray, win: int) -> np.ndarray:
    """Centered rolling mean of a 1D float array in O(N) via prefix sums."""
    n = int(arr.size)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    w = max(1, min(n, int(win)))
    half = w // 2
    csum = np.concatenate(([0.0], np.cumsum(arr, dtype=np.float64)))
    idx = np.arange(n)
    lo = np.maximum(0, idx - half)
    hi = np.minimum(n, lo + w)
    lo = np.maximum(0, hi - w)
    return (csum[hi] - csum[lo]) / np.maximum(1, hi - lo)


def compute_dense_hook_signals_from_arrays(
    frames_bgr: Sequence[np.ndarray],
    aud_rms_env: Sequence[float] = (),
    hop_s: float = 0.05,
    fps: float = 24000.0 / 1001.0,
    trim_edge_frames: int = 3,
    audio_peak_db: Optional[float] = None,
    diem_tieng: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute dense 24fps core-ROI motion, burst, darkness, clutter, and camera-hit signals."""
    n = len(frames_bgr)
    if n < 3:
        return {
            "fps": float(fps),
            "n_frames": n,
            "dur": round(n / max(1.0, fps), 3),
            "edge_frames": 0,
            "core_mads": [0.0] * n,
            "burst_05s": [0.0] * n,
            "burst_10s": [0.0] * n,
            "aud_frame_db": [-90.0] * n,
            "mad_mean_core": 0.0,
            "mad_p90_core": 0.0,
            "mad_max_core": 0.0,
            "hook_burst_mad": 0.0,
            "roll_05s_peak_sec": 0.0,
            "roll_05s_peak_val": 0.0,
            "roll_10s_peak_val": 0.0,
            "mean_luma": 0.0,
            "dark_ratio": 1.0,
            "lap_var_med": 0.0,
            "bottom_text_clutter": 0.0,
            "camera_approach_score": 0.0,
            "audio_peak_db": -90.0 if audio_peak_db is None else float(audio_peak_db),
            "diem_tieng": 0.0 if diem_tieng is None else float(diem_tieng),
        }

    grays: List[np.ndarray] = []
    for fr in frames_bgr:
        if fr.shape[0] != 90 or fr.shape[1] != 160:
            fr = cv2.resize(fr, (160, 90), interpolation=cv2.INTER_AREA)
        grays.append(cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY))

    mads = np.zeros(n, dtype=np.float64)
    center_mads = np.zeros(n, dtype=np.float64)
    outer_mads = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        g_cur = grays[i]
        g_prev = grays[i - 1]
        core_diff = cv2.absdiff(g_cur[10:76, 18:142], g_prev[10:76, 18:142])
        mads[i] = float(np.mean(core_diff))
        cen_diff = cv2.absdiff(g_cur[24:64, 46:114], g_prev[24:64, 46:114])
        center_mads[i] = float(np.mean(cen_diff))
        # Outer ring minus center estimates radial/approaching lens expansion
        c_sum = float(np.sum(core_diff))
        in_sum = float(np.sum(cen_diff))
        out_area = max(1, (66 * 124) - (40 * 68))
        outer_mads[i] = max(0.0, (c_sum - in_sum) / out_area)

    edge = trim_edge_frames if n > (trim_edge_frames * 2 + 12) else 0
    work_mads = mads.copy()
    if edge > 0:
        work_mads[: edge + 1] = 0.0
        work_mads[n - edge :] = 0.0

    win_05 = max(4, int(round(0.50 * fps)))
    win_10 = max(8, int(round(1.00 * fps)))
    b05 = _rolling_box_mean(work_mads, win_05)
    b10 = _rolling_box_mean(work_mads, win_10)

    core_slice = mads[edge + 1 : n - edge] if edge > 0 else mads[1:]
    if core_slice.size == 0:
        core_slice = mads[1:]

    mad_mean_core = float(np.mean(core_slice))
    mad_p90_core = float(np.percentile(core_slice, 90))
    mad_max_core = float(np.max(core_slice))
    pk05_i = int(np.argmax(b05))
    roll_05s_peak_sec = round(pk05_i / fps, 3)
    roll_05s_peak_val = float(b05[pk05_i])
    roll_10s_peak_val = float(np.max(b10))

    # Visual clarity, darkness & bottom hardcoded-text bar clutter across evenly spaced samples
    step = max(1, n // 12)
    sample_idx = list(range(edge, max(edge + 1, n - edge), step))[:12]
    lumas: List[float] = []
    darks: List[float] = []
    laps: List[float] = []
    clutters: List[float] = []
    for si in sample_idx:
        g = grays[si]
        core_g = g[10:76, 18:142]
        lumas.append(float(np.mean(core_g)))
        darks.append(float(np.mean(core_g < 32)))
        laps.append(float(cv2.Laplacian(core_g, cv2.CV_64F).var()))
        # Hardcoded captions sit in bottom band [68:86, 20:140]
        bot_band = g[68:86, 20:140]
        mid_band = g[28:54, 20:140]
        bot_gx = float(np.mean(np.abs(np.diff(bot_band.astype(np.int16), axis=1))))
        mid_gx = float(np.mean(np.abs(np.diff(mid_band.astype(np.int16), axis=1))))
        clutters.append(_clamp((bot_gx - mid_gx * 1.15) / 18.0, 0.0, 1.0))

    mean_luma = float(np.mean(lumas)) if lumas else 128.0
    dark_ratio = float(np.mean(darks)) if darks else 0.0
    lap_var_med = float(np.median(laps)) if laps else 80.0
    bottom_text_clutter = float(np.percentile(clutters, 70)) if clutters else 0.0

    # Audio envelope aligned to frame indices
    aud_arr = np.asarray(aud_rms_env or [], dtype=np.float64)
    aud_db = np.full(n, -90.0, dtype=np.float64)
    if aud_arr.size >= 2 and hop_s > 0:
        for fi in range(n):
            ai = min(aud_arr.size - 1, max(0, int(round((fi / fps) / hop_s))))
            aud_db[fi] = 20.0 * math.log10(max(1e-5, float(aud_arr[ai])))
    if audio_peak_db is None:
        audio_peak_db = float(np.max(aud_db)) if aud_arr.size >= 2 else -90.0
    if diem_tieng is None:
        diem_tieng = _clamp((audio_peak_db + 40.0) * 2.5, 0.0, 100.0) if audio_peak_db > -55.0 else 0.0

    # Camera-approach / POV lens-impact score: high outer-ring expansion + late acceleration into burst peak
    b_outer = _rolling_box_mean(outer_mads, win_05)
    b_cen = _rolling_box_mean(center_mads, win_05)
    lo_pk = max(0, pk05_i - win_05 // 2)
    hi_pk = min(n, pk05_i + win_05 // 2 + 1)
    peak_outer = float(np.mean(b_outer[lo_pk:hi_pk]))
    peak_cen = float(np.mean(b_cen[lo_pk:hi_pk]))
    # Compare energy just before peak vs earlier baseline (approaching ramp)
    pre_end = max(edge + 2, pk05_i)
    pre_start = max(edge, pre_end - win_10)
    ramp_ratio = float(np.mean(work_mads[max(edge, pk05_i - win_05 // 2) : hi_pk])) / max(
        0.8, float(np.mean(work_mads[pre_start : max(pre_start + 1, pre_end - win_05 // 2)]))
    )
    outer_expand = _clamp(peak_outer / max(1.0, peak_cen * 0.95), 0.0, 1.5)
    camera_approach = _clamp(
        0.45 * _clamp(roll_05s_peak_val / 20.0, 0.0, 1.0)
        + 0.35 * _clamp((outer_expand - 0.55) / 0.75, 0.0, 1.0)
        + 0.20 * _clamp((ramp_ratio - 1.0) / 2.0, 0.0, 1.0),
        0.0,
        1.0,
    )

    # Compact 24-bin core Hue+Sat signature at climax peak frame for visual theme diversity
    pk_bgr = frames_bgr[min(len(frames_bgr) - 1, max(0, pk05_i))]
    if pk_bgr.shape[0] != 90 or pk_bgr.shape[1] != 160:
        pk_bgr = cv2.resize(pk_bgr, (160, 90), interpolation=cv2.INTER_AREA)
    pk_hsv = cv2.cvtColor(pk_bgr[10:76, 18:142], cv2.COLOR_BGR2HSV)
    h_hist = cv2.calcHist([pk_hsv], [0], None, [16], [0, 180]).flatten()
    s_hist = cv2.calcHist([pk_hsv], [1], None, [8], [0, 256]).flatten()
    vs_raw = np.concatenate([h_hist, s_hist]).astype(np.float64)
    vs_norm = vs_raw / max(1e-6, float(np.linalg.norm(vs_raw)))

    return {
        "fps": round(float(fps), 4),
        "n_frames": int(n),
        "dur": round(n / fps, 3),
        "edge_frames": int(edge),
        "core_mads": [round(float(x), 3) for x in mads],
        "burst_05s": [round(float(x), 3) for x in b05],
        "burst_10s": [round(float(x), 3) for x in b10],
        "aud_frame_db": [round(float(x), 2) for x in aud_db],
        "mad_mean_core": round(mad_mean_core, 3),
        "mad_p90_core": round(mad_p90_core, 3),
        "mad_max_core": round(mad_max_core, 3),
        "hook_burst_mad": round(roll_05s_peak_val, 3),
        "roll_05s_peak_sec": roll_05s_peak_sec,
        "roll_05s_peak_val": round(roll_05s_peak_val, 3),
        "roll_10s_peak_val": round(roll_10s_peak_val, 3),
        "mean_luma": round(mean_luma, 2),
        "dark_ratio": round(dark_ratio, 3),
        "lap_var_med": round(lap_var_med, 2),
        "bottom_text_clutter": round(bottom_text_clutter, 3),
        "camera_approach_score": round(camera_approach, 3),
        "audio_peak_db": round(float(audio_peak_db), 2),
        "diem_tieng": round(float(diem_tieng), 2),
        "visual_sig": [round(float(v), 4) for v in vs_norm],
    }


def analyze_dense_hook_signals(
    video_path: str | Path,
    trim_edge_frames: int = 3,
    target_fps: float = 24000.0 / 1001.0,
) -> Dict[str, Any]:
    """Decode one video once at 24fps 160x90 + 16kHz audio and extract dense hook signals."""
    vp = str(video_path)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "2",
        "-t",
        "35",
        "-i",
        vp,
        "-vf",
        "scale=160:90",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    raw = subprocess.run(cmd, capture_output=True, timeout=25).stdout
    fb = 160 * 90 * 3
    n = len(raw) // fb
    if n < 3:
        return compute_dense_hook_signals_from_arrays([], fps=target_fps, trim_edge_frames=trim_edge_frames)

    frames = np.frombuffer(raw[: n * fb], dtype=np.uint8).reshape((n, 90, 160, 3))
    aud = analyze_audio_activity(vp, hop_s=0.05)
    sig = compute_dense_hook_signals_from_arrays(
        frames,
        aud_rms_env=aud.get("rms_envelope") or (),
        hop_s=float(aud.get("hop_s") or 0.05),
        fps=target_fps,
        trim_edge_frames=trim_edge_frames,
        audio_peak_db=float(aud.get("peak_db", -90.0)),
        diem_tieng=float(aud.get("diem_tieng", 0.0)),
    )
    sig["video_path"] = vp
    return sig


def find_best_hook_window(
    signals: Dict[str, Any],
    role: str = "montage",
    target_dur: float = 1.0,
    part_a_dur: Optional[float] = None,
    part_b_dur: Optional[float] = None,
) -> Dict[str, Any]:
    """Select frame-accurate [in_sec..out_sec] (and split_sec for Cold Open / Finale) around real climax."""
    fps = max(1.0, float(signals.get("fps") or (24000.0 / 1001.0)))
    mads = np.asarray(signals.get("core_mads") or [], dtype=np.float64)
    n = int(mads.size)
    if n < 6:
        d = float(signals.get("dur") or max(0.5, target_dur))
        res: Dict[str, Any] = {
            "role": role,
            "in_sec": 0.0,
            "out_sec": round(min(d, target_dur), 3),
            "seg_mad_mean": 0.0,
            "seg_mad_max": 0.0,
            "peak_sec": round(0.5 * min(d, target_dur), 3),
            "peak_rel": 0.5,
            "hits_peak": False,
        }
        if role in ("cold_open", "finale"):
            res["split_sec"] = round(res["out_sec"] * 0.5, 3)
            res["part_a_mad"] = 0.0
            res["part_b_mad"] = 0.0
        return res

    b05 = np.asarray(signals.get("burst_05s") or mads, dtype=np.float64)
    aud_db = np.asarray(signals.get("aud_frame_db") or np.full(n, -90.0), dtype=np.float64)
    edge = int(signals.get("edge_frames") or 0)
    roll_pk_t = float(signals.get("roll_05s_peak_sec") or 0.0)
    aud_norm = np.clip((aud_db + 38.0) / 32.0, 0.0, 1.0)
    b05_ref = max(4.0, float(np.percentile(b05[edge : max(edge + 1, n - edge)], 90)))
    fused = 0.78 * (b05 / b05_ref) + 0.22 * aud_norm

    lo_bound = edge if (n - 2 * edge) >= 10 else 0
    hi_bound = n - edge if (n - 2 * edge) >= 10 else n
    avail = max(6, hi_bound - lo_bound)

    if role in ("cold_open", "finale"):
        pA_s = float(part_a_dur if part_a_dur is not None else (1.42 if role == "cold_open" else 1.15))
        pB_s = float(part_b_dur if part_b_dur is not None else (1.75 if role == "cold_open" else 1.15))
        fA = max(6, int(round(pA_s * fps)))
        fB = max(6, int(round(pB_s * fps)))
        fTot = fA + fB
        if fTot > avail:
            if fTot > n - 2:
                scale = max(10, n - 2) / float(fTot)
                fA = max(5, int(round(fA * scale)))
                fB = max(5, int(round(fB * scale)))
                fTot = fA + fB
            lo_bound = 0
            hi_bound = n
        max_i0 = max(lo_bound, hi_bound - fTot)
        best_score = -1e9
        best_i0 = lo_bound

        for i0 in range(lo_bound, max_i0 + 1):
            i_sp = min(n - 2, i0 + fA)
            i1 = min(n, i0 + fTot)
            segA = mads[max(1, i0 + 1) : i_sp]
            segB = mads[max(1, i_sp) : i1]
            if segA.size == 0 or segB.size == 0:
                continue
            mad_A = float(np.mean(segA))
            mad_B = float(np.mean(segB))
            max_B = float(np.max(segB))
            burst_B = float(np.max(b05[i_sp:i1]))
            # Climax position inside [i0..i1] using fused visual+audio envelope
            pk_local = int(np.argmax(fused[i0:i1]))
            pk_i = i0 + pk_local
            pk_rel_all = pk_local / max(1, (i1 - i0 - 1))
            pk_in_B = (pk_i - i_sp) / max(1, (i1 - i_sp - 1))

            # Intro Train Split Rule: Part A builds setup -> Part B delivers impact (pk_in_B ~ 0.15..0.75)
            if i_sp <= pk_i <= i1 - max(2, fB // 6):
                place_bonus = 14.0 * math.exp(-0.5 * ((pk_in_B - 0.42) / 0.28) ** 2)
            elif i_sp - 2 <= pk_i < i_sp:
                place_bonus = -4.0
            elif pk_i < i_sp - 2:
                place_bonus = -22.0
            else:
                place_bonus = -10.0

            surge = _clamp(mad_B / max(0.8, mad_A), 0.3, 2.8)
            surge_score = (surge * 5.0) if mad_B >= mad_A * 0.90 else -9.0
            calm_setup = 1.5 if (role == "cold_open" and 0.6 <= mad_A <= mad_B * 0.95) else (0.0 if mad_A >= 0.4 else -4.0)
            tail_sub = segB[max(1, int(segB.size * 0.65)) :]
            aftermath_pen = -3.5 if (tail_sub.size >= 2 and float(np.mean(tail_sub)) < 0.22 * max(1.0, max_B)) else 0.0
            aud_B_pk = float(np.max(aud_norm[i_sp:i1])) if i1 > i_sp else 0.0

            sc = (
                0.45 * mad_B
                + 0.35 * burst_B
                + 0.15 * min(max_B, 60.0) / 3.0
                + aud_B_pk * 3.5
                + place_bonus
                + surge_score
                + calm_setup
                + aftermath_pen
            )
            if sc > best_score:
                best_score = sc
                best_i0 = i0

        i0 = best_i0
        i_sp = min(n - 2, i0 + fA)
        i1 = min(n, i0 + fTot)
        seg_all = mads[max(1, i0 + 1) : i1]
        mad_A = float(np.mean(mads[max(1, i0 + 1) : i_sp])) if i_sp > i0 + 1 else 0.0
        mad_B = float(np.mean(mads[max(1, i_sp) : i1])) if i1 > i_sp else 0.0
        pk_local = int(np.argmax(b05[i0:i1]))
        pk_i = i0 + pk_local
        in_s = round(i0 / fps, 3)
        split_s = round(i_sp / fps, 3)
        out_s = round(i1 / fps, 3)
        return {
            "role": role,
            "in_sec": in_s,
            "split_sec": split_s,
            "out_sec": out_s,
            "part_a_dur": round(split_s - in_s, 3),
            "part_b_dur": round(out_s - split_s, 3),
            "part_a_mad": round(mad_A, 2),
            "part_b_mad": round(mad_B, 2),
            "seg_mad_mean": round(float(np.mean(seg_all)) if seg_all.size else 0.0, 2),
            "seg_mad_max": round(float(np.max(seg_all)) if seg_all.size else 0.0, 2),
            "peak_sec": round(pk_i / fps, 3),
            "peak_rel": round(pk_local / max(1, (i1 - i0 - 1)), 3),
            "audio_peak_db": round(float(np.max(aud_db[i0:i1])), 2),
            "hits_peak": bool(in_s - 0.35 <= roll_pk_t <= out_s + 0.35),
        }

    # Single-window slicing: "montage" or "micro_hit"
    fLen = max(6, int(round(max(0.35, float(target_dur)) * fps)))
    if fLen > avail:
        lo_bound = 0
        hi_bound = n
        fLen = min(n - 1, fLen)
    max_i0 = max(lo_bound, hi_bound - fLen)
    pk_prior = 0.50 if role == "micro_hit" else 0.56
    pk_sigma = 0.22 if role == "micro_hit" else 0.25
    best_score = -1e9
    best_i0 = lo_bound

    for i0 in range(lo_bound, max_i0 + 1):
        i1 = min(n, i0 + fLen)
        seg = mads[max(1, i0 + 1) : i1]
        if seg.size == 0:
            continue
        seg_mean = float(np.mean(seg))
        seg_max = float(np.max(seg))
        seg_burst = float(np.max(b05[i0:i1]))
        aud_pk = float(np.max(aud_norm[i0:i1]))
        pk_local = int(np.argmax(fused[i0:i1]))
        pk_rel = pk_local / max(1, (i1 - i0 - 1))
        # Reward impact peak near center-right (0.40..0.78), penalize edge aftermath/pre-impact
        shape_mult = 0.55 + 0.65 * math.exp(-0.5 * ((pk_rel - pk_prior) / pk_sigma) ** 2)
        base_energy = (
            (0.42 * seg_mean + 0.43 * seg_burst + 0.15 * min(seg_max, 60.0) / 2.5)
            if role == "micro_hit"
            else (0.50 * seg_mean + 0.35 * seg_burst + 0.15 * min(seg_max, 60.0) / 2.8)
        )
        sc = base_energy * shape_mult + aud_pk * 2.5
        if sc > best_score:
            best_score = sc
            best_i0 = i0

    i0 = best_i0
    i1 = min(n, i0 + fLen)
    seg = mads[max(1, i0 + 1) : i1]
    pk_local = int(np.argmax(b05[i0:i1]))
    in_s = round(i0 / fps, 3)
    out_s = round(i1 / fps, 3)
    return {
        "role": role,
        "in_sec": in_s,
        "out_sec": out_s,
        "seg_mad_mean": round(float(np.mean(seg)) if seg.size else 0.0, 2),
        "seg_mad_max": round(float(np.max(seg)) if seg.size else 0.0, 2),
        "peak_sec": round((i0 + pk_local) / fps, 3),
        "peak_rel": round(pk_local / max(1, (i1 - i0 - 1)), 3),
        "audio_peak_db": round(float(np.max(aud_db[i0:i1])), 2),
        "hits_peak": bool(in_s - 0.35 <= roll_pk_t <= out_s + 0.35),
    }


def detect_freeze_and_bumper(
    sampled_grays: Sequence[Tuple[float, np.ndarray]],
    dur_s: float,
    freeze_diff_thresh: float = 0.85,
    flat_std_thresh: float = 12.0,
) -> Dict[str, Any]:
    """Detect static head/tail freeze-frame holds & flat-card bumpers from 160x90 grays."""
    if len(sampled_grays) < 3 or dur_s <= 0.5:
        return {
            "freeze_head_s": 0.0,
            "freeze_tail_s": 0.0,
            "has_bumper_head": False,
            "has_bumper_tail": False,
            "bumper_head_s": 0.0,
            "bumper_tail_s": 0.0,
        }

    # Head static freeze hold (adjacent sample abs diff < threshold)
    freeze_head_s = 0.0
    t0 = float(sampled_grays[0][0])
    for i in range(1, len(sampled_grays)):
        d = float(np.mean(cv2.absdiff(sampled_grays[i][1], sampled_grays[i - 1][1])))
        if d < freeze_diff_thresh:
            freeze_head_s = float(sampled_grays[i][0]) - t0
        else:
            break

    # Tail static freeze hold (trailing identical/comment hold card)
    freeze_tail_s = 0.0
    t_last = float(sampled_grays[-1][0])
    for i in range(len(sampled_grays) - 1, 0, -1):
        d = float(np.mean(cv2.absdiff(sampled_grays[i][1], sampled_grays[i - 1][1])))
        if d < freeze_diff_thresh:
            freeze_tail_s = t_last - float(sampled_grays[i - 1][0])
        else:
            break

    # Flat-card bumpers at head/tail (low spatial std < 12.0 up to <= 1.5s)
    bumper_head_s = 0.0
    for t_i, g_i in sampled_grays:
        if t_i - t0 > 1.5:
            break
        if float(np.std(g_i)) < flat_std_thresh:
            bumper_head_s = max(bumper_head_s, float(t_i) - t0 + 0.15)
        else:
            break

    bumper_tail_s = 0.0
    for t_i, g_i in reversed(sampled_grays):
        if t_last - t_i > 1.5:
            break
        if float(np.std(g_i)) < flat_std_thresh:
            bumper_tail_s = max(bumper_tail_s, t_last - float(t_i) + 0.15)
        else:
            break

    return {
        "freeze_head_s": round(freeze_head_s, 3) if freeze_head_s >= 1.1 else 0.0,
        "freeze_tail_s": round(freeze_tail_s, 3) if freeze_tail_s >= 1.2 else 0.0,
        "has_bumper_head": bumper_head_s >= 0.25,
        "has_bumper_tail": bumper_tail_s >= 0.25,
        "bumper_head_s": round(bumper_head_s, 3) if bumper_head_s >= 0.25 else 0.0,
        "bumper_tail_s": round(bumper_tail_s, 3) if bumper_tail_s >= 0.25 else 0.0,
    }


def analyze_clip_single_pass(
    video_path: str,
    sample_fps: float = 3.5,
) -> Optional[Dict[str, Any]]:
    """Single-pass lightweight OpenCV + ffmpeg PCM clip probe (~3-5x faster than multi-pass)."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 23.976)
        if fps <= 1.0:
            fps = 23.976
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if n_frames <= 0:
            return None
        dur = n_frames / fps
        if dur <= 0.1:
            return None

        target_samples = max(8, min(64, int(round(dur * sample_fps))))
        step = max(1, n_frames // target_samples)
        mid_idx = max(0, min(n_frames - 1, n_frames // 2))

        sampled: List[Tuple[int, float, np.ndarray]] = []
        mid_full: Optional[np.ndarray] = None
        if n_frames <= 1800:
            f_idx = 0
            while f_idx < n_frames:
                need_read = (f_idx % step == 0) or (f_idx == mid_idx)
                if not need_read:
                    if not cap.grab():
                        break
                    f_idx += 1
                    continue
                ok, fr = cap.read()
                if not ok or fr is None:
                    break
                if f_idx == mid_idx or mid_full is None:
                    mid_full = fr
                small = cv2.resize(fr, (160, 90), interpolation=cv2.INTER_AREA)
                sampled.append((f_idx, f_idx / fps, small))
                f_idx += 1
        else:
            sample_indices = sorted(set([int(x) for x in np.linspace(0, max(0, n_frames - 1), target_samples)] + [mid_idx]))
            for s_idx in sample_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, s_idx)
                ok, fr = cap.read()
                if not ok or fr is None:
                    continue
                if s_idx == mid_idx or mid_full is None:
                    mid_full = fr
                small = cv2.resize(fr, (160, 90), interpolation=cv2.INTER_AREA)
                sampled.append((s_idx, s_idx / fps, small))
    finally:
        cap.release()

    if mid_full is None or not sampled:
        return None

    has_blur, box, norm_box = extract_active_content_box(mid_full)
    roi_mid = extract_center_roi(mid_full, box)
    lap_var = round(float(cv2.Laplacian(cv2.cvtColor(roi_mid, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()), 2)
    ph_goc, ph_lat = compute_dual_phash(roi_mid)

    # 4-beat sidebar crop consistency
    beat_fracs = (0.15, 0.40, 0.65, 0.88)
    vien_4_beat_pct: List[float] = []
    for bf in beat_fracs:
        s_i = min(len(sampled) - 1, max(0, int(round(bf * (len(sampled) - 1)))))
        fr_s = sampled[s_i][2]
        _, sbox, _ = extract_active_content_box(fr_s)
        sw = max(1, fr_s.shape[1])
        vpct = round(max(0.0, (1.0 - (sbox[2] / sw))) * 100.0, 1)
        vien_4_beat_pct.append(vpct)
    layout_shift_pct = round(max(vien_4_beat_pct) - min(vien_4_beat_pct), 1) if vien_4_beat_pct else 0.0

    # Motion, clarity, salience & freeze/bumper series in one loop
    rx0, ry0, rw, rh = norm_box
    sampled_roi_grays: List[Tuple[float, np.ndarray]] = []
    lap_series: List[Tuple[float, float]] = []
    sal_series: List[Tuple[float, float]] = []
    motion_series: List[Tuple[float, float]] = []
    prev_gray: Optional[np.ndarray] = None

    for _idx, t_s, sm_bgr in sampled:
        sh, sw = sm_bgr.shape[:2]
        x1 = max(0, min(sw - 4, int(round(rx0 * sw))))
        y1 = max(0, min(sh - 4, int(round(ry0 * sh))))
        x2 = max(x1 + 4, min(sw, int(round((rx0 + rw) * sw))))
        y2 = max(y1 + 4, min(sh, int(round((ry0 + rh) * sh))))
        roi_sm = sm_bgr[y1:y2, x1:x2]
        gray_sm = cv2.resize(cv2.cvtColor(roi_sm, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA)
        sampled_roi_grays.append((t_s, gray_sm))

        lv = float(cv2.Laplacian(gray_sm, cv2.CV_64F).var())
        lap_series.append((t_s, lv))
        center_crop = gray_sm[20:70, 40:120]
        sal_val = float(np.std(center_crop)) / max(1.0, float(np.std(gray_sm)) + 15.0)
        sal_series.append((t_s, _clamp(sal_val, 0.0, 1.0)))

        if prev_gray is not None:
            diff = float(np.mean(cv2.absdiff(gray_sm, prev_gray)))
            motion_series.append((round(t_s, 3), round(diff, 3)))
        prev_gray = gray_sm

    # Exclude head/tail cut transition bleeds (<0.14s or >dur-0.14s) when interior frames exist
    interior_motion = (
        [(t_s, v) for t_s, v in motion_series if 0.14 <= t_s <= (dur - 0.14)]
        if dur >= 1.5
        else []
    )
    active_motion = interior_motion if len(interior_motion) >= 3 else motion_series

    mean_luma = (
        round(float(np.mean([float(np.mean(g)) for _, g in sampled_roi_grays])), 2)
        if sampled_roi_grays
        else 128.0
    )
    dark_ratio = (
        round(float(np.mean([float(np.mean(g < 32)) for _, g in sampled_roi_grays])), 3)
        if sampled_roi_grays
        else 0.0
    )

    if active_motion:
        vals = [v for _, v in active_motion]
        dong_p95 = round(float(np.percentile(vals, 95)), 3)
        dinh_giay = round(max(active_motion, key=lambda p: p[1])[0], 3)
        hook_burst_mad = round(float(np.percentile(vals, 85)), 3)
    else:
        dong_p95 = 0.0
        dinh_giay = round(0.62 * dur, 3)
        hook_burst_mad = 0.0

    fb = detect_freeze_and_bumper(sampled_roi_grays, dur_s=dur)
    aud = analyze_audio_activity(str(video_path))
    touch = compute_touchpoint_meta(
        motion_series=active_motion,
        rms_envelope=aud.get("rms_envelope") or (),
        lap_series=lap_series,
        salience_series=sal_series,
        start_s=0.0,
        dur_s=dur,
        hop_s=float(aud.get("hop_s") or 0.05),
    )
    if touch.get("touch_strength", 0.0) >= 0.45:
        dinh_giay = float(touch["t_touch"])

    return {
        "dur": round(dur, 3),
        "dinh_giay": round(dinh_giay, 3),
        "dong_p95": dong_p95,
        "hook_burst_mad": hook_burst_mad,
        "mean_luma": mean_luma,
        "dark_ratio": dark_ratio,
        "aud": aud,
        "lap_var": lap_var,
        "layout_norm": tuple(round(float(v), 4) for v in norm_box),
        "has_blur_borders": bool(has_blur),
        "vien_4_beat_pct": vien_4_beat_pct,
        "vien_max_pct": max(vien_4_beat_pct) if vien_4_beat_pct else 0.0,
        "layout_shift_pct": layout_shift_pct,
        "has_layout_shift": layout_shift_pct >= 15.0,
        "phash_goc": ph_goc,
        "phash_lat": ph_lat,
        "touchpoint_meta": touch,
        **fb,
    }


def scrub_events_fast(
    events: Sequence[Dict[str, Any]],
    trim_freeze: bool = True,
    trim_bumper: bool = True,
    min_remaining_s: float = 1.8,
) -> List[Dict[str, Any]]:
    """Lightweight Moment Surgeon V2: trim frozen comment tails & flat bumper cards cleanly."""
    cleaned: List[Dict[str, Any]] = []
    for raw in events:
        ev = dict(raw)
        s = float(ev.get("start", 0.0))
        e = float(ev.get("end", s + _event_duration(ev)))
        dur = max(0.0, e - s)
        dinh = float(ev.get("dinh_giay") or (s + 0.62 * dur))
        trim_notes: List[str] = []

        if trim_bumper:
            bh = float(ev.get("bumper_head_s") or 0.0)
            if 0.2 <= bh <= 1.5 and (e - (s + bh)) >= min_remaining_s and (s + bh) < dinh - 0.35:
                s = round(s + bh, 3)
                ev["cat_dau"] = round(float(ev.get("cat_dau") or 0.0) + bh, 3)
                trim_notes.append(f"bumper_head:-{bh:.2f}s")
            bt = float(ev.get("bumper_tail_s") or 0.0)
            if 0.2 <= bt <= 1.5 and ((e - bt) - s) >= min_remaining_s and (e - bt) >= dinh + 0.4:
                e = round(e - bt, 3)
                ev["cat_cuoi"] = round(float(ev.get("cat_cuoi") or 0.0) + bt, 3)
                trim_notes.append(f"bumper_tail:-{bt:.2f}s")

        if trim_freeze:
            fh = float(ev.get("freeze_head_s") or 0.0)
            if fh >= 1.1:
                max_h = max(0.0, min(dinh - 0.35 - s, (e - s) - min_remaining_s))
                cut_h = round(min(max(0.0, fh - 0.25), max_h), 3)
                if cut_h >= 0.4:
                    s = round(s + cut_h, 3)
                    ev["cat_dau"] = round(float(ev.get("cat_dau") or 0.0) + cut_h, 3)
                    trim_notes.append(f"freeze_head:-{cut_h:.2f}s")
            ft = float(ev.get("freeze_tail_s") or 0.0)
            if ft >= 1.2:
                max_t = max(0.0, e - max(s + min_remaining_s, dinh + 0.35))
                cut_t = round(min(max(0.0, ft - 0.25), max_t), 3)
                if cut_t >= 0.4:
                    e = round(e - cut_t, 3)
                    ev["cat_cuoi"] = round(float(ev.get("cat_cuoi") or 0.0) + cut_t, 3)
                    trim_notes.append(f"freeze_tail:-{cut_t:.2f}s")

        ev["start"] = round(s, 3)
        ev["end"] = round(e, 3)
        ev["dai"] = round(max(0.0, e - s), 3)
        if trim_notes:
            ev["surgeon_trims"] = trim_notes
        ev["moc_chup"] = compute_4beat_timestamps(ev)
        cleaned.append(ev)
    return cleaned


def assign_hook_roles(hooks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign rhythm & narrative roles to selected Hooks (3-role diversity for multi-hook)."""
    items = [dict(h) for h in hooks]
    if not items:
        return items
    if len(items) == 1:
        items[0]["hook_vai_tro"] = "primary_hook"
        items[0]["hook_nhip"] = "punchy"
        return items

    if len(items) == 3:
        by_dur = sorted(range(3), key=lambda i: _event_duration(items[i]))
        roles = {}
        roles[by_dur[0]] = ("kinetic_jab", "short")
        remaining = [i for i in range(3) if i != by_dur[0]]
        remaining.sort(key=lambda i: float((items[i].get("touchpoint_meta") or {}).get("touch_strength") or items[i].get("diem_cuoi") or 0.0), reverse=True)
        roles[remaining[0]] = ("cliffhanger_drop", "long" if _event_duration(items[remaining[0]]) >= 4.5 else "medium")
        roles[remaining[1]] = ("story_igniter", "medium")
        for idx in range(3):
            items[idx]["hook_vai_tro"], items[idx]["hook_nhip"] = roles[idx]
        ordered_roles = {"story_igniter": 0, "kinetic_jab": 1, "cliffhanger_drop": 2}
        items.sort(key=lambda x: ordered_roles.get(x["hook_vai_tro"], 9))
        return items

    cycle = [("story_igniter", "medium"), ("kinetic_jab", "short"), ("cliffhanger_drop", "long")]
    for i, item in enumerate(items):
        item["hook_vai_tro"], item["hook_nhip"] = cycle[i % len(cycle)]
    return items


# ============================================================================
# PART 2: CHAM CANH BANG MAT AI (4-Beat Grid & Rubric Scorer)
# ============================================================================


def compute_4beat_timestamps(event: Dict[str, Any]) -> List[float]:
    """Compute strictly increasing 4-Beat timestamps [Setup, Escalation, Climax, Reaction]."""
    start = float(event["start"] if "start" in event else event.get("bat_dau", 0.0))
    if "end" in event:
        end = float(event["end"])
    elif "ket_thuc" in event:
        end = float(event["ket_thuc"])
    else:
        end = start + float(event.get("dai", 0.0))
    dai = max(0.4, end - start)

    b1 = start + min(dai * 0.20, max(0.18, 0.08 * dai))
    b4 = end - min(dai * 0.20, max(0.18, 0.08 * dai))

    raw_peak = event.get("va_cham_giay") or event.get("dinh_giay") or (start + 0.62 * dai)
    b3 = _clamp(float(raw_peak), b1 + 0.28 * (b4 - b1), b4 - 0.15 * (b4 - b1))
    b2 = b1 + 0.50 * (b3 - b1)

    return [round(b1, 3), round(b2, 3), round(b3, 3), round(b4, 3)]


def _fit_tile(frame_bgr: np.ndarray, tile_w: int, tile_h: int) -> np.ndarray:
    """Resize preserving aspect ratio with dark letterboxing inside (tile_w, tile_h)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
    h, w = frame_bgr.shape[:2]
    scale = min(tile_w / max(1, w), tile_h / max(1, h))
    nw, nh = max(2, int(round(w * scale))), max(2, int(round(h * scale)))
    resized = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
    ox, oy = (tile_w - nw) // 2, (tile_h - nh) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized
    return canvas


def _default_frame_reader(video_path: str, timestamps: Sequence[float], event_start: float = 0.0) -> List[np.ndarray]:
    """Read raw BGR frames at exact millisecond timestamps via OpenCV (auto-localizes pre-sliced clips)."""
    cap = cv2.VideoCapture(str(video_path))
    frames: List[np.ndarray] = []
    if not cap.isOpened():
        return [np.zeros((240, 320, 3), dtype=np.uint8) for _ in timestamps]
    try:
        fps_c = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        nfc = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        fdur = (nfc / fps_c) if (fps_c > 0 and nfc > 0) else 0.0
        eff_times = [float(t) for t in timestamps]
        if fdur > 0.25 and eff_times and max(eff_times) > fdur + 0.25:
            if event_start > 0.0 and max(t - event_start for t in eff_times) <= fdur + 0.2:
                eff_times = [max(0.0, min(fdur - 0.05, t - event_start)) for t in eff_times]
            else:
                eff_times = [round(fdur * f, 3) for f in (0.12, 0.38, 0.65, 0.88)][: len(eff_times)]
        for t in eff_times:
            cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000.0)
            ok, fr = cap.read()
            if not ok or fr is None:
                frames.append(np.zeros((240, 320, 3), dtype=np.uint8))
            else:
                frames.append(fr)
    finally:
        cap.release()
    return frames


def generate_4beat_contact_sheets(
    events: Sequence[Dict[str, Any]],
    out_dir: str,
    video_resolver: Optional[Callable[[Dict[str, Any]], str]] = None,
    frame_reader: Optional[Callable[[str, Sequence[float]], List[np.ndarray]]] = None,
    dai_min: float = 1.8,
    sort_by_motion: bool = True,
    tile_w: int = 300,
    tile_h: int = 240,
    cols: int = 2,
    rows: int = 4,
    include_labeled: bool = False,
) -> Dict[str, Any]:
    """Generate motion-sorted 2x4 4-Beat contact sheets (luoi_NN.jpg) and chi_muc.json.

    Each event cell displays 4 cropped beat frames labeled 1..4 in yellow with a
    metadata header (#id, [CROP|16:9], dur, Mot, Aud, file, timestamp).
    """
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    candidates = [dict(e) for e in events if _event_duration(e) >= dai_min and (include_labeled or not e.get("loai"))]
    if sort_by_motion:
        candidates.sort(key=lambda e: float(e.get("dong_p95") or 0.0), reverse=True)

    reader = frame_reader or _default_frame_reader
    per_sheet = max(1, cols * rows)
    header_h = 34
    cell_w = tile_w * 4
    cell_h = header_h + tile_h
    pad = 10

    sheet_paths: List[str] = []
    index_events: List[Dict[str, Any]] = []

    for sheet_idx, offset in enumerate(range(0, len(candidates), per_sheet), start=1):
        chunk = candidates[offset : offset + per_sheet]
        canvas_w = cols * cell_w + (cols + 1) * pad
        canvas_h = rows * cell_h + (rows + 1) * pad
        canvas = np.full((canvas_h, canvas_w, 3), 24, dtype=np.uint8)

        for local_i, ev in enumerate(chunk):
            r = local_i // cols
            c = local_i % cols
            x0 = pad + c * (cell_w + pad)
            y0 = pad + r * (cell_h + pad)

            moc = compute_4beat_timestamps(ev)
            ev["moc_chup"] = moc
            vpath = video_resolver(ev) if video_resolver else str(ev.get("path") or ev.get("nguon") or "")
            raw_frames = frame_reader(vpath, moc) if frame_reader is not None else _default_frame_reader(vpath, moc, event_start=float(ev.get("start") or 0.0))

            # Determine active box from beat frames to crop blurred/dark sidebars uniformly
            sample_fr = raw_frames[min(2, len(raw_frames) - 1)] if raw_frames else None
            has_crop, box, _ = extract_active_content_box(sample_fr) if sample_fr is not None else (False, (0, 0, 0, 0), (0.0, 0.0, 1.0, 1.0))
            tag = "CROP" if (has_crop or _aspect_kind(ev) == "vien_mo") else "16:9"

            vien_list = ev.get("vien_4_beat_pct")
            if not vien_list and raw_frames:
                vien_list = []
                for rf in raw_frames[:4]:
                    _, b_rf, _ = extract_active_content_box(rf)
                    fw_rf = max(1, rf.shape[1])
                    vien_list.append(round(max(0.0, (1.0 - (b_rf[2] / fw_rf))) * 100.0, 1))
                ev["vien_4_beat_pct"] = vien_list
            vien_max = max(vien_list) if vien_list else 0.0

            flags_txt = ""
            if ev.get("has_bumper_head") or ev.get("has_bumper_tail"):
                flags_txt += " [BUMPER!]"
            if float(ev.get("freeze_tail_s") or 0.0) >= 1.2:
                flags_txt += " [FREEZE!]"
            if ev.get("before_after_role"):
                flags_txt += f" [{str(ev['before_after_role']).upper()}]"

            # Draw dark header bar
            cv2.rectangle(canvas, (x0, y0), (x0 + cell_w, y0 + header_h), (18, 22, 32), -1)
            mm, ss = divmod(int(float(ev["start"])), 60)
            mot = int(round(float(ev.get("dong_p95") or 0)))
            aud = int(round(float(ev.get("diem_tieng") or 0)))
            src_name = Path(str(ev.get("nguon") or vpath)).stem[:18]
            eid = _event_id(ev, offset + local_i + 1)
            label = f"#{eid} [{tag}] {_event_duration(ev):.1f}s | Mot:{mot} Aud:{aud} Vien:{vien_max:.0f}% | {src_name} t={mm:02d}:{ss:02d}{flags_txt}"
            cv2.putText(canvas, label, (x0 + 8, y0 + 23), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (235, 240, 255), 1, cv2.LINE_AA)

            # Render 4 beat sub-frames
            for bi in range(4):
                fr = raw_frames[bi] if bi < len(raw_frames) else np.zeros((240, 320, 3), dtype=np.uint8)
                if has_crop and box[2] > 16 and box[3] > 16:
                    bx, by, bw, bh = box
                    fh, fw = fr.shape[:2]
                    fr_crop = fr[max(0, by) : min(fh, by + bh), max(0, bx) : min(fw, bx + bw)]
                else:
                    fr_crop = fr
                tile = _fit_tile(fr_crop, tile_w, tile_h)
                tx = x0 + bi * tile_w
                ty = y0 + header_h
                canvas[ty : ty + tile_h, tx : tx + tile_w] = tile
                # Magenta crop guide lines when sidebars/crops detected
                if tag == "CROP" or vien_max >= 5.0:
                    cv2.line(canvas, (tx + 3, ty), (tx + 3, ty + tile_h), (255, 0, 255), 1)
                    cv2.line(canvas, (tx + tile_w - 4, ty), (tx + tile_w - 4, ty + tile_h), (255, 0, 255), 1)
                # Yellow beat index 1..4 in top-left with dark outline
                cv2.putText(canvas, str(bi + 1), (tx + 10, ty + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.putText(canvas, str(bi + 1), (tx + 10, ty + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (0, 235, 255), 2, cv2.LINE_AA)
                if bi == 0 and ev.get("has_bumper_head"):
                    cv2.putText(canvas, "BUMPER!", (tx + 46, ty + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2, cv2.LINE_AA)
                elif bi == 3 and (ev.get("has_bumper_tail") or float(ev.get("freeze_tail_s") or 0.0) >= 1.2):
                    badge = "FREEZE!" if float(ev.get("freeze_tail_s") or 0.0) >= 1.2 else "BUMPER!"
                    cv2.putText(canvas, badge, (tx + 46, ty + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2, cv2.LINE_AA)
                if bi > 0:
                    cv2.line(canvas, (tx, ty), (tx, ty + tile_h), (60, 70, 90), 1)

            index_events.append(
                {
                    "id": eid,
                    "nguon": ev.get("nguon") or vpath,
                    "start": ev["start"],
                    "end": ev["end"],
                    "dai": round(_event_duration(ev), 3),
                    "moc_chup": moc,
                    "dong_p95": float(ev.get("dong_p95") or 0.0),
                    "diem_tieng": float(ev.get("diem_tieng") or 0.0),
                    "loai_khung": "vien_mo" if tag == "CROP" else "full",
                    "sheet": f"luoi_{sheet_idx:02d}.jpg",
                }
            )

        out_img = out_path / f"luoi_{sheet_idx:02d}.jpg"
        cv2.imwrite(str(out_img), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        sheet_paths.append(str(out_img))

    chi_muc = {
        "total_events": len(index_events),
        "sheets": sheet_paths,
        "events": index_events,
    }
    chi_muc_path = out_path / "chi_muc.json"
    chi_muc_path.write_text(json.dumps(chi_muc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"chi_muc_path": str(chi_muc_path), **chi_muc}


def _normalize_caption_key(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", str(text or "").strip().lower()).strip()


def validate_single_ai_judgment(
    item: Dict[str, Any],
    seen_captions: Optional[set] = None,
    strict_anti_stock: bool = True,
) -> List[str]:
    """Validate one AI vision judgment row against the flat 4-Beat scoring schema."""
    errs: List[str] = []
    if not isinstance(item, dict):
        return ["row_not_dict"]
    if item.get("id") is None:
        errs.append("missing_id")

    vui = item.get("vui")
    if isinstance(vui, bool):
        errs.append("invalid_vui_bool")
    elif vui is None or not isinstance(vui, (int, float)) or not (0.0 <= float(vui) <= 10.0):
        errs.append("invalid_vui_0_10")

    mo_ta = str(item.get("mo_ta") or "").strip()
    m_words = mo_ta.split()
    if not (1 <= len(m_words) <= 20):
        errs.append("invalid_mo_ta_1_20_words")

    caption = str(item.get("caption") or "").strip()
    c_words = caption.split()
    if not (2 <= len(c_words) <= 9):
        errs.append("invalid_caption_2_9_words")
    elif strict_anti_stock:
        norm = _normalize_caption_key(caption)
        if norm in STOCK_CAPTIONS:
            errs.append(f"stock_caption_rejected:{caption}")
        if seen_captions is not None:
            if norm in seen_captions:
                errs.append(f"duplicate_caption_rejected:{caption}")
            seen_captions.add(norm)

    cf = item.get("cf")
    if not isinstance(cf, int) or isinstance(cf, bool) or not (1 <= cf <= 4):
        errs.append("invalid_cf_1_4")

    co = item.get("co") or []
    if not isinstance(co, (list, tuple, set)):
        errs.append("co_must_be_list")
    else:
        bad_flags = [f for f in co if f not in VALID_CO_FLAGS]
        if bad_flags:
            errs.append(f"unknown_co_flags:{bad_flags}")

    return errs


def validate_and_apply_ai_judgments(
    events: Sequence[Dict[str, Any]],
    judgments: Sequence[Dict[str, Any]],
    strict_anti_stock: bool = True,
) -> Dict[str, Any]:
    """Validate AI vision ratings, map cf->va_cham_giay, and return updated events + 10/80/10 telemetry."""
    by_id = {_event_id(e, idx + 1): dict(e) for idx, e in enumerate(events)}
    seen_captions: set = set()
    errors: List[Dict[str, Any]] = []
    valid_scores: List[float] = []

    for j in judgments:
        row_errs = validate_single_ai_judgment(j, seen_captions=seen_captions, strict_anti_stock=strict_anti_stock)
        eid = j.get("id") if isinstance(j, dict) else None
        if eid not in by_id:
            row_errs.append(f"unknown_event_id:{eid}")
        if row_errs:
            errors.append({"id": eid, "errors": row_errs})
            continue

        ev = by_id[eid]
        moc = ev.get("moc_chup") or compute_4beat_timestamps(ev)
        ev["moc_chup"] = moc
        vui = float(j["vui"])
        cf = int(j["cf"])
        co_list = [str(f) for f in (j.get("co") or [])]

        ev["vui"] = round(vui, 2)
        ev["diem_ai"] = round(vui * 10.0, 2)
        ev["mo_ta"] = str(j["mo_ta"]).strip()
        ev["caption"] = str(j["caption"]).strip()
        ev["cf"] = cf
        ev["va_cham_giay"] = moc[cf - 1]
        ev["dinh_giay"] = moc[cf - 1]
        ev["co"] = co_list
        ev["hook"] = bool(j.get("hook", vui >= 8.5 and not co_list))
        ev["cam"] = str(j.get("cam") or ev.get("cam") or "")
        ev["sev"] = int(j.get("sev", 0))
        ev["act"] = int(j.get("act", max(1, min(10, round(float(ev.get("dong_p95", 0)) / 10.0)))))
        if j.get("hook_fit") is not None and not isinstance(j.get("hook_fit"), bool):
            try:
                ev["hook_fit"] = round(_clamp(float(j["hook_fit"]), 0.0, 10.0), 2)
            except (TypeError, ValueError):
                pass
        if j.get("hook_role") is not None:
            ev["hook_role"] = str(j["hook_role"]).strip().lower()
        ev["sfx"] = str(j.get("sfx") or "")
        ev["sub"] = j.get("sub", False)
        ev["caption_anchor"] = "top" if bool(j.get("sub")) else "bottom"
        if j.get("before_after_id") is not None:
            ev["before_after_id"] = j.get("before_after_id")
        if j.get("before_after_role") is not None:
            ev["before_after_role"] = str(j.get("before_after_role")).lower()
        if j.get("before_after_order") is not None:
            ev["before_after_order"] = int(j.get("before_after_order"))

        # Optional AgentMoment fine-trim / crop center overrides
        cat_dau = max(0.0, float(j.get("cat_dau") or 0.0))
        cat_cuoi = max(0.0, float(j.get("cat_cuoi") or 0.0))
        if cat_dau > 0.0 or cat_cuoi > 0.0:
            s_cur, e_cur = _event_bounds(ev)
            new_s = round(s_cur + cat_dau, 3)
            new_e = round(max(new_s + 0.4, e_cur - cat_cuoi), 3)
            ev["start"] = new_s
            ev["end"] = new_e
            ev["dai"] = round(new_e - new_s, 3)
            ev["cat_dau"] = round(cat_dau, 3)
            ev["cat_cuoi"] = round(cat_cuoi, 3)
            ev["moc_chup"] = compute_4beat_timestamps(ev)
        if j.get("fx") is not None and j.get("fy") is not None:
            ev["focus_xy"] = (_clamp(float(j["fx"]), 0.0, 1.0), _clamp(float(j["fy"]), 0.0, 1.0))

        vien_max = max(ev.get("vien_4_beat_pct") or [0.0])
        if vien_max >= 14.0:
            # Lock zoom=1.0 when border crop already >=14% to protect subject framing
            ev["zoom_ratio_hint"] = 1.0
        elif j.get("zoom") is not None:
            ev["zoom_ratio_hint"] = _clamp(float(j["zoom"]), 1.0, 1.6)
        elif "wm" in co_list:
            ev["zoom_ratio_hint"] = max(1.18, float(ev.get("zoom_ratio_hint") or 1.0))
        ev["ai_phien_ban"] = "agent-2"
        valid_scores.append(vui)

    updated = list(by_id.values())
    n = len(valid_scores)
    stats = {
        "total_events": len(updated),
        "valid_judgments": n,
        "error_count": len(errors),
        "errors": errors,
        "min_vui": round(min(valid_scores), 2) if n else 0.0,
        "mean_vui": round(sum(valid_scores) / n, 2) if n else 0.0,
        "max_vui": round(max(valid_scores), 2) if n else 0.0,
        "pct_high_ge8": round(sum(1 for v in valid_scores if v >= 8.0) / n * 100.0, 1) if n else 0.0,
        "pct_low_le3": round(sum(1 for v in valid_scores if v <= 3.0) / n * 100.0, 1) if n else 0.0,
    }
    return {"events": updated, "stats": stats}


# ============================================================================
# PART 3: THUAT TOAN SAP XEP CANH & KIEM TRA KICH BAN (W-Curve & D1..D6)
# ============================================================================


def rejection_reason(
    ev: Dict[str, Any],
    min_diem_ai: float = 50.0,
    min_diem_tieng: float = 20.0,
    min_dai: float = 1.8,
    require_audio: bool = True,
    forbid_speech: bool = False,
) -> str:
    """Return empty string if event passes editorial/safety/audio gates, else reason code."""
    co = set(ev.get("co") or [])
    if ev.get("phan_cam") or "pc" in co:
        return "phan_cam"
    if ev.get("man_hinh_chu") or "chu" in co:
        return "man_hinh_chu"
    if ev.get("meme") or "meme" in co:
        return "meme"
    if ev.get("mot_su_kien") is False or "ghep" in co:
        return "ghep_nhieu_canh"
    if ev.get("de_hieu") is False or "kho" in co:
        return "kho_hieu"
    if forbid_speech and (ev.get("co_loi_binh") or "speech" in co):
        return "co_loi_binh"
    if _event_duration(ev) < min_dai:
        return "thoi_luong_ngan"

    diem_ai = float(ev.get("diem_ai", float(ev.get("vui", 0.0)) * 10.0))
    if diem_ai < min_diem_ai:
        return "diem_ai_thap"

    if require_audio:
        tieng = float(ev.get("diem_tieng", 0.0))
        peak_db = float(ev.get("peak_db", 0.0 if tieng > min_diem_tieng else -96.0))
        if tieng <= min_diem_tieng or peak_db <= -20.0:
            return "cam_khong_tieng"
    return ""


def compute_final_score(ev: Dict[str, Any]) -> float:
    """Compute composite ranking score diem_cuoi."""
    diem_ai = float(ev.get("diem_ai", float(ev.get("vui", 0.0)) * 10.0))
    diem_tieng = float(ev.get("diem_tieng", 0.0))
    co_cao_trao = bool(ev.get("co_cao_trao", diem_ai >= 70.0 or float(ev.get("dong_p95", 0.0)) >= 25.0))
    act = float(ev.get("act", min(10.0, float(ev.get("dong_p95", 0.0)) / 10.0)))
    score = 0.85 * diem_ai + 0.05 * diem_tieng + (5.0 if co_cao_trao else 0.0) + min(5.0, 0.5 * act)
    return round(score, 2)


def assign_priority_tier(ev: Dict[str, Any]) -> str:
    """Classify scene into Tier 1 (climax peak >=7.5) or Tier 2 (story meat 5.0-7.4)."""
    diem_ai = float(ev.get("diem_ai", float(ev.get("vui", 0.0)) * 10.0))
    return "tier1" if diem_ai >= 75.0 else "tier2"


def detect_subject_cluster(ev: Dict[str, Any]) -> str:
    """Assign broad semantic topic cluster to prevent back-to-back repetitive situations."""
    text = f"{ev.get('mo_ta', '')} {ev.get('caption', '')} {ev.get('loai', '')} {ev.get('cam', '')}".lower()
    if not text.strip():
        return "general"
    for cluster, keywords in SUBJECT_CLUSTERS.items():
        for kw in keywords:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text):
                return cluster
    return "general"


def resolve_source_overlaps(events: Sequence[Dict[str, Any]], buffer_s: float = 0.35) -> List[Dict[str, Any]]:
    """Keep only the highest-scoring non-overlapping interval when two events overlap on the same source."""
    by_src: Dict[str, List[Dict[str, Any]]] = {}
    for ev in events:
        item = dict(ev)
        item["diem_cuoi"] = float(item.get("diem_cuoi") or compute_final_score(item))
        by_src.setdefault(_source_key(item), []).append(item)

    resolved: List[Dict[str, Any]] = []
    for _src, group in by_src.items():
        # Rank stronger candidates first and drop overlapping intervals
        ranked = sorted(group, key=lambda x: (-float(x["diem_cuoi"]), _event_bounds(x)[0]))
        kept: List[Dict[str, Any]] = []
        for cand in ranked:
            cs, ce = _event_bounds(cand)
            # Fragments sharing su_kien_goc_id do not conflict with their siblings
            root = cand.get("su_kien_goc_id")
            overlaps = any(
                (root is None or k.get("su_kien_goc_id") != root)
                and not (ce <= _event_bounds(k)[0] + buffer_s or cs >= _event_bounds(k)[1] - buffer_s)
                for k in kept
            )
            if not overlaps:
                kept.append(cand)
        resolved.extend(kept)

    return sorted(resolved, key=lambda x: (_source_key(x), _event_bounds(x)[0]))


def _overlaps_history(ev: Dict[str, Any], used_intervals: Sequence[Dict[str, Any]], min_gap_s: float = 1.0) -> bool:
    src = _source_key(ev)
    s, e = _event_bounds(ev)
    for u in used_intervals:
        us, ue = _event_bounds(u)
        if _source_key(u) == src and not (e <= us - min_gap_s or s >= ue + min_gap_s):
            return True
    if match_hashes is not None and ev.get("phash_anchors"):
        for u in used_intervals:
            u_anchors = u.get("phash_anchors") or []
            for h1 in ev["phash_anchors"]:
                for h2 in u_anchors:
                    hit, _, _, _ = match_hashes(h1, h2, h2, max_dist=6)
                    if hit:
                        return True
    return False


def deal_non_overlapping_episodes(
    events: Sequence[Dict[str, Any]],
    num_episodes: int = 1,
    target_duration_s: float = 900.0,
    max_source_share: float = 0.47,
    used_history: Optional[Sequence[Dict[str, Any]]] = None,
    min_diem_ai: float = 50.0,
    min_diem_tieng: float = 20.0,
    require_audio: bool = True,
) -> List[Dict[str, Any]]:
    """Deal accepted events into ``num_episodes`` balanced pools with zero cross-episode reuse."""
    clean = resolve_source_overlaps(events)
    used_hist = list(used_history or [])

    eligible: List[Dict[str, Any]] = []
    for ev in clean:
        reason = rejection_reason(ev, min_diem_ai=min_diem_ai, min_diem_tieng=min_diem_tieng, require_audio=require_audio)
        if reason:
            continue
        if _overlaps_history(ev, used_hist):
            continue
        ev_copy = dict(ev)
        ev_copy["diem_cuoi"] = compute_final_score(ev_copy)
        ev_copy["tang_uu_tien"] = assign_priority_tier(ev_copy)
        ev_copy["subject_cluster"] = detect_subject_cluster(ev_copy)
        eligible.append(ev_copy)

    # Sort descending by score; split wide vs vertical to ensure balanced wide reserves per episode
    wide_pool = sorted([e for e in eligible if _aspect_kind(e) == "full"], key=lambda x: -float(x["diem_cuoi"]))
    vert_pool = sorted([e for e in eligible if _aspect_kind(e) != "full"], key=lambda x: -float(x["diem_cuoi"]))

    episodes: List[Dict[str, Any]] = [
        {"episode_index": idx + 1, "events": [], "total_duration_s": 0.0, "src_durations": {}, "wide_dur": 0.0, "vert_dur": 0.0}
        for idx in range(max(1, num_episodes))
    ]

    distinct_sources = len({_source_key(e) for e in eligible})
    cap_dur = float(target_duration_s) * float(max_source_share)

    def _deal_stream(stream: List[Dict[str, Any]], is_wide: bool) -> None:
        for ev in stream:
            src = _source_key(ev)
            dur = _event_duration(ev)
            # Pick episode needing duration most without violating source cap
            ranked_eps = sorted(
                episodes,
                key=lambda ep: (
                    ep["total_duration_s"] >= float(target_duration_s) * 1.15,
                    1 if (distinct_sources >= 3 and (ep["src_durations"].get(src, 0.0) + dur) > cap_dur) else 0,
                    ep["wide_dur"] if is_wide else ep["vert_dur"],
                    ep["total_duration_s"],
                ),
            )
            chosen_ep = ranked_eps[0]
            if chosen_ep["total_duration_s"] >= float(target_duration_s) * 1.15:
                continue
            chosen_ep["events"].append(ev)
            chosen_ep["total_duration_s"] = round(chosen_ep["total_duration_s"] + dur, 3)
            chosen_ep["src_durations"][src] = round(chosen_ep["src_durations"].get(src, 0.0) + dur, 3)
            if is_wide:
                chosen_ep["wide_dur"] += dur
            else:
                chosen_ep["vert_dur"] += dur

    _deal_stream(wide_pool, is_wide=True)
    _deal_stream(vert_pool, is_wide=False)
    for ep in episodes:
        ep["events"].sort(key=lambda x: -float(x["diem_cuoi"]))
    return episodes


def _group_editorial_units(events: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Bundle sibling fragments (su_kien_goc_id) and Before->After pairs chronologically."""
    by_root: Dict[Any, List[Dict[str, Any]]] = {}
    units: List[List[Dict[str, Any]]] = []
    for ev in events:
        root = ev.get("su_kien_goc_id")
        if root is None and ev.get("before_after_id") is not None:
            root = f"ba::{ev.get('before_after_id')}"
        if root is None:
            units.append([dict(ev)])
        else:
            by_root.setdefault(root, []).append(dict(ev))

    def _frag_sort_key(f: Dict[str, Any]) -> Tuple[int, int, int, float]:
        role = str(f.get("before_after_role") or "").strip().lower()
        role_ord = 0 if role == "before" else (1 if role == "after" else 2)
        return (role_ord, int(f.get("before_after_order", 0) or 0), int(f.get("manh_thu", 0) or 0), float(f.get("start", 0.0)))

    for _root, frags in by_root.items():
        frags.sort(key=_frag_sort_key)
        units.append(frags)
    return units


def sequence_w_curve_retention(
    events: Sequence[Dict[str, Any]],
    hook_event: Optional[Dict[str, Any]] = None,
    target_duration_s: float = 900.0,
    wave_cycle_sec: float = 68.0,
    hook_lockout_frac: float = 0.45,
    max_vert_run: int = 3,
    duplicate_hook_in_body: bool = True,
    hook_events: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Sequence accepted scenes onto a periodic 68s W-Curve retention arc.

    Enforces D1..D5 structural constraints during construction + Local Swap Polish:
    - Supplied/selected hook(s) (1 Bonk, 3 AW, 11 ITV) locked out of first >=45% of body (D2).
    - Peak >= P70 opener from distinct source, peaks every ~68s, Grand Closer at tail (D3).
    - Dynamic wide/vertical spacing keeping vertical runs <= 3 when wide reserves exist (D4).
    - Zero consecutive same-source shots & semantic subject anti-clustering (D5).
    - Chronological adjacency of sibling fragments.
    """
    pool = [dict(e) for e in events]
    for e in pool:
        e["diem_cuoi"] = float(e.get("diem_cuoi") or compute_final_score(e))
        e["tang_uu_tien"] = e.get("tang_uu_tien") or assign_priority_tier(e)
        e["subject_cluster"] = e.get("subject_cluster") or detect_subject_cluster(e)

    supplied_hooks = list(hook_events) if hook_events else ([dict(hook_event)] if hook_event else [])
    if not pool:
        return {"hook": supplied_hooks[0] if supplied_hooks else None, "hooks": supplied_hooks, "body": [], "total_duration_s": 0.0, "p70_score": 0.0}

    all_scores = sorted(float(e["diem_cuoi"]) for e in pool)
    p70 = float(np.percentile(all_scores, 70)) if len(all_scores) >= 4 else float(np.median(all_scores))

    has_explicit_hook = bool(supplied_hooks)
    # Pick single primary Hook if omitted when Hook Lockout is active
    if not supplied_hooks and float(hook_lockout_frac) > 0.0:
        auto_hook = max(
            pool,
            key=lambda e: (1 if e.get("hook") else 0, 1 if _aspect_kind(e) == "full" else 0, float(e["diem_cuoi"])),
        )
        supplied_hooks = [dict(auto_hook)]

    chosen_hook = dict(supplied_hooks[-1]) if supplied_hooks else None
    hook_ids = {_event_id(h) for h in supplied_hooks}
    hook_src = _source_key(chosen_hook) if chosen_hook is not None else ""

    # Optionally exclude hook from body if caller does not want Hook->Payoff repetition
    if not duplicate_hook_in_body:
        pool = [e for e in pool if _event_id(e) not in hook_ids]

    units = _group_editorial_units(pool)
    if not units:
        return {"hook": chosen_hook, "hooks": supplied_hooks, "body": [], "total_duration_s": 0.0, "p70_score": round(p70, 2)}

    def _unit_score(u: List[Dict[str, Any]]) -> float:
        return max(float(x["diem_cuoi"]) for x in u)

    def _unit_dur(u: List[Dict[str, Any]]) -> float:
        return sum(_event_duration(x) for x in u)

    def _unit_is_hook(u: List[Dict[str, Any]]) -> bool:
        return any(_event_id(x) in hook_ids for x in u)

    # Reserve Grand Closer (highest non-hook peak, or highest unit) when pool has >= 3 units
    closer_unit: Optional[List[Dict[str, Any]]] = None
    if len(units) >= 3:
        non_hook_units = [u for u in units if not _unit_is_hook(u)]
        closer_pool = non_hook_units if non_hook_units else units
        closer_unit = max(closer_pool, key=lambda u: (_unit_score(u), 1 if _aspect_kind(u[0]) == "full" else 0))
        units.remove(closer_unit)

    body: List[Dict[str, Any]] = []
    elapsed = 0.0
    closer_dur = _unit_dur(closer_unit) if closer_unit else 0.0
    available_total_dur = sum(_unit_dur(u) for u in units) + closer_dur
    effective_target_dur = min(float(target_duration_s), available_total_dur)
    lockout_s = effective_target_dur * float(hook_lockout_frac)

    # Track source counts & aspect reserves
    def _rem_wide_vert(rem: List[List[Dict[str, Any]]]) -> Tuple[int, int]:
        rw = sum(1 for u in rem for c in u if _aspect_kind(c) == "full")
        rv = sum(1 for u in rem for c in u if _aspect_kind(c) != "full")
        return rw, rv

    def _current_vert_run(seq: List[Dict[str, Any]]) -> int:
        cnt = 0
        for item in reversed(seq):
            if _aspect_kind(item) == "vien_mo":
                cnt += 1
            else:
                break
        return cnt

    last_peak_t = -999.0
    while units:
        if elapsed + closer_dur >= float(target_duration_s) and len(body) >= 3:
            break

        is_opener = len(body) == 0
        need_peak = is_opener or ((elapsed - last_peak_t) >= float(wave_cycle_sec) * 0.85)
        vert_run = _current_vert_run(body)
        rem_wide, rem_vert = _rem_wide_vert(units)
        last_src = _source_key(body[-1]) if body else (hook_src if has_explicit_hook else "")
        last_subj = body[-1].get("subject_cluster", "general") if body else (chosen_hook.get("subject_cluster", "general") if (has_explicit_hook and chosen_hook is not None) else "general")

        # Dynamic vertical breathing trigger
        vgap = rem_vert / max(1, rem_wide)
        force_wide = rem_wide > 0 and (vert_run >= max_vert_run or (vgap < 2.2 and vert_run >= 2))

        scored_choices: List[Tuple[float, List[Dict[str, Any]]]] = []
        for u in units:
            # Hook payoff lockout in first 45% (>=35% hard D2 rule)
            if _unit_is_hook(u) and elapsed < lockout_s and len(units) > 1:
                continue

            u_score = _unit_score(u)
            u_src = _source_key(u[0])
            u_subj = u[0].get("subject_cluster", "general")
            u_wide = _aspect_kind(u[0]) == "full"

            utility = u_score
            # D5: strictly avoid adjacent same-source
            if u_src == last_src:
                utility -= 250.0
            # Semantic anti-clustering
            if u_subj != "general" and u_subj == last_subj:
                utility -= 18.0
            # D4: aspect ratio breathing
            if force_wide:
                utility += 160.0 if u_wide else -160.0
            elif vert_run == 0 and rem_vert > 0 and not u_wide and rem_vert >= rem_wide:
                utility += 12.0

            # D3: W-Curve crest vs relief valley balance
            if is_opener:
                if u_score >= p70:
                    utility += 45.0
                if u_wide:
                    utility += 15.0
            elif need_peak:
                if u_score >= p70:
                    utility += 40.0
                else:
                    utility -= 20.0
            else:
                # Valley: save tier1 peaks for next ~68s crest, favor clean Tier 2 story meat
                if u_score < p70:
                    utility += 18.0
                else:
                    utility -= 14.0

            scored_choices.append((utility, u))

        if not scored_choices:
            # Fallback if only locked hook unit remained
            scored_choices = [(0.0, u) for u in units]

        scored_choices.sort(key=lambda pair: -pair[0])
        best_u = scored_choices[0][1]
        units.remove(best_u)
        for frag in best_u:
            body.append(frag)
            elapsed += _event_duration(frag)
        if _unit_score(best_u) >= p70:
            last_peak_t = elapsed - _unit_dur(best_u)

    if closer_unit is not None:
        # Ensure source doesn't collide right before Grand Closer if swappable
        if body and _source_key(body[-1]) == _source_key(closer_unit[0]) and len(body) >= 3:
            _polish_last_source_collision(body, _source_key(closer_unit[0]))
        body.extend(closer_unit)
        elapsed += closer_dur

    body = _local_swap_polish(body, lockout_s=lockout_s, hook_ids=hook_ids, max_vert_run=max_vert_run)
    total_dur = round(sum(_event_duration(x) for x in body), 3)
    return {
        "hook": supplied_hooks[0] if supplied_hooks else None,
        "hooks": supplied_hooks,
        "body": body,
        "total_duration_s": total_dur,
        "p70_score": round(p70, 2),
        "lockout_s": round(lockout_s, 2),
    }


def _polish_last_source_collision(body: List[Dict[str, Any]], tail_src: str) -> None:
    """Swap last body item with an earlier safe candidate if tail source matches."""
    if len(body) < 3:
        return
    for j in range(len(body) - 2, 0, -1):
        if body[j].get("su_kien_goc_id") is not None or body[-1].get("su_kien_goc_id") is not None:
            continue
        if _source_key(body[j]) != tail_src and _source_key(body[j - 1]) != _source_key(body[-1]):
            body[j], body[-1] = body[-1], body[j]
            return


def _local_swap_polish(
    body: List[Dict[str, Any]],
    lockout_s: float,
    hook_ids: Any,
    max_vert_run: int,
) -> List[Dict[str, Any]]:
    """Bounded adjacent-pair polish reducing residual source/aspect/subject clashes."""
    seq = list(body)
    n = len(seq)
    if n < 4:
        return seq
    locked = set(hook_ids) if isinstance(hook_ids, (set, list, tuple)) else {hook_ids}

    def _cost_at(items: List[Dict[str, Any]]) -> float:
        pen = 0.0
        vrun = 0
        cum_t = 0.0
        for idx, c in enumerate(items):
            if _event_id(c) in locked and cum_t < lockout_s * 0.8:
                pen += 500.0
            if idx > 0 and _source_key(c) == _source_key(items[idx - 1]):
                pen += 100.0
            if idx > 0 and c.get("subject_cluster", "general") != "general" and c.get("subject_cluster") == items[idx - 1].get("subject_cluster"):
                pen += 10.0
            if _aspect_kind(c) == "vien_mo":
                vrun += 1
                if vrun > max_vert_run:
                    pen += 80.0 * (vrun - max_vert_run)
            else:
                vrun = 0
            cum_t += _event_duration(c)
        return pen

    best_cost = _cost_at(seq)
    for _pass in range(2):
        improved = False
        # Leave opener (0) and closer (n-1) fixed
        for i in range(1, n - 2):
            if seq[i].get("su_kien_goc_id") is not None or seq[i + 1].get("su_kien_goc_id") is not None:
                continue
            seq[i], seq[i + 1] = seq[i + 1], seq[i]
            new_cost = _cost_at(seq)
            if new_cost < best_cost:
                best_cost = new_cost
                improved = True
            else:
                seq[i], seq[i + 1] = seq[i + 1], seq[i]
        if not improved:
            break
    return seq


def audit_script_invariants(
    sequence_events: Sequence[Dict[str, Any]],
    hook_event: Optional[Dict[str, Any]] = None,
    wave_window_s: float = 95.0,
    min_clip_s: float = 1.3,
    require_audio: bool = False,
    hook_events: Optional[Sequence[Dict[str, Any]]] = None,
    bridge_hook_ids: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Run all 6 Director Invariants (D1..D6) on a sequenced episode script."""
    body = list(sequence_events)
    if not body:
        return {
            "dat": False,
            "so_bat_bien_dat": 0,
            "diem_dao_dien": 0.0,
            "bat_bien": {},
            "thong_ke": {},
            "loi": ["empty_sequence"],
            "canh_bao": [],
        }

    loi: List[str] = []
    canh_bao: List[str] = []
    scores = [float(e.get("diem_cuoi") or compute_final_score(e)) for e in body]
    p70 = float(np.percentile(scores, 70)) if len(scores) >= 4 else float(np.median(scores))
    total_dur = sum(_event_duration(e) for e in body)

    # D1: Zero duplicate in body (source interval overlap or phash or exact id collision)
    d1_dups: List[str] = []
    seen_ids: Dict[Any, int] = {}
    for idx, c in enumerate(body):
        cid = _event_id(c, idx)
        if cid in seen_ids:
            d1_dups.append(f"dup_id:{cid}")
        seen_ids[cid] = idx
        cs, ce = _event_bounds(c)
        for j in range(idx + 1, len(body)):
            other = body[j]
            if _source_key(c) == _source_key(other):
                root_c, root_o = c.get("su_kien_goc_id"), other.get("su_kien_goc_id")
                if root_c is not None and root_c == root_o:
                    continue
                os_, oe_ = _event_bounds(other)
                if not (ce <= os_ + 0.1 or cs >= oe_ - 0.1):
                    d1_dups.append(f"overlap:{_source_key(c)}@{cs}..{ce}")
            if match_hashes is not None and c.get("phash_anchors") and other.get("phash_anchors"):
                for h1 in c["phash_anchors"]:
                    for h2 in other["phash_anchors"]:
                        hit, _, _, _ = match_hashes(h1, h2, h2, max_dist=7)
                        if hit:
                            d1_dups.append(f"phash_dup:{cid}&{_event_id(other, j)}")
                            break
    d1_ok = len(d1_dups) == 0
    if not d1_ok:
        loi.append(f"D1_zero_duplicate:{d1_dups[:3]}")

    # D2: Hook -> Payoff separation >= 35% of body duration (single or multi-hook 1/3/11)
    d2_ok = True
    hook_ratio: Optional[float] = None
    hook_ratios: Dict[str, float] = {}
    bridge_set = set(bridge_hook_ids or [])
    hooks_to_check = list(hook_events) if hook_events else ([hook_event] if hook_event is not None else [])
    for hk in hooks_to_check:
        hid = _event_id(hk)
        if hid in bridge_set:
            continue
        h_src = _source_key(hk)
        hs, he = _event_bounds(hk)
        elapsed = 0.0
        for c in body:
            cs, ce = _event_bounds(c)
            matched = _event_id(c) == hid or (
                _source_key(c) == h_src and not (ce <= hs or cs >= he)
            )
            if matched:
                ratio = round(elapsed / max(0.1, total_dur), 3)
                hook_ratios[str(hid)] = ratio
                if hook_ratio is None or ratio < hook_ratio:
                    hook_ratio = ratio
                if ratio < 0.35:
                    d2_ok = False
                    loi.append(f"D2_hook_payoff_too_early:{hid}={ratio:.2%}<35%")
                break
            elapsed += _event_duration(c)

    # D3: W-Curve retention wave (every <=95s window has >=1 peak >= P70, and closer >= P70)
    empty_windows = 0
    if total_dur >= wave_window_s and len(body) >= 4:
        win_start = 0.0
        while win_start + wave_window_s * 0.75 < total_dur:
            win_end = win_start + wave_window_s
            cur_t = 0.0
            has_peak = False
            for c, sc in zip(body, scores):
                dur = _event_duration(c)
                mid_t = cur_t + dur * 0.5
                if win_start <= mid_t <= win_end and sc >= p70:
                    has_peak = True
                    break
                cur_t += dur
            if not has_peak:
                empty_windows += 1
            win_start += wave_window_s * 0.65
    tail_has_closer = any(sc >= p70 or sc >= 75.0 for sc in scores[-2:])
    d3_ok = empty_windows == 0 and tail_has_closer
    if not d3_ok:
        loi.append(f"D3_w_curve_retention:empty_windows={empty_windows},tail_closer={tail_has_closer}")

    # D4: Aspect ratio breathing (max vertical run <= 3 when wide >= max(2, int(n_vert/2.6)))
    n_wide = sum(1 for c in body if _aspect_kind(c) == "full")
    n_vert = sum(1 for c in body if _aspect_kind(c) == "vien_mo")
    max_vert_run = 0
    cur_run = 0
    for c in body:
        if _aspect_kind(c) == "vien_mo":
            cur_run += 1
            max_vert_run = max(max_vert_run, cur_run)
        else:
            cur_run = 0
    has_wide_reserve = n_wide >= max(2, int(n_vert / 2.6)) if n_vert > 0 else False
    d4_ok = not (has_wide_reserve and max_vert_run >= 4)
    if not d4_ok:
        loi.append(f"D4_aspect_ratio_breathing:max_vert_run={max_vert_run},wide={n_wide},vert={n_vert}")

    # D5: Source & semantic diversity
    distinct_srcs = len({_source_key(c) for c in body})
    same_src_adj = sum(1 for i in range(1, len(body)) if _source_key(body[i]) == _source_key(body[i - 1]))
    same_subj_runs = 0
    s_run = 1
    for i in range(1, len(body)):
        cl_prev = body[i - 1].get("subject_cluster") or detect_subject_cluster(body[i - 1])
        cl_cur = body[i].get("subject_cluster") or detect_subject_cluster(body[i])
        if cl_cur != "general" and cl_cur == cl_prev:
            s_run += 1
            if s_run >= 3:
                same_subj_runs += 1
        else:
            s_run = 1
    d5_ok = not (distinct_srcs >= 2 and same_src_adj > max(0, len(body) // 10 if distinct_srcs == 2 else 0))
    if distinct_srcs >= 3 and same_src_adj > 0:
        d5_ok = False

    # Chronological Before->After pair lock check
    ba_seen_after: set = set()
    ba_reversed: List[str] = []
    for c in body:
        ba_id = c.get("before_after_id")
        if ba_id is None:
            continue
        role = str(c.get("before_after_role") or "").strip().lower()
        if role == "after":
            ba_seen_after.add(ba_id)
        elif role == "before" and ba_id in ba_seen_after:
            ba_reversed.append(str(ba_id))
            d5_ok = False
    if ba_reversed:
        loi.append(f"before_after_reversed:{ba_reversed[:3]}")

    if not d5_ok:
        loi.append(f"D5_source_diversity:same_src_adj={same_src_adj},distinct_srcs={distinct_srcs}")
    if same_subj_runs > 0:
        canh_bao.append(f"semantic_cluster_run_ge3:{same_subj_runs}")

    # D6: Safety & pacing hygiene
    d6_issues: List[str] = []
    for idx, c in enumerate(body):
        cid = _event_id(c, idx)
        co = set(c.get("co") or [])
        if c.get("phan_cam") or "pc" in co:
            d6_issues.append(f"phan_cam:{cid}")
        if _event_duration(c) < min_clip_s:
            d6_issues.append(f"too_short:{cid}<{min_clip_s}s")
        sev = int(c.get("sev", 0))
        if c.get("slowmo") and sev >= 6:
            d6_issues.append(f"unsafe_slowmo:{cid}")
        if (c.get("meme") or "meme" in co) and sev >= 4:
            d6_issues.append(f"unsafe_meme:{cid}")
        if require_audio and float(c.get("diem_tieng", 0.0)) <= 20.0:
            d6_issues.append(f"silent_clip:{cid}")
    d6_ok = len(d6_issues) == 0
    if not d6_ok:
        loi.append(f"D6_safety_pacing:{d6_issues[:3]}")

    bat_bien = {
        "D1_zero_duplicate": d1_ok,
        "D2_hook_payoff_separation": d2_ok,
        "D3_w_curve_retention": d3_ok,
        "D4_aspect_ratio_breathing": d4_ok,
        "D5_source_semantic_diversity": d5_ok,
        "D6_safety_pacing_hygiene": d6_ok,
    }
    passed = sum(1 for v in bat_bien.values() if v)
    return {
        "dat": passed == 6,
        "so_bat_bien_dat": passed,
        "diem_dao_dien": round((passed / 6.0) * 100.0, 1),
        "bat_bien": bat_bien,
        "thong_ke": {
            "total_clips": len(body),
            "total_duration_s": round(total_dur, 2),
            "p70_score": round(p70, 2),
            "hook_payoff_ratio": hook_ratio,
            "hook_payoff_ratios": hook_ratios,
            "n_wide": n_wide,
            "n_vert": n_vert,
            "max_vert_run": max_vert_run,
            "same_src_adj": same_src_adj,
            "distinct_sources": distinct_srcs,
        },
        "loi": loi,
        "canh_bao": canh_bao,
    }


def load_scenes_context_as_events(payload: Any) -> List[Dict[str, Any]]:
    """Convert VisionCut clean-cut/clip-inspector scenes_context.json items into 3-step events."""
    scenes = payload.get("scenes", []) if isinstance(payload, dict) else list(payload or [])
    src_fallback = payload.get("source_video", "source") if isinstance(payload, dict) else "source"
    out: List[Dict[str, Any]] = []
    for idx, sc in enumerate(scenes, start=1):
        start = float(sc.get("start_time", sc.get("start", 0.0)))
        dur = float(sc.get("duration", 0.0))
        end = float(sc.get("end_time", sc.get("end", start + dur)))
        if dur <= 0.0:
            dur = max(0.0, end - start)
        lm = sc.get("temporal_landmarks") or {}
        peak_rel = lm.get("action_peak_rel_sec")
        dinh = (start + float(peak_rel)) if peak_rel is not None else float(sc.get("dinh_giay") or (start + 0.62 * dur))
        cb = sc.get("crop_box") or {}
        has_blur = bool(sc.get("has_blur", sc.get("has_blur_borders", False)))
        ar = str(sc.get("aspect_ratio") or "")
        loai_khung = "vien_mo" if (has_blur or "9:16" in ar or "4:5" in ar) else "full"
        grp = sc.get("same_scene_group") or {}
        is_multi = bool(grp.get("is_multi_shot", False))
        out.append(
            {
                "id": sc.get("scene_id", sc.get("id", idx)),
                "nguon": sc.get("source_video") or src_fallback,
                "path": sc.get("file_path") or "",
                "file_name": sc.get("file_name") or "",
                "start": round(start, 3),
                "end": round(end, 3),
                "dai": round(dur, 3),
                "dinh_giay": round(dinh, 3),
                "dong_p95": float(sc.get("dong_p95", sc.get("motion_score", 0.0))),
                "diem_tieng": float(sc.get("diem_tieng", sc.get("audio_score", 50.0))),
                "peak_db": float(sc.get("peak_db", -12.0)),
                "loai_khung": loai_khung,
                "has_blur_borders": has_blur,
                "crop_box": cb,
                "su_kien_goc_id": grp.get("incident_id") if is_multi else sc.get("su_kien_goc_id"),
                "manh_thu": grp.get("shot_index") if is_multi else sc.get("manh_thu"),
                "subject_cluster": sc.get("subject_cluster") or detect_subject_cluster(sc),
                "diem_ai": sc.get("diem_ai", 65.0),
                "vui": sc.get("vui", 6.5),
                "mo_ta": sc.get("mo_ta", ""),
                "caption": sc.get("caption", ""),
                "co": list(sc.get("co") or []),
            }
        )
    return out


def export_events_to_pacing_scenes(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert sequenced 3-step events into VisionCut pacing-editor compatible scene records."""
    exported: List[Dict[str, Any]] = []
    for idx, ev in enumerate(events, start=1):
        start = float(ev.get("start", 0.0))
        dur = _event_duration(ev)
        dinh = float(ev.get("va_cham_giay") or ev.get("dinh_giay") or (start + 0.62 * dur))
        peak_rel = round(max(0.0, min(dur, dinh - start)), 3)
        exported.append(
            {
                "scene_id": _event_id(ev, idx),
                "file_name": ev.get("file_name") or Path(str(ev.get("nguon") or f"clip_{idx:03d}")).name,
                "file_path": ev.get("path") or str(ev.get("nguon") or ""),
                "start_time": round(start, 3),
                "end_time": round(start + dur, 3),
                "duration": round(dur, 3),
                "motion_score": round(float(ev.get("dong_p95", 0.0)) / 100.0, 4),
                "audio_score": round(float(ev.get("diem_tieng", 0.0)) / 100.0, 4),
                "narrative_score": round(float(ev.get("diem_ai", 60.0)) / 100.0, 4),
                "incident_id": ev.get("su_kien_goc_id") or idx,
                "diem_cuoi": float(ev.get("diem_cuoi") or compute_final_score(ev)),
                "loai_khung": _aspect_kind(ev),
                "temporal_landmarks": {"action_peak_rel_sec": peak_rel},
            }
        )
    return exported


def inspect_clips_to_events(
    clip_paths: Sequence[str],
    default_source: Optional[str] = None,
    max_workers: int = 4,
    cache_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Probe sliced MP4 clips in a single fast OpenCV pass (+ ffmpeg PCM + disk cache)."""
    import concurrent.futures

    disk_cache: Dict[str, Any] = _hw_guard.load_disk_cache(cache_path) if (cache_path and _hw_guard) else {}
    cache_dirty = [False]
    import threading
    cache_lock = threading.Lock()

    def _probe_one(idx_path: Tuple[int, str]) -> Optional[Dict[str, Any]]:
        idx, p_str = idx_path
        p = Path(p_str)
        if not p.exists():
            return None

        sig = _hw_guard.file_signature(p) if _hw_guard else None
        if sig and sig in disk_cache:
            cached = dict(disk_cache[sig])
            cached["id"] = idx
            cached["file_name"] = p.name
            cached["path"] = str(p)
            if default_source:
                cached["nguon"] = default_source
            return cached

        res = analyze_clip_single_pass(str(p))
        if res is None:
            return None
        aud = res["aud"]
        dur = float(res["dur"])

        ev = {
            "id": idx,
            "file_name": p.name,
            "path": str(p),
            "nguon": default_source or p.stem,
            "start": 0.0,
            "end": round(dur, 3),
            "dai": round(dur, 3),
            "dinh_giay": res["dinh_giay"],
            "dong_p95": res["dong_p95"],
            "diem_tieng": aud["diem_tieng"],
            "peak_db": aud["peak_db"],
            "rms_db": aud["rms_db"],
            "ty_le_thoai": aud["ty_le_thoai"],
            "lap_var": res["lap_var"],
            "layout_norm": res["layout_norm"],
            "has_blur_borders": res["has_blur_borders"],
            "loai_khung": "vien_mo" if res["has_blur_borders"] else "full",
            "vien_4_beat_pct": res["vien_4_beat_pct"],
            "vien_max_pct": res["vien_max_pct"],
            "layout_shift_pct": res["layout_shift_pct"],
            "has_layout_shift": res["has_layout_shift"],
            "phash_goc": res["phash_goc"],
            "phash_lat": res["phash_lat"],
            "touchpoint_meta": res["touchpoint_meta"],
            "freeze_head_s": res["freeze_head_s"],
            "freeze_tail_s": res["freeze_tail_s"],
            "has_bumper_head": res["has_bumper_head"],
            "has_bumper_tail": res["has_bumper_tail"],
            "bumper_head_s": res["bumper_head_s"],
            "bumper_tail_s": res["bumper_tail_s"],
        }
        ev["moc_chup"] = compute_4beat_timestamps(ev)
        if sig and cache_path and _hw_guard:
            with cache_lock:
                disk_cache[sig] = dict(ev)
                cache_dirty[0] = True
        return ev

    items = list(enumerate(clip_paths, start=1))
    safe_w = _hw_guard.choose_safe_worker_count(max_workers, cap=8) if _hw_guard else max(1, min(8, max_workers))
    if safe_w <= 1 or len(items) <= 2:
        results = [_probe_one(it) for it in items]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=safe_w) as ex:
            results = list(ex.map(_probe_one, items))

    if cache_path and _hw_guard and cache_dirty[0]:
        _hw_guard.save_disk_cache(cache_path, disk_cache)
    return [r for r in results if r is not None]


# ============================================================================
# TEMPORAL WATERMARK FILTER & FAST 1-PASS DELIVERY AUDIT
# ============================================================================


def detect_static_watermark_temporal(
    frames_bgr: Sequence[np.ndarray],
    candidate_boxes: Sequence[Tuple[int, int, int, int]],
    min_edge_density: float = 0.04,
    max_temporal_diff: float = 5.5,
) -> List[Dict[str, Any]]:
    """Distinguish persistent STATIC_WM overlays from changing DYNAMIC_TEXT subtitles."""
    results: List[Dict[str, Any]] = []
    if len(frames_bgr) < 2 or not candidate_boxes:
        return results

    fh, fw = frames_bgr[0].shape[:2]
    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) if f.ndim == 3 else f for f in frames_bgr]
    for box in candidate_boxes:
        bx, by, bw, bh = [int(v) for v in box]
        x1 = max(0, min(fw - 2, bx))
        y1 = max(0, min(fh - 2, by))
        x2 = max(x1 + 2, min(fw, bx + bw))
        y2 = max(y1 + 2, min(fh, by + bh))

        patches = [cv2.resize(g[y1:y2, x1:x2], (64, 24), interpolation=cv2.INTER_AREA) for g in grays]
        diffs = [float(np.mean(cv2.absdiff(patches[i], patches[i - 1]))) for i in range(1, len(patches))]
        temp_diff = float(np.mean(diffs)) if diffs else 0.0

        # Edge density averaged over patches
        edges = [cv2.Canny(p, 50, 150) for p in patches]
        edge_density = float(np.mean([float(np.count_nonzero(e)) / max(1, e.size) for e in edges]))

        is_static = edge_density >= min_edge_density and temp_diff < max_temporal_diff
        label = "STATIC_WM" if is_static else ("DYNAMIC_TEXT" if edge_density >= min_edge_density else "EMPTY")
        results.append(
            {
                "box": (bx, by, bw, bh),
                "label": label,
                "is_static_wm": is_static,
                "edge_density": round(edge_density, 4),
                "temporal_diff": round(temp_diff, 3),
            }
        )
    return results


def audit_rendered_video_fast(
    video_path: str,
    target_lufs: float = -14.0,
    lufs_tol: float = 2.0,
    lra_min: float = 5.0,
    max_true_peak_db: float = -1.0,
    max_silence_s: float = 1.2,
    max_black_s: float = 0.25,
    max_av_drift_s: float = 0.35,
    cache_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Single-pass ffmpeg audit checking LUFS, LRA>=5, True Peak, Black-flash, Silence>=1.2s & A/V drift."""
    p = Path(video_path)
    if not p.exists():
        return {"dat": False, "video_path": str(p), "loi": ["missing_file"], "canh_bao": []}

    sig = _hw_guard.file_signature(p) if _hw_guard else None
    disk_cache: Dict[str, Any] = _hw_guard.load_disk_cache(cache_path) if (cache_path and _hw_guard) else {}
    if sig and sig in disk_cache:
        return dict(disk_cache[sig])

    # Quick ffprobe for stream A/V drift + audio existence
    av_drift_s = 0.0
    v_dur = 0.0
    a_dur = 0.0
    has_audio = False
    if shutil.which("ffprobe"):
        try:
            pr = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
                    "-of", "json", str(p),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            info = json.loads(pr.stdout or "{}")
            for st in info.get("streams", []):
                ct = st.get("codec_type")
                d = float(st.get("duration") or 0.0)
                if ct == "video" and d > 0:
                    v_dur = d
                elif ct == "audio":
                    has_audio = True
                    if d > 0:
                        a_dur = d
            if v_dur > 0 and a_dur > 0:
                av_drift_s = abs(v_dur - a_dur)
        except Exception:
            pass

    lufs: Optional[float] = None
    tp_db: Optional[float] = None
    lra_lu: Optional[float] = None
    black_events: List[Dict[str, float]] = []
    silence_events: List[Dict[str, float]] = []

    if shutil.which("ffmpeg"):
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-i", str(p),
            "-vf", f"blackdetect=d={max(0.05, max_black_s * 0.6):.2f}:pix_th=0.10",
        ]
        if has_audio or not shutil.which("ffprobe"):
            cmd.extend([
                "-af",
                f"silencedetect=n=-45dB:d={max_silence_s:.2f},ebur128=peak=true",
            ])
        else:
            cmd.append("-an")
        cmd.extend(["-f", "null", "-"])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
            err_txt = res.stderr or ""
            for m in re.finditer(r"black_start:([\d\.]+)\s+black_end:([\d\.]+)\s+black_duration:([\d\.]+)", err_txt):
                bd = float(m.group(3))
                if bd >= max_black_s:
                    black_events.append({"start": float(m.group(1)), "end": float(m.group(2)), "dur": bd})
            for m in re.finditer(r"silence_start:\s*([\d\.]+).*?silence_end:\s*([\d\.]+)\s*\|\s*silence_duration:\s*([\d\.]+)", err_txt, flags=re.S):
                sd = float(m.group(3))
                silence_events.append({"start": float(m.group(1)), "end": float(m.group(2)), "dur": sd})
            m_i = re.search(r"Summary:.*?^\s*I:\s*([-\d\.inf]+)\s*LUFS", err_txt, flags=re.M | re.S)
            m_lra = re.search(r"Summary:.*?^\s*LRA:\s*([-\d\.]+)\s*LU", err_txt, flags=re.M | re.S)
            m_tp = re.search(r"True peak:\s*^\s*Peak:\s*([-\d\.inf]+)\s*dBFS", err_txt, flags=re.M | re.S)
            if m_i and "inf" not in m_i.group(1).lower():
                lufs = float(m_i.group(1))
            else:
                all_i = re.findall(r"^\s*I:\s*([-\d\.]+)\s*LUFS", err_txt, flags=re.M)
                if all_i:
                    lufs = float(all_i[-1])
            if m_lra:
                lra_lu = float(m_lra.group(1))
            else:
                all_lra = re.findall(r"^\s*LRA:\s*([-\d\.]+)\s*LU", err_txt, flags=re.M)
                if all_lra:
                    lra_lu = float(all_lra[-1])
            if m_tp and "inf" not in m_tp.group(1).lower():
                tp_db = float(m_tp.group(1))
            else:
                all_tp = re.findall(r"^\s*Peak:\s*([-\d\.]+)\s*dBFS", err_txt, flags=re.M)
                if all_tp:
                    tp_db = float(all_tp[-1])
        except Exception:
            pass

    loi: List[str] = []
    canh_bao: List[str] = []
    if lufs is not None and abs(lufs - target_lufs) > lufs_tol:
        canh_bao.append(f"loudness_off_target:{lufs:.1f}LUFS")
    if tp_db is not None and tp_db > max_true_peak_db:
        loi.append(f"true_peak_clip:{tp_db:.2f}dB>{max_true_peak_db:.1f}dB")
    if lra_lu is not None and lra_lu < lra_min:
        canh_bao.append(f"flat_dynamics_LRA:{lra_lu:.1f}LU<{lra_min:.1f}LU")
    if black_events:
        loi.append(f"black_flash_detected:{len(black_events)}")
    if silence_events:
        loi.append(f"silence_gap_detected:{len(silence_events)}")
    if av_drift_s > max_av_drift_s:
        loi.append(f"av_drift:{av_drift_s:.2f}s>{max_av_drift_s:.2f}s")

    out = {
        "dat": len(loi) == 0,
        "video_path": str(p),
        "video_dur_s": round(v_dur, 3),
        "audio_dur_s": round(a_dur, 3),
        "av_drift_s": round(av_drift_s, 3),
        "lufs": round(lufs, 2) if lufs is not None else None,
        "true_peak_db": round(tp_db, 2) if tp_db is not None else None,
        "lra_lu": round(lra_lu, 2) if lra_lu is not None else None,
        "black_events": black_events,
        "silence_events": silence_events,
        "loi": loi,
        "canh_bao": canh_bao,
    }
    if sig and cache_path and _hw_guard:
        disk_cache[sig] = dict(out)
        _hw_guard.save_disk_cache(cache_path, disk_cache)
    return out


# ============================================================================
# CLI ENTRYPOINT
# ============================================================================


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _save_json(path: str, payload: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_events_input(path: str) -> List[Dict[str, Any]]:
    raw = _load_json(path)
    if isinstance(raw, dict):
        if "events" in raw:
            return list(raw["events"])
        if "scenes" in raw:
            return load_scenes_context_as_events(raw)
    return list(raw or [])


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="VisionCut 3-Step Editorial Engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_grid = sub.add_parser("grid-4beat", help="Generate motion-sorted 2x4 4-Beat contact sheets")
    p_grid.add_argument("--events-json", required=True)
    p_grid.add_argument("--out-dir", required=True)
    p_grid.add_argument("--dai-min", type=float, default=1.8)

    p_score = sub.add_parser("score-scenes", help="Validate and apply AI 4-Beat ratings")
    p_score.add_argument("--events-json", required=True)
    p_score.add_argument("--judgments-json", required=True)
    p_score.add_argument("--out-json", required=True)

    p_seq = sub.add_parser("sequence", help="Sequence scenes via W-Curve retention solver")
    p_seq.add_argument("--events-json", required=True)
    p_seq.add_argument("--out-json", required=True)
    p_seq.add_argument("--target-duration", type=float, default=900.0)
    p_seq.add_argument("--wave-cycle", type=float, default=68.0)

    p_qa = sub.add_parser("qa-script", help="Audit sequenced script against D1..D6 invariants")
    p_qa.add_argument("--script-json", required=True)
    p_qa.add_argument("--out-json", default="")

    args = parser.parse_args(argv)
    if args.cmd == "grid-4beat":
        events = _load_events_input(args.events_json)
        res = generate_4beat_contact_sheets(events, args.out_dir, dai_min=args.dai_min)
        print(json.dumps({"total_events": res["total_events"], "sheets": res["sheets"]}, ensure_ascii=False))
        return 0

    if args.cmd == "score-scenes":
        events = _load_events_input(args.events_json)
        judg = _load_json(args.judgments_json)
        res = validate_and_apply_ai_judgments(events, judg)
        _save_json(args.out_json, res)
        print(json.dumps(res["stats"], ensure_ascii=False))
        return 1 if res["stats"]["error_count"] > 0 and res["stats"]["valid_judgments"] == 0 else 0

    if args.cmd == "sequence":
        events = _load_events_input(args.events_json)
        eps = deal_non_overlapping_episodes(events, num_episodes=1, target_duration_s=args.target_duration)
        res = sequence_w_curve_retention(eps[0]["events"], target_duration_s=args.target_duration, wave_cycle_sec=args.wave_cycle)
        qa = audit_script_invariants(res["body"], hook_event=res.get("hook"))
        payload = {**res, "pacing_scenes": export_events_to_pacing_scenes(res["body"]), "qa": qa}
        _save_json(args.out_json, payload)
        print(json.dumps({"total_duration_s": res["total_duration_s"], "qa_passed": qa["dat"], "bat_bien": qa["bat_bien"]}, ensure_ascii=False))
        return 0

    if args.cmd == "qa-script":
        data = _load_json(args.script_json)
        body = data["body"] if isinstance(data, dict) and "body" in data else data
        hook = data.get("hook") if isinstance(data, dict) else None
        qa = audit_script_invariants(body, hook_event=hook)
        if args.out_json:
            _save_json(args.out_json, qa)
        print(json.dumps(qa, ensure_ascii=False))
        return 0 if qa["dat"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
