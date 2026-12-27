# agy-voice-pilot (Tiếng Việt)

> **Hệ thống điều khiển Antigravity bằng giọng nói 2 chiều + Phanh khẩn cấp 3 lớp ở tầng OS** kết hợp tự động hóa chuột/bàn phím Windows (`windows-mcp`).
>
> 📖 English documentation: see [README.md](README.md)

---

## Có gì mới trong v0.4.0 — Bộ định tuyến Desktop 2 tầng & Shortcut chạy ngầm

- **Bộ định tuyến tự động hóa Desktop 2 tầng (Zero-Config):**
  - **Tầng 1 — Fast Path (`<50ms`, 0 token cloud):** Tự động quét shortcut `.lnk` trong Windows Start Menu (`ProgramData` + `%APPDATA%`), Desktop và các ứng dụng `PATH` phổ biến vào chỉ mục tìm mờ trong RAM khi khởi động (mục `apps`/`links` trong `config.local.json` hoàn toàn tùy chọn ghi đè). Xử lý tức thì lệnh mở app/game (chỉ khởi chạy tiến trình — an toàn anti-cheat), chuyển cửa sổ, phóng to/thu nhỏ/chia trái-phải, đẩy sang màn phụ, điều khiển âm lượng/nhạc và mở deep-link (`discord://`, URL).
  - **Tầng 2 — Bàn giao GUI tự động (`Antigravity + windows-mcp`):** Phân loại yêu cầu thao tác đa bước bên trong app (heuristic VI/EN + tùy chọn phân loại bằng LM Studio fail-open `0.8s`), đính kèm **Live Desktop Context Snapshot** (cửa sổ đang mở qua `EnumWindows`, loại trừ chính `agy-voice-pilot`) rồi đẩy thẳng cho Antigravity kèm chỉ thị tuân thủ `game_blocklist`, không làm ảnh hưởng prompt lập trình bình thường.
- **Công tắc `MCP: ON / OFF` ngay trên Top Bar & nút "Enable MCP & Retry":** Bật/tắt `windows-mcp` 1 chạm ngay trên thanh trên cùng (`GET /api/mcp/status`, `POST /api/mcp/toggle` gọi `scripts/toggle_mcp.ps1`), kèm cảnh báo và nút **"Enable MCP & Retry"** ngay trong khung chat nếu gọi tác vụ GUI khi MCP đang tắt.
- **Trình tạo Desktop Shortcut chạy ngầm (`scripts/create-desktop-shortcut.ps1`):** Tạo shortcut `AGY Voice Pilot.lnk` ngoài Desktop trỏ thẳng tới `.venv\Scripts\pythonw.exe -m agy_voice_pilot.main --app` kèm icon tím-tối đa kích thước (`app_icon.ico`) — mở app sạch gọn hoàn toàn không chớp cửa sổ dòng lệnh đen (hỗ trợ `-Remove`).

---

## Có gì mới trong v0.3.0 — Ứng dụng Chatbot Giọng nói Desktop

- **Desktop App gọn nhẹ (`--app`, không cần Node/Electron):** Backend FastAPI + Uvicorn + WebSockets chỉ bind `127.0.0.1:8765` (tự chọn cổng trống nếu bận), bảo vệ bằng token phiên ngẫu nhiên chống CSRF/truy cập chéo, tự mở cửa sổ frameless bằng Microsoft Edge/Chrome `--app` với giao diện Dark-Glass 100% offline.
- **2 Chế độ Chat linh hoạt (đổi theo phiên hoặc từng tin nhắn):**
  - **LM Studio Streaming:** Tự lấy danh sách model (`GET /v1/models`), stream token trực tiếp qua WebSocket và đọc nối tiếp từng câu hoàn chỉnh bằng `TTSEngine` khi bật Auto-Read.
  - **Antigravity Bridge:** Đẩy prompt văn bản/giọng nói qua `SafeDispatcher` (giữ nguyên `SAFE_PASTE`/`AUTO_SEND`, whitelist, chặn game anti-cheat, đếm ngược `1.2s` hủy bằng `Esc`) và nhận lại phản hồi từ `reply.txt` ngay trong khung chat.
- **Lịch sử chat SQLite (`chat_history.db`, chế độ WAL):** Lưu hoàn toàn trong `config.temp_dir` (hỗ trợ tạo/đổi tên/xóa/tìm kiếm phiên, xuất `.md`, xem bản gốc vs bản đã trau chuốt, nút Đọc/Sao chép/Gửi sang Antigravity cho từng tin nhắn).
- **Voice Composer & Ngăn kéo Cài đặt / Live Logs:** Thanh sóng âm RMS ~25Hz, nút Mic bấm/giữ đồng bộ phím cứng `F9`, banner đếm ngược `AUTO_SEND`, nút đỏ **`STOP (F12)`** luôn hiển thị, trình chỉnh sửa `config.local.json` an toàn (atomic write) và xem trực tiếp `agy-voice-pilot.log`.
- **Chế độ CLI:** `agy-voice-pilot` / `--app` (Desktop Chatbot), `--hud` (HUD nổi `tkinter` cổ điển), `--web-only` (chạy server không mở trình duyệt), `--mini-hud`, `--smoke-hud`, `--check-stt`.

---

## Có gì mới trong v0.2.0

- **TTS tách câu (Producer–Consumer) & bộ lọc code/traceback:** Tự loại bỏ Python traceback, gom các khối mã rào thành thông báo ngắn, thay URL thô thành `"đường dẫn"` và phát sớm câu đầu tiên (tái sử dụng `OutputStream` tránh tiếng lách cách, giữ nguyên ngắt tiếng `<20ms`).
- **Thanh đo mức mic 4px & đếm ngược `AUTO_SEND` hủy bằng `Esc`:** Hiển thị mức RMS thời gian thực ngay trên HUD không cướp focus và thanh tiến trình đếm ngược `1.2s` kèm xem trước nội dung, bấm `Esc` hủy tức thì (không chặn `Enter`).
- **Hậu xử lý transcript bằng Local LLM không thêm thư viện + từ điển Whisper:** Hỗ trợ endpoint OpenAI-compatible (như LM Studio, mặc định tắt, fail-open tuyệt đối khi quá hạn/lỗi/sinh dài) cùng `initial_prompt` tự gộp glossary cho `faster-whisper`.
- **Phím tắt cấu hình động, khóa 1 phiên chạy, log xoay vòng & Voice Macros:** Chống kẹt phím modifier bằng Win32 `GetAsyncKeyState` + debounce, khóa Windows mutex chống chạy trùng phiên, file log xoay vòng `2 MB` (`agy-voice-pilot.log`), và bộ nhận lệnh nhanh VI/EN + macro prompt (hỗ trợ `file:` chống path traversal).
- **Sửa lỗi độ ổn định:** Chống kích hoạt nhầm Mouse Corner Failsafe trên màn hình phụ có tọa độ âm, khớp chính xác `process_stem` tránh bắt nhầm tab trình duyệt, chấm dứt đệ quy tiến trình con của `windows-mcp`, và khóa đồng bộ + giới hạn thời lượng ghi âm mic.

---

## Điểm nổi bật

- **Nhận giọng nói cục bộ (`faster-whisper`):** Tải model `small` vào thư mục cấu hình, tự ưu tiên GPU CUDA (`float16`) và fallback mượt sang CPU (`int8`) nếu thiếu DLL CUDA — không crash khi khởi động. Hỗ trợ `initial_prompt` tiếng Việt pha thuật ngữ kỹ thuật.
- **Phản hồi 2 chiều (`edge-tts` + `tts_phonetics.json`):** Đọc báo cáo trực tiếp trong tiến trình bằng PyAV + `sounddevice` (không bật media player ngoài), chuẩn hóa phát âm thuật ngữ (`AI` -> `ây ai`, `GitHub` -> `gít hắp`, `MCP` -> `em xi pi`...), tự đọc `<temp_dir>\reply.txt` và hỗ trợ `Ctrl+Alt+R` đọc nhanh Clipboard.
- **Phanh khẩn cấp 3 lớp (< 100ms):**
  1. **Lớp 1 — Phím cứng toàn cục `F12`.**
  2. **Lớp 2 — Mouse Corner Failsafe:** Hất chuột vào góc trên-trái màn hình `(x <= 5, y <= 5)` giữ liên tục `0.25s`.
  3. **Lớp 3 — Voice Stop Intercept & Voice Guard:** Các khẩu lệnh dừng (`dừng`, `dừng lại`, `stop`, `hủy`, `ngưng`, `tắt ngay`, `abort`, `cancel`) bị chặn tuyệt đối, **không bao giờ dán vào chat** mà kích hoạt thẳng phanh khẩn cấp. Có nút bật/tắt **Voice Guard** trên HUD (mặc định TẮT khi rảnh, bật khi AI đang tự bấm GUI).
- **Cắt cứng chuẩn xác tầng OS:** Khi kích hoạt phanh, hệ thống cắt ngay ghi âm, hủy hàng đợi gửi, ngắt tiếng TTS tức thì, dùng `psutil` tìm và `terminate()` (fallback `kill()`) **duy nhất** tiến trình `windows-mcp` — tuyệt đối KHÔNG đụng tới Antigravity, VS Code hay Terminal.
- **HUD kính tối không cướp focus (`WS_EX_NOACTIVATE`):** Luôn nổi trên cùng, gọn nhẹ, chuyển 1 chạm giữa `SAFE_PASTE` (dán chờ kiểm tra) và `AUTO_SEND` (đếm ngược hủy `1.2s`, chỉ chạy trong whitelist).
- **An toàn Anti-Cheat:** Chặn cứng mọi thao tác gửi phím vào các tiến trình game như `VALORANT-Win64-Shipping`, `TslGame`, `Valorant`, `PUBG` ở cả hai chế độ. Không yêu cầu quyền Administrator.

---

## Cài đặt nhanh (Quickstart)

### 1. Cài môi trường ảo `.venv` bằng `uv`
```powershell
uv python install 3.12
uv sync --python 3.12 --extra dev
# Tùy chọn nếu muốn nạp thư viện CUDA cho GPU NVIDIA:
# uv sync --python 3.12 --extra dev --extra cuda
```

### 2. Tùy biến đường dẫn cục bộ (không commit lên Git)
Mặc định `config.example.json` dùng đường dẫn tương đối (`./.runtime/models`, `./.runtime/temp`). Để đặt model Whisper, file tạm và cache `uv` sang ổ đĩa khác, tạo file `config.local.json` (đã có sẵn trong `.gitignore`):
```json
{
  "paths": {
    "whisper_model_dir": "D:\\Models\\whisper",
    "temp_dir": "D:\\Temp\\agy_voice",
    "uv_cache_dir": "D:\\Cache\\uv"
  }
}
```

### 3. Bật / Tắt `windows-mcp` cho Antigravity
```powershell
# Kiểm tra trạng thái hiện tại
.\scripts\toggle_mcp.ps1 -Status

# Bật windows-mcp (tự sao lưu mcp_config.json.bak.<timestamp> trước khi ghi)
.\scripts\toggle_mcp.ps1 -Enable

# Tắt gọn windows-mcp khi chỉ code thuần cho tiết kiệm token
.\scripts\toggle_mcp.ps1 -Disable
```

### 4. Khởi chạy 1 chạm hoặc tạo Shortcut ngoài Desktop (không chớp cửa sổ đen)
```powershell
# Tùy chọn: tạo shortcut "AGY Voice Pilot" ngoài Desktop (chạy ngầm qua pythonw.exe)
.\scripts\create-desktop-shortcut.ps1
# Gỡ shortcut nếu không cần:
# .\scripts\create-desktop-shortcut.ps1 -Remove

# Mở ứng dụng Desktop Voice Chatbot (mặc định --app)
.\scripts\start-voice-pilot.ps1

# Hoặc dùng HUD nổi tkinter siêu gọn cổ điển
.\scripts\start-voice-pilot.ps1 --hud

# Chỉ chạy server cục bộ (không mở cửa sổ trình duyệt)
.\scripts\start-voice-pilot.ps1 --web-only
```
Dán nội dung file [prompts/antigravity_voice_rules.md](prompts/antigravity_voice_rules.md) vào phiên Antigravity để agent tuân thủ quy tắc CLI trước / GUI sau và tự ghi tóm tắt ngắn ra `<temp_dir>\reply.txt`.

---

## Bảng phím tắt & điều khiển

| Phím tắt / Nút | Chức năng |
| :--- | :--- |
| **`F9`** (Giữ để nói, thả để dịch) | Push-to-Talk nhận giọng nói tiếng Việt / Anh |
| **`F12`** | Phanh khẩn cấp: cắt mic, tắt TTS, hủy hàng đợi, chấm dứt `windows-mcp` |
| **Hất chuột góc `(0, 0)` giữ `0.25s`** | Mouse Corner Failsafe — kích hoạt phanh khẩn cấp tức thì |
| **`Ctrl + Alt + R`** | Đọc nhanh nội dung Clipboard hiện tại |
| **Nút `SAFE / AUTO`** | Chuyển chế độ `SAFE_PASTE` (mặc định) và `AUTO_SEND` (`1.2s` đếm ngược hủy) |
| **Nút `GUARD: OFF/ON`** | Bật/tắt nghe khẩu lệnh ngắt rảnh tay khi AI đang tự thao tác GUI |
| **Nút đỏ `STOP (F12)`** | Bấm dừng khẩn cấp trực tiếp trên HUD (không cướp focus cửa sổ) |

---

## Kiểm thử & Phát triển

```powershell
# Kiểm tra style / lint
uv run ruff check .

# Chạy unit test chuẩn CI (không cần mạng / GPU / loa)
uv run pytest -m "not live"

# Chạy toàn bộ test bao gồm test thực tế (edge-tts, faster-whisper, HUD smoke)
uv run pytest
```

## Giấy phép

Phát hành theo giấy phép [MIT](LICENSE).
