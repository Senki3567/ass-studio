#!/usr/bin/env python3
"""
Thin MCP Server wrapper for subs.typesetting.cc.
Note: Prefer the unified MCP server (`scripts/ass_studio_mcp.py`, `ass_edit` actions
`subs_search`/`subs_anime`/`subs_episode`/`subs_download`). This standalone shim is kept
for backwards compatibility, uses lazy authentication via ASS_STUDIO_SUBS_PASSWORD or
saved config (no hardcoded credentials), and emits compact JSON.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from typesetting_subs import TypesettingSubsClient  # noqa: E402

_CLIENT: TypesettingSubsClient | None = None


def _get_client() -> TypesettingSubsClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = TypesettingSubsClient(auto_login=False)
    return _CLIENT


def _compact_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def search_anime(query: str) -> str:
    """Search anime titles on subs.typesetting.cc and return compact JSON records."""
    try:
        results = _get_client().search(query)
        return _compact_json({"ok": True, "query": query, "count": len(results), "items": results})
    except Exception as exc:
        return _compact_json({"ok": False, "error": {"code": "search_failed", "message": str(exc)}})


def get_anime_episodes(aid: int) -> str:
    """Get detailed episode list for an anime ID (aid) on subs.typesetting.cc."""
    try:
        data = _get_client().get_anime_details(aid)
        return _compact_json(data)
    except Exception as exc:
        return _compact_json({"ok": False, "error": {"code": "anime_lookup_failed", "message": str(exc)}})


def get_episode_subtitles(eid: int) -> str:
    """List subtitle files (.ass) available for a specific episode ID (eid)."""
    try:
        scripts = _get_client().get_episode_scripts(eid)
        return _compact_json({"ok": True, "eid": eid, "count": len(scripts), "scripts": scripts})
    except Exception as exc:
        return _compact_json({"ok": False, "error": {"code": "episode_lookup_failed", "message": str(exc)}})


def download_subtitle_file(fid: int, output_dir: str = ".") -> str:
    """Download an ASS subtitle file from subs.typesetting.cc by its File ID (fid)."""
    try:
        saved_path = _get_client().download_script(fid, output_dir)
        return _compact_json({"ok": True, "fid": fid, "output": str(saved_path.resolve())})
    except Exception as exc:
        return _compact_json({"ok": False, "error": {"code": "download_failed", "message": str(exc)}})


def create_mcp_server():
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("typesetting-subs")
    server.tool()(search_anime)
    server.tool()(get_anime_episodes)
    server.tool()(get_episode_subtitles)
    server.tool()(download_subtitle_file)
    return server


if __name__ == "__main__":
    create_mcp_server().run()
