"""A very small MCP streamable-HTTP client for QMD's ``query`` tool (task 841).

One search is a whole session: initialize, notifications/initialized, tools/call. The server's session id, when
it sends one, is passed back. All three requests share one deadline. Any failure raises QmdError, and the
caller falls back to scanning the files.
"""
import http.client
import json
import re
import time
from urllib.parse import urlsplit

PROTOCOL = "2025-06-18"
_MAX_BYTES = 4 * 1024 * 1024


class QmdError(Exception):
    pass


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise QmdError("timed out")
    return left


def _post(url: str, message: dict, session: str | None, deadline: float) -> tuple[dict | None, str | None]:
    """Send one JSON-RPC message; return (its response, session id). A notification has no response."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise QmdError("TASKDESK_QMD_URL is not an http(s) URL")
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = kind(parts.hostname, parts.port, timeout=_left(deadline))
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": PROTOCOL}
    if session:
        headers["Mcp-Session-Id"] = session
    try:
        conn.request("POST", parts.path or "/", body=json.dumps(message), headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise QmdError(f"HTTP {response.status}")
        session = response.getheader("Mcp-Session-Id") or session
        if "id" not in message:
            return None, session
        stream = (response.getheader("Content-Type") or "").startswith("text/event-stream")
        body, size = [], 0
        while line := response.readline(_MAX_BYTES):
            _left(deadline)
            size += len(line)
            if size > _MAX_BYTES:
                raise QmdError("answer too large")
            if not stream:
                body.append(line)
            elif line.startswith(b"data:"):
                data = json.loads(line[5:])
                if data.get("id") == message["id"]:  # the stream may stay open: stop at our answer
                    return data, session
        if stream:
            raise QmdError("stream ended without an answer")
        return json.loads(b"".join(body)), session
    finally:
        conn.close()


_META_RE = re.compile(
    r"^(?:Goal|Status|Priority|Associated Skill/Workflow|Keywords|Created|Updated):",
    re.IGNORECASE,
)
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$")


def _clean(snippet: str) -> str:
    """QMD numbers the snippet's lines and starts with a diff-style '@@' line; show only the text."""
    lines = []
    for line in snippet.splitlines():
        line = re.sub(r"^\d+: ?", "", line).strip()
        if not line or line.startswith(("@@ ", "# 📊")) or line == "---":
            continue
        if _META_RE.match(line) or _TABLE_SEP_RE.match(line):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line)
        if "|" in line:
            line = " ".join(line.replace("|", " ").split())
        if line:
            lines.append(line)
    return " ".join(lines)


def search(url: str, text: str, limit: int = 20, timeout: float = 5.0,
           collections: tuple[str, ...] = ()) -> list[dict]:
    """Keyword search; [{file, snippet}] in QMD's order. No collections = the server's default ones."""
    deadline = time.monotonic() + timeout
    try:
        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "taskdesk", "version": "1"}}}
        answer, session = _post(url, hello, None, deadline)
        if "result" not in answer:
            raise QmdError("initialize failed")
        _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session, deadline)
        arguments = {"searches": [{"type": "lex", "query": text}], "rerank": False, "limit": limit}
        if collections:
            arguments["collections"] = list(collections)
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "query", "arguments": arguments}}
        answer, _ = _post(url, call, session, deadline)
        result = answer["result"]
        if result.get("isError"):
            raise QmdError("the query tool reported an error")
        return [{"file": str(hit["file"]), "snippet": _clean(str(hit.get("snippet") or ""))}
                for hit in result["structuredContent"]["results"]]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise QmdError(str(exc) or type(exc).__name__) from exc
