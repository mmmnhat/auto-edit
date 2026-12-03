# 🐾 Animal Whoops — Quy Tắc Dựng Video & Chuẩn Kỹ Thuật Premiere Pro

Tài liệu này quy định bộ quy tắc bắt buộc khi băm source, xóa watermark, tuyển chọn cảnh và dựng timeline `.prproj` cho kênh **Animal Whoops** (`D:\aw\aw*`).

---

## 1. Quy Tắc Tuyển Chọn Nội Dung & Băm Source

1. **Không dùng cảnh kém chất lượng, không nhìn rõ (`Quality & Clarity Gate`):**
   - Loại bỏ toàn bộ các cảnh bị mờ nhòe (blurry / độ nét thấp), vỡ hạt nặng, thiếu sáng/chói sáng hoặc chủ thể động vật quá nhỏ, bị che khuất không nhìn rõ hành động.
2. **Không dùng cảnh không có âm thanh, âm thanh `> 20dB` (`Strict Audio Gate`):**
   - Tuyệt đối không dùng cảnh câm (`0` clip câm, không dựng đoạn Silent Montage đè nhạc BGM ở cuối video).
   - Chỉ sử dụng các cảnh có âm thanh gốc rõ ràng (`diem_tieng > 20` / ngưỡng âm lượng `> 20dB`, `peak_db > -20 dB`).
3. **Không trùng lặp các cảnh trong cùng một video (`Intra-Episode Zero Duplicate Gate`):**
   - Kiểm tra đa tầng (Source Interval `(vcode, start, end)` + Multi-anchor Active-Core pHash/dHash/Patch L1 + Flip-Invariant + AI Vision Contact Sheet) đảm bảo **0 cảnh trùng lặp** trong cùng một tập (trừ 3 cảnh Hook duplicate ở đầu).
   - Cắt bỏ triệt để frame thừa chuyển cảnh (boundary bleed) và không để 1 clip chứa 2 cảnh (hard-cut nội bộ).
4. **Những cảnh đã dùng không được dùng lại trong kịch bản kế tiếp (`Cross-Episode Zero Reuse Gate`):**
   - Tuyệt đối **không tái sử dụng bất kỳ cảnh nào đã xuất hiện ở các kịch bản/tập trước đó** sang kịch bản kế tiếp (xuyên suốt `aw1_1` $\to$ ... $\to$ `aw9+`).
   - Duy trì bộ lọc toàn cục (`global_used_scenes`) kiểm tra đồng thời khoảng thời gian gốc `(vcode, start, end)` và đặc trưng thị giác (`Multi-frame dHash/Patch Correlation` bất biến lật ngang) để khóa vĩnh viễn mọi cảnh đã dùng.
5. **Đồng bộ vào 1 folder chung với tiền tố `awx` (`Single-Folder & Prefix Rule`, áp dụng cho batch tự băm `aw1..aw4`):**
   - Khi tự băm source và dựng **KHÔNG chia làm 2 đoạn / 2 thư mục** (`bonk.awx_x` trong `source/` và `x_fxxx` trong `Bonk-script-xx/`).
   - Toàn bộ clip của tập được dồn đồng bộ vào 1 folder chung duy nhất với tiền tố `awx` (ví dụ: `aw1_1.1_f307.mp4`), dọn sạch mọi file `.mp4` dư thừa ngoài timeline.
6. **Loại bỏ những cảnh tác động mạnh động vật (`Animal Welfare & Safety Gate`):**
   - Tuyệt đối loại bỏ các cảnh động vật bị va đập mạnh, ngã đau nguy hiểm, bị đánh/tác động vật lý mạnh hoặc gây phản cảm. Chỉ giữ lại các tình huống hài hước, ngộ nghĩnh, vụng về nhẹ nhàng và an toàn.

---

## 2. Xóa Logo & Watermark Nguồn Trực Tiếp Trên Video (`content-shield` Bắt Buộc)

- Tuyệt đối **không** gắn `AE.ADBE AEMask2` + `AE.Impact_Blur_FX` trên timeline Premiere Pro để che logo/watermark nguồn.
- Mọi watermark, logo góc, sticker trong viền mờ, chữ siêu mờ và hard-sub phải được xóa trực tiếp trên file `.mp4` bằng **`content-shield`** (`PaddleOCR-VL-1.5` + `LocateAnything-3B` + `Temporal Edge Persistence --sensitive` + `hybrid_auto` `delogo`/`stroke_inpaint` qua `h264_nvenc`):
  ```powershell
  python E:\.agents\skills\content-shield\scripts\shield_cli.py `
    --input "D:\aw\awN\awN_k\clips" `
    --with-locate-anything `
    --sensitive `
    --mode hybrid_auto `
    --render
  ```
- Sao lưu bản gốc trước khi thay thế vào `clips/` và hậu kiểm ảnh `BEFORE | AFTER` bằng `read_file`.

---

## 3. Hai Mô Hình Cấu Trúc Project Premiere Pro (`.prproj`)

### A. Quy chuẩn Batch XML AutoMoments (`D:\aw\aw6..aw9+`)
- **Tổ chức Project:** Mỗi thư mục `D:\aw\awN` (ví dụ `aw6..aw9`) chứa các tập con `awN_1..awN_3` (XML + `clips/p*.mp4`). Tạo **`awN.prproj` cùng cấp** với các folder con `awN_k`, import đủ **3 file XML**, tổ chức gọn **3 bin chứa source** và **3 sequence** (`awN_1`, `awN_2`, `awN_3`, `1920x1080 @ 30.0 fps`).
- **Mở đầu Sequence:** Chọn **3 cảnh hook** rõ nét, hài hước, vui nhộn, có điểm nhấn (tổng **~9s**, mỗi cảnh ~3s) duplicate đưa lên đầu, nối tiếp bằng `"E:\Video Asset\Animal Whoops\intro.mp4"`, rồi tới phần Body.
- **Logo & Watermark kênh (tham chiếu thực tế `aw6_3` trong `D:\aw\aw6\aw6.prproj`):**
  - **Logo (`V3`):** `_logo_kenh_1920x1080.png` — đặt 2 đoạn trước và sau `intro.mp4` (ngắt trống trong suốt `intro.mp4`).
  - **Watermark (`V4`):** `"E:\Video Asset\Animal Whoops\wtm.jpg"` kéo dài suốt sequence (`0..End`), **`Position = 960:960` (`0.5 : 0.8888888955116272`)**, **`Scale = 25%`**, **`Opacity = 25%`**, **`Blend Mode = 4`**.
- **Xuất thành phẩm (`Adobe Media Encoder`):**
  - Dùng preset **`fhd-no-metadata`**.
  - Lưu tại **`\\AMZDriver\Minh Nhật\Animal Whoops`** theo thư mục rõ ràng (tương tự `aw1-aw5`, `aw6-aw9`).

### B. Quy chuẩn Full 106% Optical Flow (`D:\aw\aw1..aw4` / `aw_build_all_16_episodes.py`)
- **Độ phân giải & Khung hình:** `1920x1080` (`23.976 fps`, `10594584000` ticks/frame).
- **Mở đầu (Hook + Intro):** Sàng lọc **15 source** $\to$ chọn **3 source** duplicate làm Hook, nối tiếp `"E:\Video Asset\Animal Whoops\intro.mp4"` (`6.006s`, `V3 Scale=50%`, `A1 PlaybackSpeed=1.1`), rồi tới phần thân bài.

| Track | Thành phần | Đường dẫn Asset / Nguồn | Thông số Kỹ thuật & Hiệu ứng (FX) |
| :--- | :--- | :--- | :--- |
| **V5** | **Watermark** | `"E:\Video Asset\Animal Whoops\wtm.jpg"` | Kéo dài toàn bộ thân video. `Position = 960:940` (`0.5 : 0.870370388`), `Scale = 30`, `Opacity = 10%`, `Blend Mode = Screen` (`17`). |
| **V4** | **Logo Kênh** | `"E:\Video Asset\Animal Whoops\Logo Animal Whoops.png"` | Kéo dài toàn bộ thân video. `Position = 1820:100` (`0.9479166865 : 0.0925925895`), `Scale = 12`. |
| **V3** | **Video Chính** | Các clip `awx` đã băm | - **Speed:** `106%` (`PlaybackSpeed = 1.06`, `Optical Flow`).<br>- **Crop (`AE.ADBE AECrop`):** Cắt sạch nền mờ 2 bên nếu dọc/vuông.<br>- **Transform (`AE.ADBE Geometry2`):** `Scale = 120`, `Rotate = 3`.<br>- **Flip (`AE.ADBE Horizontal Flip`):** Lật ngang.<br>- **Lumetri (`AE.ADBE Lumetri`):** `Temp=30, Tint=-2, Exposure=0.2, Contrast=10, Highlights=-10, Saturation=105`. |
| **V2** | **Adjustment Layer** | `Adjustment Layer` nội bộ | Kéo dài toàn bộ thân video. `AE.ADBE Lumetri`: `Exposure = -5.0`. |
| **V1** | **Video Nền (OG)** | Duplicate 1:1 từ **Track V3** | Giữ `Speed = 106%` Optical Flow, **không gắn FX (`không fx, og`)**. |
| **A1** | **Audio Gốc** | Audio của `intro.mp4` + `awx` | Đồng bộ 1:1 với **Track V3** (`PlaybackSpeed = 1.06`, `MaintainAudioPitch = true`). |
| **A2 / A3** | **SFX** | `"E:\Video Asset\SFX"` | Điểm xuyết SFX hài hước nhẹ nhàng đúng cao trào, không lấn át âm thanh gốc. |

---

## 4. Thuật Toán Biên Tập 3 Bước (`channel_3step_presets.py` + `gemini-3.8-flash`)

- **CLI & Adapter:** `python E:\.agents\skills\visioncut\scripts\channel_3step_presets.py run-3step --channel animal_whoops ...` (tích hợp `--score-ai` trong `aw_build_all_16_episodes.py` & `aw_rebuild_zero_reuse.py`).
- **1. Gom sự kiện & Cắt đoạn:** `diem_tieng > 20` (`peak_db > -20 dB`), `0` cảnh mờ nhòe / tác động mạnh động vật, `0` trùng lặp nội tập & liên tập.
- **2. Chấm cảnh `gemini-3.8-flash` & Lọc Hook:** Xuất lưới 4-Beat `luoi_NN.jpg`, chấm song song `16` luồng qua `api_grid_scorer.py`, sàng lọc **3 Intro Hooks** trước `intro.mp4` với vị trí gốc sau mốc `>= 35%–45%` thân bài (`D2`).
- **3. Xếp W-Curve `~68s` & QA `D1..D6`:** Kiểm đủ `6/6` bất biến đạo diễn.
