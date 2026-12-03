#!/usr/bin/env python3
"""Shared utilities for agentmoment-shield scan and pure-delogo rendering."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np

AGENTMOMENT_ROOT = Path(r"D:\AgentMoment_v1.0.8_Client\AgentMoment_v1.0\automm")
CONTENT_SHIELD_SCRIPTS = Path(r"E:\.agents\skills\content-shield\scripts")


def register_cuda_dlls() -> None:
    """Ensure CUDA 12 / cuDNN 9 DLLs from AgentMoment torch/lib are visible to onnxruntime-gpu."""
    if os.name != "nt":
        return
    for cuda_dir in (
        AGENTMOMENT_ROOT / "Lib" / "site-packages" / "torch" / "lib",
        Path(r"D:\AgentMoment_v1.0.1_Client\AgentMoment_v1.0\automm\Lib\site-packages\torch\lib"),
    ):
        if cuda_dir.is_dir():
            c_str = str(cuda_dir)
            try:
                os.add_dll_directory(c_str)
            except Exception:
                pass
            if c_str not in os.environ.get("PATH", ""):
                os.environ["PATH"] = c_str + os.pathsep + os.environ.get("PATH", "")


register_cuda_dlls()


def ensure_utf8_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def discover_doan_json(video_path: Path, explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).resolve()
        return p if p.exists() else None
    candidates = [
        video_path.with_name(f"{video_path.stem}_doan.json"),
        AGENTMOMENT_ROOT / "work" / "doan_video" / f"{video_path.stem}_doan.json",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def discover_cai_dat(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).resolve()
        return p if p.exists() else None
    p = AGENTMOMENT_ROOT / "work" / "cai_dat.json"
    return p if p.exists() else None


def clamp_delogo_box(box: list[float] | tuple[float, ...], width: int, height: int) -> list[int]:
    """Clamp [x, y, w, h] strictly inside [2..width-2, 2..height-2] for FFmpeg delogo."""
    x, y, w, h = [int(round(v)) for v in box]
    x = max(2, min(width - 6, x))
    y = max(2, min(height - 6, y))
    w = max(4, min(width - 2 - x, w))
    h = max(4, min(height - 2 - y, h))
    return [x, y, w, h]


def box_overlap_frac(box_a: list[int], box_b: list[int]) -> float:
    """Intersection over area of box_a."""
    ax1, ay1, aw, ah = box_a
    bx1, by1, bw, bh = box_b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax1 + aw, bx1 + bw)
    iy2 = min(ay1 + ah, by1 + bh)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    return inter / max(1.0, float(aw * ah))


def is_own_brand_box(cand_box: list[int], brand_box: list[int] | None) -> bool:
    """Return True if cand_box targets or tightly encloses our own channel logo/watermark."""
    if not brand_box:
        return False
    frac_cand = box_overlap_frac(cand_box, brand_box)
    if frac_cand >= 0.40:
        return True
    frac_brand = box_overlap_frac(brand_box, cand_box)
    cand_area = max(1.0, float(cand_box[2] * cand_box[3]))
    brand_area = max(1.0, float(brand_box[2] * brand_box[3]))
    return frac_brand >= 0.65 and cand_area <= brand_area * 3.5


def mask_brand_regions(frame_bgr: np.ndarray, brand_boxes: list[list[int] | None], pad: int = 10) -> np.ndarray:
    """Cleanly inpaint known own-channel logo/watermark boxes on analysis copies so VLMs focus on competitor logos."""
    boxes = [b for b in brand_boxes if b and len(b) == 4 and b[2] > 0 and b[3] > 0]
    if not boxes:
        return frame_bgr
    h, w = frame_bgr.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    for bx, by, bw, bh in boxes:
        x1 = max(0, int(bx) - pad)
        y1 = max(0, int(by) - pad)
        x2 = min(w, int(bx + bw) + pad)
        y2 = min(h, int(by + bh) + pad)
        if x2 > x1 and y2 > y1:
            mask[y1:y2, x1:x2] = 255
    if not np.any(mask):
        return frame_bgr
    return cv2.inpaint(frame_bgr, mask, inpaintRadius=5, flags=cv2.INPAINT_TELEA)


def dedupe_frames(frames_bgr: list[np.ndarray], min_diff: float = 0.65) -> list[np.ndarray]:
    """Drop duplicate/frozen frames so temporal median and variance reflect real frame differences."""
    if len(frames_bgr) <= 1:
        return list(frames_bgr)
    kept = [frames_bgr[0]]
    for fr in frames_bgr[1:]:
        if fr is None or fr.shape != kept[-1].shape:
            continue
        diff = float(np.mean(np.abs(fr.astype(np.float32) - kept[-1].astype(np.float32))))
        if diff >= min_diff:
            kept.append(fr)
    return kept if kept else list(frames_bgr[:1])


def clahe_boost_bgr(img_bgr: np.ndarray, clip_limit: float = 5.0) -> np.ndarray:
    """Enhance local luminance contrast via LAB CLAHE to reveal faint watermarks."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8))
    return cv2.cvtColor(cv2.merge([clahe.apply(l_ch), a_ch, b_ch]), cv2.COLOR_LAB2BGR)


def build_enhanced_views(frames_bgr: list[np.ndarray]) -> dict[str, Any]:
    """
    Build complementary visual representations for high-sensitivity watermark & logo detection:
      - Temporal median across unique frames (suppresses moving scene clutter)
      - Color inversion (inv_med, clahe_inv) for faint light/gray watermarks
      - High-pass positive / inverted / polarity-agnostic abs-inv for ultra-faint overlays over textured surfaces
    """
    uniq = dedupe_frames(frames_bgr)
    f_mid = uniq[len(uniq) // 2]
    f_tail = uniq[-1]
    if len(uniq) >= 2:
        med_bgr = np.median(np.stack(uniq, axis=0), axis=0).astype(np.uint8)
    else:
        med_bgr = f_mid

    inv_med = cv2.bitwise_not(med_bgr)
    inv_mid = cv2.bitwise_not(f_mid)
    clahe_med = clahe_boost_bgr(med_bgr, clip_limit=5.0)
    clahe_inv = cv2.bitwise_not(clahe_med)
    clahe_mid = clahe_boost_bgr(f_mid, clip_limit=5.0)
    clahe_inv_mid = cv2.bitwise_not(clahe_mid)

    gray = cv2.cvtColor(med_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    low = cv2.GaussianBlur(gray, (61, 61), 0)
    hp = gray - low
    hp_pos = cv2.cvtColor(np.clip(128.0 + 7.5 * hp, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    hp_inv = cv2.cvtColor(np.clip(128.0 - 7.5 * hp, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    hp_abs_inv = cv2.cvtColor(np.clip(255.0 - 11.0 * np.abs(hp), 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)

    gray_mid = cv2.cvtColor(f_mid, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hp_mid = gray_mid - cv2.GaussianBlur(gray_mid, (41, 41), 0)
    hp_abs_inv_mid = cv2.cvtColor(np.clip(255.0 - 11.0 * np.abs(hp_mid), 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)

    return {
        "unique_frames": uniq,
        "f_mid": f_mid,
        "f_tail": f_tail,
        "med_bgr": med_bgr,
        "inv_med": inv_med,
        "inv_mid": inv_mid,
        "clahe_med": clahe_med,
        "clahe_inv": clahe_inv,
        "clahe_inv_mid": clahe_inv_mid,
        "hp_pos": hp_pos,
        "hp_inv": hp_inv,
        "hp_abs_inv": hp_abs_inv,
        "hp_abs_inv_mid": hp_abs_inv_mid,
    }


def compute_brand_spec(cai_dat_path: Path | None, width: int, height: int) -> dict[str, Any]:
    """Compute channel brand logo & mid watermark placement boxes from cai_dat.json."""
    spec: dict[str, Any] = {"logo": None, "wm": None}
    if not cai_dat_path or not cai_dat_path.exists():
        return spec
    try:
        cfg = json.loads(cai_dat_path.read_text(encoding="utf-8"))
    except Exception:
        return spec

    sx = width / 1920.0
    sy = height / 1080.0

    if cfg.get("logo_enabled"):
        lp = Path(str(cfg.get("logo_path") or ""))
        if lp.exists():
            img = cv2.imread(str(lp), cv2.IMREAD_UNCHANGED)
            if img is not None:
                ih, iw = img.shape[:2]
                if cfg.get("logo_giu_nguyen_size"):
                    tw = max(4, int(round(iw * sx)))
                    th = max(4, int(round(ih * sy)))
                else:
                    target_w = float(cfg.get("logo_rong") or 251) * sx
                    tw = max(4, int(round(target_w)))
                    th = max(4, int(round(tw * (ih / max(1, iw)))))
                cx = float(cfg.get("logo_pos_x") or 165.3) * sx
                cy = float(cfg.get("logo_pos_y") or 115.0) * sy
                lx = int(round(cx - tw / 2.0))
                ly = int(round(cy - th / 2.0))
                spec["logo"] = {
                    "path": str(lp),
                    "box": [lx, ly, tw, th],
                    "x": lx,
                    "y": ly,
                    "w": tw,
                    "h": th,
                    "opacity": float(cfg.get("logo_opacity_pct", 100.0)) / 100.0,
                    "blend": str(cfg.get("logo_blend_mode") or "normal"),
                }

    if cfg.get("wm_enabled") or cfg.get("wm_mid_bat"):
        wp = Path(str(cfg.get("wm_mid_file") or cfg.get("wm_path") or ""))
        if wp.exists():
            img = cv2.imread(str(wp), cv2.IMREAD_UNCHANGED)
            if img is not None:
                ih, iw = img.shape[:2]
                scale_pct = float(cfg.get("wm_mid_scale_pct") or 20.0) / 100.0
                tw = max(4, int(round(iw * scale_pct * sx)))
                th = max(4, int(round(ih * scale_pct * sy)))
                cx = float(cfg.get("wm_mid_pos_x") or 960.0) * sx
                cy = float(cfg.get("wm_mid_pos_y") or 950.0) * sy
                wx = int(round(cx - tw / 2.0))
                wy = int(round(cy - th / 2.0))
                spec["wm"] = {
                    "path": str(wp),
                    "box": [wx, wy, tw, th],
                    "x": wx,
                    "y": wy,
                    "w": tw,
                    "h": th,
                    "opacity": float(cfg.get("wm_mid_opacity_pct", 5.0)) / 100.0,
                    "rot_deg": float(cfg.get("wm_mid_rot_deg", 0.0)),
                    "blend": str(cfg.get("wm_mid_blend_mode") or "normal"),
                }
    return spec


def detect_cuts_standalone(video_path: Path, sample_step_sec: float = 0.5) -> list[dict[str, Any]]:
    """Fast scene-cut segmenter for standalone videos without a _doan.json file."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    duration = total_frames / fps
    step_frames = max(1, int(round(sample_step_sec * fps)))

    cuts = [0.0]
    prev_small = None
    fi = 0
    while fi < total_frames:
        ok = cap.grab()
        if not ok:
            break
        if fi % step_frames == 0:
            ok2, fr = cap.retrieve()
            if not ok2 or fr is None:
                break
            small = cv2.cvtColor(cv2.resize(fr, (160, 90)), cv2.COLOR_BGR2GRAY)
            if prev_small is not None:
                mad = float(np.mean(cv2.absdiff(small, prev_small)))
                t_sec = fi / fps
                if mad > 24.0 and (t_sec - cuts[-1]) >= 1.5:
                    cuts.append(round(t_sec, 3))
            prev_small = small
        fi += 1
    cap.release()
    cuts.append(round(duration, 3))

    segments = []
    for idx in range(len(cuts) - 1):
        s_sec, e_sec = cuts[idx], cuts[idx + 1]
        if e_sec - s_sec < 0.3:
            continue
        segments.append({
            "idx": len(segments),
            "pha": len(segments),
            "start_sec": s_sec,
            "end_sec": e_sec,
            "src_name": video_path.name,
            "src_file": str(video_path),
            "is_pillarbox": False,
            "active_box": None,
        })
    return segments


def load_segments(video_path: Path, doan_json: Path | None, total_duration: float) -> list[dict[str, Any]]:
    """Load phases from AgentMoment _doan.json or auto-segment standalone video."""
    if not doan_json or not doan_json.exists():
        return detect_cuts_standalone(video_path)

    raw = json.loads(doan_json.read_text(encoding="utf-8"))
    doan_list = raw.get("doan", [])
    segments = []
    for entry in doan_list:
        if entry.get("kieu") == "thumb_cuoi":
            continue
        s_sec = float(entry.get("bat_dau", 0.0))
        e_sec = float(entry.get("het", s_sec + float(entry.get("dai", 0.0))))
        e_sec = min(total_duration, max(s_sec + 0.1, e_sec))
        nguon = entry.get("nguon") or {}
        qa = entry.get("smudge_qa_step5") or {}
        unblur = nguon.get("unblur_crop") or {}
        pha = entry.get("pha")
        if pha is None:
            pha = len(segments)
        is_pillarbox = bool(qa.get("is_pillarbox", False) or unblur.get("co_vien_mo", False))
        active_box = qa.get("active_box")
        if not active_box and unblur.get("co_vien_mo"):
            active_box = [
                int(unblur.get("x_start", 0)),
                int(unblur.get("y_start", 0)),
                int(unblur.get("w_act", 1920)),
                int(unblur.get("h_act", 1080)),
            ]
        segments.append({
            "idx": len(segments),
            "pha": int(pha),
            "start_sec": round(s_sec, 3),
            "end_sec": round(e_sec, 3),
            "src_name": Path(str(nguon.get("file") or video_path.name)).name,
            "src_file": str(nguon.get("file") or ""),
            "is_pillarbox": is_pillarbox,
            "active_box": active_box,
        })
    return segments


def extract_phase_frames_ffmpeg(
    video_path: Path,
    segments: list[dict[str, Any]],
    cache_dir: Path,
    max_workers: int = 12,
    num_frames: int = 3,
    return_paths: bool = False,
) -> dict[int, list[Any]]:
    """
    Fast parallel extraction of representative frames evenly spaced across [8% .. 92%]
    for each phase segment using FFmpeg.
    Caches extracted JPEGs in cache_dir so repeated scans/previews are instant.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    v_str = str(video_path)
    num_frames = max(2, int(num_frames))

    def _grab_seg(seg: dict[str, Any]) -> tuple[int, list[Any]]:
        idx = seg["idx"]
        p_dir = cache_dir / f"seg_{idx:04d}"
        p_dir.mkdir(parents=True, exist_ok=True)
        f_paths = [p_dir / f"f_{k:02d}.jpg" for k in range(1, num_frames + 1)]

        if not all(fp.exists() and fp.stat().st_size > 1000 for fp in f_paths):
            for fp in p_dir.glob("f_*.jpg"):
                fp.unlink(missing_ok=True)
            s_sec = float(seg["start_sec"])
            e_sec = float(seg["end_sec"])
            dur = max(0.3, e_sec - s_sec)
            t0 = s_sec + dur * 0.08
            span = max(0.20, dur * 0.84)
            fps_val = float(max(1, num_frames - 1)) / span
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{t0:.3f}",
                "-i", v_str,
                "-t", f"{span + 0.40:.3f}",
                "-vf", f"setpts=PTS-STARTPTS,fps={fps_val:.6f}:start_time=0:round=down",
                "-frames:v", str(num_frames),
                "-q:v", "2",
                str(p_dir / "f_%02d.jpg"),
            ]
            subprocess.run(cmd, capture_output=True)

            # Fallback for ultra-short or end-of-stream segments if fewer than num_frames were emitted
            missing = [k for k, fp in enumerate(f_paths, start=1) if not (fp.exists() and fp.stat().st_size > 1000)]
            if missing and dur > 0.15:
                ratios = np.linspace(0.08, 0.92, num_frames)
                for k, fp in zip(range(1, num_frames + 1), f_paths):
                    if fp.exists() and fp.stat().st_size > 1000:
                        continue
                    tk = min(max(0.0, e_sec - 0.06), s_sec + dur * float(ratios[k - 1]))
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", f"{tk:.3f}",
                            "-i", v_str,
                            "-frames:v", "1",
                            "-q:v", "2",
                            str(fp),
                        ],
                        capture_output=True,
                    )

        valid_paths = [fp for fp in f_paths if fp.exists() and fp.stat().st_size > 500]
        if return_paths:
            return idx, valid_paths
        frames = []
        for fp in valid_paths:
            im = cv2.imread(str(fp))
            if im is not None:
                frames.append(im)
        return idx, frames

    results: dict[int, list[Any]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for idx, res_items in ex.map(_grab_seg, segments):
            results[idx] = res_items
    return results


def draw_ruler_ticks(band: np.ndarray, width: int, is_top: bool, y_offset: int = 0) -> None:
    """Draw 100px X ticks and round-50px full-width Y guide lines onto a TOP/BOT band."""
    h = band.shape[0]
    tick_y = h - 18 if is_top else 16
    for x in range(100, width, 100):
        cv2.line(band, (x, 0), (x, 8 if is_top else h - 1), (0, 210, 255), 1)
        cv2.putText(band, str(x), (x + 3, tick_y), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
    start_y = ((y_offset + 49) // 50) * 50
    for y_abs in range(start_y, y_offset + h, 50):
        yl = y_abs - y_offset
        if 0 < yl < h:
            cv2.line(band, (0, yl), (width - 1, yl), (255, 190, 0), 1)
            cv2.putText(band, str(y_abs), (8, max(12, yl - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (255, 220, 0), 1)
