"""
poller.py — 任务轮询主进程（已适配快反/深度双模式）

核心改动：
  1. 轮询间隔改为 2 秒（原30秒），有任务时高频触发
  2. capture_frame 透传 mode 参数（1=单帧快反，3=三帧拼图）
  3. 无任务时自动降频至 60 秒，节省资源和API费用
  4. 任务命中后自动结束，实现任务闭环
"""

import json
import logging
import time
import socket
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from apscheduler.schedulers.background import BackgroundScheduler

from config import (
    CAMERAS_CONFIG_PATH, TASK_MAX_HOURS,
    MAX_CONCURRENT_TASKS, OFFLINE_RETRY_MINUTES, OFFLINE_MAX_RETRIES,
    FORCE_SEND_MINUTES,
    POLL_INTERVAL_ACTIVE,    # 有任务时：2秒
    POLL_INTERVAL_IDLE,      # 无任务时：60秒
)
from database import (
    get_running_tasks, get_offline_tasks,
    update_task_status, update_task_checked
)
from lechange_p2p import capture_frame, frame_to_base64
from vision import motion_detected, frame_to_bytes
from gemini import recognize_frames
from cos_upload import upload_snapshot
from notifier import (
    notify_event_matched, notify_camera_offline,
    notify_camera_recovered, notify_task_timeout
)

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)
logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_TASKS)

# 每个任务缓存已抓取的帧（用于打包多帧）
_frame_buffer: dict[str, list] = {}

# 当前调度器实例（用于动态调整间隔）
_scheduler = None
_current_interval = None  # 追踪当前间隔，避免重复修改


def load_cameras() -> dict:
    with open(CAMERAS_CONFIG_PATH, "r", encoding="utf-8-sig") as f:
        return json.load(f)["cameras"]


def _is_timeout(created_at: str) -> bool:
    created = datetime.fromisoformat(created_at)
    return datetime.now() - created > timedelta(hours=TASK_MAX_HOURS)


def _should_force_send(last_forced: str) -> bool:
    if not last_forced:
        return True
    last = datetime.fromisoformat(last_forced)
    return datetime.now() - last > timedelta(minutes=FORCE_SEND_MINUTES)


def _should_retry_offline(task: dict) -> bool:
    if not task.get("last_retry"):
        return True
    last = datetime.fromisoformat(task["last_retry"])
    return datetime.now() - last > timedelta(minutes=OFFLINE_RETRY_MINUTES)


def wake_up():
    """任务创建时外部调用，立即切换到高频轮询"""
    _adjust_poll_interval(True)

def _adjust_poll_interval(has_tasks: bool):
    """动态调整轮询频率：有任务2秒，无任务60秒"""
    global _current_interval
    target = POLL_INTERVAL_ACTIVE if has_tasks else POLL_INTERVAL_IDLE

    if _current_interval == target:
        return  # 无需修改

    if _scheduler:
        _scheduler.reschedule_job(
            "main_poll",
            trigger="interval",
            seconds=target
        )
        _current_interval = target
        logger.info(f"轮询间隔调整为 {target}s（{'有任务-高频' if has_tasks else '无任务-低频'}）")


def process_task(task: dict, cameras: dict):
    task_id = task["task_id"]
    camera_id = task["camera_id"]
    channel_id = task["channel_id"]
    event_desc = task["event_desc"]
    event_type = task["event_type"]
    gemini_prompt = task["gemini_prompt"]
    frame_count = task["frame_count"]
    threshold = task["threshold"]
    fail_count = task.get("fail_count", 0)

    # 读取模式：1=快反单帧，3=深度拼图，默认1
    mode = task.get("mode", 1)

    cam = cameras.get(camera_id)
    if not cam:
        logger.error(f"任务 {task_id} 的摄像头 {camera_id} 在配置中不存在，跳过")
        return

    cam_name = cam["name"]
    device_id = cam["device_id"]

    # 1. 超时检查
    if _is_timeout(task["created_at"]):
        logger.info(f"任务 {task_id} 超时{TASK_MAX_HOURS}小时，自动结束")
        update_task_status(task_id, "timeout")
        notify_task_timeout(channel_id, cam_name, event_desc)
        return

    # 2. 取帧（透传 mode，lechange_p2p 负责单帧或拼图）
    try:
        frame_bytes = capture_frame(device_id, mode=mode)
        if fail_count > 0:
            update_task_checked(task_id, fail_count=0)
    except Exception as e:
        fail_count += 1
        logger.warning(f"任务 {task_id} 取帧失败 ({fail_count}/{OFFLINE_MAX_RETRIES}): {e}")
        update_task_checked(task_id, fail_count=fail_count)

        if fail_count >= OFFLINE_MAX_RETRIES:
            logger.error(f"任务 {task_id} 连续{OFFLINE_MAX_RETRIES}次失败，标记掉线")
            update_task_status(task_id, "offline")
            notify_camera_offline(channel_id, cam_name)
        return

    # 3. 移动侦测
    # mode=3 深度模式：拼图已包含时间轴，移动侦测只看最新帧，阈值适当放宽
    motion_threshold = threshold * 0.7 if mode == 3 else threshold
    detected, enhanced_img = motion_detected(camera_id, frame_bytes, motion_threshold)
    force_send = _should_force_send(task.get("last_forced"))

    if not detected and not force_send:
        logger.debug(f"任务 {task_id} [mode={mode}] 无移动，跳过本轮")
        update_task_checked(task_id)
        return

    if force_send:
        logger.debug(f"任务 {task_id} 触发{FORCE_SEND_MINUTES}分钟兜底强制发送")

    # 4. 帧缓存（mode=3时frame_bytes已是拼图，直接用；mode=1单帧走原逻辑）
    if task_id not in _frame_buffer:
        _frame_buffer[task_id] = []

    if mode == 3:
        # 深度模式：frame_bytes已是拼图，直接编码发给Gemini，不再二次缓存
        b64 = frame_to_base64(frame_bytes)
        frames_to_send = [b64]
        _frame_buffer[task_id] = []
    else:
        # 快反模式：走原有帧缓存逻辑
        if enhanced_img is not None:
            enhanced_bytes = frame_to_bytes(enhanced_img)
            b64 = base64.b64encode(enhanced_bytes).decode()
        else:
            b64 = frame_to_base64(frame_bytes)

        _frame_buffer[task_id].append(b64)

        if len(_frame_buffer[task_id]) < frame_count and not force_send:
            logger.debug(f"任务 {task_id} 帧缓存 {len(_frame_buffer[task_id])}/{frame_count}，等待凑帧")
            return

        frames_to_send = _frame_buffer[task_id][:frame_count]
        _frame_buffer[task_id] = []

    # 5. Gemini识别
    mode_label = "深度拼图" if mode == 3 else "快反单帧"
    logger.info(f"任务 {task_id} [{mode_label}] 发送 {len(frames_to_send)} 帧给Gemini识别")
    result = recognize_frames(frames_to_send, gemini_prompt, event_type)

    if force_send:
        update_task_checked(task_id, last_forced=True)
    else:
        update_task_checked(task_id)

    # 6. 判断结果 — 命中则任务闭环结束
    if result.get("matched"):
        confidence = result.get("confidence", 1.0)
        reason = result.get("reason", "")
        logger.info(f"任务 {task_id} 命中！置信度:{confidence} 原因:{reason}")

        # 先立即更新状态，不阻塞主循环
        update_task_status(task_id, "done")
        _frame_buffer.pop(task_id, None)
        logger.info(f"任务 {task_id} 已完成并关闭")

        # COS 上传 + 推送 异步执行，不阻塞轮询
        _snapshot_bytes = frame_to_bytes(enhanced_img) if enhanced_img is not None else None
        def _async_notify(sid=task_id, cid=camera_id, chid=channel_id,
                          cn=cam_name, ed=event_desc, r=reason, sb=_snapshot_bytes):
            try:
                snapshot_url = ""
                if sb is not None:
                    snapshot_url = upload_snapshot(sb, cid, sid)
                notify_event_matched(chid, cn, ed, r, snapshot_url)
                logger.info(f"任务 {sid} 异步推送完成")
            except Exception as ex:
                logger.error(f"任务 {sid} 异步推送失败: {ex}")

        executor.submit(_async_notify)
    else:
        logger.debug(f"任务 {task_id} 未命中：{result.get('reason')}")


def process_offline_tasks():
    """尝试恢复掉线的任务"""
    cameras = load_cameras()
    offline_tasks = get_offline_tasks()

    for task in offline_tasks:
        if not _should_retry_offline(task):
            continue

        task_id = task["task_id"]
        camera_id = task["camera_id"]
        channel_id = task["channel_id"]
        cam = cameras.get(camera_id, {})
        cam_name = cam.get("name", camera_id)
        device_id = cam.get("device_id", "")

        logger.info(f"尝试恢复掉线任务 {task_id} 摄像头:{camera_id}")
        try:
            capture_frame(device_id, mode=1)  # 用单帧测试连通性即可
            retry_count = task.get("retry_count", 0) + 1
            update_task_checked(task_id, retry_count=retry_count)
            notify_camera_recovered(channel_id, cam_name)
            logger.info(f"任务 {task_id} 摄像头恢复，继续监控")
        except Exception as e:
            logger.warning(f"任务 {task_id} 重连失败: {e}")
            update_task_checked(task_id, retry_count=task.get("retry_count", 0))


def poll_all_tasks():
    """主轮询函数"""
    cameras = load_cameras()
    running_tasks = get_running_tasks()
    has_tasks = bool(running_tasks)

    # 动态调整轮询频率
    _adjust_poll_interval(has_tasks)

    if not has_tasks:
        logger.debug("当前无运行中任务，低频待机")
    else:
        logger.info(f"轮询 {len(running_tasks)} 个任务")
        futures = []
        for task in running_tasks:
            f = executor.submit(process_task, task, cameras)
            futures.append(f)
        for f in futures:
            try:
                f.result(timeout=30)
            except Exception as e:
                import traceback
                logger.error(f"任务处理异常: {e}")
                logger.error(traceback.format_exc())

    process_offline_tasks()


def start_poller():
    global _scheduler, _current_interval

    from database import init_db
    init_db()

    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.add_job(
        poll_all_tasks,
        trigger="interval",
        seconds=POLL_INTERVAL_IDLE,   # 启动时先用低频，有任务后自动提速
        id="main_poll",
        max_instances=1,
        coalesce=True,
    )
    _current_interval = POLL_INTERVAL_IDLE
    _scheduler.start()

    def _udp_wakeup_listener():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 15432))
        logger.info("UDP唤醒监听启动 端口15432")
        while True:
            try:
                sock.recv(64)
                logger.info("收到唤醒信号，切换高频轮询")
                _adjust_poll_interval(True)
            except Exception:
                pass

    import threading
    threading.Thread(target=_udp_wakeup_listener, daemon=True).start()
    logger.info(f"轮询进程启动，初始间隔 {POLL_INTERVAL_IDLE}s，有任务时自动提速至 {POLL_INTERVAL_ACTIVE}s")

    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        _scheduler.shutdown()
        executor.shutdown(wait=False)
        logger.info("轮询进程已停止")


if __name__ == "__main__":
    start_poller()
