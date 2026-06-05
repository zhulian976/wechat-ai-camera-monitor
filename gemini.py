import logging
import json
import requests
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODEL

logger = logging.getLogger(__name__)

# ========== 复用 Session，避免每次 TLS 握手 ==========
_session = requests.Session()
_session.headers.update({
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
    "HTTP-Referer": "https://monitor-system",
    "X-Title": "Camera Monitor",
})

def build_prompt(event_desc: str, event_type: str) -> str:
    """
    根据事件描述生成本地基础提示词模板。
    注意：此函数仅生成基础模板，最终提示词由 refine_prompt() 经AI加工后使用。
    """
    # 场景1：人出现/有人经过/安防
    if any(k in event_desc for k in ["人", "闯入", "入侵", "安防", "防盗"]):
        return f"""你是专业监控分析助手。判断以下监控连续帧中是否发生了：【{event_desc}】
重点观察画面中是否出现完整人体结构（必须同时具备：头部+躯干，且双脚落地有明确立足点）。必须确认该人体在地面上产生了连贯的自主位移。
严格排除以下情况，出现任意一条直接返回matched=false：
1. 镜头前景出现竖向亮线、丝状光条、网状反光——这是蜘蛛网挂在镜头前的反光，不是人；
2. 画面中出现漂浮在空中、没有落地点的亮形或条状物；
3. 悬挂物（绳子、布条、塑料袋）随风摆动；
4. 仅有腿形或下半身轮廓，看不到头部；
5. 地面影子变化、光影闪烁、小型动物。
若无法确认完整头+躯干+落地，返回matched=false。
返回JSON：{{"matched": true或false, "confidence": 0到1之间的数字, "reason": "一句话说明原因"}}"""

    # 场景2：车辆
    if any(k in event_desc for k in ["车", "轿车", "货车", "三轮车", "车辆"]):
        return f"""你是专业监控分析助手。判断以下监控连续帧中是否发生了：【{event_desc}】
判断是否有机动车（轿车、货车、三轮车）整体进入或离开画面。请对比连续帧，确认车辆的轮胎位置或车身整体发生了空间位移。若车辆原本停在原地，仅因为光线扫过车身产生的反光，请返回matched=false。必须看到车辆轮廓的显著位置改变或新车辆完全驶入画面。
返回JSON：{{"matched": true或false, "confidence": 0到1之间的数字, "reason": "一句话说明原因"}}"""

    # 场景3：猪生产
    if any(k in event_desc for k in ["生产", "分娩", "产仔", "下崽", "猪"]):
        return f"""你是专业监控分析助手。判断以下监控连续帧中是否发生了：【{event_desc}】
这是猪场产房监控。请判断母猪是否正在分娩（生产）。关键观察点：1.母猪后腹部是否有频繁的剧烈起伏或抽动；2.母猪身后是否有体型极小的动态新生命（小猪）出现；3.是否有羊水流出或母猪尾部频繁摆动的迹象。排除项：仅母猪躺卧呼吸、正常翻身或保育员走动不计入。只有观察到分娩动作或新出生小猪时才判定为matched=true。
返回JSON：{{"matched": true或false, "confidence": 0到1之间的数字, "reason": "一句话说明原因"}}"""

    # 通用场景（无本地模板，由AI从零生成）
    return f"""你是专业监控分析助手。判断以下监控连续帧中是否发生了：【{event_desc}】
连续帧对比，注意区分真实目标事件和背景干扰（风吹、光线变化、无人操作的物体晃动）。
只有确认目标事件发生才返回matched=true。
返回JSON：{{"matched": true或false, "confidence": 0到1之间的数字, "reason": "一句话说明原因"}}"""


def refine_prompt(base_prompt: str, event_desc: str) -> str:
    """
    将本地基础提示词发给AI加工，使识别规则更严谨。
    原模板中所有排除条件必须原样保留，AI只能在此基础上补充。
    如果AI加工失败，降级返回原始base_prompt。
    """
    refine_instruction = f"""你是监控识别提示词优化专家。

以下是一段监控图像识别提示词，请在完整保留所有原有内容的基础上进行补充优化，使识别更严谨准确。

优化要求：
1. 原提示词中所有排除条件、判断规则必须原样保留，一个字不能删改或弱化
2. 可以补充更多排除干扰项、细化判断标准、增加边界情况说明
3. 结尾的返回JSON格式要求必须原样保留
4. 补充内容要针对【{event_desc}】这个具体场景，实用且简洁
5. 只返回优化后的完整提示词，不要加任何解释、标题或前缀

原提示词：
{base_prompt}"""

    payload = {
        "model": OPENROUTER_MODEL,
        "messages": [{"role": "user", "content": refine_instruction}],
        "max_tokens": 1000,
        "temperature": 0.2,
    }

    try:
        resp = _session.post(
            f"{OPENROUTER_BASE_URL}/chat/completions",
            json=payload,
            timeout=20
        )
        resp.raise_for_status()
        refined = resp.json()["choices"][0]["message"]["content"].strip()
        # 确保JSON格式要求没有被AI删掉
        if "matched" not in refined or "返回JSON" not in refined:
            logger.warning("AI加工后提示词格式异常，降级使用原始模板")
            return base_prompt
        logger.info(f"提示词AI加工完成，长度：{len(base_prompt)} -> {len(refined)}")
        return refined
    except Exception as e:
        logger.error(f"提示词AI加工失败，降级使用原始模板: {e}")
        return base_prompt


def recognize_frames(frames_b64: list[str], prompt: str, event_type: str) -> dict:
    """
    发送多帧给AI识别。
    frames_b64: base64编码的图片列表
    prompt: 已经过AI加工的最终提示词，直接使用，不再重新构建
    返回: {"matched": bool, "confidence": float, "reason": str}
    """
    content = []
    for b64 in frames_b64:
        content.append({
            "type": "image_url",
            "image_url": {
                "url": f"data:image/jpeg;base64,{b64}"
            }
        })
    content.append({"type": "text", "text": prompt})

    payload = {
        "model": OPENROUTER_MODEL,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 200,
        "temperature": 0.1,
    }

    try:
        resp = _session.post(
            f"{OPENROUTER_BASE_URL}/chat/completions",
            json=payload,
            timeout=15
        )
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"].strip()
        raw = raw.replace("```json", "").replace("```", "").strip()
        result = json.loads(raw)
        logger.info(f"AI识别结果: {result}")
        return result

    except json.JSONDecodeError:
        logger.error(f"AI返回非JSON内容: {raw}")
        return {"matched": False, "confidence": 0, "reason": "解析失败"}
    except Exception as e:
        logger.error(f"AI识别异常: {e}")
        return {"matched": False, "confidence": 0, "reason": str(e)}
