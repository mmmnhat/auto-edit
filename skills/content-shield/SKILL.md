---
name: content-shield
description: Direct video watermark, logo, sticker, and text spotting & removal via PaddleOCR-VL-1.5 ONNX INT4, LocateAnything-3B ONNX INT4, Temporal Edge Persistence (--sensitive), and Hybrid NVENC Delogo / Tiled Telea Stroke Inpainting. Replaces Premiere Pro Mask2 timeline blurring across D:\hey cat (Hey CAT), D:\aw (Animal Whoops), and D:\risa (Risa Go). Use when the user wants to "che watermark", "che logo", "xóa logo", "làm mờ logo", "che vết thương", "content shield", "delogo", or "blur video".
---

# Content Shield v2.1: Direct AI Spotting & NVENC Inpainting Engine

`content-shield` detects, tracks, and removes watermarks, channel logos, stickers, timestamps, burned-in captions, and emojis **directly inside `.mp4` video streams**, replacing Premiere Pro `AE.ADBE AEMask2` + `AE.Impact_Blur_FX` timeline blurring.

It is the mandatory watermark-removal standard for the 3 `D:\` channels:
- **Hey CAT** (`D:\hey cat`)
- **Animal Whoops** (`D:\aw`)
- **Risa Go** (`D:\risa`)

---

## Architecture & Detection Stack

```
+-----------------------------------------------------------------------+
|                       Video Input / Clips Folder                      |
+-----------------------------------------------------------------------+
                                   |
              [1. Multi-Point Frame Sampling (8%..92% / 6%..94%)]
                                   |
        +--------------------------+--------------------------+
        |                                                     |
[2A. PaddleOCR-VL-1.5 ONNX INT4]             [2B. LocateAnything-3B + Temporal Edge]
 • Prompt: "Spotting:"                        • --with-locate-anything: "watermark, channel logo, sticker"
 • 4-vertex polygon <|LOC_x|><|LOC_y|>        • Temporal Edge Persistence (Sobel + High-Pass Median)
 • Text watermarks, IDs, hard-subs            • --sensitive: CLAHE (3.8) + HighPass (2.8) + 7 Zoom Crops
                                              • Symmetric Pillar Sidebar Sticker Detection
        |                                                     |
        +--------------------------+--------------------------+
                                   |
        [3. Horizontal Stroke Expansion, Corner Badge Pad & Clustering]
         • _expand_horizontal_wm_box + is_corner_badge + TrackerMIL (--track)
                                   |
        [4. Direct Video Inpainting & Hardware Rendering (h264_nvenc)]
         • hybrid_auto (default): static corners/stickers -> FFmpeg delogo;
           text/captions/moving overlays -> tiled stroke_inpaint (INPAINT_TELEA r=6)
         • Optional privacy masks: gaussian_blur, mosaic, solid_mask
```

### Models & Local ONNX Runtime
- **Primary (`PaddleOCR-VL-1.5` ONNX INT4):** `lbm364dl/PaddleOCR-VL-1.5-ONNX` (`E:\.cache\paddleocr_vl_onnx_int4`), prompt `"Spotting:"`.
- **Supplementary (`LocateAnything-3B` ONNX INT4):** `Reza2kn/LocateAnything-3B-ONNX-WebGPU-INT4` (`E:\.cache\locateanything_onnx_int4`), enabled with `--with-locate-anything` for non-text graphic logos & stickers.
- **GPU Acceleration:** Automatically registers CUDA 12 / cuDNN 9 DLLs from `D:\AgentMoment_v1.0.8_Client\AgentMoment_v1.0\automm\Lib\site-packages\torch\lib` so `onnxruntime` runs on RTX 3060 GPU alongside FFmpeg `h264_nvenc`.

---

## Direct Removal Modes (`hybrid_auto` Default)

1. **`hybrid_auto` (Default):**
   - Routes static 4-corner logos and static graphic stickers (`temporal_edge_persistence`, `locate_anything_3b`) to **FFmpeg `delogo`**.
   - Routes text watermarks, subtitles, mid-screen captions, and moving overlays to **Tiled `stroke_inpaint`**.
2. **`stroke_inpaint`:**
   - Uses horizontal strip tiling in `extract_stroke_mask` (Morphological Top-Hat / Black-Hat + Sobel, adaptive percentile threshold clamped `8..20`, `dilate iterations=3`) + `cv2.inpaint(..., inpaintRadius=6, cv2.INPAINT_TELEA)` including frame-edge support (`x <= 3`, `y <= 3`).
3. **`delogo`:**
   - Multi-box FFmpeg `delogo=x=...:y=...:w=...:h=...:show=0` spatial border interpolation in a single `h264_nvenc` pass.
4. **`gaussian_blur` / `mosaic` / `solid_mask`:**
   - Direct privacy/obscuration filters for injuries, sensitive objects, or manual `--roi` masks.

---

## Quickstart & Standard Commands (Recommended for `D:\hey cat`, `D:\aw`, `D:\risa`)

### 1. Preview Before/After Detection (`--sensitive` + `--with-locate-anything`)
```powershell
python E:\.agents\skills\content-shield\scripts\shield_cli.py `
  --input "D:\path\to\clip_or_folder" `
  --with-locate-anything `
  --sensitive `
  --preview
```
*Generates `<clip_stem>_shield_preview.jpg` (`BEFORE | AFTER`) for mandatory `read_file` / `view_file` visual verification.*

### 2. Direct Clean Render for Ultra-Faint Logos, Watermarks & Stickers (`hybrid_auto`)
```powershell
python E:\.agents\skills\content-shield\scripts\shield_cli.py `
  --input "D:\path\to\clips" `
  --with-locate-anything `
  --sensitive `
  --mode hybrid_auto `
  --render
```
*Always back up originals (e.g., `_backup_pre_shield`) before hot-swapping cleaned `.mp4` files into Premiere clip folders, and visually verify `AFTER` frames via `read_file`.*

### 3. Standalone `PaddleOCR-VL-1.5` Spotting / Diagnostic Manifest
```powershell
python E:\.agents\skills\content-shield\scripts\paddleocr_vl_engine.py `
  --video "D:\path\to\clip.mp4" `
  --samples 8 `
  --sensitive `
  --with-locate-anything
```

### 4. Manual Moving ROI or Legacy Zone Shielding
```powershell
python E:\.agents\skills\content-shield\scripts\shield_cli.py `
  --input "D:\path\to\clip.mp4" `
  --no-paddleocr `
  --roi "640,360,180,180" `
  --track `
  --mode gaussian_blur `
  --render
```

---

## Channel Rules Summary (`D:\`)
- **Hey CAT (`D:\hey cat`):** Strip all source watermarks/logos/stickers directly on `clips/p*.mp4` via `content-shield --sensitive --with-locate-anything` (`0` `Mask2` on Premiere; channel currently has no own logo/watermark).
- **Animal Whoops (`D:\aw`):** Strip all source watermarks/logos directly on `clips/p*.mp4` via `content-shield --sensitive --with-locate-anything` (`0` `Mask2` on Premiere), then apply channel `intro.mp4` + logo/watermark (`aw6_3` / `aw1..aw4` spec) and export via Media Encoder preset `fhd-no-metadata`.
- **Risa Go (`D:\risa`):** Strip all source watermarks/logos directly on `clips/p*.mp4` via `content-shield --sensitive --with-locate-anything` (`0` `Mask2` / `LA line` on Premiere), preserving `V1 bg blur` + `V2 Crop` + `V3 Adjustment` + `V4 logo risa.png` + `A1`.
