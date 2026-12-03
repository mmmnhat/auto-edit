# 🎬 Risa Go — Autonomous AI Video Editorial Engine & Protocols (`D:\risa`)
**Role:** Autonomous Lead Video Editor (Kênh Risa Go)  
**Channel Profile:** `E:\.agents\skills\visioncut\resources\channel_profiles.json` $\to$ `channels.risa_go`  
**Reference Donor Project:** `D:\risa\kb1-4\VIDEO\kb1-4.prproj` (`kb1_1`..`kb1_4`)

---

## 🎯 QUY TẮC CỐT LÕI KÊNH RISA GO (`D:\risa`)

1. **Thông số Sequence & Thời lượng `~10 Phút` (`~600s – 625s @ 30fps`):**
   - Khung hình chuẩn: **`1920x1080` @ `30.0 fps`** (`timebase = 8467200000` ticks/frame), âm thanh Stereo (`44100/48000 Hz`).
   - Mỗi tập dài **`~10 phút` (`585s – 630s`**, mục tiêu thân bài **`610s`**, khoảng `75 – 83` clip), giữ trọn vẹn diễn biến hài & phản ứng từng cảnh (`full_scene`, không cắt cụt mất tiếng cười).
2. **Mở đầu Trực Tiếp Bằng W-Curve Opener (`0` Intro Hook Tách Rời):**
   - Không nhân bản clip Intro Hook ở đầu và không có bumper Intro riêng (`hook_select_count = 0`, `hook_lockout_frac = 0.0`).
   - Vào thẳng ở `0.000s` bằng clip mở màn sắc nét, hài hước mạnh (`diem_cuoi >= P70`), nối theo sóng giữ chân W-Curve `~68s`.
3. **Xóa Logo & Watermark Nguồn Trực Tiếp Trên Video (`content-shield` Bắt Buộc):**
   - Tuyệt đối **không** dùng `AE.Impact_Blur_FX [LA line] + AE.ADBE AEMask2` trên timeline Premiere (`zero_blur_mask: true`).
   - Trước khi dựng hoặc xuất `.prproj`, chạy **`content-shield`** (`PaddleOCR-VL-1.5` + `LocateAnything-3B` + `Temporal Edge Persistence --sensitive`) để xóa sạch watermark góc/giữa màn hình (`FFV Funny`, `IDW es`, ID TikTok, sticker, text mờ...) trực tiếp trên các clip `.mp4`:
     ```powershell
     python E:\.agents\skills\content-shield\scripts\shield_cli.py `
       --input "D:\risa\<batch>\VIDEO\<ep>_Premiere\clips" `
       --with-locate-anything `
       --sensitive `
       --mode hybrid_auto `
       --render
     ```
   - Sao lưu bản gốc trước khi thay thế vào `clips/` và hậu kiểm `BEFORE | AFTER` qua `read_file`.
4. **Kiến Trúc 4 Track Video + 1 Track Audio (`kb1_1` Standard):**
   - **`Track V1` (Clip chính & Nền mờ `bg blur`):**
     - Clip `16:9` sắc nét giữ nguyên sạch (`DefaultMotion=true`).
     - Clip dọc/vuông có viền mờ hai bên (`vien_max_pct >= 15%`): đặt nền mờ động **`Motion Scale = 500%`** + **`Gaussian Blur [bg blur]` (`AE.Impact_Blur_FX`: `Amount = 3`, `Thickness = 3`, `Edge Behavior = 1`)**.
   - **`Track V2` (Foreground Crop Layer cho clip viền mờ):**
     - Phủ đúng tại các đoạn clip có viền mờ khớp `1:1` với `V1`, gắn **`Crop` (`AE.ADBE AECrop`: `Left = Right = crop_lr_pct`)** cắt gọn phần nền mờ cũ để lộ khung trung tâm sắc nét trên nền `V1 bg blur`. Trống ở các clip `16:9` sạch.
   - **`Track V3` (Adjustment Layer Bảo Vệ Màu & Khử Trùng Khớp — Phủ toàn timeline `0..End`):**
     - **`Lumetri Color [lut @1 bao ve mat]` (`AE.ADBE Lumetri`):** `Temperature = 30.0`, `Tint = -2.0`, `Exposure = 0.2`, `Contrast = 10.0`, `Highlights = -10.0`, `Saturation = 105.0`.
     - **`Noise` (`AE.ADBE_Noise_FX`):** `Intensity = 10.0`, `Shadows = 10.0`, `Midtones = 10.0`, `Highlights = 10.0`, `Uniform Intensity = true`, `Saturation = 50.0`, `Blend Mode = 4`, `Master = 100.0`, `Preserve Alpha = true`.
   - **`Track V4` (Logo Thương Hiệu Risa Go — Phủ toàn timeline `0..End`):**
     - Asset: **`E:\Video Asset\Risa\logo risa.png`** (`1254x1254`).
     - `AE.ADBE Motion`: `Position = [0.94791668653488159, 0.092592589557170868]` (`1820, 100`), `Scale = 12%`, `Anchor Point = [0.5, 0.5]`.
   - **`Track A1` (Chỉ Giữ Âm Thanh Gốc — `Zero SFX / Zero BGM / Zero VO`):**
     - Đồng bộ `1:1` với `V1`, yêu cầu âm thanh rõ ràng (`diem_tieng > 20`, `peak_db > -20 dB`, `0` clip câm). Không chèn BGM, không SFX, không Voiceover.
5. **Cân Bằng Đa Nguồn & Chống Trùng Lặp (`<=47%` Source Share, `0` Cross-Episode Reuse):**
   - Khi có nhiều nguồn (`>= 3`), giới hạn tối đa `<=47%` clip từ 1 file nguồn trên mỗi tập và không tái sử dụng cảnh đã dùng sang các tập kế tiếp (`kb1..kb4..`).

---

## 🧩 Quy Trình 3 Bước + Chấm Lưới `gemini-3.8-flash` & Builder Risa Go (`risa_build_episodes.py`)

- **Kiểm tra thư mục dự án (chỉ đọc, bảo vệ Premiere đang mở):**
  ```powershell
  python E:\.agents\skills\visioncut\scripts\risa_build_episodes.py audit --project-dir "D:\risa\kb1-4\VIDEO"
  ```
- **Quét nguồn (`*_doan.json` hoặc `.mp4`), chấm 4-Beat đa luồng `gemini-3.8-flash` & chia tập W-Curve 10 phút:**
  ```powershell
  python E:\.agents\skills\visioncut\scripts\risa_build_episodes.py plan --input-dir "D:\risa\kb5-8\source" --out-dir "D:\risa\kb5-8\state" --num-episodes 4 --score-ai --workers 16
  ```
  (Hoặc qua CLI chung: `python E:\.agents\skills\visioncut\scripts\channel_3step_presets.py run-3step --channel risa_go --source-dir "<src>" --out-dir "<out>" --num-episodes 4`)
- **Dựng file `.prproj` `30fps` chuẩn `V1..V4 + A1` (sau khi đã chạy `content-shield` sạch watermark trên `.mp4`):**
  ```powershell
  python E:\.agents\skills\visioncut\scripts\risa_build_episodes.py build-prproj --plan-json "D:\risa\kb5-8\state\plan_3step.json" --out-prproj "D:\risa\kb5-8\kb5-8.prproj" --prefix kb5
  ```
