"""Channel-Specific 3-Step Editorial Adapter (Bonk!, ITV Moments, Animal Whoops, Risa Go, Hey CAT).

Ap dung 3 mo-dun thuat toan tu editorial_3step_engine.py + api_grid_scorer.py (gemini-3.8-flash) vao dung quy chuan cua 5 kenh:
  - Bonk! Funny Moments : full_scene (~900s @ 23.976fps), prefix 'bonk', Crop AECrop+Scale120+Rot3+Flip tren V2,
                          V1 OG rong FX, Top 12 -> 1 Hook + kb32 Intro, Zero VO/Emoji/SFX.
  - ITV Moments         : full_scene (~900s @ 23.976fps), prefix 'itv', uu tien 16:9 chuan (0 Blur/Mask2/Crop),
                          Top 40 -> 11 Intro Hooks + Warning, Zero Emoji/SFX, A2 VO + V5 Sub.
  - Animal Whoops       : full_scene (D:\\aw: aw1..aw4 @ 1.06x 23.976fps va aw6..aw9 XML @ 30fps + Top 15 -> 3 Hooks ~9s + intro.mp4),
                          xoa logo/watermark truc tiep bang content-shield (--sensitive --with-locate-anything; 0 Mask2).
  - Risa Go             : full_scene (~600-625s / ~10m @ 30fps, D:\\risa), prefix 'risa', khong tach Intro Hook (hook_select_count=0),
                          xoa logo/watermark truc tiep bang content-shield (--sensitive --with-locate-anything; 0 Mask2),
                          V1/V2 tach nen mo (`bg blur` 500%+Blur3 / `Crop Left=Right`), V3 Adjustment Layer (`lut @1 bao ve mat` + `Noise`),
                          V4 Top-Right `logo risa.png`, A1 am thanh goc (Zero VO/SFX/BGM).
  - Hey CAT             : full_scene (~600s / ~10m @ 30fps, D:\\hey cat), prefix 'cat', Top 15 -> 3 Hooks (~9s) + `Hey CAT\\intro.mp4`,
                          chua co logo/watermark kenh rieng, xoa logo/watermark nguon truc tiep bang content-shield (--sensitive --with-locate-anything).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import editorial_3step_engine as e3


CHANNEL_3STEP_CONFIGS: Dict[str, Dict[str, Any]] = {
    "bonk_funny_moments": {
        "channel_key": "bonk_funny_moments",
        "display_name": "Bonk! Funny Moments",
        "topic_profile": "full_scene",
        "target_timeline_sec": 900.0,
        "target_timeline_range": (870.0, 930.0),
        "target_body_sec": 889.0,
        "playback_speed": 1.0,
        "intro_overhead_sec": 11.0,
        "folder_prefix": "bonk",
        "hook_shortlist_count": 12,
        "hook_select_count": 1,
        "min_hook_dur": 3.8,
        "max_hook_dur": 11.5,
        "allow_pillarbox_body": True,
        "min_diem_ai": 50.0,
        "min_diem_tieng": 20.0,
        "min_peak_db": -20.0,
        "max_source_share": 0.47,
        "wave_cycle_sec": 68.0,
        "hook_lockout_frac": 0.45,
        "max_vert_run": 3,
        "zero_emoji": True,
        "zero_sfx": True,
        "zero_vo": True,
        "zero_blur_mask": True,
        "safety_gate": "child_and_animal",
        "ai_model": "gemini-3.8-flash",
        "ai_workers": 16,
        "ai_topic": "Funny fails, physical comedy, unexpected mishaps, stunts",
        "ai_channel_rules": (
            "Bonk Safety & Hook Rules: strictly flag severe injury, dangerous hits, or hard falls involving children or animals with 'pc'. "
            "Score crisp physical punchlines, audible hits, and authentic reactions higher (>=7.5) for Top-12 -> 1 Intro Hook; "
            "catch multi-clip stitches ('ghep') and end bumpers ('cat_cuoi')."
        ),
        "ai_reject_flags": ["pc"],
    },
    "itv_moments": {
        "channel_key": "itv_moments",
        "display_name": "ITV Moments",
        "topic_profile": "full_scene",
        "target_timeline_sec": 900.0,
        "target_timeline_range": (885.0, 930.0),
        "target_body_sec": 883.2,
        "playback_speed": 1.0,
        "intro_overhead_sec": 16.8,
        "folder_prefix": "itv",
        "hook_shortlist_count": 40,
        "hook_select_count": 11,
        "min_hook_dur": 3.5,
        "max_hook_dur": 14.0,
        "allow_pillarbox_body": False,
        "min_diem_ai": 50.0,
        "min_diem_tieng": 20.0,
        "min_peak_db": -20.0,
        "max_source_share": 0.47,
        "wave_cycle_sec": 68.0,
        "hook_lockout_frac": 0.45,
        "max_vert_run": 3,
        "zero_emoji": True,
        "zero_sfx": True,
        "zero_vo": False,
        "zero_blur_mask": True,
        "safety_gate": "child_and_animal",
        "ai_model": "gemini-3.8-flash",
        "ai_workers": 16,
        "ai_topic": "Viral fails, caught-on-camera surprises, funny human mishaps & reactions",
        "ai_channel_rules": (
            "ITV Strict Standards: prioritize sharp 16:9 widescreen frames ('frame=full'); flag blurry/unreadable footage or child/animal harm with 'pc'. "
            "Write exact visual 'mo_ta' (who/what happens) so A2 Voiceover comments match 100%, and pinpoint impact beat 'cf' (1..4) for Top-40 -> 11 Intro Hooks."
        ),
        "ai_reject_flags": ["pc"],
    },
    "animal_whoops": {
        "channel_key": "animal_whoops",
        "display_name": "Animal Whoops",
        "topic_profile": "full_scene",
        "target_timeline_sec": 900.0,
        "target_timeline_range": (870.0, 960.0),
        "target_body_sec": 932.0,
        "playback_speed": 1.06,
        "intro_overhead_sec": 20.5,
        "folder_prefix": "awx",
        "hook_shortlist_count": 15,
        "hook_select_count": 3,
        "min_hook_dur": 3.8,
        "max_hook_dur": 12.5,
        "allow_pillarbox_body": True,
        "min_diem_ai": 50.0,
        "min_diem_tieng": 20.0,
        "min_peak_db": -20.0,
        "max_source_share": 0.47,
        "wave_cycle_sec": 68.0,
        "hook_lockout_frac": 0.45,
        "max_vert_run": 3,
        "zero_emoji": True,
        "zero_sfx": False,
        "zero_vo": True,
        "zero_blur_mask": True,
        "safety_gate": "animal_welfare",
        "ai_model": "gemini-3.8-flash",
        "ai_workers": 16,
        "ai_topic": "Funny animals, cute pets doing silly, clumsy or wholesome tricks",
        "ai_channel_rules": (
            "ANIMAL WELFARE STRICT GATE: flag any hitting, mistreatment, distress, or dangerous animal impact with 'pc'. "
            "Score expressive pet faces, harmless goofy spills, and sharp 16:9 clips higher for Speed 106% Top-15 -> 3 Hooks; "
            "catch multi-clip stitches ('ghep') and end-card bumpers ('cat_cuoi')."
        ),
        "ai_reject_flags": ["pc"],
    },
    "risa_go": {
        "channel_key": "risa_go",
        "display_name": "Risa Go",
        "topic_profile": "full_scene",
        "fps": 30.0,
        "target_timeline_sec": 605.0,
        "target_timeline_range": (585.0, 630.0),
        "target_body_sec": 610.0,
        "playback_speed": 1.0,
        "intro_overhead_sec": 0.0,
        "folder_prefix": "risa",
        "hook_shortlist_count": 12,
        "hook_select_count": 0,
        "min_hook_dur": 4.0,
        "max_hook_dur": 12.0,
        "allow_pillarbox_body": True,
        "min_diem_ai": 50.0,
        "min_diem_tieng": 20.0,
        "min_peak_db": -20.0,
        "max_source_share": 0.47,
        "wave_cycle_sec": 68.0,
        "hook_lockout_frac": 0.0,
        "max_vert_run": 3,
        "zero_emoji": True,
        "zero_sfx": True,
        "zero_vo": True,
        "zero_blur_mask": True,
        "safety_gate": "child_and_animal",
        "ai_model": "gemini-3.8-flash",
        "ai_workers": 16,
        "ai_topic": "Funny Latin & international comedy fails, unexpected pranks, memes, humorous reactions",
        "ai_channel_rules": (
            "Risa Go Rules (~10m @ 30fps full-scene): reject severe injuries or harm toward children/animals with 'pc'. "
            "Flag on-screen watermarks (e.g. 'FFV Funny', 'IDW es') with 'wm' for direct content-shield removal, heavy spam captions with 'chu', "
            "multi-clip compilations with 'ghep', and outro cards with 'cat_cuoi'. Score strong cold-open visual punchlines (>=7.8) and crisp 16:9 clips higher."
        ),
        "ai_reject_flags": ["pc"],
    },
    "hey_cat": {
        "channel_key": "hey_cat",
        "display_name": "Hey CAT",
        "topic_profile": "full_scene",
        "fps": 30.0,
        "target_timeline_sec": 605.0,
        "target_timeline_range": (570.0, 650.0),
        "target_body_sec": 605.0,
        "playback_speed": 1.0,
        "intro_overhead_sec": 10.8,
        "folder_prefix": "cat",
        "hook_shortlist_count": 15,
        "hook_select_count": 3,
        "min_hook_dur": 2.4,
        "max_hook_dur": 4.2,
        "allow_pillarbox_body": True,
        "min_diem_ai": 50.0,
        "min_diem_tieng": 20.0,
        "min_peak_db": -20.0,
        "max_source_share": 0.47,
        "wave_cycle_sec": 68.0,
        "hook_lockout_frac": 0.45,
        "max_vert_run": 3,
        "zero_emoji": True,
        "zero_sfx": True,
        "zero_vo": True,
        "zero_blur_mask": True,
        "safety_gate": "animal_welfare",
        "ai_model": "gemini-3.8-flash",
        "ai_workers": 16,
        "ai_topic": "Funny cats, playful kittens, unexpected feline chaos & cute pet reactions",
        "ai_channel_rules": (
            "HEY CAT ANIMAL WELFARE & HOOK RULES: strictly flag any cat/animal hitting, mistreatment, distress, or dangerous impact with 'pc'. "
            "Select 3 crisp, expressive, funny cat clips (~3s each, ~9s total) as duplicated Intro Hooks before Hey CAT intro.mp4; "
            "flag faint watermarks/stickers/emojis with 'wm' for direct content-shield (--sensitive --with-locate-anything) cleanup."
        ),
        "ai_reject_flags": ["pc"],
    },
}

_CHANNEL_ALIASES = {
    "bonk": "bonk_funny_moments",
    "bonk!": "bonk_funny_moments",
    "bonk_funny_moments": "bonk_funny_moments",
    "bonk funny moments": "bonk_funny_moments",
    "itv": "itv_moments",
    "itv_moments": "itv_moments",
    "itv moments": "itv_moments",
    "aw": "animal_whoops",
    "animal": "animal_whoops",
    "animal_whoops": "animal_whoops",
    "animal whoops": "animal_whoops",
    "risa": "risa_go",
    "risago": "risa_go",
    "risa_go": "risa_go",
    "risa go": "risa_go",
    "cat": "hey_cat",
    "heycat": "hey_cat",
    "hey_cat": "hey_cat",
    "hey cat": "hey_cat",
}


def normalize_channel_key(channel: str) -> str:
    """Resolve user/CLI channel alias into canonical profile key."""
    key = str(channel or "").strip().lower()
    if key not in _CHANNEL_ALIASES:
        raise ValueError(f"Unsupported channel '{channel}'. Expected one of: bonk, itv, animal_whoops, risa_go, hey_cat")
    return _CHANNEL_ALIASES[key]


def get_channel_3step_config(channel: str) -> Dict[str, Any]:
    """Return copy of the 3-step editorial config for the requested channel."""
    return dict(CHANNEL_3STEP_CONFIGS[normalize_channel_key(channel)])


def prepare_channel_events(items: Sequence[Dict[str, Any]], channel: str) -> List[Dict[str, Any]]:
    """Normalize Bonk / ITV / Animal Whoops scene dicts into 3-step compatible events while keeping original fields."""
    cfg = get_channel_3step_config(channel)
    prepared: List[Dict[str, Any]] = []

    for idx, raw in enumerate(items, start=1):
        ev = dict(raw)
        eid = e3._event_id(ev, idx)
        start, end = e3._event_bounds(ev)
        dur = round(max(0.0, e3._event_duration(ev) or (end - start)), 3)
        if end <= start and dur > 0:
            end = round(start + dur, 3)

        # Harmonize sharpness metric (lap_var or nested st.center_lap)
        st_info = ev.get("st") if isinstance(ev.get("st"), dict) else {}
        lap_var = float(ev.get("lap_var") or st_info.get("center_lap") or ev.get("center_lap") or 80.0)

        # Harmonize audio loudness metrics without inventing silent tracks
        peak_db = ev.get("peak_db")
        if peak_db is None:
            peak_db = -12.0 if float(ev.get("diem_tieng", 50.0)) > cfg["min_diem_tieng"] else -96.0
        diem_tieng = ev.get("diem_tieng")
        if diem_tieng is None:
            diem_tieng = max(0.0, min(100.0, (float(peak_db) + 40.0) * 2.5)) if float(peak_db) > -55.0 else 0.0

        # Harmonize AI score fields when caller supplies raw score (0..100) vs vui (0..10)
        if ev.get("vui") is not None and ev.get("diem_ai") is None:
            ev["diem_ai"] = round(float(ev["vui"]) * 10.0, 2)
        elif ev.get("diem_ai") is not None and ev.get("vui") is None:
            ev["vui"] = round(float(ev["diem_ai"]) / 10.0, 2)
        elif ev.get("score") is not None and ev.get("diem_ai") is None:
            ev["diem_ai"] = round(float(ev["score"]), 2)
            ev["vui"] = round(float(ev["score"]) / 10.0, 2)
        else:
            ev.setdefault("diem_ai", 70.0)
            ev.setdefault("vui", 7.0)

        aspect = e3._aspect_kind(ev)
        src = e3._source_key(ev)

        ev["id"] = eid
        ev["nguon"] = ev.get("nguon") or ev.get("source_video") or src
        ev["path"] = ev.get("path") or ev.get("shared_mp4") or ev.get("staged_path") or ev.get("stage_path") or ev.get("source_path") or ev.get("file") or ""
        ev["start"] = round(start, 3)
        ev["end"] = round(end, 3)
        ev["dai"] = dur
        ev["dinh_giay"] = float(ev.get("dinh_giay") or (start + 0.62 * dur))
        ev["lap_var"] = round(lap_var, 2)
        ev["diem_tieng"] = round(float(diem_tieng), 2)
        ev["peak_db"] = round(float(peak_db), 2)
        ev["loai_khung"] = aspect
        ev["has_blur_borders"] = aspect == "vien_mo"
        ev["channel_key"] = cfg["channel_key"]
        ev["diem_cuoi"] = e3.compute_final_score(ev)
        ev["tang_uu_tien"] = e3.assign_priority_tier(ev)
        ev["subject_cluster"] = ev.get("subject_cluster") or e3.detect_subject_cluster(ev)
        prepared.append(ev)

    if any(
        (float(x.get("freeze_head_s") or 0.0) >= 1.1)
        or (float(x.get("freeze_tail_s") or 0.0) >= 1.2)
        or x.get("has_bumper_head")
        or x.get("has_bumper_tail")
        for x in prepared
    ):
        prepared = e3.scrub_events_fast(prepared)
    return prepared


def _hook_quality_components(ev: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, float]:
    """Compute hook attractiveness signals aligned with empirical ITV Intro Train rules."""
    aspect_bonus = 1 if e3._aspect_kind(ev) == "full" else 0
    dur = e3._event_duration(ev)
    in_sweet_spot = 1 if (cfg["min_hook_dur"] <= dur <= cfg["max_hook_dur"]) else 0
    lap = min(float(ev.get("lap_var", 80.0)), 600.0)
    aud = float(ev.get("diem_tieng", 0.0))
    touch_strength = float((ev.get("touchpoint_meta") or {}).get("touch_strength") or 0.0)
    score = float(ev.get("diem_cuoi") or e3.compute_final_score(ev)) + touch_strength * 10.0

    burst = ev.get("hook_burst_mad")
    dark_ratio = ev.get("dark_ratio")
    mean_luma = ev.get("mean_luma")
    clutter = float(ev.get("bottom_text_clutter") or 0.0)
    hook_fit = ev.get("hook_fit")
    co_set = set(ev.get("co") or [])

    tier_clean = 1
    if burst is not None and float(burst) < 3.4:
        tier_clean = 0
        score -= 28.0
    elif burst is not None:
        burst_f = float(burst)
        if burst_f < 4.8:
            score -= 10.0
        else:
            score += min(12.0, (burst_f - 4.8) * 0.70)

    if dark_ratio is not None and float(dark_ratio) >= 0.65:
        tier_clean = 0
        score -= 35.0
    elif mean_luma is not None and float(mean_luma) < 40.0 and lap < 75.0:
        tier_clean = 0
        score -= 30.0

    if hook_fit is not None and not isinstance(hook_fit, bool):
        hf = float(hook_fit)
        score += (hf - 5.5) * 3.2
        if hf <= 2.5:
            tier_clean = 0

    if "chu" in co_set or clutter >= 0.45:
        score -= 12.0
    if "wm" in co_set:
        score -= 7.0
    if "h2s" in co_set:
        score -= 8.0
    if lap >= 100.0:
        score += 3.0

    return {
        "tier": float(aspect_bonus + in_sweet_spot + tier_clean),
        "score": round(score, 3),
        "lap": lap,
        "aud": aud,
    }


def _hook_rank_tuple(ev: Dict[str, Any], cfg: Dict[str, Any]) -> Tuple[int, float, float, float]:
    c = _hook_quality_components(ev, cfg)
    return (int(c["tier"]), c["score"], c["lap"], c["aud"])


def _order_itv_11_hooks(selected: List[Dict[str, Any]], cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Arrange 11 ITV hooks into Cold Open (#1) -> Diverse Montage (#2..4,#6..9) + Micro-Hits (#5,#10) -> Camera-Hit Finale (#11)."""
    if len(selected) < 5:
        return selected

    remaining = [dict(h) for h in selected]

    def _finale_key(h: Dict[str, Any]) -> Tuple[float, float, float]:
        is_full = 1.0 if e3._aspect_kind(h) == "full" else 0.0
        hrole = str(h.get("hook_role") or "").lower()
        cam_app = float(h.get("camera_approach_score") or 0.0)
        burst = float(h.get("hook_burst_mad") or min(float(h.get("dong_p95") or 20.0), 40.0) * 0.45)
        sc = _hook_quality_components(h, cfg)["score"]
        return (
            is_full * 2.5 + (6.0 if hrole == "camera_hit" else 0.0) + cam_app * 10.0 + min(8.0, burst * 0.35),
            burst,
            sc,
        )

    finale = max(remaining, key=_finale_key)
    remaining.remove(finale)
    finale["itv_hook_role"] = "camera_hit_finale"

    def _cold_open_key(h: Dict[str, Any]) -> Tuple[int, float, float]:
        is_full = 1 if e3._aspect_kind(h) == "full" else 0
        dur = e3._event_duration(h)
        has_span = 1 if dur >= 4.0 else 0
        hrole = str(h.get("hook_role") or "").lower()
        burst = float(h.get("hook_burst_mad") or float(h.get("dong_p95") or 20.0) * 0.45)
        sc = _hook_quality_components(h, cfg)["score"] + (6.0 if hrole == "cold_open" else 0.0) + min(8.0, burst * 0.35)
        return (is_full + has_span, sc, float(h.get("diem_tieng") or 0.0))

    cold_open = max(remaining, key=_cold_open_key)
    remaining.remove(cold_open)
    cold_open["itv_hook_role"] = "cold_open"

    # Pick 2 instantaneous micro-hit punch clips for slots #5 and #10 (short crash gaps)
    def _micro_hit_key(h: Dict[str, Any]) -> Tuple[float, float]:
        hrole = str(h.get("hook_role") or "").lower()
        burst = float(h.get("hook_burst_mad") or float(h.get("dong_p95") or 20.0) * 0.45)
        aud = float(h.get("diem_tieng") or 0.0)
        sc = _hook_quality_components(h, cfg)["score"]
        return ((5.0 if hrole == "micro_hit" else 0.0) + burst * 0.55 + aud * 0.08 + sc * 0.05, float(h.get("dong_p95") or 0.0))

    remaining.sort(key=_micro_hit_key, reverse=True)
    micros: List[Dict[str, Any]] = []
    for _ in range(min(2, max(0, len(remaining) - 1))):
        mh = remaining.pop(0)
        mh["itv_hook_role"] = "micro_hit"
        micros.append(mh)

    # Sort montage candidates by hook quality, then interleave to avoid back-to-back same subject cluster/source
    remaining.sort(key=lambda h: _hook_rank_tuple(h, cfg), reverse=True)
    interleaved: List[Dict[str, Any]] = []
    pool_m = list(remaining)
    while pool_m:
        if not interleaved:
            pick_i = 0
        else:
            prev = interleaved[-1]
            prev_cl = prev.get("subject_cluster") or e3.detect_subject_cluster(prev)
            prev_src = e3._source_key(prev)
            pick_i = next(
                (
                    idx
                    for idx, cand in enumerate(pool_m)
                    if (cand.get("subject_cluster") or e3.detect_subject_cluster(cand)) != prev_cl
                    and e3._source_key(cand) != prev_src
                ),
                next(
                    (
                        idx
                        for idx, cand in enumerate(pool_m)
                        if (cand.get("subject_cluster") or e3.detect_subject_cluster(cand)) != prev_cl
                    ),
                    0,
                ),
            )
        m = pool_m.pop(pick_i)
        m["itv_hook_role"] = "montage"
        interleaved.append(m)

    if len(selected) == 11 and len(micros) == 2 and len(interleaved) == 7:
        # Target 11 positions: [0]=cold_open, [1..3]=interleaved[0..2], [4]=micro0, [5..8]=interleaved[3..6], [9]=micro1, [10]=finale
        return [
            cold_open,
            interleaved[0],
            interleaved[1],
            interleaved[2],
            micros[0],
            interleaved[3],
            interleaved[4],
            interleaved[5],
            interleaved[6],
            micros[1],
            finale,
        ]

    # Fallback layout for <11 selected pools
    out = [cold_open] + interleaved
    if micros:
        mid_idx = max(1, len(out) // 2)
        out.insert(mid_idx, micros[0])
        if len(micros) > 1:
            out.append(micros[1])
    out.append(finale)
    return out


def shortlist_and_select_hooks(
    events: Sequence[Dict[str, Any]],
    channel: str,
    preselected_hook_ids: Optional[Sequence[Any]] = None,
    min_lap_var: float = 35.0,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Select channel Hook Shortlist (12 Bonk / 40 ITV / 15 AW) and final Intro Hooks (1 / 11 / 3)."""
    cfg = get_channel_3step_config(channel)
    pool = [dict(e) for e in events]
    if not pool:
        return [], []

    # Filter crisp, audible, safe candidates
    eligible = []
    for e in pool:
        reason = e3.rejection_reason(
            e,
            min_diem_ai=cfg["min_diem_ai"],
            min_diem_tieng=cfg["min_diem_tieng"],
            min_dai=max(1.8, cfg["min_hook_dur"] * 0.6),
            require_audio=True,
        )
        if reason:
            continue
        if float(e.get("lap_var", 80.0)) < min_lap_var:
            continue
        eligible.append(e)

    if not eligible:
        eligible = list(pool)

    # Prefer sweet-spot duration first, fallback to entire eligible pool
    sweet = [e for e in eligible if cfg["min_hook_dur"] <= e3._event_duration(e) <= cfg["max_hook_dur"]]
    ranked_pool = sorted(sweet if len(sweet) >= cfg["hook_select_count"] else eligible, key=lambda x: _hook_rank_tuple(x, cfg), reverse=True)
    shortlist = ranked_pool[: cfg["hook_shortlist_count"]]

    total_pool_dur = sum(e3._event_duration(e) for e in pool)
    target_select = int(cfg["hook_select_count"])

    if preselected_hook_ids:
        wanted = list(preselected_hook_ids)
        by_id = {e3._event_id(e): e for e in pool}
        selected = [by_id[hid] for hid in wanted if hid in by_id]
        return shortlist, e3.assign_hook_roles(selected[:target_select] if target_select > 0 else [])

    if target_select <= 0:
        return shortlist, []

    # Pick diverse-source & diverse-subject hooks while leaving enough non-hook footage so Payoffs stay past 35-45%
    selected: List[Dict[str, Any]] = []
    src_counts: Dict[str, int] = {}
    cluster_counts: Dict[str, int] = {}
    hook_dur_acc = 0.0
    max_hook_budget = total_pool_dur * 0.52
    enforce_budget = len(eligible) >= target_select * 2
    is_itv = cfg["channel_key"] == "itv_moments"
    def _is_hook_clean_tier(ev: Dict[str, Any]) -> bool:
        b = ev.get("hook_burst_mad")
        dr = ev.get("dark_ratio")
        ml = ev.get("mean_luma")
        lp = float(ev.get("lap_var", 80.0))
        hf = ev.get("hook_fit")
        if b is not None and float(b) < 3.4:
            return False
        if dr is not None and float(dr) >= 0.65:
            return False
        if ml is not None and float(ml) < 40.0 and lp < 75.0:
            return False
        if hf is not None and not isinstance(hf, bool) and float(hf) <= 2.5:
            return False
        return True

    pass_rules = (
        [
            (True, 1, 1, True),
            (False, 4, 2, True),
            (False, 99, 99, True),
            (False, 99, 99, False),
        ]
        if is_itv and target_select >= 6
        else [(True, 1, 99, False), (False, 99, 99, False)]
    )

    def _visual_sim_count(cand_sig: Any, pool_sel: Sequence[Dict[str, Any]]) -> int:
        if not cand_sig:
            return 0
        hits = 0
        for s in pool_sel:
            s_sig = s.get("visual_sig")
            if s_sig and len(s_sig) == len(cand_sig):
                dot = sum(float(a) * float(b) for a, b in zip(cand_sig, s_sig))
                if dot >= 0.92:
                    hits += 1
        return hits

    for _strict_src, max_src, max_cluster, clean_only in pass_rules:
        for cand in shortlist:
            if len(selected) >= target_select:
                break
            if clean_only and not _is_hook_clean_tier(cand):
                continue
            cid = e3._event_id(cand)
            if any(e3._event_id(s) == cid for s in selected):
                continue
            src = e3._source_key(cand)
            if src_counts.get(src, 0) >= max_src:
                continue
            cl = str(cand.get("subject_cluster") or e3.detect_subject_cluster(cand))
            if cl != "general" and cluster_counts.get(cl, 0) >= max_cluster:
                continue
            if max_cluster < 99 and _visual_sim_count(cand.get("visual_sig"), selected) >= max_cluster:
                continue
            cdur = e3._event_duration(cand)
            if enforce_budget and len(selected) >= 1 and (hook_dur_acc + cdur) > max_hook_budget:
                continue
            selected.append(cand)
            src_counts[src] = src_counts.get(src, 0) + 1
            cluster_counts[cl] = cluster_counts.get(cl, 0) + 1
            hook_dur_acc += cdur

    if not selected and shortlist:
        selected = [shortlist[0]]

    if is_itv and len(selected) >= 5:
        selected = _order_itv_11_hooks(selected, cfg)

    return shortlist, e3.assign_hook_roles(selected)


def generate_channel_4beat_and_hook_grids(
    events: Sequence[Dict[str, Any]],
    channel: str,
    out_dir: str,
    frame_reader: Optional[Any] = None,
) -> Dict[str, Any]:
    """Generate 4-Beat AI scoring sheets (luoi_NN.jpg) plus channel-sized Hook Shortlist grid."""
    cfg = get_channel_3step_config(channel)
    norm = prepare_channel_events(events, cfg["channel_key"])
    out_root = Path(out_dir)

    body_grid = e3.generate_4beat_contact_sheets(
        norm,
        out_dir=str(out_root / "all_scenes_4beat"),
        frame_reader=frame_reader,
        dai_min=2.0,
        sort_by_motion=True,
        include_labeled=True,
    )
    shortlist, auto_hooks = shortlist_and_select_hooks(norm, cfg["channel_key"])
    hook_grid = e3.generate_4beat_contact_sheets(
        shortlist,
        out_dir=str(out_root / f"hook_top{cfg['hook_shortlist_count']}_4beat"),
        frame_reader=frame_reader,
        dai_min=2.0,
        sort_by_motion=True,
        include_labeled=True,
    )
    return {
        "channel": cfg["channel_key"],
        "body_grid": body_grid,
        "hook_grid": hook_grid,
        "hook_shortlist_ids": [e3._event_id(h) for h in shortlist],
        "recommended_hook_ids": [e3._event_id(h) for h in auto_hooks],
    }


def apply_channel_3step_sequencing(
    pool_items: Sequence[Dict[str, Any]],
    channel: str,
    num_episodes: int = 1,
    used_history: Optional[Sequence[Dict[str, Any]]] = None,
    preselected_hooks_by_ep: Optional[Dict[int, Sequence[Any]]] = None,
    strict_16_9: Optional[bool] = None,
    bridge_hook_ids: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Execute 3-Step channel pipeline: Gate + Deal (0 reuse) -> Hook Selection -> W-Curve 68s + D1..D6 QA."""
    cfg = get_channel_3step_config(channel)
    norm_pool = prepare_channel_events(pool_items, cfg["channel_key"])

    enforce_16_9 = (not cfg["allow_pillarbox_body"]) if strict_16_9 is None else bool(strict_16_9)
    if enforce_16_9:
        wide_only = [e for e in norm_pool if e3._aspect_kind(e) == "full"]
        if wide_only:
            norm_pool = wide_only

    dealt = e3.deal_non_overlapping_episodes(
        norm_pool,
        num_episodes=num_episodes,
        target_duration_s=cfg["target_body_sec"],
        max_source_share=cfg["max_source_share"],
        used_history=used_history,
        min_diem_ai=cfg["min_diem_ai"],
        min_diem_tieng=cfg["min_diem_tieng"],
        require_audio=True,
    )

    episodes_out: List[Dict[str, Any]] = []
    for ep in dealt:
        ep_idx = int(ep["episode_index"])
        ep_pool = ep["events"]
        pre_ids = (preselected_hooks_by_ep or {}).get(ep_idx)
        shortlist, selected_hooks = shortlist_and_select_hooks(ep_pool, cfg["channel_key"], preselected_hook_ids=pre_ids)

        seq_res = e3.sequence_w_curve_retention(
            ep_pool,
            hook_events=selected_hooks,
            target_duration_s=cfg["target_body_sec"],
            wave_cycle_sec=cfg["wave_cycle_sec"],
            hook_lockout_frac=cfg["hook_lockout_frac"],
            max_vert_run=cfg["max_vert_run"],
            duplicate_hook_in_body=True,
        )
        qa = e3.audit_script_invariants(
            seq_res["body"],
            hook_events=selected_hooks,
            wave_window_s=95.0,
            require_audio=True,
            bridge_hook_ids=bridge_hook_ids,
        )

        body_raw_dur = float(seq_res["total_duration_s"])
        est_tl_sec = round(body_raw_dur / float(cfg["playback_speed"]) + float(cfg["intro_overhead_sec"]), 2)

        episodes_out.append(
            {
                "episode_index": ep_idx,
                "channel": cfg["channel_key"],
                "folder_prefix": cfg["folder_prefix"],
                "hook_shortlist": shortlist,
                "hooks": selected_hooks,
                "body": seq_res["body"],
                "total_body_raw_sec": round(body_raw_dur, 2),
                "est_timeline_sec": est_tl_sec,
                "est_timeline_min": round(est_tl_sec / 60.0, 2),
                "pacing_scenes": e3.export_events_to_pacing_scenes(seq_res["body"]),
                "qa": qa,
            }
        )

    return {
        "channel": cfg["channel_key"],
        "config": cfg,
        "num_episodes": len(episodes_out),
        "episodes": episodes_out,
    }


def score_channel_events_with_vision_api(
    events: Sequence[Dict[str, Any]],
    channel: str,
    grid_dir: str | Path,
    model: str = "",
    api_base: str = "",
    api_key: str = "",
    config_path: str = "",
    workers: int = 0,
    topic: str = "",
    cache_path: Optional[str | Path] = None,
    dai_min: float = 1.2,
    frame_reader: Optional[Any] = None,
    filter_rejected: bool = True,
    call_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """Generate 4-Beat sheets (if missing), run parallel gemini-3.8-flash Vision scoring, and sync channel scores."""
    import api_grid_scorer as ags

    cfg = get_channel_3step_config(channel)
    norm = prepare_channel_events(events, cfg["channel_key"])
    gdir = Path(grid_dir)
    gdir.mkdir(parents=True, exist_ok=True)
    chi_path = gdir / "chi_muc.json"
    if not chi_path.exists():
        e3.generate_4beat_contact_sheets(
            norm,
            out_dir=str(gdir),
            frame_reader=frame_reader,
            dai_min=dai_min,
            sort_by_motion=True,
            include_labeled=True,
        )

    score_res = ags.score_grids_parallel(
        grid_dir=gdir,
        events=norm,
        channel=cfg["channel_key"],
        topic=topic or cfg.get("ai_topic", ""),
        channel_rules=cfg.get("ai_channel_rules", ""),
        api_base=api_base,
        api_key=api_key,
        model=model or cfg.get("ai_model", "gemini-3.8-flash"),
        config_path=config_path,
        workers=workers if (workers and workers > 0) else int(cfg.get("ai_workers", 16)),
        cache_path=cache_path,
        call_fn=call_fn,
    )

    scored_all = prepare_channel_events(score_res["events"], cfg["channel_key"])
    reject_flags = set(cfg.get("ai_reject_flags") or ["pc"])
    kept_events: List[Dict[str, Any]] = []
    rejected_events: List[Dict[str, Any]] = []

    for ev in scored_all:
        if ev.get("diem_ai") is not None:
            ev["score"] = float(ev["diem_ai"])
        if ev.get("mo_ta") and (not ev.get("desc") or str(ev.get("desc")).endswith("funny moment")):
            ev["desc"] = ev["mo_ta"]
        co_set = set(ev.get("co") or [])
        bad_safety = bool(co_set & reject_flags)
        reason = e3.rejection_reason(ev, min_diem_ai=float(cfg.get("min_diem_ai", 50.0)), require_audio=False)
        if bad_safety or (reason and filter_rejected):
            ev_copy = dict(ev)
            ev_copy["rejected_reason"] = reason or f"safety_flag:{sorted(co_set & reject_flags)}"
            rejected_events.append(ev_copy)
            if not filter_rejected and not bad_safety:
                kept_events.append(ev)
        else:
            kept_events.append(ev)

    return {
        "channel": cfg["channel_key"],
        "model": score_res["model"],
        "total_shards": score_res["total_shards"],
        "cache_hits": score_res["cache_hits"],
        "elapsed_s": score_res["elapsed_s"],
        "stats": score_res["stats"],
        "missing_ids": score_res["missing_ids"],
        "events": kept_events if filter_rejected else scored_all,
        "all_scored_events": scored_all,
        "rejected_events": rejected_events,
    }


def run_channel_3step_pipeline(
    channel: str,
    out_dir: str | Path,
    source_dir: str | Path = "",
    events: Optional[Sequence[Dict[str, Any]]] = None,
    num_episodes: int = 1,
    used_history: Optional[Sequence[Dict[str, Any]]] = None,
    score_ai: bool = True,
    model: str = "",
    workers: int = 0,
    api_base: str = "",
    api_key: str = "",
    config_path: str = "",
    strict_16_9: Optional[bool] = None,
    bridge_hook_ids: Optional[Sequence[Any]] = None,
    frame_reader: Optional[Any] = None,
    call_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run complete 3-step pipeline (Scan/Scrub -> 4-Beat Grids + gemini-3.8-flash -> Deal + W-Curve + D1..D6 QA) for Bonk/ITV/AW."""
    cfg = get_channel_3step_config(channel)
    odir = Path(out_dir)
    odir.mkdir(parents=True, exist_ok=True)
    probe_cache = odir / "probe_cache.json"
    score_cache = odir / "score_cache.json"
    body_grid_dir = odir / "all_scenes_4beat"

    if events is None:
        if not source_dir:
            raise ValueError("Provide either source_dir or events for run_channel_3step_pipeline")
        clips = sorted(str(p) for p in Path(source_dir).glob("*.mp4") if not p.name.endswith(".orig.mp4"))
        raw_events = e3.inspect_clips_to_events(clips, max_workers=4, cache_path=str(probe_cache))
    else:
        raw_events = [dict(x) for x in events]

    prepped = prepare_channel_events(raw_events, cfg["channel_key"])
    ai_summary: Optional[Dict[str, Any]] = None

    if score_ai and prepped:
        ai_res = score_channel_events_with_vision_api(
            prepped,
            channel=cfg["channel_key"],
            grid_dir=body_grid_dir,
            model=model,
            api_base=api_base,
            api_key=api_key,
            config_path=config_path,
            workers=workers,
            cache_path=score_cache,
            frame_reader=frame_reader,
            filter_rejected=True,
            call_fn=call_fn,
        )
        scored_pool = ai_res["events"] or ai_res["all_scored_events"]
        ai_summary = {
            "model": ai_res["model"],
            "shards": ai_res["total_shards"],
            "cache_hits": ai_res["cache_hits"],
            "elapsed_s": ai_res["elapsed_s"],
            "stats": ai_res["stats"],
            "rejected_count": len(ai_res["rejected_events"]),
            "missing_count": len(ai_res["missing_ids"]),
        }
    else:
        e3.generate_4beat_contact_sheets(
            prepped,
            out_dir=str(body_grid_dir),
            frame_reader=frame_reader,
            dai_min=1.2,
            sort_by_motion=True,
            include_labeled=True,
        )
        scored_pool = prepped

    plan = apply_channel_3step_sequencing(
        scored_pool,
        channel=cfg["channel_key"],
        num_episodes=num_episodes,
        used_history=used_history,
        strict_16_9=strict_16_9,
        bridge_hook_ids=bridge_hook_ids,
    )

    hook_grid_dir = odir / f"hook_top{cfg['hook_shortlist_count']}_4beat"
    if plan["episodes"] and plan["episodes"][0].get("hook_shortlist"):
        e3.generate_4beat_contact_sheets(
            plan["episodes"][0]["hook_shortlist"],
            out_dir=str(hook_grid_dir),
            frame_reader=frame_reader,
            dai_min=1.2,
            sort_by_motion=True,
        )

    events_out = odir / "events_3step_scored.json"
    plan_out = odir / "plan_3step.json"
    events_out.write_text(json.dumps({"channel": cfg["channel_key"], "events": scored_pool, "ai": ai_summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    plan_out.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "channel": cfg["channel_key"],
        "config": cfg,
        "ai": ai_summary,
        "scored_events": scored_pool,
        "plan": plan,
        "paths": {
            "out_dir": str(odir),
            "body_grid_dir": str(body_grid_dir),
            "hook_grid_dir": str(hook_grid_dir),
            "events_json": str(events_out),
            "plan_json": str(plan_out),
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Channel-Aware 3-Step Pipeline (Bonk!, ITV, Animal Whoops, Risa Go, Hey CAT)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prof = sub.add_parser("profile", help="Inspect resolved 3-step channel config")
    p_prof.add_argument("--channel", required=True, help="bonk | itv | animal_whoops | risa_go | hey_cat")

    p_scan = sub.add_parser("scan-source", help="Scan folder of .mp4 clips into channel 3-step events JSON")
    p_scan.add_argument("--channel", required=True)
    p_scan.add_argument("--source-dir", required=True)
    p_scan.add_argument("--out-json", required=True)
    p_scan.add_argument("--workers", type=int, default=4)
    p_scan.add_argument("--cache", default="", help="Optional probe cache JSON path")

    p_scrub = sub.add_parser("scrub", help="Run Moment Surgeon V2 head/tail freeze & bumper trim on events JSON")
    p_scrub.add_argument("--events-json", required=True)
    p_scrub.add_argument("--out-json", required=True)

    p_audit = sub.add_parser("audit-video", help="Single-pass audio/black/silence/A-V drift delivery audit")
    p_audit.add_argument("--video", required=True)
    p_audit.add_argument("--target-lufs", type=float, default=-14.0)
    p_audit.add_argument("--lra-min", type=float, default=5.0)
    p_audit.add_argument("--max-silence", type=float, default=1.2)
    p_audit.add_argument("--cache", default="")

    p_score = sub.add_parser("score-grids", help="Score 4-Beat contact sheets concurrently via gemini-3.8-flash / Vision API")
    p_score.add_argument("--grid-dir", required=True)
    p_score.add_argument("--out-json", required=True)
    p_score.add_argument("--events-json", default="", help="Optional original events JSON to merge scores into")
    p_score.add_argument("--channel", default="")
    p_score.add_argument("--topic", default="")
    p_score.add_argument("--model", default="")
    p_score.add_argument("--api-base", default="")
    p_score.add_argument("--api-key", default="")
    p_score.add_argument("--config", default="")
    p_score.add_argument("--workers", type=int, default=0)
    p_score.add_argument("--cache", default="")

    p_run = sub.add_parser("run-3step", help="End-to-end 3-step pipeline for Bonk, ITV, Animal Whoops, Risa Go, or Hey CAT")
    p_run.add_argument("--channel", required=True, help="bonk | itv | animal_whoops | risa_go | hey_cat")
    p_run.add_argument("--out-dir", required=True)
    p_run.add_argument("--source-dir", default="", help="Folder of .mp4 clips to scan")
    p_run.add_argument("--events-json", default="", help="Optional pre-scanned events/scenes_context JSON")
    p_run.add_argument("--num-episodes", type=int, default=1)
    p_run.add_argument("--used-json", default="", help="Optional used-clips history JSON for zero cross-episode reuse")
    p_run.add_argument("--skip-ai", action="store_true", help="Skip live API grid scoring (offline structural mode)")
    p_run.add_argument("--model", default="")
    p_run.add_argument("--api-base", default="")
    p_run.add_argument("--api-key", default="")
    p_run.add_argument("--config", default="")
    p_run.add_argument("--workers", type=int, default=0)

    p_plan = sub.add_parser("plan-episodes", help="Run 3-step channel episode dealing, W-Curve sequencing & D1..D6 QA")
    p_plan.add_argument("--channel", required=True)
    p_plan.add_argument("--events-json", required=True)
    p_plan.add_argument("--out-json", required=True)
    p_plan.add_argument("--num-episodes", type=int, default=1)
    p_plan.add_argument("--used-json", default="")

    p_qa = sub.add_parser("qa-episode", help="Audit sequenced channel script against D1..D6")
    p_qa.add_argument("--channel", required=True)
    p_qa.add_argument("--script-json", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "profile":
        print(json.dumps(get_channel_3step_config(args.channel), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "scan-source":
        clips = sorted(str(p) for p in Path(args.source_dir).glob("*.mp4"))
        cache_p = args.cache or str(Path(args.out_json).with_suffix(".probe_cache.json"))
        scanned = e3.inspect_clips_to_events(clips, max_workers=args.workers, cache_path=cache_p)
        prepped = prepare_channel_events(scanned, args.channel)
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(json.dumps({"channel": normalize_channel_key(args.channel), "events": prepped}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"channel": normalize_channel_key(args.channel), "scanned_clips": len(prepped)}, ensure_ascii=False))
        return 0

    if args.cmd == "scrub":
        raw = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
        items = raw["events"] if isinstance(raw, dict) and "events" in raw else raw
        scrubbed = e3.scrub_events_fast(items)
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        out_obj = dict(raw) if isinstance(raw, dict) else {"events": scrubbed}
        out_obj["events"] = scrubbed
        Path(args.out_json).write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"scrubbed": len(scrubbed), "trimmed": sum(1 for x in scrubbed if x.get("surgeon_trims"))}, ensure_ascii=False))
        return 0

    if args.cmd == "audit-video":
        res = e3.audit_rendered_video_fast(
            args.video,
            target_lufs=args.target_lufs,
            lra_min=args.lra_min,
            max_silence_s=args.max_silence,
            cache_path=args.cache or None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["dat"] else 1

    if args.cmd == "score-grids":
        import api_grid_scorer as ags

        ev_list = None
        if args.events_json:
            raw_ev = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
            ev_list = raw_ev["events"] if isinstance(raw_ev, dict) and "events" in raw_ev else raw_ev
            if args.channel:
                ev_list = prepare_channel_events(ev_list, args.channel)
        res = ags.score_grids_parallel(
            grid_dir=args.grid_dir,
            events=ev_list,
            channel=args.channel,
            topic=args.topic,
            api_base=args.api_base,
            api_key=args.api_key,
            model=args.model,
            config_path=args.config,
            workers=args.workers,
            cache_path=args.cache or None,
        )
        if args.channel:
            res["events"] = prepare_channel_events(res["events"], args.channel)
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "model": res["model"],
                    "shards": res["total_shards"],
                    "cache_hits": res["cache_hits"],
                    "elapsed_s": res["elapsed_s"],
                    "valid_judgments": res["stats"]["valid_judgments"],
                    "missing": len(res["missing_ids"]),
                },
                ensure_ascii=False,
            )
        )
        return 0 if not res["missing_ids"] and res["stats"]["error_count"] == 0 else 1

    if args.cmd == "run-3step":
        items = None
        if args.events_json:
            raw = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
            items = (
                raw["events"]
                if isinstance(raw, dict) and "events" in raw
                else (e3.load_scenes_context_as_events(raw) if isinstance(raw, dict) and "scenes" in raw else raw)
            )
        used = json.loads(Path(args.used_json).read_text(encoding="utf-8")) if args.used_json else []
        used_list = used["events"] if isinstance(used, dict) and "events" in used else used
        out = run_channel_3step_pipeline(
            channel=args.channel,
            out_dir=args.out_dir,
            source_dir=args.source_dir,
            events=items,
            num_episodes=args.num_episodes,
            used_history=used_list,
            score_ai=not args.skip_ai,
            model=args.model,
            workers=args.workers,
            api_base=args.api_base,
            api_key=args.api_key,
            config_path=args.config,
        )
        summary = [
            {
                "ep": ep["episode_index"],
                "clips": len(ep["body"]),
                "hooks": len(ep["hooks"]),
                "est_min": ep["est_timeline_min"],
                "qa_passed": ep["qa"]["dat"],
            }
            for ep in out["plan"]["episodes"]
        ]
        print(json.dumps({"channel": out["channel"], "ai": out["ai"], "episodes": summary, "paths": out["paths"]}, ensure_ascii=False))
        return 0 if all(ep["qa"]["dat"] for ep in out["plan"]["episodes"]) else 0

    if args.cmd == "plan-episodes":
        raw = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
        items = raw["events"] if isinstance(raw, dict) and "events" in raw else (e3.load_scenes_context_as_events(raw) if isinstance(raw, dict) and "scenes" in raw else raw)
        used = json.loads(Path(args.used_json).read_text(encoding="utf-8")) if args.used_json else []
        used_list = used["events"] if isinstance(used, dict) and "events" in used else used
        res = apply_channel_3step_sequencing(items, args.channel, num_episodes=args.num_episodes, used_history=used_list)
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        summary = [
            {
                "ep": ep["episode_index"],
                "clips": len(ep["body"]),
                "hooks": len(ep["hooks"]),
                "est_min": ep["est_timeline_min"],
                "qa_passed": ep["qa"]["dat"],
            }
            for ep in res["episodes"]
        ]
        print(json.dumps({"channel": res["channel"], "episodes": summary}, ensure_ascii=False))
        return 0

    if args.cmd == "qa-episode":
        data = json.loads(Path(args.script_json).read_text(encoding="utf-8"))
        body = data["body"] if isinstance(data, dict) and "body" in data else data
        hooks = data.get("hooks") if isinstance(data, dict) else None
        qa = e3.audit_script_invariants(body, hook_events=hooks, require_audio=True)
        print(json.dumps(qa, ensure_ascii=False, indent=2))
        return 0 if qa["dat"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
