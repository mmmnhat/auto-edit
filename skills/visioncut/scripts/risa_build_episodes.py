"""Risa Go Editorial Pipeline, Workspace Auditor & Premiere Pro 30fps Builder (D:\\risa).

Learns and enforces Risa Go channel specifications verified from D:\\risa\\kb1-4\\VIDEO\\kb1-4.prproj:
  - Sequence: 1920x1080 @ 30.0 fps (timebase = 8467200000 ticks/frame), ~10 minutes (~600..625s/ep).
  - Track V1: Primary clean 16:9 clips (DefaultMotion=true) OR Background Blur Base
              (Motion Scale=500% + Gaussian Blur [bg blur] Amount=3, Thickness=3) for pillarboxed clips.
  - Track V2: Foreground Cropped Center (AE.ADBE AECrop Left=Right=crop_lr_pct) for dual-layer pillarboxed clips.
  - Track V3: Full-Timeline Adjustment Layer (0..End) with Lumetri [lut @1 bao ve mat] + AE.ADBE_Noise_FX.
  - Track V4: Full-Timeline Top-Right Logo (E:\\Video Asset\\Risa\\logo risa.png, Pos=1820,100, Scale=12%).
  - Track A1: 1:1 Original Camera Audio (>20dB, peak_db > -20 dB; Zero SFX, Zero BGM, Zero VO).
  - Direct W-Curve Opener (0 separate Intro Hook teaser clips; hook_select_count = 0).
"""

from __future__ import annotations

import argparse
import copy
import gzip
import json
import os
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import bonk_project_tool_engine as bpe
import channel_3step_presets as c3
import editorial_3step_engine as e3

TICKS_PER_SEC = 254016000000
TICKS_PER_FRAME_30 = 8467200000  # 254016000000 / 30.0 fps

DEFAULT_DONOR_PRPROJ = r"D:\risa\kb1-4\VIDEO\kb1-4.prproj"
DEFAULT_RISA_LOGO = r"E:\Video Asset\Risa\logo risa.png"


def sec_to_ticks_30(sec: float) -> int:
    """Convert seconds to exact 30.0 fps Premiere ticks."""
    frames = max(0, int(round(float(sec) * 30.0)))
    return frames * TICKS_PER_FRAME_30


def is_premiere_running() -> bool:
    """Return True if Adobe Premiere Pro.exe is currently running on Windows."""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Adobe Premiere Pro.exe"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        return "Adobe Premiere Pro.exe" in out
    except Exception:
        return False


def _resolve_xml(ref_el: Optional[ET.Element], by_id: Dict[str, ET.Element], by_uid: Dict[str, ET.Element]) -> Optional[ET.Element]:
    if ref_el is None:
        return None
    ref = ref_el.attrib.get("ObjectRef") or ref_el.attrib.get("ObjectURef")
    if not ref:
        return None
    el = by_id.get(ref)
    return el if el is not None else by_uid.get(ref)


def load_risa_sources_as_events(input_dir: str | Path, workers: int = 4, cache_path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    """Load *_doan.json + Premiere clips OR raw .mp4 folder into normalized Risa Go 3-Step events."""
    root_dir = Path(input_dir)
    if not root_dir.exists():
        raise FileNotFoundError(f"Input directory not found: {root_dir}")

    doan_files = sorted(root_dir.glob("*_doan.json"))
    events: List[Dict[str, Any]] = []

    if doan_files:
        for dfile in doan_files:
            stem = dfile.name.replace("_doan.json", "")
            clips_dir = root_dir / f"{stem}_Premiere" / "clips"
            raw = json.loads(dfile.read_text(encoding="utf-8"))
            for idx, item in enumerate(raw.get("doan") or [], start=1):
                ng = item.get("nguon") if isinstance(item.get("nguon"), dict) else {}
                fname = str(item.get("file") or "")
                clip_p = clips_dir / fname
                st = float(ng.get("bat_dau") if ng.get("bat_dau") is not None else item.get("bat_dau") or 0.0)
                dai = float(item.get("dai") or max(0.0, float(item.get("het") or 0.0) - float(item.get("bat_dau") or 0.0)))
                et = float(ng.get("ket_thuc") if ng.get("ket_thuc") is not None else st + dai)
                src_name = Path(str(ng.get("file") or stem)).name
                score_val = float(ng.get("diem") or item.get("diem") or 70.0)
                crop_pct = float(item.get("crop_lr_pct") or ng.get("crop_lr_pct") or 0.0)

                ev: Dict[str, Any] = {
                    "id": f"{stem[:4]}_{idx:03d}",
                    "nguon": src_name,
                    "path": str(clip_p) if clip_p.exists() else fname,
                    "start": round(st, 3),
                    "end": round(et, 3),
                    "dai": round(dai, 3),
                    "dinh_giay": float(ng.get("dinh_giay") or ng.get("va_cham_giay") or (st + 0.62 * dai)),
                    "mo_ta": str(ng.get("mo_ta_en") or ng.get("mo_ta") or ""),
                    "loai": str(ng.get("loai") or "hai huoc"),
                    "diem_ai": score_val,
                    "vui": round(score_val / 10.0, 2),
                    "ty_le_thoai": float(ng.get("ty_le_thoai") or 0.1),
                    "crop_lr_pct": crop_pct,
                    "vien_max_pct": crop_pct * 2.0 if crop_pct > 0 else 0.0,
                    "diem_tieng": 55.0,
                    "peak_db": -12.0,
                }
                events.append(ev)

        existing_paths = [e["path"] for e in events if e.get("path") and Path(e["path"]).exists()]
        if existing_paths:
            cpath = str(cache_path or (root_dir / "_risa_probe_cache.json"))
            probed = e3.inspect_clips_to_events(existing_paths, max_workers=workers, cache_path=cpath)
            by_path = {os.path.normcase(os.path.abspath(p["path"])): p for p in probed}
            for ev in events:
                kp = os.path.normcase(os.path.abspath(ev["path"]))
                pr = by_path.get(kp)
                if not pr:
                    continue
                for kf in ("dong_p95", "diem_tieng", "peak_db", "rms_db", "lap_var", "vien_max_pct", "vien_4_beat_pct", "loai_khung", "phash_anchors", "w", "h", "fps"):
                    if kf in pr:
                        ev[kf] = pr[kf]
                if not ev.get("crop_lr_pct") and float(pr.get("vien_max_pct") or 0.0) >= 15.0:
                    ev["crop_lr_pct"] = round(min(36.0, float(pr["vien_max_pct"]) / 2.0), 1)
    else:
        mp4s = sorted(str(p) for p in root_dir.glob("*.mp4") if not p.name.endswith(".orig.mp4"))
        cpath = str(cache_path or (root_dir / "_risa_probe_cache.json"))
        events = e3.inspect_clips_to_events(mp4s, max_workers=workers, cache_path=cpath)
        for ev in events:
            if float(ev.get("vien_max_pct") or 0.0) >= 15.0 and not ev.get("crop_lr_pct"):
                ev["crop_lr_pct"] = round(min(36.0, float(ev["vien_max_pct"]) / 2.0), 1)

    return c3.prepare_channel_events(events, "risa_go")


def audit_risa_workspace(project_dir: str | Path) -> Dict[str, Any]:
    """Read-only quality audit of a Risa Go project folder (kb*.prproj + *_doan.json)."""
    pdir = Path(project_dir)
    prprojs = sorted(pdir.glob("*.prproj"))
    seq_reports: List[Dict[str, Any]] = []

    for prp in prprojs:
        with gzip.open(prp, "rb") as f:
            root = ET.fromstring(f.read())
        by_id = {el.attrib["ObjectID"]: el for el in root.iter() if "ObjectID" in el.attrib}
        by_uid = {el.attrib["ObjectUID"]: el for el in root.iter() if "ObjectUID" in el.attrib}

        for seq in root.findall(".//Sequence"):
            suid = seq.attrib.get("ObjectUID")
            sname = seq.findtext("Name")
            if not suid or not sname:
                continue
            v_tracks: Dict[str, int] = {}
            has_adj = False
            has_risa_logo = False
            a_tracks: Dict[str, int] = {}

            tgs_el = seq.find("TrackGroups")
            for tg_entry in (list(tgs_el) if tgs_el is not None else []):
                tg = _resolve_xml(tg_entry.find("Second"), by_id, by_uid)
                if tg is None:
                    continue
                is_vid = "VideoTrackGroup" in tg.tag
                for tr_i, tr_ref in enumerate(tg.findall(".//Tracks/Track"), start=1):
                    tr = _resolve_xml(tr_ref, by_id, by_uid)
                    if tr is None:
                        continue
                    ti_refs = tr.findall(".//ClipItems/TrackItems/TrackItem")
                    lbl = f"{'V' if is_vid else 'A'}{tr_i}"
                    if is_vid:
                        v_tracks[lbl] = len(ti_refs)
                        for tir in ti_refs:
                            ti = _resolve_xml(tir, by_id, by_uid)
                            sc = _resolve_xml(ti.find("ClipTrackItem/SubClip") if ti is not None else None, by_id, by_uid)
                            nm = (sc.findtext("Name") if sc is not None else "") or ""
                            if "Adjustment Layer" in nm:
                                has_adj = True
                            if "logo risa" in nm.lower():
                                has_risa_logo = True
                    else:
                        a_tracks[lbl] = len(ti_refs)

            seq_reports.append({
                "prproj": prp.name,
                "sequence": sname,
                "v_tracks": v_tracks,
                "a_tracks": a_tracks,
                "has_v3_adjustment_lut_noise": has_adj,
                "has_v4_logo_risa": has_risa_logo,
                "compliant_v3_v4": bool(has_adj and has_risa_logo),
            })

    doan_reports: List[Dict[str, Any]] = []
    for dfile in sorted(pdir.glob("*_doan.json")):
        data = json.loads(dfile.read_text(encoding="utf-8"))
        doan = data.get("doan") or []
        src_counts: Dict[str, int] = {}
        tot_dur = 0.0
        for d in doan:
            tot_dur += float(d.get("dai") or 0.0)
            src = Path(str((d.get("nguon") or {}).get("file") or "")).name
            if src:
                src_counts[src] = src_counts.get(src, 0) + 1
        max_share = round(max(src_counts.values()) / max(1, len(doan)), 3) if src_counts else 0.0
        doan_reports.append({
            "file": dfile.name,
            "clips": len(doan),
            "duration_s": round(tot_dur, 1),
            "duration_min": round(tot_dur / 60.0, 2),
            "max_source_share": max_share,
            "source_overconcentrated_gt47pct": max_share > 0.47,
            "bgm_mixed": bool(data.get("bgm_mixed")),
            "co_sfx": sum(1 for d in doan if d.get("co_sfx")),
        })

    return {
        "project_dir": str(pdir),
        "premiere_running": is_premiere_running(),
        "sequences": seq_reports,
        "doan_files": doan_reports,
    }


def _find_risa_donor_templates(by_id: Dict[str, ET.Element], by_uid: Dict[str, ET.Element], root: ET.Element) -> Dict[str, Any]:
    """Locate canonical V1 clean, V1 bg blur, V2 Crop, V3 AdjLayer, V4 Logo, A1, and MasterClip/CPI templates in donor."""
    seqs = [s for s in root.findall(".//Sequence") if "ObjectUID" in s.attrib and s.find("Name") is not None and s.find("TrackGroups") is not None]
    if not seqs:
        raise ValueError("Donor .prproj contains no valid Sequence")

    def _seq_info(seq_el: ET.Element) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "seq": seq_el,
            "v1_clean_ti": None,
            "v1_bgblur_ti": None,
            "v2_crop_ti": None,
            "v3_adj_ti": None,
            "v3_adj_mc_uid": None,
            "v4_logo_ti": None,
            "v4_logo_mc_uid": None,
            "a1_ti": None,
            "mp4_mc_uid": None,
            "mp4_cpi_uid": None,
        }
        tgs_el = seq_el.find("TrackGroups")
        for tg_entry in (list(tgs_el) if tgs_el is not None else []):
            tg = _resolve_xml(tg_entry.find("Second"), by_id, by_uid)
            if tg is None:
                continue
            is_vid = "VideoTrackGroup" in tg.tag
            trs = tg.findall(".//Tracks/Track")
            for tr_i, tr_ref in enumerate(trs, start=1):
                tr = _resolve_xml(tr_ref, by_id, by_uid)
                if tr is None:
                    continue
                for ti_ref in tr.findall(".//ClipItems/TrackItems/TrackItem"):
                    ti_oid = ti_ref.attrib.get("ObjectRef")
                    ti = by_id.get(ti_oid) if ti_oid else None
                    if ti is None:
                        continue
                    cti = ti.find("ClipTrackItem")
                    sc = _resolve_xml(cti.find("SubClip") if cti is not None else None, by_id, by_uid)
                    mc_uid = sc.find("MasterClip").attrib.get("ObjectURef") if (sc is not None and sc.find("MasterClip") is not None) else None
                    sc_name = (sc.findtext("Name") or "") if sc is not None else ""
                    chain = _resolve_xml(cti.find("ComponentOwner/Components") if cti is not None else None, by_id, by_uid)
                    if is_vid:
                        if tr_i == 1:
                            comps = chain.findall(".//Component") if chain is not None else []
                            if not comps and info["v1_clean_ti"] is None and sc_name.lower().endswith(".mp4"):
                                info["v1_clean_ti"] = ti_oid
                                info["mp4_mc_uid"] = mc_uid
                            for cref in comps:
                                cel = _resolve_xml(cref, by_id, by_uid) if "ObjectRef" in cref.attrib else cref
                                if cel is not None and (cel.findtext(".//InstanceName") or "") == "bg blur":
                                    info["v1_bgblur_ti"] = ti_oid
                        elif tr_i == 2 and info["v2_crop_ti"] is None:
                            info["v2_crop_ti"] = ti_oid
                        elif tr_i == 3 and "Adjustment Layer" in sc_name and info["v3_adj_ti"] is None:
                            info["v3_adj_ti"] = ti_oid
                            info["v3_adj_mc_uid"] = mc_uid
                        elif tr_i == 4 and "logo" in sc_name.lower() and info["v4_logo_ti"] is None:
                            info["v4_logo_ti"] = ti_oid
                            info["v4_logo_mc_uid"] = mc_uid
                    else:
                        if tr_i == 1 and info["a1_ti"] is None:
                            info["a1_ti"] = ti_oid
        return info

    infos = [_seq_info(s) for s in seqs]
    best = max(
        infos,
        key=lambda d: (
            1 if d["v3_adj_ti"] else 0,
            1 if d["v4_logo_ti"] else 0,
            1 if d["v1_bgblur_ti"] else 0,
            1 if d["v2_crop_ti"] else 0,
            1 if d["v1_clean_ti"] else 0,
        ),
    )
    if best["mp4_mc_uid"]:
        for cpi in root.findall(".//ClipProjectItem"):
            mc_ref = cpi.find(".//MasterClip")
            if mc_ref is not None and mc_ref.attrib.get("ObjectURef") == best["mp4_mc_uid"]:
                best["mp4_cpi_uid"] = cpi.attrib.get("ObjectUID")
                break
    return best


def _set_aecrop_lr(ti_el: ET.Element, dst_by_id: Dict[str, ET.Element], crop_lr_pct: float) -> None:
    """Set Crop Left & Crop Right on cloned AE.ADBE AECrop VideoClipTrackItem."""
    comp_ref = ti_el.find(".//ComponentOwner/Components")
    if comp_ref is None or comp_ref.attrib.get("ObjectRef") not in dst_by_id:
        return
    chain = dst_by_id[comp_ref.attrib["ObjectRef"]]
    for cref in chain.findall(".//Component"):
        cel = dst_by_id.get(cref.attrib.get("ObjectRef", ""))
        if cel is None:
            continue
        if "Crop" in (cel.findtext("MatchName") or cel.findtext(".//MatchName") or ""):
            for pref in cel.findall(".//Param"):
                pel = dst_by_id.get(pref.attrib.get("ObjectRef", ""))
                if pel is None:
                    continue
                pname = pel.findtext("Name") or pel.findtext(".//Name") or ""
                if pname in ("Crop Left", "Left", "Crop Right", "Right"):
                    bpe._set_scalar_param(pel, float(crop_lr_pct))


def _set_v4_logo_motion(ti_el: ET.Element, dst_by_id: Dict[str, ET.Element], scale_pct: float = 12.0, pos_xy: str = "0.94791668653488159:0.092592589557170868") -> None:
    """Ensure Risa Go Top-Right logo Motion Scale and Position are intact."""
    comp_ref = ti_el.find(".//ComponentOwner/Components")
    if comp_ref is None or comp_ref.attrib.get("ObjectRef") not in dst_by_id:
        return
    chain = dst_by_id[comp_ref.attrib["ObjectRef"]]
    for cref in chain.findall(".//Component"):
        cel = dst_by_id.get(cref.attrib.get("ObjectRef", ""))
        if cel is None:
            continue
        if "ADBE Motion" in (cel.findtext("MatchName") or ""):
            for pref in cel.findall(".//Param"):
                pel = dst_by_id.get(pref.attrib.get("ObjectRef", ""))
                if pel is None:
                    continue
                pname = pel.findtext("Name") or ""
                if pname == "Scale":
                    bpe._set_scalar_param(pel, float(scale_pct))
                elif pname == "Position":
                    skf = pel.find("StartKeyframe")
                    if skf is not None:
                        parts = (skf.text or "").split(",")
                        if len(parts) >= 2:
                            parts[1] = pos_xy
                            skf.text = ",".join(parts)


def build_risa_prproj_from_plan(
    episodes: Sequence[Dict[str, Any]],
    out_prproj_path: str | Path,
    donor_prproj_path: str | Path = DEFAULT_DONOR_PRPROJ,
    logo_path: str | Path = DEFAULT_RISA_LOGO,
    dual_layer_blur: bool = True,
    pillarbox_threshold_pct: float = 15.0,
) -> Dict[str, Any]:
    """Compile clean 30fps Risa Go multi-sequence .prproj (V1..V4 + A1) obeying Live Guard & 7-Point Hygiene."""
    out_p = Path(out_prproj_path).resolve()
    donor_p = Path(donor_prproj_path).resolve()
    if not donor_p.exists():
        raise FileNotFoundError(f"Donor .prproj not found: {donor_p}")

    # Live Premiere Session Guard: never overwrite live/active .prproj while Premiere Pro is open
    if is_premiere_running() and (out_p == donor_p or out_p.exists()):
        raise RuntimeError(
            f"Live Premiere Session Guard: Adobe Premiere Pro.exe dang mo, tu choi ghi de truc tiep len {out_p}"
        )

    dst_root, dst_by_id, dst_by_uid = bpe.load_xml(str(donor_p))
    src_root, src_by_id, src_by_uid = bpe.load_xml(str(donor_p))
    tmpl = _find_risa_donor_templates(src_by_id, src_by_uid, src_root)
    bh_pool: Dict[str, str] = {"1e94c302-dbb6-1add-07f5-a47d0000000e": "AfQ=\n\t\t"}
    for r_src in (dst_root, src_root):
        for e in r_src.iter():
            bh = e.attrib.get("BinaryHash")
            if bh and (e.text or "").strip():
                bh_pool[bh] = e.text

    max_oid = max(int(k) for k in dst_by_id.keys() if k.isdigit())
    curr_oid = [max_oid + 100]

    def next_oid() -> int:
        curr_oid[0] += 1
        return curr_oid[0]

    proj_el = dst_by_id["1"]
    root_pi = dst_by_uid[proj_el.find("RootProjectItem").attrib["ObjectURef"]]
    root_items = root_pi.find(".//Items")
    root_items.clear()
    root_items.attrib["Version"] = "1"

    # Find donor Sequence ClipProjectItem, Adjustment Layer CPI, and Logo CPI via MasterClip references
    donor_seq_uid = tmpl["seq"].attrib["ObjectUID"]
    donor_seq_cpi_uid = None
    donor_adj_cpi_uid = None
    donor_logo_cpi_uid = None
    for cpi in src_root.findall(".//ClipProjectItem"):
        mc_ref = cpi.find(".//MasterClip")
        if mc_ref is None:
            continue
        mc_u = mc_ref.attrib.get("ObjectURef")
        if mc_u and tmpl["v3_adj_mc_uid"] and mc_u == tmpl["v3_adj_mc_uid"] and donor_adj_cpi_uid is None:
            donor_adj_cpi_uid = cpi.attrib.get("ObjectUID")
        if mc_u and tmpl["v4_logo_mc_uid"] and mc_u == tmpl["v4_logo_mc_uid"] and donor_logo_cpi_uid is None:
            donor_logo_cpi_uid = cpi.attrib.get("ObjectUID")
        mc_el = src_by_uid.get(mc_u or "")
        if mc_el is None or donor_seq_cpi_uid is not None:
            continue
        for cref in mc_el.findall(".//Clips/Clip"):
            cl_el = src_by_id.get(cref.attrib.get("ObjectRef", ""))
            src_ref = cl_el.find(".//Source") if cl_el is not None else None
            src_el = src_by_id.get(src_ref.attrib.get("ObjectRef", "")) if src_ref is not None else None
            seq_ref = src_el.find(".//Sequence") if src_el is not None else None
            if seq_ref is not None and seq_ref.attrib.get("ObjectURef") == donor_seq_uid:
                donor_seq_cpi_uid = cpi.attrib.get("ObjectUID")
                break
    assert donor_seq_cpi_uid is not None, f"Failed to locate donor Sequence ClipProjectItem for {donor_seq_uid}"

    donor_bin_uid = src_root.find(".//BinProjectItem").attrib["ObjectUID"]

    proj_dir = str(out_p.parent)
    media_cache: Dict[str, Tuple[str, str, Dict[str, Any]]] = {}
    root_entries: List[str] = []
    seq_uids: List[str] = []
    ep_summaries: List[Dict[str, Any]] = []

    def register_clip(file_path: str, min_ticks: int, bin_cpi_list: List[str], hint_meta: Optional[Dict[str, Any]] = None) -> Tuple[str, str, Dict[str, Any]]:
        abs_p = str(Path(file_path).resolve()) if Path(file_path).exists() else str(file_path)
        norm_k = os.path.normcase(abs_p)
        if norm_k in media_cache:
            return media_cache[norm_k]

        if hint_meta and "dur_sec" in hint_meta:
            pmeta = dict(hint_meta)
            pmeta.setdefault("w", 1920)
            pmeta.setdefault("h", 1080)
        elif Path(abs_p).exists():
            pmeta = bpe.probe_media(abs_p)
        else:
            pmeta = {"w": 1920, "h": 1080, "dur_sec": max(1.0, min_ticks / TICKS_PER_SEC)}

        stream_ticks = max(sec_to_ticks_30(float(pmeta["dur_sec"])), min_ticks + TICKS_PER_FRAME_30 * 2)
        mc_uid, id_m, uid_m = bpe.clone_subgraph_into(
            "uid", tmpl["mp4_mc_uid"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid
        )
        mc_el = dst_by_uid[mc_uid]
        base_nm = Path(abs_p).name
        if mc_el.find("Name") is not None:
            mc_el.find("Name").text = base_nm

        med_uid = next((nu for nu in uid_m.values() if dst_by_uid.get(nu) is not None and dst_by_uid[nu].tag == "Media"), None)
        if med_uid is not None:
            med_el = dst_by_uid[med_uid]
            for pek_tag in ("PeakFilePath", "ConformedAudioPath"):
                for pe in list(med_el.findall(pek_tag)):
                    med_el.remove(pe)
            for tag_nm in ("FilePath", "ActualMediaFilePath"):
                fe = med_el.find(tag_nm)
                if fe is not None:
                    fe.text = abs_p
            if med_el.find("Title") is not None:
                med_el.find("Title").text = base_nm
            if med_el.find("FileKey") is not None:
                med_el.find("FileKey").text = str(uuid.uuid4())
            if med_el.find("ImplementationID") is not None:
                med_el.find("ImplementationID").text = str(uuid.uuid4())
            vs_ref = med_el.find("VideoStream")
            if vs_ref is not None and vs_ref.attrib.get("ObjectRef") in dst_by_id:
                vs_el = dst_by_id[vs_ref.attrib["ObjectRef"]]
                if vs_el.find("FrameRect") is not None:
                    vs_el.find("FrameRect").text = f"0,0,{pmeta['w']},{pmeta['h']}"
                if vs_el.find("Duration") is not None:
                    vs_el.find("Duration").text = str(stream_ticks)
            as_ref = med_el.find("AudioStream")
            if as_ref is not None and as_ref.attrib.get("ObjectRef") in dst_by_id:
                as_el = dst_by_id[as_ref.attrib["ObjectRef"]]
                if as_el.find("Duration") is not None:
                    as_el.find("Duration").text = str(stream_ticks)

        for ni in id_m.values():
            ce = dst_by_id.get(ni)
            if ce is None:
                continue
            for od in ce.findall(".//OriginalDuration"):
                od.text = str(stream_ticks)
            if ce.tag in ("VideoClip", "AudioClip"):
                op = ce.find(".//OutPoint")
                if op is not None:
                    op.text = str(stream_ticks)

        if tmpl["mp4_cpi_uid"]:
            new_cpi_uid, _, _ = bpe.clone_subgraph_into(
                "uid", tmpl["mp4_cpi_uid"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                stop_uids={tmpl["mp4_mc_uid"]}, uid_overrides={tmpl["mp4_mc_uid"]: mc_uid},
            )
            cpi_el = dst_by_uid[new_cpi_uid]
            if cpi_el.find(".//Name") is not None:
                cpi_el.find(".//Name").text = base_nm
            bin_cpi_list.append(new_cpi_uid)

        meta = {"w": pmeta["w"], "h": pmeta["h"], "stream_ticks": stream_ticks}
        media_cache[norm_k] = (mc_uid, med_uid or "", meta)
        return media_cache[norm_k]

    # Clone V3 Adjustment Layer & V4 Logo MasterClips once so all sequences share clean brand items cleanly
    shared_brand_cpis: List[str] = []
    adj_mc_new_uid = None
    if tmpl["v3_adj_mc_uid"]:
        adj_mc_new_uid, _, _ = bpe.clone_subgraph_into(
            "uid", tmpl["v3_adj_mc_uid"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid
        )
    logo_mc_new_uid = None
    if tmpl["v4_logo_mc_uid"]:
        logo_mc_new_uid, _, logo_uid_map = bpe.clone_subgraph_into(
            "uid", tmpl["v4_logo_mc_uid"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid
        )
        abs_logo = str(Path(logo_path).resolve()) if Path(logo_path).exists() else str(logo_path)
        for nu in logo_uid_map.values():
            cand = dst_by_uid.get(nu)
            if cand is not None and cand.tag == "Media":
                for tag_nm in ("FilePath", "ActualMediaFilePath"):
                    fe = cand.find(tag_nm)
                    if fe is not None:
                        fe.text = abs_logo

    for ep_idx, ep in enumerate(episodes, start=1):
        seq_name = str(ep.get("sequence_name") or ep.get("name") or f"kb_ep{ep_idx}")
        clips = list(ep.get("clips") or ep.get("body") or [])

        # Clone clean Bin for this episode
        bin_uid, _, _ = bpe.clone_subgraph_into(
            "uid", donor_bin_uid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
            stop_uids={u for u in src_by_uid if u != donor_bin_uid},
        )
        bin_el = dst_by_uid[bin_uid]
        if bin_el.find(".//Name") is not None:
            bin_el.find(".//Name").text = seq_name
        bin_items_el = bin_el.find(".//Items")
        bin_items_el.clear()
        bin_items_el.attrib["Version"] = "1"
        bin_cpi_list: List[str] = []

        # Clone clean Sequence subgraph
        new_seq_uid, _, seq_uid_map = bpe.clone_subgraph_into(
            "uid", donor_seq_uid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid
        )
        seq_el = dst_by_uid[new_seq_uid]
        seq_uids.append(new_seq_uid)
        if seq_el.find("Name") is not None:
            seq_el.find("Name").text = seq_name
        for links_el in seq_el.findall(".//Links"):
            links_el.clear()
            links_el.attrib["Version"] = "1"

        # Locate V1..V4 and A1 TrackItems containers in cloned sequence
        v_track_items: List[ET.Element] = []
        a_track_items: List[ET.Element] = []
        tgs_el = seq_el.find("TrackGroups")
        for tg_entry in (list(tgs_el) if tgs_el is not None else []):
            tg = _resolve_xml(tg_entry.find("Second"), dst_by_id, dst_by_uid)
            if tg is None:
                continue
            is_vid = "VideoTrackGroup" in tg.tag
            for tr_ref in tg.findall(".//Tracks/Track"):
                tr = _resolve_xml(tr_ref, dst_by_id, dst_by_uid)
                if tr is None:
                    continue
                ti_list = tr.find(".//ClipItems/TrackItems")
                trans_list = tr.find(".//ClipItems/Transitions")
                if trans_list is not None:
                    trans_list.clear()
                    trans_list.attrib["Version"] = "1"
                if ti_list is not None:
                    ti_list.clear()
                    ti_list.attrib["Version"] = "1"
                    if is_vid:
                        v_track_items.append(ti_list)
                    else:
                        a_track_items.append(ti_list)

        cur_ticks = 0
        dual_layer_count = 0
        for c_i, cl in enumerate(clips):
            c_path = str(cl.get("path") or cl.get("file") or "")
            dur_sec = float(cl.get("dai") or cl.get("dur") or cl.get("dur_sec") or 5.0)
            in_sec = float(cl.get("in_sec") or 0.0)
            dur_ticks = max(TICKS_PER_FRAME_30, sec_to_ticks_30(dur_sec))
            in_ticks = sec_to_ticks_30(in_sec)
            out_ticks = in_ticks + dur_ticks
            start_ticks = cur_ticks
            end_ticks = cur_ticks + dur_ticks
            cur_ticks = end_ticks

            crop_lr = float(cl.get("crop_lr_pct") or 0.0)
            use_dual = bool(dual_layer_blur and crop_lr >= pillarbox_threshold_pct and tmpl["v1_bgblur_ti"] and tmpl["v2_crop_ti"] and len(v_track_items) >= 2)
            hint = {"w": int(cl.get("w") or 1920), "h": int(cl.get("h") or 1080), "dur_sec": max(dur_sec + in_sec, dur_sec)}
            mc_uid, _, _ = register_clip(c_path, out_ticks, bin_cpi_list, hint_meta=hint)

            # V1 Track Item
            v1_src_oid = tmpl["v1_bgblur_ti"] if use_dual else tmpl["v1_clean_ti"]
            v1_oid, _, _ = bpe.clone_subgraph_into(
                "id", v1_src_oid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                stop_uids={tmpl["mp4_mc_uid"]}, uid_overrides={tmpl["mp4_mc_uid"]: mc_uid},
            )
            v1_el = dst_by_id[v1_oid]
            bpe.set_trackitem_timing(v1_el, dst_by_id, start_ticks, end_ticks, in_ticks, out_ticks)
            if use_dual:
                # Re-sync SubClip MasterClip explicitly when cloned from bgblur clip
                sc_el = _resolve_xml(v1_el.find("ClipTrackItem/SubClip"), dst_by_id, dst_by_uid)
                if sc_el is not None and sc_el.find("MasterClip") is not None:
                    sc_el.find("MasterClip").attrib["ObjectURef"] = mc_uid
                if sc_el is not None and sc_el.find("Name") is not None:
                    sc_el.find("Name").text = Path(c_path).name
            v_ti_el = ET.SubElement(v_track_items[0], "TrackItem", {"Index": str(len(v_track_items[0])), "ObjectRef": v1_oid})
            _ = v_ti_el

            # V2 Track Item (Dual-Layer Crop foreground when pillarboxed)
            if use_dual:
                v2_oid, _, _ = bpe.clone_subgraph_into(
                    "id", tmpl["v2_crop_ti"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                    stop_uids={tmpl["mp4_mc_uid"]}, uid_overrides={tmpl["mp4_mc_uid"]: mc_uid},
                )
                v2_el = dst_by_id[v2_oid]
                bpe.set_trackitem_timing(v2_el, dst_by_id, start_ticks, end_ticks, in_ticks, out_ticks)
                sc_el2 = _resolve_xml(v2_el.find("ClipTrackItem/SubClip"), dst_by_id, dst_by_uid)
                if sc_el2 is not None and sc_el2.find("MasterClip") is not None:
                    sc_el2.find("MasterClip").attrib["ObjectURef"] = mc_uid
                if sc_el2 is not None and sc_el2.find("Name") is not None:
                    sc_el2.find("Name").text = Path(c_path).name
                _set_aecrop_lr(v2_el, dst_by_id, crop_lr)
                ET.SubElement(v_track_items[1], "TrackItem", {"Index": str(len(v_track_items[1])), "ObjectRef": v2_oid})
                dual_layer_count += 1

            # A1 Track Item (Original Camera Audio 1:1)
            if tmpl["a1_ti"] and a_track_items:
                a1_oid, _, _ = bpe.clone_subgraph_into(
                    "id", tmpl["a1_ti"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                    stop_uids={tmpl["mp4_mc_uid"]}, uid_overrides={tmpl["mp4_mc_uid"]: mc_uid},
                )
                a1_el = dst_by_id[a1_oid]
                bpe.set_trackitem_timing(a1_el, dst_by_id, start_ticks, end_ticks, in_ticks, out_ticks)
                ET.SubElement(a_track_items[0], "TrackItem", {"Index": str(len(a_track_items[0])), "ObjectRef": a1_oid})

        total_ticks = max(TICKS_PER_FRAME_30, cur_ticks)

        # V3 Full-Timeline Adjustment Layer (lut @1 bao ve mat + Noise)
        if tmpl["v3_adj_ti"] and adj_mc_new_uid and len(v_track_items) >= 3:
            v3_oid, _, _ = bpe.clone_subgraph_into(
                "id", tmpl["v3_adj_ti"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                stop_uids={tmpl["v3_adj_mc_uid"]}, uid_overrides={tmpl["v3_adj_mc_uid"]: adj_mc_new_uid},
            )
            v3_in = sec_to_ticks_30(3538.767)
            bpe.set_trackitem_timing(dst_by_id[v3_oid], dst_by_id, 0, total_ticks, v3_in, v3_in + total_ticks)
            ET.SubElement(v_track_items[2], "TrackItem", {"Index": "0", "ObjectRef": v3_oid})

        # V4 Full-Timeline Top-Right Logo (logo risa.png)
        if tmpl["v4_logo_ti"] and logo_mc_new_uid and len(v_track_items) >= 4:
            v4_oid, _, _ = bpe.clone_subgraph_into(
                "id", tmpl["v4_logo_ti"], src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
                stop_uids={tmpl["v4_logo_mc_uid"]}, uid_overrides={tmpl["v4_logo_mc_uid"]: logo_mc_new_uid},
            )
            v4_in = sec_to_ticks_30(3599.967)
            bpe.set_trackitem_timing(dst_by_id[v4_oid], dst_by_id, 0, total_ticks, v4_in, v4_in + total_ticks)
            _set_v4_logo_motion(dst_by_id[v4_oid], dst_by_id)
            ET.SubElement(v_track_items[3], "TrackItem", {"Index": "0", "ObjectRef": v4_oid})

        for bi, buid in enumerate(bin_cpi_list):
            ET.SubElement(bin_items_el, "Item", {"Index": str(bi), "ObjectURef": buid})
        root_entries.append(bin_uid)

        # Register Sequence ClipProjectItem + update its MasterClip Name
        seq_cpi_uid, _, seq_cpi_uids = bpe.clone_subgraph_into(
            "uid", donor_seq_cpi_uid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
            stop_uids={donor_seq_uid}, uid_overrides={donor_seq_uid: new_seq_uid},
        )
        seq_cpi_el = dst_by_uid[seq_cpi_uid]
        if seq_cpi_el.find(".//Name") is not None:
            seq_cpi_el.find(".//Name").text = seq_name
        seq_mc_ref = seq_cpi_el.find(".//MasterClip")
        if seq_mc_ref is not None and seq_mc_ref.attrib.get("ObjectURef") in dst_by_uid:
            smc_el = dst_by_uid[seq_mc_ref.attrib["ObjectURef"]]
            if smc_el.find("Name") is not None:
                smc_el.find("Name").text = seq_name
        _ = seq_cpi_uids
        root_entries.append(seq_cpi_uid)

        ep_summaries.append({
            "sequence_name": seq_name,
            "clips": len(clips),
            "dual_layer_blur_crop_clips": dual_layer_count,
            "duration_sec": round(total_ticks / TICKS_PER_SEC, 3),
            "v3_adjustment_layer": bool(tmpl["v3_adj_ti"]),
            "v4_logo_risa": bool(tmpl["v4_logo_ti"]),
        })

    if donor_adj_cpi_uid and adj_mc_new_uid:
        adj_cpi_new, _, _ = bpe.clone_subgraph_into(
            "uid", donor_adj_cpi_uid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
            stop_uids={tmpl["v3_adj_mc_uid"]}, uid_overrides={tmpl["v3_adj_mc_uid"]: adj_mc_new_uid},
        )
        root_entries.append(adj_cpi_new)
    if donor_logo_cpi_uid and logo_mc_new_uid:
        logo_cpi_new, _, _ = bpe.clone_subgraph_into(
            "uid", donor_logo_cpi_uid, src_by_id, src_by_uid, dst_root, next_oid, dst_by_id, dst_by_uid,
            stop_uids={tmpl["v4_logo_mc_uid"]}, uid_overrides={tmpl["v4_logo_mc_uid"]: logo_mc_new_uid},
        )
        root_entries.append(logo_cpi_new)

    for ri, ruid in enumerate(root_entries):
        ET.SubElement(root_items, "Item", {"Index": str(ri), "ObjectURef": ruid})

    # Fix OpenSequenceGuidList to active newly created sequence(s)
    props_el = proj_el.find(".//Properties")
    if props_el is not None and seq_uids:
        for child in list(props_el):
            if child.tag.startswith("MZ.PrefixKey.OpenSequenceGuidList."):
                props_el.remove(child)
        for s_i, s_u in enumerate(seq_uids, start=1):
            os_el = ET.SubElement(props_el, f"MZ.PrefixKey.OpenSequenceGuidList.{s_i}")
            os_el.text = s_u

    # Purge global .pek leftovers & canonicalize via BFS
    for par_el in dst_root.iter():
        for ch_el in list(par_el):
            if ch_el.tag in ("PeakFilePath", "ConformedAudioPath", "ModificationState", "ContentAndMetadataState"):
                par_el.remove(ch_el)

    canon_root = bpe.canonicalize_prproj(dst_root, bh_pool)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(out_p, "wb", mtime=0.0) as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8" ?>\n')
        gz.write(ET.tostring(canon_root, encoding="utf-8"))

    _ = proj_dir
    _ = shared_brand_cpis
    return {
        "channel": "risa_go",
        "out_prproj": str(out_p),
        "donor_prproj": str(donor_p),
        "episodes": ep_summaries,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Risa Go (D:\\risa) 3-Step Pipeline, Workspace Auditor & 30fps Premiere Builder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_aud = sub.add_parser("audit", help="Read-only audit of a Risa Go project directory")
    p_aud.add_argument("--project-dir", required=True)

    p_plan = sub.add_parser("plan", help="Ingest *_doan.json or .mp4 folder -> 4-Beat gemini-3.8-flash score -> 10m W-Curve episodes")
    p_plan.add_argument("--input-dir", required=True)
    p_plan.add_argument("--out-dir", required=True)
    p_plan.add_argument("--num-episodes", type=int, default=4)
    p_plan.add_argument("--used-json", default="")
    p_plan.add_argument("--score-ai", action="store_true")
    p_plan.add_argument("--model", default="gemini-3.8-flash")
    p_plan.add_argument("--workers", type=int, default=16)

    p_bld = sub.add_parser("build-prproj", help="Build 30fps Risa Go .prproj (V1..V4 + A1) from 3-Step plan JSON")
    p_bld.add_argument("--plan-json", required=True)
    p_bld.add_argument("--out-prproj", required=True)
    p_bld.add_argument("--donor-prproj", default=DEFAULT_DONOR_PRPROJ)
    p_bld.add_argument("--logo-path", default=DEFAULT_RISA_LOGO)
    p_bld.add_argument("--prefix", default="kb_risa")

    args = parser.parse_args(argv)
    if args.cmd == "audit":
        rep = audit_risa_workspace(args.project_dir)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "plan":
        odir = Path(args.out_dir)
        odir.mkdir(parents=True, exist_ok=True)
        events = load_risa_sources_as_events(args.input_dir, cache_path=odir / "risa_probe_cache.json")
        used = json.loads(Path(args.used_json).read_text(encoding="utf-8")) if args.used_json else []
        used_list = used["events"] if isinstance(used, dict) and "events" in used else used
        out = c3.run_channel_3step_pipeline(
            channel="risa_go",
            out_dir=odir,
            events=events,
            num_episodes=args.num_episodes,
            used_history=used_list,
            score_ai=args.score_ai,
            model=args.model,
            workers=args.workers,
        )
        print(json.dumps({
            "channel": out["channel"],
            "ai": out["ai"],
            "episodes": [
                {
                    "ep": ep["episode_index"],
                    "clips": len(ep["body"]),
                    "est_min": ep["est_timeline_min"],
                    "qa_passed": ep["qa"]["dat"],
                }
                for ep in out["plan"]["episodes"]
            ],
            "paths": out["paths"],
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "build-prproj":
        plan_data = json.loads(Path(args.plan_json).read_text(encoding="utf-8"))
        ep_list = plan_data.get("episodes") if isinstance(plan_data, dict) else plan_data
        formatted = []
        for idx, ep in enumerate(ep_list, start=1):
            formatted.append({
                "sequence_name": ep.get("sequence_name") or f"{args.prefix}_{idx}",
                "clips": ep.get("clips") or ep.get("body") or [],
            })
        res = build_risa_prproj_from_plan(
            formatted,
            out_prproj_path=args.out_prproj,
            donor_prproj_path=args.donor_prproj,
            logo_path=args.logo_path,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
