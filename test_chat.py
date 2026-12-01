"""Automated tests: start a real server on an ephemeral port and talk to it
over real TCP sockets. Run with:  python -m unittest -v
"""
import socket
import struct
import threading
import time
import unittest

from protocol import LineReader, decode, encode
from server import ChatServer


class Peer:
    """Minimal raw-socket test client."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.reader = LineReader(self.sock)

    def send(self, **msg):
        self.sock.sendall(encode(msg))

    def recv(self):
        line = self.reader.read_line()
        return None if line is None else decode(line)

    def join(self, name):
        self.send(type="join", username=name)
        return self.recv()

    def recv_until(self, kind, event=None):
        """Return (first matching message, messages skipped on the way)."""
        skipped = []
        for _ in range(30):
            msg = self.recv()
            assert msg is not None, "connection closed while waiting for " + kind
            if msg["type"] == kind and (event is None or msg.get("event") == event):
                return msg, skipped
            skipped.append(msg)
        raise AssertionError("no %s message arrived" % kind)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class ChatServerTests(unittest.TestCase):
    def setUp(self):
        self.server = ChatServer("127.0.0.1", 0)  # port 0 = OS picks a free port
        self.server.start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.peers = []

    def tearDown(self):
        for p in self.peers:
            p.close()
        self.server.stop()

    def connect(self, name=None):
        peer = Peer(self.server.port)
        self.peers.append(peer)
        if name:
            self.assertEqual(peer.join(name)["type"], "welcome")
        return peer

    def test_join_and_group_chat(self):
        alice = self.connect("alice")
        bob = Peer(self.server.port)
        self.peers.append(bob)
        welcome = bob.join("bob")
        self.assertEqual(welcome["users"], ["alice", "bob"])
        joined, _ = alice.recv_until("system", "join")
        self.assertEqual(joined["username"], "bob")

        alice.send(type="chat", text="hello everyone")
        for peer in (alice, bob):
            msg, _ = peer.recv_until("chat")
            self.assertEqual((msg["from"], msg["text"]), ("alice", "hello everyone"))

    def test_private_message_only_reaches_recipient(self):
        alice, bob, carol = (self.connect(n) for n in ("alice", "bob", "carol"))
        alice.send(type="private", to="bob", text="secret")
        msg, _ = bob.recv_until("private")
        self.assertEqual((msg["from"], msg["to"], msg["text"]), ("alice", "bob", "secret"))
        alice.recv_until("private")  # sender gets an echo
        alice.send(type="chat", text="public")
        _, skipped = carol.recv_until("chat")
        self.assertTrue(all(m["type"] != "private" for m in skipped))

    def test_private_message_to_unknown_user(self):
        alice = self.connect("alice")
        alice.send(type="private", to="nobody", text="hi")
        self.assertEqual(alice.recv_until("error")[0]["type"], "error")

    def test_duplicate_username_rejected_then_retry(self):
        self.connect("alice")
        other = self.connect()
        self.assertEqual(other.join("ALICE")["type"], "error")  # case-insensitive
        self.assertEqual(other.join("alice2")["type"], "welcome")

    def test_invalid_username_rejected(self):
        peer = self.connect()
        self.assertEqual(peer.join("bad name!")["type"], "error")

    def test_must_join_before_chatting(self):
        peer = self.connect()
        peer.send(type="chat", text="hi")
        self.assertEqual(peer.recv()["type"], "error")
        self.assertEqual(peer.join("dave")["type"], "welcome")

    def test_graceful_quit_is_announced(self):
        alice, bob = self.connect("alice"), self.connect("bob")
        bob.send(type="quit")
        self.assertEqual(bob.recv()["type"], "bye")
        self.assertIsNone(bob.recv())  # server closed its side -> EOF
        left, _ = alice.recv_until("system", "leave")
        self.assertEqual(left["username"], "bob")

    def test_abrupt_disconnect_is_announced(self):
        alice, carol = self.connect("alice"), self.connect("carol")
        # SO_LINGER (on, 0s) makes close() send a TCP RST instead of a FIN,
        # simulating a crashed client.
        carol.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        carol.sock.close()
        left, _ = alice.recv_until("system", "leave")
        self.assertEqual(left["username"], "carol")
        alice.send(type="list")
        self.assertEqual(alice.recv_until("users")[0]["users"], ["alice"])

    def test_tcp_framing_split_and_coalesced(self):
        alice = self.connect("alice")
        # Two messages in ONE send() -> must be delivered as two messages.
        alice.sock.sendall(encode({"type": "chat", "text": "one"}) + encode({"type": "chat", "text": "two"}))
        self.assertEqual(alice.recv_until("chat")[0]["text"], "one")
        self.assertEqual(alice.recv_until("chat")[0]["text"], "two")
        # One message split over several send() calls -> still ONE message.
        data = encode({"type": "chat", "text": "split across segments"})
        for i in range(0, len(data), 7):
            alice.sock.sendall(data[i:i + 7])
            time.sleep(0.02)
        self.assertEqual(alice.recv_until("chat")[0]["text"], "split across segments")

    def test_invalid_json_does_not_kill_connection(self):
        alice = self.connect("alice")
        alice.sock.sendall(b"this is not json\n")
        self.assertEqual(alice.recv_until("error")[0]["type"], "error")
        alice.send(type="chat", text="still here")
        self.assertEqual(alice.recv_until("chat")[0]["text"], "still here")

    def test_oversized_message_closes_connection(self):
        alice = self.connect("alice")
        alice.sock.sendall(b"x" * 40000)  # no newline, far above MAX_LINE
        self.assertEqual(alice.recv_until("error")[0]["message"], "message too long")
        self.assertIsNone(alice.recv())

    def test_many_simultaneous_clients(self):
        names = ["user%02d" % i for i in range(20)]
        peers = [self.connect(n) for n in names]
        peers[0].send(type="chat", text="broadcast")
        for p in peers:
            self.assertEqual(p.recv_until("chat")[0]["text"], "broadcast")


if __name__ == "__main__":
    unittest.main()
