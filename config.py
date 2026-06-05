"""Application configuration loaded from environment variables.

This file intentionally contains no secrets. Copy `.env.example` to `.env`
in production and export those values before starting the services.
"""

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _getenv(name: str, default: str = "") -> str:
    return os.getenv(name, default)


def _getint(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _getfloat(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _getjson(name: str, default):
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Environment variable {name} must be valid JSON") from exc


# ---------- LeChange / RTSP ----------
LECHANGE_APP_ID = _getenv("LECHANGE_APP_ID")
LECHANGE_APP_SECRET = _getenv("LECHANGE_APP_SECRET")
LECHANGE_BASE_URL = _getenv("LECHANGE_BASE_URL", "https://openapi.lechange.cn/openapi")

# Map camera device_id to RTSP URL. Example:
# {"CAMERA_DEVICE_ID":"rtsp://camera-host.example.local:554/cam/realmonitor?channel=1&subtype=1"}
RTSP_MAP = _getjson("RTSP_MAP_JSON", {})

# ---------- OpenRouter / Gemini ----------
OPENROUTER_API_KEY = _getenv("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = _getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
OPENROUTER_MODEL = _getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash")

# ---------- OpenClaw / WeChat ----------
OPENCLAW_GATEWAY_TOKEN = _getenv("OPENCLAW_GATEWAY_TOKEN")
OPENCLAW_GATEWAY_URL = _getenv("OPENCLAW_GATEWAY_URL", "http://localhost:18789")
WECLAW_SEND_URL = _getenv("WECLAW_SEND_URL", "http://127.0.0.1:18011/api/send")

# JSON object: {"channel_id":"display_name"}
WECHAT_CHANNELS = _getjson("WECHAT_CHANNELS_JSON", {})

# ---------- Tencent Cloud COS ----------
COS_SECRET_ID = _getenv("COS_SECRET_ID")
COS_SECRET_KEY = _getenv("COS_SECRET_KEY")
COS_REGION = _getenv("COS_REGION", "ap-guangzhou")
COS_BUCKET = _getenv("COS_BUCKET")
COS_DOMAIN = _getenv("COS_DOMAIN")

# ---------- Paths ----------
CAMERAS_CONFIG_PATH = _getenv("CAMERAS_CONFIG_PATH", str(BASE_DIR / "cameras.json"))
DB_PATH = _getenv("DB_PATH", str(BASE_DIR / "tasks.db"))
LOG_DIR = _getenv("LOG_DIR", str(BASE_DIR / "logs"))
LOG_KEEP_DAYS = _getint("LOG_KEEP_DAYS", 7)

# ---------- Task runtime ----------
TASK_MAX_HOURS = _getint("TASK_MAX_HOURS", 8)
POLL_INTERVAL_ACTIVE = _getint("POLL_INTERVAL_ACTIVE", 2)
POLL_INTERVAL_IDLE = _getint("POLL_INTERVAL_IDLE", 60)
MAX_CONCURRENT_TASKS = _getint("MAX_CONCURRENT_TASKS", 4)
OFFLINE_RETRY_MINUTES = _getint("OFFLINE_RETRY_MINUTES", 5)
OFFLINE_MAX_RETRIES = _getint("OFFLINE_MAX_RETRIES", 3)
FORCE_SEND_MINUTES = _getint("FORCE_SEND_MINUTES", 5)

# ---------- Motion detection ----------
MOTION_THRESHOLD_SLOW = _getfloat("MOTION_THRESHOLD_SLOW", 0.005)
MOTION_THRESHOLD_FAST = _getfloat("MOTION_THRESHOLD_FAST", 0.008)
NIGHT_THRESHOLD_MULTIPLIER = _getfloat("NIGHT_THRESHOLD_MULTIPLIER", 1.5)
DAYTIME_START = _getint("DAYTIME_START", 6)
DAYTIME_END = _getint("DAYTIME_END", 20)
