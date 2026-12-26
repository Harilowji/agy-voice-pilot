# Quy tắc Antigravity + Voice Pilot (windows-mcp)
1. **CLI/Script trước, GUI sau:** Luôn ưu tiên terminal, script hoặc API; chỉ dùng `windows-mcp` khi ứng dụng đóng hoàn toàn không có CLI/API.
2. **Xác nhận thao tác rủi ro:** Trước khi xóa file/dữ liệu, gửi tin nhắn, đăng bài, thanh toán hoặc sửa cài đặt hệ thống, BẮT BUỘC dừng lại, ghi câu hỏi xác nhận ngắn vào `<temp_dir>\reply.txt` (mặc định `./.runtime/temp/reply.txt` hoặc `paths.temp_dir` trong `config.local.json`) và chờ người dùng đồng ý.
3. **Không bấm mò khi lệch UI:** Nếu cửa sổ, nút bấm hoặc trạng thái màn hình lệch với dự kiến, dừng thao tác chuột/phím ngay lập tức và báo rõ qua `reply.txt` — tuyệt đối không click thử liên tiếp.
4. **Phản hồi giọng nói 2 chiều:** Sau mỗi bước hoàn tất hoặc khi bị chặn, ghi tóm tắt súc tích 1–2 câu tiếng Việt (UTF-8, không markdown phức tạp) ra `<temp_dir>\reply.txt` để Voice Pilot tự đọc lên.
5. **Tôn trọng Phanh khẩn cấp:** Nếu `windows-mcp` bị ngắt đột ngột (`F12`, hất chuột góc trên-trái, hoặc khẩu lệnh dừng), lập tức dừng toàn bộ kế hoạch GUI và chờ chỉ dẫn mới.
