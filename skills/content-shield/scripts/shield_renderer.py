#!/usr/bin/env python3
"""
Hardware-Accelerated Direct Video Inpaint & Shield Renderer
Removes watermarks, channel logos, IDs, and hard subtitles directly inside the video stream via:
  1. Static Corner Delogo: FFmpeg spatial delogo interpolation from surrounding pixels.
  2. Direct Stroke Inpainting (stroke_inpaint): Morphological Top-Hat/Black-Hat + Sobel stroke extraction
     + cv2.INPAINT_TELEA so non-text background pixels inside the box remain crisp (no smudge/blur blobs).
  3. Dynamic Multi-Frame Keyframe Interpolation: Smooth frame-accurate box interpolation for moving overlays.
  4. Direct Obscuration Fallbacks: gaussian_blur, mosaic, solid_mask.
Generates side-by-side BEFORE vs AFTER preview JPEGs for mandatory AI Vision (read_file) verification.
"""
import os
import sys
import subprocess
import cv2
import numpy as np
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from shield_tracker import interpolate_box_at_time
except ImportError:
    from .shield_tracker import interpolate_box_at_time


def test_nvenc():
    try:
        res = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=5)
        return "h264_nvenc" in res.stdout
    except Exception:
        return False


HAS_NVENC = test_nvenc()


def extract_stroke_mask(roi_bgr: np.ndarray) -> np.ndarray:
    """
    Extracts a binary stroke mask (uint8, 0 or 255) isolating text characters, watermark strokes,
    and logo edges inside roi_bgr while preserving the underlying natural background pixels.
    Combines Morphological Top-Hat (bright text), Black-Hat (dark text), and Sobel edge energy.
    """
    rh, rw = roi_bgr.shape[:2]
    if rh < 4 or rw < 4:
        return np.full((rh, rw), 255, dtype=np.uint8)

    gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
    k_size = max(9, min(25, (min(rh, rw) // 3) | 1))
    struct_k = cv2.getStructuringElement(cv2.MORPH_RECT, (k_size, k_size))

    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, struct_k)
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, struct_k)
    stroke_energy = cv2.max(tophat, blackhat)

    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.sqrt(gx * gx + gy * gy)
    grad_u8 = np.clip(grad * (255.0 / (np.max(grad) + 1e-5)), 0, 255).astype(np.uint8)

    combined = cv2.addWeighted(stroke_energy, 0.7, grad_u8, 0.3, 0)
    # Split into local horizontal strips when wide so bright side ("Cut") does not mask out ultra-faint side ("est Lands")
    if rw >= max(100, int(rh * 1.8)):
        n_tiles = max(2, min(6, rw // 75))
        mask = np.zeros((rh, rw), dtype=np.uint8)
        step_x = rw // n_tiles
        for ti in range(n_tiles):
            sx1 = ti * step_x
            sx2 = rw if ti == n_tiles - 1 else (ti + 1) * step_x
            tile = combined[:, sx1:sx2]
            t_val = max(8, min(20, int(np.percentile(tile, 55))))
            _, t_mask = cv2.threshold(tile, t_val, 255, cv2.THRESH_BINARY)
            mask[:, sx1:sx2] = t_mask
    else:
        thresh_val = max(8, min(22, int(np.percentile(combined, 58))))
        _, mask = cv2.threshold(combined, thresh_val, 255, cv2.THRESH_BINARY)

    dilate_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.dilate(mask, dilate_k, iterations=3)

    if rh > 8 and rw > 8:
        mask[:2, :] = 0
        mask[-2:, :] = 0
        mask[:, :2] = 0
        mask[:, -2:] = 0

    if np.count_nonzero(mask) < max(12, int(rh * rw * 0.02)):
        mask[2 : rh - 2, 2 : rw - 2] = 255

    return mask


def apply_region_shield_on_frame(frame_bgr: np.ndarray, box: list[int], mode: str) -> None:
    """
    In-place modification of frame_bgr within box [x, y, w, h] using the specified direct removal mode.
    """
    fh, fw = frame_bgr.shape[:2]
    x, y, w, h = [int(v) for v in box]
    x = max(0, min(fw - 4, x))
    y = max(0, min(fh - 4, y))
    w = max(4, min(fw - x, w))
    h = max(4, min(fh - y, h))

    effective_mode = "stroke_inpaint" if mode == "hybrid_auto" else mode

    if effective_mode == "stroke_inpaint":
        ctx = 6
        cx1 = max(0, x - ctx)
        cy1 = max(0, y - ctx)
        cx2 = min(fw, x + w + ctx)
        cy2 = min(fh, y + h + ctx)
        crop = frame_bgr[cy1:cy2, cx1:cx2]
        mask = extract_stroke_mask(crop)
        # Re-allow inpainting up to frame edge if box touches border
        if y <= 3:
            mask[:4, 2:-2] = np.maximum(mask[:4, 2:-2], mask[4:8, 2:-2] if mask.shape[0] >= 8 else 255)
        if x <= 3:
            mask[2:-2, :4] = np.maximum(mask[2:-2, :4], mask[2:-2, 4:8] if mask.shape[1] >= 8 else 255)
        inpainted = cv2.inpaint(crop, mask, inpaintRadius=6, flags=cv2.INPAINT_TELEA)
        frame_bgr[cy1:cy2, cx1:cx2] = inpainted
    elif effective_mode == "delogo":
        ctx = 5
        cx1 = max(0, x - ctx)
        cy1 = max(0, y - ctx)
        cx2 = min(fw, x + w + ctx)
        cy2 = min(fh, y + h + ctx)
        crop = frame_bgr[cy1:cy2, cx1:cx2]
        mask = np.zeros(crop.shape[:2], dtype=np.uint8)
        mask[y - cy1 : y - cy1 + h, x - cx1 : x - cx1 + w] = 255
        inpainted = cv2.inpaint(crop, mask, inpaintRadius=6, flags=cv2.INPAINT_TELEA)
        frame_bgr[cy1:cy2, cx1:cx2] = inpainted
    elif effective_mode == "gaussian_blur":
        roi = frame_bgr[y : y + h, x : x + w]
        k = max(15, (min(w, h) // 2) | 1)
        blurred = cv2.GaussianBlur(roi, (k, k), 0)
        yy, xx = np.ogrid[:h, :w]
        dist_edge = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy)).astype(np.float32)
        feather_px = max(3.0, min(12.0, min(w, h) * 0.15))
        alpha = np.clip(dist_edge / feather_px, 0.0, 1.0)[..., None]
        frame_bgr[y : y + h, x : x + w] = (blurred * alpha + roi * (1.0 - alpha)).astype(np.uint8)
    elif effective_mode == "mosaic":
        roi = frame_bgr[y : y + h, x : x + w]
        factor = max(4, min(20, min(w, h) // 5))
        small_w = max(2, w // factor)
        small_h = max(2, h // factor)
        small = cv2.resize(roi, (small_w, small_h), interpolation=cv2.INTER_LINEAR)
        mosaic_roi = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        frame_bgr[y : y + h, x : x + w] = mosaic_roi
    elif effective_mode == "solid_mask":
        frame_bgr[y : y + h, x : x + w] = 0


def build_filter_graph(mode, box, width, height, start_sec=None, end_sec=None):
    """
    Constructs FFmpeg video filter string for single static box [x,y,w,h].
    """
    x, y, w, h = [int(v) for v in box]
    x = x - (x % 2)
    y = y - (y % 2)
    w = max(4, w - (w % 2))
    h = max(4, h - (h % 2))

    enable_expr = ""
    if start_sec is not None and end_sec is not None:
        enable_expr = f":enable='between(t,{start_sec:.3f},{end_sec:.3f})'"

    if mode == "delogo":
        delogo_x = max(2, min(width - 6, x))
        delogo_y = max(2, min(height - 6, y))
        delogo_w = max(4, min(w, width - delogo_x - 2))
        delogo_h = max(4, min(h, height - delogo_y - 2))
        return f"delogo=x={delogo_x}:y={delogo_y}:w={delogo_w}:h={delogo_h}:show=0{enable_expr}"

    elif mode == "gaussian_blur":
        safe_radius = max(1, min(20, (min(w, h) // 2) - 1))
        return f"[0:v]crop={w}:{h}:{x}:{y},boxblur=luma_radius={safe_radius}:luma_power=3[b];[0:v][b]overlay={x}:{y}{enable_expr}"

    elif mode == "mosaic":
        factor = max(2, min(16, min(w, h) // 4))
        return f"[0:v]crop={w}:{h}:{x}:{y},scale=iw/{factor}:ih/{factor}:flags=neighbor,scale={w}:{h}:flags=neighbor[m];[0:v][m]overlay={x}:{y}{enable_expr}"

    elif mode == "solid_mask":
        return f"drawbox=x={x}:y={y}:w={w}:h={h}:color=black@1.0:t=fill{enable_expr}"

    else:
        delogo_x = max(2, min(width - 6, x))
        delogo_y = max(2, min(height - 6, y))
        delogo_w = max(4, min(w, width - delogo_x - 2))
        delogo_h = max(4, min(h, height - delogo_y - 2))
        return f"delogo=x={delogo_x}:y={delogo_y}:w={delogo_w}:h={delogo_h}:show=0{enable_expr}"


def render_shielded_video(
    source_path,
    output_path,
    mode="hybrid_auto",
    box=None,
    manifest=None,
    overwrite=True,
):
    """
    Renders clean video with all detected or specified watermarks/logos/text removed directly in the video stream.
    Supports:
      - Multi-job manifest with dynamic trajectory interpolation & mixed delogo + stroke_inpaint.
      - Fast GPU-accelerated FFmpeg delogo filter chain when all jobs are static corner delogos.
      - Frame-by-frame OpenCV pipe into FFmpeg NVENC/x264 when stroke_inpaint or dynamic tracking is required.
    """
    src = Path(source_path).resolve()
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot read video: {src}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    duration = total_frames / fps

    jobs = []
    if manifest and "shield_jobs" in manifest:
        jobs = manifest["shield_jobs"]
    elif box is not None:
        jobs = [{
            "job_id": "single_box",
            "mode": "stroke_inpaint" if mode == "hybrid_auto" else mode,
            "is_static": True,
            "start_sec": 0.0,
            "end_sec": duration,
            "initial_box": box,
            "keyframe_trajectory": [{"frame": 0, "time_sec": 0.0, "box": box}],
        }]

    if not jobs:
        cap.release()
        cmd_copy = ["ffmpeg", "-y" if overwrite else "-n", "-i", str(src), "-c", "copy", str(out)]
        subprocess.run(cmd_copy, capture_output=True, text=True, check=True)
        return str(out)

    all_static_delogo = all(
        j.get("is_static", True)
        and (j.get("mode") == "delogo" or mode == "delogo")
        and mode != "stroke_inpaint"
        for j in jobs
    )

    vcodec = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "19"] if HAS_NVENC else ["-c:v", "libx264", "-crf", "19", "-preset", "fast"]
    ts_args = ["-video_track_timescale", str(int(round(fps * 1000)))] if abs(fps - round(fps)) < 0.05 else []

    if all_static_delogo:
        cap.release()
        filters = []
        for j in jobs:
            s_sec = j.get("start_sec", 0.0)
            e_sec = j.get("end_sec", duration)
            use_window = s_sec > 0.1 or e_sec < duration - 0.1
            filters.append(
                build_filter_graph(
                    "delogo",
                    j["initial_box"],
                    width,
                    height,
                    start_sec=s_sec if use_window else None,
                    end_sec=e_sec if use_window else None,
                )
            )
        vf_chain = ",".join(filters)
        cmd = [
            "ffmpeg", "-y" if overwrite else "-n",
            "-loglevel", "error",
            "-i", str(src),
            "-vf", vf_chain,
            *vcodec,
            "-pix_fmt", "yuv420p",
            *ts_args,
            "-c:a", "copy",
            str(out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            return str(out)
        cap = cv2.VideoCapture(str(src))

    # Separate static delogo filters when hybrid_auto has both static corner delogo & inpaint/dynamic jobs
    static_delogo_filters = []
    pipe_jobs = []
    for j in jobs:
        job_mode = j.get("mode", mode) if mode == "hybrid_auto" else mode
        if job_mode == "delogo" and j.get("is_static", True):
            s_sec = j.get("start_sec", 0.0)
            e_sec = j.get("end_sec", duration)
            use_window = s_sec > 0.1 or e_sec < duration - 0.1
            static_delogo_filters.append(
                build_filter_graph(
                    "delogo",
                    j["initial_box"],
                    width,
                    height,
                    start_sec=s_sec if use_window else None,
                    end_sec=e_sec if use_window else None,
                )
            )
        else:
            pipe_jobs.append(j)

    vf_extra = ["-vf", ",".join(static_delogo_filters)] if static_delogo_filters else []

    ffmpeg_cmd = [
        "ffmpeg", "-y" if overwrite else "-n",
        "-loglevel", "error",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}",
        "-r", f"{fps:.6f}",
        "-i", "-",
        "-i", str(src),
        "-map", "0:v:0",
        "-map", "1:a?",
        *vf_extra,
        *vcodec,
        "-pix_fmt", "yuv420p",
        *ts_args,
        "-c:a", "copy",
        str(out),
    ]

    import tempfile
    err_tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".log")
    err_tmp_path = err_tmp.name
    err_tmp.close()

    with open(err_tmp_path, "wb") as err_f:
        proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE, stderr=err_f)
        frame_idx = 0
        try:
            while True:
                ret, frame = cap.read()
                if not ret or frame is None:
                    break
                t_sec = frame_idx / fps
                for j in pipe_jobs:
                    s_sec = float(j.get("start_sec", 0.0))
                    e_sec = float(j.get("end_sec", duration + 1.0))
                    if not (s_sec <= t_sec <= e_sec):
                        continue
                    if j.get("is_static", True) or not j.get("keyframe_trajectory"):
                        cur_box = j["initial_box"]
                    else:
                        cur_box = interpolate_box_at_time(j["keyframe_trajectory"], t_sec, width, height)
                    job_mode = j.get("mode", mode) if mode == "hybrid_auto" else mode
                    apply_region_shield_on_frame(frame, cur_box, job_mode)
                proc.stdin.write(frame.tobytes())
                frame_idx += 1
        finally:
            cap.release()
            if proc.stdin:
                proc.stdin.close()
        proc.wait()

    stderr_bytes = b""
    try:
        with open(err_tmp_path, "rb") as err_f:
            stderr_bytes = err_f.read()
        os.remove(err_tmp_path)
    except Exception:
        pass
    if proc.returncode != 0:
        err_msg = stderr_bytes.decode("utf-8", errors="replace")
        raise RuntimeError(f"FFmpeg direct inpaint pipe error: {err_msg[-800:]}")

    return str(out)


def generate_shield_preview(source_path, box_or_manifest, preview_path=None, sample_sec=None):
    """
    Extracts representative frame(s), builds a side-by-side comparison sheet:
      LEFT: Original Frame with Detected Boxes & Labels (PaddleOCR-VL / LocateAnything-3B)
      RIGHT: Direct Inpainted / Clean Frame (Stroke Inpaint / Delogo)
    Saves a JPEG for mandatory AI Vision (read_file) verification.
    """
    cap = cv2.VideoCapture(str(source_path))
    if not cap.isOpened():
        return None

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    duration = total_frames / fps

    if isinstance(box_or_manifest, dict) and "shield_jobs" in box_or_manifest:
        jobs = box_or_manifest["shield_jobs"]
    elif isinstance(box_or_manifest, (list, tuple)) and len(box_or_manifest) == 4:
        jobs = [{
            "job_id": "preview_box",
            "label": "target",
            "mode": "stroke_inpaint",
            "is_static": True,
            "start_sec": 0.0,
            "end_sec": duration,
            "initial_box": list(box_or_manifest),
            "keyframe_trajectory": [{"frame": 0, "time_sec": 0.0, "box": list(box_or_manifest)}],
        }]
    else:
        jobs = []

    if sample_sec is None:
        if jobs and jobs[0].get("keyframe_trajectory"):
            traj = jobs[0]["keyframe_trajectory"]
            sample_sec = float(traj[len(traj) // 2]["time_sec"])
        else:
            sample_sec = duration * 0.5

    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, min(total_frames - 1, int(round(sample_sec * fps)))))
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        return None

    before_img = frame.copy()
    after_img = frame.copy()

    for j in jobs:
        s_sec = float(j.get("start_sec", 0.0))
        e_sec = float(j.get("end_sec", duration + 1.0))
        if not (s_sec <= sample_sec <= e_sec):
            continue
        if j.get("is_static", True) or not j.get("keyframe_trajectory"):
            cur_box = j["initial_box"]
        else:
            cur_box = interpolate_box_at_time(j["keyframe_trajectory"], sample_sec, width, height)
        x, y, w, h = [int(v) for v in cur_box]
        lbl = j.get("label", "wm")
        j_mode = j.get("mode", "stroke_inpaint")

        cv2.rectangle(before_img, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.putText(
            before_img,
            f"{lbl} [{j_mode}]",
            (max(4, x), max(22, y - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.58,
            (0, 255, 0),
            2,
        )
        apply_region_shield_on_frame(after_img, cur_box, j_mode)

    pw, ph = 960, 540
    left_p = cv2.resize(before_img, (pw, ph))
    right_p = cv2.resize(after_img, (pw, ph))
    cv2.line(left_p, (pw - 1, 0), (pw - 1, ph), (120, 120, 120), 2)

    hdr_l = np.zeros((38, pw, 3), dtype=np.uint8)
    cv2.putText(
        hdr_l,
        f"BEFORE @ {sample_sec:.2f}s | {len(jobs)} Detected Regions (PaddleOCR-VL)",
        (10, 26),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.6,
        (0, 255, 128),
        2,
    )
    hdr_r = np.zeros((38, pw, 3), dtype=np.uint8)
    cv2.putText(
        hdr_r,
        f"AFTER @ {sample_sec:.2f}s | Direct Video Inpaint / Delogo",
        (10, 26),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.6,
        (0, 255, 255),
        2,
    )

    comparison = np.vstack([np.hstack([hdr_l, hdr_r]), np.hstack([left_p, right_p])])
    out_p = Path(preview_path or (str(Path(source_path).with_suffix("")) + "_shield_preview.jpg"))
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), comparison, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    return str(out_p)
