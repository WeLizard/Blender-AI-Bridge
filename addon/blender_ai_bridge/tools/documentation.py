# SPDX-License-Identifier: GPL-3.0-or-later
"""Local full-text search over the bundled Blender AI Bridge documentation."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_FILES = 200
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_QUERY = 200
MAX_LIMIT = 20
SNIPPET_CHARS = 600


def _docs_root():
    override = os.environ.get("BLENDER_BRIDGE_DOCS_ROOT", "").strip()
    if override:
        path = Path(override).expanduser()
        return path if path.is_dir() else None
    package = Path(__file__).resolve().parents[1] / "docs"
    if package.is_dir():
        return package
    repo = Path(__file__).resolve().parents[3] / "docs"
    return repo if repo.is_dir() else None


def _terms(query):
    return [term for term in re.findall(r"[^\W_]+", query.casefold(), flags=re.UNICODE) if len(term) > 1]


def _search_file(path, root, terms, phrase, require_all=True):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return [], f"skipped oversized file: {path.relative_to(root).as_posix()}"
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return [], f"{path.relative_to(root).as_posix()}: {type(exc).__name__}: {exc}"
    relative = path.relative_to(root).as_posix()
    matches = []
    skip_until = 0
    for index, line in enumerate(lines):
        if index < skip_until:
            continue
        low_line = line.casefold()
        if require_all and not all(term in low_line for term in terms):
            continue
        if not require_all and not any(term in low_line for term in terms):
            continue
        start = max(0, index - 2)
        end = min(len(lines), index + 3)
        window = "\n".join(lines[start:end])
        low_window = window.casefold()
        score = sum(low_window.count(term) for term in terms)
        if phrase in low_window:
            score += 6
        if line.lstrip().startswith("#"):
            score += 2
        snippet = " ".join(window.split())
        if len(snippet) > SNIPPET_CHARS:
            snippet = snippet[: SNIPPET_CHARS - 3] + "..."
        matches.append({"file": relative, "line": index + 1, "score": score, "snippet": snippet})
        skip_until = end
    return matches, None


def search_documentation(query, limit=5):
    request_id = _request()
    query = str(query or "").strip()
    if not query:
        return _error("INVALID_INPUT", "query must be a non-empty string", {}, request_id)
    if len(query) > MAX_QUERY:
        return _error("INVALID_INPUT", f"query must be at most {MAX_QUERY} characters", {"length": len(query)}, request_id)
    terms = _terms(query)
    if not terms:
        return _error("INVALID_INPUT", "query must contain a word of at least two letters or digits", {"query": query}, request_id)
    root = _docs_root()
    if root is None:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            "Bundled documentation is not available in this installation",
            {"hint": "set BLENDER_BRIDGE_DOCS_ROOT to a documentation directory"},
            request_id,
        )
    limit = max(1, min(int(limit or 5), MAX_LIMIT))
    phrase = " ".join(terms)
    matches = []
    errors = []
    scanned = 0
    try:
        paths = sorted(root.glob("*.md"))[:MAX_FILES]
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not list documentation: {type(exc).__name__}: {exc}", {"root": str(root)}, request_id)
    for path in paths:
        if not path.is_file():
            continue
        scanned += 1
        file_matches, error = _search_file(path, root, terms, phrase)
        if error:
            errors.append(error)
        matches.extend(file_matches)
    match_mode = "all_terms"
    if not matches:
        match_mode = "any_term"
        for path in paths:
            if not path.is_file():
                continue
            file_matches, error = _search_file(path, root, terms, phrase, require_all=False)
            if error and error not in errors:
                errors.append(error)
            matches.extend(file_matches)
    matches.sort(key=lambda item: (-item["score"], item["file"], item["line"]))
    data = {
        "query": query,
        "terms": terms,
        "docs_root": str(root),
        "scanned_files": scanned,
        "count": len(matches[:limit]),
        "total_matches": len(matches),
        "matches": matches[:limit],
        "match_mode": match_mode,
        "errors": errors[:20],
        "local_only": True,
        "note": "Searches the bundled Blender AI Bridge release documentation by line-window keywords; not a web search.",
    }
    return _result(envelope(request_id, "partial" if errors else "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "search_documentation": {
        "fn": search_documentation,
        "description": "Search the bundled Blender AI Bridge documentation by keywords and return ranked file/line snippets. Read-only and local; not a web search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}
