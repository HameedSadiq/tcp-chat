"""Shared wire protocol and socket helpers for the TCP chat application.

FRAMING
-------
TCP is a *byte stream*: it guarantees reliable, in-order delivery of bytes but
keeps NO message boundaries. One send() may arrive as several recv() chunks, and
several send() calls may arrive coalesced into a single recv(). We therefore
frame messages ourselves: every message is ONE line of JSON terminated by "\\n"
(newline-delimited JSON, a.k.a. NDJSON). LineReader re-assembles the stream
into messages.

MESSAGE TYPES (all are JSON objects with a "type" field)
--------------------------------------------------------
client -> server
  {"type": "join",    "username": "alice"}
  {"type": "chat",    "text": "hello everyone"}
  {"type": "private", "to": "bob", "text": "psst"}
  {"type": "list"}                     # who is online?
  {"type": "ping"}                     # keep-alive, server answers "pong"
  {"type": "quit"}                     # graceful leave

server -> client
  {"type": "welcome", "username": "alice", "users": ["alice", "bob"]}
  {"type": "chat",    "from": "alice", "text": "...", "ts": 1760000000}
  {"type": "private", "from": "alice", "to": "bob", "text": "...", "ts": ...}
  {"type": "system",  "event": "join"|"leave", "username": "bob", "text": "..."}
  {"type": "users",   "users": [...]}
  {"type": "error",   "message": "..."}
  {"type": "pong"}
  {"type": "bye"}
"""
import json
import socket

MAX_LINE = 16384  # bytes; longer lines are rejected (protects server memory)
ENCODING = "utf-8"


class ProtocolError(Exception):
    """Raised for malformed, oversized or invalid messages."""


def encode(msg: dict) -> bytes:
    """dict -> one newline-terminated JSON line.

    json.dumps escapes any newline inside strings (and, with the default
    ensure_ascii=True, all non-ASCII characters), so the only raw "\\n" in the
    output is the delimiter we append.
    """
    return (json.dumps(msg, separators=(",", ":")) + "\n").encode(ENCODING)


def decode(line: bytes) -> dict:
    """One line (without the newline) -> dict, or raise ProtocolError."""
    try:
        msg = json.loads(line.decode(ENCODING))
    except ValueError:  # covers UnicodeDecodeError and JSONDecodeError
        raise ProtocolError("invalid JSON") from None
    if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
        raise ProtocolError("message must be a JSON object with a string 'type'")
    return msg


class LineReader:
    """Turns a TCP byte stream into complete lines (messages)."""

    def __init__(self, sock: socket.socket, max_line: int = MAX_LINE):
        self.sock = sock
        self.max_line = max_line
        self.buf = b""

    def read_line(self):
        """Return the next line as bytes, or None when the peer closed the
        connection (recv() returned b"" = the peer's FIN arrived)."""
        while True:
            idx = self.buf.find(b"\n")
            if idx != -1:
                line, self.buf = self.buf[:idx], self.buf[idx + 1:]
                if len(line) > self.max_line:
                    raise ProtocolError("message too long")
                return line
            if len(self.buf) > self.max_line:
                raise ProtocolError("message too long")
            chunk = self.sock.recv(4096)  # blocks until data, FIN or error
            if not chunk:
                return None
            self.buf += chunk


def configure_socket(sock: socket.socket) -> None:
    """Socket options used by both client and server."""
    # Disable Nagle's algorithm: chat messages are small and latency matters.
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    # TCP keep-alive probes detect peers that vanished without sending FIN/RST
    # (power loss, Wi-Fi drop). Tuned where the OS supports it.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, name):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
            except OSError:
                pass
