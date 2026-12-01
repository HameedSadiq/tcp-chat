#!/usr/bin/env python3
"""Command-line client for the TCP chat server.

Usage:  python client.py [--host 127.0.0.1] [--port 5555] [--username alice]
"""
import argparse
import os
import socket
import sys
import threading
import time

from protocol import LineReader, ProtocolError, configure_socket, decode, encode

HELP = """Commands:
  <text>               send a message to everyone
  /msg <user> <text>   private message
  /users               list who is online
  /help                show this help
  /quit                leave the chat"""


class Sender:
    """Thread-safe sending (input thread and heartbeat thread share the socket)."""

    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()

    def send(self, msg):
        with self.lock:
            self.sock.sendall(encode(msg))


def clock(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts or time.time()))


def render(msg):
    kind = msg.get("type")
    if kind == "chat":
        return f"[{clock(msg.get('ts'))}] {msg.get('from')}: {msg.get('text')}"
    if kind == "private":
        return f"[{clock(msg.get('ts'))}] (private) {msg.get('from')} -> {msg.get('to')}: {msg.get('text')}"
    if kind == "system":
        return f"* {msg.get('text')}"
    if kind == "users":
        users = msg.get("users", [])
        return f"Online ({len(users)}): {', '.join(users)}"
    if kind == "error":
        return f"! {msg.get('message')}"
    if kind == "bye":
        return "Goodbye!"
    return None  # pong etc. are not shown


def join(sender, reader, username):
    """Handshake at the application level: send 'join', wait for 'welcome'."""
    while True:
        if not username:
            username = input("Choose a username: ").strip()
        sender.send({"type": "join", "username": username})
        line = reader.read_line()
        if line is None:
            raise ConnectionError("server closed the connection")
        msg = decode(line)
        if msg["type"] == "welcome":
            return msg
        print(render(msg) or msg)
        username = None  # ask again


def input_loop(sender, stop):
    while not stop.is_set():
        try:
            line = input().strip()
        except EOFError:
            line = "/quit"
        if not line:
            continue
        if line.startswith("/"):
            cmd, _, rest = line.partition(" ")
            cmd = cmd.lower()
            if cmd == "/quit":
                out = {"type": "quit"}
            elif cmd == "/users":
                out = {"type": "list"}
            elif cmd == "/help":
                print(HELP)
                continue
            elif cmd == "/msg":
                to, _, text = rest.strip().partition(" ")
                if not to or not text.strip():
                    print("usage: /msg <user> <text>")
                    continue
                out = {"type": "private", "to": to, "text": text.strip()}
            else:
                print("unknown command - try /help")
                continue
        else:
            out = {"type": "chat", "text": line}
        try:
            sender.send(out)
        except OSError:
            return
        if out["type"] == "quit":
            return


def heartbeat(sender, stop, interval=30):
    """Periodic ping keeps idle connections alive through NATs/firewalls."""
    while not stop.wait(interval):
        try:
            sender.send({"type": "ping"})
        except OSError:
            return


def main():
    parser = argparse.ArgumentParser(description="TCP chat client")
    parser.add_argument("--host", default="127.0.0.1", help="server address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5555, help="server port (default 5555)")
    parser.add_argument("--username", help="nickname (asked interactively if omitted)")
    args = parser.parse_args()

    try:
        sock = socket.create_connection((args.host, args.port), timeout=10)  # TCP 3-way handshake
    except OSError as e:
        sys.exit(f"Could not connect to {args.host}:{args.port} - {e}")
    sock.settimeout(None)
    configure_socket(sock)
    reader, sender = LineReader(sock), Sender(sock)

    try:
        welcome = join(sender, reader, args.username)
    except (ConnectionError, ProtocolError, OSError, EOFError, KeyboardInterrupt) as e:
        sys.exit(f"Could not join: {e}")
    print(f"Connected to {args.host}:{args.port} as {welcome['username']}. "
          f"Online: {', '.join(welcome['users'])}")
    print("Type /help for commands.")

    stop = threading.Event()
    threading.Thread(target=input_loop, args=(sender, stop), daemon=True).start()
    threading.Thread(target=heartbeat, args=(sender, stop), daemon=True).start()

    said_bye = False
    try:
        while True:  # main thread = receiver
            line = reader.read_line()
            if line is None:
                if not said_bye:
                    print("Connection closed by server.")
                break
            try:
                msg = decode(line)
            except ProtocolError:
                continue
            text = render(msg)
            if text:
                print(text)
            if msg["type"] == "bye":
                said_bye = True
    except KeyboardInterrupt:
        try:
            sender.send({"type": "quit"})
        except OSError:
            pass
    except (OSError, ProtocolError) as e:
        print(f"Connection error: {e}")
    finally:
        stop.set()
        sock.close()
        sys.stdout.flush()
        # The input thread may still be blocked in input(); exit hard so the
        # interpreter does not wait for (or crash on) that stdin read.
        os._exit(0)


if __name__ == "__main__":
    main()
