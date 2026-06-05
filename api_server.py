import json
import logging
from flask import Flask, request, jsonify
from datetime import datetime
from database import (
    init_db, create_task, get_user_tasks,
    stop_task_by_camera, stop_all_user_tasks
)
import threading
from notifier import (
    notify_task_created, notify_task_stopped, send_to_channel
)
from config import (
    CAMERAS_CONFIG_PATH, WECHAT_CHANNELS,
    MOTION_THRESHOLD_SLOW, MOTION_THRESHOLD_FAST
)

app = Flask(__name__)
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

DEFAULT_CHANNEL = next(iter(WECHAT_CHANNELS), "")

def resolve_channel_id(requested_id: str) -> str:
    for header in ["X-Sender", "X-Channel", "X-User", "X-Wechat-Id"]:
        val = request.headers.get(header, "").strip()
        if val:
            logger.info(f"channel_id 来自 header {header}: {val}")
            return val
    if requested_id and requested_id in WECHAT_CHANNELS:
        return requested_id
    logger.warning(f"channel_id={requested_id!r} 无效，兜底使用: {DEFAULT_CHANNEL}")
    return DEFAULT_CHANNEL

def load_cameras():
    with open(CAMERAS_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["cameras"]

def classify_event(event_desc):
    slow_keywords = ["产仔","产崽","分娩","生产","下崽","产羔","产犊","异常躺卧","难产"]
    fast_keywords = ["人","入侵","闯入","车辆","进入","出现","门开","打开","破坏"]
    is_slow = any(k in event_desc for k in slow_keywords)
    event_type = "slow" if is_slow else "fast"
    frame_count = 3 if is_slow else 2
    threshold = MOTION_THRESHOLD_SLOW if is_slow else MOTION_THRESHOLD_FAST
    from gemini import build_prompt, refine_prompt
    base_prompt = build_prompt(event_desc, event_type)
    gemini_prompt = refine_prompt(base_prompt, event_desc)
    return event_type, frame_count, threshold, gemini_prompt

def do_create(channel_id, camera_id, event_desc, custom_prompt=""):
    camera_id = camera_id.strip().upper()
    cameras = load_cameras()
    
    # 如果传入的是名称而非ID，尝试查找对应的ID
    if camera_id not in cameras:
        for cid, cam in cameras.items():
            if cam.get("name") == camera_id or cam.get("location") == camera_id:
                camera_id = cid
                break
    if camera_id not in cameras:
        cam_list = "、".join(cameras.keys())
        return jsonify({"error": f"摄像头{camera_id}不存在，可用：{cam_list}"}), 400
    user_id = WECHAT_CHANNELS.get(channel_id, channel_id)
    event_type, frame_count, threshold, gemini_prompt = classify_event(event_desc)
    if custom_prompt:
        from gemini import refine_prompt
        gemini_prompt = refine_prompt(custom_prompt, event_desc)
    cam = cameras[camera_id]
    task_id = create_task(
        channel_id=channel_id, user_id=user_id,
        camera_id=camera_id, event_desc=event_desc,
        event_type=event_type, gemini_prompt=gemini_prompt,
        frame_count=frame_count, threshold=threshold
    )
    notify_task_created(channel_id, cam["name"], event_desc, task_id)
    import socket as _sock
    _s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
    _s.sendto(b"wake", ("127.0.0.1", 15432))
    _s.close()
    logger.info(f"任务创建[{task_id}] 频道:{channel_id} 摄像头:{camera_id} 事件:{event_desc}")
    return jsonify({"task_id": task_id, "camera": cam["name"], "event_desc": event_desc})

def do_stop(channel_id, camera_id, stop_all):
    cameras = load_cameras()
    if stop_all:
        stop_all_user_tasks(channel_id)
        send_to_channel(channel_id, "【已停止】所有监控任务已取消")
        return jsonify({"stopped": "all"})
    camera_id = camera_id.upper()
    if not camera_id:
        return jsonify({"error": "缺少camera_id"}), 400
    stopped = stop_task_by_camera(channel_id, camera_id)
    cam_name = cameras.get(camera_id, {}).get("name", camera_id)
    if stopped:
        notify_task_stopped(channel_id, cam_name)
    else:
        send_to_channel(channel_id, f"{cam_name}当前没有运行中的任务")
    return jsonify({"stopped_tasks": stopped})

def do_list(channel_id):
    tasks = get_user_tasks(channel_id)
    cameras = load_cameras()
    if not tasks:
        send_to_channel(channel_id, "当前没有运行中的监控任务")
        return jsonify({"tasks": []})
    lines = ["【当前监控任务】"]
    for t in tasks:
        cam_name = cameras.get(t["camera_id"], {}).get("name", t["camera_id"])
        lines.append(f"• {cam_name}：{t['event_desc']}（任务ID：{t['task_id']}）")
    send_to_channel(channel_id, "\n".join(lines))
    return jsonify({"tasks": tasks})

@app.route("/task/create", methods=["POST"])
def api_create_task():
    d = request.json or {}
    logger.info(f"create_task headers: {dict(request.headers)}")
    logger.info(f"create_task body: {d}")
    channel_id = resolve_channel_id(d.get("channel_id", ""))
    return do_create(channel_id, d.get("camera_id",""), d.get("event_desc",""), d.get("custom_prompt",""))

@app.route("/task/stop", methods=["POST"])
def api_stop_task():
    d = request.json or {}
    channel_id = resolve_channel_id(d.get("channel_id", ""))
    return do_stop(channel_id, d.get("camera_id",""), d.get("stop_all", False))

@app.route("/task/list", methods=["GET","POST"])
def api_list_tasks():
    d = request.json or request.args
    channel_id = resolve_channel_id(d.get("channel_id", ""))
    return do_list(channel_id)

@app.route("/camera/list", methods=["GET"])
def api_camera_list():
    cameras = load_cameras()
    return jsonify({"cameras": {k: {"name": v["name"], "location": v["location"]} for k, v in cameras.items()}})

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "time": datetime.now().isoformat()})

@app.route("/mcp", methods=["GET"])
def mcp_manifest():
    return jsonify({
        "schema_version": "v1",
        "name": "monitor",
        "description": "摄像头监控系统工具",
        "tools": [
            {
                "name": "create_task",
                "description": "创建摄像头监控任务。用户说监控/盯着/看着/告诉我等意图时调用。",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {"type": "string", "description": "当前用户的频道ID"},
                        "camera_id":  {"type": "string", "description": "摄像头编号如A或B"},
                        "event_desc": {"type": "string", "description": "要监控的事件描述"}
                    },
                    "required": ["channel_id", "camera_id", "event_desc"]
                }
            },
            {
                "name": "stop_task",
                "description": "停止摄像头监控任务。用户说停止/取消/不用了时调用。",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {"type": "string", "description": "当前用户的频道ID"},
                        "camera_id":  {"type": "string", "description": "要停止的摄像头编号"},
                        "stop_all":   {"type": "boolean", "description": "是否停止所有任务"}
                    },
                    "required": ["channel_id"]
                }
            },
            {
                "name": "list_tasks",
                "description": "查询当前运行中的监控任务列表。",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {"type": "string", "description": "当前用户的频道ID"}
                    },
                    "required": ["channel_id"]
                }
            },
            {
                "name": "camera_list",
                "description": "查询系统中所有可用摄像头。",
                "input_schema": {"type": "object", "properties": {}}
            }
        ]
    })

@app.route("/mcp/call", methods=["POST"])
def mcp_call():
    data = request.json or {}
    tool = data.get("name","")
    params = data.get("input", {})
    logger.info(f"mcp_call tool={tool} headers={dict(request.headers)} params={params}")
    if tool == "create_task":
        channel_id = resolve_channel_id(params.get("channel_id",""))
        return do_create(channel_id, params.get("camera_id",""), params.get("event_desc",""), params.get("custom_prompt",""))
    elif tool == "stop_task":
        channel_id = resolve_channel_id(params.get("channel_id",""))
        return do_stop(channel_id, params.get("camera_id",""), params.get("stop_all", False))
    elif tool == "list_tasks":
        channel_id = resolve_channel_id(params.get("channel_id",""))
        return do_list(channel_id)
    elif tool == "camera_list":
        return api_camera_list()
    else:
        return jsonify({"error": f"未知工具:{tool}"}), 400

if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=5000, debug=False)
