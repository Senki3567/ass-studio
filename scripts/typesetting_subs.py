#!/usr/bin/env python3
"""
CLI & API client for subs.typesetting.cc (Anime & Fansub Subtitle Archive).
Supports fixed password authentication, search via /api/search, metadata inspection via /api/anime and /api/episodes,
and direct subtitle file downloading via /api/scripts/{fid}.
"""
from __future__ import annotations

import argparse
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


CONFIG_FILE = Path.home() / ".config" / "ass-studio" / "typesetting_subs.json"
DEFAULT_PASSWORD = "SlothStationAlpha"


class TypesettingSubsClient:
    def __init__(
        self,
        base_url: str = "https://subs.typesetting.cc",
        password: str | None = None,
        cookie_str: str | None = None,
        *,
        auto_login: bool = True,
        timeout: float = 15.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self.opener.addheaders = [
            ("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"),
            ("Accept", "application/json, text/html, */*"),
        ]
        
        saved = self._load_saved_config()
        self.password = password or saved.get("password") or DEFAULT_PASSWORD
        cookie_to_load = cookie_str or saved.get("cookie")
        if cookie_to_load:
            self.set_cookie_string(cookie_to_load)
        elif auto_login:
            # Auto-login with default password if no cookie stored
            self.login()

    def _load_saved_config(self) -> dict:
        if CONFIG_FILE.is_file():
            try:
                return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def save_config(self, password: str | None = None, cookie_str: str | None = None) -> None:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = self._load_saved_config()
        if password is not None:
            data["password"] = password
        if cookie_str is not None:
            data["cookie"] = cookie_str
        CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def set_cookie_string(self, cookie_str: str) -> None:
        domain = urllib.parse.urlparse(self.base_url).hostname or "subs.typesetting.cc"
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
                    comment=None, comment_url=None, rest={"HttpOnly": None}
                )
                self.cj.set_cookie(c)

    def get_cookie_header(self) -> str:
        domain = urllib.parse.urlparse(self.base_url).hostname or "subs.typesetting.cc"
        cookies = [f"{c.name}={c.value}" for c in self.cj if c.domain == domain or domain.endswith(c.domain)]
        return "; ".join(cookies)

    def _open_read(self, req: urllib.request.Request, *, retries: int = 2) -> tuple[bytes, dict]:
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    headers = dict(resp.headers.items()) if resp.headers else {}
                    body = resp.read()
                return body, headers
            except urllib.error.HTTPError:
                raise
            except (http.client.IncompleteRead, http.client.RemoteDisconnected, urllib.error.URLError, TimeoutError) as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                raise
        assert last_err is not None
        raise last_err

    def login(self, password: str | None = None) -> tuple[bool, str]:
        pwd = password or self.password or DEFAULT_PASSWORD
        data = urllib.parse.urlencode({"password": pwd, "next": "/"}).encode("utf-8")
        req = urllib.request.Request(f"{self.base_url}/login", data=data, method="POST")
        try:
            body, _ = self._open_read(req, retries=1)
            html = body.decode("utf-8", errors="replace")
            if "Wrong password" in html:
                return False, "Mật khẩu không đúng (Wrong password)."
            cookie_hdr = self.get_cookie_header()
            self.save_config(password=pwd, cookie_str=cookie_hdr)
            return True, f"Đăng nhập thành công! Đã lưu phiên làm việc."
        except urllib.error.HTTPError as e:
            if e.code == 401:
                return False, "401 Unauthorized: Mật khẩu không đúng."
            return False, f"Lỗi HTTP {e.code}: {e.reason}"
        except Exception as e:
            return False, str(e)

    def _api_get(self, endpoint: str) -> dict | list:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        req = urllib.request.Request(url)
        try:
            body, _ = self._open_read(req)
            return json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (302, 401):
                ok, msg = self.login()
                if ok:
                    req = urllib.request.Request(url)
                    body, _ = self._open_read(req)
                    return json.loads(body.decode("utf-8"))
                raise PermissionError(f"Cần đăng nhập: {msg}")
            raise

    def search(self, query: str) -> list[dict]:
        """
        Search for anime titles on subs.typesetting.cc.
        Returns list of anime records: {aid, title, title_en, title_ja, n_episodes, langs, ...}
        """
        data = self._api_get(f"/api/search?q={urllib.parse.quote(query)}")
        if isinstance(data, dict):
            return data.get("anime", [])
        elif isinstance(data, list):
            return data
        return []

    def get_anime_details(self, aid: int | str) -> dict:
        """Get anime details including all episodes and script counts."""
        return self._api_get(f"/api/anime/{aid}")

    def get_episode_scripts(self, eid: int | str) -> list[dict]:
        """Get all subtitle scripts for an episode."""
        data = self._api_get(f"/api/episodes/{eid}")
        if isinstance(data, dict):
            return data.get("scripts", [])
        return []

    def download_script(self, fid: int | str, output_path: str | Path | None = None) -> Path:
        """
        Download a subtitle file (.ass) by fid from /api/scripts/{fid}.
        """
        url = f"{self.base_url}/api/scripts/{fid}/download"
        req = urllib.request.Request(url)
        try:
            body, headers = self._open_read(req)
        except urllib.error.HTTPError as e:
            if e.code in (302, 401):
                self.login()
                req = urllib.request.Request(url)
                body, headers = self._open_read(req)
            else:
                raise

        cd = next((v for k, v in headers.items() if k.lower() == "content-disposition"), "")
        filename = None
        if "filename=" in cd:
            m = re.search(r'filename=["\']?([^"\';]+)["\']?', cd)
            if m:
                filename = m.group(1).strip()
        if not filename:
            filename = f"script_{fid}.ass"

        if output_path is None:
            dest = Path(filename)
        else:
            dest = Path(output_path)
            if dest.is_dir():
                dest = dest / filename

        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(body)
        return dest


def _load_agent_io():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import agent_io as _aio
        return _aio
    except ImportError:
        class _Fallback:
            @staticmethod
            def add_agent_flags(p, *, recursive=True):
                p.add_argument("--schema", action="store_true", default=False)
                p.add_argument("--compact", action="store_true", default=False)
                if recursive:
                    for act in p._actions:
                        if isinstance(act, argparse._SubParsersAction):
                            for sp in act.choices.values():
                                sp.add_argument("--schema", action="store_true", default=False)
                                sp.add_argument("--compact", action="store_true", default=False)

            @staticmethod
            def maybe_emit_schema(argv, script_name, p, *, examples=None):
                toks = list(sys.argv[1:] if argv is None else argv)
                if "--schema" not in toks:
                    return None
                sub_act = next((a for a in p._actions if isinstance(a, argparse._SubParsersAction)), None)
                subcmd = None
                rest = list(toks)
                if sub_act and rest and not rest[0].startswith("-") and rest[0] in sub_act.choices:
                    subcmd = rest.pop(0)
                unknown = [t for t in rest if t not in ("--schema", "--compact")]
                if unknown:
                    print(f"error: unrecognized arguments with --schema: {' '.join(unknown)}", file=sys.stderr)
                    return 2
                cmd_label = f"{script_name} {subcmd}".strip() if subcmd else script_name
                payload = {
                    "schema": "ass-studio.cli-schema.v1",
                    "command": cmd_label,
                    "minimal_example": (examples or {}).get(subcmd, f"python3 scripts/{cmd_label} --compact"),
                }
                if sub_act and not subcmd:
                    payload["subcommands"] = list(sub_act.choices.keys())
                sep = (",", ":") if "--compact" in rest else None
                print(json.dumps(payload, ensure_ascii=False, indent=None if sep else 2, separators=sep))
                return 0

            @staticmethod
            def is_compact(flag=False):
                return bool(flag)

            @staticmethod
            def emit_json(data, *, compact=False, **_kw):
                sep = (",", ":") if compact else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep))

        return _Fallback()


def main(argv=None):
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(description="CLI tool to search and download subtitles from subs.typesetting.cc")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Login
    p_login = subparsers.add_parser("login", help="Authenticate with subs.typesetting.cc")
    p_login.add_argument("--password", "-p", default=DEFAULT_PASSWORD, help="Site password (default: SlothStationAlpha)")

    # Search
    p_search = subparsers.add_parser("search", help="Search anime by title")
    p_search.add_argument("query", help="Anime title or keyword")
    p_search.add_argument("--json", action="store_true", help="Output raw JSON")

    # Anime
    p_anime = subparsers.add_parser("anime", help="Get anime details and episode list")
    p_anime.add_argument("aid", help="Anime ID (aid)")

    # Episode
    p_ep = subparsers.add_parser("episode", help="List all subtitle scripts for an episode")
    p_ep.add_argument("eid", help="Episode ID (eid)")

    # Download
    p_dl = subparsers.add_parser("download", help="Download a subtitle script by fid")
    p_dl.add_argument("fid", help="Script File ID (fid)")
    p_dl.add_argument("--output", "-o", default=".", help="Output directory or file path")

    aio.add_agent_flags(parser)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "typesetting_subs.py",
        parser,
        examples={
            None: "python3 scripts/typesetting_subs.py search Kaguya --compact",
            "login": "python3 scripts/typesetting_subs.py login --password <PASS> --compact",
            "search": "python3 scripts/typesetting_subs.py search Kaguya --compact",
            "anime": "python3 scripts/typesetting_subs.py anime 123 --compact",
            "episode": "python3 scripts/typesetting_subs.py episode 456 --compact",
            "download": "python3 scripts/typesetting_subs.py download 789 --output ./subs --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)
    compact = aio.is_compact(args.compact)
    client = TypesettingSubsClient()

    if args.command == "login":
        ok, msg = client.login(args.password)
        if compact:
            aio.emit_json({"ok": bool(ok), "message": msg}, compact=True)
        else:
            print(msg)
        return 0 if ok else 1

    elif args.command == "search":
        try:
            results = client.search(args.query)
            if compact:
                aio.emit_json({"query": args.query, "items": results}, compact=True)
            elif args.json:
                print(json.dumps(results, ensure_ascii=False, indent=2))
            else:
                if not results:
                    print(f"Không tìm thấy anime nào khớp với: '{args.query}'")
                else:
                    print(f"Tìm thấy {len(results)} anime cho '{args.query}':")
                    for a in results:
                        print(f"  [aid: {a.get('aid')}] {a.get('title')} ({a.get('title_ja') or ''}) | {a.get('n_episodes')} eps | Langs: {', '.join(a.get('langs', []))}")
            return 0
        except Exception as e:
            print(f"Lỗi: {e}", file=sys.stderr)
            return 1

    elif args.command == "anime":
        try:
            data = client.get_anime_details(args.aid)
            if compact:
                aio.emit_json(data, compact=True)
            else:
                print(f"Anime: {data.get('title')} [aid: {data.get('aid')}]")
                print(f"Episodes ({len(data.get('episodes', []))}):")
                for ep in data.get("episodes", []):
                    print(f"  [eid: {ep.get('eid')}] Ep {ep.get('number')}: {ep.get('title') or ''} | {ep.get('n_bodies')} scripts | Langs: {', '.join(ep.get('langs', []))}")
            return 0
        except Exception as e:
            print(f"Lỗi: {e}", file=sys.stderr)
            return 1

    elif args.command == "episode":
        try:
            scripts = client.get_episode_scripts(args.eid)
            if compact:
                aio.emit_json({"eid": args.eid, "scripts": scripts}, compact=True)
            else:
                print(f"Tìm thấy {len(scripts)} scripts cho episode {args.eid}:")
                for s in scripts:
                    print(f"  [fid: {s.get('fid')}] {s.get('filename')} | Group: {s.get('group')} | Lang: {s.get('lang')} | TS lines: {s.get('n_ts')} | TS peak: {s.get('ts_peak')}")
            return 0
        except Exception as e:
            print(f"Lỗi: {e}", file=sys.stderr)
            return 1

    elif args.command == "download":
        try:
            dest = client.download_script(args.fid, args.output)
            if compact:
                aio.emit_json({"fid": args.fid, "output": str(dest.resolve())}, compact=True)
            else:
                print(f"Đã tải thành công file về: {dest.resolve()}")
            return 0
        except Exception as e:
            print(f"Lỗi khi tải: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
