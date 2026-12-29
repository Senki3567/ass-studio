#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sub_align.py - Universal Softsub Semantic Alignment & Mux Engine CLI
Part of skill `softsub-align`.
Commands:
  preflight      : Scan directories, pair EN/VI files, analyze styles.
  sanitize-sync  : Clean inputs, separate dialogue vs non-dialogue, auto-detect global offset.
  cluster        : Temporal review groups (IoU & Delta T), without semantic labels.
  review         : Print a compact EN batch and nearby VI wording.
  compile-map    : Expand reviewed JSONL decisions into the validated map.
  export         : Reconstruct full ASS with UTF-8 BOM, {en_ref} comments, Effect flags.
"""

import os
import sys
import json
import argparse
import re
import tempfile
import math
from typing import List, Dict, Any, Tuple, Optional

# Add script directory to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ass_parser import (
    parse_ass,
    sanitize_source_vi,
    detect_global_time_offset,
    apply_time_offset,
    export_aligned_ass,
    SubtitleCue,
    ASSFile
)
from mapping import validate_map, audit_outputs

def calculate_overlap_and_iou(start1: float, end1: float, start2: float, end2: float) -> Tuple[float, float]:
    """Calculate overlap duration and Intersection over Union (IoU) between two time intervals."""
    inter_start = max(start1, start2)
    inter_end = min(end1, end2)
    inter_dur = max(0.0, inter_end - inter_start)
    union_dur = max(end1, end2) - min(start1, start2)
    iou = inter_dur / union_dur if union_dur > 0 else 0.0
    return inter_dur, iou


def temporal_vi_candidates(en_cue: Dict[str, Any], vi_cues: List[Dict[str, Any]],
                           window: float = 5.0) -> List[int]:
    """Find timing hints for one EN cue; semantic matching remains the agent's work."""
    candidates = []
    for vi_id, vi_cue in enumerate(vi_cues):
        overlap, iou = calculate_overlap_and_iou(
            en_cue["start"], en_cue["end"], vi_cue["start"], vi_cue["end"])
        if overlap > 0.3 or iou > 0.15 or abs(en_cue["start"] - vi_cue["start"]) <= window:
            candidates.append(vi_id)
    return candidates

def cmd_preflight(args: argparse.Namespace) -> None:
    """Preflight: Scan directories, match episode pairs, inspect styles."""
    en_dir = args.en_dir
    vi_dir = args.vi_dir or en_dir
    
    def find_files(dir_path: str, exts: Tuple[str, ...]) -> List[str]:
        res = []
        if os.path.isdir(dir_path):
            for fname in sorted(os.listdir(dir_path)):
                if fname.lower().endswith(exts):
                    res.append(os.path.join(dir_path, fname))
        return res

    en_files = find_files(en_dir, (".ass",))
    vi_files = find_files(vi_dir, (".srt", ".ass"))

    print(f"=== Preflight Inspection ===")
    print(f"EN Master Directory : {en_dir} (found {len(en_files)} .ass files)")
    print(f"VI Source Directory : {vi_dir} (found {len(vi_files)} files)")

    def extract_ep_num(filename: str) -> Optional[str]:
        # 1. Match S01E02 or E02 or EP02
        m = re.search(r"(?:[Ee][Pp]?|\b[Ee])(\d{1,3})", filename)
        if m:
            return f"{int(m.group(1)):02d}"
        # 2. Match [02] or - 02
        m = re.search(r"(?:\[|\s-\s)(\d{2,3})(?:\]|\s)", filename)
        if m:
            return f"{int(m.group(1)):02d}"
        # 3. Standalone 2-digit not preceded by S
        m = re.search(r"(?<![Ss\d])(\d{2})(?!\d)", filename)
        if m:
            return f"{int(m.group(1)):02d}"
        return None

    def series_signature(filename: str) -> str:
        stem = os.path.splitext(os.path.basename(filename))[0].lower()
        stem = re.sub(r"s\d{1,2}e\d{1,3}|e?p\s*\d{1,3}|\be\d{1,3}\b", " ", stem)
        stem = re.sub(r"\b(1080p|720p|480p|2160p|bd|web|webrip|bluray|h264|x264|x265|en|eng|english|vi|vietnamese|sub|subs|subbed|subtitle|subtitles)\b", " ", stem)
        return " ".join(re.findall(r"[a-z0-9]+", stem))

    pairs = []
    ambiguous = []
    for ef in en_files:
        ep_num = extract_ep_num(os.path.basename(ef))
        if ep_num:
            en_signature = series_signature(ef)
            matches = []
            for vf in vi_files:
                if os.path.abspath(vf) == os.path.abspath(ef):
                    continue
                v_ep = extract_ep_num(os.path.basename(vf))
                if v_ep == ep_num and en_signature and en_signature == series_signature(vf):
                    matches.append(vf)
            if len(matches) == 1:
                pairs.append((ep_num, ef, matches[0]))
            elif len(matches) > 1:
                ambiguous.append((ep_num, ef, matches))
            elif not matches:
                same_episode = [vf for vf in vi_files if os.path.abspath(vf) != os.path.abspath(ef)
                                and extract_ep_num(os.path.basename(vf)) == ep_num]
                if same_episode:
                    ambiguous.append((ep_num, ef, same_episode))

    vi_pair_counts: Dict[str, int] = {}
    for _, _, vf in pairs:
        vi_pair_counts[vf] = vi_pair_counts.get(vf, 0) + 1
    duplicated_vi = {vf for vf, count in vi_pair_counts.items() if count > 1}
    if duplicated_vi:
        retained = []
        for pair in pairs:
            if pair[2] in duplicated_vi:
                ambiguous.append((pair[0], pair[1], [pair[2]]))
            else:
                retained.append(pair)
        pairs = retained

    print(f"\nMatched {len(pairs)} Episode Pairs:")
    for ep, ef, vf in pairs:
        print(f"  [EP {ep}]")
        print(f"    EN: {os.path.basename(ef)}")
        print(f"    VI: {os.path.basename(vf)}")
    if ambiguous:
        print("\nAmbiguous episode pairs (no automatic choice made):")
        for ep, ef, matches in ambiguous:
            print(f"  [EP {ep}] EN: {os.path.basename(ef)}")
            for vf in matches:
                print(f"    VI candidate: {os.path.basename(vf)}")
    paired_en = {ef for _, ef, _ in pairs} | {ef for _, ef, _ in ambiguous}
    for ef in en_files:
        if ef not in paired_en:
            print(f"  Missing VI pair: {os.path.basename(ef)}")

    if args.inspect_styles and pairs:
        sample_en = pairs[0][1]
        print(f"\nAnalyzing Styles in Sample EN: {os.path.basename(sample_en)}")
        ass = parse_ass(sample_en)
        style_counts: Dict[str, int] = {}
        for c in ass.dialogue_cues:
            style_counts[c.style] = style_counts.get(c.style, 0) + 1
        print(f"  Dialogue Styles detected ({len(ass.dialogue_cues)} dialogue cues):")
        for s, cnt in style_counts.items():
            print(f"    - {s}: {cnt} lines")
        print(f"  Non-dialogue Events: {len(ass.non_dialogue_events)} lines")

def cmd_sanitize_sync(args: argparse.Namespace) -> None:
    """Sanitize both inputs, separate dialogue vs non-dialogue, detect global offset, save data.json."""
    en_file = args.en_file
    vi_file = args.vi_file
    out_data = args.out_data
    styles = [s.strip() for s in args.styles.split(",")] if args.styles else None

    print(f"Parsing and categorizing Master EN: {os.path.basename(en_file)}")
    master_ass = parse_ass(en_file, dialogue_styles=styles)
    en_cues = master_ass.dialogue_cues
    print(f"  Dialogue cues: {len(en_cues)}, Non-dialogue events: {len(master_ass.non_dialogue_events)}")

    print(f"Sanitizing Source VI: {os.path.basename(vi_file)}")
    vi_cues = sanitize_source_vi(vi_file)
    print(f"  Clean VI dialogue cues: {len(vi_cues)}")

    # Detect or explicitly select global timing behavior.
    if args.offset == "none":
        sync = {"offset": 0.0, "accepted": True, "pairs": 0, "mad": None,
                "confidence": "manual", "reason": "offset disabled by user", "mode": "none"}
    elif args.offset == "auto":
        sync = detect_global_time_offset(en_cues, vi_cues)
        sync["mode"] = "auto"
    else:
        try:
            manual_offset = float(args.offset)
        except ValueError as exc:
            raise SystemExit("--offset must be auto, none, or a number of seconds") from exc
        if not math.isfinite(manual_offset):
            raise SystemExit("--offset must be a finite number of seconds")
        sync = {"offset": round(manual_offset, 2), "accepted": True, "pairs": 0, "mad": None,
                "confidence": "manual", "reason": "offset supplied by user", "mode": "manual"}
    print(f"  Global Time Offset: {sync['offset']:+.2f}s ({sync['confidence']}; {sync['reason']})")
    if sync.get("mode") == "auto":
        print(f"  Timing Evidence: {sync.get('pairs', 0)} monotonic pairs; median absolute deviation {sync.get('mad')}s")
    if sync["accepted"] and abs(sync["offset"]) > 0.001:
        apply_time_offset(vi_cues, sync["offset"])
        print(f"  Applied {sync['offset']:+.2f}s offset to all VI cues.")
    elif not sync["accepted"]:
        print("  Automatic offset was not applied. Rerun with --offset <seconds> or --offset none after review.")

    data = {
        "en_file": os.path.abspath(en_file),
        "vi_file": os.path.abspath(vi_file),
        "global_offset": sync["offset"] if sync["accepted"] else 0.0,
        "sync": sync,
        "styles": styles,
        "eng_lines": [c.to_dict() for c in en_cues],
        "vie_lines": [c.to_dict() for c in vi_cues]
    }

    os.makedirs(os.path.dirname(os.path.abspath(out_data)), exist_ok=True)
    with open(out_data, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
    print(f"Saved clean synchronized data to: {out_data}")

def cmd_cluster(args: argparse.Namespace) -> None:
    """Group nearby EN and VI cues for semantic review; do not assign VI text."""
    in_data = args.in_data
    out_candidates = args.out_candidates

    with open(in_data, "r", encoding="utf-8") as f:
        data = json.load(f)

    eng_lines = data["eng_lines"]
    vie_lines = data["vie_lines"]

    print(f"Clustering {len(eng_lines)} EN cues against {len(vie_lines)} VI cues...")

    en_candidates: Dict[int, List[int]] = {}
    vi_usage: Dict[int, List[int]] = {}

    for e_idx, e in enumerate(eng_lines):
        cand_list = temporal_vi_candidates(e, vie_lines)
        for v_idx in cand_list:
            if v_idx not in vi_usage:
                vi_usage[v_idx] = []
            vi_usage[v_idx].append(e_idx)
        en_candidates[e_idx] = cand_list

    groups = []
    seen_en, seen_vi = set(), set()
    for start_en, start_candidates in en_candidates.items():
        if not start_candidates or start_en in seen_en:
            continue
        component_en, component_vi = set(), set()
        pending_en, pending_vi = [start_en], []
        while pending_en or pending_vi:
            while pending_en:
                e_idx = pending_en.pop()
                if e_idx in component_en:
                    continue
                component_en.add(e_idx)
                pending_vi.extend(en_candidates.get(e_idx, []))
            while pending_vi:
                v_idx = pending_vi.pop()
                if v_idx in component_vi:
                    continue
                component_vi.add(v_idx)
                pending_en.extend(vi_usage.get(v_idx, []))
        seen_en.update(component_en)
        seen_vi.update(component_vi)
        groups.append({"en_indices": sorted(component_en), "vi_indices": sorted(component_vi),
                       "kind": "temporal_review_group"})

    suspect_items: List[Dict[str, Any]] = []
    for en_id, cand_list in en_candidates.items():
        if len(cand_list) == 0:
            suspect_items.append({
                "id": f"en:{en_id}",
                "severity": "error",
                "score": 100.0,
                "reason": "no_temporal_vi_candidate",
                "en_id": en_id,
                "candidate_count": 0,
            })
        elif len(cand_list) > 2:
            suspect_items.append({
                "id": f"en:{en_id}",
                "severity": "warn",
                "score": float(len(cand_list) * 10),
                "reason": "ambiguous_many_vi_candidates",
                "en_id": en_id,
                "candidate_count": len(cand_list),
            })
    suspect_items.sort(key=lambda x: (0 if x["severity"] == "error" else 1, -float(x["score"]), x["en_id"]))

    result = {
        "summary": {
            "total_en": len(eng_lines),
            "total_vi": len(vie_lines),
            "review_group_count": len(groups),
            "without_temporal_candidate_count": sum(not c for c in en_candidates.values()),
            "suspect_count": len(suspect_items),
        },
        "suspect_count": len(suspect_items),
        "suspect_items": suspect_items,
        "en_review_queue": [
            {"en_id": en_id, "en_text": cue["text"],
             "candidate_vi_ids": en_candidates[en_id]}
            for en_id, cue in enumerate(eng_lines)
        ],
        "raw_mapping_candidates": en_candidates,
        "groups": groups,
        "unused_vi_candidates": [i for i in range(len(vie_lines)) if i not in seen_vi],
        "classification_note": "Review en_review_queue in EN order. Candidate VI IDs and temporal groups are search hints, not matches or missing verdicts. Inspect the full VI source when needed."
    }

    _atomic_json(out_candidates, result)

    print(f"Clustering Complete:")
    print(f"  Temporal review groups      : {len(groups)}")
    print(f"  EN without temporal hints   : {sum(not c for c in en_candidates.values())} (not a missing verdict)")
    print(f"Saved candidate clusters to: {out_candidates}")


def cmd_review(args: argparse.Namespace) -> None:
    """Print only the EN batch and nearby VI text needed for semantic review."""
    with open(args.in_data, "r", encoding="utf-8") as f:
        data = json.load(f)
    en_cues, vi_cues = data["eng_lines"], data["vie_lines"]
    if (args.start_en < 0 or args.start_en >= len(en_cues) or
            args.count < 1 or args.count > 100 or
            not math.isfinite(args.window) or args.window < 0 or
            args.vi_neighbors < 0 or args.vi_neighbors > 10):
        raise ValueError("Review requires a valid EN start, count 1-100, nonnegative window, and VI neighbors 0-10.")

    stop_en = min(len(en_cues), args.start_en + args.count)
    only_suspects = bool(getattr(args, "only_suspects", False))
    visible_vi = set()
    en_rows = []
    suspect_items: List[Dict[str, Any]] = []
    for en_id in range(args.start_en, stop_en):
        cue = en_cues[en_id]
        candidates = temporal_vi_candidates(cue, vi_cues, args.window)
        is_suspect = (len(candidates) == 0 or len(candidates) > 1)
        if is_suspect:
            suspect_items.append({
                "id": f"en:{en_id}",
                "severity": "error" if len(candidates) == 0 else "warn",
                "score": 100.0 if len(candidates) == 0 else float(len(candidates) * 10),
                "reason": "no_temporal_vi_candidate" if len(candidates) == 0 else "multiple_temporal_vi_candidates",
                "en_id": en_id,
                "vi_ids": candidates,
            })
        if only_suspects and not is_suspect:
            continue
        visible_vi.update(candidates)
        row = {"id": en_id, "time": [cue["start"], cue["end"]],
               "text": cue["text"], "vi_ids": candidates}
        if args.show_raw:
            row["raw_text"] = cue.get("raw_text", "")
        en_rows.append(row)

    for vi_id in list(visible_vi):
        visible_vi.update(range(max(0, vi_id - args.vi_neighbors),
                                min(len(vi_cues), vi_id + args.vi_neighbors + 1)))
    vi_rows = []
    for vi_id in sorted(visible_vi):
        cue = vi_cues[vi_id]
        row = {"id": vi_id, "time": [cue["start"], cue["end"]],
               "text": cue["source_text"]}
        if args.show_raw:
            row["raw_text"] = cue.get("raw_text", "")
        vi_rows.append(row)

    context = []
    for en_id in (args.start_en - 1, stop_en):
        if 0 <= en_id < len(en_cues):
            cue = en_cues[en_id]
            context.append({"id": en_id, "text": cue["text"]})
    payload: Dict[str, Any] = {"en": en_rows, "vi": vi_rows, "context_en": context}
    if only_suspects:
        payload["suspect_count"] = len(suspect_items)
        payload["suspect_items"] = suspect_items
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def _atomic_json(path: str, value: Dict[str, Any]) -> None:
    scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import _common
    _common.atomic_json_dump(path, value, indent=2)


def _load_and_validate_map(map_data: Any, data: Dict[str, Any], en_file: str, vi_file: str) -> Dict[int, Dict[str, Any]]:
    return validate_map(map_data, data, en_file, vi_file)


def cmd_convert_map(args: argparse.Namespace) -> None:
    with open(args.in_data, "r", encoding="utf-8") as f:
        data = json.load(f)
    with open(args.in_map, "r", encoding="utf-8") as f:
        old = json.load(f)
    items = old.get("mappings", old) if isinstance(old, dict) else old
    if isinstance(items, dict):
        old_items = items
    elif isinstance(items, list):
        old_items = {str(item.get("id", i)): item for i, item in enumerate(items) if isinstance(item, dict)}
    else:
        raise ValueError("Legacy map must be an object or list.")
    mappings = {}
    en_lines = data.get("eng_lines", [])
    for en_id, _ in enumerate(en_lines):
        old_item = old_items.get(str(en_id), {})
        if not isinstance(old_item, dict):
            old_item = {}
        mappings[str(en_id)] = {"source_parts": [], "vi_text": "", "review_required": True,
                                "legacy_suggestion": {"vi_ids": old_item.get("vi_ids", []),
                                                      "vi_text": old_item.get("vi_text", "")}}
    output = {"schema_version": 4, "complete": False, "review_required": True,
              "source": {"en_file": data["en_file"], "vi_file": data["vi_file"]},
              "mappings": mappings,
              "conversion_note": "Review each EN cue first. Confirm direct matches with whole-cue refs; add character ranges only when selecting part of a VI cue."}
    _atomic_json(args.out_map, output)
    print(f"Draft schema v4 map written: {args.out_map}")
    print(f"EN cues requiring semantic review: {len(en_lines)}")


def cmd_compile_map(args: argparse.Namespace) -> None:
    """Expand explicitly reviewed compact decisions into the validated v4 map (supports --patch-delta)."""
    with open(args.in_data, "r", encoding="utf-8") as f:
        data = json.load(f)
    patch_base = getattr(args, "patch_delta", None)
    protected = {args.in_data, args.in_decisions, data["en_file"], data["vi_file"]}
    if patch_base:
        protected.add(patch_base)
    if os.path.abspath(args.out_map) in {os.path.abspath(path) for path in protected}:
        raise ValueError("Map output must not overwrite input data, decisions, base map, or subtitles.")

    mappings: Dict[str, Any] = {}
    if patch_base:
        with open(patch_base, "r", encoding="utf-8") as bf:
            base_map = json.load(bf)
        if not isinstance(base_map, dict) or base_map.get("schema_version") != 4 or not isinstance(base_map.get("mappings"), dict):
            raise ValueError("--patch-delta requires a valid schema_version 4 base map JSON.")
        mappings = dict(base_map["mappings"])

    seen_delta: set[str] = set()
    with open(args.in_decisions, "r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Decision line {line_no} is invalid JSON.") from exc
            if (not isinstance(row, dict) or type(row.get("en")) is not int or
                    not isinstance(row.get("parts"), list) or
                    not isinstance(row.get("text"), str) or row.get("reviewed") is not True):
                raise ValueError(f"Decision line {line_no} needs en, parts, text, and reviewed: true.")
            key = str(row["en"])
            if key in seen_delta:
                raise ValueError(f"EN {key} appears more than once in decisions.")
            seen_delta.add(key)
            source_parts = []
            for part in row["parts"]:
                if not isinstance(part, list) or len(part) not in (1, 3) or any(type(n) is not int for n in part):
                    raise ValueError(f"Decision line {line_no} parts need [vi_id] or [vi_id,start,end].")
                source_parts.append({"vi_id": part[0]} if len(part) == 1 else
                                    {"vi_id": part[0], "start": part[1], "end": part[2]})
            item = {"source_parts": source_parts, "vi_text": row["text"]}
            if source_parts:
                item["semantic_review"] = {
                    "meaning_matches": True, "coverage_complete": True,
                    "no_extra_content": True, "speaker_matches": True}
            else:
                item["missing_review"] = {
                    "candidate_window_checked": True,
                    "concurrent_and_neighboring_en_checked": True}
            if "repetitions" in row:
                reps = row["repetitions"]
                if (not isinstance(reps, list) or
                        any(not isinstance(rep, list) or len(rep) != 2 or
                            any(type(n) is not int for n in rep) for rep in reps)):
                    raise ValueError(f"Decision line {line_no} repetitions need [source_part_index,times] pairs.")
                item["repetitions"] = [
                    {"source_part_index": rep[0], "times": rep[1]} for rep in reps]
            if "note" in row:
                if not isinstance(row["note"], str):
                    raise ValueError(f"Decision line {line_no} note must be text.")
                item["alignment_note"] = row["note"]
            mappings[key] = item

    output = {"schema_version": 4, "complete": True,
              "source": {"en_file": data["en_file"], "vi_file": data["vi_file"]},
              "mappings": mappings}
    validate_map(output, data, data["en_file"], data["vi_file"])
    _atomic_json(args.out_map, output)
    if patch_base:
        print(f"Validated delta-patched map written: {args.out_map} ({len(seen_delta)} updated / {len(mappings)} total EN cues)")
    else:
        print(f"Validated map written: {args.out_map} ({len(mappings)} EN cues)")


def cmd_export(args: argparse.Namespace) -> None:
    """Export final ASS file with UTF-8 BOM, {en_ref} comments, Effect flags, and optional Dialogue.vi."""
    en_file = args.en_file
    map_pr_file = args.map_pr_file
    out_file = args.out_file
    dialogue_out = args.dialogue_out
    styles = [s.strip() for s in args.styles.split(",")] if args.styles else None
    output_paths = [os.path.abspath(out_file)] + ([os.path.abspath(dialogue_out)] if dialogue_out else [])
    input_paths = {os.path.abspath(en_file), os.path.abspath(args.in_data), os.path.abspath(args.map_pr_file)}
    if len(set(output_paths)) != len(output_paths) or input_paths.intersection(output_paths):
        raise ValueError("Output paths must be distinct and must not overwrite an input file.")

    print(f"Loading Master EN: {os.path.basename(en_file)}")
    master_ass = parse_ass(en_file, dialogue_styles=styles)

    print(f"Loading Mapping & Proofread data: {os.path.basename(map_pr_file)}")
    with open(args.in_data, "r", encoding="utf-8") as f:
        alignment_data = json.load(f)
    with open(map_pr_file, "r", encoding="utf-8") as f:
        map_pr_data = json.load(f)
    if os.path.abspath(alignment_data.get("en_file", "")) != os.path.abspath(en_file):
        raise ValueError("Alignment data does not belong to the supplied EN file.")
    current_vi = sanitize_source_vi(alignment_data["vi_file"])
    if [cue.source_text for cue in current_vi] != [cue.get("source_text") for cue in alignment_data.get("vie_lines", [])]:
        raise ValueError("VI source changed after sanitize-sync; regenerate alignment data and map.")
    if len(master_ass.dialogue_cues) != len(alignment_data.get("eng_lines", [])):
        raise ValueError("Dialogue style selection differs from sanitize-sync data; use the same --styles value.")
    for cue, saved in zip(master_ass.dialogue_cues, alignment_data["eng_lines"]):
        if cue.text != saved.get("text") or cue.style != saved.get("style"):
            raise ValueError("Master EN changed after sanitize-sync; regenerate alignment data and map.")
    requested_styles = [s.strip() for s in args.styles.split(",")] if args.styles else None
    if requested_styles != alignment_data.get("styles"):
        raise ValueError("The --styles value must exactly match the sanitize-sync run.")
    if alignment_data.get("sync", {}).get("accepted") is False:
        raise ValueError("sanitize-sync did not accept an automatic offset; resolve it with --offset <seconds> or --offset none and regenerate data.")
    dialogue_map = _load_and_validate_map(map_pr_data, alignment_data, en_file, alignment_data["vi_file"])
    warnings = audit_outputs(map_pr_data, alignment_data)
    if warnings:
        print("Semantic review warnings (inspect before accepting output):")
        for warning in warnings:
            print(f"  - {warning}")

    print(f"Exporting to: {out_file}")
    temp_paths = []
    def temp_sibling(final_path: str) -> str:
        directory = os.path.dirname(os.path.abspath(final_path))
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".softsub-export-", suffix=".ass", dir=directory)
        os.close(fd)
        os.remove(temp_path)
        temp_paths.append(temp_path)
        return temp_path
    staged_out = temp_sibling(out_file)
    staged_dialogue = temp_sibling(dialogue_out) if dialogue_out else None
    try:
        export_aligned_ass(master_ass, dialogue_map, staged_out, staged_dialogue)
        with open(staged_out, "rb") as fp:
            raw = fp.read()
        if not raw.startswith(b"\xef\xbb\xbf"):
            raise ValueError(f"Validation Failed: {staged_out} missing UTF-8 BOM!")
        expected_events = sum(1 for ev in master_ass.all_events if ev.get("type") in ("dialogue", "non_dialogue") or
                              ev.get("raw_line", "").lstrip().startswith(("Dialogue:", "Comment:")))
        output_events = [line for line in raw.decode("utf-8-sig").splitlines()
                         if line.startswith(("Dialogue:", "Comment:"))]
        if len(output_events) != expected_events:
            raise ValueError(f"Event count changed during export: expected {expected_events}, got {len(output_events)}")
        event_format = master_ass.events_format.partition(":")[2].strip()
        expected_fields = len(event_format.split(","))
        for line in output_events:
            if len(line.split(",", max(0, expected_fields - 1))) != expected_fields:
                raise ValueError(f"ASS event field count error: {line}")
        if staged_dialogue:
            with open(staged_dialogue, "rb") as fp:
                dialogue_raw = fp.read()
            dialogue_events = [line for line in dialogue_raw.decode("utf-8-sig").splitlines()
                               if line.startswith(("Dialogue:", "Comment:"))]
            if not dialogue_raw.startswith(b"\xef\xbb\xbf") or len(dialogue_events) != len(master_ass.dialogue_cues):
                raise ValueError("Dialogue-only output failed BOM or cue-count validation.")
            if any(not line.startswith("Dialogue:") for line in dialogue_events):
                raise ValueError("Dialogue-only output contains a non-dialogue event.")
        os.replace(staged_out, out_file)
        if staged_dialogue:
            os.replace(staged_dialogue, dialogue_out)
    finally:
        for temp_path in temp_paths:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    # Report verified output after staged files have been committed.
    with open(out_file, "rb") as fp:
        raw = fp.read()
    
    line_count = 0
    dial_count = 0
    effect_stats: Dict[str, int] = {}
    
    for l in raw.decode("utf-8-sig").splitlines():
        line_count += 1
        if l.startswith("Dialogue:"):
            dial_count += 1
            event_format = master_ass.events_format.partition(":")[2].strip()
            fields = [name.strip().lower() for name in event_format.split(",")]
            parts = l.split(",", max(0, len(fields) - 1))
            if len(parts) != len(fields):
                raise ValueError(f"CSV field error on line: {l}")
            field_map = {name: i for i, name in enumerate(fields)}
            eff = parts[field_map["effect"]].strip() if "effect" in field_map else ""
            effect_stats[eff] = effect_stats.get(eff, 0) + 1

    print(f"Verification 100% Passed (Exit code 0):")
    print(f"  UTF-8 BOM present: Yes")
    print(f"  Total lines in ASS: {line_count}")
    print(f"  Total Dialogue events: {dial_count}")
    print(f"  Effect Classification Statistics:")
    for eff, cnt in effect_stats.items():
        label = eff if eff else "DIRECT (empty)"
        print(f"    - {label}: {cnt} lines")

    if dialogue_out and os.path.exists(dialogue_out):
        print(f"  Dialogue-only ASS exported: {dialogue_out}")

def cmd_triage(args: argparse.Namespace) -> None:
    """Mechanically partition EN cues into disjoint chunks for parallel alignment (zero linguistic heuristics)."""
    with open(args.in_data, "r", encoding="utf-8") as f:
        data = json.load(f)
    eng_lines = data.get("eng_lines", [])
    vie_lines = data.get("vie_lines", [])
    cand_map: Dict[int, List[int]] = {}
    if getattr(args, "in_candidates", None):
        with open(args.in_candidates, "r", encoding="utf-8") as f:
            cdata = json.load(f)
        for k, v in (cdata.get("en_candidates") or {}).items():
            cand_map[int(k)] = list(v)
        # Also support group-only candidates JSON emitted by cluster
        if not cand_map and isinstance(cdata.get("groups"), list):
            for grp in cdata["groups"]:
                vs = list(grp.get("vi_ids") or [])
                for eid in grp.get("en_ids") or []:
                    cand_map[int(eid)] = vs
    else:
        for e_idx, e in enumerate(eng_lines):
            cand_map[e_idx] = temporal_vi_candidates(e, vie_lines)

    total_en = len(eng_lines)
    chunk_size = max(1, int(args.chunk_size))
    overlap = max(0, int(args.overlap))

    # Mechanical EN-EN overlap detection from timestamps only (sort index for out-of-order inputs)
    en_overlapping = set()
    order = sorted(range(total_en), key=lambda idx: (float(eng_lines[idx]["start"]), float(eng_lines[idx]["end"])))
    for pos_i, i in enumerate(order):
        si, ei = float(eng_lines[i]["start"]), float(eng_lines[i]["end"])
        for j in order[pos_i + 1:]:
            sj, ej = float(eng_lines[j]["start"]), float(eng_lines[j]["end"])
            if sj >= ei:
                break
            if min(ei, ej) - max(si, sj) > 0.05:
                en_overlapping.add(i)
                en_overlapping.add(j)

    class_counts = {
        "single_candidate": 0,
        "multi_candidate": 0,
        "zero_candidate": 0,
        "overlapping_en": 0,
    }
    cue_classes: List[str] = []
    for i in range(total_en):
        n_c = len(cand_map.get(i, []))
        if i in en_overlapping:
            cls = "overlapping_en"
        elif n_c == 0:
            cls = "zero_candidate"
        elif n_c == 1:
            cls = "single_candidate"
        else:
            cls = "multi_candidate"
        cue_classes.append(cls)
        class_counts[cls] += 1

    chunks = []
    for cid, start_en in enumerate(range(0, total_en, chunk_size)):
        end_en = min(total_en, start_en + chunk_size)
        ctx_before = [max(0, start_en - overlap), start_en] if overlap > 0 and start_en > 0 else [start_en, start_en]
        ctx_after = [end_en, min(total_en, end_en + overlap)] if overlap > 0 and end_en < total_en else [end_en, end_en]
        local_counts = {k: 0 for k in class_counts}
        for i in range(start_en, end_en):
            local_counts[cue_classes[i]] += 1
        anomaly_count = local_counts["zero_candidate"] + local_counts["multi_candidate"] + local_counts["overlapping_en"]
        chunks.append({
            "chunk_id": cid,
            "owned_start_en": start_en,
            "owned_end_en": end_en,
            "owned_count": end_en - start_en,
            "context_before": ctx_before,
            "context_after": ctx_after,
            "counts": local_counts,
            "anomaly_count": anomaly_count,
            "review_cmd": f"python3 scripts/alignment/sub_align.py review --in-data {args.in_data} --start-en {start_en} --count {end_en - start_en} --compact",
        })

    plan = {
        "schema": "ass-studio.align-triage.v1",
        "total_en": total_en,
        "total_vi": len(vie_lines),
        "chunk_size": chunk_size,
        "overlap": overlap,
        "chunk_count": len(chunks),
        "summary": class_counts,
        "chunks": chunks,
    }
    if getattr(args, "out_plan", None):
        out_dir = os.path.dirname(os.path.abspath(args.out_plan))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out_plan, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=2)
    aio = _load_agent_io()
    aio.emit_json(plan, compact=bool(getattr(args, "compact", False)), max_items=max(24, len(chunks)))


def _load_agent_io():
    scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.load_agent_io()
    except ImportError:
        try:
            import agent_io as _aio
            return _aio
        except ImportError:
            class _FallbackAIO:
                @staticmethod
                def add_agent_flags(p):
                    p.add_argument("--compact", action="store_true", default=False)
                    p.add_argument("--schema", action="store_true", default=False)
                @staticmethod
                def is_compact(flag=False):
                    return bool(flag) or os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")
                @classmethod
                def maybe_emit_schema(cls, argv, script_name, parser, *, examples=None):
                    toks = list(sys.argv[1:] if argv is None else argv)
                    if "--schema" not in toks:
                        return None
                    print(json.dumps({"schema": "ass-studio.cli-schema.v1", "command": script_name, "minimal_example": (examples or {}).get(None, "")}, ensure_ascii=False, separators=(",", ":")))
                    return 0
                @staticmethod
                def emit_json(payload, *, compact=False, **_kw):
                    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2))
                @staticmethod
                def run_with_compact_stdout(fn, *, compact=False, **_kw):
                    return fn()
            return _FallbackAIO


def main(argv=None):
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(description="Universal Softsub Semantic Alignment & Mux Engine")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. Preflight
    p_pref = subparsers.add_parser("preflight", help="Scan folders and list episode pairs and styles")
    p_pref.add_argument("--en-dir", required=True, help="Directory containing Master EN .ass files")
    p_pref.add_argument("--vi-dir", help="Directory containing VI source files (.srt or .ass)")
    p_pref.add_argument("--inspect-styles", action="store_true", help="Inspect style counts in sample episode")

    # 2. Sanitize-sync
    p_sync = subparsers.add_parser("sanitize-sync", help="Clean inputs and detect global temporal offset")
    p_sync.add_argument("--en-file", required=True, help="Master EN ASS file")
    p_sync.add_argument("--vi-file", required=True, help="Source VI file (.srt or .ass)")
    p_sync.add_argument("--out-data", required=True, help="Output path for epXX_data.json")
    p_sync.add_argument("--styles", help="Comma-separated dialogue styles (optional)")
    p_sync.add_argument("--offset", default="auto", help="auto, none, or an explicit offset in seconds added to VI cues")

    # 3. Cluster
    p_clus = subparsers.add_parser("cluster", help="Group temporal candidates for EN-first semantic review")
    p_clus.add_argument("--in-data", required=True, help="Input epXX_data.json path")
    p_clus.add_argument("--out-candidates", required=True, help="Output path for epXX_candidates.json")

    p_tri = subparsers.add_parser("triage", help="Partition EN cues into disjoint parallel chunks with structural timing classes (no linguistic heuristics)")
    p_tri.add_argument("--in-data", required=True, help="Input epXX_data.json path")
    p_tri.add_argument("--in-candidates", default=None, help="Optional candidates JSON from cluster")
    p_tri.add_argument("--chunk-size", type=int, default=50, help="Owned EN cues per parallel chunk (default: 50)")
    p_tri.add_argument("--overlap", type=int, default=3, help="Read-only context overlap cues before/after each chunk (default: 3)")
    p_tri.add_argument("--out-plan", default=None, help="Optional output path for triage plan JSON")

    p_review = subparsers.add_parser("review", help="Print a compact EN-first batch with nearby VI text")
    p_review.add_argument("--in-data", required=True, help="sanitize-sync data file")
    p_review.add_argument("--start-en", type=int, default=0, help="First EN ID to show")
    p_review.add_argument("--count", type=int, default=16, help="Number of EN cues to show (1-100)")
    p_review.add_argument("--window", type=float, default=5.0, help="Start-time search window in seconds")
    p_review.add_argument("--vi-neighbors", type=int, default=1, help="Neighboring VI cues to include (0-10)")
    p_review.add_argument("--show-raw", action="store_true", help="Include raw text and formatting tags")
    p_review.add_argument("--only-suspects", action="store_true", default=False, help="Show only EN cues with 0 or >1 temporal VI candidates")

    # 4. Export
    p_exp = subparsers.add_parser("export", help="Export synthesized ASS file")
    p_exp.add_argument("--en-file", required=True, help="Master EN ASS file")
    p_exp.add_argument("--in-data", required=True, help="sanitize-sync data file used to create the map")
    p_exp.add_argument("--map-pr-file", required=True, help="Agent's mapped and proofread JSON file")
    p_exp.add_argument("--out-file", required=True, help="Output path for final .Full.vi.ass")
    p_exp.add_argument("--dialogue-out", help="Optional output path for pure dialogue .ass")
    p_exp.add_argument("--styles", help="Comma-separated dialogue styles")

    p_migrate = subparsers.add_parser("convert-map", help="Convert a legacy mapping into a review-required schema v4 draft")
    p_migrate.add_argument("--in-data", required=True, help="sanitize-sync data file")
    p_migrate.add_argument("--in-map", required=True, help="Legacy map JSON")
    p_migrate.add_argument("--out-map", required=True, help="Schema v4 draft output")

    p_compile = subparsers.add_parser("compile-map", help="Expand reviewed JSONL decisions into a schema v4 map")
    p_compile.add_argument("--in-data", required=True, help="sanitize-sync data file")
    p_compile.add_argument("--in-decisions", required=True, help="One reviewed EN decision per JSON line")
    p_compile.add_argument("--out-map", required=True, help="Validated schema v4 map output")
    p_compile.add_argument("--patch-delta", default=None, help="Optional existing schema v4 map JSON to delta-patch by EN ID")

    aio.add_agent_flags(parser)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "alignment/sub_align.py",
        parser,
        examples={
            None: "python3 scripts/alignment/sub_align.py preflight --en-dir en_subs --vi-dir vi_subs --compact",
            "preflight": "python3 scripts/alignment/sub_align.py preflight --en-dir en_subs --vi-dir vi_subs --compact",
            "sanitize-sync": "python3 scripts/alignment/sub_align.py sanitize-sync --en-file ep01.ass --vi-file ep01.srt --out-data ep01_data.json --compact",
            "cluster": "python3 scripts/alignment/sub_align.py cluster --in-data ep01_data.json --out-candidates ep01_cand.json --compact",
            "triage": "python3 scripts/alignment/sub_align.py triage --in-data ep01_data.json --chunk-size 50 --overlap 3 --compact",
            "review": "python3 scripts/alignment/sub_align.py review --in-data ep01_data.json --start-en 0 --count 16 --compact",
            "export": "python3 scripts/alignment/sub_align.py export --en-file ep01.ass --in-data ep01_data.json --map-pr-file map.json --out-file ep01_vi.ass --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)
    dispatch = {
        "preflight": cmd_preflight,
        "sanitize-sync": cmd_sanitize_sync,
        "cluster": cmd_cluster,
        "triage": cmd_triage,
        "review": cmd_review,
        "export": cmd_export,
        "convert-map": cmd_convert_map,
        "compile-map": cmd_compile_map,
    }
    return int(aio.run_with_compact_stdout(lambda: dispatch[args.command](args), compact=args.compact) or 0)


if __name__ == "__main__":
    sys.exit(main())
