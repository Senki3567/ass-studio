# Sổ tay tra cứu các kho phụ đề và tài nguyên của người dùng

Tài liệu này ghi nhớ toàn bộ các kho phụ đề local, cloud và nguồn tra cứu của người dùng `CuongBa956` / `CuongwtBas`. Khi bắt đầu dự án mới hoặc cần tìm kiếm phụ đề tham khảo, tra cứu theo danh mục dưới đây trước khi tìm kiếm bên ngoài.

---

## 1. Kho Cloud Hugging Face (Dataset cá nhân)

- **URL kho chính**: `https://huggingface.co/datasets/CuongBa956/Subtitles/tree/main`
- **Chủ sở hữu**: `CuongBa956`
- **Cấu trúc lưu trữ**:
  - Mỗi tác phẩm được đóng gói trong một thư mục định dạng: `<Tên Anime/Phim> (<GoogleDrive_Album_ID>)`.
  - Bên trong mỗi thư mục gồm:
    - Các file phụ đề `.ass` / `.srt` từ các nguồn fansub Việt (`[TPN]`, `[KOGA]`, `[WSF-Hoshi]`, `[Waya]`,...) hoặc bản quyền (`[Bilibili]`, `[iQIYI]`,...).
    - Thư mục con `Fonts/`: Chứa toàn bộ các file font `.ttf` / `.otf` phục vụ riêng cho các file sub của tác phẩm đó.
    - File `media_info.json`: Chứa bảng thống kê chi tiết số tập, track sub, font trích xuất.
    - File `.zip`: Gói nén backup toàn bộ album (`<GoogleDrive_Album_ID>.zip`).
- **Cách tra cứu & tải qua API HTTP (Python / curl)**:
  - **Duyệt cây thư mục**:
    `https://huggingface.co/api/datasets/CuongBa956/Subtitles/tree/main/<URL_ENCODED_PATH>`
  - **Tải file raw trực tiếp**:
    `https://huggingface.co/datasets/CuongBa956/Subtitles/resolve/main/<URL_ENCODED_PATH>/<FILE_NAME>`

---

## 2. Kho lưu trữ Local (Ổ cứng cá nhân)

Thư mục gốc: `/media/cuongba956/External/Subtitles/`

- **`CuongwtBas Collection/`**:
  - Kho phụ đề tuyển chọn chất lượng cao của chính người dùng, phân chia theo chữ cái từ `#` đến `A` - `Z`.
  - Chứa các bản rip softsub hoàn chỉnh, bản remake, file `.ass` đã qua biên tập kỹ lưỡng kèm font gốc.
- **`vietnamese subtitles/`**:
  - Kho dump Subscene offline cực lớn (hơn 100,000 file zip/srt/ass của anime và phim điện ảnh/truyền hình).
  - Định dạng: Từng thư mục slug phim chứa các file zip `*_vietnamese-*.zip`.
- **`Sub + Font/` & `Sub/Soft/` & `Sub/Hard/`**:
  - Kho lưu trữ phụ đề theo từng mùa phát sóng, chia theo softsub và hardsub.
- **Thư mục nền tảng bản quyền**:
  - `Ani-One/`, `Bilibili/`, `Iqiyi/`, `FPT/`, `Crunchyroll/`: Phụ đề trích xuất từ các dịch vụ streaming chính thức.
- **Mirror phụ đề Nhật & Anh**:
  - `kitsunekko-mirror-main/`: Kho mirror phụ đề tiếng Nhật / tiếng Anh từ Kitsunekko.

---

## 3. Các nền tảng tra cứu quốc tế

- **SeaDex (`releases.moe`)**:
  - Hệ thống thẩm định và chấm điểm bản raw / release anime tốt nhất cộng đồng.
  - API PocketBase: `https://releases.moe/api/collections/entries/records?filter=(alID='<AniList_ID>')`
- **Typesetting Subs (`subs.typesetting.cc`)**:
  - Kho tổng hợp phụ đề Typeset chất lượng cao và font trọn gói.
  - Xác thực qua biến môi trường `ASS_STUDIO_SUBS_PASSWORD` hoặc chạy `scripts/typesetting_subs.py login --password <PASS>` (lưu cấu hình riêng quyền `600`, không lưu mật khẩu trong repo).
  - Endpoint tải font theo face ID: `https://subs.typesetting.cc/api/fonts/zip?faces=<FaceID_1>,<FaceID_2>`
- **Nyaa (`nyaa.si`)**:
  - Kho chia sẻ torrent raw BD/WEB anime.

