#!/usr/bin/env python3
"""
Visual Tracking & Multi-Frame Interpolation Engine for Content Shield
Detects, interpolates, and tracks watermarks, channel bugs, logos, and text overlays across video frames
using PaddleOCR-VL-1.5 ONNX INT4, LocateAnything-3B, Temporal Edge Variance, and OpenCV Tracking.
100% Direct Video Frame Processing (Replaces Premiere Pro timeline masking).
"""
import os
import sys
import json
import cv2
import numpy as np
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def load_config():
    cfg_file = Path(__file__).resolve().parent.parent / "config.json"
    if cfg_file.exists():
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


CONFIG = load_config()


def resolve_zone_box(zone_name, width, height, custom_box=None):
    """
    Converts relative zone preset or custom input to integer pixel box [x, y, w, h].
    """
    if custom_box is not None and len(custom_box) == 4:
        x, y, w, h = custom_box
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0:
            x = int(x * width)
            y = int(y * height)
            w = int(w * width)
            h = int(h * height)
        else:
            x, y, w, h = int(x), int(y), int(w), int(h)
        x = max(0, min(x, width - 10))
        y = max(0, min(y, height - 10))
        w = max(10, min(w, width - x))
        h = max(10, min(h, height - y))
        return [x, y, w, h]

    presets = CONFIG.get("preset_zones", {})
    if zone_name in presets and "relative_box" in presets[zone_name]:
        rx, ry, rw, rh = presets[zone_name]["relative_box"]
        x = int(rx * width)
        y = int(ry * height)
        w = int(rw * width)
        h = int(rh * height)
        return [x, y, w, h]

    return [int(0.76 * width), int(0.02 * height), int(0.22 * width), int(0.12 * height)]


def auto_pinpoint_watermark(video_path, zone_box, sample_count=15):
    """
    Samples frames across the video within zone_box and identifies the static logo / watermark
    by looking for high-frequency edge regions that have low temporal variance (static).
    Returns refined tight bounding box [x, y, w, h] or original zone_box if indistinct.
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return zone_box

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames <= 10:
        cap.release()
        return zone_box

    zx, zy, zw, zh = zone_box
    step = max(1, total_frames // (sample_count + 1))
    frames_roi = []

    for i in range(1, sample_count + 1):
        target_f = i * step
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_f)
        ret, frame = cap.read()
        if not ret or frame is None:
            continue
        roi = frame[zy : zy + zh, zx : zx + zw]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        frames_roi.append(gray.astype(np.float32))

    cap.release()

    if len(frames_roi) < 3:
        return zone_box

    stack = np.stack(frames_roi, axis=0)
    std_map = np.std(stack, axis=0)
    mean_map = np.mean(stack, axis=0)

    sobelx = cv2.Sobel(mean_map, cv2.CV_32F, 1, 0, ksize=3)
    sobely = cv2.Sobel(mean_map, cv2.CV_32F, 0, 1, ksize=3)
    edge_map = np.sqrt(sobelx**2 + sobely**2)

    norm_edge = edge_map / (np.max(edge_map) + 1e-5)
    norm_static = 1.0 - (std_map / (np.max(std_map) + 1e-5))
    watermark_mask = (norm_edge * norm_static) > 0.35

    if np.sum(watermark_mask) > 100:
        uint8_mask = (watermark_mask * 255).astype(np.uint8)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        dilated = cv2.dilate(uint8_mask, kernel, iterations=2)
        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if contours:
            boxes = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > 50]
            if boxes:
                min_x = min(b[0] for b in boxes)
                min_y = min(b[1] for b in boxes)
                max_x = max(b[0] + b[2] for b in boxes)
                max_y = max(b[1] + b[3] for b in boxes)

                pad = 8
                nx = max(0, zx + min_x - pad)
                ny = max(0, zy + min_y - pad)
                nw = min(zw, (max_x - min_x) + 2 * pad)
                nh = min(zh, (max_y - min_y) + 2 * pad)
                return [int(nx), int(ny), int(nw), int(nh)]

    return zone_box


def track_moving_roi(video_path, initial_box, max_frames=None, sample_step=2):
    """
    Tracks initial_box across video frames using OpenCV TrackerMIL.
    Outputs a list of keyframe entries: [{"frame": f, "time_sec": t, "box": [x,y,w,h], "confidence": 1.0}]
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video file: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    limit_frames = total_frames if max_frames is None else min(total_frames, max_frames)

    ret, first_frame = cap.read()
    if not ret or first_frame is None:
        cap.release()
        raise RuntimeError(f"Could not read first frame from: {video_path}")

    tracker = cv2.TrackerMIL_create()
    bbox = tuple(int(b) for b in initial_box)
    tracker.init(first_frame, bbox)

    keyframes = [{
        "frame": 0,
        "time_sec": 0.0,
        "box": [int(b) for b in bbox],
        "confidence": 1.0,
    }]

    current_frame = 1
    last_known_box = list(bbox)

    while current_frame < limit_frames:
        ret, frame = cap.read()
        if not ret or frame is None:
            break

        if current_frame % sample_step == 0:
            success, box = tracker.update(frame)
            if success:
                x, y, w, h = [int(v) for v in box]
                last_known_box = [x, y, w, h]
                conf = 0.95
            else:
                x, y, w, h = last_known_box
                conf = 0.30

            keyframes.append({
                "frame": current_frame,
                "time_sec": round(current_frame / fps, 4),
                "box": [x, y, w, h],
                "confidence": conf,
            })

        current_frame += 1

    cap.release()
    return keyframes


def interpolate_box_at_time(trajectory: list[dict], time_sec: float, width: int, height: int) -> list[int]:
    """
    Linearly interpolates bounding box [x, y, w, h] at time_sec between extracted keyframes.
    """
    if not trajectory:
        return [0, 0, 10, 10]
    if len(trajectory) == 1 or time_sec <= trajectory[0]["time_sec"]:
        b = trajectory[0]["box"]
        return [int(v) for v in b]
    if time_sec >= trajectory[-1]["time_sec"]:
        b = trajectory[-1]["box"]
        return [int(v) for v in b]

    for i in range(len(trajectory) - 1):
        k0 = trajectory[i]
        k1 = trajectory[i + 1]
        t0 = float(k0["time_sec"])
        t1 = float(k1["time_sec"])
        if t0 <= time_sec <= t1:
            if abs(t1 - t0) < 1e-6:
                return [int(v) for v in k0["box"]]
            alpha = (time_sec - t0) / (t1 - t0)
            b0 = k0["box"]
            b1 = k1["box"]
            ix = int(round(b0[0] + alpha * (b1[0] - b0[0])))
            iy = int(round(b0[1] + alpha * (b1[1] - b0[1])))
            iw = int(round(b0[2] + alpha * (b1[2] - b0[2])))
            ih = int(round(b0[3] + alpha * (b1[3] - b0[3])))
            ix = max(1, min(width - 4, ix))
            iy = max(1, min(height - 4, iy))
            iw = max(4, min(width - ix - 1, iw))
            ih = max(4, min(height - iy - 1, ih))
            return [ix, iy, iw, ih]

    return [int(v) for v in trajectory[-1]["box"]]


def build_shield_manifest(
    video_path,
    zone="auto",
    mode="hybrid_auto",
    is_static=True,
    custom_box=None,
    auto_detect=False,
    use_paddleocr_vl=True,
    use_locate_anything=False,
    num_samples=4,
    paddle_engine=None,
    sensitive=False,
    la_engine=None,
):
    """
    Builds a complete ContentShieldManifest dictionary for direct video inpainting/delogo.
    When use_paddleocr_vl=True and zone='auto' (and no custom_box is forced), automatically extracts
    frames and detects all watermarks, logos, and text via PaddleOCR-VL-1.5 + Temporal Edge Persistence.
    """
    if use_paddleocr_vl and zone == "auto" and custom_box is None:
        try:
            from paddleocr_vl_engine import extract_and_analyze_video
        except ImportError:
            from .paddleocr_vl_engine import extract_and_analyze_video

        manifest = extract_and_analyze_video(
            video_path=str(video_path),
            paddle_engine=paddle_engine,
            use_locate_anything=use_locate_anything,
            num_samples=num_samples,
            sensitive=sensitive,
            la_engine=la_engine,
            track_moving=not is_static,
        )
        if mode != "hybrid_auto":
            for job in manifest.get("shield_jobs", []):
                job["mode"] = mode
        return manifest

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot probe video: {video_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    duration = total_frames / fps
    cap.release()

    effective_zone = "top_right" if zone == "auto" else zone
    box = resolve_zone_box(effective_zone, width, height, custom_box)

    if auto_detect and is_static:
        box = auto_pinpoint_watermark(video_path, box)

    if not is_static:
        keyframes = track_moving_roi(video_path, box, sample_step=2)
    else:
        keyframes = [
            {"frame": 0, "time_sec": 0.0, "box": box, "confidence": 1.0},
            {"frame": max(1, total_frames - 1), "time_sec": round(duration, 4), "box": box, "confidence": 1.0},
        ]

    resolved_mode = "stroke_inpaint" if mode == "hybrid_auto" else mode

    manifest = {
        "source_file": str(Path(video_path).resolve()).replace("\\", "/"),
        "created_at": Path(video_path).name,
        "duration_seconds": round(duration, 3),
        "fps": round(fps, 3),
        "total_frames": total_frames,
        "video_dimensions": {"width": width, "height": height},
        "engine": "OpenCV-Tracker-Direct",
        "shield_jobs": [
            {
                "job_id": f"shield_{effective_zone}_{resolved_mode}",
                "label": effective_zone,
                "detector_source": "custom_roi" if custom_box is not None else "zone_preset",
                "mode": resolved_mode,
                "zone_name": effective_zone,
                "is_static": is_static,
                "start_sec": 0.0,
                "end_sec": round(duration, 3),
                "initial_box": box,
                "keyframe_trajectory": keyframes,
            }
        ],
    }
    return manifest
