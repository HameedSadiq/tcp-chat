#!/usr/bin/env python3
"""Multi-user TCP chat server.

Concurrency model: one thread per connected client for reading, plus one small
writer thread per client that drains an outgoing queue. A slow or stalled
client can therefore never block the others (its queue just fills up and it is
disconnected).

Usage:  python server.py [--host 0.0.0.0] [--port 5555]
"""
import argparse
import logging
import os
import queue
import re
import socket
import threading
import time

from protocol import LineReader, ProtocolError, configure_socket, decode, encode

log = logging.getLogger("chat.server")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{2,20}$")
MAX_TEXT = 1000          # characters per chat message
JOIN_TIMEOUT = 30        # seconds a new connection has to send "join"
MAX_JOIN_ATTEMPTS = 3
OUTBOX_SIZE = 256        # queued messages per client before it is dropped


class Client:
    """Server-side state for one TCP connection."""

    def __init__(self, sock, addr):
        self.sock = sock
        self.addr = addr
        self.username = None
        self.outbox = queue.Queue(maxsize=OUTBOX_SIZE)
        self.closed = threading.Event()
        self._close_lock = threading.Lock()

    def send(self, msg):
        """Queue a message (never blocks the caller)."""
        if self.closed.is_set():
            return
        try:
            self.outbox.put_nowait(encode(msg))
        except queue.Full:
            log.warning("%s: outgoing queue full (slow client) - disconnecting", self.addr)
            self.close()

    def finish(self):
        """Flush everything already queued, then close the connection."""
        try:
            self.outbox.put_nowait(None)
        except queue.Full:
            self.close()

    def writer_loop(self):
        try:
            while True:
                data = self.outbox.get()
                if data is None:
                    break
                self.sock.sendall(data)
        except OSError:
            pass
        finally:
            self.close()

    def close(self):
        """Close the socket immediately (idempotent, thread-safe)."""
        with self._close_lock:
            if self.closed.is_set():
                return
            self.closed.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # sends FIN, wakes blocked recv()
        except OSError:
            pass
        self.sock.close()


class ChatServer:
    def __init__(self, host="0.0.0.0", port=5555):
        self.host = host
        self.port = port
        self.listener = None
        self.clients = {}            # lower-case username -> Client
        self.lock = threading.Lock()  # protects self.clients
        self._stop = threading.Event()

    # ------------------------------------------------------------ lifecycle
    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)  # SOCK_STREAM = TCP
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # restart without TIME_WAIT errors
        s.bind((self.host, self.port))
        s.listen(50)                  # backlog of pending (handshaken) connections
        self.listener = s
        self.port = s.getsockname()[1]  # real port (useful when port=0)
        log.info("listening on %s:%d (TCP)", self.host, self.port)

    def serve_forever(self):
        self.listener.settimeout(0.5)  # lets us notice stop() promptly
        while not self._stop.is_set():
            try:
                conn, addr = self.listener.accept()  # new *connected* socket per client
            except socket.timeout:
                continue
            except OSError:
                break
            log.info("connection from %s:%s", addr[0], addr[1])
            threading.Thread(target=self.handle_connection, args=(conn, addr), daemon=True).start()

    def stop(self):
        self._stop.set()
        if self.listener:
            self.listener.close()
        with self.lock:
            clients = list(self.clients.values())
        for c in clients:
            c.close()

    # ------------------------------------------------------ per-connection
    def handle_connection(self, conn, addr):
        configure_socket(conn)
        client = Client(conn, addr)
        threading.Thread(target=client.writer_loop, daemon=True).start()
        reader = LineReader(conn)
        try:
            if self.do_join(client, reader):
                self.chat_loop(client, reader)
        except ProtocolError as e:            # oversized line: stream is unusable
            client.send({"type": "error", "message": str(e)})
        except OSError as e:                  # reset, timeout, broken pipe ...
            log.info("%s: connection error: %s", addr, e)
        finally:
            self.remove(client)
            client.finish()

    def do_join(self, client, reader):
        client.sock.settimeout(JOIN_TIMEOUT)
        for _ in range(MAX_JOIN_ATTEMPTS):
            line = reader.read_line()
            if line is None:
                return False
            try:
                msg = decode(line)
                if msg["type"] != "join":
                    raise ProtocolError("send a 'join' message first")
                self.register(client, msg.get("username"))
            except ProtocolError as e:
                client.send({"type": "error", "message": str(e)})
                continue
            client.send({"type": "welcome", "username": client.username, "users": self.user_list()})
            self.broadcast({"type": "system", "event": "join", "username": client.username,
                            "text": f"{client.username} joined the chat"}, exclude=client)
            log.info("%s joined from %s:%s", client.username, *client.addr[:2])
            return True
        client.send({"type": "error", "message": "too many failed join attempts"})
        return False

    def register(self, client, username):
        if not isinstance(username, str) or not USERNAME_RE.match(username.strip()):
            raise ProtocolError("username must be 2-20 characters: letters, digits, _ or -")
        name = username.strip()
        with self.lock:
            if name.lower() in self.clients:
                raise ProtocolError(f"username '{name}' is already taken")
            client.username = name
            self.clients[name.lower()] = client

    def chat_loop(self, client, reader):
        client.sock.settimeout(None)  # block indefinitely waiting for the next message
        while True:
            line = reader.read_line()
            if line is None:  # peer sent FIN: clean disconnect
                log.info("%s closed the connection", client.username)
                return
            if not line.strip():
                continue
            try:
                if not self.dispatch(client, decode(line)):
                    return
            except ProtocolError as e:
                client.send({"type": "error", "message": str(e)})

    def dispatch(self, client, msg):
        """Handle one message. Returns False when the client wants to leave."""
        kind = msg["type"]
        if kind == "chat":
            text = self.clean_text(msg)
            self.broadcast({"type": "chat", "from": client.username, "text": text, "ts": int(time.time())})
        elif kind == "private":
            text = self.clean_text(msg)
            target = self.get_client(msg.get("to"))
            if target is None:
                raise ProtocolError(f"user '{msg.get('to')}' is not online")
            out = {"type": "private", "from": client.username, "to": target.username,
                   "text": text, "ts": int(time.time())}
            target.send(out)
            if target is not client:
                client.send(out)  # echo to sender so both sides see it
        elif kind == "list":
            client.send({"type": "users", "users": self.user_list()})
        elif kind == "ping":
            client.send({"type": "pong"})
        elif kind == "quit":
            client.send({"type": "bye"})
            return False
        elif kind == "join":
            raise ProtocolError("already joined")
        else:
            raise ProtocolError(f"unknown message type '{kind}'")
        return True

    # ------------------------------------------------------------- helpers
    @staticmethod
    def clean_text(msg):
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ProtocolError("'text' must be a non-empty string")
        if len(text) > MAX_TEXT:
            raise ProtocolError(f"message too long (max {MAX_TEXT} characters)")
        return text.strip()

    def get_client(self, name):
        with self.lock:
            return self.clients.get(str(name).strip().lower())

    def user_list(self):
        with self.lock:
            return sorted((c.username for c in self.clients.values()), key=str.lower)

    def broadcast(self, msg, exclude=None):
        with self.lock:
            targets = list(self.clients.values())
        for c in targets:
            if c is not exclude:
                c.send(msg)

    def remove(self, client):
        """Unregister a client and tell the others (only if it had joined)."""
        if client.username is None:
            return
        with self.lock:
            if self.clients.get(client.username.lower()) is not client:
                return
            del self.clients[client.username.lower()]
        log.info("%s left", client.username)
        self.broadcast({"type": "system", "event": "leave", "username": client.username,
                        "text": f"{client.username} left the chat"})


def main():
    parser = argparse.ArgumentParser(description="Multi-user TCP chat server")
    parser.add_argument("--host", default=os.environ.get("CHAT_HOST", "0.0.0.0"),
                        help="interface to bind (default 0.0.0.0 = all interfaces)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CHAT_PORT", "5555")),
                        help="TCP port to listen on (default 5555)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    server = ChatServer(args.host, args.port)
    server.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")
    finally:
        server.stop()


if __name__ == "__main__":
    main()
