"""
lechange_p2p.py — RTSP 长连接版

核心改动：
  每个摄像头启动一个 ffmpeg 常驻进程，保持 RTSP 长连接。
  ffmpeg 每隔 GRAB_INTERVAL 秒输出一帧 JPEG 到 stdout pipe。
  后台线程持续读取，保留最新帧在内存中。
  capture_frame() 调用时直接从内存取帧，零延迟。

  如果 ffmpeg 进程崩溃/断连，自动重启（带退避）。

取帧模式：
  - mode=1 快反模式：返回内存中最新单帧
  - mode=3 深度模式：返回最近3帧横向拼图

内存策略（适配4G服务器）：
  - 使用子码流（subtype=1），分辨率较低，带宽占用小
  - 缓冲区最大 3 帧/摄像头，峰值内存 < 5MB
  - 拼图在内存中完成，不写磁盘
"""

import cv2
import base64
import logging
import threading
import subprocess
import os
import time
import signal
from collections import deque
from typing import Optional

import numpy as np

from config import RTSP_MAP

logger = logging.getLogger(__name__)

# ============================================================
# 摄像头 RTSP 配置
# ============================================================
# RTSP_MAP is loaded from the RTSP_MAP_JSON environment variable.
# Keep real camera URLs out of source control.

# ffmpeg 每隔多少秒输出一帧（与 POLL_INTERVAL_ACTIVE 对齐）
GRAB_INTERVAL = 2

# 帧缓冲区大小（用于深度模式拼图）
_BUFFER_SIZE = 3

# 单帧缩放尺寸
FRAME_WIDTH = 640
FRAME_HEIGHT = 360

# ============================================================
# 流管理器：每个摄像头一个常驻 ffmpeg + 读帧线程
# ============================================================

class _StreamGrabber:
    """
    管理单个摄像头的 ffmpeg 长连接进程。

    ffmpeg 命令说明：
      -use_wallclock_as_timestamps 1  → 避免时间戳不连续导致卡死
      -fps_mode vfr + -r 0.5         → 每2秒输出1帧（1/GRAB_INTERVAL fps）
      -f image2pipe -vcodec mjpeg     → 持续输出 JPEG 到 stdout
    """

    def __init__(self, device_id: str, rtsp_url: str):
        self.device_id = device_id
        self.rtsp_url = rtsp_url

        self._process: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._running = False

        # 最新帧（JPEG bytes）
        self._latest_frame: Optional[bytes] = None
        self._latest_time: float = 0

        # 滑动窗口缓冲区（深度模式用）
        self._frame_buffer: deque = deque(maxlen=_BUFFER_SIZE)

        # 重启退避
        self._restart_count = 0
        self._max_backoff = 30

    def start(self):
        """启动 ffmpeg 进程和读帧线程"""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"grabber-{self.device_id}",
            daemon=True
        )
        self._thread.start()
        logger.info(f"[{self.device_id}] 流管理器已启动")

    def stop(self):
        """停止 ffmpeg 和读帧线程"""
        self._running = False
        self._kill_ffmpeg()
        if self._thread:
            self._thread.join(timeout=5)
        logger.info(f"[{self.device_id}] 流管理器已停止")

    def get_latest_frame(self) -> Optional[bytes]:
        """获取最新一帧（mode=1 用）"""
        with self._lock:
            return self._latest_frame

    def get_buffered_frames(self) -> list[bytes]:
        """获取缓冲区所有帧（mode=3 用）"""
        with self._lock:
            return list(self._frame_buffer)

    def is_alive(self) -> bool:
        return self._running and self._latest_frame is not None

    def frame_age(self) -> float:
        """最新帧的年龄（秒）"""
        if self._latest_time == 0:
            return float('inf')
        return time.time() - self._latest_time

    # ---------- 内部方法 ----------

    def _build_cmd(self) -> list[str]:
        """
        构建 ffmpeg 命令。
        关键：用 -r 输出帧率控制，每 GRAB_INTERVAL 秒出1帧。
        """
        output_fps = 1.0 / GRAB_INTERVAL  # 0.5 fps = 每2秒1帧

        return [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "warning",
            "-rtsp_transport", "tcp",
            "-use_wallclock_as_timestamps", "1",
            "-i", self.rtsp_url,
            "-vf", f"scale={FRAME_WIDTH}:{FRAME_HEIGHT},fps={output_fps}",
            "-q:v", "5",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-"
        ]

    def _run_loop(self):
        """主循环：启动 ffmpeg，读帧，崩溃后自动重启"""
        while self._running:
            try:
                self._start_ffmpeg()
                self._read_frames()
            except Exception as e:
                logger.error(f"[{self.device_id}] 流异常: {e}")
            finally:
                self._kill_ffmpeg()

            if not self._running:
                break

            # 退避重启
            self._restart_count += 1
            backoff = min(2 ** self._restart_count, self._max_backoff)
            logger.warning(f"[{self.device_id}] ffmpeg 退出，{backoff}s 后重启 (第{self._restart_count}次)")
            time.sleep(backoff)

    def _start_ffmpeg(self):
        """启动 ffmpeg 子进程"""
        cmd = self._build_cmd()
        logger.info(f"[{self.device_id}] 启动 ffmpeg: {' '.join(cmd[:6])}...")

        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=1024 * 1024  # 1MB 缓冲
        )

    def _read_frames(self):
        """
        从 ffmpeg stdout 持续读取 JPEG 帧。

        JPEG 格式：以 FFD8 开头，FFD9 结尾。
        我们按这个标记切分连续的 JPEG 流。
        """
        JPEG_START = b'\xff\xd8'
        JPEG_END = b'\xff\xd9'

        buf = b''
        proc = self._process

        while self._running and proc.poll() is None:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk

            # 查找完整的 JPEG 帧
            while True:
                start = buf.find(JPEG_START)
                if start == -1:
                    buf = b''  # 没有帧头，丢弃
                    break

                end = buf.find(JPEG_END, start + 2)
                if end == -1:
                    # 帧尾还没到，保留从帧头开始的数据
                    buf = buf[start:]
                    break

                # 提取完整 JPEG（包含 FFD9 的2字节）
                frame_data = buf[start:end + 2]
                buf = buf[end + 2:]

                # 验证帧有效性
                if len(frame_data) > 1000:
                    with self._lock:
                        self._latest_frame = frame_data
                        self._latest_time = time.time()
                        self._frame_buffer.append(frame_data)

                    # 连接成功，重置退避计数
                    self._restart_count = 0

        # ffmpeg 退出，读 stderr 查原因
        if proc.poll() is not None:
            stderr = b''
            try:
                stderr = proc.stderr.read(500)
            except Exception:
                pass
            rc = proc.returncode
            if rc != 0:
                logger.warning(f"[{self.device_id}] ffmpeg 退出 rc={rc}: {stderr.decode(errors='ignore')[:300]}")

    def _kill_ffmpeg(self):
        """安全终止 ffmpeg 进程"""
        proc = self._process
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass
        self._process = None


# ============================================================
# 全局流管理
# ============================================================

_grabbers: dict[str, _StreamGrabber] = {}
_init_lock = threading.Lock()
_initialized = False


def _ensure_grabber(device_id: str) -> _StreamGrabber:
    """确保指定摄像头的流管理器已启动"""
    with _init_lock:
        if device_id not in _grabbers:
            rtsp_url = RTSP_MAP.get(device_id)
            if not rtsp_url:
                raise ValueError(f"设备 {device_id} 未在 RTSP_MAP 中配置")
            grabber = _StreamGrabber(device_id, rtsp_url)
            grabber.start()
            _grabbers[device_id] = grabber
        return _grabbers[device_id]


def _init_all_grabbers():
    """启动所有已配置摄像头的流管理器"""
    global _initialized
    with _init_lock:
        if _initialized:
            return
        for device_id in RTSP_MAP:
            if device_id not in _grabbers:
                grabber = _StreamGrabber(device_id, RTSP_MAP[device_id])
                grabber.start()
                _grabbers[device_id] = grabber
        _initialized = True
        logger.info(f"已启动 {len(_grabbers)} 个摄像头流管理器")


def shutdown_all():
    """关闭所有流管理器（进程退出时调用）"""
    for device_id, grabber in _grabbers.items():
        grabber.stop()
    _grabbers.clear()
    logger.info("所有流管理器已关闭")


# ============================================================
# 多帧横向拼图（深度模式用）
# ============================================================

def _stitch_frames(frames: list[bytes]) -> bytes:
    """
    将多帧横向拼接为一张时间轴图。
    每帧已缩放至 FRAME_WIDTH x FRAME_HEIGHT。
    """
    imgs = []
    for fb in frames:
        arr = np.frombuffer(fb, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            img = cv2.resize(img, (FRAME_WIDTH, FRAME_HEIGHT))
            imgs.append(img)

    if not imgs:
        raise RuntimeError("所有帧解码失败，无法拼图")

    total = len(imgs)
    for i, img in enumerate(imgs):
        label = f"T{i+1}/{total}"
        cv2.putText(img, label, (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(img, label, (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 1, cv2.LINE_AA)

    stitched = np.hstack(imgs)
    _, buf = cv2.imencode(".jpg", stitched, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return buf.tobytes()


# ============================================================
# 主入口（与原版接口完全兼容）
# ============================================================

def capture_frame(device_id: str, mode: int = 1) -> bytes:
    """
    抓取摄像头帧，返回 JPEG bytes。

    mode=1  快反模式：返回内存中最新单帧。
    mode=3  深度模式：返回最近3帧拼成的时间轴图。

    首次调用时自动启动 ffmpeg 长连接。后续调用直接从内存取帧。
    """
    grabber = _ensure_grabber(device_id)

    # 首次启动需要等待 ffmpeg 建立连接并收到第一帧
    # 最多等 30 秒（只有第一次会等）
    wait_start = time.time()
    while grabber.get_latest_frame() is None:
        if time.time() - wait_start > 30:
            raise RuntimeError(
                f"设备 {device_id} 等待首帧超时(30s)，请检查：\n"
                f"  1. 网络隧道或摄像头局域网是否在线\n"
                f"  2. 摄像头是否开机\n"
                f"  3. RTSP_MAP_JSON 中的 RTSP URL 是否正确"
            )
        time.sleep(0.5)

    # 检查帧是否太旧（超过60秒说明 ffmpeg 可能卡住了）
    age = grabber.frame_age()
    if age > 60:
        logger.warning(f"[{device_id}] 最新帧已过期 {age:.0f}s，可能流中断")

    if mode == 1:
        frame = grabber.get_latest_frame()
        if frame is None:
            raise RuntimeError(f"设备 {device_id} 取帧失败")
        return frame

    # 深度模式：取缓冲区帧拼图
    buffered = grabber.get_buffered_frames()

    if len(buffered) < _BUFFER_SIZE:
        logger.debug(f"[{device_id}] 深度模式缓冲 {len(buffered)}/{_BUFFER_SIZE}，返回单帧")
        frame = grabber.get_latest_frame()
        if frame is None:
            raise RuntimeError(f"设备 {device_id} 取帧失败")
        return frame

    logger.debug(f"[{device_id}] 深度模式，拼接 {len(buffered)} 帧")
    return _stitch_frames(buffered)


def frame_to_base64(frame_bytes: bytes) -> str:
    """与原版接口完全兼容"""
    return base64.b64encode(frame_bytes).decode("utf-8")


def get_access_token() -> Optional[str]:
    """保留避免 import 报错"""
    return None


# ============================================================
# 模块加载时自动启动所有流（poller import 时即生效）
# ============================================================
_init_all_grabbers()

import atexit
atexit.register(shutdown_all)


# ============================================================
# 命令行测试
# ============================================================

if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(levelname)s] %(message)s"
    )

    parser = argparse.ArgumentParser(description="RTSP长连接抓帧测试")
    parser.add_argument("device_id", nargs="?", default=next(iter(RTSP_MAP), "CAMERA_DEVICE_ID"))
    parser.add_argument("--mode", type=int, default=1, choices=[1, 3])
    parser.add_argument("--output", default="/tmp/test_frame.jpg")
    parser.add_argument("--loop", type=int, default=5, help="连续取帧次数")
    args = parser.parse_args()

    print(f"\n{'='*55}")
    print(f"  设备: {args.device_id}  模式: {'快反' if args.mode==1 else '深度拼图'}")
    print(f"  RTSP: {RTSP_MAP.get(args.device_id, '未配置')}")
    print(f"  等待首帧中...")
    print("="*55)

    for i in range(args.loop):
        try:
            t0 = time.time()
            frame = capture_frame(args.device_id, mode=args.mode)
            elapsed = time.time() - t0
            out = f"/tmp/frame_{i+1}.jpg"
            with open(out, "wb") as fw:
                fw.write(frame)
            print(f"  [{i+1}/{args.loop}] OK {len(frame):,} bytes  elapsed {elapsed:.3f}s -> {out}")
        except Exception as e:
            print(f"  [{i+1}/{args.loop}] ERROR {e}")

        if i < args.loop - 1:
            time.sleep(GRAB_INTERVAL)

    print(f"\n测试完成，关闭流...")
    shutdown_all()
