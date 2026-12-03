# 🐱 Hey CAT — Quy Tắc Dựng Video & Xóa Watermark Trực Tiếp (`D:\hey cat`)

Tài liệu này quy định bộ quy chuẩn bắt buộc khi xử lý source, xóa logo/watermark và dựng timeline `.prproj` cho kênh **Hey CAT** (`D:\hey cat\*`), đồng bộ theo cấu trúc batch XML từ AutoMoments giống **Animal Whoops (`D:\aw`)**.

---

## 1. Quy Tắc Tuyển Chọn Nội Dung & An Toàn

1. **Độ nét & Rõ hành động (`Quality & Clarity Gate`):** Loại bỏ cảnh mờ nhòe, vỡ hạt nặng, thiếu sáng hoặc chủ thể mèo/thú cưng bị che khuất.
2. **Âm thanh rõ ràng (`Strict Audio Gate`):** Chỉ sử dụng các cảnh có âm thanh hiện trường gốc rõ (`diem_tieng > 20`, `peak_db > -20 dB`, `0` clip câm).
3. **Chống trùng lặp (`Zero Duplicate & Zero Cross-Episode Reuse`):** Đảm bảo `0` cảnh trùng lặp trong cùng một video (trừ 3 cảnh Hook duplicate có chủ đích ở đầu) và không tái sử dụng cảnh đã xuất hiện ở tập trước sang tập sau.
4. **An toàn động vật (`Animal Welfare & Safety Gate`):** Tuyệt đối loại bỏ các cảnh mèo/động vật bị đánh, ngược đãi, va đập nguy hiểm hoặc gây đau đớn phản cảm.

---

## 2. Xóa Logo & Watermark Nguồn Trực Tiếp Trên Video (`content-shield` Bắt Buộc)

Tuyệt đối **không** dùng `AE.ADBE AEMask2` + `AE.Impact_Blur_FX` bôi mờ trên timeline Premiere Pro. Toàn bộ watermark, chữ mờ, sticker, badge góc và emoji nổi phải được xử lý trực tiếp trên clip `.mp4` trước khi dựng/xuất bằng **`content-shield`** (chế độ tăng nhạy `--sensitive` cho watermark cực mờ):

```powershell
python E:\.agents\skills\content-shield\scripts\shield_cli.py `
  --input "D:\hey cat\<batch>\<ep>\clips" `
  --with-locate-anything `
  --sensitive `
  --mode hybrid_auto `
  --render
```

- **Detection:** `PaddleOCR-VL-1.5` ONNX INT4 (`Spotting:`) + `LocateAnything-3B` ONNX INT4 (`"watermark, channel logo, sticker"`) + `Temporal Edge Persistence` (`--sensitive`: 8+ samples, Temporal Median + CLAHE `clipLimit=3.8` + High-Pass `gain=2.8`, 7 zoomed corner/edge/center crops, sidebar pillarbox sticker detection, `_expand_horizontal_wm_box`).
- **Inpainting / Render (`hybrid_auto` qua `h264_nvenc`):**
  - Logo góc & sticker đồ họa tĩnh $\to$ FFmpeg `delogo`.
  - Chữ/watermark/phụ đề siêu mờ hoặc di chuyển $\to$ Tiled `stroke_inpaint` (`extract_stroke_mask` ngưỡng `8..20` + `cv2.INPAINT_TELEA` `inpaintRadius=6`).
- **Hậu kiểm bắt buộc:** Luôn sao lưu bản gốc trước khi ghi đè vào `clips/` và gọi `read_file` kiểm tra ảnh `BEFORE | AFTER` (`*_shield_preview.jpg`).

---

## 3. Cấu Trúc Project Premiere Pro (`.prproj`)

- **Tổ chức Project Batch (`D:\hey cat\cat1`, ...):**
  - Một thư mục batch (ví dụ `D:\hey cat\cat1`) chứa các tập XML con (`cat1`, `cat2`, `cat3`, `cat4`...) xuất từ AutoMoments (`1920x1080 @ 30.0 fps`, audio `44100 Hz` Stereo).
  - Tạo **1 file `.prproj` cùng cấp** (ví dụ `D:\hey cat\cat1\cat1.prproj`), import toàn bộ XML các tập con vào, tổ chức gọn gàng: mỗi tập có **1 bin chứa source riêng** và **1 sequence riêng**.
- **Mở đầu Sequence (3 Hook + Intro):**
  - **Hook (`0.0s .. ~9.0s`):** Sàng lọc ứng viên hài hước, rõ nét, có điểm nhấn cao từ thân bài; chọn **3 cảnh hook** xuất sắc nhất (tổng thời lượng **~9 giây**, mỗi cảnh ~3s) **duplicate** đưa lên đầu sequence.
  - **Intro (`~9.0s .. ~10.8s`):** Chèn `"E:\Video Asset\Hey CAT\intro.mp4"` (`1920x1080`, `24 fps`, `1.79s`) ngay sau 3 cảnh Hook.
  - **Thân bài:** Toàn bộ phần Body nối tiếp ngay sau `intro.mp4` đến hết sequence (`~10 phút`, không bóp cụt diễn biến tự nhiên).
- **Thương hiệu kênh:** **Hiện tại Hey CAT chưa có logo & watermark kênh riêng** $\to$ không gắn thêm logo/watermark kênh (không mượn logo/watermark của Animal Whoops).

---

## 4. Thuật Toán Biên Tập 3 Bước (`channel_3step_presets.py`)

```powershell
python E:\.agents\skills\visioncut\scripts\channel_3step_presets.py run-3step `
  --channel hey_cat `
  --source-dir "D:\hey cat\cat1\cat1\clips" `
  --out-dir "D:\hey cat\cat1\state" `
  --num-episodes 1
```
