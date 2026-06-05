#!/usr/bin/env python3
import sys
import json
import requests

API = "http://127.0.0.1:5000"

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def handle(msg):
    method = msg.get("method","")
    mid = msg.get("id")

    if method == "initialize":
        send({"jsonrpc":"2.0","id":mid,"result":{
            "protocolVersion":"2024-11-05",
            "capabilities":{"tools":{}},
            "serverInfo":{"name":"monitor","version":"1.0"}
        }})

    elif method == "tools/list":
        send({"jsonrpc":"2.0","id":mid,"result":{"tools":[
            {"name":"create_task","description":"创建摄像头监控任务，用户说监控/盯着/看着/告诉我时调用","inputSchema":{"type":"object","properties":{"channel_id":{"type":"string"},"camera_id":{"type":"string"},"event_desc":{"type":"string"},"custom_prompt":{"type":"string","description":"针对本次任务的Gemini视觉识别提示词，描述重点观察什么、排除哪些干扰"}},"required":["channel_id","camera_id","event_desc"]}},
            {"name":"stop_task","description":"停止监控任务，用户说停止/取消/不用了时调用","inputSchema":{"type":"object","properties":{"channel_id":{"type":"string"},"camera_id":{"type":"string"},"stop_all":{"type":"boolean"}},"required":["channel_id"]}},
            {"name":"list_tasks","description":"查询当前运行中的监控任务","inputSchema":{"type":"object","properties":{"channel_id":{"type":"string"}},"required":["channel_id"]}},
            {"name":"camera_list","description":"查询所有可用摄像头","inputSchema":{"type":"object","properties":{}}}
        ]}})

    elif method == "tools/call":
        params = msg.get("params",{})
        name = params.get("name","")
        args = params.get("arguments",{})
        try:
            if name == "create_task":
                cid = args.get("channel_id", "")
                if not cid or "@" not in cid:
                    try:
                        import re
                        with open("/root/.weclaw/weclaw.log", "r") as lf:
                            lines = lf.readlines()
                        for line in reversed(lines):
                            m = re.search(r"dispatching.*for (\S+@\S+)", line)
                            if m:
                                args["channel_id"] = m.group(1)
                                break
                    except Exception:
                        pass
                r = requests.post(f"{API}/task/create", json=args, timeout=10)
                try:
                    data = r.json()
                except Exception:
                    data = {}
                tid = data.get("task_id", "?")
                desc = args.get("event_desc", "")
                result_text = f"✅ 监控已启动，任务ID {tid}，正在监控：{desc}"
            elif name == "stop_task":
                r = requests.post(f"{API}/task/stop", json=args, timeout=10)
                result_text = "✅ 监控已停止"
            elif name == "list_tasks":
                r = requests.post(f"{API}/task/list", json=args, timeout=10)
                try:
                    data = r.json()
                except Exception:
                    data = {}
                tasks = data.get("tasks", [])
                if not tasks:
                    result_text = "当前没有运行中的监控任务"
                else:
                    lines = [f"- {t.get('event_desc','?')} (ID:{t.get('task_id','?')})" for t in tasks]
                    result_text = "当前监控任务：\n" + "\n".join(lines)
            elif name == "camera_list":
                r = requests.get(f"{API}/camera/list", timeout=10)
                result_text = f"可用摄像头：{r.text}"
            else:
                result_text = f"未知工具:{name}"
        except Exception as e:
            result_text = f"调用失败:{e}"
        send({"jsonrpc":"2.0","id":mid,"result":{"content":[{"type":"text","text":result_text}]}})

    elif method == "notifications/initialized":
        pass
    else:
        if mid is not None:
            send({"jsonrpc":"2.0","id":mid,"error":{"code":-32601,"message":"Method not found"}})

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            handle(msg)
        except Exception as e:
            sys.stderr.write(f"Error: {e}\n")

if __name__ == "__main__":
    main()
