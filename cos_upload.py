import logging
from datetime import datetime
from config import (
    COS_SECRET_ID, COS_SECRET_KEY,
    COS_REGION, COS_BUCKET, COS_DOMAIN
)

logger = logging.getLogger(__name__)

# ========== 优化: COS Client 单例，避免每次创建 ==========
_cos_client = None

def _get_cos_client():
    global _cos_client
    if _cos_client is None:
        from qcloud_cos import CosConfig, CosS3Client
        config = CosConfig(
            Region=COS_REGION,
            SecretId=COS_SECRET_ID,
            SecretKey=COS_SECRET_KEY,
        )
        _cos_client = CosS3Client(config)
        logger.info("COS Client 初始化完成（单例复用）")
    return _cos_client


def upload_snapshot(image_bytes: bytes, camera_id: str, task_id: str) -> str:
    """
    上传截图到腾讯云COS，返回可访问的URL。
    """
    try:
        client = _get_cos_client()

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        key = f"monitor/{camera_id}/{task_id}_{timestamp}.jpg"

        client.put_object(
            Bucket=COS_BUCKET,
            Body=image_bytes,
            Key=key,
            ContentType="image/jpeg",
        )

        if COS_DOMAIN:
            url = f"https://{COS_DOMAIN}/{key}"
        else:
            url = f"https://{COS_BUCKET}.cos.{COS_REGION}.myqcloud.com/{key}"

        logger.info(f"截图已上传COS: {url}")
        return url

    except ImportError:
        logger.warning("cos-python-sdk-v5 未安装，跳过截图上传")
        return ""
    except Exception as e:
        logger.error(f"COS上传失败: {e}")
        return ""
