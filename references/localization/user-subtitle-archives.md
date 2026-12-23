# User Subtitle Archives & Resource Lookup Handbook

This handbook records the local, cloud, and external subtitle archives belonging to `CuongBa956` / `CuongwtBas`. When starting a new project or searching for reference subtitles, check these sources before searching externally.

## 1. Hugging Face Cloud Archive (Personal Dataset)

- **Primary repo URL**: `https://huggingface.co/datasets/CuongBa956/Subtitles/tree/main`
- **Owner**: `CuongBa956`
- **Directory layout**:
  - Each title is packaged in a folder formatted as `<Anime/Film Title> (<GoogleDrive_Album_ID>)`.
  - Inside each folder:
    - `.ass` / `.srt` subtitles from Vietnamese fansubs (`[TPN]`, `[KOGA]`, `[WSF-Hoshi]`, `[Waya]`, ...) or official streams (`[Bilibili]`, `[iQIYI]`, ...).
    - `Fonts/` subfolder: all `.ttf` / `.otf` fonts used by that title's subtitles.
    - `media_info.json`: detailed statistics on episode count, subtitle tracks, and extracted fonts.
    - `.zip`: full album backup archive (`<GoogleDrive_Album_ID>.zip`).
- **MCP-first lookup (`huggingface` MCP)**:
  - When `huggingface` MCP is connected in the session, prefer `hf_fs` / `hub_repo_details` on `datasets/CuongBa956/Subtitles` over manual `curl`/HTTP scripts.
- **HTTP API fallback (Python / curl)**:
  - **Browse directory tree**:
    `https://huggingface.co/api/datasets/CuongBa956/Subtitles/tree/main/<URL_ENCODED_PATH>`
  - **Download raw file directly**:
    `https://huggingface.co/datasets/CuongBa956/Subtitles/resolve/main/<URL_ENCODED_PATH>/<FILE_NAME>`

## 2. Local Storage (Personal External Drive)

Root path: `/media/cuongba956/External/Subtitles/`

- **`CuongwtBas Collection/`**:
  - Curated high-quality personal collection indexed alphabetically from `#` and `A`–`Z`.
  - Contains complete softsub rips, remakes, and carefully edited `.ass` files bundled with original fonts.
- **`vietnamese subtitles/`**:
  - Large offline Subscene dump (100,000+ `.zip`/`.srt`/`.ass` files for anime, films, and TV series).
  - Layout: per-title slug folders containing `*_vietnamese-*.zip` archives.
- **`Sub + Font/` & `Sub/Soft/` & `Sub/Hard/`**:
  - Seasonal anime subtitle archives split into softsub and hardsub.
- **Official streaming platform folders**:
  - `Ani-One/`, `Bilibili/`, `Iqiyi/`, `FPT/`, `Crunchyroll/`: subtitles extracted from official licensed streams.
- **Japanese & English subtitle mirror**:
  - `kitsunekko-mirror-main/`: local mirror of Japanese and English subtitles from Kitsunekko.

## 3. International Lookup Platforms

- **AniList (`anilist` MCP) & SeaDex (`releases.moe`)**:
  - Use **`anilist` MCP** (`search_anime`, `get_anime`, `get_character`, `get_staff`, `get_studio`) to resolve exact `alID`, character names/genders/relationships (for Vietnamese pronouns/honorifics & `series_bible.json`), and OP/ED credits.
  - Community index ranking the best anime raw/mux releases via PocketBase API: `https://releases.moe/api/collections/entries/records?filter=(alID='<AniList_ID>')`
- **Typesetting Subs (`subs.typesetting.cc`)**:
  - Curated archive of high-craft typeset subtitles and complete font packs.
  - **MCP-first**: When **`typesetting-subs` MCP** is connected, use `search_anime`, `get_anime_episodes`, `get_episode_subtitles`, and `download_subtitle_file` directly.
  - **CLI fallback**: Authenticate via `ASS_STUDIO_SUBS_PASSWORD` or `scripts/typesetting_subs.py login --password <PASS>` (stored in a `600`-permission local config; never commit passwords to the repo).
  - Font download endpoint by face ID: `https://subs.typesetting.cc/api/fonts/zip?faces=<FaceID_1>,<FaceID_2>`
- **Nyaa (`nyaa.si`)**:
  - Public anime BD/WEB raw torrent index.
