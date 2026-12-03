"""Parallel Vision API Batch Grid Scorer (e.g. gemini-3.8-flash via OpenAI-compatible gateway).

Scores motion-sorted 2x4 4-Beat contact sheets (luoi_NN.jpg + chi_muc.json) across
multiple worker threads concurrently, validates every judgment against VisionCut's
10/80/10 rubric + anti-stock guard, retries only failed/missing IDs, and caches
completed sheets incrementally on disk.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx

import editorial_3step_engine as e3
import hw_guard

DEFAULT_MODEL = "gemini-3.8-flash"
_AGENTMOMENT_CAI_DAT = Path(r"D:\AgentMoment_v1.0.8_Client\AgentMoment_v1.0\automm\work\cai_dat.json")
_AGENTMOMENT_KEY_TXT = Path(r"D:\AgentMoment_v1.0.8_Client\AgentMoment_v1.0\automm\api_key.txt")
_LOCAL_GATEWAY_CFG = Path(__file__).resolve().parents[1] / "resources" / "ai_gateway.local.json"


def _mask_secret(secret: str) -> str:
    s = str(secret or "").strip()
    if len(s) <= 8:
        return "***"
    return f"{s[:3]}***{s[-4:]}"


def resolve_gateway_config(
    api_base: str = "",
    api_key: str = "",
    model: str = "",
    config_path: str = "",
) -> Dict[str, str]:
    """Resolve gateway base URL, API key, and model without hardcoding secrets."""
    cfg_base = str(api_base or os.environ.get("VISIONCUT_AI_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "").strip()
    cfg_key = str(
        api_key
        or os.environ.get("VISIONCUT_AI_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    cfg_model = str(model or os.environ.get("VISIONCUT_AI_MODEL") or "").strip()

    cand_files: List[Path] = []
    if config_path:
        cand_files.append(Path(config_path))
    if os.environ.get("VISIONCUT_AI_CONFIG"):
        cand_files.append(Path(os.environ["VISIONCUT_AI_CONFIG"]))
    cand_files.extend([_LOCAL_GATEWAY_CFG, _AGENTMOMENT_CAI_DAT])

    for fp in cand_files:
        if not fp.exists():
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not cfg_base:
            cfg_base = str(data.get("api_base_url") or data.get("base_url") or "").strip()
        if not cfg_key:
            cfg_key = str(data.get("api_key") or "").strip()
        if not cfg_model:
            cfg_model = str(data.get("ai_model") or data.get("model") or "").strip()
        if cfg_base and cfg_key and cfg_model:
            break

    if not cfg_key and _AGENTMOMENT_KEY_TXT.exists():
        try:
            cfg_key = _AGENTMOMENT_KEY_TXT.read_text(encoding="utf-8").strip()
        except Exception:
            pass

    if not cfg_model:
        cfg_model = DEFAULT_MODEL
    if not cfg_base:
        raise ValueError("Missing API base URL (set --api-base or VISIONCUT_AI_BASE_URL)")
    if not cfg_key:
        raise ValueError("Missing API key (set --api-key, VISIONCUT_AI_API_KEY, or GEMINI_API_KEY)")

    return {
        "api_base": cfg_base.rstrip("/"),
        "api_key": cfg_key,
        "model": cfg_model,
        "masked_key": _mask_secret(cfg_key),
    }


def build_shards_from_chi_muc(grid_dir: str | Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Load chi_muc.json in ``grid_dir`` and group events by rendered sheet (luoi_NN.jpg)."""
    gdir = Path(grid_dir)
    chi_muc_path = gdir / "chi_muc.json"
    if not chi_muc_path.exists():
        raise FileNotFoundError(f"chi_muc.json not found in {gdir}")

    payload = json.loads(chi_muc_path.read_text(encoding="utf-8"))
    sheet_map: Dict[str, str] = {}
    if isinstance(payload, dict) and "events" in payload:
        all_events = [dict(ev) for ev in (payload.get("events") or [])]
        sheet_map = {Path(str(s)).name: str(s) for s in (payload.get("sheets") or [])}
    elif isinstance(payload, list):
        all_events = [dict(ev) for ev in payload]
    elif isinstance(payload, dict):
        # AgentMoment flat chi_muc.json schema: Ordered {"<id>": {...}} chunks of 8 per luoi_NN.jpg
        sheet_files = sorted(gdir.glob("luoi_*.jpg"), key=lambda p: p.name)
        all_events = []
        for idx, (eid, meta) in enumerate(payload.items()):
            ev = dict(meta) if isinstance(meta, dict) else {}
            ev["id"] = str(eid)
            bat_dau = float(ev["start"] if "start" in ev else ev.get("bat_dau", 0.0))
            ket_thuc = float(ev["end"] if "end" in ev else ev.get("ket_thuc", bat_dau + float(ev.get("dai", 0.0))))
            ev.setdefault("start", bat_dau)
            ev.setdefault("end", ket_thuc)
            ev.setdefault("duration", round(max(0.0, ket_thuc - bat_dau), 3))
            if "file" in ev and "source" not in ev:
                ev["source"] = ev["file"]
            sheet_idx = idx // 8
            default_name = sheet_files[sheet_idx].name if sheet_idx < len(sheet_files) else f"luoi_{sheet_idx + 1:02d}.jpg"
            ev.setdefault("sheet", default_name)
            if "loai_khung" not in ev and "vien_max_pct" in ev:
                try:
                    ev["loai_khung"] = "16:9_full" if float(ev["vien_max_pct"]) <= 5.0 else f"vien_{float(ev['vien_max_pct']):.0f}%"
                except Exception:
                    pass
            all_events.append(ev)
    else:
        all_events = []

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    order_names: List[str] = []
    for idx, ev in enumerate(all_events):
        sname = Path(str(ev.get("sheet") or f"luoi_{idx // 8 + 1:02d}.jpg")).name
        if sname not in grouped:
            grouped[sname] = []
            order_names.append(sname)
        grouped[sname].append(ev)

    shards: List[Dict[str, Any]] = []
    for sname in order_names:
        resolved = gdir / sname
        if not resolved.exists() and sname in sheet_map and Path(sheet_map[sname]).exists():
            resolved = Path(sheet_map[sname])
        evs = grouped[sname]
        shards.append(
            {
                "sheet_name": sname,
                "sheet_path": str(resolved),
                "events": evs,
                "expected_ids": [ev["id"] for ev in evs],
            }
        )
    return shards, all_events


def _resolve_channel_ai_context(
    channel: str = "",
    topic: str = "",
    channel_rules: str = "",
) -> Tuple[str, str, str, int, str]:
    """Resolve canonical channel key, topic, rules, default workers, and default model."""
    ch_key = str(channel or "").strip()
    ch_topic = str(topic or "").strip()
    ch_rules = str(channel_rules or "").strip()
    ch_workers = 16
    ch_model = DEFAULT_MODEL

    if ch_key:
        try:
            import channel_3step_presets as c3

            cfg = c3.get_channel_3step_config(ch_key)
            ch_key = str(cfg.get("channel_key") or ch_key)
            if not ch_topic:
                ch_topic = str(cfg.get("ai_topic") or "")
            if not ch_rules:
                ch_rules = str(cfg.get("ai_channel_rules") or "")
            if cfg.get("ai_workers"):
                ch_workers = int(cfg["ai_workers"])
            if cfg.get("ai_model"):
                ch_model = str(cfg["ai_model"])
        except Exception:
            pass

    return ch_key, (ch_topic or "hai_huoc"), ch_rules, ch_workers, ch_model


def build_grid_scoring_prompt(
    shard_events: Sequence[Dict[str, Any]],
    channel: str = "",
    topic: str = "",
    channel_rules: str = "",
    retry_feedback: str = "",
) -> str:
    """Build compact high-precision Director Vision prompt tailored for fast Flash models."""
    res_ch, res_topic, res_rules, _, _ = _resolve_channel_ai_context(channel, topic, channel_rules)
    lines = []
    for ev in shard_events:
        eid = ev.get("id")
        dai = ev.get("dai", 0.0)
        mot = int(round(float(ev.get("dong_p95") or 0.0)))
        aud = int(round(float(ev.get("diem_tieng") or 0.0)))
        ar = ev.get("loai_khung") or "full"
        lines.append(f"- #{eid}: dur={dai}s, Mot={mot}, Aud={aud}, frame={ar}")
    meta_block = "\n".join(lines)

    ch_note = f"Channel: {res_ch}. " if res_ch else ""
    rules_note = f"CHANNEL RULES: {res_rules}\n" if res_rules else ""
    extra = f"\nCORRECTION NEEDED: {retry_feedback}\n" if retry_feedback else ""
    ex_id = json.dumps(shard_events[0].get("id", 1)) if shard_events else "1"
    return (
        f"You are an Executive AI Video Director. Inspect the attached 4-beat contact sheet (yellow numbers 1..4 = Setup, Escalation, Climax, Reaction). {ch_note}Topic: {res_topic}.\n"
        f"{rules_note}"
        f"Events on this sheet:\n{meta_block}\n\n"
        "STRICT RULES:\n"
        "1. Return ONLY a JSON array containing 1 object per listed #id with the EXACT same 'id' value (no markdown prose outside ```json ...```).\n"
        "2. 'vui' MUST be a numeric float from 1.0 to 10.0 (NEVER boolean true/false). Calibrate 10/80/10: >=8.0 only for undeniable climax/punchline (~10%), 4.0-7.9 normal body (~80%), <4.0 boring/talking-head/spam/unclear (~10%).\n"
        "3. 'loai' MUST be one of: te nga, hai huoc, thu cung, tre em, the thao, bat ngo, tai nan, su co, khac.\n"
        "4. 'mo_ta': concrete English visual description <= 14 words. 'caption': distinct 4-6 word English caption naming subject+action (NO #id, NEVER generic phrases like 'wait for it' or 'instant regret').\n"
        "5. 'cf': integer 1..4 marking best impact/climax beat.\n"
        "6. 'co': subset array of [\"chu\",\"meme\",\"pc\",\"ghep\",\"kho\",\"wm\",\"dinh\",\"h2s\",\"kho2s\",\"tomo\",\"speech\"] (or []). Put \"pc\" for severe harm/sensitive content (esp. children/animals), \"ghep\" for spliced unrelated clips, \"chu\" for heavy bottom subtitle/text bars.\n"
        "7. Optional fine trim 'cat_dau'/'cat_cuoi' (0.0..1.5s) ONLY if beat 1/4 shows leftover transition bleed or flat bumper/freeze card.\n"
        "8. Optional 'hook_fit' (float 0..10: >=8.0 ONLY for crisp fast explosive action ideal for 1-second intro teasers; <=3.0 if static/slow/dark/blurry/heavy-text) and 'hook_role' ('cold_open'|'camera_hit'|'micro_hit'|'montage'|'none'; use 'camera_hit' when impact rushes at lens).\n"
        f"{extra}"
        "JSON schema example for 1 item:\n"
        f'[{{"id": {ex_id}, "vui": 7.6, "loai": "hai huoc", "mo_ta": "boy slips on wet deck and splashes into pool", "caption": "Boy slips straight into pool", "cf": 3, "co": ["dinh"], "hook_fit": 8.4, "hook_role": "montage", "cat_dau": 0.0, "cat_cuoi": 0.0, "fx": 0.5, "fy": 0.5, "zoom": 1.0}}]'
    )


def extract_json_array_from_response(text: str) -> List[Dict[str, Any]]:
    """Parse model text into a list of dict judgments cleanly."""
    raw = str(text or "").strip()
    if not raw:
        return []

    candidates: List[str] = []
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", raw, flags=re.S | re.I)
    candidates.extend(fenced)
    candidates.append(raw)

    start_arr = raw.find("[")
    end_arr = raw.rfind("]")
    if start_arr != -1 and end_arr > start_arr:
        candidates.append(raw[start_arr : end_arr + 1])

    for cand in candidates:
        s = cand.strip()
        if not s:
            continue
        # Remove trailing commas before closing ] or }
        s_clean = re.sub(r",\s*([\]}])", r"\1", s)
        try:
            obj = json.loads(s_clean)
        except Exception:
            continue
        if isinstance(obj, list):
            return [x for x in obj if isinstance(x, dict)]
        if isinstance(obj, dict):
            for key in ("items", "results", "judgments", "events", "data"):
                if isinstance(obj.get(key), list):
                    return [x for x in obj[key] if isinstance(x, dict)]
            if "id" in obj:
                return [obj]
    return []


def _normalize_id_match(raw_id: Any, expected_ids: Sequence[Any]) -> Any:
    if raw_id in expected_ids:
        return raw_id
    raw_str = str(raw_id).lstrip("#").strip()
    for eid in expected_ids:
        if str(eid) == raw_str:
            return eid
    return raw_id


def _encode_image_b64(image_path: str | Path) -> str:
    data = Path(image_path).read_bytes()
    return base64.b64encode(data).decode("ascii")


def _call_chat_completions(
    client: httpx.Client,
    cfg: Dict[str, str],
    prompt: str,
    image_b64: str,
    temperature: float = 0.2,
    max_tokens: int = 2048,
) -> str:
    url = f"{cfg['api_base']}/chat/completions"
    payload = {
        "model": cfg["model"],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                ],
            }
        ],
    }
    resp = client.post(
        url,
        headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
        json=payload,
    )
    resp.raise_for_status()
    body = resp.json()
    choices = body.get("choices") or []
    if not choices:
        raise ValueError(f"Empty choices returned by {cfg['model']}")
    return str(((choices[0].get("message") or {}).get("content")) or "")


def score_one_shard(
    shard: Dict[str, Any],
    client: httpx.Client,
    cfg: Dict[str, str],
    channel: str = "",
    topic: str = "",
    channel_rules: str = "",
    strict_anti_stock: bool = True,
    max_retries: int = 2,
    call_fn: Optional[Callable[[httpx.Client, Dict[str, str], str, str], str]] = None,
) -> Dict[str, Any]:
    """Score all events on 1 contact sheet with targeted retries for invalid/missing IDs."""
    sheet_path = Path(shard["sheet_path"])
    expected_ids = list(shard["expected_ids"])
    events_by_id = {ev["id"]: ev for ev in shard["events"]}
    img_b64 = _encode_image_b64(sheet_path)
    invoker = call_fn or (lambda c, g, p, b64: _call_chat_completions(c, g, p, b64))

    collected: Dict[Any, Dict[str, Any]] = {}
    last_errors: Dict[Any, List[str]] = {}
    pending_ids = list(expected_ids)
    retry_note = ""

    for attempt in range(max_retries + 1):
        pending_events = [events_by_id[eid] for eid in pending_ids if eid in events_by_id]
        if not pending_events:
            break
        prompt = build_grid_scoring_prompt(
            pending_events,
            channel=channel,
            topic=topic,
            channel_rules=channel_rules,
            retry_feedback=retry_note,
        )

        raw_text = ""
        api_err = ""
        try:
            raw_text = invoker(client, cfg, prompt, img_b64)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            api_err = f"http_{status}"
            if status in (429, 500, 502, 503, 504) and attempt < max_retries:
                time.sleep(min(4.0, (0.6 * (2 ** attempt)) + random.uniform(0.05, 0.35)))
                continue
        except Exception as exc:
            api_err = f"req_err:{type(exc).__name__}"
            if attempt < max_retries:
                time.sleep(min(3.0, 0.4 * (2 ** attempt)))
                continue

        if api_err:
            retry_note = f"Previous call failed ({api_err}). Return valid JSON for IDs {pending_ids}."
            for pid in pending_ids:
                last_errors[pid] = [api_err]
            continue

        parsed = extract_json_array_from_response(raw_text)
        seen_caps: set = {
            str(r.get("caption") or "").strip().lower()
            for r in collected.values()
            if str(r.get("caption") or "").strip()
        }
        next_pending: List[Any] = []
        bad_reasons: List[str] = []

        parsed_by_id: Dict[Any, Dict[str, Any]] = {}
        for row in parsed:
            norm_id = _normalize_id_match(row.get("id"), pending_ids)
            row["id"] = norm_id
            if isinstance(row.get("vui"), str):
                try:
                    row["vui"] = float(row["vui"])
                except ValueError:
                    pass
            if isinstance(row.get("cf"), str) and row["cf"].isdigit():
                row["cf"] = int(row["cf"])
            if norm_id in pending_ids:
                parsed_by_id[norm_id] = row

        for pid in pending_ids:
            row = parsed_by_id.get(pid)
            if row is None:
                next_pending.append(pid)
                last_errors[pid] = ["missing_id_in_response"]
                bad_reasons.append(f"#{pid}:missing")
                continue
            row_errs = e3.validate_single_ai_judgment(row, seen_captions=seen_caps, strict_anti_stock=strict_anti_stock)
            if row_errs:
                next_pending.append(pid)
                last_errors[pid] = row_errs
                bad_reasons.append(f"#{pid}:{','.join(row_errs)}")
            else:
                collected[pid] = row
                last_errors.pop(pid, None)

        pending_ids = next_pending
        if not pending_ids:
            break
        retry_note = f"Only output fixed JSON objects for IDs {pending_ids}. Previous issues: {'; '.join(bad_reasons[:6])}"

    ordered_rows = [collected[eid] for eid in expected_ids if eid in collected]
    return {
        "sheet_name": shard["sheet_name"],
        "judgments": ordered_rows,
        "missing_ids": [eid for eid in expected_ids if eid not in collected],
        "errors": {str(k): v for k, v in last_errors.items()},
    }


def score_grids_parallel(
    grid_dir: str | Path,
    events: Optional[Sequence[Dict[str, Any]]] = None,
    channel: str = "",
    topic: str = "",
    channel_rules: str = "",
    api_base: str = "",
    api_key: str = "",
    model: str = "",
    config_path: str = "",
    workers: int = 0,
    strict_anti_stock: bool = True,
    max_retries: int = 2,
    cache_path: Optional[str | Path] = None,
    call_fn: Optional[Callable[[httpx.Client, Dict[str, str], str, str], str]] = None,
) -> Dict[str, Any]:
    """Score all 4-beat contact sheets in ``grid_dir`` concurrently and apply judgments."""
    t0 = time.perf_counter()
    res_ch, res_topic, res_rules, ch_workers, ch_model = _resolve_channel_ai_context(channel, topic, channel_rules)
    effective_model = model or ch_model
    effective_workers = workers if (workers and workers > 0) else ch_workers
    cfg = resolve_gateway_config(api_base=api_base, api_key=api_key, model=effective_model, config_path=config_path)
    shards, chi_events = build_shards_from_chi_muc(grid_dir)
    base_events = [dict(e) for e in (events if events is not None else chi_events)]

    cache_file = Path(cache_path) if cache_path else (Path(grid_dir) / "score_cache.json")
    disk_cache = hw_guard.load_disk_cache(cache_file)
    cache_lock = threading.Lock()
    dirty = [False]

    def _shard_sig(sh: Dict[str, Any]) -> str:
        raw_img = Path(sh["sheet_path"]).read_bytes()
        h = hashlib.sha256()
        h.update(raw_img)
        h.update(json.dumps(sh["expected_ids"]).encode("utf-8"))
        h.update(f"|{cfg['model']}|{res_ch}|{res_topic}|{res_rules}".encode("utf-8"))
        return h.hexdigest()

    shard_results: List[Optional[Dict[str, Any]]] = [None] * len(shards)
    to_run: List[Tuple[int, Dict[str, Any], str]] = []
    cache_hits = 0

    for idx, sh in enumerate(shards):
        sig = _shard_sig(sh)
        cached = disk_cache.get(sig)
        if isinstance(cached, dict) and cached.get("judgments") and not cached.get("missing_ids"):
            shard_results[idx] = cached
            cache_hits += 1
        else:
            to_run.append((idx, sh, sig))

    if to_run:
        n_workers = max(1, min(int(effective_workers), len(to_run), 24))
        limits = httpx.Limits(max_connections=n_workers + 4, max_keepalive_connections=n_workers + 2)
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), limits=limits) as client:
            def _run_item(item: Tuple[int, Dict[str, Any], str]) -> Tuple[int, Dict[str, Any], str]:
                i, sh, sig = item
                res = score_one_shard(
                    sh,
                    client=client,
                    cfg=cfg,
                    channel=res_ch,
                    topic=res_topic,
                    channel_rules=res_rules,
                    strict_anti_stock=strict_anti_stock,
                    max_retries=max_retries,
                    call_fn=call_fn,
                )
                return i, res, sig

            if n_workers == 1:
                done_items = [_run_item(it) for it in to_run]
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as ex:
                    done_items = list(ex.map(_run_item, to_run))

        for i, res, sig in done_items:
            shard_results[i] = res
            if not res.get("missing_ids"):
                with cache_lock:
                    disk_cache[sig] = res
                    dirty[0] = True

    if dirty[0]:
        hw_guard.save_disk_cache(cache_file, disk_cache)

    all_judgments: List[Dict[str, Any]] = []
    missing_ids: List[Any] = []
    shard_errors: Dict[str, Any] = {}
    seen_global_caps: set = set()
    for res in shard_results:
        if not res:
            continue
        for row in (res.get("judgments") or []):
            r_copy = dict(row)
            cap = str(r_copy.get("caption") or "").strip()
            cap_k = re.sub(r"\s+", " ", cap.lower())
            if cap_k in seen_global_caps:
                # Disambiguate rare cross-shard identical captions using words from mo_ta
                extra_words = [w for w in re.findall(r"[A-Za-z0-9]+", str(r_copy.get("mo_ta") or "")) if w.lower() not in cap_k]
                suffix = " ".join(extra_words[:2]) if extra_words else f"clip {len(all_judgments) + 1}"
                r_copy["caption"] = f"{cap} {suffix}".strip()
                cap_k = re.sub(r"\s+", " ", r_copy["caption"].lower())
            seen_global_caps.add(cap_k)
            all_judgments.append(r_copy)
        missing_ids.extend(res.get("missing_ids") or [])
        if res.get("errors"):
            shard_errors[res["sheet_name"]] = res["errors"]

    applied = e3.validate_and_apply_ai_judgments(base_events, all_judgments, strict_anti_stock=strict_anti_stock)
    elapsed_s = round(time.perf_counter() - t0, 3)

    return {
        "channel": res_ch,
        "topic": res_topic,
        "model": cfg["model"],
        "api_base": cfg["api_base"],
        "masked_key": cfg["masked_key"],
        "total_shards": len(shards),
        "cache_hits": cache_hits,
        "api_shards_run": len(to_run),
        "elapsed_s": elapsed_s,
        "judgments": all_judgments,
        "missing_ids": missing_ids,
        "shard_errors": shard_errors,
        "events": applied["events"],
        "stats": applied["stats"],
    }
