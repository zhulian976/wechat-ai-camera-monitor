import subprocess
import requests
import logging
from config import OPENCLAW_GATEWAY_TOKEN, OPENCLAW_GATEWAY_URL, WECHAT_CHANNELS, WECLAW_SEND_URL

logger = logging.getLogger(__name__)

def send_to_channel(channel_id: str, message: str) -> bool:
    """
    向指定微信频道推送消息。
    优先用 openclaw message send 命令，失败则走 Gateway HTTP 接口。
    """
    success = _send_via_cli(channel_id, message)
    if not success:
        logger.warning("CLI推送失败，尝试Gateway HTTP接口")
        success = _send_via_gateway(channel_id, message)
    return success

def _send_via_cli(channel_id: str, message: str) -> bool:
    """通过WeClaw HTTP接口推送"""
    try:
        import requests as req
        resp = req.post(
            WECLAW_SEND_URL,
            json={"to": channel_id, "text": message},
            timeout=10
        )
        if resp.status_code == 200:
            logger.info(f"WeClaw推送成功 → {channel_id}")
            return True
        else:
            logger.error(f"WeClaw推送失败: {resp.status_code} {resp.text}")
            return False
    except Exception as e:
        logger.error(f"WeClaw推送异常: {e}")
        return False

def _send_via_gateway(channel_id: str, message: str) -> bool:
    """通过Gateway HTTP接口推送"""
    try:
        headers = {
            "Authorization": f"Bearer {OPENCLAW_GATEWAY_TOKEN}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": "openclaw:main",
            "channel": channel_id,
            "messages": [{"role": "user", "content": f"[系统通知] {message}"}],
        }
        resp = requests.post(
            f"{OPENCLAW_GATEWAY_URL}/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=10
        )
        if resp.status_code == 200:
            logger.info(f"Gateway推送成功 → {channel_id}")
            return True
        else:
            logger.error(f"Gateway推送失败: {resp.status_code} {resp.text}")
            return False
    except Exception as e:
        logger.error(f"Gateway推送异常: {e}")
        return False

def notify_event_matched(channel_id: str, camera_name: str,
                          event_desc: str, reason: str,
                          snapshot_url: str = "") -> bool:
    """事件命中通知"""
    from datetime import datetime
    time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    msg = f"【监控提醒】\n摄像头：{camera_name}\n事件：{event_desc}\n时间：{time_str}\n详情：{reason}"
    if snapshot_url:
        msg += f"\n截图：{snapshot_url}"
    return send_to_channel(channel_id, msg)

def notify_camera_offline(channel_id: str, camera_name: str) -> bool:
    """摄像头掉线通知"""
    msg = f"【连接异常】{camera_name} 摄像头连续3次取帧失败，任务已暂停，5分钟后自动重试"
    return send_to_channel(channel_id, msg)

def notify_camera_recovered(channel_id: str, camera_name: str) -> bool:
    """摄像头恢复通知"""
    msg = f"【已恢复】{camera_name} 摄像头连接已恢复，继续监控"
    return send_to_channel(channel_id, msg)

def notify_task_timeout(channel_id: str, camera_name: str, event_desc: str) -> bool:
    """任务超时通知"""
    msg = f"【任务结束】{camera_name} 的监控任务「{event_desc}」已达8小时上限，自动结束"
    return send_to_channel(channel_id, msg)

def notify_task_created(channel_id: str, camera_name: str, event_desc: str, task_id: str) -> bool:
    """任务创建成功回复"""
    msg = f"【已开始监控】{camera_name}\n监控内容：{event_desc}\n任务ID：{task_id}\n检测到事件后立即通知你，最长持续8小时"
    return send_to_channel(channel_id, msg)

def notify_task_stopped(channel_id: str, camera_name: str) -> bool:
    """任务停止回复"""
    msg = f"【已停止】{camera_name} 的监控任务已取消"
    return send_to_channel(channel_id, msg)
