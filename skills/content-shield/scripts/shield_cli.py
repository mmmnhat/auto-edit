#!/usr/bin/env python3
"""
Content Shield CLI
AI-Driven Direct Video Watermark/Logo Removal Engine:
  - Detection: PaddleOCR-VL-1.5 ONNX INT4 ('Spotting:') + Temporal Edge Persistence + Optional LocateAnything-3B + TrackerMIL
  - Rendering: Hybrid Auto (FFmpeg corner delogo + Morphological Top-Hat/Black-Hat + Sobel + OpenCV Telea stroke_inpaint) via h264_nvenc
  - Fallback modes: gaussian_blur, mosaic, solid_mask
"""
import os
import sys
import json
import argparse
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from shield_tracker import build_shield_manifest
    from shield_renderer import render_shielded_video, generate_shield_preview
    from premiere_shield_bridge import save_premiere_plan
except ImportError:
    from .shield_tracker import build_shield_manifest
    from .shield_renderer import render_shielded_video, generate_shield_preview
    from .premiere_shield_bridge import save_premiere_plan


def parse_roi(roi_str):
    if not roi_str:
        return None
    try:
        parts = [float(p.strip()) for p in roi_str.split(",")]
        if len(parts) == 4:
            return parts
    except Exception:
        pass
    return None


def process_single_video(video_path, args, paddle_engine=None, la_engine=None):
    v_path = Path(video_path).resolve()
    print(f"\n[Content-Shield] Processing: {v_path.name}")

    custom_roi = parse_roi(args.roi)
    is_static = not args.track

    manifest = build_shield_manifest(
        video_path=str(v_path),
        zone=args.zone,
        mode=args.mode,
        is_static=is_static,
        custom_box=custom_roi,
        auto_detect=args.auto_pinpoint,
        use_paddleocr_vl=(not args.no_paddleocr),
        use_locate_anything=args.with_locate_anything,
        num_samples=args.samples,
        paddle_engine=paddle_engine,
        sensitive=args.sensitive,
        la_engine=la_engine,
    )

    jobs = manifest.get("shield_jobs", [])
    print(f"  [+] Detected {len(jobs)} region(s) | Engine: {manifest.get('engine')} | Mode: {args.mode}")
    for j in jobs:
        print(f"      - {j['job_id']} ({j.get('detector_source')}): mode={j['mode']} static={j['is_static']} box={j['initial_box']}")

    if args.preview or not (args.render or args.premiere_plan):
        preview_out = v_path.with_name(f"{v_path.stem}_shield_preview.jpg")
        generate_shield_preview(str(v_path), manifest, str(preview_out))
        print(f"  [+] Preview generated: {preview_out}")

    if args.render:
        out_dir = Path(args.output) if args.output else v_path.parent / "shielded"
        out_file = out_dir / f"{v_path.stem}_shielded.mp4"
        print(f"  [+] Rendering clean video via FFmpeg ({args.mode})...")
        rendered = render_shielded_video(str(v_path), str(out_file), mode=args.mode, manifest=manifest)
        print(f"  [+] Rendered successfully: {rendered}")

    if args.premiere_plan:
        plan_out = v_path.with_name(f"{v_path.stem}_premiere_shield_plan.json")
        save_premiere_plan(manifest, str(plan_out))
        print(f"  [+] Premiere Pro MCP Plan saved: {plan_out}")

    manifest_out = v_path.with_name(f"{v_path.stem}_shield_manifest.json")
    with open(manifest_out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    print(f"  [+] Shield Manifest saved: {manifest_out}")

    return manifest


def main():
    parser = argparse.ArgumentParser(description="Content-Shield: AI Direct Video Watermark/Logo Removal & Inpainting Engine")
    parser.add_argument("--input", "-i", help="Target video file or directory of video files")
    parser.add_argument("--scenes-json", help="Path to scenes_context.json from clean-cut / clip-inspector")
    parser.add_argument("--zone", default="auto", choices=["auto", "top_left", "top_right", "bottom_right", "bottom_left", "bottom_center", "custom"], help="Detection zone ('auto' runs PaddleOCR-VL + Temporal Edge Persistence)")
    parser.add_argument("--roi", help="Custom ROI box: 'x,y,w,h' (in pixels or normalized 0.0-1.0)")
    parser.add_argument("--mode", default="hybrid_auto", choices=["hybrid_auto", "delogo", "stroke_inpaint", "gaussian_blur", "mosaic", "solid_mask"], help="Inpainting / Obscuration method (default: hybrid_auto)")
    parser.add_argument("--track", action="store_true", help="Enable OpenCV TrackerMIL dynamic tracking for moving watermarks/ROIs")
    parser.add_argument("--auto-pinpoint", action="store_true", help="Auto-pinpoint static logo boundary via temporal edge variance")
    parser.add_argument("--with-locate-anything", action="store_true", help="Also run LocateAnything-3B ONNX INT4 for non-text graphic logos")
    parser.add_argument("--sensitive", action="store_true", help="Boost sensitivity for ultra-faint logos/watermarks (8+ samples, CLAHE+HighPass temporal median, zoomed corner crops)")
    parser.add_argument("--samples", type=int, default=4, help="Number of sampled frames for VLM + temporal persistence")
    parser.add_argument("--no-paddleocr", action="store_true", help="Disable PaddleOCR-VL-1.5 engine (legacy zone/ROI mode only)")
    parser.add_argument("--render", action="store_true", help="Render clean output video via FFmpeg h264_nvenc / stroke_inpaint")
    parser.add_argument("--preview", action="store_true", help="Generate BEFORE/AFTER preview JPEG showing detected boxes and inpainting")
    parser.add_argument("--premiere-plan", action="store_true", help="Generate Premiere Pro MCP Adjustment Layer V2 execution plan")
    parser.add_argument("--output", "-o", help="Output directory for rendered files")

    args = parser.parse_args()
    if not args.input and not args.scenes_json:
        parser.print_help()
        sys.exit(1)

    target_files = []
    if args.scenes_json:
        s_path = Path(args.scenes_json).resolve()
        if not s_path.exists():
            print(f"Error: {s_path} not found.")
            sys.exit(1)
        with open(s_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for s in data.get("scenes", []):
            if "clip_path" in s and os.path.exists(s["clip_path"]):
                target_files.append(s["clip_path"])
    elif args.input:
        in_p = Path(args.input).resolve()
        if in_p.is_file():
            target_files.append(str(in_p))
        elif in_p.is_dir():
            for ext in [".mp4", ".mov", ".mkv", ".avi"]:
                target_files.extend([str(p) for p in in_p.glob(f"*{ext}")])

    if not target_files:
        print("No target video files found.")
        sys.exit(1)

    paddle_engine = None
    la_engine = None
    if not args.no_paddleocr and args.zone == "auto" and not args.roi:
        from paddleocr_vl_engine import PaddleOCRVLOnnxEngine
        paddle_engine = PaddleOCRVLOnnxEngine()
        if args.with_locate_anything:
            try:
                from locate_anything_engine import LocateAnythingOnnxEngine
                la_engine = LocateAnythingOnnxEngine()
            except Exception as e:
                print(f"[Warning] LocateAnything-3B unavailable: {e}", file=sys.stderr)

    print(f"=== Content-Shield starting for {len(target_files)} video(s) ===")
    for vf in target_files:
        try:
            process_single_video(vf, args, paddle_engine=paddle_engine, la_engine=la_engine)
        except Exception as e:
            print(f"Error processing {vf}: {e}")

    print("\n[Content-Shield Finished]")


if __name__ == "__main__":
    main()
