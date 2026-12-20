#!/usr/bin/env python3
"""
CLI & API client for fonts.typesetting.cc (Fansub & Typography Catalog).
Companion to typesetting_subs.py in ass-studio.

Supports:
  - Fixed password authentication (persisted to ~/.config/ass-studio/typesetting_fonts.json)
  - Natural-language visual description search (/api/families?describe=...)
  - Visual tag/mood/Vietnamese-language search (/api/families, /api/tags)
  - Batch SHA-256 font file lookup (/api/lookup)
  - Cropped image font recognition (/api/fontrec/identify)
  - ASS script font & glyph audit (/api/ass/fonts)
  - Visual similarity matches (/api/families/{id}/matches)
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.cookiejar
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import os

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _common  # noqa: E402

CONFIG_FILE = Path.home() / ".config" / "ass-studio" / "typesetting_fonts.json"
PASSWORD_ENV_VAR = "ASS_STUDIO_FONTS_PASSWORD"
BASE_URL_ENV_VAR = "ASS_STUDIO_FONTS_BASE_URL"
DEFAULT_BASE_URL = "https://fonts.typesetting.cc"
DEFAULT_PASSWORD: str | None = None
LOCAL_DB_CANDIDATES = tuple(
    p for p in (
        Path(os.environ["ASS_STUDIO_FONT_DB"]).expanduser() if os.environ.get("ASS_STUDIO_FONT_DB") else None,
        Path(__file__).resolve().parent.parent / "data" / "font_intel.sqlite",
        Path.home() / ".local" / "share" / "ass-studio" / "font_intel.sqlite",
        Path(__file__).resolve().parent / "font_intel.sqlite",
    ) if p is not None
)


def _lookup_local_db(family_ids: list[int] | None = None, names: list[str] | None = None) -> tuple[dict[int, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Cross-reference remote family IDs / names against local font_intel.sqlite if available."""
    import sqlite3
    db_p = _common.resolve_font_db_path()
    if not db_p.is_file():
        return {}, {}
    by_id: dict[int, list[dict[str, Any]]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    try:
        conn = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        fids = [int(x) for x in (family_ids or []) if x]
        if fids:
            ph = ",".join("?" for _ in fids)
            for r in conn.execute(
                f"SELECT cc_family_id, family_id1, subfamily_id2, primary_path, vi_count, vi_fake_cmap, case_behavior, cap_scale, avg_advance_em "
                f"FROM faces WHERE cc_family_id IN ({ph}) ORDER BY vi_count DESC",
                fids,
            ).fetchall():
                by_id.setdefault(int(r["cc_family_id"]), []).append({
                    "ass_fn": r["family_id1"],
                    "subfamily": r["subfamily_id2"],
                    "bold": -1 if _common.is_bold_subfamily(r["subfamily_id2"]) else 0,
                    "italic": -1 if _common.is_italic_subfamily(r["subfamily_id2"]) else 0,
                    "vi_count": r["vi_count"],
                    "vi_fake_cmap": bool(r["vi_fake_cmap"]),
                    "case_behavior": r["case_behavior"],
                    "cap_scale": r["cap_scale"],
                    "avg_advance_em": r["avg_advance_em"],
                    "path": r["primary_path"],
                })
        nms = [n.strip().casefold() for n in (names or []) if n and n.strip()]
        if nms:
            ph = ",".join("?" for _ in nms)
            for r in conn.execute(
                f"SELECT LOWER(family_id1) AS nm, family_id1, subfamily_id2, primary_path, vi_count, vi_fake_cmap, case_behavior, cap_scale, avg_advance_em "
                f"FROM faces WHERE LOWER(family_id1) IN ({ph}) ORDER BY vi_count DESC",
                nms,
            ).fetchall():
                by_name.setdefault(str(r["nm"]), []).append({
                    "ass_fn": r["family_id1"],
                    "subfamily": r["subfamily_id2"],
                    "bold": -1 if _common.is_bold_subfamily(r["subfamily_id2"]) else 0,
                    "italic": -1 if _common.is_italic_subfamily(r["subfamily_id2"]) else 0,
                    "vi_count": r["vi_count"],
                    "vi_fake_cmap": bool(r["vi_fake_cmap"]),
                    "case_behavior": r["case_behavior"],
                    "cap_scale": r["cap_scale"],
                    "avg_advance_em": r["avg_advance_em"],
                    "path": r["primary_path"],
                })
        conn.close()
    except (sqlite3.Error, OSError):
        return {}, {}
    return by_id, by_name


def _annotate_local_status(entry: dict[str, Any], by_id: dict[int, list[dict[str, Any]]], by_name: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    fid = entry.get("id") or entry.get("family_id")
    nm = (entry.get("name") or "").strip().casefold()
    hits = (by_id.get(int(fid), []) if fid else []) or by_name.get(nm, [])
    entry["installed_locally"] = bool(hits)
    if hits:
        entry["local_faces"] = hits[:4]
    return entry


class TypesettingFontsClient:
    def __init__(
        self,
        base_url: str | None = None,
        password: str | None = None,
        cookie_str: str | None = None,
        *,
        auto_login: bool = True,
    ):
        resolved_base = base_url or os.environ.get(BASE_URL_ENV_VAR) or DEFAULT_BASE_URL
        self.base_url = resolved_base.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self.opener.addheaders = [
            ("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"),
            ("Accept", "application/json, text/html, */*"),
        ]

        saved = self._load_saved_config()
        env_pwd = os.environ.get(PASSWORD_ENV_VAR, "").strip() or None
        self.password = password or env_pwd or saved.get("password") or DEFAULT_PASSWORD
        cookie_to_load = cookie_str or saved.get("cookie")
        if cookie_to_load:
            self.set_cookie_string(cookie_to_load)
        elif auto_login and self.password:
            self.login()

    def _load_saved_config(self) -> dict[str, Any]:
        if CONFIG_FILE.is_file():
            try:
                return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        return {}

    def save_config(self, password: str | None = None, cookie_str: str | None = None) -> None:
        try:
            CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = self._load_saved_config()
            if password is not None:
                data["password"] = password
            if cookie_str is not None:
                data["cookie"] = cookie_str
            CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.chmod(CONFIG_FILE, 0o600)
        except OSError:
            pass

    def set_cookie_string(self, cookie_str: str) -> None:
        domain = urllib.parse.urlparse(self.base_url).hostname or "fonts.typesetting.cc"
        for item in cookie_str.split(";"):
            item = item.strip()
            if "=" in item:
                k, v = item.split("=", 1)
                c = http.cookiejar.Cookie(
                    version=0, name=k.strip(), value=v.strip(),
                    port=None, port_specified=False,
                    domain=domain, domain_specified=True, domain_initial_dot=False,
                    path="/", path_specified=True,
                    secure=True, expires=None, discard=False,
                    comment=None, comment_url=None, rest={"HttpOnly": None},
                )
                self.cj.set_cookie(c)

    def get_cookie_header(self) -> str:
        domain = urllib.parse.urlparse(self.base_url).hostname or "fonts.typesetting.cc"
        cookies = [f"{c.name}={c.value}" for c in self.cj if c.domain == domain or domain.endswith(c.domain)]
        return "; ".join(cookies)

    def login(self, password: str | None = None) -> tuple[bool, str]:
        pwd = password or self.password or os.environ.get(PASSWORD_ENV_VAR, "").strip() or None
        if not pwd:
            return (
                False,
                f"Chưa cấu hình mật khẩu. Truyền --password, đặt biến môi trường {PASSWORD_ENV_VAR}, hoặc lưu trong {CONFIG_FILE}.",
            )
        data = urllib.parse.urlencode({"password": pwd, "next": "/"}).encode("utf-8")
        req = urllib.request.Request(f"{self.base_url}/login", data=data, method="POST")
        try:
            resp = self.opener.open(req, timeout=20)
            html = resp.read().decode("utf-8", errors="replace")
            if "Wrong password" in html or 'id="password"' in html:
                return False, "Mật khẩu không đúng (Wrong password)."
            self.save_config(password=pwd, cookie_str=self.get_cookie_header())
            return True, "Đăng nhập fonts.typesetting.cc thành công."
        except urllib.error.HTTPError as e:
            return False, f"HTTP {e.code}: {e.reason}"
        except Exception as e:
            return False, str(e)

    def _request_json(
        self,
        endpoint: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> Any:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        hdrs = dict(headers or {})
        for attempt in range(2):
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            try:
                resp = self.opener.open(req, timeout=timeout)
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
            except json.JSONDecodeError as e:
                if attempt == 0:
                    ok, msg = self.login()
                    if ok:
                        continue
                    raise PermissionError(f"Session expired and re-login failed: {msg}") from e
                raise RuntimeError(f"Non-JSON response on {endpoint}: {e}") from e
            except urllib.error.HTTPError as e:
                if e.code in (302, 401, 403) and attempt == 0:
                    ok, msg = self.login()
                    if not ok:
                        raise PermissionError(f"Login failed: {msg}")
                    continue
                err_body = e.read().decode("utf-8", errors="replace")[:300]
                raise RuntimeError(f"HTTP {e.code} on {endpoint}: {err_body}") from e

    def get_tags(self) -> dict[str, Any]:
        return self._request_json("/api/tags")

    def search_families(
        self,
        q: str | None = None,
        describe: str | None = None,
        lang: str | None = None,
        font_class: str | None = None,
        tags: list[str] | None = None,
        use: str | None = None,
        script: str | None = None,
        limit: int = 20,
        sort: str | None = None,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("limit", str(limit))]
        if q:
            params.append(("q", q))
        if describe:
            params.append(("describe", describe))
        if lang:
            params.append(("lang", lang))
        if font_class:
            params.append(("class", font_class))
        if use:
            params.append(("use", use))
        if script:
            params.append(("script", script))
        if sort:
            params.append(("sort", sort))
        for t in tags or []:
            params.append(("tag", t))
        qs = urllib.parse.urlencode(params)
        return self._request_json(f"/api/families?{qs}")

    def get_family(self, family_id: int | str) -> dict[str, Any]:
        return self._request_json(f"/api/families/{family_id}")

    def get_families_batch(self, family_ids: list[int], workers: int = 12) -> dict[int, dict[str, Any]]:
        results: dict[int, dict[str, Any]] = {}

        def _fetch(fid: int) -> tuple[int, dict[str, Any] | None]:
            try:
                return fid, self.get_family(fid)
            except Exception:
                return fid, None

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for fid, data in ex.map(_fetch, family_ids):
                if data is not None:
                    results[fid] = data
        return results

    def get_family_matches(self, family_id: int | str) -> dict[str, Any]:
        return self._request_json(f"/api/families/{family_id}/matches")

    def get_typeface(self, typeface_id: int | str) -> dict[str, Any]:
        return self._request_json(f"/api/typefaces/{typeface_id}")

    def lookup_hashes(self, hashes: list[str], paths_limit: int = 1) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        for i in range(0, len(hashes), 5000):
            chunk = hashes[i:i + 5000]
            payload = json.dumps({"hashes": chunk, "paths_limit": paths_limit}).encode("utf-8")
            res = self._request_json(
                "/api/lookup",
                method="POST",
                body=payload,
                headers={"Content-Type": "application/json"},
                timeout=60,
            )
            all_items.extend(res.get("items", []))
        return all_items

    def identify_image(self, image_path: str | Path, k: int = 8, script: str | None = None, ocr: bool = True) -> dict[str, Any]:
        p = Path(image_path)
        raw = p.read_bytes()
        ext = p.suffix.lower()
        ctype = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
        qp: dict[str, str] = {"k": str(k)}
        if script:
            qp["script"] = script.strip().lower()
        if not ocr:
            qp["ocr"] = "false"
        qs = urllib.parse.urlencode(qp)
        return self._request_json(
            f"/api/fontrec/identify?{qs}",
            method="POST",
            body=raw,
            headers={"Content-Type": ctype},
            timeout=45,
        )

    def detect_image_lines(self, image_path: str | Path) -> dict[str, Any]:
        p = Path(image_path)
        raw = p.read_bytes()
        ext = p.suffix.lower()
        ctype = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
        return self._request_json(
            "/api/fontrec/detect",
            method="POST",
            body=raw,
            headers={"Content-Type": ctype},
            timeout=45,
        )

    def identify_image_bytes(self, raw: bytes, ctype: str = "image/png", k: int = 8, script: str | None = None, ocr: bool = True) -> dict[str, Any]:
        qp: dict[str, str] = {"k": str(k)}
        if script:
            qp["script"] = script.strip().lower()
        if not ocr:
            qp["ocr"] = "false"
        qs = urllib.parse.urlencode(qp)
        return self._request_json(
            f"/api/fontrec/identify?{qs}",
            method="POST",
            body=raw,
            headers={"Content-Type": ctype},
            timeout=45,
        )

    def get_preview_bytes(self, storage_key: str, face_index: int = 0) -> bytes:
        url = f"{self.base_url}/relay/previews/v1/{urllib.parse.quote(storage_key, safe='')}/{face_index}.webp"
        return self.opener.open(urllib.request.Request(url), timeout=25).read()

    def get_subset_bytes(self, storage_key: str, text: str, face_index: int = 0) -> bytes:
        qs = urllib.parse.urlencode({"text": text, "face_index": str(face_index)})
        url = f"{self.base_url}/relay/fonts/{urllib.parse.quote(storage_key, safe='')}/subset?{qs}"
        return self.opener.open(urllib.request.Request(url), timeout=30).read()

    def download_family_zip(self, family_id: int | str, out_dir: str | Path) -> dict[str, Any]:
        det = self.get_family(family_id)
        stem = "".join(c if c.isalnum() or c in " _-" else "_" for c in (det.get("name") or f"family_{family_id}")).strip() or f"family_{family_id}"
        url = f"{self.base_url}/relay/families/{family_id}/zip"
        raw = self.opener.open(urllib.request.Request(url), timeout=90).read()
        out_path = Path(out_dir).expanduser().resolve() / f"{stem}.zip"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        return {
            "family_id": det.get("id"),
            "name": det.get("name"),
            "saved_path": str(out_path),
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    def inspect_ass_fonts(self, ass_path: str | Path) -> dict[str, Any]:
        p = Path(ass_path)
        raw = p.read_bytes()
        qs = urllib.parse.urlencode({"filename": p.name})
        return self._request_json(
            f"/api/ass/fonts?{qs}",
            method="POST",
            body=raw,
            headers={"Content-Type": "application/octet-stream"},
            timeout=45,
        )

    def get_font_info(self, storage_key: str, face_index: int = 0) -> dict[str, Any]:
        qs = urllib.parse.urlencode({"face_index": str(face_index), "v": "2"})
        return self._request_json(f"/relay/fonts/{urllib.parse.quote(storage_key, safe='')}/info?{qs}", timeout=20)

    def check_vie_coverage(self, det: dict[str, Any]) -> dict[str, Any]:
        sp = det.get("specimen") or {}
        sk = sp.get("storage_key")
        fidx = int(sp.get("face_index") or 0)
        if not sk:
            return {"full_vi_likely": False, "lat_ext_additional": 0, "lat_ext_a": 0, "lat_1": 0}
        try:
            info = self.get_font_info(sk, fidx)
            blocks = {b["name"]: int(b.get("count") or 0) for b in (info.get("coverage") or {}).get("blocks", [])}
            lea = blocks.get("Latin Extended Additional", 0)
            la = blocks.get("Latin Extended-A", 0)
            l1 = blocks.get("Latin-1 Supplement", 0)
            return {
                "full_vi_likely": (lea >= 90 and la >= 100 and l1 >= 60),
                "lat_ext_additional": lea,
                "lat_ext_a": la,
                "lat_1": l1,
            }
        except Exception:
            return {"full_vi_likely": None, "lat_ext_additional": None}

    def download_family_hero(self, family_id: int | str, out_dir: str | Path, fmt: str = "original") -> dict[str, Any]:
        det = self.get_family(family_id)
        sp = det.get("specimen") or {}
        sk = sp.get("storage_key")
        fidx = int(sp.get("face_index") or 0)
        if not sk:
            raise RuntimeError(f"Family {family_id} has no downloadable hero specimen")
        info = self.get_font_info(sk, fidx)
        fmeta = info.get("file") or {}
        outlines = (fmeta.get("outlines") or "").upper()
        container = (fmeta.get("container") or "").lower()
        ext = "otf" if outlines.startswith("CFF") else ("ttc" if container == "ttc" else "ttf")
        stem = "".join(c if c.isalnum() or c in " _-" else "_" for c in (det.get("name") or f"family_{family_id}")).strip() or f"family_{family_id}"
        fname = f"{stem}.{ext}"
        qs = urllib.parse.urlencode({"format": fmt, "face_index": str(fidx), "filename": fname})
        url = f"{self.base_url}/relay/fonts/{urllib.parse.quote(sk, safe='')}/download?{qs}"
        resp = self.opener.open(urllib.request.Request(url), timeout=45)
        raw = resp.read()
        out_path = Path(out_dir).expanduser().resolve() / fname
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        return {
            "family_id": det.get("id"),
            "name": det.get("name"),
            "saved_path": str(out_path),
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }


def _compact_family_summary(det: dict[str, Any], *, base_url: str | None = None) -> dict[str, Any]:
    tags = det.get("tags") or {}
    root_url = (base_url or os.environ.get(BASE_URL_ENV_VAR) or DEFAULT_BASE_URL).rstrip("/")
    return {
        "id": det.get("id"),
        "name": det.get("name"),
        "url": f"{root_url}/families/{det.get('id')}",
        "foundry": (det.get("foundry") or {}).get("name"),
        "primary_script": det.get("primary_script"),
        "weight_range": [det.get("weight_min"), det.get("weight_max")],
        "has_italic": det.get("has_italic"),
        "classification": tags.get("classification"),
        "subclass": tags.get("subclass"),
        "use": tags.get("use"),
        "tags": tags.get("tags", []),
        "moods": tags.get("moods", []),
        "defining": tags.get("defining", []),
        "description": tags.get("description"),
    }


def _load_agent_io():
    return _common.load_agent_io()


def main(argv=None) -> int:
    aio = _load_agent_io()
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Authenticate with fonts.typesetting.cc")
    p_login.add_argument(
        "--password", "-p", default=None,
        help=f"Site password (or set {PASSWORD_ENV_VAR} env var / {CONFIG_FILE})",
    )

    p_sr = sub.add_parser("search", help="Search families by name, visual description, tags, and Vietnamese support")
    p_sr.add_argument("--q", help="Family name keyword")
    p_sr.add_argument("--describe", help="Natural-language visual description query")
    p_sr.add_argument("--lang", default="vie", help="Language code filter (default: vie, pass 'any' to disable)")
    p_sr.add_argument("--class", dest="font_class", help="serif|sans|script|blackletter|decorative|symbol")
    p_sr.add_argument("--tag", action="append", default=[], help="Visual tag filter (repeatable)")
    p_sr.add_argument("--use", choices=["text", "display"])
    p_sr.add_argument("--limit", type=int, default=10)
    p_sr.add_argument("--with-details", action="store_true", default=True, help="Fetch full visual descriptions for results")
    p_sr.add_argument("--no-details", action="store_false", dest="with_details")
    p_sr.add_argument("--verify-vi", action="store_true", help="Verify Latin Extended Additional block via /relay/fonts/info")

    p_fam = sub.add_parser("family", help="Get full visual description & tags for a family ID")
    p_fam.add_argument("family_id", type=int)
    p_fam.add_argument("--matches", action="store_true", help="Also fetch visually similar families")

    p_dl = sub.add_parser("download", help="Download a family's hero SFNT or full zip to a local folder")
    p_dl.add_argument("family_id", type=int)
    p_dl.add_argument("--out", default=".", help="Output directory")
    p_dl.add_argument("--mode", default="hero", choices=["hero", "zip"])
    p_dl.add_argument("--format", default="original", choices=["original", "sfnt"])

    p_info = sub.add_parser("info", help="Inspect SFNT tables, GPOS/GSUB features, and Unicode coverage of a family")
    p_info.add_argument("family_id", type=int)

    p_prev = sub.add_parser("preview", help="Render specimen preview sheet for one or more remote family IDs")
    p_prev.add_argument("family_ids", type=int, nargs="+")
    p_prev.add_argument("--out", required=True, help="Output PNG path")
    p_prev.add_argument("--text", help="Optional Vietnamese text to render via lightweight /subset font")

    p_det = sub.add_parser("detect", help="Detect text lines in a full anime frame (and optionally identify fonts)")
    p_det.add_argument("image")
    p_det.add_argument("--identify", action="store_true", help="Crop detected lines and identify fonts")
    p_det.add_argument("--k", type=int, default=4)
    p_det.add_argument("--script", default="latin", choices=["latin", "ja", "ko", "zh"])
    p_det.add_argument("--min-score", type=float, default=0.55)
    p_det.add_argument("--max-lines", type=int, default=5)

    p_id = sub.add_parser("identify", help="Identify font from a cropped sign/hardsub image")
    p_id.add_argument("image")
    p_id.add_argument("--k", type=int, default=6)
    p_id.add_argument("--script", default="latin", choices=["latin", "ja", "ko", "zh"])

    p_lk = sub.add_parser("lookup", help="Lookup local font files or SHA-256 hashes")
    p_lk.add_argument("targets", nargs="+", help="Font file path(s) or 64-char sha256 hex strings")

    p_ass = sub.add_parser("ass-fonts", help="Audit an .ass script's fonts against fonts.typesetting.cc")
    p_ass.add_argument("ass_file")

    sub.add_parser("tags", help="List controlled visual tag vocabulary")

    aio.add_agent_flags(p)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "typesetting_fonts.py",
        p,
        examples={
            None: "python3 scripts/typesetting_fonts.py search --describe 'rounded comic' --lang vie --compact",
            "search": "python3 scripts/typesetting_fonts.py search --describe 'rounded comic' --lang vie --compact",
            "detect": "python3 scripts/typesetting_fonts.py detect frame.png --identify --max-lines 4 --compact",
            "identify": "python3 scripts/typesetting_fonts.py identify sign_crop.png --k 6 --compact",
            "preview": "python3 scripts/typesetting_fonts.py preview 123 456 --text 'Đêm Hè' --out preview.png --compact",
            "ass-fonts": "python3 scripts/typesetting_fonts.py ass-fonts ep.ass --compact",
            "download": "python3 scripts/typesetting_fonts.py download 123 --mode hero --out Fonts --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = p.parse_args(argv)
    return _dispatch_cmd(args, aio=aio)


def _dispatch_cmd(args, *, aio=None) -> int:
    aio = aio or _load_agent_io()
    compact = aio.is_compact(getattr(args, "compact", False))
    client = TypesettingFontsClient(auto_login=(args.cmd != "login"))

    if args.cmd == "login":
        ok, msg = client.login(args.password)
        if compact:
            aio.emit_json({"ok": bool(ok), "message": msg}, compact=True)
        else:
            print(msg)
        return 0 if ok else 1

    if args.cmd == "tags":
        aio.emit_json(client.get_tags(), compact=compact)
        return 0

    if args.cmd == "search":
        lang = None if args.lang == "any" else args.lang
        res = client.search_families(
            q=args.q, describe=args.describe, lang=lang, font_class=args.font_class,
            tags=args.tag, use=args.use, limit=args.limit,
        )
        items = res.get("items", [])
        if args.with_details and items:
            fids = [it["id"] for it in items if it.get("id")]
            details = client.get_families_batch(fids, workers=8)
            by_id, by_name = _lookup_local_db(fids, [it.get("name") or "" for it in items])
            enriched = []
            for it in items:
                det = details.get(it.get("id"))
                if det:
                    entry = _compact_family_summary(det)
                    if args.verify_vi:
                        entry["vi_block_check"] = client.check_vie_coverage(det)
                    _annotate_local_status(entry, by_id, by_name)
                    enriched.append(entry)
                else:
                    enriched.append(it)
            aio.emit_json({"items": enriched}, compact=compact)
        else:
            aio.emit_json(res, compact=compact)
        return 0

    if args.cmd == "download":
        if args.mode == "zip":
            aio.emit_json(client.download_family_zip(args.family_id, args.out), compact=compact)
        else:
            aio.emit_json(client.download_family_hero(args.family_id, args.out, fmt=args.format), compact=compact)
        return 0

    if args.cmd == "info":
        det = client.get_family(args.family_id)
        sp = det.get("specimen") or {}
        if not sp.get("storage_key"):
            aio.emit_json({"error": "No specimen storage_key", "family": _compact_family_summary(det, base_url=client.base_url)}, compact=compact)
            return 1
        info = client.get_font_info(sp["storage_key"], int(sp.get("face_index") or 0))
        blocks = {b["name"]: int(b.get("count") or 0) for b in (info.get("coverage") or {}).get("blocks", [])}
        aio.emit_json({
            "family": _compact_family_summary(det, base_url=client.base_url),
            "file": info.get("file"),
            "vi_block_check": {
                "full_vi_likely": blocks.get("Latin Extended Additional", 0) >= 90 and blocks.get("Latin Extended-A", 0) >= 100,
                "lat_ext_additional": blocks.get("Latin Extended Additional", 0),
                "lat_ext_a": blocks.get("Latin Extended-A", 0),
                "lat_1": blocks.get("Latin-1 Supplement", 0),
            },
            "layout": info.get("layout"),
            "variable": info.get("variable"),
        }, compact=compact)
        return 0

    if args.cmd == "preview":
        import io
        from PIL import Image, ImageDraw, ImageFont
        panels = []
        meta = []
        for fid in args.family_ids:
            det = client.get_family(fid)
            sp = det.get("specimen") or {}
            sk = sp.get("storage_key")
            fidx = int(sp.get("face_index") or 0)
            if not sk:
                continue
            card = Image.new("RGB", (980, 125), (255, 255, 255))
            d = ImageDraw.Draw(card)
            t = det.get("tags") or {}
            d.text((12, 8), f"fid={fid} | {det.get('name')} | tags={t.get('tags', [])[:6]} | moods={t.get('moods', [])}", fill=(25, 35, 60))
            rendered = False
            if args.text:
                try:
                    sub_raw = client.get_subset_bytes(sk, args.text, fidx)
                    ft = ImageFont.truetype(io.BytesIO(sub_raw), 46)
                    d.text((16, 44), args.text, fill=(15, 15, 15), font=ft)
                    rendered = True
                except Exception:
                    rendered = False
            if not rendered:
                try:
                    prev_raw = client.get_preview_bytes(sk, fidx)
                    im = Image.open(io.BytesIO(prev_raw)).convert("RGB")
                    im.thumbnail((940, 86))
                    card.paste(im, (16, 32))
                except Exception as exc:
                    d.text((16, 48), f"[Preview unavailable: {exc}]", fill=(180, 30, 30))
            panels.append(card)
            meta.append({"id": fid, "name": det.get("name"), "rendered_custom_text": rendered})
        out_p = Path(args.out).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        total_h = sum(p.height + 4 for p in panels)
        sheet = Image.new("RGB", (980, max(100, total_h)), (215, 220, 226))
        y = 0
        for p_im in panels:
            sheet.paste(p_im, (0, y))
            y += p_im.height + 4
        sheet.save(out_p)
        aio.emit_json({"preview_sheet": str(out_p), "families": meta}, compact=compact)
        return 0

    if args.cmd == "detect":
        import io
        from PIL import Image
        det_res = client.detect_image_lines(args.image)
        lines = [ln for ln in (det_res.get("lines") or []) if float(ln.get("score") or 0) >= args.min_score]
        if args.identify and lines:
            im = Image.open(args.image).convert("RGB")
            for ln in lines[:args.max_lines]:
                x0, y0, x1, y1 = [int(round(v)) for v in ln["box"]]
                pad_x = max(4, int((x1 - x0) * 0.04))
                pad_y = max(4, int((y1 - y0) * 0.12))
                crop = im.crop((max(0, x0 - pad_x), max(0, y0 - pad_y), min(im.width, x1 + pad_x), min(im.height, y1 + pad_y)))
                buf = io.BytesIO()
                crop.save(buf, format="PNG")
                try:
                    idr = client.identify_image_bytes(buf.getvalue(), k=args.k, script=args.script)
                    ln["identified_families"] = [
                        {"rank": f.get("rank"), "score": f.get("score"), "name": f.get("name"), "family_id": (f.get("family") or {}).get("id")}
                        for f in (idr.get("families") or [])
                    ]
                except Exception as exc:
                    ln["identify_error"] = str(exc)
        aio.emit_json({"width": det_res.get("width"), "height": det_res.get("height"), "lines": lines}, compact=compact)
        return 0

    if args.cmd == "family":
        det = client.get_family(args.family_id)
        out = _compact_family_summary(det, base_url=client.base_url)
        by_id, by_name = _lookup_local_db([args.family_id], [out.get("name") or ""])
        _annotate_local_status(out, by_id, by_name)
        if args.matches:
            out["matches"] = client.get_family_matches(args.family_id)
        aio.emit_json(out, compact=compact)
        return 0

    if args.cmd == "identify":
        res = client.identify_image(args.image, k=args.k, script=args.script)
        fids = [f["family"]["id"] for f in res.get("families", []) if (f.get("family") or {}).get("id")]
        details = client.get_families_batch(fids, workers=6) if fids else {}
        by_id, by_name = _lookup_local_db(fids, [f.get("name") or "" for f in res.get("families", [])])
        families_out = []
        for f in res.get("families", []):
            fam_id = (f.get("family") or {}).get("id")
            entry = {
                "rank": f.get("rank"),
                "score": f.get("score"),
                "name": f.get("name"),
                "family_id": fam_id,
                "styles": [s.get("label") for s in f.get("styles", [])],
            }
            if fam_id and fam_id in details:
                entry["visual_profile"] = _compact_family_summary(details[fam_id], base_url=client.base_url)
            _annotate_local_status(entry, by_id, by_name)
            families_out.append(entry)
        aio.emit_json({"families": families_out}, compact=compact)
        return 0

    if args.cmd == "lookup":
        hashes = []
        for t in args.targets:
            tp = Path(t).expanduser()
            if tp.is_file():
                hashes.append(hashlib.sha256(tp.read_bytes()).hexdigest())
            else:
                hashes.append(t.strip().lower())
        items = client.lookup_hashes(hashes)
        aio.emit_json({"items": items}, compact=compact)
        return 0

    if args.cmd == "ass-fonts":
        aio.emit_json(client.inspect_ass_fonts(args.ass_file), compact=compact)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
