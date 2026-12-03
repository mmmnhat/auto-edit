---
name: agentmoment-shield
description: Repeatable AI-Reasoned Pure-Delogo Watermark & Logo Removal Pipeline for AgentMoment videos. Combines content-shield candidate scanning (PaddleOCR-VL-1.5 + LocateAnything-3B + Temporal Edge Persistence on Python 3.12 CUDA GPU), mandatory Antigravity AI Vision Reasoning via full-width coordinate-ruled contact sheets, blurred pillarbox restoration (bg_crop), bottom-left safety disclaimer burn-in, and single-pass NVENC pure FFmpeg delogo. Replaces AgentMoment's blind EasyOCR/boxblur/mosaic heuristics for all future AgentMoment renders and repairs already-rendered outputs.
---

# AgentMoment Shield: AI-Reasoned Pure-Delogo Pipeline

`agentmoment-shield` bridges **AgentMoment Studio Pro (`D:\AgentMoment_v1.0.8_Client`)** with **Content-Shield + Antigravity AI Vision Reasoning + Pure FFmpeg `delogo`**, eliminating AgentMoment's blind EasyOCR false positives, missed graphic badges/stickers/`REC` icons, leftover competitor template sidebars (`nền gốc` -> `nền mờ`), and ugly `boxblur`/`mosaic` smudges.

---

## Standard Repeatable Workflow (For Every Future AgentMoment Video)

### Recommended Mode: Clean Base Render + External AI Shield (Zero Double-Smudge)
1. **Disable AgentMoment's internal logo masking before rendering:**
   - Via MCP `automoments-studio`:
     - Best quality (zero `delogo` overlap with channel logo): call `cap_nhat_cai_dat(xoa_logo=False, logo_enabled=False, wm_enabled=False)` (first recording your channel's `logo_path`, `wm_path`, coordinates, scale, and opacity in `cai_dat.json`, or keeping a saved channel preset).
     - Or keep `logo_enabled=True` and ONLY disable `xoa_logo=False` (`am_shield_scan.py` auto-masks the channel `W-logo.png` box as `OWN_BRAND` so AI doesn't target it).
   - Run `xep_bai_va_dung(...)` as usual to produce the rendered `.mp4` + `work/doan_video/<name>_doan.json`.
2. **Stage 1 — High-Sensitivity Candidate Scan & Coordinate-Ruled Contact Sheets (`py -3.12` CUDA GPU):**
   ```powershell
   py -3.12 E:\.agents\skills\agentmoment-shield\scripts\am_shield_scan.py `
     --video "<path_to_rendered_mp4>" `
     --with-vlm
   ```
   - Automatically locates `<name>_doan.json` and `cai_dat.json` (if present) or segments standalone `.mp4` files automatically.
   - Extracts **5 distinct frames/phase** (fixing frame-drop/duplicate bugs), inpaints known `OWN_BRAND` channel logo/watermark regions on analysis copies so VLMs focus strictly on competitor overlays, and runs:
     - `Temporal Edge Persistence --sensitive` across full TOP/BOT/SIDE bands + corner pockets
     - Multi-variant **`PaddleOCR-VL-1.5 INT4`** across raw, **color-inverted (`bitwise_not`)**, **CLAHE-inverted**, **high-pass positive/inverted**, and **polarity-agnostic abs-high-pass** zoomed band/corner crops
     - **`LocateAnything-3B INT4`** (`--vlm-profile balanced` default: full-frame + stacked bottom corner crops for cartoon/emoji/graphic stickers)
     - **Cross-phase source-clip high-pass stroke NCC propagation** to recover ultra-faint recurring watermarks (e.g., 10% opacity `CAMERA fails`) missed in dark/busy scenes.
   - Outputs `<out_dir>/scan_manifest.json`, `<out_dir>/clip_boxes.json` (initial candidates), and visual inspection sheets:
     - `mid_sheet_XX.jpg` (`3x4` @ `640x360`, 50% of each phase)
     - `tail_sheet_XX.jpg` (`3x4` @ `640x360`, 90% of each phase)
     - `bands_sheet_XX.jpg` (`1920px` 1:1 full-width 6-per-sheet TOP `0..230px` & BOT `810..1080px` strips with `100px` X-ruler ticks and round-50px Y guide lines)
     - `enh_bands_sheet_XX.jpg` (CLAHE-inverted temporal-median TOP/BOT strips so faint semi-transparent watermarks glow clearly during `read_file` verification).
3. **Stage 2 — Mandatory Antigravity AI Vision Reasoning (`read_file`):**
   - Inspect **ALL** `mid_sheet_*.jpg`, `tail_sheet_*.jpg`, `bands_sheet_*.jpg`, and `enh_bands_sheet_*.jpg` using `read_file`.
   - Edit `<out_dir>/clip_boxes.json` (or write `<out_dir>/verified_boxes.json`) based on visual reasoning:
     - **KEEP & EXPAND** every competitor logo, round badge, `REC ●`, Subscribe/Bell bar + pointing hand, `@handle`, watermark text, disclaimer (`*NO ONE INJURED*`), and sticker (ensuring the box encloses the full graphic + text + any residual smudge).
     - **REJECT** all false positives (scene numbers, shop signs, legit CCTV timestamps unless competitor watermark, and our own `OWN_BRAND` channel logo/watermark).
     - **ADD** any missed logo/sticker/watermark using the pixel rulers on `bands_sheet_*.jpg`.
     - **Fix non-blurred competitor sidebars (`nền mờ`):** For any phase whose sidebars still show original decorated/wireframe video (`còn thừa background của vid gốc`), set `"bg_crop": [ax, ay, aw, ah]` around the active inner video so `am_shield_apply.py` replaces exterior sidebars with smooth Gaussian `nền mờ` and restores crisp channel `W-logo.png`.
     - **Never** leave tight or partial coverage: FFmpeg `delogo` interpolates strictly from the 1px outer border of `(x, y, w, h)`. Always pad boxes by **>= 15px on all 4 sides** past bright strokes, drop-shadows, and stickers (clamped inside `[2..W-2, 2..H-2]`) so border pixels sample clean background and never smear bright vertical streaks.
     - **Bottom-left Safety Disclaimers:** Assign a context-matched `"disclaimer"` per phase from the 14 approved phrases (`*ALL GOOD`, `*ALL SAFE`, `*DON'T COPY THIS`, `*DON'T TRY`, `*EVERYONE IS SAFE`, `*HE'S FINE`, `*NO INJURY`, `*NOBODY GOT HURT`, `*PLEASE DON'T TRY THIS`, `*SAFETY FIRST`, `*SHE'S FINE`, `*THE DRIVER IS OKAY`, `*THEY'RE FINE`, `*THEY ARE OKAY`), rendered in `Roboto Medium` `35pt` (`--disclaimer-size 38` ASS equivalent) at `(30, 1050)`.
4. **Stage 3 — Single-Pass NVENC Pure `delogo` + `nền mờ` + Disclaimers & Mandatory `AFTER` Verification:**
   ```powershell
   py -3.12 E:\.agents\skills\agentmoment-shield\scripts\am_shield_apply.py `
     --video "<path_to_rendered_mp4>" `
     --boxes "<out_dir>/verified_boxes.json" `
     --brand-logo "E:\Video Asset\Brand - ITV\W-logo.png" `
     --brand-box "40,50,251,131" `
     --replace
   ```
   - Add `--reapply-brand` if the base video was rendered with `logo_enabled=False, wm_enabled=False` to stamp channel `W-logo.png` + `wtm.png` from `cai_dat.json` cleanly **after** `delogo` in the exact same NVENC pass.
   - Backs up original video to `_backup_pre_shield/`, renders with `h264_nvenc` (`-cq 18`) and `-c:a copy` (zero audio/VO drift), and generates `compare_sheet_XX.jpg` (`BEFORE | AFTER`), `after_mid_XX.jpg`, and `after_tail_XX.jpg`.
   - **Mandatory:** Inspect all `compare_sheet_*.jpg` / `after_*.jpg` sheets with `read_file` to confirm `0` missed watermarks, `0` border-sliced smears, clean `nền mờ`, readable disclaimers, and `0` over-masked artifacts.

---

## Repairing Already-Rendered AgentMoment Videos (Legacy `xoa_logo=True` Cleanup)
For videos already rendered with AgentMoment's old masking (e.g. `ITV Moments 1.mp4`):
- Run the exact same 3 stages directly on the rendered `.mp4`.
- During Stage 2 AI Vision Reasoning, any ugly AgentMoment `boxblur` / `mosaic` / half-smeared bar (whose borders sit on clean background) can be enclosed in a slightly wider `delogo` box so FFmpeg `delogo` cleanly re-interpolates it from surrounding unblurred pixels.
- After applying `am_shield_apply.py`, inspect `compare_sheet_*.jpg` / `after_*.jpg` via `read_file`; if any phase needs box adjustment, re-run from `_backup_pre_shield/` (the script reads from backup automatically when present!).
