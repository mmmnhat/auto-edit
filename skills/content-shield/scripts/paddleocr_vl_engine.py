#!/usr/bin/env python3
"""
PaddleOCR-VL-1.5 Local ONNX INT4 Engine & Multi-Frame Watermark/Logo/Text Spotting for VisionCut Suite
Runs 100% locally on Python 3.14 via onnxruntime + tokenizers + numpy + OpenCV (Zero PyTorch dependency!).
Model weights (~990 MB INT4 with KV-Cache & FP16 fast embedding mmap) are cached at E:\\.cache\\paddleocr_vl_onnx_int4.

Capabilities:
  1. Native Text Spotting ('Spotting:') -> outputs 4-vertex polygon [<|LOC_x1|><|LOC_y1|>...<|LOC_x4|><|LOC_y4|>] + text label.
  2. Document / Frame OCR ('OCR:') -> outputs full multilingual text transcription.
  3. Multi-Frame Extraction & Temporal Interpolation -> extracts key frames across video, detects static & moving
     logos/watermarks/subtitles via PaddleOCR-VL + Temporal Edge Persistence (+ optional LocateAnything-3B graphic grounding),
     with optional high-sensitivity CLAHE/temporal-median & zoomed corner passes for ultra-faint watermarks,
     interpolates trajectories across frames, and generates stroke-level inpainting masks.
"""
import argparse
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

# Register local CUDA 12 / cuDNN 9 runtime DLLs if present so onnxruntime-gpu uses RTX 3060 cleanly
if os.name == "nt":
    for _cuda_dir in (
        r"D:\AgentMoment_v1.0.8_Client\AgentMoment_v1.0\automm\Lib\site-packages\torch\lib",
        r"D:\AgentMoment_v1.0.1_Client\AgentMoment_v1.0\automm\Lib\site-packages\torch\lib",
    ):
        if os.path.isdir(_cuda_dir):
            try:
                os.add_dll_directory(_cuda_dir)
            except Exception:
                pass
            if _cuda_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = _cuda_dir + os.pathsep + os.environ.get("PATH", "")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

PADDLEOCR_VL_ONNX_REPO = "lbm364dl/PaddleOCR-VL-1.5-ONNX"
DEFAULT_CACHE_DIR = r"E:\.cache\paddleocr_vl_onnx_int4"

IMAGE_PLACEHOLDER_ID = 100295
IMAGE_START_ID = 101305
IMAGE_END_ID = 101306
EOS_TOKEN_ID = 2

NUM_LAYERS = 18
NUM_KV_HEADS = 2
HEAD_DIM = 128
HIDDEN_SIZE = 1024
VOCAB_SIZE = 103424
PATCH_SIZE = 14
MERGE_SIZE = 2
VISION_GRID_H = 24
VISION_GRID_W = 24


def parse_paddleocr_vl_spotting(raw_text: str, width: int, height: int) -> list[dict]:
    """
    Parses PaddleOCR-VL 'Spotting:' output format:
      TEXT<|LOC_x1|><|LOC_y1|><|LOC_x2|><|LOC_y2|><|LOC_x3|><|LOC_y3|><|LOC_x4|><|LOC_y4|>
    or 2-point bounding box:
      TEXT<|LOC_x1|><|LOC_y1|><|LOC_x2|><|LOC_y2|>
    Coordinates are normalized in [0..1000].
    """
    detections = []
    if not raw_text:
        return detections

    clean_text = raw_text.replace("</s>", "").replace("<|begin_of_sentence|>", "")
    pattern = re.compile(r"([^\n<]+?)((?:<\|LOC_\d+\|>){4,8})")

    for match in pattern.finditer(clean_text):
        label = match.group(1).strip()
        loc_str = match.group(2)
        coords = [int(v) for v in re.findall(r"<\|LOC_(\d+)\|>", loc_str)]
        if len(coords) < 4:
            continue

        xs = [max(0.0, min(1.0, c / 1000.0)) for c in coords[0::2]]
        ys = [max(0.0, min(1.0, c / 1000.0)) for c in coords[1::2]]
        nx1, nx2 = min(xs), max(xs)
        ny1, ny2 = min(ys), max(ys)

        if (nx2 - nx1) < 0.004 or (ny2 - ny1) < 0.004:
            continue

        px1 = max(0, min(width - 2, int(round(nx1 * width))))
        py1 = max(0, min(height - 2, int(round(ny1 * height))))
        px2 = max(px1 + 2, min(width, int(round(nx2 * width))))
        py2 = max(py1 + 2, min(height, int(round(ny2 * height))))

        poly_norm = [[round(x, 4), round(y, 4)] for x, y in zip(xs, ys)]
        poly_px = [[int(round(x * width)), int(round(y * height))] for x, y in zip(xs, ys)]

        detections.append({
            "source": "paddleocr_vl",
            "type": "polygon" if len(coords) >= 8 else "box",
            "label": label or "text",
            "norm_polygon": poly_norm,
            "pixel_polygon": poly_px,
            "norm_box": [round(nx1, 4), round(ny1, 4), round(nx2, 4), round(ny2, 4)],
            "pixel_box_xyxy": [px1, py1, px2, py2],
            "pixel_box": [px1, py1, px2 - px1, py2 - py1],
            "confidence": 0.95,
        })

    return detections


class PaddleOCRVLOnnxEngine:
    """
    Pure ONNX Runtime INT4 Engine for PaddlePaddle/PaddleOCR-VL-1.5.
    Uses memory-mapped FP16 embedding table for instant token embedding lookup.
    """

    DEFAULT_CACHE_DIR = DEFAULT_CACHE_DIR

    def __init__(self, cache_dir: str = DEFAULT_CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        required_files = [
            "config.json",
            "preprocessor_config.json",
            "processor_config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "added_tokens.json",
            "onnx/vision_encoder.onnx",
            "onnx/decoder_model_merged.onnx",
        ]
        paths = {}
        for rel in required_files:
            local_target = self.cache_dir / rel
            if not local_target.exists():
                print(f"[PaddleOCR-VL] Downloading {rel} from {PADDLEOCR_VL_ONNX_REPO} ...", file=sys.stderr, flush=True)
                hf_hub_download(
                    repo_id=PADDLEOCR_VL_ONNX_REPO,
                    filename=rel,
                    local_dir=str(self.cache_dir),
                )
            paths[rel] = str(local_target)

        emb_npy_path = self.cache_dir / "onnx" / "embed_tokens_fp16.npy"
        if not emb_npy_path.exists():
            emb_onnx_path = self.cache_dir / "onnx" / "embed_tokens.onnx"
            if not emb_onnx_path.exists():
                print("[PaddleOCR-VL] Downloading onnx/embed_tokens.onnx ...", file=sys.stderr, flush=True)
                hf_hub_download(
                    repo_id=PADDLEOCR_VL_ONNX_REPO,
                    filename="onnx/embed_tokens.onnx",
                    local_dir=str(self.cache_dir),
                )
            tmp_sess = ort.InferenceSession(str(emb_onnx_path), providers=["CPUExecutionProvider"])
            all_ids = np.arange(VOCAB_SIZE, dtype=np.int64).reshape(1, -1)
            emb_all = tmp_sess.run(None, {"input_ids": all_ids})[0][0].astype(np.float16)
            np.save(str(emb_npy_path), emb_all)
            del tmp_sess

        t0 = time.time()
        self.tokenizer = Tokenizer.from_file(paths["tokenizer.json"])
        self.emb_table = np.load(str(emb_npy_path), mmap_mode="r")

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_opts.intra_op_num_threads = 4
        sess_opts.inter_op_num_threads = 1

        providers = ort.get_available_providers()
        active_providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider") if p in providers]
        if not active_providers:
            active_providers = ["CPUExecutionProvider"]

        self.vis_sess = ort.InferenceSession(paths["onnx/vision_encoder.onnx"], sess_options=sess_opts, providers=active_providers)
        self.dec_sess = ort.InferenceSession(paths["onnx/decoder_model_merged.onnx"], sess_options=sess_opts, providers=active_providers)
        self.dec_out_names = [o.name for o in self.dec_sess.get_outputs()]

        print(
            f"[PaddleOCR-VL] Loaded INT4 ONNX sessions in {time.time() - t0:.2f}s (Providers: {active_providers})",
            file=sys.stderr,
            flush=True,
        )

    def gather_embeds(self, token_ids_2d: np.ndarray) -> np.ndarray:
        """Fast mmap lookup: [B, L] int64 -> [B, L, 1024] float32."""
        return np.ascontiguousarray(self.emb_table[token_ids_2d].astype(np.float32))

    def preprocess_bgr(self, img_bgr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Preprocesses BGR frame into NaViT flatten_patches [1, 576, 3, 14, 14] and grid_thw [[1, 24, 24]]."""
        rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        grid_t, grid_h, grid_w = 1, VISION_GRID_H, VISION_GRID_W
        rh, rw = grid_h * PATCH_SIZE, grid_w * PATCH_SIZE
        resized = cv2.resize(rgb, (rw, rh), interpolation=cv2.INTER_CUBIC)
        norm = (resized.astype(np.float32) / 255.0 - 0.5) / 0.5
        patches = norm.transpose(2, 0, 1)[None, ...]
        patches = patches.reshape(grid_t, 1, 3, grid_h, PATCH_SIZE, grid_w, PATCH_SIZE).transpose(0, 3, 5, 2, 1, 4, 6)
        flatten_patches = np.ascontiguousarray(
            patches.reshape(1, grid_t * grid_h * grid_w, 3, PATCH_SIZE, PATCH_SIZE),
            dtype=np.float32,
        )
        grid_thw = np.array([[grid_t, grid_h, grid_w]], dtype=np.int64)
        return flatten_patches, grid_thw

    def infer_bgr(self, img_bgr: np.ndarray, prompt: str = "Spotting:", max_new_tokens: int = 128) -> dict:
        orig_h, orig_w = img_bgr.shape[:2]
        t0 = time.time()

        flatten_patches, grid_thw = self.preprocess_bgr(img_bgr)
        img_embeds = self.vis_sess.run(None, {"pixel_values": flatten_patches, "image_grid_thw": grid_thw})[0]
        if img_embeds.ndim == 3:
            img_embeds = img_embeds[0]
        t_vis = time.time() - t0

        grid_t, grid_h, grid_w = int(grid_thw[0, 0]), int(grid_thw[0, 1]), int(grid_thw[0, 2])
        n_vis_tokens = (grid_t * grid_h * grid_w) // (MERGE_SIZE * MERGE_SIZE)

        chat_str = (
            "<|begin_of_sentence|>User: <|IMAGE_START|>"
            + ("<|IMAGE_PLACEHOLDER|>" * n_vis_tokens)
            + f"<|IMAGE_END|>{prompt}\nAssistant:\n"
        )
        ids = np.array([self.tokenizer.encode(chat_str, add_special_tokens=False).ids], dtype=np.int64)
        seq_len = ids.shape[1]

        inputs_embeds = self.gather_embeds(ids)
        img_mask = ids[0] == IMAGE_PLACEHOLDER_ID
        inputs_embeds[0, img_mask] = img_embeds[: int(np.sum(img_mask))]

        ed = int(np.where(img_mask)[0][0])
        llm_grid_h = grid_h // MERGE_SIZE
        llm_grid_w = grid_w // MERGE_SIZE
        pos_pre = np.broadcast_to(np.arange(ed, dtype=np.int64)[None, :], (3, ed))
        t_idx = np.zeros(llm_grid_h * llm_grid_w, dtype=np.int64)
        h_idx = np.repeat(np.arange(llm_grid_h, dtype=np.int64), llm_grid_w)
        w_idx = np.tile(np.arange(llm_grid_w, dtype=np.int64), llm_grid_h)
        pos_vis = np.stack([t_idx, h_idx, w_idx], axis=0) + ed
        st_post = ed + n_vis_tokens
        len_post = seq_len - st_post
        max_vis_pos = int(pos_vis.max()) + 1
        pos_post = np.broadcast_to(np.arange(len_post, dtype=np.int64)[None, :] + max_vis_pos, (3, len_post))
        pos_ids = np.concatenate([pos_pre, pos_vis, pos_post], axis=1)[:, None, :]

        feeds = {
            "inputs_embeds": inputs_embeds,
            "attention_mask": np.ones((1, seq_len), dtype=np.int64),
            "position_ids": pos_ids,
            "use_cache_branch": np.array([False], dtype=bool),
        }
        empty_kv = np.zeros((1, NUM_KV_HEADS, 0, HEAD_DIM), dtype=np.float32)
        for i in range(NUM_LAYERS):
            feeds[f"past_key_values.{i}.key"] = empty_kv
            feeds[f"past_key_values.{i}.value"] = empty_kv

        res = dict(zip(self.dec_out_names, self.dec_sess.run(self.dec_out_names, feeds)))
        next_tok = int(np.argmax(res["logits"][0, -1]))
        gen_ids = [next_tok]
        cur_pos = int(pos_ids.max()) + 1
        past_len = seq_len

        for _ in range(max_new_tokens - 1):
            if next_tok in (EOS_TOKEN_ID, IMAGE_END_ID):
                break
            emb_step = self.gather_embeds(np.array([[next_tok]], dtype=np.int64))
            step_feeds = {
                "inputs_embeds": emb_step,
                "attention_mask": np.ones((1, past_len + 1), dtype=np.int64),
                "position_ids": np.full((3, 1, 1), cur_pos, dtype=np.int64),
                "use_cache_branch": np.array([True], dtype=bool),
            }
            for i in range(NUM_LAYERS):
                step_feeds[f"past_key_values.{i}.key"] = res[f"present.{i}.key"]
                step_feeds[f"past_key_values.{i}.value"] = res[f"present.{i}.value"]
            res = dict(zip(self.dec_out_names, self.dec_sess.run(self.dec_out_names, step_feeds)))
            next_tok = int(np.argmax(res["logits"][0, -1]))
            gen_ids.append(next_tok)
            cur_pos += 1
            past_len += 1

        raw_text = self.tokenizer.decode(gen_ids, skip_special_tokens=False)
        detections = parse_paddleocr_vl_spotting(raw_text, orig_w, orig_h)
        total_sec = round(time.time() - t0, 2)

        return {
            "success": True,
            "width": orig_w,
            "height": orig_h,
            "vision_sec": round(t_vis, 2),
            "total_sec": total_sec,
            "tokens_generated": len(gen_ids),
            "raw_text": raw_text,
            "detections": detections,
        }


def _is_plausible_wm_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    w_img: int,
    h_img: int,
    label: str = "",
    source: str = "vlm",
) -> bool:
    """Filters impossible full-scene boxes and giant single-character hallucinations."""
    bw = float(x2 - x1)
    bh = float(y2 - y1)
    if bw < 8.0 or bh < 6.0:
        return False
    area_frac = (bw * bh) / max(1.0, float(w_img * h_img))
    is_vertical_edge_bar = (
        bw <= w_img * 0.14
        and bh <= h_img * 0.65
        and (x1 <= w_img * 0.14 or x2 >= w_img * 0.86)
    )
    max_h_frac = 0.65 if is_vertical_edge_bar else 0.36
    if bw > w_img * 0.48 or bh > h_img * max_h_frac or area_frac > 0.085:
        return False
    if "paddleocr" in (source or ""):
        alnum = re.sub(r"[^A-Za-z0-9@._]+", "", (label or "").strip())
        if len(alnum) <= 1 and (bw > 120 or bh > 90 or (bw * bh) > 6000):
            return False
    return True


def compute_temporal_hp_maps(
    frames_bgr: list[np.ndarray],
    sensitive: bool = False,
) -> dict:
    """Computes temporal mean/std, spatial high-pass median, SNR, and edge-sign agreement maps."""
    fh, fw = frames_bgr[0].shape[:2]
    scale = min(1.0, 960.0 / max(1, fw))
    if scale < 0.99:
        sw, sh = max(64, int(round(fw * scale))), max(64, int(round(fh * scale)))
        proc_frames = [cv2.resize(f, (sw, sh), interpolation=cv2.INTER_AREA) for f in frames_bgr]
        hp_k = (21, 21)
        lp_k = (11, 11)
    else:
        sw, sh = fw, fh
        proc_frames = frames_bgr
        hp_k = (41, 41)
        lp_k = (21, 21)

    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32) for f in proc_frames]
    stack = np.stack(grays, axis=0)
    std_map = np.std(stack, axis=0)
    mean_map = np.mean(stack, axis=0)

    gx = cv2.Sobel(mean_map, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(mean_map, cv2.CV_32F, 0, 1, ksize=3)
    edge_map = np.sqrt(gx * gx + gy * gy)

    norm_edge = np.clip(edge_map / (np.percentile(edge_map, 99.5) + 1e-5), 0.0, 1.0)
    std_denom = 42.0 if sensitive else 35.0
    norm_static = 1.0 - np.clip(std_map / std_denom, 0.0, 1.0)
    score_static = norm_edge * (norm_static ** 2)

    hps = [g - cv2.GaussianBlur(g, hp_k, 0) for g in grays]
    hp_stack = np.stack(hps, axis=0)
    med_hp = np.median(hp_stack, axis=0)
    mad_hp = np.median(np.abs(hp_stack - med_hp), axis=0) + 1.5
    snr_hp = np.abs(med_hp) / mad_hp

    gx_hp = cv2.Sobel(med_hp, cv2.CV_32F, 1, 0, ksize=3)
    gy_hp = cv2.Sobel(med_hp, cv2.CV_32F, 0, 1, ksize=3)
    grad_hp = np.sqrt(gx_hp * gx_hp + gy_hp * gy_hp)

    gx_stack = np.stack([cv2.Sobel(h_img, cv2.CV_32F, 1, 0, ksize=3) for h_img in hps], axis=0)
    gy_stack = np.stack([cv2.Sobel(h_img, cv2.CV_32F, 0, 1, ksize=3) for h_img in hps], axis=0)
    sign_thresh = 0.9 if sensitive else 1.8
    stroke_each = ((gx_stack * np.sign(gx_hp)) > sign_thresh) | ((gy_stack * np.sign(gy_hp)) > sign_thresh)
    agree = np.mean(stroke_each, axis=0)

    lp_frames = np.stack([cv2.GaussianBlur(g, lp_k, 0) for g in grays], axis=0)
    lp_med = np.median(lp_frames, axis=0)
    lp_spread = np.percentile(lp_frames, 85, axis=0) - np.percentile(lp_frames, 15, axis=0)
    moving_bg = np.abs(lp_frames - lp_med) > 22.0
    n_mov = np.sum(moving_bg, axis=0)
    agree_mov = np.sum(stroke_each & moving_bg, axis=0) / np.maximum(1, n_mov)

    return {
        "orig_w": fw,
        "orig_h": fh,
        "map_w": sw,
        "map_h": sh,
        "mean_map": mean_map,
        "std_map": std_map,
        "med_hp": med_hp,
        "snr_hp": snr_hp,
        "grad_hp": grad_hp,
        "agree": agree,
        "score_static": score_static,
        "lp_spread": lp_spread,
        "n_mov": n_mov,
        "agree_mov": agree_mov,
    }


def _expand_horizontal_wm_box(
    box_xyxy: list[int],
    hp_maps: dict,
    width: int,
    height: int,
) -> list[int]:
    """
    Extends partial OCR watermark words (e.g. 'Cut' -> 'Cutest Lands', 'Lands' -> 'Cutest Lands')
    along persistent high-pass stroke pixels on the same inner baseline row without bleeding into scene edges.
    """
    x1, y1, x2, y2 = [int(v) for v in box_xyxy]
    if not hp_maps:
        return [x1, y1, x2, y2]

    mw = int(hp_maps.get("map_w", width))
    mh = int(hp_maps.get("map_h", height))
    sx = mw / max(1.0, float(width))
    sy = mh / max(1.0, float(height))

    mx1 = max(0, min(mw - 1, int(round(x1 * sx))))
    mx2 = max(mx1 + 1, min(mw, int(round(x2 * sx))))
    my1 = max(0, min(mh - 1, int(round(y1 * sy))))
    my2 = max(my1 + 1, min(mh, int(round(y2 * sy))))

    orig_w = max(8, mx2 - mx1)
    by1 = max(0, my1 + 1 if (my2 - my1) > 8 else my1 - 2)
    by2 = min(mh, my2 - 1 if (my2 - my1) > 8 else my2 + 2)
    if by2 <= by1:
        return [x1, y1, x2, y2]

    snr = hp_maps["snr_hp"][by1:by2, :]
    agree = hp_maps["agree"][by1:by2, :]
    mhp = np.abs(hp_maps["med_hp"][by1:by2, :])
    col_hit = np.max((snr > 0.96) & (agree >= 0.72) & (mhp > 1.10), axis=0)

    max_gap = max(6, int(round(16 * sx)))
    max_extend = min(int(round(250 * sx)), int(orig_w * 2.2) + int(round(60 * sx)))

    new_mx1 = mx1
    gap = 0
    for cx in range(mx1 - 1, max(-1, mx1 - max_extend), -1):
        if col_hit[cx]:
            new_mx1 = cx
            gap = 0
        else:
            gap += 1
            if gap > max_gap:
                break

    new_mx2 = mx2
    gap = 0
    for cx in range(mx2, min(mw, mx2 + max_extend)):
        if col_hit[cx]:
            new_mx2 = cx + 1
            gap = 0
        else:
            gap += 1
            if gap > max_gap:
                break

    new_x1 = x1 if new_mx1 == mx1 else max(0, int(round(new_mx1 / sx)))
    new_x2 = x2 if new_mx2 == mx2 else min(width, int(round(new_mx2 / sx)))
    if (new_x2 - new_x1) > width * 0.44:
        return [x1, y1, x2, y2]
    return [new_x1, y1, new_x2, y2]


def compute_temporal_static_edge_boxes(
    frames_bgr: list[np.ndarray],
    width: int,
    height: int,
    sensitive: bool = False,
    hp_maps: dict | None = None,
) -> list[dict]:
    """
    Analyzes extracted frames to find persistent graphic logos / translucent watermarks:
      1. Opaque corner/band/sidebar logos via Sobel edge on temporal mean + low intensity variance.
      2. Faint semi-transparent watermarks (e.g., Cutest Lands, TMAX, MIM cctv, CMC) via
         Spatial High-Pass Temporal Median + Sign-Consistent Gradient Persistence + multi-frame background shift.
    """
    if len(frames_bgr) < 2:
        return []

    if hp_maps is None:
        uniq = [frames_bgr[0]]
        for fr in frames_bgr[1:]:
            if fr is not None and fr.shape == uniq[-1].shape:
                if float(np.mean(np.abs(fr.astype(np.float32) - uniq[-1].astype(np.float32)))) >= 0.65:
                    uniq.append(fr)
        if len(uniq) < 2:
            return []
        frames_bgr = uniq
        hp_maps = compute_temporal_hp_maps(frames_bgr, sensitive=sensitive)

    n_frames = max(2, len(frames_bgr))
    min_mov = min(4, max(1, n_frames - 1))

    mw = int(hp_maps.get("map_w", width))
    mh = int(hp_maps.get("map_h", height))
    inv_sx = width / max(1.0, float(mw))
    inv_sy = height / max(1.0, float(mh))

    mean_map = hp_maps["mean_map"]
    std_map = hp_maps["std_map"]
    med_hp = hp_maps["med_hp"]
    snr_hp = hp_maps["snr_hp"]
    grad_hp = hp_maps["grad_hp"]
    agree = hp_maps["agree"]
    score_static = hp_maps["score_static"]
    n_mov = hp_maps["n_mov"]
    agree_mov = hp_maps["agree_mov"]

    band_mask = np.zeros((mh, mw), dtype=bool)
    sidebar_mask = np.zeros((mh, mw), dtype=bool)
    corner_pocket_mask = np.zeros((mh, mw), dtype=bool)

    if sensitive:
        corner_y = np.zeros((mh, mw), dtype=bool)
        corner_y[: int(mh * 0.24), :] = True
        corner_y[int(mh * 0.74) :, :] = True
        corner_x = np.zeros((mh, mw), dtype=bool)
        corner_x[:, : int(mw * 0.26)] = True
        corner_x[:, int(mw * 0.74) :] = True
        corner_pocket_mask = corner_y & corner_x

        full_strip_mask = np.zeros((mh, mw), dtype=bool)
        full_strip_mask[: int(mh * 0.20), :] = True
        full_strip_mask[int(mh * 0.76) :, :] = True
        full_strip_mask[:, : int(mw * 0.10)] = True
        full_strip_mask[:, int(mw * 0.90) :] = True
        band_mask = corner_pocket_mask | full_strip_mask

        # Verified smooth/blurred pillarbox sidebar (>= 5/5 vertical seam slices + >= 65% low-gradient smooth background)
        dx_map = np.abs(cv2.Sobel(mean_map, cv2.CV_32F, 1, 0, ksize=3))
        dy_map = np.abs(cv2.Sobel(mean_map, cv2.CV_32F, 0, 1, ksize=3))
        grad_mean_mag = np.sqrt(dx_map * dx_map + dy_map * dy_map)
        band_slices = np.linspace(int(mh * 0.10), int(mh * 0.90), 6, dtype=int)
        slice_hits = np.zeros(mw, dtype=np.int32)
        for s_idx in range(len(band_slices) - 1):
            col_m = dx_map[band_slices[s_idx] : band_slices[s_idx + 1], :].mean(axis=0)
            slice_hits += (col_m > 22.0).astype(np.int32)
        left_bars = [ix for ix in range(int(mw * 0.06), int(mw * 0.36)) if slice_hits[ix] >= 5]
        right_bars = [ix for ix in range(int(mw * 0.64), int(mw * 0.94)) if slice_hits[ix] >= 5]
        lp = min(left_bars) if left_bars else None
        rp = max(right_bars) if right_bars else None
        pad_in = max(8, int(round(18 * mw / max(1.0, float(width)))))
        if lp is not None and lp > pad_in + 8:
            reg_grad = grad_mean_mag[:, : max(1, lp - pad_in)]
            if float(np.percentile(reg_grad, 65)) < 6.0:
                sidebar_mask[:, : max(0, lp - pad_in)] = True
        if rp is not None and (mw - rp) > pad_in + 8:
            reg_grad = grad_mean_mag[:, min(mw - 1, rp + pad_in) :]
            if float(np.percentile(reg_grad, 65)) < 6.0:
                sidebar_mask[:, min(mw, rp + pad_in) :] = True

        corner_translucent = (
            (snr_hp > 1.45)
            & (np.abs(med_hp) > 1.80)
            & (grad_hp > 7.0)
            & (agree >= 0.88)
            & corner_pocket_mask
            & (n_mov >= min_mov)
            & (agree_mov >= 0.86)
        )
        strip_translucent = (
            (snr_hp > 1.55)
            & (np.abs(med_hp) > 2.00)
            & (grad_hp > 8.5)
            & (agree >= 0.92)
            & (full_strip_mask & (~corner_pocket_mask))
            & (n_mov >= min_mov)
            & (agree_mov >= 0.88)
        )
        sidebar_hit = (
            sidebar_mask
            & (n_mov >= max(1, min_mov - 1))
            & (agree_mov >= 0.80)
            & (
                (score_static > 0.50)
                | ((snr_hp > 1.70) & (np.abs(med_hp) > 2.5) & (grad_hp > 10.5) & (agree >= 0.88))
            )
        )
        opaque_corner_hit = band_mask & (score_static > 0.58) & (std_map < 9.5) & (n_mov >= min_mov) & (agree_mov >= 0.86)
        translucent_hit = corner_translucent | strip_translucent
        opaque_hit = sidebar_hit | opaque_corner_hit
    else:
        band_mask[: int(mh * 0.22), :] = True
        band_mask[int(mh * 0.78) :, :] = True
        translucent_hit = (
            (snr_hp > 1.35)
            & (np.abs(med_hp) > 2.0)
            & (grad_hp > 7.5)
            & (agree >= 0.80)
            & band_mask
            & (n_mov >= min(2, min_mov))
            & (agree_mov >= 0.78)
        )
        opaque_hit = (score_static > 0.45) & band_mask & (n_mov >= min(2, min_mov)) & (agree_mov >= 0.75)

    wm_mask = ((opaque_hit | translucent_hit).astype(np.uint8)) * 255
    kw = max(5, int(round(15 * mw / max(1.0, float(width)))) | 1)
    kh = max(3, int(round(5 * mh / max(1.0, float(height)))) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, kh))
    closed = cv2.morphologyEx(wm_mask, cv2.MORPH_CLOSE, kernel, iterations=1)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    static_boxes = []
    min_area = max(65 if mw < width else 260, int(mw * mh * (0.00025 if sensitive else 0.00028)))
    max_area = int(mw * mh * 0.045)

    for c in contours:
        mx_c, my_c, mw_c, mh_c = cv2.boundingRect(c)
        area = mw_c * mh_c
        if not (min_area <= area <= max_area and (mw_c / max(1, mh_c)) >= 0.15):
            continue
        if mw_c > mw * 0.36 or mh_c > mh * 0.55:
            continue
        if mh_c > mh * 0.24 and mw_c < int(round(65 * mw / max(1.0, float(width)))) and mx_c > mw * 0.12 and (mx_c + mw_c) < mw * 0.88:
            continue
        x = int(round(mx_c * inv_sx))
        y = int(round(my_c * inv_sy))
        w = int(round(mw_c * inv_sx))
        h = int(round(mh_c * inv_sy))
        pad_x = max(10 if sensitive else 8, int(width * (0.008 if sensitive else 0.006)))
        pad_y = max(10 if sensitive else 8, int(height * (0.008 if sensitive else 0.006)))
        px1 = max(0, x - pad_x)
        py1 = max(0, y - pad_y)
        px2 = min(width, x + w + pad_x)
        py2 = min(height, y + h + pad_y)
        if not _is_plausible_wm_box(px1, py1, px2, py2, width, height, source="temporal_edge_persistence"):
            continue
        static_boxes.append({
            "source": "temporal_edge_persistence",
            "type": "box",
            "label": "static_graphic_logo",
            "norm_box": [round(px1 / width, 4), round(py1 / height, 4), round(px2 / width, 4), round(py2 / height, 4)],
            "pixel_box_xyxy": [px1, py1, px2, py2],
            "pixel_box": [px1, py1, px2 - px1, py2 - py1],
            "confidence": 0.88,
        })

    return static_boxes


def _clahe_boost_bgr(img_bgr: np.ndarray, clip_limit: float = 3.5) -> np.ndarray:
    """Enhances local contrast via LAB-space CLAHE to reveal ultra-faint watermarks."""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8))
    l_boost = clahe.apply(l_ch)
    return cv2.cvtColor(cv2.merge([l_boost, a_ch, b_ch]), cv2.COLOR_LAB2BGR)


def _highpass_boost_bgr(img_bgr: np.ndarray, gain: float = 2.6) -> np.ndarray:
    """Amplifies high-frequency text/watermark strokes over smooth/dark backgrounds."""
    f = img_bgr.astype(np.float32)
    low = cv2.GaussianBlur(f, (25, 25), 0)
    boosted = np.clip(f + gain * (f - low), 0, 255).astype(np.uint8)
    return _clahe_boost_bgr(boosted, clip_limit=3.0)


def _map_crop_detections(dets: list[dict], crop_x: int, crop_y: int, full_w: int, full_h: int) -> list[dict]:
    mapped = []
    for d in dets:
        bx1, by1, bx2, by2 = d["pixel_box_xyxy"]
        fx1 = max(0, min(full_w - 2, crop_x + bx1))
        fy1 = max(0, min(full_h - 2, crop_y + by1))
        fx2 = max(fx1 + 2, min(full_w, crop_x + bx2))
        fy2 = max(fy1 + 2, min(full_h, crop_y + by2))
        src = d.get("source", "paddleocr_vl")
        lbl = d.get("label", "")
        if not _is_plausible_wm_box(fx1, fy1, fx2, fy2, full_w, full_h, label=lbl, source=src):
            continue
        nd = dict(d)
        nd["norm_box"] = [round(fx1 / full_w, 4), round(fy1 / full_h, 4), round(fx2 / full_w, 4), round(fy2 / full_h, 4)]
        nd["pixel_box_xyxy"] = [fx1, fy1, fx2, fy2]
        nd["pixel_box"] = [fx1, fy1, fx2 - fx1, fy2 - fy1]
        if "pixel_polygon" in d:
            nd["pixel_polygon"] = [[crop_x + p[0], crop_y + p[1]] for p in d["pixel_polygon"]]
        mapped.append(nd)
    return mapped


def box_iou_xyxy(a: list[float], b: list[float]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(area_a, area_b)


def extract_and_analyze_video(
    video_path: str,
    paddle_engine: PaddleOCRVLOnnxEngine | None = None,
    use_locate_anything: bool = False,
    num_samples: int = 4,
    padding_px: int = 8,
    out_dir: str | None = None,
    sensitive: bool = False,
    la_engine=None,
    track_moving: bool = False,
) -> dict:
    """
    Extracts representative frames from video, runs PaddleOCR-VL Spotting (+ Temporal Edge Persistence
    and optional LocateAnything-3B graphic grounding), consolidates static regions vs moving trajectories,
    and returns a unified multi-region shield & inpaint manifest.
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise FileNotFoundError(f"Cannot open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    duration = total_frames / fps

    if sensitive and num_samples < 8:
        num_samples = 8

    ratios = np.linspace(0.06 if sensitive else 0.08, 0.94 if sensitive else 0.92, max(2, num_samples))
    target_map = {}
    for idx, r in enumerate(ratios):
        t_sec = round(float(duration * r), 3)
        f_idx = max(0, min(total_frames - 1, int(round(t_sec * fps))))
        if f_idx not in target_map:
            target_map[f_idx] = (idx, t_sec)
    sample_entries = []
    frames_bgr = []
    max_target = max(target_map) if target_map else 0
    fi = 0
    while fi <= max_target:
        if fi in target_map:
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            idx, t_sec = target_map[fi]
            sample_entries.append({"sample_index": idx, "frame": fi, "time_sec": t_sec, "bgr": frame})
            frames_bgr.append(frame)
        else:
            if not cap.grab():
                break
        fi += 1
    cap.release()

    if not sample_entries:
        raise RuntimeError(f"Could not extract any frames from: {video_path}")

    if paddle_engine is None:
        paddle_engine = PaddleOCRVLOnnxEngine()

    if use_locate_anything and la_engine is None:
        try:
            from locate_anything_engine import LocateAnythingOnnxEngine
            la_engine = LocateAnythingOnnxEngine()
        except Exception as e:
            print(f"[Warning] LocateAnything-3B unavailable ({e}); continuing with PaddleOCR-VL.", file=sys.stderr)

    hp_maps = compute_temporal_hp_maps(frames_bgr, sensitive=sensitive)

    per_frame_detections = []
    if sensitive and len(sample_entries) >= 6:
        # 2 distinct full frames (head & tail) to detect moving overlays, plus temporal-median CLAHE/HP crops
        vlm_sample_entries = [sample_entries[1], sample_entries[-2]]
    else:
        vlm_sample_entries = sample_entries

    for e_i, entry in enumerate(vlm_sample_entries):
        f_bgr = entry["bgr"]
        res = paddle_engine.infer_bgr(f_bgr, prompt="Spotting:", max_new_tokens=96)
        dets = [
            d for d in list(res["detections"])
            if _is_plausible_wm_box(*d["pixel_box_xyxy"], width, height, label=d.get("label", ""), source=d.get("source", "paddleocr_vl"))
        ]

        if la_engine is not None and (not sensitive and e_i == 0):
            la_res = la_engine.infer_bgr(
                f_bgr,
                task_type="Grounding",
                category="watermark, channel logo, sticker",
                max_new_tokens=32,
            )
            for ld in la_res.get("detections", []):
                if ld.get("type") == "box":
                    bx1, by1, bx2, by2 = ld["pixel_box"]
                    if not _is_plausible_wm_box(bx1, by1, bx2, by2, width, height, label=ld.get("label", ""), source="locate_anything_3b"):
                        continue
                    dets.append({
                        "source": "locate_anything_3b",
                        "type": "box",
                        "label": ld.get("label", "logo"),
                        "norm_box": ld["norm_box"],
                        "pixel_box_xyxy": [bx1, by1, bx2, by2],
                        "pixel_box": [bx1, by1, max(2, bx2 - bx1), max(2, by2 - by1)],
                        "confidence": 0.88,
                    })

        per_frame_detections.append({
            "frame": entry["frame"],
            "time_sec": entry["time_sec"],
            "elapsed_sec": res["total_sec"],
            "raw_text": res["raw_text"],
            "detections": dets,
        })

    # Sensitive mode: contrast-enhanced temporal-median + zoomed corner/bottom/side crops
    if sensitive and len(frames_bgr) >= 3:
        med_bgr = np.median(np.stack(frames_bgr, axis=0), axis=0).astype(np.uint8)
        med_clahe = _clahe_boost_bgr(med_bgr, clip_limit=3.8)
        med_hp = _highpass_boost_bgr(med_bgr, gain=2.8)
        extra_dets = []

        for tag_img in (med_clahe,):
            m_res = paddle_engine.infer_bgr(tag_img, prompt="Spotting:", max_new_tokens=96)
            for d in m_res["detections"]:
                if not _is_plausible_wm_box(*d["pixel_box_xyxy"], width, height, label=d.get("label", ""), source="paddleocr_vl_clahe"):
                    continue
                nd = dict(d)
                nd["source"] = "paddleocr_vl_clahe"
                nd["confidence"] = 0.92
                extra_dets.append(nd)

            if la_engine is not None and tag_img is med_clahe:
                la_m = la_engine.infer_bgr(
                    tag_img,
                    task_type="Grounding",
                    category="watermark, channel logo, sticker",
                    max_new_tokens=32,
                )
                for ld in la_m.get("detections", []):
                    if ld.get("type") == "box":
                        bx1, by1, bx2, by2 = ld["pixel_box"]
                        if not _is_plausible_wm_box(bx1, by1, bx2, by2, width, height, label=ld.get("label", ""), source="locate_anything_3b_clahe"):
                            continue
                        extra_dets.append({
                            "source": "locate_anything_3b_clahe",
                            "type": "box",
                            "label": ld.get("label", "logo"),
                            "norm_box": ld["norm_box"],
                            "pixel_box_xyxy": [bx1, by1, bx2, by2],
                            "pixel_box": [bx1, by1, max(2, bx2 - bx1), max(2, by2 - by1)],
                            "confidence": 0.86,
                        })

        # High-resolution zoomed corner/edge crops on med_hp + center crop on med_clahe
        crop_specs = [
            (0, 0, int(width * 0.42), int(height * 0.36), med_hp),                                 # Top-Left
            (int(width * 0.58), 0, width, int(height * 0.36), med_hp),                             # Top-Right
            (0, int(height * 0.60), int(width * 0.45), height, med_hp),                            # Bottom-Left
            (int(width * 0.55), int(height * 0.60), width, height, med_hp),                        # Bottom-Right
            (int(width * 0.22), int(height * 0.68), int(width * 0.78), height, med_hp),            # Bottom-Center
            (int(width * 0.25), 0, int(width * 0.75), int(height * 0.22), med_hp),                 # Top-Center
            (int(width * 0.20), int(height * 0.16), int(width * 0.80), int(height * 0.86), med_clahe),  # Center soft overlay
        ]
        for cx1, cy1, cx2, cy2, src_img in crop_specs:
            crop_img = src_img[cy1:cy2, cx1:cx2]
            c_res = paddle_engine.infer_bgr(crop_img, prompt="Spotting:", max_new_tokens=64)
            mapped = _map_crop_detections(c_res["detections"], cx1, cy1, width, height)
            for md in mapped:
                md["source"] = "paddleocr_vl_zoom_crop"
                md["confidence"] = 0.90
                extra_dets.append(md)

        if extra_dets:
            per_frame_detections.append({
                "frame": sample_entries[0]["frame"],
                "time_sec": 0.0,
                "elapsed_sec": 0.0,
                "raw_text": "[temporal_median_clahe_zoom]",
                "detections": extra_dets,
            })
            per_frame_detections.append({
                "frame": sample_entries[-1]["frame"],
                "time_sec": round(duration, 3),
                "elapsed_sec": 0.0,
                "raw_text": "[temporal_median_clahe_zoom_end]",
                "detections": extra_dets,
            })

    # Expand partial OCR text boxes along persistent horizontal high-pass strokes (e.g. Cut -> Cutest Lands)
    for pf in per_frame_detections:
        for d in pf["detections"]:
            if "paddleocr" in d.get("source", "") and (d.get("label") or "").strip():
                exp_xyxy = _expand_horizontal_wm_box(d["pixel_box_xyxy"], hp_maps, width, height)
                if _is_plausible_wm_box(*exp_xyxy, width, height, label=d.get("label", ""), source=d.get("source", "")):
                    d["pixel_box_xyxy"] = exp_xyxy
                    d["pixel_box"] = [exp_xyxy[0], exp_xyxy[1], exp_xyxy[2] - exp_xyxy[0], exp_xyxy[3] - exp_xyxy[1]]
                    d["norm_box"] = [round(exp_xyxy[0] / width, 4), round(exp_xyxy[1] / height, 4), round(exp_xyxy[2] / width, 4), round(exp_xyxy[3] / height, 4)]

    static_edge_dets = compute_temporal_static_edge_boxes(frames_bgr, width, height, sensitive=sensitive, hp_maps=hp_maps)

    clusters = []
    for pf in per_frame_detections:
        t_sec = pf["time_sec"]
        f_idx = pf["frame"]
        for d in pf["detections"]:
            box_xyxy = d["pixel_box_xyxy"]
            lbl = (d.get("label") or "").strip().lower()
            matched_cluster = None
            for cl in clusters:
                iou = box_iou_xyxy(box_xyxy, cl["union_xyxy"])
                same_text = bool(lbl and len(lbl) >= 3 and lbl not in ("text", "logo", "watermark") and lbl == cl["label_norm"])
                u = cl["union_xyxy"]
                gap_x = max(0, max(u[0], box_xyxy[0]) - min(u[2], box_xyxy[2]))
                gap_y = max(0, max(u[1], box_xyxy[1]) - min(u[3], box_xyxy[3]))
                nearby_stack = (
                    "paddleocr" in cl["source"]
                    and "paddleocr" in d.get("source", "")
                    and gap_x <= 24
                    and gap_y <= 32
                    and (max(u[2], box_xyxy[2]) - min(u[0], box_xyxy[0])) <= width * 0.44
                )
                if iou >= 0.35 or same_text or nearby_stack:
                    matched_cluster = cl
                    break
            if matched_cluster is None:
                clusters.append({
                    "label": d.get("label", "watermark"),
                    "label_norm": lbl,
                    "source": d.get("source", "paddleocr_vl"),
                    "union_xyxy": list(box_xyxy),
                    "observations": [{
                        "frame": f_idx,
                        "time_sec": t_sec,
                        "box_xyxy": list(box_xyxy),
                        "confidence": d.get("confidence", 0.95),
                    }],
                })
            else:
                u = matched_cluster["union_xyxy"]
                matched_cluster["union_xyxy"] = [
                    min(u[0], box_xyxy[0]),
                    min(u[1], box_xyxy[1]),
                    max(u[2], box_xyxy[2]),
                    max(u[3], box_xyxy[3]),
                ]
                matched_cluster["observations"].append({
                    "frame": f_idx,
                    "time_sec": t_sec,
                    "box_xyxy": list(box_xyxy),
                    "confidence": d.get("confidence", 0.95),
                })

    for sd in static_edge_dets:
        s_xyxy = sd["pixel_box_xyxy"]
        merged_static = False
        for cl in clusters:
            u = cl["union_xyxy"]
            gap_x = max(0, max(u[0], s_xyxy[0]) - min(u[2], s_xyxy[2]))
            gap_y = max(0, max(u[1], s_xyxy[1]) - min(u[3], s_xyxy[3]))
            if box_iou_xyxy(s_xyxy, u) >= 0.15 or (gap_x <= 28 and gap_y <= 28):
                # Expand VLM word box to encompass outer static badge ring if contiguous
                nu = [min(u[0], s_xyxy[0]), min(u[1], s_xyxy[1]), max(u[2], s_xyxy[2]), max(u[3], s_xyxy[3])]
                if _is_plausible_wm_box(*nu, width, height, source=cl["source"]):
                    cl["union_xyxy"] = nu
                    merged_static = True
                    break
        if merged_static:
            continue
        clusters.append({
            "label": sd["label"],
            "label_norm": sd["label"],
            "source": sd["source"],
            "union_xyxy": list(s_xyxy),
            "observations": [
                {"frame": 0, "time_sec": 0.0, "box_xyxy": list(s_xyxy), "confidence": sd["confidence"]},
                {"frame": total_frames - 1, "time_sec": round(duration, 3), "box_xyxy": list(s_xyxy), "confidence": sd["confidence"]},
            ],
        })

    eff_pad = max(padding_px, 12) if sensitive else padding_px
    shield_jobs = []
    sample_step_sec = duration / max(1, len(sample_entries))

    for idx, cl in enumerate(clusters):
        obs = sorted(cl["observations"], key=lambda o: o["time_sec"])
        dedup_obs = []
        for o in obs:
            if not dedup_obs or abs(o["time_sec"] - dedup_obs[-1]["time_sec"]) > 0.001:
                dedup_obs.append(o)
            else:
                prev_b = dedup_obs[-1]["box_xyxy"]
                cur_b = o["box_xyxy"]
                dedup_obs[-1]["box_xyxy"] = [
                    min(prev_b[0], cur_b[0]),
                    min(prev_b[1], cur_b[1]),
                    max(prev_b[2], cur_b[2]),
                    max(prev_b[3], cur_b[3]),
                ]

        centers_x = [0.5 * (o["box_xyxy"][0] + o["box_xyxy"][2]) for o in dedup_obs]
        centers_y = [0.5 * (o["box_xyxy"][1] + o["box_xyxy"][3]) for o in dedup_obs]
        max_shift = math.hypot(max(centers_x) - min(centers_x), max(centers_y) - min(centers_y))
        is_static = max_shift <= max(18.0, width * 0.015)

        ux1, uy1, ux2, uy2 = cl["union_xyxy"]
        bw_u, bh_u = ux2 - ux1, uy2 - uy1
        is_corner_badge = (
            "paddleocr" in cl["source"]
            and (len(dedup_obs) >= 2 or cl.get("obs_count", 1) >= 2)
            and ((ux1 + ux2) < width * 0.52 or (ux1 + ux2) > width * 1.48)
            and ((uy1 + uy2) < height * 0.56 or (uy1 + uy2) > height * 1.44)
            and 0.8 <= (bw_u / max(1, bh_u)) <= 4.5
            and bh_u >= 40
        )
        pad_extra_y = max(eff_pad, 62) if is_corner_badge else eff_pad
        pad_extra_x = max(eff_pad, 58) if is_corner_badge else eff_pad
        px1 = max(1, ux1 - pad_extra_x)
        py1 = max(1, uy1 - pad_extra_y)
        px2 = min(width - 1, ux2 + pad_extra_x)
        py2 = min(height - 1, uy2 + pad_extra_y)
        init_box = [int(px1), int(py1), int(max(4, px2 - px1)), int(max(4, py2 - py1))]

        if len(dedup_obs) >= max(2, len(vlm_sample_entries) - 1) or cl["source"] == "temporal_edge_persistence":
            start_sec = 0.0
            end_sec = round(duration, 3)
        else:
            start_sec = round(max(0.0, dedup_obs[0]["time_sec"] - sample_step_sec * 0.75), 3)
            end_sec = round(min(duration, dedup_obs[-1]["time_sec"] + sample_step_sec * 0.75), 3)

        keyframes = []
        for o in dedup_obs:
            bx1, by1, bx2, by2 = o["box_xyxy"]
            kx1 = max(1, bx1 - eff_pad)
            ky1 = max(1, by1 - eff_pad)
            kx2 = min(width - 1, bx2 + eff_pad)
            ky2 = min(height - 1, by2 + eff_pad)
            keyframes.append({
                "frame": int(o["frame"]),
                "time_sec": round(float(o["time_sec"]), 3),
                "box": [int(kx1), int(ky1), int(max(4, kx2 - kx1)), int(max(4, ky2 - ky1))],
                "confidence": float(o["confidence"]),
            })

        if (not is_static) and track_moving and keyframes:
            try:
                from shield_tracker import track_moving_roi
            except ImportError:
                try:
                    from .shield_tracker import track_moving_roi
                except ImportError:
                    track_moving_roi = None
            if track_moving_roi is not None:
                try:
                    mil_kfs = track_moving_roi(video_path, keyframes[0]["box"], sample_step=2)
                    if mil_kfs:
                        keyframes = mil_kfs
                except Exception:
                    pass

        cx_norm = (px1 + px2) / (2.0 * width)
        cy_norm = (py1 + py2) / (2.0 * height)
        is_corner = (cy_norm < 0.22 or cy_norm > 0.78) and (cx_norm < 0.30 or cx_norm > 0.70)
        is_graphic_sticker = cl["source"] in ("temporal_edge_persistence", "locate_anything_3b", "locate_anything_3b_clahe")
        recommended_mode = "delogo" if (is_static and (is_corner or is_graphic_sticker)) else "stroke_inpaint"

        safe_slug = re.sub(r"[^a-zA-Z0-9]+", "_", cl["label"])[:20].strip("_") or "wm"
        shield_jobs.append({
            "job_id": f"region_{idx + 1:02d}_{safe_slug}",
            "label": cl["label"],
            "detector_source": cl["source"],
            "mode": recommended_mode,
            "is_static": is_static,
            "start_sec": start_sec,
            "end_sec": end_sec,
            "initial_box": init_box,
            "norm_box": [round(px1 / width, 4), round(py1 / height, 4), round(px2 / width, 4), round(py2 / height, 4)],
            "keyframe_trajectory": keyframes,
        })

    manifest = {
        "source_file": str(Path(video_path).resolve()).replace("\\", "/"),
        "created_at": Path(video_path).name,
        "duration_seconds": round(duration, 3),
        "fps": round(fps, 3),
        "total_frames": total_frames,
        "video_dimensions": {"width": width, "height": height},
        "engine": "PaddleOCR-VL-1.5-ONNX-INT4" + ("+LocateAnything-3B" if la_engine else "") + ("+Sensitive" if sensitive else ""),
        "frames_extracted": [
            {
                "frame": pf["frame"],
                "time_sec": pf["time_sec"],
                "elapsed_sec": pf["elapsed_sec"],
                "raw_text": pf["raw_text"],
                "detections": pf["detections"],
            }
            for pf in per_frame_detections
        ],
        "shield_jobs": shield_jobs,
    }

    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        out_json = os.path.join(out_dir, f"{Path(video_path).stem}_paddleocr_vl_manifest.json")
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)

    return manifest


def main():
    ap = argparse.ArgumentParser(description="PaddleOCR-VL-1.5 Local ONNX INT4 Watermark/Logo/Text Spotting Engine")
    ap.add_argument("--video", "-v", help="Input video path to extract frames and detect watermarks/logos/text")
    ap.add_argument("--image", "-i", help="Single image path for Spotting / OCR")
    ap.add_argument("--prompt", default="Spotting:", choices=["Spotting:", "OCR:"], help="Task prompt for PaddleOCR-VL")
    ap.add_argument("--samples", type=int, default=4, help="Number of frames to extract across video (default: 4)")
    ap.add_argument("--with-locate-anything", action="store_true", help="Also run LocateAnything-3B for non-text graphic logos")
    ap.add_argument("--sensitive", action="store_true", help="Boost sensitivity (CLAHE + HighPass + zoomed corner crops + lower faint edge thresholds)")
    ap.add_argument("--out-dir", "-o", default=r"E:\.cache\paddleocr_vl_test", help="Output directory for JSON and visual sheets")
    args = ap.parse_args()

    engine = PaddleOCRVLOnnxEngine()

    if args.image:
        img = cv2.imread(args.image)
        if img is None:
            raise FileNotFoundError(f"Cannot read image: {args.image}")
        res = engine.infer_bgr(img, prompt=args.prompt)
        os.makedirs(args.out_dir, exist_ok=True)
        vis = img.copy()
        for d in res["detections"]:
            x, y, w, h = d["pixel_box"]
            cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
            cv2.putText(vis, f"{d['label']}", (x, max(20, y - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        vis_path = os.path.join(args.out_dir, f"{Path(args.image).stem}_paddleocr_vl.jpg")
        cv2.imwrite(vis_path, vis)
        res["visual_path"] = vis_path
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.video:
        manifest = extract_and_analyze_video(
            video_path=args.video,
            paddle_engine=engine,
            use_locate_anything=args.with_locate_anything,
            num_samples=args.samples,
            out_dir=args.out_dir,
            sensitive=args.sensitive,
        )
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
