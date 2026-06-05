# WeChat AI Camera Monitor

A task-driven camera monitoring system that lets users create natural-language surveillance tasks from WeChat through OpenClaw. The backend pulls RTSP frames, filters low-value frames with OpenCV motion detection, asks a multimodal LLM to verify target events, and pushes matched alerts back to the originating WeChat channel.

This repository is a sanitized portfolio version. Real camera URLs, device IDs, WeChat channel IDs, API keys, databases, and logs are intentionally excluded.

## What It Does

- Creates monitoring tasks from natural language, such as "watch camera A and tell me if someone enters".
- Supports task lifecycle APIs: create, stop, list, and camera discovery.
- Maintains persistent RTSP frame grabbers with `ffmpeg` for low-latency frame capture.
- Uses OpenCV frame differencing and CLAHE enhancement to reduce unnecessary LLM calls.
- Sends one or multiple frames to a vision-capable model through OpenRouter/Gemini.
- Uploads matched snapshots to Tencent Cloud COS and sends WeChat notifications through OpenClaw/WeClaw.
- Keeps tasks in SQLite with timeout, offline retry, and automatic completion behavior.

## Architecture

```text
WeChat user
  -> OpenClaw tool call
  -> Flask API (:5000)
  -> SQLite task store
  -> Poller scheduler
  -> RTSP camera via ffmpeg
  -> OpenCV motion gate
  -> Gemini/OpenRouter vision check
  -> COS snapshot upload
  -> OpenClaw/WeClaw notification
  -> WeChat user
```

## Tech Stack

- Python, Flask, SQLite, APScheduler
- OpenCV and NumPy for frame preprocessing and motion detection
- `ffmpeg` RTSP long-connection frame capture
- OpenRouter/Gemini multimodal recognition
- Tencent Cloud COS object storage
- OpenClaw/WeClaw WeChat message bridge

## Core Files

| File | Purpose |
| --- | --- |
| `api_server.py` | Flask API and OpenClaw-compatible tool endpoints |
| `poller.py` | Scheduled task processor with active/idle polling intervals |
| `lechange_p2p.py` | RTSP frame grabber backed by long-running `ffmpeg` processes |
| `vision.py` | Motion detection, duplicate-frame filtering, image enhancement |
| `gemini.py` | Prompt generation and multimodal recognition request handling |
| `notifier.py` | WeChat/OpenClaw notification delivery |
| `database.py` | SQLite schema and task state operations |
| `config.py` | Environment-based configuration with no hardcoded secrets |
| `openclaw_system_prompt.txt` | Example system prompt for the OpenClaw agent |
| `openclaw_tools_config.json` | Example OpenClaw tool configuration |

## API Overview

```bash
GET  /health
GET  /camera/list
POST /task/create
POST /task/stop
POST /task/list
GET  /mcp
POST /mcp/call
```

Example task creation:

```bash
curl -X POST http://127.0.0.1:5000/task/create \
  -H "Content-Type: application/json" \
  -d '{"channel_id":"demo-channel","camera_id":"A","event_desc":"person enters the barn"}'
```

## Local Setup

Requirements:

- Python 3.10+
- `ffmpeg`
- A reachable RTSP camera stream
- OpenRouter API key
- OpenClaw/WeClaw bridge if WeChat notification is needed

Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Configure secrets:

```bash
cp .env.example .env
# edit .env with real credentials and private RTSP URLs, including usernames or passwords if your cameras require them
```

Initialize database and start services:

```bash
set -a
source .env
set +a
python3 -c "from database import init_db; init_db()"
python3 api_server.py
```

In another terminal:

```bash
set -a
source .env
set +a
python3 poller.py
```

For server deployment with `screen`:

```bash
bash deploy.sh
```

## Configuration Notes

`RTSP_MAP_JSON` maps camera `device_id` values from `cameras.json` to private RTSP URLs, including usernames or passwords if your cameras require them:

```json
{"CAMERA_DEVICE_ID":"rtsp://camera-host.example.local:554/cam/realmonitor?channel=1&subtype=1"}
```

`WECHAT_CHANNELS_JSON` maps OpenClaw/WeChat channel IDs to display names:

```json
{"your_channel_id@im.wechat":"User A"}
```

Do not commit `.env`, logs, SQLite databases, real camera IDs, or RTSP URLs.

## Portfolio Highlights

- Built an event-driven monitoring workflow that turns chat commands into autonomous camera tasks.
- Reduced LLM cost and latency with local frame gating before multimodal recognition.
- Designed a resilient poller with active/idle intervals, offline retry, timeouts, and async notifications.
- Integrated RTSP, OpenCV, multimodal AI, object storage, and WeChat delivery into one deployable system.
- Refactored production credentials into environment variables for safe open-source publication.

## Security

This repository contains only sample configuration. Before publishing or sharing:

- Rotate any credentials that were ever hardcoded in local production files.
- Verify `.env`, `*.db`, `logs/`, backups, and `__pycache__/` are not tracked.
- Keep private network addresses and camera passwords out of source control.
