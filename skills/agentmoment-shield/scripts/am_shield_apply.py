#!/usr/bin/env python3
"""
AgentMoment Shield - Stage 3: Single-Pass NVENC Pure FFmpeg Delogo, Pillarbox Blur, & Disclaimers.
Reads AI-verified verified_boxes.json / clip_boxes.json:
  - Per-phase "bg_crop": [ax, ay, aw, ah] replaces non-blurred graphic/original sidebars with smooth blurred pillarbox
  - Per-phase "boxes": [[x, y, w, h], ...] runs grouped between(t,s,e) pure FFmpeg delogo filters
  - Optional --reapply-brand (or automatic W-logo restore on "bg_crop" phases) overlays sharp channel branding
  - Per-phase "disclaimer": "<text>" renders Roboto Medium 35pt (pos 30, 1050) crisp bottom-left disclaimers via ASS
Renders in a single NVENC pass (-c:a copy) and generates fresh BEFORE|AFTER verification sheets.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from am_shield_common import (
    clamp_delogo_box,
    compute_brand_spec,
    discover_cai_dat,
    ensure_utf8_stdio,
    extract_phase_frames_ffmpeg,
)

ensure_utf8_stdio()

MAX_TERMS_PER_FILTER = 14
DEFAULT_FONT_DIR = r"C:\Users\AMZ-HUY\AppData\Local\Microsoft\Windows\Fonts"


def _merge_intervals(intervals: list[tuple[float, float]], gap_tol: float = 0.05) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((float(s), float(e)) for s, e in intervals if e > s)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe + gap_tol:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _ffmpeg_esc_path(p: Path | str) -> str:
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    cs = int(round(sec * 100.0))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    cs %= 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _build_disclaimers_ass(
    boxes_by_pha: dict[str, dict[str, Any]],
    ass_path: Path,
    duration: float,
    width: int,
    height: int,
    font_name: str,
    font_size: int,
    pos_x: int,
    pos_y: int,
) -> Path | None:
    events: list[tuple[float, float, str]] = []
    for pha_key, entry in sorted(boxes_by_pha.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999999):
        txt = str(entry.get("disclaimer") or "").strip()
        if not txt:
            continue
        s_sec = max(0.0, float(entry.get("start_sec", 0.0)))
        e_sec = min(duration, float(entry.get("end_sec", duration)))
        if e_sec <= s_sec + 0.05:
            continue
        events.append((s_sec, e_sec, txt))

    if not events:
        return None

    # Merge touching consecutive intervals that share the exact same text
    merged_events: list[tuple[float, float, str]] = [events[0]]
    for s, e, t in events[1:]:
        ps, pe, pt = merged_events[-1]
        if t == pt and s <= pe + 0.05:
            merged_events[-1] = (ps, max(pe, e), pt)
        else:
            merged_events.append((s, e, t))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Disclaimer,{font_name},{font_size},&H0DFFFFFF,&H000000FF,&H38000000,&H60000000,0,0,0,0,100,100,0,0,1,1.8,1.5,1,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header.rstrip("\n")]
    for s, e, txt in merged_events:
        safe_txt = txt.replace("{", "(").replace("}", ")")
        lines.append(
            f"Dialogue: 0,{_fmt_ass_time(s)},{_fmt_ass_time(e)},Disclaimer,,0,0,0,,{{\\an1\\pos({pos_x},{pos_y})}}{safe_txt}"
        )
    ass_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return ass_path


def _build_chains(
    boxes_by_pha: dict[str, dict[str, Any]],
    width: int,
    height: int,
    duration: float,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Extract per-phase pillarbox blur crops, grouped delogo filters, and inspect segments."""
    bg_crops: list[dict[str, Any]] = []
    by_box: dict[tuple[int, int, int, int], list[tuple[float, float]]] = defaultdict(list)
    modified_segments: list[dict[str, Any]] = []

    for pha_key, entry in sorted(boxes_by_pha.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999999):
        raw_boxes = entry.get("boxes") or []
        bg_crop = entry.get("bg_crop")
        disc = str(entry.get("disclaimer") or "").strip()
        s_sec = max(0.0, float(entry.get("start_sec", 0.0)))
        e_sec = min(duration, float(entry.get("end_sec", duration)))
        if e_sec <= s_sec:
            continue

        if bg_crop and len(bg_crop) == 4:
            ax, ay, aw, ah = [int(round(v)) for v in bg_crop]
            ax = max(0, min(width - 16, ax))
            ay = max(0, min(height - 16, ay))
            aw = max(16, min(width - ax, aw))
            ah = max(16, min(height - ay, ah))
            bg_crops.append({
                "pha": int(pha_key) if pha_key.isdigit() else pha_key,
                "start_sec": s_sec,
                "end_sec": e_sec,
                "crop": [ax, ay, aw, ah],
            })

        clamped_list = []
        for b in raw_boxes:
            cb = tuple(clamp_delogo_box(b, width, height))
            by_box[cb].append((s_sec, e_sec))
            clamped_list.append(list(cb))

        if clamped_list or (bg_crop and len(bg_crop) == 4):
            modified_segments.append({
                "idx": int(pha_key) if pha_key.isdigit() else len(modified_segments),
                "pha": int(pha_key) if pha_key.isdigit() else pha_key,
                "start_sec": s_sec,
                "end_sec": e_sec,
                "src_name": entry.get("src_name", ""),
                "boxes": clamped_list,
                "bg_crop": bg_crop if (bg_crop and len(bg_crop) == 4) else None,
                "disclaimer": disc,
            })

    filters: list[str] = []
    for (x, y, w, h), raw_ivs in by_box.items():
        merged_ivs = _merge_intervals(raw_ivs)
        for ci in range(0, len(merged_ivs), MAX_TERMS_PER_FILTER):
            chunk = merged_ivs[ci : ci + MAX_TERMS_PER_FILTER]
            if len(chunk) == 1 and chunk[0][0] <= 0.05 and chunk[0][1] >= duration - 0.05:
                filters.append(f"delogo=x={x}:y={y}:w={w}:h={h}:show=0")
            else:
                expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in chunk)
                filters.append(f"delogo=x={x}:y={y}:w={w}:h={h}:show=0:enable='{expr}'")

    return bg_crops, filters, modified_segments


def _build_filter_complex(
    bg_crops: list[dict[str, Any]],
    delogo_filters: list[str],
    brand_spec: dict[str, Any],
    reapply_brand: bool,
    content_end_sec: float,
    width: int,
    height: int,
    ass_path: Path | None,
    fonts_dir: str,
) -> tuple[list[str], str, str]:
    """Builds extra input args, filter_complex text, and final mapped video pad label."""
    extra_inputs: list[str] = []
    lines: list[str] = []
    cur_pad = "[0:v]"

    # 1. Replace competitor non-blurred sidebars with crisp blurred pillarbox (nền mờ) in lockstep PTS
    if bg_crops:
        split_n = 1 + 2 * len(bg_crops)
        bg_pads = [f"[bgsrc_{i}]" for i in range(len(bg_crops))]
        fg_pads = [f"[fgsrc_{i}]" for i in range(len(bg_crops))]
        lines.append(f"{cur_pad}split={split_n}[bg_base]{''.join(bg_pads)}{''.join(fg_pads)}")
        rep_pads: list[tuple[str, float, float]] = []
        for i, item in enumerate(bg_crops):
            ax, ay, aw, ah = item["crop"]
            s_sec = float(item["start_sec"])
            e_sec = float(item["end_sec"])
            en = f"between(t,{s_sec:.3f},{e_sec:.3f})"
            lines.append(
                f"[bgsrc_{i}]crop={aw}:{ah}:{ax}:{ay},scale=320:180:flags=bilinear,boxblur=8:2:enable='{en}',scale={width}:{height}:flags=bicubic,eq=brightness=-0.06:enable='{en}'[bgf_{i}]"
            )
            lines.append(f"[fgsrc_{i}]crop={aw}:{ah}:{ax}:{ay}[fgc_{i}]")
            lines.append(f"[bgf_{i}][fgc_{i}]overlay=(W-w)/2:(H-h)/2:enable='{en}'[rep_{i}]")
            rep_pads.append((f"[rep_{i}]", s_sec, e_sec))

        cur_bg = "[bg_base]"
        for i, (rpad, s_sec, e_sec) in enumerate(rep_pads):
            out_bg = f"[v_bg_{i}]"
            lines.append(
                f"{cur_bg}{rpad}overlay=0:0:enable='between(t,{s_sec:.3f},{e_sec:.3f})'{out_bg}"
            )
            cur_bg = out_bg
        cur_pad = cur_bg

    # 2. Pure FFmpeg delogo filters (interpolated cleanly inside active / smooth blurred regions)
    if delogo_filters:
        chain = ",".join(delogo_filters)
        lines.append(f"{cur_pad}{chain}[v_clean]")
        cur_pad = "[v_clean]"

    # 3. Re-stamp channel logo (always on full reapply_brand, or selectively over bg_crop intervals)
    need_logo = bool(brand_spec.get("logo") and (reapply_brand or bg_crops))
    next_in = 1
    if need_logo:
        logo = brand_spec["logo"]
        if Path(logo["path"]).exists():
            extra_inputs.extend(["-loop", "1", "-i", logo["path"]])
            op = max(0.01, min(1.0, float(logo.get("opacity", 1.0))))
            l_chain = f"[{next_in}:v]scale={logo['w']}:{logo['h']},format=rgba"
            if op < 0.995:
                l_chain += f",colorchannelmixer=aa={op:.3f}"
            l_chain += "[brand_logo]"
            lines.append(l_chain)
            if reapply_brand:
                en_expr = f"lt(t,{content_end_sec:.3f})"
            else:
                ivs = _merge_intervals([(b["start_sec"], b["end_sec"]) for b in bg_crops], gap_tol=0.02)
                en_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in ivs)
            lines.append(
                f"{cur_pad}[brand_logo]overlay=x={logo['x']}:y={logo['y']}:shortest=1:enable='{en_expr}'[v_logo]"
            )
            cur_pad = "[v_logo]"
            next_in += 1

    if reapply_brand:
        wm = brand_spec.get("wm")
        if wm and Path(wm["path"]).exists():
            extra_inputs.extend(["-loop", "1", "-i", wm["path"]])
            op = max(0.01, min(1.0, float(wm.get("opacity", 0.05))))
            rot_deg = float(wm.get("rot_deg", 0.0))
            w_chain = f"[{next_in}:v]scale={wm['w']}:{wm['h']},format=rgba"
            if abs(rot_deg) > 0.05:
                rad = rot_deg * math.pi / 180.0
                w_chain += f",rotate={rad:.5f}:c=none:ow=rotw({rad:.5f}):oh=roth({rad:.5f})"
            w_chain += f",colorchannelmixer=aa={op:.3f}[brand_wm]"
            lines.append(w_chain)
            lines.append(
                f"{cur_pad}[brand_wm]overlay=x={wm['x']}:y={wm['y']}:shortest=1:enable='lt(t,{content_end_sec:.3f})'[v_wm]"
            )
            cur_pad = "[v_wm]"
            next_in += 1

    # 4. Crisp bottom-left disclaimers rendered from ASS
    if ass_path and ass_path.exists():
        ass_esc = _ffmpeg_esc_path(ass_path)
        fdir_esc = _ffmpeg_esc_path(fonts_dir)
        lines.append(f"{cur_pad}ass='{ass_esc}':fontsdir='{fdir_esc}'[v_disc]")
        cur_pad = "[v_disc]"

    return extra_inputs, ";\n".join(lines), cur_pad


def _generate_after_sheets(
    after_video: Path,
    modified_segments: list[dict[str, Any]],
    all_segments: dict[str, dict[str, Any]],
    before_cache_dir: Path,
    out_sheets_dir: Path,
    workers: int = 12,
) -> list[str]:
    out_sheets_dir.mkdir(parents=True, exist_ok=True)
    after_cache = out_sheets_dir / "_after_frame_cache"
    shutil.rmtree(after_cache, ignore_errors=True)
    for old_f in out_sheets_dir.glob("*.jpg"):
        old_f.unlink(missing_ok=True)

    inspect_segs = list(modified_segments)
    if not inspect_segs:
        # Fallback if only disclaimers were applied: sample 24 evenly spaced phases
        items = sorted(all_segments.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999999)
        step = max(1, len(items) // 24)
        for k, v in items[::step]:
            inspect_segs.append({
                "idx": int(k) if k.isdigit() else len(inspect_segs),
                "pha": int(k) if k.isdigit() else k,
                "start_sec": float(v.get("start_sec", 0.0)),
                "end_sec": float(v.get("end_sec", 0.0)),
                "src_name": v.get("src_name", ""),
                "boxes": [],
                "bg_crop": v.get("bg_crop"),
                "disclaimer": str(v.get("disclaimer") or ""),
            })
    if not inspect_segs:
        return []

    after_frames = extract_phase_frames_ffmpeg(
        after_video,
        inspect_segs,
        cache_dir=after_cache,
        max_workers=workers,
    )

    compare_rows = []
    after_mid_cells = []
    after_tail_cells = []

    for seg in inspect_segs:
        idx = seg["idx"]
        pha = seg["pha"]
        a_frs = after_frames.get(idx) or []
        if not a_frs:
            continue
        a_mid = a_frs[1] if len(a_frs) > 1 else a_frs[0]
        a_tail = a_frs[2] if len(a_frs) > 2 else a_frs[-1]

        seg_cache = before_cache_dir / f"seg_{idx:04d}"
        if (seg_cache / "f_05.jpg").exists():
            b_mid_p = seg_cache / "f_03.jpg"
        else:
            b_mid_p = seg_cache / "f_02.jpg"
        if not b_mid_p.exists():
            b_mid_p = seg_cache / "f_01.jpg"
        b_mid = cv2.imread(str(b_mid_p)) if b_mid_p.exists() else a_mid.copy()
        if b_mid is not None:
            for bx, by, bw, bh in seg["boxes"]:
                cv2.rectangle(b_mid, (bx, by), (bx + bw, by + bh), (0, 255, 255), 3)
            if seg.get("bg_crop"):
                cx, cy, cw, ch = [int(v) for v in seg["bg_crop"]]
                cv2.rectangle(b_mid, (cx, cy), (cx + cw, cy + ch), (255, 0, 255), 3)
            b_sm = cv2.resize(b_mid, (640, 360))
        else:
            b_sm = np.zeros((360, 640, 3), dtype=np.uint8)
        a_sm = cv2.resize(a_mid, (640, 360))
        cv2.rectangle(b_sm, (0, 0), (640, 24), (0, 0, 0), -1)
        tag_b = f"BEFORE P{pha} ({len(seg['boxes'])}b" + ("+BG)" if seg.get("bg_crop") else ")")
        cv2.putText(b_sm, tag_b, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 255), 1)
        cv2.rectangle(a_sm, (0, 0), (640, 24), (0, 0, 0), -1)
        disc_tag = f" | {seg['disclaimer'][:18]}" if seg.get("disclaimer") else ""
        cv2.putText(a_sm, f"AFTER P{pha} ({seg['start_sec']:.1f}-{seg['end_sec']:.1f}s){disc_tag}", (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (0, 255, 0), 1)
        compare_rows.append(np.hstack([b_sm, a_sm]))

        cm = cv2.resize(a_mid, (480, 270))
        cv2.rectangle(cm, (0, 0), (480, 22), (0, 0, 0), -1)
        cv2.putText(cm, f"AFTER P{pha} {seg['start_sec']:.1f}s", (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (0, 255, 0), 1)
        after_mid_cells.append(cm)

        ct = cv2.resize(a_tail, (480, 270))
        cv2.rectangle(ct, (0, 0), (480, 22), (0, 0, 0), -1)
        cv2.putText(ct, f"AFTER TAIL P{pha}", (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (0, 220, 255), 1)
        after_tail_cells.append(ct)

    saved: list[str] = []
    for s_idx in range(0, len(compare_rows), 8):
        sheet = np.vstack(compare_rows[s_idx : s_idx + 8])
        p = out_sheets_dir / f"compare_sheet_{(s_idx // 8) + 1:02d}.jpg"
        cv2.imwrite(str(p), sheet, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        saved.append(str(p))

    for kind, cells in (("after_mid", after_mid_cells), ("after_tail", after_tail_cells)):
        for s_idx in range(0, len(cells), 20):
            batch = list(cells[s_idx : s_idx + 20])
            while len(batch) < 20:
                batch.append(np.zeros((270, 480, 3), dtype=np.uint8))
            rows = [np.hstack(batch[r * 4 : (r + 1) * 4]) for r in range(5)]
            p = out_sheets_dir / f"{kind}_{(s_idx // 20) + 1:02d}.jpg"
            cv2.imwrite(str(p), np.vstack(rows), [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            saved.append(str(p))

    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentMoment Shield Stage 3: Single-Pass Pure Delogo + Blur BG + Disclaimers")
    parser.add_argument("--video", "-v", required=True, help="Target rendered AgentMoment .mp4")
    parser.add_argument("--boxes", "-b", required=True, help="Path to AI-verified clip_boxes.json / verified_boxes.json")
    parser.add_argument("--cai-dat", help="Optional path to cai_dat.json for --reapply-brand / bg_crop logo restore")
    parser.add_argument("--brand-logo", help="Explicit channel logo PNG path override (e.g. W-logo.png)")
    parser.add_argument("--brand-box", help="Explicit logo placement x,y,w,h (default: 40,50,251,131)")
    parser.add_argument("--out", "-o", help="Optional explicit output .mp4 path")
    parser.add_argument("--replace", action="store_true", help="Backup original to _backup_pre_shield and atomically replace --video")
    parser.add_argument("--reapply-brand", action="store_true", help="Overlay channel W-logo & wtm after delogo across video")
    parser.add_argument("--fonts-dir", default=DEFAULT_FONT_DIR, help="Font directory for ASS disclaimer burn-in")
    parser.add_argument("--disclaimer-font", default="Roboto Medium", help="Font family for disclaimers (default: Roboto Medium)")
    parser.add_argument("--disclaimer-size", type=int, default=38, help="ASS fontsize (~35pt visual match at 1080p, default: 38)")
    parser.add_argument("--disclaimer-pos", default="30,1050", help="Bottom-left ASS anchor x,y (default: 30,1050)")
    parser.add_argument("--cq", type=int, default=18, help="NVENC/x264 quality factor (default: 18)")
    parser.add_argument("--workers", type=int, default=12, help="After-sheet extraction workers")
    args = parser.parse_args()

    t0 = time.perf_counter()
    vid_path = Path(args.video).resolve()
    boxes_path = Path(args.boxes).resolve()
    if not vid_path.exists():
        raise FileNotFoundError(f"Video not found: {vid_path}")
    if not boxes_path.exists():
        raise FileNotFoundError(f"Boxes JSON not found: {boxes_path}")

    scan_dir = boxes_path.parent
    bak_dir = vid_path.parent / "_backup_pre_shield"
    bak_path = bak_dir / vid_path.name

    # Read from original backup if present so iterative runs never double-encode
    input_vid = bak_path if (args.replace and bak_path.exists() and bak_path.stat().st_size > 10000) else vid_path
    if args.replace and input_vid == vid_path:
        bak_dir.mkdir(parents=True, exist_ok=True)
        print(f"[AM-Shield Apply] Backing up original -> {bak_path}")
        shutil.copy2(vid_path, bak_path)
        input_vid = bak_path

    cap = cv2.VideoCapture(str(input_vid))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {input_vid}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    duration = total_frames / fps
    cap.release()

    boxes_data = json.loads(boxes_path.read_text(encoding="utf-8"))
    bg_crops, delogo_filters, modified_segments = _build_chains(boxes_data, width, height, duration)

    pos_x, pos_y = [int(v.strip()) for v in args.disclaimer_pos.split(",")]
    ass_path = _build_disclaimers_ass(
        boxes_data,
        scan_dir / "disclaimers.ass",
        duration,
        width,
        height,
        args.disclaimer_font,
        args.disclaimer_size,
        pos_x,
        pos_y,
    )
    print(
        f"[AM-Shield Apply] {len(modified_segments)} modified phase(s) | "
        f"{len(bg_crops)} pillarbox blur(s) | {len(delogo_filters)} pure delogo(s) | "
        f"ASS={'YES' if ass_path else 'NO'}"
    )

    if not bg_crops and not delogo_filters and not args.reapply_brand and not ass_path:
        print("[AM-Shield Apply] No delogo, pillarbox, brand, or disclaimer actions active; nothing to render.")
        return

    all_ends = [float(v.get("end_sec", 0.0)) for v in boxes_data.values() if v.get("end_sec")]
    content_end_sec = max(all_ends) if all_ends else duration

    brand_spec = compute_brand_spec(discover_cai_dat(args.cai_dat), width, height) if (args.reapply_brand or bg_crops) else {}
    if args.brand_logo and Path(args.brand_logo).exists():
        if args.brand_box:
            bx, by, bw, bh = [int(v.strip()) for v in args.brand_box.split(",")]
            brand_spec["logo"] = {"path": args.brand_logo, "x": bx, "y": by, "w": bw, "h": bh, "opacity": 1.0}
        elif brand_spec.get("logo"):
            brand_spec["logo"]["path"] = args.brand_logo
        else:
            brand_spec["logo"] = {"path": args.brand_logo, "x": 40, "y": 50, "w": 251, "h": 131, "opacity": 1.0}

    extra_inputs, fc_text, out_pad = _build_filter_complex(
        bg_crops,
        delogo_filters,
        brand_spec,
        args.reapply_brand,
        content_end_sec,
        width,
        height,
        ass_path,
        args.fonts_dir,
    )

    fc_file = scan_dir / "delogo_filter_complex.txt"
    fc_file.write_text(fc_text, encoding="utf-8")

    out_target = Path(args.out).resolve() if args.out else (vid_path if args.replace else vid_path.with_name(f"{vid_path.stem}_shielded.mp4"))
    tmp_out = out_target.with_name(f".tmp_{out_target.stem}.mp4")

    vcodec_nvenc = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(args.cq), "-maxrate", "28M", "-bufsize", "56M"]
    vcodec_cpu = ["-c:v", "libx264", "-preset", "fast", "-crf", str(args.cq)]
    ts_args = ["-video_track_timescale", str(int(round(fps * 1000)))] if abs(fps - round(fps)) < 0.05 else []

    def _run_ffmpeg(vcodec_args: list[str]) -> subprocess.CompletedProcess[str]:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(input_vid),
            *extra_inputs,
            "-/filter_complex", str(fc_file),
            "-map", out_pad,
            "-map", "0:a?",
            *vcodec_args,
            "-pix_fmt", "yuv420p",
            *ts_args,
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        return subprocess.run(cmd, capture_output=True, text=True)

    print(f"[AM-Shield Apply] Rendering single-pass h264_nvenc (-c:a copy)...")
    res = _run_ffmpeg(vcodec_nvenc)
    if res.returncode != 0:
        print(f"[AM-Shield Apply] NVENC failed ({res.stderr.strip()[:240]}), falling back to libx264...")
        res = _run_ffmpeg(vcodec_cpu)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg render failed:\n{res.stderr}")

    # Verify rendered video integrity before swap
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(tmp_out)],
        capture_output=True, text=True, check=True,
    )
    out_dur = float(json.loads(probe.stdout)["format"]["duration"])
    if out_dur < duration * 0.95:
        raise RuntimeError(f"Output duration mismatch: expected ~{duration:.2f}s, got {out_dur:.2f}s")

    shutil.move(str(tmp_out), str(out_target))
    print(f"[AM-Shield Apply] Render complete ({out_dur:.2f}s) in {time.perf_counter() - t0:.1f}s -> {out_target}")

    after_dir = scan_dir / "after_sheets"
    after_sheets = _generate_after_sheets(
        out_target,
        modified_segments,
        boxes_data,
        before_cache_dir=scan_dir / "frame_cache",
        out_sheets_dir=after_dir,
        workers=args.workers,
    )
    print(f"[AM-Shield Apply] Generated {len(after_sheets)} verification sheet(s) in {after_dir}")


if __name__ == "__main__":
    main()
