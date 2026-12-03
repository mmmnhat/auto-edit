#!/usr/bin/env python3
"""
AgentMoment Shield - Stage 1: High-Sensitivity Candidate Detection & Inspection Sheets.
Combines:
  1. Reliable 5-frame phase sampling + brand-masked analysis copies
  2. Fixed Temporal Edge Persistence (--sensitive, full TOP/BOT/SIDE bands, deduped frames)
  3. Multi-variant PaddleOCR-VL-1.5 ONNX INT4 (raw, high-pass, color-inverted, CLAHE-inverted, zoomed band/corner crops)
  4. Own-logo-masked LocateAnything-3B ONNX INT4 (full-frame + stacked bottom corners for cartoon/emoji/graphic stickers)
  5. Cross-phase source-clip high-pass stroke NCC propagation for ultra-faint recurring watermarks
Generates 6-row 1:1 coordinate-ruled TOP/BOT bands sheets (+ CLAHE-inverted enhanced sheets) and 3x4 640x360 MID/TAIL grids.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from am_shield_common import (
    CONTENT_SHIELD_SCRIPTS,
    build_enhanced_views,
    clamp_delogo_box,
    clahe_boost_bgr,
    compute_brand_spec,
    discover_cai_dat,
    discover_doan_json,
    draw_ruler_ticks,
    ensure_utf8_stdio,
    extract_phase_frames_ffmpeg,
    is_own_brand_box,
    load_segments,
    mask_brand_regions,
)

ensure_utf8_stdio()

if str(CONTENT_SHIELD_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CONTENT_SHIELD_SCRIPTS))


def _merge_boxes(boxes: list[dict[str, Any]], width: int, height: int) -> list[dict[str, Any]]:
    """Cluster overlapping detections inside a single phase into clean delogo boxes."""
    merged: list[dict[str, Any]] = []
    for item in boxes:
        bx, by, bw, bh = clamp_delogo_box(item["box"], width, height)
        item_sources = list(item.get("sources") or ([item["source"]] if item.get("source") else []))
        item_labels = [lbl for lbl in (item.get("labels") or ([item["label"]] if item.get("label") else [])) if lbl]
        matched = None
        for m in merged:
            mx, my, mw, mh = m["box"]
            ix1 = max(bx, mx)
            iy1 = max(by, my)
            ix2 = min(bx + bw, mx + mw)
            iy2 = min(by + bh, my + mh)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                if inter / max(1.0, float(min(bw * bh, mw * mh))) >= 0.30:
                    matched = m
                    break
        if matched is None:
            merged.append({
                "box": [bx, by, bw, bh],
                "sources": item_sources,
                "labels": item_labels,
            })
        else:
            mx, my, mw, mh = matched["box"]
            nx1 = min(bx, mx)
            ny1 = min(by, my)
            nx2 = max(bx + bw, mx + mw)
            ny2 = max(by + bh, my + mh)
            matched["box"] = clamp_delogo_box([nx1, ny1, nx2 - nx1, ny2 - ny1], width, height)
            for s in item_sources:
                if s not in matched["sources"]:
                    matched["sources"].append(s)
            for lbl in item_labels:
                if lbl not in matched["labels"]:
                    matched["labels"].append(lbl)
    return merged


def _is_valid_ocr_label(label: str, bw: int, bh: int) -> bool:
    """Filter isolated punctuation noise while keeping short badges like REC / NEW / HA."""
    cleaned = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af@]+", "", (label or "").strip())
    if len(cleaned) >= 2:
        return True
    return bw >= 36 and bh >= 18 and len(cleaned) == 1


def _run_paddle_passes(
    paddle_engine: Any,
    views: dict[str, Any],
    hp_maps: dict[str, Any],
    width: int,
    height: int,
    _map_crop_detections: Any,
    _expand_horizontal_wm_box: Any,
    _is_plausible_wm_box: Any,
) -> list[dict[str, Any]]:
    """Run PaddleOCR-VL across raw, inverted, CLAHE-inverted, and high-pass zoomed band crops."""
    passes = [
        ("paddleocr_vl", "f_mid", (0, 0, width, height), 48),
        ("paddleocr_vl_clahe_inv", "clahe_inv", (0, 0, width, height), 48),
        ("paddleocr_vl_tl_clahe", "clahe_med", (0, 0, int(width * 0.44), int(height * 0.34)), 48),
        ("paddleocr_vl_tr_hp_inv", "hp_inv", (int(width * 0.52), 0, width, int(height * 0.34)), 48),
        ("paddleocr_vl_bl_inv", "inv_mid", (0, int(height * 0.64), int(width * 0.48), height), 48),
        ("paddleocr_vl_bc_clahe_inv", "clahe_inv_mid", (int(width * 0.32), int(height * 0.72), int(width * 0.78), height), 48),
        ("paddleocr_vl_bc_hp_inv", "hp_inv", (int(width * 0.36), int(height * 0.74), int(width * 0.88), height), 48),
        ("paddleocr_vl_br_inv", "inv_mid", (int(width * 0.56), int(height * 0.70), width, height), 48),
        ("paddleocr_vl_br_hp_abs_mid", "hp_abs_inv_mid", (int(width * 0.64), int(height * 0.76), int(width * 0.92), height), 48),
    ]
    cands: list[dict[str, Any]] = []
    pad = 14

    for src_tag, view_key, (cx1, cy1, cx2, cy2), max_tok in passes:
        crop = views[view_key][cy1:cy2, cx1:cx2]
        if crop.size == 0:
            continue
        res = paddle_engine.infer_bgr(crop, prompt="Spotting:", max_new_tokens=max_tok)
        mapped = _map_crop_detections(res.get("detections", []), cx1, cy1, width, height)
        for d in mapped:
            bx1, by1, bx2, by2 = d["pixel_box_xyxy"]
            lbl = d.get("label", "")
            if not _is_valid_ocr_label(lbl, bx2 - bx1, by2 - by1):
                continue
            exp_xyxy = _expand_horizontal_wm_box([bx1, by1, bx2, by2], hp_maps, width, height)
            if _is_plausible_wm_box(*exp_xyxy, width, height, label=lbl, source=src_tag):
                ex1, ey1, ex2, ey2 = exp_xyxy
            else:
                ex1, ey1, ex2, ey2 = bx1, by1, bx2, by2
            cands.append({
                "box": [ex1 - pad, ey1 - pad, (ex2 - ex1) + 2 * pad, (ey2 - ey1) + 2 * pad],
                "source": src_tag,
                "label": lbl,
            })

    # Late fade-in bottom-left disclaimers (e.g., *NO ONE WAS INJURED IN THIS VIDEO* appearing near clip tail)
    f_mid = views["f_mid"]
    f_tail = views["f_tail"]
    bl_x1, bl_y1, bl_x2, bl_y2 = 0, int(height * 0.64), int(width * 0.48), height
    if f_tail is not f_mid:
        bl_diff = float(np.mean(cv2.absdiff(f_tail[bl_y1:bl_y2, bl_x1:bl_x2], f_mid[bl_y1:bl_y2, bl_x1:bl_x2])))
        if bl_diff > 10.0:
            res_tail = paddle_engine.infer_bgr(
                cv2.bitwise_not(f_tail[bl_y1:bl_y2, bl_x1:bl_x2]), prompt="Spotting:", max_new_tokens=48
            )
            for d in _map_crop_detections(res_tail.get("detections", []), bl_x1, bl_y1, width, height):
                bx1, by1, bx2, by2 = d["pixel_box_xyxy"]
                lbl = d.get("label", "")
                if _is_valid_ocr_label(lbl, bx2 - bx1, by2 - by1) and _is_plausible_wm_box(
                    bx1, by1, bx2, by2, width, height, label=lbl, source="paddleocr_vl_bl_tail_inv"
                ):
                    cands.append({
                        "box": [bx1 - pad, by1 - pad, (bx2 - bx1) + 2 * pad, (by2 - by1) + 2 * pad],
                        "source": "paddleocr_vl_bl_tail_inv",
                        "label": lbl,
                    })

    # Rotated vertical edge OCR passes on Left (CW) & Right (CCW below own-logo corner) when edge texture exists
    clahe_med = views["clahe_med"]
    side_w = max(96, int(width * 0.08))
    side_specs = [
        ("paddleocr_vl_edge_l", 0, int(height * 0.11), side_w, int(height * 0.87), cv2.ROTATE_90_CLOCKWISE),
        ("paddleocr_vl_edge_r", width - side_w, int(height * 0.19), width, int(height * 0.87), cv2.ROTATE_90_COUNTERCLOCKWISE),
    ]
    for src_tag, sx1, sy1, sx2, sy2, rot_code in side_specs:
        strip = clahe_med[sy1:sy2, sx1:sx2]
        if strip.size == 0:
            continue
        gray_s = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        if float(np.percentile(np.abs(cv2.Laplacian(gray_s, cv2.CV_32F)), 98)) < 8.0:
            continue
        ch, cw = strip.shape[:2]
        rot = cv2.rotate(strip, rot_code)
        res_rot = paddle_engine.infer_bgr(rot, prompt="Spotting:", max_new_tokens=48)
        for d in res_rot.get("detections", []):
            rx1, ry1, rx2, ry2 = d.get("pixel_box_xyxy") or (0, 0, 0, 0)
            lbl = d.get("label", "")
            if not _is_valid_ocr_label(lbl, rx2 - rx1, ry2 - ry1):
                continue
            if rot_code == cv2.ROTATE_90_CLOCKWISE:
                gx1, gx2 = sx1 + ry1, sx1 + ry2
                gy1, gy2 = sy1 + (ch - rx2), sy1 + (ch - rx1)
            else:
                gx1, gx2 = sx1 + (cw - ry2), sx1 + (cw - ry1)
                gy1, gy2 = sy1 + rx1, sy1 + rx2
            gx1, gy1, gx2, gy2 = max(0, gx1), max(0, gy1), min(width, gx2), min(height, gy2)
            if _is_plausible_wm_box(gx1, gy1, gx2, gy2, width, height, label=lbl, source=src_tag):
                cands.append({
                    "box": [gx1 - pad, gy1 - pad, (gx2 - gx1) + 2 * pad, (gy2 - gy1) + 2 * pad],
                    "source": src_tag,
                    "label": lbl,
                })
    return cands


def _run_locate_anything_passes(
    la_engine: Any,
    views: dict[str, Any],
    width: int,
    height: int,
    vlm_profile: str,
    _is_plausible_wm_box: Any,
) -> list[dict[str, Any]]:
    """
    Run LocateAnything-3B on brand-masked frames to catch animated/static graphic stickers & logos:
      - Pass A: full f_mid (+ f_tail if corner/edge bands differ substantially, catching late pop-ins)
      - Pass B (normal/thorough): un-stacked individual BL/BR crops (and TL/TR in thorough)
    """
    cands: list[dict[str, Any]] = []
    pad = 14
    cat_full = "cartoon animal, cartoon sticker, meme sticker, emoji, channel logo, watermark"
    cat_corner = "cartoon animal, funny cat, red map pin, animal meme, sticker, emoji"
    f_mid = views["f_mid"]
    f_tail = views["f_tail"]

    def _collect(img: np.ndarray, ox: int, oy: int, full_w: int, full_h: int, src_tag: str, cat: str = cat_full, max_tok: int = 28) -> int:
        ih, iw = img.shape[:2]
        r = la_engine.infer_bgr(img, task_type="Grounding", category=cat, max_new_tokens=max_tok)
        added = 0
        for ld in r.get("detections", []):
            if ld.get("type") != "box":
                continue
            bx1, by1, bx2, by2 = ld["pixel_box"]
            # Reject degenerate full-crop / full-frame boxes
            if (bx2 - bx1) > iw * 0.86 and (by2 - by1) > ih * 0.78:
                continue
            gx1, gy1, gx2, gy2 = ox + bx1, oy + by1, ox + bx2, oy + by2
            if not _is_plausible_wm_box(gx1, gy1, gx2, gy2, full_w, full_h, label=ld.get("label", ""), source=src_tag):
                continue
            cands.append({
                "box": [gx1 - pad, gy1 - pad, (gx2 - gx1) + 2 * pad, (gy2 - gy1) + 2 * pad],
                "source": src_tag,
                "label": ld.get("label", "sticker"),
            })
            added += 1
        return added

    y_top_e = int(height * 0.34)
    y_bot_s = int(height * 0.64)
    if f_tail is not f_mid:
        d_top = float(np.mean(cv2.absdiff(f_tail[:y_top_e], f_mid[:y_top_e])))
        d_bot = float(np.mean(cv2.absdiff(f_tail[y_bot_s:], f_mid[y_bot_s:])))
        corner_diff = max(d_top, d_bot)
    else:
        corner_diff = 0.0

    # Pass A: Full brand-masked mid frame (+ late f_tail when corners changed)
    _collect(f_mid, 0, 0, width, height, "locate_anything_3b", cat_full, 28)
    if corner_diff > 12.0:
        _collect(f_tail, 0, 0, width, height, "locate_anything_3b_tail", cat_full, 28)

    if vlm_profile == "fast":
        return cands

    # Pass B: Un-stacked individual BL / BR crops on f_mid (plus corner_cat fallback for photo-cat memes & pins)
    half_w = width // 2
    y_bot = int(height * 0.61)
    crops = [
        (0, y_bot, half_w, height, "locate_anything_3b_bl"),
        (half_w, y_bot, width, height, "locate_anything_3b_br"),
    ]
    if vlm_profile == "thorough":
        crops.extend([
            (0, 0, half_w, int(height * 0.42), "locate_anything_3b_tl"),
            (half_w, 0, width, int(height * 0.42), "locate_anything_3b_tr"),
        ])

    for qx1, qy1, qx2, qy2, tag in crops:
        patch = f_mid[qy1:qy2, qx1:qx2]
        if _collect(patch, qx1, qy1, width, height, tag, cat_full, 28) == 0 and tag.endswith(("_bl", "_br")):
            _collect(patch, qx1, qy1, width, height, f"{tag}_pin", cat_corner, 28)

    return cands


def _propagate_source_watermarks(
    segments: list[dict[str, Any]],
    med_paths: dict[int, Path],
    cand_map: dict[int, list[dict[str, Any]]],
    own_brand_boxes: list[list[int] | None],
    width: int,
    height: int,
) -> int:
    """
    Cross-phase high-pass stroke NCC propagation:
    If >= 2 phases from the same source video (src_name) detect a recurring watermark at the same location,
    build a multi-phase averaged high-pass stroke template and verify all other phases of that source video
    to recover ultra-faint or partial instances missed in individual scenes.
    """
    by_src: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for seg in segments:
        by_src[seg["src_name"]].append(seg)

    added_count = 0
    for src_name, src_segs in by_src.items():
        if len(src_segs) < 3:
            continue

        # Cluster OCR-confirmed candidate boxes within this source video (never seed from noisy edge/sticker boxes)
        clusters: list[dict[str, Any]] = []
        for seg in src_segs:
            pha = seg["pha"]
            for c in cand_map.get(pha, []):
                sources = c.get("sources") or []
                if not any("paddleocr" in str(s).lower() for s in sources):
                    continue
                bx, by, bw, bh = c["box"]
                if bw > width * 0.48 or bh > height * 0.55 or (bw * bh) > width * height * 0.085:
                    continue
                if any(is_own_brand_box([bx, by, bw, bh], ob) for ob in own_brand_boxes):
                    continue
                matched = None
                for cl in clusters:
                    mx, my, mw, mh = cl["box"]
                    ix1 = max(bx, mx)
                    iy1 = max(by, my)
                    ix2 = min(bx + bw, mx + mw)
                    iy2 = min(by + bh, my + mh)
                    if ix2 > ix1 and iy2 > iy1:
                        inter = (ix2 - ix1) * (iy2 - iy1)
                        min_area = max(1.0, float(min(bw * bh, mw * mh)))
                        union = (bw * bh) + (mw * mh) - inter
                        iou = inter / max(1.0, float(union))
                        if (
                            (iou >= 0.35 or inter / min_area >= 0.45)
                            and abs((by + bh * 0.5) - (my + mh * 0.5)) <= 16
                            and abs(bh - mh) <= 22
                        ):
                            matched = cl
                            break
                if matched is None:
                    clusters.append({
                        "box": [bx, by, bw, bh],
                        "boxes": [[bx, by, bw, bh]],
                        "phas": {pha},
                        "labels": list(c.get("labels") or []),
                    })
                else:
                    matched["boxes"].append([bx, by, bw, bh])
                    matched["phas"].add(pha)
                    mx, my, mw, mh = matched["box"]
                    nx1 = min(bx, mx)
                    ny1 = min(by, my)
                    nx2 = max(bx + bw, mx + mw)
                    ny2 = max(by + bh, my + mh)
                    matched["box"] = clamp_delogo_box([nx1, ny1, nx2 - nx1, ny2 - ny1], width, height)

        for cl in clusters:
            if len(cl["phas"]) < 2:
                continue
            # Use median coordinates from seed phases so a single wide box doesn't dilute the template
            med_b = [int(round(float(np.median([b[i] for b in cl["boxes"]])))) for i in range(4)]
            rx, ry, rw, rh = clamp_delogo_box(med_b, width, height)
            if rw < 24 or rh < 14:
                continue
            # High-contrast top HUD badges (e.g. REC/timestamp) are already caught by TL OCR and shouldn't false-propagate
            if (ry + rh * 0.5) < height * 0.18:
                continue

            margin = 40
            sx1 = max(0, rx - margin)
            sy1 = max(0, ry - margin)
            sx2 = min(width, rx + rw + margin)
            sy2 = min(height, ry + rh + margin)
            ox, oy = rx - sx1, ry - sy1

            seed_phas = sorted(cl["phas"])[:10]
            tpl_list = []
            for sp in seed_phas:
                mp = med_paths.get(sp)
                if mp is None or not mp.exists():
                    continue
                med_im = cv2.imread(str(mp))
                if med_im is None:
                    continue
                roi_c = cv2.cvtColor(med_im[sy1:sy2, sx1:sx2], cv2.COLOR_BGR2GRAY).astype(np.float32)
                hp = roi_c - cv2.GaussianBlur(roi_c, (41, 41), 0)
                patch = hp[oy : oy + rh, ox : ox + rw]
                if patch.shape[:2] == (rh, rw):
                    tpl_list.append(patch / (float(np.std(patch)) + 1e-5))
            if len(tpl_list) < 2:
                continue

            tpl = np.mean(np.stack(tpl_list, axis=0), axis=0).astype(np.float32)
            w_mask = (np.abs(tpl) > 0.45).astype(np.float32)
            if int(np.sum(w_mask)) < 40:
                continue

            pad = 10
            px1 = max(0, ox - pad)
            py1 = max(0, oy - pad)
            px2 = min(sx2 - sx1, ox + rw + pad)
            py2 = min(sy2 - sy1, oy + rh + pad)
            if (px2 - px1) < rw or (py2 - py1) < rh:
                continue

            use_halves = rw >= 240
            if use_halves:
                hw = rw // 2
                tpl_l, mask_l = tpl[:, :hw], w_mask[:, :hw]
                tpl_r, mask_r = tpl[:, hw:], w_mask[:, hw:]
                valid_halves = int(np.sum(mask_l)) >= 25 and int(np.sum(mask_r)) >= 25
            else:
                valid_halves = False

            prop_box = clamp_delogo_box([med_b[0] - 7, med_b[1] - 7, med_b[2] + 14, med_b[3] + 14], width, height)
            prop_area = max(1.0, float(prop_box[2] * prop_box[3]))
            for seg in src_segs:
                pha = seg["pha"]
                existing = cand_map.get(pha, [])
                # Skip only if existing box already covers >= 70% of the recurring prop_box
                already_full = False
                for b in existing:
                    bx, by, bw, bh = b["box"]
                    ix1 = max(bx, prop_box[0])
                    iy1 = max(by, prop_box[1])
                    ix2 = min(bx + bw, prop_box[0] + prop_box[2])
                    iy2 = min(by + bh, prop_box[1] + prop_box[3])
                    if ix2 > ix1 and iy2 > iy1:
                        if ((ix2 - ix1) * (iy2 - iy1)) / prop_area >= 0.70:
                            already_full = True
                            break
                if already_full:
                    continue

                mp = med_paths.get(pha)
                if mp is None or not mp.exists():
                    continue
                med_im = cv2.imread(str(mp))
                if med_im is None:
                    continue
                roi_c = cv2.cvtColor(med_im[sy1:sy2, sx1:sx2], cv2.COLOR_BGR2GRAY).astype(np.float32)
                hp = roi_c - cv2.GaussianBlur(roi_c, (41, 41), 0)
                search = hp[py1:py2, px1:px2]
                if search.shape[0] < rh or search.shape[1] < rw:
                    continue

                res_full = cv2.matchTemplate(search, tpl, cv2.TM_CCOEFF_NORMED, mask=w_mask)
                min_v, max_v, _, _ = cv2.minMaxLoc(res_full)
                full_abs = max(max(0.0, float(max_v)), max(0.0, float(-min_v)))

                hit = full_abs >= 0.22
                if (not hit) and valid_halves and full_abs >= 0.12:
                    s_l = search[:, : hw + 2 * pad] if search.shape[1] >= hw + 2 * pad else search[:, :hw]
                    s_r = search[:, hw:]
                    if s_l.shape[1] >= hw and s_r.shape[1] >= tpl_r.shape[1]:
                        min_l, max_l, _, _ = cv2.minMaxLoc(cv2.matchTemplate(s_l, tpl_l, cv2.TM_CCOEFF_NORMED, mask=mask_l))
                        min_r, max_r, _, _ = cv2.minMaxLoc(cv2.matchTemplate(s_r, tpl_r, cv2.TM_CCOEFF_NORMED, mask=mask_r))
                        same_sign_half = max(max(float(max_l), float(max_r)), max(float(-min_l), float(-min_r)))
                        if same_sign_half >= 0.25:
                            hit = True

                if hit:
                    cand_map.setdefault(pha, []).append({
                        "box": list(prop_box),
                        "sources": ["cross_phase_ncc"],
                        "labels": cl["labels"][:2] or ["recurring_watermark"],
                    })
                    cand_map[pha] = _merge_boxes(cand_map[pha], width, height)
                    added_count += 1

    return added_count


def _build_sheets(
    segments: list[dict[str, Any]],
    frame_paths_map: dict[int, list[Path]],
    med_paths: dict[int, Path],
    cand_map: dict[int, list[dict[str, Any]]],
    own_logo_box: list[int] | None,
    sheets_dir: Path,
    width: int,
    height: int,
    save_enh_sheets: bool = True,
) -> list[str]:
    sheets_dir.mkdir(parents=True, exist_ok=True)
    for old_f in sheets_dir.glob("*.jpg"):
        old_f.unlink(missing_ok=True)
    saved_sheets: list[str] = []

    mid_cells = []
    tail_cells = []
    band_strips = []
    enh_strips = []

    top_h = min(230, height // 4)
    bot_y0 = max(top_h, height - 270)

    def _draw_band_pair(src_img: np.ndarray, cands: list[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
        tb = src_img[0:top_h, 0:width].copy()
        bb = src_img[bot_y0:height, 0:width].copy()
        if own_logo_box:
            ox, oy, ow, oh = own_logo_box
            if oy < top_h:
                cv2.rectangle(tb, (ox, oy), (ox + ow, min(top_h - 1, oy + oh)), (255, 0, 255), 2)
        for c in cands:
            x, y, w, h = c["box"]
            if y < top_h:
                cv2.rectangle(tb, (x, y), (x + w, min(top_h - 1, y + h)), (0, 255, 255), 2)
                cv2.putText(tb, f"[{x},{y},{w},{h}]", (x + 2, min(top_h - 6, y + h + 14)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
            if y + h > bot_y0:
                by1 = max(0, y - bot_y0)
                by2 = min(height - bot_y0 - 1, y + h - bot_y0)
                cv2.rectangle(bb, (x, by1), (x + w, by2), (0, 255, 255), 2)
                cv2.putText(bb, f"[{x},{y},{w},{h}]", (x + 2, max(14, by1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
        draw_ruler_ticks(tb, width, is_top=True, y_offset=0)
        draw_ruler_ticks(bb, width, is_top=False, y_offset=bot_y0)
        return tb, bb

    for seg in segments:
        idx = seg["idx"]
        pha = seg["pha"]
        fpaths = frame_paths_map.get(idx) or []
        if not fpaths:
            continue
        f_mid = cv2.imread(str(fpaths[len(fpaths) // 2]))
        f_tail = cv2.imread(str(fpaths[-1]))
        if f_mid is None:
            continue
        if f_tail is None:
            f_tail = f_mid
        cands = cand_map.get(pha, [])

        # Annotate MID & TAIL frames at sharper 640x360 (3x4 = 12/sheet)
        for frame_ref, out_list, title in (
            (f_mid, mid_cells, f"P{pha:03d} {seg['start_sec']:.1f}-{seg['end_sec']:.1f}s [{seg['src_name'][:16]}] C={len(cands)}"),
            (f_tail, tail_cells, f"TAIL P{pha:03d} [{seg['src_name'][:20]}] C={len(cands)}"),
        ):
            vis = frame_ref.copy()
            if own_logo_box:
                ox, oy, ow, oh = own_logo_box
                cv2.rectangle(vis, (ox, oy), (ox + ow, oy + oh), (255, 0, 255), 2)
            for c in cands:
                x, y, w, h = c["box"]
                cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 255), 3)
            cell = cv2.resize(vis, (640, 360))
            cv2.rectangle(cell, (0, 0), (640, 24), (0, 0, 0), -1)
            color = (0, 255, 0) if out_list is mid_cells else (0, 220, 255)
            cv2.putText(cell, title, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 1)
            out_list.append(cell)

        top_b, bot_b = _draw_band_pair(f_mid, cands)
        b_hdr = np.zeros((24, width, 3), dtype=np.uint8)
        cv2.putText(
            b_hdr,
            f"P{pha:03d} ({seg['start_sec']:.2f}-{seg['end_sec']:.2f}s) | {seg['src_name']} | boxes={[c['box'] for c in cands]}",
            (10, 17),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (0, 255, 180),
            1,
        )
        sep = np.full((2, width, 3), 90, dtype=np.uint8)
        band_strips.append(np.vstack([b_hdr, top_b, sep, bot_b]))

        if save_enh_sheets and pha in med_paths and med_paths[pha].exists():
            med_im = cv2.imread(str(med_paths[pha]))
            if med_im is not None:
                enh_im = cv2.bitwise_not(clahe_boost_bgr(med_im, clip_limit=5.0))
                etop, ebot = _draw_band_pair(enh_im, cands)
                enh_strips.append(np.vstack([b_hdr, etop, sep, ebot]))

    # Write 3x4 MID & TAIL sheets (12 phases/sheet at 1920x1440)
    for kind, cells in (("mid", mid_cells), ("tail", tail_cells)):
        for s_idx in range(0, len(cells), 12):
            batch = list(cells[s_idx : s_idx + 12])
            while len(batch) < 12:
                batch.append(np.zeros((360, 640, 3), dtype=np.uint8))
            rows = [np.hstack(batch[r * 3 : (r + 1) * 3]) for r in range(4)]
            p = sheets_dir / f"{kind}_sheet_{(s_idx // 12) + 1:02d}.jpg"
            cv2.imwrite(str(p), np.vstack(rows), [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            saved_sheets.append(str(p))

    # Write 6-per-sheet full-width BANDS sheets (sharper for read_file) + optional enhanced CLAHE-inverted sheets
    for prefix, strips in (("bands_sheet", band_strips), ("enh_bands_sheet", enh_strips)):
        for s_idx in range(0, len(strips), 6):
            sheet = np.vstack(list(strips[s_idx : s_idx + 6]))
            p = sheets_dir / f"{prefix}_{(s_idx // 6) + 1:02d}.jpg"
            cv2.imwrite(str(p), sheet, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            saved_sheets.append(str(p))

    return saved_sheets


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentMoment Shield Stage 1: High-Sensitivity Scan & Sheet Generator")
    parser.add_argument("--video", "-v", required=True, help="Target rendered AgentMoment .mp4 (or standalone .mp4)")
    parser.add_argument("--doan-json", help="Optional path to <video>_doan.json")
    parser.add_argument("--cai-dat", help="Optional path to AgentMoment cai_dat.json")
    parser.add_argument("--out-dir", "-o", help="Output scan directory")
    parser.add_argument("--with-vlm", action="store_true", default=True, help="Run PaddleOCR-VL-1.5 + LocateAnything-3B")
    parser.add_argument("--no-vlm", action="store_true", help="Run Temporal Edge Persistence only (fast)")
    parser.add_argument("--vlm-profile", default="balanced", choices=["fast", "balanced", "thorough"], help="LocateAnything coverage profile (default: balanced)")
    parser.add_argument("--no-enh-sheets", action="store_true", help="Skip generating CLAHE-inverted enh_bands_sheet_*.jpg")
    parser.add_argument("--brand-deferred", action="store_true", help="Do not ignore own channel logo/watermark boxes during scan")
    parser.add_argument("--num-frames", type=int, default=5, help="Frames extracted per phase (default: 5)")
    parser.add_argument("--workers", type=int, default=12, help="Parallel FFmpeg frame extraction workers")
    args = parser.parse_args()

    t0 = time.perf_counter()
    vid_path = Path(args.video).resolve()
    if not vid_path.exists():
        raise FileNotFoundError(f"Video not found: {vid_path}")

    out_dir = Path(args.out_dir).resolve() if args.out_dir else vid_path.parent / f"_am_shield_{vid_path.stem}"
    out_dir.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(vid_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {vid_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    duration = total_frames / fps
    cap.release()

    doan_path = discover_doan_json(vid_path, args.doan_json)
    cai_dat_path = discover_cai_dat(args.cai_dat)
    brand_spec = compute_brand_spec(cai_dat_path, width, height)
    own_logo_box = None if args.brand_deferred else (brand_spec["logo"]["box"] if brand_spec.get("logo") else None)
    own_wm_box = None if args.brand_deferred else (brand_spec["wm"]["box"] if brand_spec.get("wm") else None)
    own_brand_boxes = [own_logo_box, own_wm_box]

    print(f"[AM-Shield Scan] Video: {vid_path.name} ({width}x{height} @ {fps:.2f}fps, {duration:.1f}s)")
    print(f"[AM-Shield Scan] doan_json={doan_path} | own_logo_box={own_logo_box} | vlm_profile={args.vlm_profile}")

    segments = load_segments(vid_path, doan_path, duration)
    print(f"[AM-Shield Scan] Loaded {len(segments)} phase(s). Extracting {args.num_frames} frames/phase...")

    frame_paths_map = extract_phase_frames_ffmpeg(
        vid_path,
        segments,
        cache_dir=out_dir / "frame_cache",
        max_workers=args.workers,
        num_frames=args.num_frames,
        return_paths=True,
    )
    print(f"[AM-Shield Scan] Extracted frames in {time.perf_counter() - t0:.1f}s.")

    from paddleocr_vl_engine import (
        PaddleOCRVLOnnxEngine,
        _expand_horizontal_wm_box,
        _is_plausible_wm_box,
        _map_crop_detections,
        compute_temporal_hp_maps,
        compute_temporal_static_edge_boxes,
    )

    use_vlm = args.with_vlm and not args.no_vlm
    paddle_engine = None
    la_engine = None
    if use_vlm:
        paddle_engine = PaddleOCRVLOnnxEngine()
        try:
            from locate_anything_engine import LocateAnythingOnnxEngine
            la_engine = LocateAnythingOnnxEngine()
        except Exception as exc:
            print(f"[AM-Shield Scan] Warning: LocateAnything-3B unavailable ({exc})", file=sys.stderr)

    cand_map: dict[int, list[dict[str, Any]]] = {}
    med_paths: dict[int, Path] = {}

    for i, seg in enumerate(segments):
        idx = seg["idx"]
        pha = seg["pha"]
        fpaths = frame_paths_map.get(idx) or []
        raw_frs = [im for p in fpaths if (im := cv2.imread(str(p))) is not None]
        if not raw_frs:
            cand_map[pha] = []
            continue

        clean_frs = [mask_brand_regions(f, own_brand_boxes) for f in raw_frs]
        views = build_enhanced_views(clean_frs)
        med_p = (out_dir / "frame_cache" / f"seg_{idx:04d}" / "med_clean.jpg")
        cv2.imwrite(str(med_p), views["med_bgr"], [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        med_paths[pha] = med_p

        raw_cands: list[dict[str, Any]] = []
        hp_maps = compute_temporal_hp_maps(views["unique_frames"], sensitive=True)
        edge_boxes = compute_temporal_static_edge_boxes(
            views["unique_frames"], width, height, sensitive=True, hp_maps=hp_maps
        )
        act_box = seg.get("active_box") if seg.get("is_pillarbox") else None
        std_map = hp_maps.get("std_map")
        map_w = int(hp_maps.get("map_w") or width)
        map_h = int(hp_maps.get("map_h") or height)
        for eb in edge_boxes:
            bx, by, bw, bh = eb["pixel_box"]
            if (bw * bh) < 2200:
                continue
            cx = bx + bw * 0.5
            cy = by + bh * 0.5
            if not ((cx < 0.22 * width or cx > 0.78 * width) and (cy < 0.22 * height or cy > 0.78 * height)):
                continue
            if act_box and len(act_box) == 4:
                ax, _, aw, _ = act_box
                # Skip edge-only micro-boxes sitting strictly inside already-blurred pillarbox sidebars
                if (bx + bw <= ax + 8 or bx >= ax + aw - 8) and (bw * bh) < 9000:
                    continue
            if std_map is not None:
                mx1 = max(0, int(round(bx * map_w / max(1, width))))
                my1 = max(0, int(round(by * map_h / max(1, height))))
                mx2 = min(map_w, int(round((bx + bw) * map_w / max(1, width))))
                my2 = min(map_h, int(round((by + bh) * map_h / max(1, height))))
                ix1 = mx1 + max(0, (mx2 - mx1) // 6)
                iy1 = my1 + max(0, (my2 - my1) // 6)
                ix2 = max(ix1 + 1, mx2 - max(0, (mx2 - mx1) // 6))
                iy2 = max(iy1 + 1, my2 - max(0, (my2 - my1) // 6))
                roi_std = std_map[iy1:iy2, ix1:ix2]
                if roi_std.size == 0 or float(np.median(roi_std)) >= 6.0:
                    continue
            raw_cands.append({"box": eb["pixel_box"], "source": "temporal_edge", "label": "static_edge"})

        if paddle_engine is not None:
            raw_cands.extend(
                _run_paddle_passes(
                    paddle_engine,
                    views,
                    hp_maps,
                    width,
                    height,
                    _map_crop_detections,
                    _expand_horizontal_wm_box,
                    _is_plausible_wm_box,
                )
            )

        if la_engine is not None:
            raw_cands.extend(
                _run_locate_anything_passes(
                    la_engine,
                    views,
                    width,
                    height,
                    args.vlm_profile,
                    _is_plausible_wm_box,
                )
            )

        filtered = []
        for item in raw_cands:
            cbox = clamp_delogo_box(item["box"], width, height)
            if any(is_own_brand_box(cbox, ob) for ob in own_brand_boxes):
                continue
            item["box"] = cbox
            filtered.append(item)

        cand_map[pha] = _merge_boxes(filtered, width, height)
        if (i + 1) % 25 == 0 or i + 1 == len(segments):
            print(f"  -> Scanned {i + 1}/{len(segments)} phases ({time.perf_counter() - t0:.1f}s)", flush=True)

    propagated = _propagate_source_watermarks(segments, med_paths, cand_map, own_brand_boxes, width, height)
    if propagated:
        print(f"[AM-Shield Scan] Cross-phase NCC propagated {propagated} faint recurring watermark box(es).")

    clip_boxes: dict[str, Any] = {}
    for seg in segments:
        pha = seg["pha"]
        merged = cand_map.get(pha, [])
        clip_boxes[str(pha)] = {
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "src_name": seg["src_name"],
            "boxes": [m["box"] for m in merged],
        }

    sheets = _build_sheets(
        segments,
        frame_paths_map,
        med_paths,
        cand_map,
        own_logo_box,
        out_dir / "sheets",
        width,
        height,
        save_enh_sheets=not args.no_enh_sheets,
    )

    manifest = {
        "video": str(vid_path),
        "doan_json": str(doan_path) if doan_path else None,
        "cai_dat": str(cai_dat_path) if cai_dat_path else None,
        "dimensions": {"width": width, "height": height, "fps": fps, "duration_sec": round(duration, 3)},
        "own_logo_box": own_logo_box,
        "brand_spec": brand_spec,
        "total_segments": len(segments),
        "cross_phase_propagated": propagated,
        "sheets": sheets,
        "detections_by_pha": {str(k): v for k, v in cand_map.items()},
    }
    (out_dir / "scan_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "clip_boxes.json").write_text(json.dumps(clip_boxes, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[AM-Shield Scan] DONE in {time.perf_counter() - t0:.1f}s")
    print(f"  - Manifest : {out_dir / 'scan_manifest.json'}")
    print(f"  - Boxes    : {out_dir / 'clip_boxes.json'}")
    print(f"  - Sheets   : {len(sheets)} file(s) in {out_dir / 'sheets'}")


if __name__ == "__main__":
    main()
