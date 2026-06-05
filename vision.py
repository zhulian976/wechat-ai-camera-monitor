import cv2
import hashlib
import numpy as np
import logging
from datetime import datetime
from config import (
    MOTION_THRESHOLD_SLOW, MOTION_THRESHOLD_FAST,
    NIGHT_THRESHOLD_MULTIPLIER, DAYTIME_START, DAYTIME_END
)

logger = logging.getLogger(__name__)

# 每个摄像头保存上一帧，用于移动侦测对比
_prev_frames = {}
_prev_hashes = {}

def _is_daytime() -> bool:
    hour = datetime.now().hour
    return DAYTIME_START <= hour < DAYTIME_END

def _get_threshold(event_type: str, base_threshold: float) -> float:
    """根据白天/夜间调整阈值"""
    if not _is_daytime():
        return base_threshold * NIGHT_THRESHOLD_MULTIPLIER
    return base_threshold

def decode_frame(frame_bytes: bytes) -> np.ndarray:
    """bytes解码为OpenCV图像"""
    arr = np.frombuffer(frame_bytes, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img

def enhance_frame(img: np.ndarray) -> np.ndarray:
    """
    CLAHE对比度增强，改善夜间/昏暗画面。
    夜间自动加强，白天轻度处理。
    """
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)

    clip_limit = 2.0 if _is_daytime() else 3.5
    clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l)

    merged = cv2.merge([l_enhanced, a, b])
    result = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
    return result

def motion_detected(camera_id: str, frame_bytes: bytes, threshold: float) -> tuple[bool, np.ndarray]:
    """
    移动侦测：对比当前帧与上一帧。
    返回 (是否检测到移动, 增强后的图像)
    """
    img = decode_frame(frame_bytes)
    if img is None:
        logger.warning(f"摄像头 {camera_id} 图像解码失败")
        return True, None  # 解码失败时放行，让Gemini判断

    enhanced = enhance_frame(img)

    # 重复帧检测
    frame_hash = hashlib.md5(frame_bytes).hexdigest()
    if _prev_hashes.get(camera_id) == frame_hash:
        logger.debug(f"摄像头 {camera_id} 重复帧，跳过")
        return False, None
    _prev_hashes[camera_id] = frame_hash

    # 第一帧，直接放行并保存
    if camera_id not in _prev_frames:
        _prev_frames[camera_id] = cv2.cvtColor(enhanced, cv2.COLOR_BGR2GRAY)
        logger.debug(f"摄像头 {camera_id} 首帧，直接放行")
        return True, enhanced

    prev_gray = _prev_frames[camera_id]
    curr_gray = cv2.cvtColor(enhanced, cv2.COLOR_BGR2GRAY)

    # 高斯模糊降噪
    prev_blur = cv2.GaussianBlur(prev_gray, (21, 21), 0)
    curr_blur = cv2.GaussianBlur(curr_gray, (21, 21), 0)

    # 像素差分
    diff = cv2.absdiff(prev_blur, curr_blur)
    _, thresh = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)

    # 计算变化面积占比
    changed_pixels = np.count_nonzero(thresh)
    total_pixels = thresh.shape[0] * thresh.shape[1]
    change_ratio = changed_pixels / total_pixels

    # 更新上一帧
    _prev_frames[camera_id] = curr_gray

    adjusted_threshold = _get_threshold("", threshold)
    detected = change_ratio >= adjusted_threshold

    logger.debug(
        f"摄像头 {camera_id} 变化比例: {change_ratio:.4f} "
        f"阈值: {adjusted_threshold:.4f} "
        f"{'触发' if detected else '跳过'}"
    )
    return detected, enhanced

def frame_to_bytes(img: np.ndarray, quality: int = 85) -> bytes:
    """OpenCV图像重新编码为jpg bytes"""
    _, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes()
