# agy-voice-pilot (Tiếng Việt)

[![CI](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml)
[![Version: 1.0.0](https://img.shields.io/badge/version-1.0.0-7B2CBF.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Trợ lý Giọng nói & Thị giác Màn hình cục bộ đa phương thức** cho **Antigravity**, **LM Studio** và tự động hóa Windows (`windows-mcp`) — bảo vệ bởi **Cơ chế Phanh khẩn cấp 3 lớp ở tầng OS (< 100ms)**.
>
> 📖 English documentation: [README.md](README.md) · 📜 Nhật ký phiên bản: [CHANGELOG.md](CHANGELOG.md)

---

## Điểm nổi bật trong v1.0.0 — Flagship Multimodal OS Companion

- **Thị giác Màn hình (Screen Vision) không thêm thư viện:** Nói *"xem màn hình lỗi gì đây"* / *"what's on my screen"*, bấm nút Camera, dán ảnh (`Ctrl+V`) hoặc kéo-thả vào ô nhập chat. Tự động chụp cửa sổ đang làm việc bằng Win32 GDI `BitBlt` + thu gọn `numpy` (`<=1280px`) + nén PNG chuẩn (loại trừ chính cửa sổ `agy-voice-pilot`, tự dọn sau 24h), gửi payload đa phương thức tới LM Studio VLM hoặc đính kèm đường dẫn ảnh cho Antigravity kèm xem phóng to Lightbox.
- **Bộ nhớ Đồng hành Cục bộ (Companion Memory) & Hồ sơ Workspace:** Nói *"nhớ giúp tôi là..."* hoặc quản lý trực tiếp trong tab **Memory** của ngăn kéo Cài đặt (SQLite WAL trong `chat_history.db`, tự bơm các ghi nhớ ghim + liên quan `<=600` ký tự vào ngữ cảnh). Chuyển nhanh giữa nhiều dự án qua **Workspace Profile** ở thanh trái (tự làm mới từ điển Whisper theo dự án).
- **Biểu tượng Khay hệ thống Windows gốc (System Tray):** Viết thuần Win32 `ctypes` (`app_icon.ico`), hiển thị tooltip trạng thái + MCP động, nhấp đúp mở lại cửa sổ, chuột phải bật/tắt Call Mode, Hands-Free, `windows-mcp`, Phanh khẩn cấp `F12` hoặc Thoát & giải phóng VRAM.
- **Command Palette (`Ctrl+K`), Nghe lại Mic & Mascot v2:** Tìm kiếm mờ mọi hành động, phiên chat, Workspace Profile, Prompt Macro và ứng dụng Desktop bằng `Ctrl+K`; bộ đệm vòng lưu tối đa 5 lượt thu âm gần nhất (`<=10 MB` RAM) với nút **"Replay my mic"** ngay trên tin nhắn thoại; **Mascot v2** có ánh mắt dõi theo con trỏ chuột, biểu cảm `happy`/`focused`/`alert` và tự dừng vẽ khi ẩn cửa sổ (0% GPU/CPU nền).
- **Giọng nói chuẩn xác, Gọi thoại 60fps & Bộ định tuyến Desktop 103-case:** `faster-whisper` cục bộ (Pre-Roll 300ms, lọc ảo giác phụ đề, ngưỡng ồn nền thích ứng cho quạt laptop), TTS tách câu `edge-tts` + dự phòng ngoại tuyến `System.Speech`, Call Mode 60fps (**Mascot v2 / Shadow Orb / PNGTuber**) hỗ trợ gọi rảnh tay VAD + Barge-In tai nghe, và bộ định tuyến đạt chuẩn trên **103 tình huống thực tế** (`>= 98%`, 0% cướp câu lập trình, 0% lọt E-Stop).

---

## Phanh khẩn cấp 3 lớp ở tầng OS (< 100ms)

1. **Lớp 1 — Phím cứng toàn cục `F12`:** Hoạt động từ mọi cửa sổ không cần quyền Administrator.
2. **Lớp 2 — Mouse Corner Failsafe:** Hất mạnh chuột vào góc trên-trái màn hình chính `(0 <= x <= 5, 0 <= y <= 5)` giữ `0.25s` (an toàn đa màn hình tọa độ âm).
3. **Lớp 3 — Voice Stop Intercept & Voice Guard:** Mọi khẩu lệnh dừng (`dừng`, `dừng lại`, `stop`, `hủy`, `ngưng`, `tắt ngay`, `abort`, `cancel`) luôn được kiểm tra **đầu tiên**, tuyệt đối không dán vào chat mà cắt cứng ngay lập tức.

Khi kích hoạt, hệ thống ngắt ngay mic/Hands-Free, hủy stream/đếm ngược, tắt TTS trong `<20ms` và dùng `psutil` chấm dứt đệ quy **duy nhất** cây tiến trình `windows-mcp` — tuyệt đối KHÔNG đụng tới Antigravity, VS Code hay Terminal.

---

## Cài đặt & Khởi chạy nhanh

```powershell
# 1. Cài môi trường ảo .venv bằng uv
uv python install 3.12
uv sync --python 3.12 --extra dev
# Tùy chọn nếu muốn nạp DLL CUDA cho GPU NVIDIA:
# uv sync --python 3.12 --extra dev --extra cuda

# 2. Bật / Tắt windows-mcp an toàn (tự sao lưu mcp_config.json.bak.<timestamp>)
.\scripts\toggle_mcp.ps1 -Status
.\scripts\toggle_mcp.ps1 -Enable

# 3. Tạo Desktop Shortcut chạy ngầm (không chớp cửa sổ dòng lệnh đen)
.\scripts\create-desktop-shortcut.ps1

# 4. Hoặc mở trực tiếp từ PowerShell
.\scripts\start-voice-pilot.ps1              # Ứng dụng Desktop App + System Tray (mặc định)
.\scripts\start-voice-pilot.ps1 --hud        # HUD nổi tkinter cổ điển
.\scripts\start-voice-pilot.ps1 --web-only   # Chỉ chạy server cục bộ
```

Để chuyển model Whisper, SQLite DB, ảnh chụp màn hình và log sang ổ khác (ví dụ ổ `D:`), tạo file `config.local.json` (đã có sẵn trong `.gitignore`):
```json
{
  "paths": {
    "whisper_model_dir": "D:\\Models\\whisper",
    "temp_dir": "D:\\Temp\\agy_voice",
    "uv_cache_dir": "D:\\Cache\\uv"
  }
}
```

---

## Bảng phím tắt & điều khiển

| Phím tắt / Nút | Chức năng |
| :--- | :--- |
| **`F9`** (Giữ nói, thả dịch) | Push-to-Talk (kèm Pre-Roll 300ms & nghe lại mic) |
| **`F12`** | Phanh khẩn cấp 3 lớp: cắt mic, tắt TTS, dừng stream & chấm dứt `windows-mcp` |
| **Hất chuột `(0..5, 0..5)` giữ `0.25s`** | Mouse Corner Failsafe — kích hoạt phanh khẩn cấp tức thì |
| **`Ctrl + K`** | Mở **Command Palette** tìm nhanh hành động, phiên chat, Workspace, Macro, App |
| **`Ctrl + Shift + C`** | Chuyển nhanh giữa giao diện Chat và **Call Mode 60fps** (Mascot v2 / Orb / PNGTuber) |
| **`Ctrl + V`** (trong ô chat) | Dán ảnh trực tiếp từ Clipboard để hỏi AI về màn hình |
| **`Ctrl + Alt + R`** | Đọc nhanh nội dung Clipboard bằng giọng nói |
| **`Esc`** | Hủy đếm ngược `1.2s` `AUTO_SEND` / thẻ xác nhận / đóng hộp thoại |
| **Khay hệ thống (System Tray)** | Nhấp đúp mở lại app; chuột phải điều khiển Call Mode, Hands-Free, MCP, E-Stop, Thoát |

---

## An toàn Bảo mật & Anti-Cheat

- **Chỉ chạy `127.0.0.1` + xác thực Token phiên:** Mọi API/WebSocket đều yêu cầu `X-Agy-Token` ngẫu nhiên theo phiên và kiểm tra `Origin` nội bộ (`401`/`403` với truy cập trái phép hoặc cross-origin), chống path traversal và kiểm tra magic bytes cho mọi tệp tải lên.
- **Chặn cứng Anti-Cheat Game:** Mọi thao tác gửi phím ảo (`Ctrl+V`/`Enter`) bị chặn tuyệt đối khi cửa sổ game/anti-cheat đang focus (`VALORANT-Win64-Shipping`, `Valorant`, `TslGame`, `PUBG`, `RiotClientServices`, `cs2`, `EasyAntiCheat`, `BEService`). Việc chỉ mở shortcut game bằng OS `startfile` hoàn toàn an toàn.
- **Không cần quyền Administrator & không rò rỉ đường dẫn cá nhân.**

---

## Kiểm thử & Phát triển

```powershell
uv run ruff format --check .
uv run ruff check .
uv run pytest -m "not live"   # Toàn bộ unit test offline + kiểm toán bảo mật + 103-case benchmark
uv run pytest                 # Chạy cả live test (edge-tts, faster-whisper, HUD)
```

## Giấy phép

Phát hành theo giấy phép [MIT](LICENSE).
