# Chẩn đoán softsub và lỗi trim/apply tracking

Đọc khi từng frame có vẻ khớp nhưng playback lệch/drop, preview/editor khác nhau, hoặc trim/apply thừa frame. Dùng [video-evidence.md](video-evidence.md) cho PTS và [render-performance.md](render-performance.md) cho phép đo.

## Phân biệt bốn nơi có thể sai

1. Dữ liệu tracking/hình học: glyph hoặc mask lệch ngay native frame tương ứng.
2. Timeline/resampling: overlay frame trước xuất hiện trên video frame hiện tại; lỗi hay xuất hiện định kỳ khi đổi FPS/timebase hoặc làm tròn centisecond.
3. Hiệu suất: decode, raster, upload/blend/display không kịp; rendered screenshot đúng nhưng phát mất frame.
4. Player/editor khác pipeline: font fallback, SAR/LayoutRes, nội suy video nhưng sub ở pass khác, colorspace hoặc cấu hình cache khác.

Tạo clip thử chính xác từ raw, ASS đã có hash và font đúng. So standalone overlay + composite native + preview encode + softsub trong player đang dùng. Preview burn-in tốt không chứng minh softsub tốt, và native render tốt không chứng minh timestamp encode đúng.

Nếu có lệch định kỳ, ghi native frame/PTS, event active và output timebase tại mốc lỗi. Kiểm tra sample frame trước/tại/sau lỗi và cực trị, không chỉ kiểm tra frame chọn ngẫu nhiên. Dùng native move/transform cho đoạn thực sự tuyến tính có thể tránh lượng event FBF và bước nhảy rounding, nhưng không thay motion phức tạp bằng đường thẳng khi residual không cho phép.

## Thử player với bằng chứng

Ghi phiên bản player, file cấu hình có ảnh hưởng, độ phân giải cửa sổ/fullscreen, decode mode, bộ lọc video, refresh/interpolation và đúng ASS/font được nạp. Thử cùng đoạn với: video không sub; sub gốc; sub tối ưu. Thu số dropped/late frames và renderer timing nếu player cung cấp; so nhiều lượt ngắn tương đương, không suy lỗi sub từ một lần máy đang bận.

Nếu video không sub cũng drop, báo rõ giới hạn pipeline/máy. Nếu chỉ sub drop, profile sign + full ASS, nhất là overlap và seek. Nếu nghi nội suy video/sub khác pass, thử một phiên cấu hình tạm theo tài liệu đúng phiên bản; giữ cấu hình người dùng. Việc đổi player setting để chạy thử là chẩn đoán, không hoàn thành yêu cầu “tối ưu chính effect”. Không sửa cấu hình toàn máy hoặc cài font chỉ vì phép thử cần nó nếu yêu cầu chưa bao gồm.

Trong lịch sử repo, native move từng khoảng 0,29 ms/frame nhưng softsub vẫn lệch/giật; thử pipeline phát giúp khoanh nguyên nhân, còn bản tối ưu vẫn chưa chứng minh hết drop. Đây là bài học về ranh giới kiểm chứng, không phải số hiệu suất hiện hành hoặc lời khuyên tắt nội suy cho mọi máy.

## Reuse hình học qua font khi có nhiều shape lặp

Nếu sign có hàng trăm mảnh vector và outline lặp qua FBF, cân nhắc mã hóa outline duy nhất thành glyph font, giữ event transform/màu riêng. Mapping glyph cần deterministic, family riêng tránh đụng font khác, metric/advance có chủ đích, giữ holes và nguồn outline. Đây là lựa chọn cần đo; giảm MB không tự bảo đảm cache/raster tốt hơn. Giữ compatibility, font delivery và editability trong tiêu chí chọn.

Benchmark trước/sau với renderer độc lập/cùng font/cùng timeline, render full trajectory và xem playback trên target. Một case EP06 từng giảm 71,8 → 3,65 MB và 26,4 → 14,0 ms/frame theo báo cáo lịch sử, nhưng mpv fullscreen vẫn drop ngay cả không sub. Không dùng số này làm ngưỡng đảm bảo máy yếu hoặc sao chép script/nguồn đã bị dọn.

## Trim/apply: đếm endpoint trước khi sửa script

Ghi rõ start/end là event time, native frame index hay clip-relative index. Hai index inclusive a..b có b-a+1 frame; một khoảng half-open [a,b) có b-a. ASS End là lúc ngừng active, nhưng phép time→frame của editor/macro có thể dùng semantics riêng; kiểm tra implementation và mẫu thực trước khi xóa/cộng `+1`.

Test đúng các case: một frame, Start/End sát ranh, End ở cut, CFR phân số, PTS có offset, và VFR nếu macro hỗ trợ. So frame editor lựa chọn với ảnh thực được trim, không chỉ assert công thức nội bộ. Kiểm tra `first_pts`, `last_pts`, count và FPS/timebase; ffmpeg seek/FPS conversion có thể lặp/bỏ ảnh.

Khi sửa macro được yêu cầu, xác định đúng bản đang cài, sao lưu và patch hẹp. Lỗi Linux/LuaJIT ở exit status/encoder không được gọi là lỗi timing nếu count chưa chứng minh. Script test và trim thật không xác nhận nút GUI đã hoạt động; nếu chưa thao tác GUI, nói rõ. Không áp “bỏ +1” thành quy tắc universal từ một bản Aegisub Motion từng lỗi.
