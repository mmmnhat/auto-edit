#!/usr/bin/env python3
"""ITV Intro Hook Engine — Empirically calibrated from Intro Train (90 intros) + kb132..kb136 manual edits.

Selects diverse, high-burst, clean 16:9 intro hooks (Top-40 -> Role-Aware 11 Hooks),
slices 13 teaser slots cleanly around 24fps+audio impact peaks, validates IH1..IH7
invariants, and renders a verification filmstrip sheet (`{kb}_intro_hook_verify.jpg`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import channel_3step_presets as c3
import editorial_3step_engine as e3

FPS_ITV = 24000.0 / 1001.0
DEFAULT_WARN_START_FRAME = 355
DEFAULT_WARN_END_FRAME = 375
DEFAULT_A2_SEGMENTS = [
    {"seg_idx": 0, "tl_start_frame": 0, "tl_end_frame": 35, "src_in_sec": 0.0, "src_out_sec": 1.46},
    {"seg_idx": 1, "tl_start_frame": 79, "tl_end_frame": 153, "src_in_sec": 1.69, "src_out_sec": 4.78},
    {"seg_idx": 2, "tl_start_frame": 182, "tl_end_frame": 275, "src_in_sec": 4.72, "src_out_sec": 8.60},
    {"seg_idx": 3, "tl_start_frame": 304, "tl_end_frame": 333, "src_in_sec": 8.80, "src_out_sec": 10.00},
]


def _file_sig(vp: str) -> str:
    try:
        st = os.stat(vp)
        raw = f"{os.path.basename(vp)}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        raw = vp
    return hashlib.md5(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _load_shared_scored_lookup(kb_id: str, extra_events_json: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Load optional cached AI scoring metadata (desc, mo_ta, diem_ai, yt_id, co) keyed by clip_name/scene_id."""
    lookup: Dict[str, Dict[str, Any]] = {}
    cache_root = Path(r"E:\ITV\Project tool\_shared_cache")

    def _absorb(items: Sequence[Dict[str, Any]], include_clip_name: bool = True) -> None:
        for it in items:
            if not isinstance(it, dict):
                continue
            keys = [str(it.get("scene_id") or "")]
            if include_clip_name:
                keys.extend([str(it.get("clip_name") or ""), os.path.basename(str(it.get("source_path") or ""))])
            for k in keys:
                if k:
                    prev = lookup.get(k, {})
                    merged = dict(prev)
                    for fld in ("desc", "mo_ta", "caption", "diem_ai", "vui", "yt_id", "vcode", "scene_id", "co", "hook_fit", "hook_role"):
                        if it.get(fld) is not None and it.get(fld) != "":
                            merged[fld] = it[fld]
                    lookup[k] = merged

    if extra_events_json and os.path.exists(extra_events_json):
        raw = json.loads(Path(extra_events_json).read_text(encoding="utf-8"))
        _absorb(raw.get("events", raw) if isinstance(raw, dict) else raw)

    # Check if an episode-specific tab_*/*{kb_id}_ordered*.json exists (avoid stale top40 clip_name collisions)
    tab_ordered = sorted(cache_root.glob(f"tab_*/*{kb_id}_ordered*.json")) if cache_root.exists() else []
    if tab_ordered:
        for pat in ("tab_*/*dedup_candidates.json", "tab_*/*scored_events.json"):
            for p in sorted(cache_root.glob(pat)):
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    _absorb(raw.get("events", raw) if isinstance(raw, dict) else raw, include_clip_name=False)
                except Exception:
                    pass
        for p in tab_ordered:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                rows = raw.get("slots") or raw.get("clips") or raw.get("events") or (raw if isinstance(raw, list) else [])
                # Pull AI desc/mo_ta by scene_id before storing clip_name entry
                for r in rows:
                    sid = str(r.get("scene_id") or "")
                    if sid and sid in lookup:
                        for fld in ("desc", "mo_ta", "caption", "diem_ai", "vui", "co", "hook_fit", "hook_role"):
                            if r.get(fld) in (None, "") and lookup[sid].get(fld) not in (None, ""):
                                r[fld] = lookup[sid][fld]
                _absorb(rows, include_clip_name=True)
            except Exception:
                pass
        return lookup

    t40_path = cache_root / "top40_candidates_by_kb.json"
    if t40_path.exists():
        try:
            t40 = json.loads(t40_path.read_text(encoding="utf-8"))
            if kb_id in t40 and isinstance(t40[kb_id], list):
                _absorb(t40[kb_id])
        except Exception:
            pass

    for cname in ("strict_clean_pool_v3.json", "unified_16x9_clean_pool.json"):
        cp = cache_root / cname
        if cp.exists():
            try:
                _absorb(json.loads(cp.read_text(encoding="utf-8")))
            except Exception:
                pass
    return lookup


def load_episode_candidates(
    proj_dir: str | Path,
    events_json: Optional[str] = None,
    min_u_slot: int = 3,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Load episode body clips from `{kb}_manifest.json` + source dir as clean 3-step hook candidates."""
    pdir = Path(proj_dir)
    kb_id = pdir.name
    man_path = pdir / f"{kb_id}_manifest.json"
    if not man_path.exists():
        cands = list(pdir.glob("*_manifest.json"))
        if not cands:
            raise FileNotFoundError(f"Manifest JSON not found inside {pdir}")
        man_path = cands[0]

    raw_man = json.loads(man_path.read_text(encoding="utf-8"))
    raw_clips = raw_man if isinstance(raw_man, list) else (raw_man.get("clips") or raw_man.get("items") or [])
    lookup = _load_shared_scored_lookup(kb_id, extra_events_json=events_json)

    candidates: List[Dict[str, Any]] = []
    for idx, c in enumerate(raw_clips):
        cname = str(c.get("clip_name") or os.path.basename(str(c.get("source_path") or "")))
        if not cname:
            continue
        u_slot = int(c.get("u_slot") or (idx + 1))
        vp = str(c.get("source_path") or (pdir / "source" / cname))
        if not os.path.exists(vp):
            alt_vp = pdir / "source" / cname
            if alt_vp.exists():
                vp = str(alt_vp)
            else:
                continue

        w = int(c.get("width") or 1920)
        h = int(c.get("height") or 1080)
        ar_str = str(c.get("aspect_ratio") or "")
        is_pillar = bool(c.get("is_pillar", False)) or bool(c.get("is_viralhog", False))
        if not is_pillar and w > 0 and h > 0 and (w / float(h)) < 1.55:
            is_pillar = True
        if ar_str and ar_str not in ("16:9", "full"):
            if "9:16" in ar_str or "1:1" in ar_str or "4:5" in ar_str:
                is_pillar = True

        # Rule 4: Intro Hook & Body require 16:9 clean clips (avoid pillarbox / blurred borders)
        if is_pillar or int(c.get("crop_left") or 0) > 0 or int(c.get("crop_right") or 0) > 0:
            continue

        dur = float(c.get("duration_sec") or c.get("raw_duration_sec") or 0.0)
        if dur < 2.8:
            continue

        # Avoid reusing the very first 2 body clips right after Warning card unless necessary
        if u_slot < min_u_slot:
            continue

        meta = lookup.get(cname, {})
        scene_id = str(c.get("scene_id") or meta.get("scene_id") or f"{kb_id}_u{u_slot:02d}")
        if not meta and scene_id in lookup:
            meta = lookup[scene_id]

        bvo = c.get("body_vo") if isinstance(c.get("body_vo"), dict) else {}
        desc_txt = str(meta.get("desc") or meta.get("mo_ta") or bvo.get("desc") or bvo.get("text") or "").strip()
        mo_ta = str(meta.get("mo_ta") or desc_txt).strip()
        cap = str(meta.get("caption") or "").strip()
        diem_ai = float(meta.get("diem_ai") or (float(meta.get("vui")) * 10.0 if meta.get("vui") else 72.0))
        diem_tieng = float(c.get("diem_tieng") or 0.0)
        peak_db = float(c.get("peak_db") or -96.0)
        if diem_tieng > 0.0 and (diem_tieng <= 20.0 or peak_db <= -20.0):
            continue
        yt_id = str(meta.get("yt_id") or meta.get("vcode") or f"clip_{u_slot:03d}")

        ev: Dict[str, Any] = {
            "id": u_slot,
            "u_slot": u_slot,
            "scene_id": scene_id,
            "clip_name": cname,
            "path": vp,
            "source_path": vp,
            "yt_id": yt_id,
            "nguon": yt_id,
            "start": 0.0,
            "end": round(dur, 3),
            "dai": round(dur, 3),
            "loai_khung": "full",
            "has_blur_borders": False,
            "diem_ai": diem_ai,
            "vui": round(diem_ai / 10.0, 2),
            "diem_tieng": diem_tieng,
            "peak_db": peak_db,
            "mo_ta": mo_ta,
            "desc": desc_txt,
            "caption": cap,
            "co": list(meta.get("co") or []),
            "lap_var": float(c.get("lap_var") or 100.0),
        }
        if meta.get("hook_fit") is not None:
            ev["hook_fit"] = float(meta["hook_fit"])
        if meta.get("hook_role") is not None:
            ev["hook_role"] = str(meta["hook_role"])
        ev["subject_cluster"] = e3.detect_subject_cluster(ev)
        candidates.append(ev)

    return kb_id, candidates


def enrich_candidates_dense_signals(
    candidates: Sequence[Dict[str, Any]],
    cache_path: Optional[str | Path] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Run dense 24fps+audio hook analysis (with disk caching) across all candidate clips."""
    cache_file = Path(cache_path) if cache_path else None
    disk_cache: Dict[str, Dict[str, Any]] = {}
    if cache_file and cache_file.exists():
        try:
            disk_cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            disk_cache = {}

    enriched: List[Dict[str, Any]] = []
    signals_by_clip: Dict[str, Dict[str, Any]] = {}
    dirty = False

    for ev in candidates:
        item = dict(ev)
        vp = str(item.get("path") or item.get("source_path") or "")
        cname = str(item.get("clip_name") or os.path.basename(vp))
        sig_key = f"{cname}:{_file_sig(vp)}"
        sig = disk_cache.get(sig_key)
        if sig is None:
            sig = e3.analyze_dense_hook_signals(vp)
            disk_cache[sig_key] = sig
            dirty = True

        signals_by_clip[cname] = sig
        item["hook_burst_mad"] = float(sig.get("hook_burst_mad") or 0.0)
        item["mad_mean_core"] = float(sig.get("mad_mean_core") or 0.0)
        item["mad_max_core"] = float(sig.get("mad_max_core") or 0.0)
        item["dong_p95"] = round(float(sig.get("mad_p90_core") or 0.0) * 2.2, 2)
        item["dinh_giay"] = float(sig.get("roll_05s_peak_sec") or (item["dai"] * 0.55))
        item["mean_luma"] = float(sig.get("mean_luma") or 128.0)
        item["dark_ratio"] = float(sig.get("dark_ratio") or 0.0)
        item["lap_var"] = max(float(item.get("lap_var") or 0.0), float(sig.get("lap_var_med") or 80.0))
        if item.get("lap_var", 0.0) > float(sig.get("lap_var_med") or 80.0):
            # Trust measured center sharpness from real frames
            item["lap_var"] = float(sig.get("lap_var_med") or 80.0)
        item["bottom_text_clutter"] = float(sig.get("bottom_text_clutter") or 0.0)
        item["camera_approach_score"] = float(sig.get("camera_approach_score") or 0.0)
        item["visual_sig"] = sig.get("visual_sig")
        if sig.get("diem_tieng", 0.0) > 0.0 and item.get("diem_tieng", 0.0) <= 0.0:
            item["diem_tieng"] = float(sig["diem_tieng"])
            item["peak_db"] = float(sig.get("audio_peak_db") or -20.0)

        # Compute objective empirical intro hook score blend (calibrated to Intro Train)
        burst_sc = min(100.0, item["hook_burst_mad"] * 4.0)
        ai_sc = float(item.get("diem_ai") or 72.0)
        # Keep AI rating blended with real dense sub-second visual energy so static slow clips cannot dominate
        item["diem_cuoi"] = round(0.58 * ai_sc + 0.34 * burst_sc + 0.08 * min(100.0, float(item.get("diem_tieng") or 50.0)), 2)
        enriched.append(item)

    if dirty and cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(disk_cache), encoding="utf-8")

    return enriched, signals_by_clip


def build_slot_grid_from_vo(
    a2_segments: Optional[Sequence[Dict[str, Any]]] = None,
    warn_start_frame: Optional[int] = None,
    warn_end_frame: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """Derive 13-slot timeline boundaries synchronized to Track A2 VO segments & Warning Card."""
    segs = list(a2_segments or DEFAULT_A2_SEGMENTS)
    if len(segs) < 4:
        segs = list(DEFAULT_A2_SEGMENTS)

    s0_e = int(segs[0]["tl_end_frame"])
    s1_s, s1_e = int(segs[1]["tl_start_frame"]), int(segs[1]["tl_end_frame"])
    s2_s, s2_e = int(segs[2]["tl_start_frame"]), int(segs[2]["tl_end_frame"])
    s3_s, s3_e = int(segs[3]["tl_start_frame"]), int(segs[3]["tl_end_frame"])

    ws = int(warn_start_frame) if warn_start_frame is not None else max(s3_e + 22, DEFAULT_WARN_START_FRAME)
    we = int(warn_end_frame) if warn_end_frame is not None else (ws + 20)

    def _split_frames(f0: int, f1: int, count: int) -> List[Tuple[int, int]]:
        span = max(count * 8, f1 - f0)
        step = span // count
        rem = span % count
        out = []
        cur = f0
        for k in range(count):
            nxt = cur + step + (1 if k < rem else 0)
            out.append((cur, nxt))
            cur = nxt
        out[-1] = (out[-1][0], f1)
        return out

    vo1_spans = _split_frames(s1_s, s1_e, 3)
    vo2_spans = _split_frames(s2_s, s2_e, 4)

    grid: List[Dict[str, Any]] = [
        {"idx": 0, "hook_num": 1, "sf": 0, "ef": s0_e, "win_role": "cold_open_a", "gain_db": 0.0, "role": "Hook #1 Part A (Setup/Build)"},
        {"idx": 1, "hook_num": 1, "sf": s0_e, "ef": s1_s, "win_role": "cold_open_b", "gain_db": 0.0, "role": "Hook #1 Part B (Crash Gap 1 Climax)"},
        {"idx": 2, "hook_num": 2, "sf": vo1_spans[0][0], "ef": vo1_spans[0][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #2 (VO Seg 1 Bed)"},
        {"idx": 3, "hook_num": 3, "sf": vo1_spans[1][0], "ef": vo1_spans[1][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #3 (VO Seg 1 Bed)"},
        {"idx": 4, "hook_num": 4, "sf": vo1_spans[2][0], "ef": vo1_spans[2][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #4 (VO Seg 1 Bed)"},
        {"idx": 5, "hook_num": 5, "sf": s1_e, "ef": s2_s, "win_role": "micro_hit", "gain_db": 0.0, "role": "Hook #5 (Crash Gap 2 Climax)"},
        {"idx": 6, "hook_num": 6, "sf": vo2_spans[0][0], "ef": vo2_spans[0][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #6 (VO Seg 2 Bed)"},
        {"idx": 7, "hook_num": 7, "sf": vo2_spans[1][0], "ef": vo2_spans[1][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #7 (VO Seg 2 Bed)"},
        {"idx": 8, "hook_num": 8, "sf": vo2_spans[2][0], "ef": vo2_spans[2][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #8 (VO Seg 2 Bed)"},
        {"idx": 9, "hook_num": 9, "sf": vo2_spans[3][0], "ef": vo2_spans[3][1], "win_role": "montage", "gain_db": -15.0, "role": "Hook #9 (VO Seg 2 Bed)"},
        {"idx": 10, "hook_num": 10, "sf": s2_e, "ef": s3_s, "win_role": "micro_hit", "gain_db": 0.0, "role": "Hook #10 (Crash Gap 3 Climax)"},
        {"idx": 11, "hook_num": 11, "sf": s3_s, "ef": s3_e, "win_role": "finale_a", "gain_db": -15.0, "role": "Hook #11 Part A (VO Seg 3 Bed)"},
        {"idx": 12, "hook_num": 11, "sf": s3_e, "ef": ws, "win_role": "finale_b", "gain_db": 0.0, "role": "Hook #11 Part B (Pre-Warning Climax)"},
    ]
    return grid, ws, we


def _pick_split_hook_candidate(
    pool: Sequence[Dict[str, Any]],
    signals_by_clip: Dict[str, Dict[str, Any]],
    role: str,
    part_a_dur: float,
    part_b_dur: float,
    already_used_names: set,
) -> Optional[Dict[str, Any]]:
    """Test real split window quality (Part B climax > Part A setup) across clean candidates."""
    min_dur = part_a_dur + part_b_dur + 0.35
    best_cand = None
    best_val = -1e9
    for cand in pool:
        cname = str(cand.get("clip_name") or "")
        if not cname or cname in already_used_names:
            continue
        if float(cand.get("dai") or 0.0) < min_dur:
            continue
        if float(cand.get("dark_ratio") or 0.0) >= 0.65:
            continue
        sig = signals_by_clip.get(cname)
        if not sig:
            continue
        win = e3.find_best_hook_window(sig, role=role, part_a_dur=part_a_dur, part_b_dur=part_b_dur)
        mad_a = float(win.get("part_a_mad") or 0.0)
        mad_b = float(win.get("part_b_mad") or 0.0)
        seg_max = float(win.get("seg_mad_max") or 0.0)
        surge = mad_b / max(0.8, mad_a)
        pb_rel = (float(win.get("peak_sec") or 0.0) - float(win.get("split_sec") or 0.0)) / max(0.15, float(win.get("part_b_dur") or part_b_dur))
        pb_bonus = 9.0 if (0.12 <= pb_rel <= 0.85) else (-16.0 if pb_rel < 0.06 else -4.0)
        cam_app = float(cand.get("camera_approach_score") or 0.0)
        role_bonus = 6.0 if (
            (role == "finale" and str(cand.get("hook_role") or "") == "camera_hit")
            or (role == "cold_open" and str(cand.get("hook_role") or "") == "cold_open")
        ) else 0.0
        clutter_pen = -8.0 if float(cand.get("bottom_text_clutter") or 0.0) >= 0.45 else 0.0
        val = (
            mad_b * 1.1
            + min(seg_max, 50.0) * 0.25
            + min(surge, 2.5) * 4.5
            + pb_bonus
            + (cam_app * 14.0 if role == "finale" else 0.0)
            + float(cand.get("diem_cuoi") or 70.0) * 0.15
            + role_bonus
            + clutter_pen
        )
        if mad_b < 3.8 or seg_max < 9.0:
            val -= 25.0
        if val > best_val:
            best_val = val
            best_cand = cand
    return best_cand


def select_and_slice_intro_hooks(
    candidates: Sequence[Dict[str, Any]],
    signals_by_clip: Dict[str, Dict[str, Any]],
    slot_grid: Sequence[Dict[str, Any]],
    preselected_clip_names: Optional[Sequence[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Select Top-40 -> Diverse 11 Role-Matched Hooks and slice 13 continuous slots around 24fps peaks."""
    if len(candidates) < 11:
        raise ValueError(f"Need at least 11 clean candidates for ITV 11-hook rule, got {len(candidates)}")

    pre_ids = None
    if preselected_clip_names:
        by_name = {str(c.get("clip_name")): c["id"] for c in candidates}
        pre_ids = [by_name[n] for n in preselected_clip_names if n in by_name]

    shortlist, hooks_11 = c3.shortlist_and_select_hooks(candidates, "itv_moments", preselected_hook_ids=pre_ids)

    # Empirical refinement: ensure Cold Open (#1) and Camera-Hit Finale (#11) pass split Part-B climax test
    if not preselected_clip_names and len(hooks_11) == 11:
        p0_a = (slot_grid[0]["ef"] - slot_grid[0]["sf"]) / FPS_ITV
        p0_b = (slot_grid[1]["ef"] - slot_grid[1]["sf"]) / FPS_ITV
        p1_a = (slot_grid[11]["ef"] - slot_grid[11]["sf"]) / FPS_ITV
        p1_b = (slot_grid[12]["ef"] - slot_grid[12]["sf"]) / FPS_ITV

        used_mid = {str(h.get("clip_name")) for h in hooks_11[1:10]}
        fin = _pick_split_hook_candidate(shortlist, signals_by_clip, "finale", p1_a, p1_b, used_mid)
        if fin and str(fin.get("clip_name")) != str(hooks_11[10].get("clip_name")):
            old_fin = hooks_11[10]
            if str(fin.get("clip_name")) in {str(h.get("clip_name")) for h in hooks_11}:
                idx_swap = next(i for i, h in enumerate(hooks_11) if str(h.get("clip_name")) == str(fin.get("clip_name")))
                hooks_11[idx_swap], hooks_11[10] = old_fin, fin
            else:
                hooks_11[10] = fin

        used_rest = {str(h.get("clip_name")) for h in hooks_11[1:]}
        cold = _pick_split_hook_candidate(shortlist, signals_by_clip, "cold_open", p0_a, p0_b, used_rest)
        if cold and str(cold.get("clip_name")) != str(hooks_11[0].get("clip_name")):
            old_cold = hooks_11[0]
            if str(cold.get("clip_name")) in {str(h.get("clip_name")) for h in hooks_11}:
                idx_swap = next(i for i, h in enumerate(hooks_11) if str(h.get("clip_name")) == str(cold.get("clip_name")))
                hooks_11[idx_swap], hooks_11[0] = old_cold, cold
            else:
                hooks_11[0] = cold

    by_hook_num = {i + 1: hooks_11[i] for i in range(len(hooks_11))}
    for miss_i in range(len(hooks_11) + 1, 12):
        by_hook_num[miss_i] = hooks_11[(miss_i - 1) % len(hooks_11)]
    co_a_dur = (slot_grid[0]["ef"] - slot_grid[0]["sf"]) / FPS_ITV
    co_b_dur = (slot_grid[1]["ef"] - slot_grid[1]["sf"]) / FPS_ITV
    fin_a_dur = (slot_grid[11]["ef"] - slot_grid[11]["sf"]) / FPS_ITV
    fin_b_dur = (slot_grid[12]["ef"] - slot_grid[12]["sf"]) / FPS_ITV

    cold_win = e3.find_best_hook_window(signals_by_clip[str(by_hook_num[1]["clip_name"])], role="cold_open", part_a_dur=co_a_dur, part_b_dur=co_b_dur)
    fin_win = e3.find_best_hook_window(signals_by_clip[str(by_hook_num[11]["clip_name"])], role="finale", part_a_dur=fin_a_dur, part_b_dur=fin_b_dur)

    teaser_slots: List[Dict[str, Any]] = []
    for sg in slot_grid:
        sidx = int(sg["idx"])
        hnum = int(sg["hook_num"])
        sf = int(sg["sf"])
        ef = int(sg["ef"])
        dur_s = round((ef - sf) / FPS_ITV, 4)
        ev = by_hook_num[hnum]
        cname = str(ev["clip_name"])
        sig = signals_by_clip[cname]

        if sidx == 0:
            in_s = float(cold_win["in_sec"])
            out_s = round(in_s + dur_s, 3)
            w_meta = cold_win
        elif sidx == 1:
            in_s = round(float(cold_win["in_sec"]) + ((slot_grid[0]["ef"] - slot_grid[0]["sf"]) / FPS_ITV), 3)
            out_s = round(in_s + dur_s, 3)
            w_meta = cold_win
        elif sidx == 11:
            in_s = float(fin_win["in_sec"])
            out_s = round(in_s + dur_s, 3)
            w_meta = fin_win
        elif sidx == 12:
            in_s = round(float(fin_win["in_sec"]) + ((slot_grid[11]["ef"] - slot_grid[11]["sf"]) / FPS_ITV), 3)
            out_s = round(in_s + dur_s, 3)
            w_meta = fin_win
        else:
            win_mode = "micro_hit" if sg["win_role"] == "micro_hit" else "montage"
            w_meta = e3.find_best_hook_window(sig, role=win_mode, target_dur=dur_s)
            in_s = float(w_meta["in_sec"])
            out_s = round(in_s + dur_s, 3)

        # Ensure source out never overruns clip duration
        clip_dur = float(sig.get("dur") or ev.get("dai") or (out_s + 0.1))
        if out_s > clip_dur - 0.02:
            shift = out_s - (clip_dur - 0.02)
            in_s = max(0.0, round(in_s - shift, 3))
            out_s = round(in_s + dur_s, 3)

        # Compute exact local segment metrics on the chosen [in_s..out_s] slice
        mads = np.asarray(sig.get("core_mads") or [], dtype=np.float64)
        f0 = max(0, min(max(0, mads.size - 1), int(round(in_s * FPS_ITV))))
        f1 = max(f0 + 1, min(mads.size, int(round(out_s * FPS_ITV))))
        slice_mads = mads[max(1, f0) : f1] if mads.size > 1 else np.zeros(1)
        seg_mean = round(float(np.mean(slice_mads)) if slice_mads.size else 0.0, 2)
        seg_max = round(float(np.max(slice_mads)) if slice_mads.size else 0.0, 2)
        pk_local = int(np.argmax(slice_mads)) if slice_mads.size else 0
        pk_rel = round(pk_local / max(1, slice_mads.size - 1), 2)
        roll_pk_t = float(sig.get("roll_05s_peak_sec") or 0.0)
        hits_roll_pk = bool((in_s - 0.35) <= roll_pk_t <= (out_s + 0.35))

        teaser_slots.append(
            {
                "teaser_slot_idx": sidx,
                "hook_num": hnum,
                "unified_slot": int(ev["u_slot"]),
                "clip_name": cname,
                "folder_rel": "source",
                "scene_id": str(ev.get("scene_id") or ""),
                "in_sec": round(in_s, 3),
                "out_sec": round(out_s, 3),
                "duration_sec": dur_s,
                "timeline_start_frame": sf,
                "timeline_end_frame": ef,
                "audio_gain_db": float(sg["gain_db"]),
                "role": str(sg["role"]),
                "subject_cluster": str(ev.get("subject_cluster") or "general"),
                "slice_stats": {
                    "seg_mad_mean": seg_mean,
                    "seg_mad_max": seg_max,
                    "pk_rel": pk_rel,
                    "roll_pk_t": roll_pk_t,
                    "hits_roll_pk": hits_roll_pk,
                    "dark_ratio": float(sig.get("dark_ratio") or 0.0),
                    "camera_approach": float(sig.get("camera_approach_score") or 0.0),
                },
            }
        )

    return shortlist, hooks_11, teaser_slots


def audit_intro_plan_invariants(
    slots: Sequence[Dict[str, Any]],
    hooks_11: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Verify the 7 empirically learned Intro Train invariants (IH1..IH7)."""
    checks: Dict[str, bool] = {}
    errors: List[str] = []

    # IH1: 13 continuous slots across 11 unique hooks, monotonic Part A -> Part B
    n_slots = len(slots)
    uniq_clips = []
    for s in slots:
        cn = s["clip_name"]
        if cn not in uniq_clips:
            uniq_clips.append(cn)
    cont_tl = all(slots[i]["timeline_start_frame"] == slots[i - 1]["timeline_end_frame"] for i in range(1, n_slots))
    split_ok = (
        n_slots == 13
        and slots[0]["clip_name"] == slots[1]["clip_name"]
        and abs(float(slots[0]["out_sec"]) - float(slots[1]["in_sec"])) < 0.02
        and slots[11]["clip_name"] == slots[12]["clip_name"]
        and abs(float(slots[11]["out_sec"]) - float(slots[12]["in_sec"])) < 0.02
    )
    ih1 = (n_slots == 13 and len(uniq_clips) == 11 and cont_tl and split_ok)
    checks["IH1_structure_monotonic_11hooks_13slots"] = ih1
    if not ih1:
        errors.append(f"IH1 failed: slots={n_slots}, uniq={len(uniq_clips)}, cont={cont_tl}, split_ok={split_ok}")

    # IH2: Climax peak alignment (Part B & micro hits & overall roll_pk hit rate)
    hit_count = sum(1 for s in slots if (s.get("slice_stats") or {}).get("hits_roll_pk"))
    part_b_ok = (slots[1]["slice_stats"]["seg_mad_max"] >= 8.0 and slots[12]["slice_stats"]["seg_mad_max"] >= 8.0)
    ih2 = (hit_count >= 9 and part_b_ok)
    checks["IH2_peak_alignment"] = ih2
    if not ih2:
        errors.append(f"IH2 peak hit={hit_count}/13, coldB_max={slots[1]['slice_stats']['seg_mad_max']}, finB_max={slots[12]['slice_stats']['seg_mad_max']}")

    # IH3: Non-static motion energy floor (matching Intro Train p50=9.59; setup Part A slots 0,11 allow calm >=0.4 build)
    seg_means = [float((s.get("slice_stats") or {}).get("seg_mad_mean") or 0.0) for s in slots]
    static_slots = [
        s["teaser_slot_idx"]
        for s in slots
        if (
            (s["teaser_slot_idx"] not in (0, 11) and float((s.get("slice_stats") or {}).get("seg_mad_mean") or 0.0) < 3.0)
            or (s["teaser_slot_idx"] in (0, 11) and float((s.get("slice_stats") or {}).get("seg_mad_mean") or 0.0) < 0.4)
        )
    ]
    med_mad = float(np.median(seg_means)) if seg_means else 0.0
    ih3 = (len(static_slots) <= 1 and med_mad >= 6.0)
    checks["IH3_motion_energy_floor"] = ih3
    if not ih3:
        errors.append(f"IH3 static_slots={static_slots}, median_mad={med_mad:.2f}")

    # IH4: Subject cluster diversity (max non-general cluster <= 3)
    cl_counts: Dict[str, int] = {}
    for h in hooks_11:
        cl = str(h.get("subject_cluster") or "general")
        cl_counts[cl] = cl_counts.get(cl, 0) + 1
    non_gen_max = max((v for k, v in cl_counts.items() if k != "general"), default=0)
    ih4 = non_gen_max <= 3
    checks["IH4_subject_diversity"] = ih4
    if not ih4:
        errors.append(f"IH4 cluster monopoly: {cl_counts}")

    # IH5: Cold Open (Part B >= 0.85 * Part A) & Finale non-dead
    mad_a = float(slots[0]["slice_stats"]["seg_mad_mean"])
    mad_b = float(slots[1]["slice_stats"]["seg_mad_mean"])
    ih5 = (mad_b >= max(3.5, mad_a * 0.85)) and float(slots[12]["slice_stats"]["seg_mad_mean"]) >= 3.5
    checks["IH5_cold_open_surge_and_finale"] = ih5
    if not ih5:
        errors.append(f"IH5 cold_A={mad_a:.2f} -> cold_B={mad_b:.2f}, fin_B={slots[12]['slice_stats']['seg_mad_mean']:.2f}")

    # IH6: Visual clarity (no pitch-dark slots)
    dark_bad = [s["teaser_slot_idx"] for s in slots if float((s.get("slice_stats") or {}).get("dark_ratio") or 0.0) >= 0.65]
    ih6 = len(dark_bad) == 0
    checks["IH6_clarity_no_dark"] = ih6
    if not ih6:
        errors.append(f"IH6 dark_slots={dark_bad}")

    # IH7: Total intro duration inside Intro Train empirical band (12.5..17.5s)
    tot_dur = float(slots[-1]["timeline_end_frame"]) / FPS_ITV if slots else 0.0
    ih7 = (12.5 <= tot_dur <= 17.5)
    checks["IH7_duration_band"] = ih7
    if not ih7:
        errors.append(f"IH7 tot_dur={tot_dur:.2f}s out of 12.5..17.5s")

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "errors": errors,
        "metrics": {
            "total_intro_sec": round(tot_dur, 2),
            "peak_hits": f"{hit_count}/{n_slots}",
            "median_seg_mad": round(med_mad, 2),
            "static_slot_count": len(static_slots),
            "cluster_counts": cl_counts,
        },
    }


def _grab_frame_bgr(vp: str, sec: float, w: int = 320, h: int = 180) -> np.ndarray:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, sec):.3f}",
        "-i",
        vp,
        "-frames:v",
        "1",
        "-vf",
        f"scale={w}:{h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    raw = subprocess.run(cmd, capture_output=True).stdout
    if len(raw) >= w * h * 3:
        return np.frombuffer(raw[: w * h * 3], dtype=np.uint8).reshape((h, w, 3)).copy()
    return np.zeros((h, w, 3), dtype=np.uint8)


def render_intro_verify_sheet(
    proj_dir: str | Path,
    slots: Sequence[Dict[str, Any]],
    qa_res: Dict[str, Any],
    out_img_path: str | Path,
) -> str:
    """Render visual QA filmstrip `[Start | Mid/Peak | End]` per teaser slot."""
    pdir = Path(proj_dir)
    hdr_h = 26
    tile_w, tile_h = 320, 180
    top_banner_h = 32
    canvas = np.zeros((top_banner_h + len(slots) * (tile_h + hdr_h), 3 * tile_w, 3), dtype=np.uint8)

    m = qa_res.get("metrics") or {}
    badge = "PASS" if qa_res.get("passed") else "WARN"
    b_col = (0, 230, 100) if qa_res.get("passed") else (0, 180, 255)
    top_txt = f"ITV Intro Hook QA [{badge}] | dur={m.get('total_intro_sec')}s | peak_hits={m.get('peak_hits')} | med_mad={m.get('median_seg_mad')} | static={m.get('static_slot_count')}"
    cv2.putText(canvas, top_txt, (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.56, b_col, 2, cv2.LINE_AA)

    for idx, sl in enumerate(slots):
        y = top_banner_h + idx * (tile_h + hdr_h)
        vp = str(pdir / sl["folder_rel"] / sl["clip_name"])
        in_s = float(sl["in_sec"])
        out_s = float(sl["out_sec"])
        mid_s = 0.5 * (in_s + out_s)
        picks = [in_s + 0.04, mid_s, max(in_s, out_s - 0.04)]
        st = sl.get("slice_stats") or {}
        mad_m = float(st.get("seg_mad_mean") or 0.0)
        col = (0, 240, 120) if (st.get("hits_roll_pk") and mad_m >= 4.0) else ((0, 200, 255) if mad_m >= 4.0 else (60, 60, 255))
        lbl = (
            f"s{sl['teaser_slot_idx']:02d} H#{sl['hook_num']:2d} {sl['clip_name']} | "
            f"f={sl['timeline_start_frame']}..{sl['timeline_end_frame']} | "
            f"{in_s:.2f}..{out_s:.2f}s | mad={mad_m:.1f} max={st.get('seg_mad_max',0):.1f} pk@{st.get('pk_rel',0):.2f} | "
            f"hit={'Y' if st.get('hits_roll_pk') else 'N'} [{sl.get('subject_cluster','general')}]"
        )
        cv2.putText(canvas, lbl[:118], (6, y + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.42, col, 1, cv2.LINE_AA)
        for ci, t in enumerate(picks):
            im = _grab_frame_bgr(vp, t, tile_w, tile_h)
            canvas[y + hdr_h : y + hdr_h + tile_h, ci * tile_w : (ci + 1) * tile_w] = im

    out_p = Path(out_img_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return str(out_p)


def build_intro_hook_plan(
    proj_dir: str | Path,
    events_json: Optional[str] = None,
    write_plan: bool = False,
    out_plan_json: Optional[str | Path] = None,
    out_verify_jpg: Optional[str | Path] = None,
    preselected_clips: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """End-to-end ITV intro hook planner: load -> dense scan -> Top-40 -> 11 diverse hooks -> 13 climax slices -> QA + verify JPG."""
    pdir = Path(proj_dir)
    kb_id, candidates = load_episode_candidates(pdir, events_json=events_json)
    cache_p = pdir / "state" / f"{kb_id}_hook_dense_cache.json"
    enriched, signals_by_clip = enrich_candidates_dense_signals(candidates, cache_path=cache_p)

    existing_plan: Dict[str, Any] = {}
    orig_plan_path = pdir / "intro_teaser_plan.json"
    if orig_plan_path.exists():
        try:
            existing_plan = json.loads(orig_plan_path.read_text(encoding="utf-8"))
        except Exception:
            existing_plan = {}

    grid, ws, we = build_slot_grid_from_vo(
        a2_segments=existing_plan.get("a2_segments"),
        warn_start_frame=existing_plan.get("warn_start_frame"),
        warn_end_frame=existing_plan.get("warn_end_frame"),
    )

    shortlist, hooks_11, slots_13 = select_and_slice_intro_hooks(
        enriched,
        signals_by_clip=signals_by_clip,
        slot_grid=grid,
        preselected_clip_names=preselected_clips,
    )
    qa_res = audit_intro_plan_invariants(slots_13, hooks_11)

    verify_path = Path(out_verify_jpg) if out_verify_jpg else (pdir / "state" / f"{kb_id}_intro_hook_verify.jpg")
    render_intro_verify_sheet(pdir, slots_13, qa_res, verify_path)

    new_plan = dict(existing_plan)
    new_plan.update(
        {
            "kb": kb_id,
            "project": kb_id,
            "rule": "Top-40 to 11 Intro Hook Selection Rule (Empirically Learned Intro Train + Dense 24fps Climax)",
            "selected_11_unified_slots": [int(h["u_slot"]) for h in hooks_11],
            "selected_11_clips": [str(h["clip_name"]) for h in hooks_11],
            "top40_shortlist_clips": [str(s["clip_name"]) for s in shortlist],
            "teaser_13_slots": slots_13,
            "warn_start_frame": ws,
            "warn_end_frame": we,
            "hook_qa": qa_res,
            "verify_sheet": str(verify_path),
        }
    )

    target_json = Path(out_plan_json) if out_plan_json else (orig_plan_path if write_plan else (pdir / "state" / f"{kb_id}_intro_hook_candidate_plan.json"))
    target_json.parent.mkdir(parents=True, exist_ok=True)
    target_json.write_text(json.dumps(new_plan, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "kb": kb_id,
        "plan_path": str(target_json),
        "verify_sheet": str(verify_path),
        "selected_11_clips": new_plan["selected_11_clips"],
        "qa": qa_res,
        "plan": new_plan,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ITV Empirically Calibrated Intro Hook Engine")
    parser.add_argument("--proj-dir", required=True, help="Episode directory e.g. E:\\ITV\\Project tool\\kb140")
    parser.add_argument("--events-json", default="", help="Optional AI scored events JSON for richer mo_ta/diem_ai")
    parser.add_argument("--write-plan", action="store_true", help="Overwrite proj_dir/intro_teaser_plan.json cleanly")
    parser.add_argument("--out-json", default="", help="Custom output plan JSON path")
    parser.add_argument("--out-jpg", default="", help="Custom output QA filmstrip JPG path")
    args = parser.parse_args(argv)

    res = build_intro_hook_plan(
        proj_dir=args.proj_dir,
        events_json=args.events_json or None,
        write_plan=bool(args.write_plan),
        out_plan_json=args.out_json or None,
        out_verify_jpg=args.out_jpg or None,
    )
    print(
        json.dumps(
            {
                "kb": res["kb"],
                "plan_path": res["plan_path"],
                "verify_sheet": res["verify_sheet"],
                "selected_11_clips": res["selected_11_clips"],
                "qa_passed": res["qa"]["passed"],
                "metrics": res["qa"]["metrics"],
                "errors": res["qa"]["errors"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if res["qa"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
