# TCP Multi-User Chat

A real-time, multi-user chat application built directly on **TCP sockets** (Python standard library only - no dependencies, no credentials).

- Group chat and private (one-to-one) messages
- Unique usernames, join/leave announcements, online-user list
- Graceful *and* abrupt disconnect handling
- Messages are newline-delimited JSON (NDJSON) over one TCP connection per client
- Deployable to AWS EC2 (also works on Azure / GCP VMs)

![Architecture](docs/architecture.png)

## Files

| File | Purpose |
|---|---|
| `server.py` | TCP server (listening socket, thread per client, broadcast, private messages) |
| `client.py` | Command-line client |
| `protocol.py` | Shared message format, newline framing (`LineReader`), socket options |
| `test_chat.py` | Automated tests (real sockets on localhost) |
| `docs/architecture.svg` / `.png` | Architecture diagram |
| `deploy/tcp-chat.service` | systemd unit for running the server on a VM |
| `Dockerfile` | Optional container image of the server |

## Requirements

Python 3.8 or newer. Check with `python3 --version` (on Windows: `python --version`).

## Run it locally (3 terminals)

```bash
# Terminal 1 - server
python3 server.py                 # listens on 0.0.0.0:5555

# Terminal 2 - first user
python3 client.py --username alice

# Terminal 3 - second user
python3 client.py --username bob
```

Windows: use `python` instead of `python3`. If `--username` is omitted the client asks for one.
Options: `--host` and `--port` on both programs (client default `127.0.0.1:5555`; server also reads `CHAT_HOST` / `CHAT_PORT`).

### Chat commands

| Input | Effect |
|---|---|
| `hello everyone` | message to everyone |
| `/msg bob hi there` | private message to bob |
| `/users` | list online users |
| `/help` | show commands |
| `/quit` (or Ctrl+C / Ctrl+D) | leave the chat |

### Test the server without the client

```bash
nc 127.0.0.1 5555
{"type":"join","username":"carol"}
{"type":"chat","text":"hi from netcat"}
```

## Message format

One JSON object per line (`\n`-terminated), UTF-8. Full list in `protocol.py`.

| Direction | Example |
|---|---|
| client -> server | `{"type":"join","username":"alice"}` |
| client -> server | `{"type":"chat","text":"hello"}` |
| client -> server | `{"type":"private","to":"bob","text":"psst"}` |
| client -> server | `{"type":"list"}`, `{"type":"ping"}`, `{"type":"quit"}` |
| server -> client | `{"type":"welcome","username":"alice","users":["alice","bob"]}` |
| server -> client | `{"type":"chat","from":"alice","text":"hello","ts":1760000000}` |
| server -> client | `{"type":"system","event":"join","username":"bob","text":"bob joined the chat"}` |
| server -> client | `{"type":"error","message":"username 'alice' is already taken"}` |

Rules: usernames are 2-20 characters (`A-Z a-z 0-9 _ -`), unique ignoring case; a chat message is at most 1000 characters.

## Run the tests

```bash
python3 -m unittest -v
```

12 tests start a real server on a free port and exercise joining, group chat, private messages, duplicate names, graceful and abrupt (TCP RST) disconnects, TCP framing (split and coalesced messages), invalid JSON, oversized messages and 20 simultaneous clients.

## Deploy on AWS (EC2)

1. **Launch an instance** - EC2 console -> *Launch instance*. Name `tcp-chat-server`, AMI **Ubuntu Server 24.04 LTS**, a small type (e.g. `t3.micro`, or whichever free-tier type your account shows). Create a **key pair** and download the `.pem` file (keep it out of Git).
2. **Network settings / security group** - allow inbound:
   - SSH, TCP **22**, source *My IP*
   - Custom TCP, port **5555**, source `0.0.0.0/0` (anyone may chat)
3. *(Recommended)* **Elastic IP** - EC2 -> Elastic IPs -> *Allocate* -> *Associate* with the instance, so the public address survives stop/start.
4. **Connect:**
   ```bash
   chmod 400 your-key.pem
   ssh -i your-key.pem ubuntu@<PUBLIC_IP>
   ```
5. **Install and start:**
   ```bash
   sudo apt update && sudo apt install -y git python3
   git clone <YOUR_GITHUB_REPO_URL> tcp-chat
   cd tcp-chat
   python3 server.py            # quick test; Ctrl+C to stop
   ```
6. **Run as a background service (survives logout and reboot):**
   ```bash
   sudo cp deploy/tcp-chat.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tcp-chat
   systemctl status tcp-chat          # should say "active (running)"
   journalctl -u tcp-chat -f          # live server log
   ```
   The unit assumes user `ubuntu` and the folder `/home/ubuntu/tcp-chat`; edit the file if yours differ.
7. **Connect from your own computer (anywhere):**
   ```bash
   python3 client.py --host <PUBLIC_IP> --port 5555 --username alice
   ```
   Run a second client (another terminal or another machine) as `bob`. Connection details to submit: **`<PUBLIC_IP>:5555` (TCP)**.

**Check reachability:** Linux/macOS `nc -vz <PUBLIC_IP> 5555`; Windows PowerShell `Test-NetConnection <PUBLIC_IP> -Port 5555`.

### Docker alternative

```bash
sudo apt install -y docker.io
sudo docker build -t tcp-chat .
sudo docker run -d --restart unless-stopped -p 5555:5555 --name tcp-chat tcp-chat
```

### Azure / GCP

Same idea: create a Linux VM, open **inbound TCP 5555** (Azure: network security group rule; GCP: VPC firewall rule), SSH in, and follow steps 5-7.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Could not connect ... timed out` to the cloud IP | Security group has no inbound rule for TCP 5555, or wrong IP |
| `Connection refused` | Server not running (`systemctl status tcp-chat`) or wrong port |
| `Address already in use` locally | Another program uses the port - run `server.py --port 5560` (and `client.py --port 5560`). Port 5000 is deliberately avoided: it clashes with AirPlay on recent macOS |
| Public IP changed after restart | Use an Elastic IP |
| Windows firewall prompt when running the server locally | Allow private networks |

## Evidence checklist for the submission

- [ ] Screenshot: EC2 instance running, showing its public IPv4 / Elastic IP
- [ ] Screenshot: security group inbound rules (22 from your IP, 5555)
- [ ] Screenshot: `systemctl status tcp-chat` and `journalctl -u tcp-chat` showing two users joining
- [ ] Screenshot or video: two (or more) clients chatting at the same time, connected to the public IP
- [ ] Public connection details written in the report: `<PUBLIC_IP>:5555`

## Security notes

- No API keys, passwords or credentials exist in this repository; `.gitignore` excludes `*.pem`, `.env` and keys.
- Traffic is **not encrypted** (plain TCP) and there are no passwords - fine for a coursework demo, not for sensitive data. A production version would wrap the socket in TLS (`ssl` module).
