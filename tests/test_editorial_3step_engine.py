"""Unit tests for VisionCut 3-Step Editorial Engine (editorial_3step_engine.py)."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "visioncut" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import editorial_3step_engine as e3
import channel_3step_presets as c3


def _solid_hist(h_val: int, s_val: int = 200) -> np.ndarray:
    """Create deterministic BGR ROI image and return its HSV hist."""
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    hsv = np.zeros((64, 64, 3), dtype=np.uint8)
    hsv[:, :, 0] = h_val
    hsv[:, :, 1] = s_val
    hsv[:, :, 2] = 200
    img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    # Add small spatial variation so correlation histogram is well-conditioned
    img[10:25, 10:25, 0] = (img[10:25, 10:25, 0].astype(np.int32) + 25) % 255
    return e3.compute_hsv_hist(img)


# ============================================================================
# PART 1 TESTS: Gom su kien & Cat doan
# ============================================================================


def test_center_roi_ignores_sidebars_and_enforces_layout_rules():
    # Two frames with identical middle subject (blue/teal) but different static sidebars
    fr_a = np.zeros((180, 320, 3), dtype=np.uint8)
    fr_a[:, :70] = (0, 0, 220)      # red left sidebar
    fr_a[:, 250:] = (0, 0, 220)     # red right sidebar
    fr_a[:, 70:250] = (200, 140, 20)

    fr_b = np.zeros((180, 320, 3), dtype=np.uint8)
    fr_b[:, :70] = (0, 220, 0)      # green left sidebar
    fr_b[:, 250:] = (0, 220, 0)     # green right sidebar
    fr_b[:, 70:250] = (200, 140, 20)

    roi_a = e3.extract_center_roi(fr_a)
    roi_b = e3.extract_center_roi(fr_b)
    assert e3.compare_hsv_hist(e3.compute_hsv_hist(roi_a), e3.compute_hsv_hist(roi_b)) > 0.90

    aud_same = {"has_audio": True, "rms_db": -14.0, "audio_band_vec": [0.2, 0.6, 0.2]}
    shot_a = {
        "start": 0.0,
        "end": 3.0,
        "tail_hist": _solid_hist(90),
        "mid_hist": _solid_hist(90),
        "layout_norm": (0.20, 0.0, 0.80, 1.0),  # 0.60 width
        "audio": aud_same,
    }
    shot_b_diff_static = {
        "start": 3.0,
        "end": 6.0,
        "head_hist": _solid_hist(40),
        "mid_hist": _solid_hist(40),
        "layout_norm": (0.26, 0.0, 0.74, 1.0),  # 0.48 width (different static template)
        "audio": aud_same,
    }
    merge_static, _, reason_static = e3.evaluate_shot_continuity(shot_a, shot_b_diff_static)
    assert merge_static is False
    assert reason_static == "different_static_template"

    # Zoom-in from pillarbox (0.60) -> full 16:9 (1.0) with same center visual & audio MUST merge
    shot_b_zoom = {
        "start": 3.05,
        "end": 6.5,
        "head_hist": _solid_hist(90),
        "mid_hist": _solid_hist(90),
        "layout_norm": (0.0, 0.0, 1.0, 1.0),
        "audio": aud_same,
    }
    merge_zoom, _, reason_zoom = e3.evaluate_shot_continuity(shot_a, shot_b_zoom)
    assert merge_zoom is True
    assert reason_zoom == "pillarbox_zoom_transition"


def test_audio_activity_valley_snap_stubs_multi_peak_and_dead_middle():
    sr = 16000
    t = np.linspace(0, 2.0, sr * 2, endpoint=False)
    # 1000Hz tone inside speech band (300-3400Hz) -> active audio & high speech ratio
    tone = (0.25 * np.sin(2.0 * np.pi * 1000.0 * t)).astype(np.float32)
    aud = e3.analyze_audio_pcm(tone, sample_rate=sr, hop_s=0.05)
    assert aud["has_audio"] is True
    assert aud["diem_tieng"] > 20.0
    assert aud["peak_db"] > -20.0
    assert aud["ty_le_thoai"] > 0.7

    silent = np.zeros(sr, dtype=np.float32)
    aud_sil = e3.analyze_audio_pcm(silent, sample_rate=sr)
    assert aud_sil["has_audio"] is False
    assert aud_sil["diem_tieng"] == 0.0

    # Audio valley snap should jump to index 6 (t = 0.30s) inside ±0.35s of t = 0.40s
    env = [0.5, 0.4, 0.4, 0.3, 0.25, 0.2, 0.01, 0.2, 0.35, 0.45, 0.5]
    snapped = e3.snap_to_audio_valley(0.40, env, hop_s=0.05, window_s=0.35)
    assert snapped == pytest.approx(0.30, abs=1e-3)

    # Trim flash stub at start (<1.35s) with low correlation
    stub = {"start": 0.0, "end": 0.6, "tail_hist": _solid_hist(10)}
    real1 = {"start": 0.6, "end": 4.5, "head_hist": _solid_hist(100), "tail_hist": _solid_hist(100)}
    trimmed = e3.trim_boundary_stubs([stub, real1], min_stub_s=1.35)
    assert len(trimmed) == 1 and trimmed[0]["start"] == 0.6

    # Multi-peak split: disabled under full_scene, enabled under hai_huoc
    long_ev = {"id": 9, "start": 0.0, "end": 22.0, "dai": 22.0, "dong_p95": 60.0}
    m_series = []
    for k in range(220):
        sec = k * 0.1
        val = 2.0
        if abs(sec - 4.0) < 0.4 or abs(sec - 17.0) < 0.4:
            val = 30.0
        m_series.append((round(sec, 2), val))
    rms_long = [0.3] * 440
    rms_long[35] = 0.01
    rms_long[135] = 0.01
    rms_long[310] = 0.01
    rms_long[410] = 0.01

    full_res = e3.split_around_multi_peaks(long_ev, m_series, rms_long, topic="full_scene", hop_s=0.05)
    assert len(full_res) == 1

    split_res = e3.split_around_multi_peaks(long_ev, m_series, rms_long, topic="hai_huoc", hop_s=0.05)
    assert len(split_res) == 2
    assert split_res[0]["su_kien_goc_id"] == 9 and split_res[0]["manh_thu"] == 1
    assert split_res[1]["su_kien_goc_id"] == 9 and split_res[1]["manh_thu"] == 2
    assert split_res[0]["end"] <= split_res[1]["start"]

    # Dead middle: skip when vocal_protect_min & high ty_le_thoai; detect otherwise
    ev_mid = {"start": 0.0, "end": 14.0, "dai": 14.0, "dinh_giay": 11.5, "ty_le_thoai": 0.65}
    quiet_series = [(round(k * 0.25, 2), 20.0 if k < 10 or k > 42 else 1.0) for k in range(56)]
    quiet_env = [0.01] * 280
    assert e3.detect_dead_middle(ev_mid, quiet_series, quiet_env, topic="hai_huoc") is None

    ev_mid["ty_le_thoai"] = 0.05
    dm = e3.detect_dead_middle(ev_mid, quiet_series, quiet_env, topic="hai_huoc")
    assert dm is not None
    assert dm[1] - dm[0] >= 3.0


# ============================================================================
# PART 2 TESTS: Cham canh bang Mat AI (4-Beat Grid & Rubric)
# ============================================================================


def test_4beat_grid_generation_and_rubric_validation(tmp_path: Path):
    events = [
        {"id": 1, "nguon": "srcA.mp4", "start": 0.0, "end": 8.0, "dai": 8.0, "dong_p95": 25.0, "diem_tieng": 65.0, "dinh_giay": 5.0},
        {"id": 2, "nguon": "srcB.mp4", "start": 10.0, "end": 18.0, "dai": 8.0, "dong_p95": 88.0, "diem_tieng": 80.0, "dinh_giay": 15.2},
    ]

    moc1 = e3.compute_4beat_timestamps(events[0])
    assert len(moc1) == 4 and moc1 == sorted(moc1) and moc1[0] > 0.0 and moc1[-1] < 8.0

    def fake_reader(vpath, timestamps):
        frames = []
        for idx, _ in enumerate(timestamps):
            fr = np.zeros((180, 320, 3), dtype=np.uint8)
            if "srcB" in vpath:
                # Simulated dark pillarbox bars -> auto-cropped [CROP]
                fr[:, 70:250] = (50 * (idx + 1) % 255, 160, 210)
            else:
                fr[:, :] = (60, 120 + idx * 25, 190)
            frames.append(fr)
        return frames

    grid_out = e3.generate_4beat_contact_sheets(events, str(tmp_path / "grids"), frame_reader=fake_reader)
    assert Path(grid_out["sheets"][0]).exists()
    assert Path(grid_out["chi_muc_path"]).exists()
    # Sorted descending by dong_p95 -> id=2 (88.0) appears before id=1 (25.0)
    assert [e["id"] for e in grid_out["events"]] == [2, 1]
    assert grid_out["events"][0]["loai_khung"] == "vien_mo"

    # Rubric validation: reject stock & duplicate captions; accept crisp unique judgments
    bad_judgments = [
        {"id": 1, "vui": 8.5, "mo_ta": "Man slips on wet porch step", "caption": "wait for it", "cf": 3},
        {"id": 2, "vui": 9.2, "mo_ta": "Guy launches bottle rocket horizontally into bucket", "caption": "Bucket rocket backfires in yard", "cf": 3, "hook": True},
    ]
    bad_res = e3.validate_and_apply_ai_judgments(events, bad_judgments)
    assert bad_res["stats"]["error_count"] == 1
    assert any("stock_caption_rejected" in err for err in bad_res["stats"]["errors"][0]["errors"])

    # Create 10 events to verify 10/80/10 telemetry
    ten_events = [{"id": i, "nguon": f"s{i}.mp4", "start": 0.0, "end": 6.0, "dai": 6.0, "dong_p95": 40.0 + i, "diem_tieng": 60.0} for i in range(1, 11)]
    scores_vui = [9.1, 7.8, 7.2, 6.8, 6.5, 6.1, 5.8, 5.4, 5.1, 2.5]
    good_judgments = [
        {
            "id": i,
            "vui": scores_vui[i - 1],
            "mo_ta": f"Unique incident number {i} caught outdoors",
            "caption": f"Unexpected yard stunt twist #{i}",
            "cf": 3,
            "hook": (i == 1),
        }
        for i in range(1, 11)
    ]
    good_res = e3.validate_and_apply_ai_judgments(ten_events, good_judgments)
    assert good_res["stats"]["error_count"] == 0
    assert good_res["stats"]["valid_judgments"] == 10
    assert good_res["stats"]["pct_high_ge8"] == 10.0
    assert good_res["stats"]["pct_low_le3"] == 10.0
    assert good_res["events"][0]["diem_ai"] == 91.0
    assert good_res["events"][0]["va_cham_giay"] == good_res["events"][0]["moc_chup"][2]


# ============================================================================
# PART 3 TESTS: Sap xep canh W-Curve & Director QA (D1..D6)
# ============================================================================


def _make_pool(n: int = 24) -> list:
    sources = ["src_alpha.mp4", "src_beta.mp4", "src_gamma.mp4", "src_delta.mp4", "src_epsilon.mp4"]
    pool = []
    for i in range(n):
        vui = 9.2 if i == 0 else (8.8 if i == 1 else (8.2 if i % 6 == 0 else (6.3 + (i % 4) * 0.25)))
        pool.append(
            {
                "id": f"c{i+1:02d}",
                "nguon": sources[i % len(sources)],
                "start": float(i * 15),
                "end": float(i * 15 + 12),
                "dai": 12.0,
                "vui": vui,
                "diem_ai": vui * 10.0,
                "diem_tieng": 72.0,
                "peak_db": -8.0,
                "dong_p95": 50.0,
                "loai_khung": "vien_mo" if (i % 3 == 2) else "full",
                "mo_ta": f"Clip scenario {i} outdoors",
                "caption": f"Wild surprise moment #{i+1}",
                "hook": (i == 0),
                "co": [],
            }
        )
    return pool


def test_deal_episodes_w_curve_and_director_qa():
    pool = _make_pool(24)
    # Add rejection cases: silent, child/animal pc, overlap on same source with lower score
    pool.append({"id": "bad_silent", "nguon": "src_z.mp4", "start": 0.0, "end": 5.0, "dai": 5.0, "vui": 8.0, "diem_ai": 80.0, "diem_tieng": 12.0, "peak_db": -25.0})
    pool.append({"id": "bad_pc", "nguon": "src_z2.mp4", "start": 0.0, "end": 5.0, "dai": 5.0, "vui": 8.0, "diem_ai": 80.0, "diem_tieng": 70.0, "co": ["pc"]})
    pool.append({"id": "dup_weak", "nguon": "src_alpha.mp4", "start": 1.0, "end": 11.0, "dai": 10.0, "vui": 5.5, "diem_ai": 55.0, "diem_tieng": 65.0})

    eps = e3.deal_non_overlapping_episodes(pool, num_episodes=2, target_duration_s=130.0)
    ids_ep1 = {e["id"] for e in eps[0]["events"]}
    ids_ep2 = {e["id"] for e in eps[1]["events"]}
    assert "bad_silent" not in ids_ep1 | ids_ep2
    assert "bad_pc" not in ids_ep1 | ids_ep2
    assert "dup_weak" not in ids_ep1 | ids_ep2
    assert ids_ep1.isdisjoint(ids_ep2)

    # Sequence a single 240s episode with Hook->Payoff lockout & D1..D6 verification
    ep_full = e3.deal_non_overlapping_episodes(_make_pool(24), num_episodes=1, target_duration_s=288.0)[0]["events"]
    seq_res = e3.sequence_w_curve_retention(ep_full, target_duration_s=260.0, wave_cycle_sec=68.0)
    qa = e3.audit_script_invariants(seq_res["body"], hook_event=seq_res["hook"], wave_window_s=95.0, require_audio=True)

    assert qa["dat"] is True, f"Expected D1..D6 pass, got errors: {qa['loi']}"
    assert qa["so_bat_bien_dat"] == 6
    assert qa["thong_ke"]["hook_payoff_ratio"] >= 0.35
    assert qa["thong_ke"]["same_src_adj"] == 0
    assert qa["thong_ke"]["max_vert_run"] <= 3


def test_director_qa_catches_all_intentional_violations():
    base = _make_pool(10)
    hook = base[0]
    # 1. D2 failure: put hook right at position 0 + 4 vertical in a row (D4) + adjacent same source (D5) + duplicate (D1) + pc flag (D6)
    bad_body = [
        dict(hook),  # D2 violation at 0% + D1 duplicate if repeated below
        {**base[1], "nguon": "same.mp4", "loai_khung": "vien_mo"},
        {**base[2], "nguon": "same.mp4", "loai_khung": "vien_mo"},  # D5 violation
        {**base[3], "nguon": "s3.mp4", "loai_khung": "vien_mo"},
        {**base[4], "nguon": "s4.mp4", "loai_khung": "vien_mo"},    # D4: 4 consecutive vertical while base[5..7] wide!
        {**base[5], "loai_khung": "full", "co": ["pc"]},             # D6 safety violation
        {**base[6], "loai_khung": "full"},
        {**base[7], "loai_khung": "full"},
        dict(hook),                                                  # D1 dup id
    ]
    qa = e3.audit_script_invariants(bad_body, hook_event=hook)
    assert qa["dat"] is False
    assert qa["bat_bien"]["D1_zero_duplicate"] is False
    assert qa["bat_bien"]["D2_hook_payoff_separation"] is False
    assert qa["bat_bien"]["D4_aspect_ratio_breathing"] is False
    assert qa["bat_bien"]["D5_source_diversity" if "D5_source_diversity" in qa["bat_bien"] else "D5_source_semantic_diversity"] is False
    assert qa["bat_bien"]["D6_safety_pacing_hygiene"] is False


def test_scenes_context_bridge_and_cli_roundtrip(tmp_path: Path):
    scenes_ctx = {
        "source_video": "E:/raw/comp1.mp4",
        "scenes": [
            {
                "scene_id": 1,
                "file_name": "scene_001.mp4",
                "file_path": "E:/out/scene_001.mp4",
                "start_time": 2.0,
                "duration": 6.5,
                "aspect_ratio": "16:9",
                "has_blur": False,
                "motion_score": 45.0,
                "audio_score": 70.0,
                "temporal_landmarks": {"action_peak_rel_sec": 4.1},
                "same_scene_group": {"is_multi_shot": False, "incident_id": 1, "shot_index": 1},
            }
        ],
    }
    events = e3.load_scenes_context_as_events(scenes_ctx)
    assert len(events) == 1
    assert events[0]["dinh_giay"] == pytest.approx(6.1)
    assert events[0]["loai_khung"] == "full"

    pacing = e3.export_events_to_pacing_scenes(events)
    assert pacing[0]["temporal_landmarks"]["action_peak_rel_sec"] == pytest.approx(4.1)

    ev_file = tmp_path / "events.json"
    seq_file = tmp_path / "seq.json"
    ev_file.write_text(json.dumps({"events": _make_pool(16)}), encoding="utf-8")
    assert e3.main(["sequence", "--events-json", str(ev_file), "--out-json", str(seq_file), "--target-duration", "180"]) == 0
    assert e3.main(["qa-script", "--script-json", str(seq_file)]) == 0


# ============================================================================
# CHANNEL INTEGRATION TESTS: Bonk!, ITV Moments, Animal Whoops
# ============================================================================


def test_channel_profiles_json_contains_valid_3step_policies():
    prof_path = Path(__file__).resolve().parents[1] / "skills" / "visioncut" / "resources" / "channel_profiles.json"
    data = json.loads(prof_path.read_text(encoding="utf-8"))
    channels = data["channels"]

    bonk_p = channels["bonk_funny_moments"]["editorial_3step_policy"]
    itv_p = channels["itv_moments"]["editorial_3step_policy"]
    aw_p = channels["animal_whoops"]["editorial_3step_policy"]

    assert bonk_p["topic_profile"] == "full_scene"
    assert bonk_p["hook_shortlist_count"] == 12
    assert bonk_p["hook_select_count"] == 1
    assert bonk_p["allow_pillarbox_body"] is True
    assert bonk_p["wave_cycle_sec"] == 68.0

    assert itv_p["topic_profile"] == "full_scene"
    assert itv_p["hook_shortlist_count"] == 40
    assert itv_p["hook_select_count"] == 11
    assert itv_p["allow_pillarbox_body"] is False
    assert itv_p["require_audio_gt_20db"] is True

    assert aw_p["topic_profile"] == "full_scene"
    assert aw_p["hook_shortlist_count"] == 15
    assert aw_p["hook_select_count"] == 3
    assert aw_p["playback_speed"] == 1.06
    assert set(aw_p["director_invariants"]) == {"D1", "D2", "D3", "D4", "D5", "D6"}


def test_channel_3step_presets_bonk_itv_animal_whoops_and_cli(tmp_path: Path):
    sources = ["vid_a", "vid_b", "vid_c", "vid_d", "vid_e", "vid_f"]

    # 1) Bonk native fields (canh_id, vid, sl_dur, final_crop_lr, lap_var, score)
    bonk_raw = [
        {
            "canh_id": f"b_{i+1:03d}",
            "vid": sources[i % len(sources)],
            "raw_st": float(i * 15),
            "sl_dur": 8.5 + (i % 4),
            "final_crop_lr": 22.0 if (i % 5 == 0) else 0.0,
            "lap_var": 90.0 + (i % 7) * 20.0,
            "score": 92.0 if i == 0 else (84.0 if i % 8 == 0 else 68.0 + (i % 5) * 2.0),
            "diem_tieng": 65.0,
            "peak_db": -9.0,
            "caption": f"Bonk backyard stunt #{i+1}",
        }
        for i in range(95)
    ]
    bonk_res = c3.apply_channel_3step_sequencing(bonk_raw, "bonk", num_episodes=1)
    bonk_ep = bonk_res["episodes"][0]
    assert len(bonk_ep["hook_shortlist"]) == 12
    assert len(bonk_ep["hooks"]) == 1
    assert bonk_ep["qa"]["dat"] is True, f"Bonk D1..D6 failed: {bonk_ep['qa']['loi']}"
    assert bonk_ep["qa"]["thong_ke"]["max_vert_run"] <= 3
    bonk_ratios = bonk_ep["qa"]["thong_ke"]["hook_payoff_ratios"]
    bonk_ratio_vals = list(bonk_ratios.values()) if isinstance(bonk_ratios, dict) else list(bonk_ratios)
    assert len(bonk_ratio_vals) == 1 and all(r >= 0.35 for r in bonk_ratio_vals)

    # 2) ITV native fields + strict 16:9 gate + Top 40 -> 11 + bridge_hook_ids exemption
    itv_raw = [
        {
            "scene_id": f"itv_{i+1:03d}",
            "yt_id": sources[i % len(sources)],
            "bat_dau": float(i * 18),
            "dur": 9.5 + (i % 4),
            "is_pillar": (i % 6 == 0),  # 1/6 vertical clips must be excluded from strict 16:9 body
            "lap_var": 120.0 + (i % 6) * 15.0,
            "diem_ai": 88.0 if i < 12 else 70.0 + (i % 5) * 2.0,
            "diem_tieng": 68.0,
            "peak_db": -8.0,
            "caption": f"ITV wild street surprise #{i+1}",
        }
        for i in range(110)
    ]
    itv_res = c3.apply_channel_3step_sequencing(itv_raw, "itv", num_episodes=1)
    itv_ep = itv_res["episodes"][0]
    assert len(itv_ep["hook_shortlist"]) == 40
    assert len(itv_ep["hooks"]) == 11
    assert all(x["loai_khung"] == "full" for x in itv_ep["body"])
    assert itv_ep["qa"]["dat"] is True, f"ITV D1..D6 failed: {itv_ep['qa']['loi']}"

    # Verify bridge_hook_ids allows slot #1 warning bridge while other 10 hooks stay past 35%
    first_clip_as_bridge = itv_ep["body"][0]
    qa_bridge = e3.audit_script_invariants(
        itv_ep["body"],
        hook_events=[first_clip_as_bridge] + itv_ep["hooks"][:10],
        wave_window_s=95.0,
        require_audio=True,
        bridge_hook_ids=[first_clip_as_bridge["id"]],
    )
    assert qa_bridge["bat_bien"]["D2_hook_payoff_separation"] is True

    # 3) Animal Whoops native fields (uid, vcode, bat_dau, dur, st.center_lap, v2_crop_pct) + 2-episode 0 reuse
    aw_raw = [
        {
            "uid": f"aw_{i+1:03d}",
            "vcode": sources[i % len(sources)],
            "bat_dau": float(i * 16),
            "dur": 9.0 + (i % 3),
            "v2_crop_pct": 24.0 if (i % 5 == 0) else 0.0,
            "st": {"center_lap": 130.0 + (i % 8) * 18.0},
            "peak_db": -10.0,
            "rms_db": -20.0,
            "diem_ai": 86.0 if i < 6 else 71.0 + (i % 4) * 2.0,
            "caption": f"Animal clumsy leap #{i+1}",
        }
        for i in range(210)
    ]
    aw_ep1_res = c3.apply_channel_3step_sequencing(aw_raw, "aw", num_episodes=1)
    aw_ep1 = aw_ep1_res["episodes"][0]
    assert len(aw_ep1["hook_shortlist"]) == 15
    assert len(aw_ep1["hooks"]) == 3
    assert aw_ep1["est_timeline_sec"] < aw_ep1["total_body_raw_sec"] + 20.5  # 1.06x Optical Flow speedup
    assert aw_ep1["qa"]["dat"] is True, f"AW D1..D6 failed: {aw_ep1['qa']['loi']}"
    aw_ratios = aw_ep1["qa"]["thong_ke"]["hook_payoff_ratios"]
    aw_ratio_vals = list(aw_ratios.values()) if isinstance(aw_ratios, dict) else list(aw_ratios)
    assert len(aw_ratio_vals) == 3 and all(r >= 0.35 for r in aw_ratio_vals)

    aw_ep2_res = c3.apply_channel_3step_sequencing(aw_raw, "animal_whoops", num_episodes=1, used_history=aw_ep1["body"])
    ids_ep1 = {x["id"] for x in aw_ep1["body"]}
    ids_ep2 = {x["id"] for x in aw_ep2_res["episodes"][0]["body"]}
    assert ids_ep1.isdisjoint(ids_ep2)

    # 4) CLI subcommands roundtrip
    aw_ev_json = tmp_path / "aw_events.json"
    aw_plan_json = tmp_path / "aw_plan.json"
    aw_script_json = tmp_path / "aw_script.json"
    aw_ev_json.write_text(json.dumps({"events": aw_raw[:105]}), encoding="utf-8")
    assert c3.main(["profile", "--channel", "aw"]) == 0
    assert c3.main(["plan-episodes", "--channel", "aw", "--events-json", str(aw_ev_json), "--out-json", str(aw_plan_json), "--num-episodes", "1"]) == 0
    saved_plan = json.loads(aw_plan_json.read_text(encoding="utf-8"))
    aw_script_json.write_text(json.dumps(saved_plan["episodes"][0]), encoding="utf-8")
    assert c3.main(["qa-episode", "--channel", "aw", "--script-json", str(aw_script_json)]) == 0


def test_aw_screen_15_and_select_3_hooks_enforces_d2_lockout():
    import aw_build_all_16_episodes as aw_ep

    sources = ["vc1", "vc2", "vc3", "vc4", "vc5", "vc6"]
    # Give early clips (first 25%) artificially highest sharpness; D2 guard must reject them in favor of >= 35%-45%
    ordered_clips = [
        {
            "uid": f"c_{i+1:03d}",
            "vcode": sources[i % len(sources)],
            "bat_dau": float(i * 12),
            "dur": 8.0,
            "v2_crop_pct": 0.0,
            "st": {"center_lap": 300.0 if i < 20 else 150.0 + (i % 5) * 10.0},
            "peak_db": -10.0,
            "rms_db": -21.0,
        }
        for i in range(60)
    ]
    screened_15, selected_3 = aw_ep.screen_15_and_select_3_hooks(ordered_clips)
    assert len(screened_15) == 15
    assert len(selected_3) == 3
    assert all(h["elapsed_frac"] >= 0.35 for h in selected_3)
    qa = e3.audit_script_invariants(ordered_clips, hook_events=selected_3, wave_window_s=95.0, require_audio=False)
    assert qa["bat_bien"]["D2_hook_payoff_separation"] is True


def test_inspect_clips_to_events_real_mp4_probe(tmp_path: Path):
    import subprocess

    clip_path = tmp_path / "bonk.kb99_1.mp4"
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=2.4:size=640x360:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=900:duration=2.4",
        "-af", "volume=5.0",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        str(clip_path),
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not clip_path.exists():
        pytest.skip("ffmpeg lavfi H264/AAC unavailable in test environment")

    events = e3.inspect_clips_to_events([str(clip_path)], max_workers=1)
    assert len(events) == 1
    ev = events[0]
    assert ev["dai"] == pytest.approx(2.4, abs=0.25)
    assert ev["diem_tieng"] > 20.0
    assert ev["peak_db"] > -20.0
    assert ev["loai_khung"] == "full"
    assert len(ev["moc_chup"]) == 4


def test_hw_guard_nvenc_slot_limit_and_cpu_fallback(tmp_path: Path, monkeypatch):
    import hw_guard as hg

    lock_dir = tmp_path / "locks"
    with hg.NvencSlotLease(max_slots=1, wait_timeout_s=0.05, lock_dir=str(lock_dir)) as l1:
        assert l1.acquired is True
        assert l1.slot_index == 0
        # 2nd concurrent waiter with short timeout must NOT deadlock; spills cleanly
        with hg.NvencSlotLease(max_slots=1, wait_timeout_s=0.08, lock_dir=str(lock_dir)) as l2:
            assert l2.acquired is False
            assert l2.slot_index is None

    # After release, slot is immediately reusable
    with hg.NvencSlotLease(max_slots=1, wait_timeout_s=0.05, lock_dir=str(lock_dir)) as l3:
        assert l3.acquired is True

    # Simulate NVENC encoder runtime failure -> automatic fast libx264 CPU spillover
    class _Proc:
        def __init__(self, rc: int, err: bytes = b"") -> None:
            self.returncode = rc
            self.stdout = b""
            self.stderr = err

    calls = []

    def _fake_run(cmd, **_kw):
        calls.append(cmd)
        if "h264_nvenc" in cmd:
            return _Proc(1, b"out of memory / too many sessions")
        return _Proc(0)

    monkeypatch.setattr(hg.subprocess, "run", _fake_run)
    res = hg.run_ffmpeg_encode_safe(
        lambda enc, hw: ["ffmpeg", "-c:v", enc],
        encoder_pref="h264_nvenc",
        max_slots=2,
        wait_timeout_s=0.1,
        lock_dir=str(lock_dir),
    )
    assert res["ok"] is True
    assert res["encoder"] == "libx264"
    assert res["fallback"] is True
    assert len(calls) == 2


def test_single_pass_probe_cache_dual_hash_and_surgeon(tmp_path: Path, monkeypatch):
    import subprocess

    clip_path = tmp_path / "freeze_tail.mp4"
    # 1.2s active moving testsrc + 1.5s frozen tpad stop_mode=clone tail + audible sine
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=1.2:size=640x360:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=700:duration=2.7",
        "-vf", "tpad=stop_mode=clone:stop_duration=1.5",
        "-af", "volume=4.0",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        str(clip_path),
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not clip_path.exists():
        pytest.skip("ffmpeg lavfi H264/AAC unavailable in test environment")

    cache_file = tmp_path / "probe_cache.json"
    events = e3.inspect_clips_to_events([str(clip_path)], max_workers=1, cache_path=str(cache_file))
    assert len(events) == 1
    ev = events[0]
    assert len(ev["phash_goc"]) == 16
    assert len(ev["phash_lat"]) == 16
    assert len(ev["vien_4_beat_pct"]) == 4
    assert "touch_strength" in ev["touchpoint_meta"]
    assert ev["freeze_tail_s"] >= 1.2

    # Dual-hash ledger matches horizontally flipped twin
    ledger = e3.DualHashLedger()
    ledger.add_events(events, episode_tag="ep1")
    flipped_twin = {"id": 99, "nguon": "twin.mp4", "phash_goc": ev["phash_lat"], "phash_lat": ev["phash_goc"]}
    assert ledger.match_event(flipped_twin, max_hamming=6) is not None

    # Moment Surgeon V2 trims trailing freeze card without slicing below min_remaining_s
    scrubbed = e3.scrub_events_fast(events, min_remaining_s=1.0)
    assert scrubbed[0]["dai"] < ev["dai"]
    assert scrubbed[0].get("surgeon_trims")

    # Cache hit skips OpenCV/ffmpeg entirely
    monkeypatch.setattr(e3, "analyze_clip_single_pass", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("cache missed")))
    cached_events = e3.inspect_clips_to_events([str(clip_path)], max_workers=1, cache_path=str(cache_file))
    assert len(cached_events) == 1
    assert cached_events[0]["phash_goc"] == ev["phash_goc"]


def test_before_after_lock_hook_roles_and_vien_zoom_guard():
    # 1. Before->After order preserved in sequencing and caught if violated in QA
    pool = _make_pool(10)
    pool[1]["before_after_id"] = "ba_pair"
    pool[1]["before_after_role"] = "after"
    pool[1]["vui"] = 8.9
    pool[1]["diem_ai"] = 89.0
    pool[2]["before_after_id"] = "ba_pair"
    pool[2]["before_after_role"] = "before"
    pool[2]["vui"] = 7.4
    pool[2]["diem_ai"] = 74.0

    seq = e3.sequence_w_curve_retention(pool, target_duration_s=120.0, duplicate_hook_in_body=True)
    ba_in_body = [x for x in seq["body"] if x.get("before_after_id") == "ba_pair"]
    assert [x["before_after_role"] for x in ba_in_body] == ["before", "after"]

    # Reversing After before Before must fail D5 QA
    qa_bad = e3.audit_script_invariants([ba_in_body[1], ba_in_body[0], pool[4], pool[5]], require_audio=False)
    assert any("before_after_reversed" in msg for msg in qa_bad["loi"])

    # 2. AW 3-hook diverse roles
    hooks = e3.assign_hook_roles([
        {"id": 1, "dai": 8.2, "touchpoint_meta": {"touch_strength": 0.9}},
        {"id": 2, "dai": 3.5, "touchpoint_meta": {"touch_strength": 0.5}},
        {"id": 3, "dai": 5.4, "touchpoint_meta": {"touch_strength": 0.6}},
    ])
    assert {h["hook_vai_tro"] for h in hooks} == {"story_igniter", "kinetic_jab", "cliffhanger_drop"}

    # 3. Validate cat_dau/cat_cuoi + Vien>=14% zoom=1.0 lock
    evs = [
        {"id": 1, "nguon": "a.mp4", "start": 0.0, "end": 8.0, "dai": 8.0, "vien_4_beat_pct": [18.0, 18.0, 18.0, 18.0]},
    ]
    res = e3.validate_and_apply_ai_judgments(
        evs,
        [{
            "id": 1,
            "vui": 8.2,
            "cf": 3,
            "co": ["wm"],
            "mo_ta": "Cat jumps cleanly over fence",
            "caption": "Cat leaps right over tall fence",
            "cat_dau": 0.5,
            "cat_cuoi": 0.5,
            "fx": 0.48,
            "fy": 0.52,
            "zoom": 1.25,
        }],
    )
    assert res["stats"]["error_count"] == 0
    u = res["events"][0]
    assert u["dai"] == pytest.approx(7.0)
    assert u["zoom_ratio_hint"] == pytest.approx(1.0)  # locked by Vien>=14%
    assert u["focus_xy"] == pytest.approx((0.48, 0.52))


def test_temporal_watermark_filter_and_fast_video_audit(tmp_path: Path):
    import subprocess

    # 1. Temporal WM distinguishes persistent corner logo vs changing bottom caption
    frames = []
    texts = ["WAIT FOR IT", "OMG WATCH", "NO WAY"]
    for txt in texts:
        fr = np.zeros((180, 320, 3), dtype=np.uint8)
        cv2.putText(fr, "@BRAND", (215, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
        cv2.putText(fr, txt, (70, 165), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        frames.append(fr)

    wm_res = e3.detect_static_watermark_temporal(frames, [(210, 5, 105, 35), (60, 140, 200, 35)])
    assert wm_res[0]["label"] == "STATIC_WM"
    assert wm_res[0]["is_static_wm"] is True
    assert wm_res[1]["is_static_wm"] is False

    # 2. Fast 1-pass audit catches silence + parses LUFS/TruePeak cleanly
    vid = tmp_path / "audit_sample.mp4"
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=1.6:size=320x180:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=500:duration=1.6",
        "-af", "volume=-6dB",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        str(vid),
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not vid.exists():
        pytest.skip("ffmpeg lavfi H264/AAC unavailable")

    cache_p = tmp_path / "audit_cache.json"
    audit = e3.audit_rendered_video_fast(str(vid), cache_path=str(cache_p))
    assert audit["lufs"] is not None
    assert audit["true_peak_db"] is not None
    assert audit["lra_lu"] is not None
    assert audit["av_drift_s"] <= 0.35
    assert cache_p.exists()
    assert c3.main(["audit-video", "--video", str(vid), "--cache", str(cache_p)]) in (0, 1)


def test_api_grid_scorer_parallel_retry_cross_shard_and_cache(tmp_path: Path, monkeypatch):
    import api_grid_scorer as ags

    events = _make_pool(10)
    # Remove pre-existing fake AI fields so we prove AI judgments overwrite cleanly
    for ev in events:
        ev.pop("vui", None)
        ev.pop("diem_ai", None)

    grid_dir = tmp_path / "grids"
    def _dummy_reader(_vp, _times):
        fr = np.zeros((180, 320, 3), dtype=np.uint8)
        cv2.rectangle(fr, (60, 40), (260, 140), (50, 180, 220), -1)
        return [fr.copy() for _ in range(4)]

    e3.generate_4beat_contact_sheets(events, str(grid_dir), frame_reader=_dummy_reader, dai_min=1.0, sort_by_motion=False)

    calls_by_ids = []

    def _fake_llm(_client, _cfg, prompt, _b64):
        import re

        ids = re.findall(r"- #([^\s:]+):", prompt)
        calls_by_ids.append(ids)
        rows = []
        for eid in ids:
            # First pass for sheet 1 deliberately sends invalid boolean vui=false for c08
            if eid == "c08" and "CORRECTION NEEDED" not in prompt:
                rows.append({
                    "id": "c08",
                    "vui": False,
                    "loai": "hai huoc",
                    "mo_ta": "person trips on step",
                    "caption": "Person trips cleanly on step",
                    "cf": 3,
                    "co": [],
                })
                continue
            rows.append({
                "id": eid,
                "vui": 8.4 if eid in ("c01", "c09") else 6.1,
                "loai": "hai huoc",
                "mo_ta": f"person leaps into pool scene number {eid}",
                "caption": "Dog leaps into blue pool" if eid in ("c01", "c10") else f"Funny jump scene clip {eid}",
                "cf": 3,
                "co": ["dinh"] if eid in ("c01", "c09") else [],
            })
        return "```json\n" + json.dumps(rows) + "\n```"

    res = ags.score_grids_parallel(
        grid_dir=str(grid_dir),
        events=events,
        channel="bonk",
        api_base="https://example.invalid/v1",
        api_key="sk-test-1234567890",
        model="gemini-3.8-flash",
        workers=4,
        call_fn=_fake_llm,
    )
    assert res["model"] == "gemini-3.8-flash"
    assert res["total_shards"] == 2
    assert res["cache_hits"] == 0
    assert res["missing_ids"] == []
    assert res["stats"]["valid_judgments"] == 10
    assert res["stats"]["error_count"] == 0
    # Sheet 1 (8 IDs) + Sheet 2 (2 IDs) + Retry ONLY for ID ['c08'] = 3 total LLM calls!
    assert any(c == ["c08"] for c in calls_by_ids)
    assert len(calls_by_ids) == 3

    # Re-run hits shard cache 100% (0 API calls)
    calls_by_ids.clear()
    res_cached = ags.score_grids_parallel(
        grid_dir=str(grid_dir),
        events=events,
        channel="bonk",
        api_base="https://example.invalid/v1",
        api_key="sk-test-1234567890",
        model="gemini-3.8-flash",
        workers=4,
        call_fn=_fake_llm,
    )
    assert res_cached["cache_hits"] == 2
    assert calls_by_ids == []

    # CLI score-grids roundtrip via monkeypatched _call_chat_completions
    out_scored = tmp_path / "scored.json"
    monkeypatch.setattr(ags, "_call_chat_completions", lambda _c, _g, p, b: _fake_llm(_c, _g, p, b))
    assert c3.main([
        "score-grids",
        "--grid-dir", str(grid_dir),
        "--out-json", str(out_scored),
        "--channel", "bonk",
        "--api-base", "https://example.invalid/v1",
        "--api-key", "sk-test-1234567890",
        "--model", "gemini-3.8-flash",
    ]) == 0
    assert out_scored.exists()


def test_all_3_channels_gemini_38_flash_pipeline_and_profiles(tmp_path: Path):
    import re
    import api_grid_scorer as ags
    import channel_3step_presets as c3
    import aw_build_all_16_episodes as aw_ep

    prof_path = SCRIPTS_DIR.parent / "resources" / "channel_profiles.json"
    profiles = json.loads(prof_path.read_text(encoding="utf-8"))
    prompts_seen = {}

    for ch_key in ("bonk_funny_moments", "itv_moments", "animal_whoops"):
        p_cfg = profiles["channels"][ch_key]["editorial_3step_policy"]
        assert p_cfg["ai_vision_scorer"]["model"] == "gemini-3.8-flash"
        assert p_cfg["ai_vision_scorer"]["workers"] == 16
        c_cfg = c3.get_channel_3step_config(ch_key)
        assert c_cfg["ai_model"] == "gemini-3.8-flash"
        assert c_cfg["ai_workers"] == 16
        pr = ags.build_grid_scoring_prompt([{"id": "x1", "dai": 6.0, "dong_p95": 42, "diem_tieng": 60, "loai_khung": "full"}], channel=ch_key)
        prompts_seen[ch_key] = pr
        assert c_cfg["ai_topic"] in pr
        assert "CHANNEL RULES:" in pr

    assert prompts_seen["bonk_funny_moments"] != prompts_seen["itv_moments"]
    assert prompts_seen["itv_moments"] != prompts_seen["animal_whoops"]

    # Build a diverse 26-scene multi-source pool (~187s) with 1 bad safety clip ("s26")
    sources = ["srcA.mp4", "srcB.mp4", "srcC.mp4", "srcD.mp4"]
    base_events = []
    for idx in range(1, 27):
        base_events.append({
            "id": f"s{idx:02d}",
            "nguon": sources[(idx - 1) % 4],
            "start": float(idx * 10),
            "end": float(idx * 10 + 7.2),
            "dai": 7.2,
            "dong_p95": 32.0 + idx * 1.5,
            "diem_tieng": 64.0,
            "peak_db": -11.0,
            "lap_var": 120.0 + idx,
            "loai_khung": "full",
            "dinh_giay": float(idx * 10 + 4.4),
        })

    def _fake_reader(_vpath, moc):
        return [np.full((180, 320, 3), 90, dtype=np.uint8) for _ in moc]

    def _channel_llm(_client, _cfg, prompt, _b64):
        eids = re.findall(r"- #(s\d+):", prompt)
        rows = []
        for eid in eids:
            is_bad = eid == "s26"
            rows.append({
                "id": eid,
                "vui": 2.0 if is_bad else (8.7 if eid in ("s01", "s05", "s09", "s12") else 6.4),
                "loai": "thu cung" if "animal" in prompt.lower() else "hai huoc",
                "mo_ta": f"pet or person reaction clip {eid}",
                "caption": f"Unique funny moment clip {eid}",
                "cf": 3,
                "co": ["pc"] if is_bad else (["dinh"] if eid in ("s01", "s05") else []),
            })
        return json.dumps(rows)

    expected_hooks = {"bonk": 1, "itv": 11, "animal_whoops": 3}
    for alias, hook_target in expected_hooks.items():
        ch_dir = tmp_path / f"run_{alias}"
        res = c3.run_channel_3step_pipeline(
            channel=alias,
            out_dir=ch_dir,
            events=base_events,
            num_episodes=1,
            score_ai=True,
            model="gemini-3.8-flash",
            workers=4,
            api_base="https://example.invalid/v1",
            api_key="sk-test-channel-1234",
            frame_reader=_fake_reader,
            call_fn=_channel_llm,
        )
        assert res["ai"]["model"] == "gemini-3.8-flash"
        assert res["ai"]["rejected_count"] >= 1
        ep0 = res["plan"]["episodes"][0]
        # Safety clip s26 ("pc") must never enter hooks or body
        assert all(x["id"] != "s26" for x in ep0["hooks"])
        assert all(x["id"] != "s26" for x in ep0["body"])
        assert len(ep0["hooks"]) == hook_target
        assert Path(res["paths"]["plan_json"]).exists()
        assert Path(res["paths"]["events_json"]).exists()

    # Animal Whoops screen_15_and_select_3_hooks also skips AI-flagged 'pc' clips
    aw_test_pool = [dict(e, dur=e["dai"], diem_ai=80.0, co=(["pc"] if i == 24 else [])) for i, e in enumerate(base_events)]
    _, aw_hooks = aw_ep.screen_15_and_select_3_hooks(aw_test_pool)
    assert len(aw_hooks) == 3
    assert all(h["id"] != "s25" for h in aw_hooks)

    # CLI run-3step --skip-ai offline smoke test
    cli_ev = tmp_path / "cli_events.json"
    cli_ev.write_text(json.dumps({"events": base_events[:10]}), encoding="utf-8")
    cli_out = tmp_path / "cli_out_bonk"
    assert c3.main([
        "run-3step",
        "--channel", "bonk",
        "--events-json", str(cli_ev),
        "--out-dir", str(cli_out),
        "--skip-ai",
    ]) == 0
    assert (cli_out / "plan_3step.json").exists()


def test_risa_go_channel_3step_and_prproj_builder(tmp_path: Path):
    import re
    import api_grid_scorer as ags
    import channel_3step_presets as c3
    import risa_build_episodes as rb

    prof_path = SCRIPTS_DIR.parent / "resources" / "channel_profiles.json"
    profiles = json.loads(prof_path.read_text(encoding="utf-8"))
    r_prof = profiles["channels"]["risa_go"]
    assert r_prof["fps"] == 30.0
    assert r_prof["v3_adjustment_layer_params"]["lumetri"]["instance_name"] == "lut @1 bao ve mat"
    assert r_prof["v4_logo_params"]["Scale"] == 12.0
    assert r_prof["editorial_3step_policy"]["ai_vision_scorer"]["model"] == "gemini-3.8-flash"
    assert r_prof["editorial_3step_policy"]["hook_select_count"] == 0

    cfg = c3.get_channel_3step_config("risa")
    assert cfg["channel_key"] == "risa_go"
    assert cfg["fps"] == 30.0
    assert cfg["target_body_sec"] == 610.0
    assert cfg["hook_select_count"] == 0
    assert cfg["hook_lockout_frac"] == 0.0

    pr = ags.build_grid_scoring_prompt(
        [{"id": "r1", "dai": 6.5, "dong_p95": 45, "diem_tieng": 65, "loai_khung": "vien_mo"}],
        channel="risa_go",
    )
    assert "Risa Go Rules" in pr
    assert cfg["ai_topic"] in pr

    # 3-step pipeline for Risa Go (direct cold-open W-Curve without duplicate intro hooks)
    sources = ["rsrcA.mp4", "rsrcB.mp4", "rsrcC.mp4", "rsrcD.mp4"]
    pool = []
    for idx in range(1, 21):
        is_pill = idx % 3 == 0
        pool.append({
            "id": f"r{idx:02d}",
            "nguon": sources[(idx - 1) % 4],
            "start": float(idx * 15),
            "end": float(idx * 15 + 7.5),
            "dai": 7.5,
            "dong_p95": 35.0 + idx,
            "diem_tieng": 62.0,
            "peak_db": -11.5,
            "lap_var": 110.0 + idx,
            "loai_khung": "vien_mo" if is_pill else "full",
            "vien_max_pct": 60.0 if is_pill else 0.0,
            "crop_lr_pct": 30.0 if is_pill else 0.0,
            "dinh_giay": float(idx * 15 + 4.8),
        })

    def _fake_reader(_vpath, moc):
        return [np.full((180, 320, 3), 95, dtype=np.uint8) for _ in moc]

    def _fake_risa_llm(_client, _cfg, prompt, _b64):
        eids = re.findall(r"- #(r\d+):", prompt)
        rows = []
        for eid in eids:
            is_bad = eid == "r20"
            rows.append({
                "id": eid,
                "vui": 2.0 if is_bad else (8.5 if eid in ("r01", "r05", "r09") else 6.6),
                "loai": "hai huoc",
                "mo_ta": f"latin comedy reaction prank clip {eid}",
                "caption": f"Funny Latin prank clip {eid}",
                "cf": 3,
                "co": ["pc"] if is_bad else [],
            })
        return json.dumps(rows)

    res = c3.run_channel_3step_pipeline(
        channel="risa_go",
        out_dir=tmp_path / "risa_3step",
        events=pool,
        num_episodes=1,
        score_ai=True,
        model="gemini-3.8-flash",
        workers=4,
        api_base="https://example.invalid/v1",
        api_key="sk-test-risa-1234",
        frame_reader=_fake_reader,
        call_fn=_fake_risa_llm,
    )
    ep0 = res["plan"]["episodes"][0]
    assert ep0["hooks"] == []
    assert ep0["qa"]["bat_bien"]["D2_hook_payoff_separation"] is True
    assert ep0["qa"]["dat"] is True, f"Risa D1..D6 failed: {ep0['qa']['loi']}"
    assert all(c["id"] != "r20" for c in ep0["body"])

    # If reference donor kb1-4.prproj exists, verify clean 30fps V1..V4 + A1 .prproj build into tmp_path
    donor = Path(rb.DEFAULT_DONOR_PRPROJ)
    if donor.exists():
        rep_src = rb.audit_risa_workspace(donor.parent)
        assert len(rep_src["sequences"]) >= 3
        test_prp = tmp_path / "risa_unit_built.prproj"
        build_res = rb.build_risa_prproj_from_plan(
            [{"sequence_name": "risa_u1", "clips": ep0["body"][:8]}],
            out_prproj_path=test_prp,
            donor_prproj_path=donor,
        )
        assert test_prp.exists()
        assert build_res["episodes"][0]["v3_adjustment_layer"] is True
        assert build_res["episodes"][0]["v4_logo_risa"] is True
        rep_out = rb.audit_risa_workspace(tmp_path)
        assert len(rep_out["sequences"]) == 1
        seq_rep = rep_out["sequences"][0]
        assert seq_rep["sequence"] == "risa_u1"
        assert seq_rep["v_tracks"]["V1"] == 8
        assert seq_rep["v_tracks"]["V2"] >= 1  # pillarboxed clip(s) auto-get dual-layer Crop on V2
        assert seq_rep["a_tracks"]["A1"] == 8
        assert seq_rep["compliant_v3_v4"] is True


def test_itv_dense_hook_climax_window_and_diversity_engine(tmp_path: Path):
    """Verify 24fps dense burst slicing, edge-bleed immunity, diversity cap, and IH1..IH7 QA."""
    import itv_intro_hook_engine as ihe

    fps = 24.0
    # 1. Build synthetic 6s clip: calm setup (0.5..2.0s), transition bleed at frame 0-1, huge climax burst at 3.2..3.9s
    frames: list = []
    rng = np.random.default_rng(42)
    for fi in range(144):
        fr = np.full((90, 160, 3), 110, dtype=np.uint8)
        if fi == 0:
            # Cut transition bleed on frame 0 must NOT hijack climax peak
            fr[:] = 240
        elif 75 <= fi <= 94:
            # Explosive motion across core + outer ring (3.12..3.92s)
            fr[8:82, 10:150] = rng.integers(10, 245, size=(74, 140, 3), dtype=np.uint8)
        else:
            # Gentle setup panning
            shift = fi % 12
            fr[30:55, 60 + shift : 80 + shift] = (40, 180, 220)
        frames.append(fr)

    aud_env = [0.02] * 120
    for ai in range(62, 80):
        aud_env[ai] = 0.55  # bang coinciding with visual burst ~3.2..3.9s

    sig = e3.compute_dense_hook_signals_from_arrays(frames, aud_rms_env=aud_env, hop_s=0.05, fps=fps, trim_edge_frames=3)
    assert 2.9 <= sig["roll_05s_peak_sec"] <= 4.1
    assert sig["hook_burst_mad"] >= 15.0
    assert sig["dark_ratio"] < 0.2

    # Montage & micro_hit windows must lock around the 3.12..3.92s burst (not frame 0 bleed)
    win_mon = e3.find_best_hook_window(sig, role="montage", target_dur=1.0)
    assert win_mon["in_sec"] >= 2.2 and win_mon["out_sec"] <= 4.5
    assert win_mon["hits_peak"] is True
    assert win_mon["seg_mad_mean"] >= 12.0

    # Cold open must keep Part A calmer setup and place Part B right over climax
    win_cold = e3.find_best_hook_window(sig, role="cold_open", part_a_dur=1.4, part_b_dur=1.7)
    assert abs((win_cold["split_sec"] - win_cold["in_sec"]) - 1.4) <= 0.15
    assert win_cold["part_b_mad"] > win_cold["part_a_mad"] * 1.2
    assert win_cold["hits_peak"] is True

    # Pitch-dark static clip must trigger dark_ratio >= 0.65 and low hook_burst_mad
    dark_frames = [np.full((90, 160, 3), 10, dtype=np.uint8) for _ in range(72)]
    sig_dark = e3.compute_dense_hook_signals_from_arrays(dark_frames, fps=fps)
    assert sig_dark["dark_ratio"] >= 0.9
    assert sig_dark["hook_burst_mad"] < 1.0

    # 2. Diversity & static/dark rejection in ITV shortlist_and_select_hooks
    pool = []
    # 6 slow/dark high-AI excavator traps that MUST be demoted behind dynamic diverse clips
    for i in range(6):
        pool.append({
            "id": 900 + i,
            "yt_id": f"src_trap_{i}",
            "start": 0.0,
            "end": 8.0,
            "dai": 8.0,
            "diem_ai": 88.0,
            "diem_tieng": 65.0,
            "peak_db": -8.0,
            "lap_var": 55.0,
            "loai_khung": "full",
            "mo_ta": "Heavy excavator sitting still in mud pit",
            "hook_burst_mad": 1.4,
            "dark_ratio": 0.72 if i < 2 else 0.1,
            "mean_luma": 25.0 if i < 2 else 110.0,
            "subject_cluster": "heavy_machinery",
        })
    clusters = ["vehicle", "water_pool", "home_furniture", "sports_gym", "stairs_ladder", "bike_skate"]
    for i in range(15):
        cl = clusters[i % len(clusters)]
        pool.append({
            "id": i + 1,
            "yt_id": f"src_{i}",
            "start": 0.0,
            "end": 6.5,
            "dai": 6.5,
            "diem_ai": 76.0 + (i % 5),
            "diem_tieng": 72.0,
            "peak_db": -6.0,
            "lap_var": 140.0,
            "loai_khung": "full",
            "mo_ta": f"Dramatic {cl} stunt crash #{i}",
            "hook_burst_mad": 16.0 + i * 0.4,
            "dark_ratio": 0.05,
            "mean_luma": 130.0,
            "camera_approach_score": 0.92 if i == 14 else 0.3,
            "hook_role": "camera_hit" if i == 14 else ("cold_open" if i == 13 else "montage"),
            "subject_cluster": cl,
        })

    _, hooks = c3.shortlist_and_select_hooks(pool, "itv_moments")
    assert len(hooks) == 11
    # None of the static/dark traps (id >= 900) should displace dynamic clean clips
    assert all(int(h["id"]) < 900 for h in hooks)
    # Role-aware endpoints: camera_hit (#15) at finale [-1], cold_open (#14) at index 0
    assert int(hooks[-1]["id"]) == 15
    assert int(hooks[0]["id"]) == 14

    # 3. Validate IH1..IH7 audit catches both compliant plan and intentional static/monotony regressions
    grid, _, _ = ihe.build_slot_grid_from_vo()
    sigs_map = {}
    cands_real = []
    for i in range(11):
        cname = f"itv.kb999.{i + 3}.mp4"
        ev = {
            "id": i + 3,
            "u_slot": i + 3,
            "clip_name": cname,
            "yt_id": f"src_{i}",
            "dai": 6.0,
            "diem_ai": 80.0,
            "diem_tieng": 70.0,
            "peak_db": -7.0,
            "lap_var": 130.0,
            "loai_khung": "full",
            "hook_burst_mad": 16.0,
            "dark_ratio": 0.05,
            "mean_luma": 125.0,
            "camera_approach_score": 0.9 if i == 10 else 0.3,
            "subject_cluster": clusters[i % len(clusters)],
            "diem_cuoi": 82.0,
        }
        cands_real.append(ev)
        sigs_map[cname] = dict(sig)

    _, h11, s13 = ihe.select_and_slice_intro_hooks(cands_real, sigs_map, grid)
    qa_ok = ihe.audit_intro_plan_invariants(s13, h11)
    assert qa_ok["passed"] is True, f"Expected IH1..IH7 pass, got errors: {qa_ok['errors']}"

    # Inject intentional monotony + static trap violation
    bad_hooks = [dict(h, subject_cluster="heavy_machinery") for h in h11]
    bad_slots = [dict(sl) for sl in s13]
    bad_slots[5] = dict(bad_slots[5], slice_stats={**bad_slots[5]["slice_stats"], "seg_mad_mean": 1.2, "hits_roll_pk": False})
    bad_slots[6] = dict(bad_slots[6], slice_stats={**bad_slots[6]["slice_stats"], "seg_mad_mean": 1.0, "hits_roll_pk": False})
    qa_bad = ihe.audit_intro_plan_invariants(bad_slots, bad_hooks)
    assert qa_bad["passed"] is False
    assert qa_bad["checks"]["IH3_motion_energy_floor"] is False
    assert qa_bad["checks"]["IH4_subject_diversity"] is False
