"""转人工飞书群机器人提醒。

会话被标记转人工（AI 静默）时，向飞书群自定义机器人 webhook 推送提醒，
让人不在电脑前也能第一时间知道"有买家在等人工"。

配置（config.json）：
    handoff.feishu_webhook = {
        "enabled": true,
        "url": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx",
        "secret": ""            # 机器人开启了"签名校验"才填，否则留空
    }

特性：
- 后台线程发送，绝不阻塞消息处理管线；
- 同一 session_key 在静默有效期内只提醒一次（防买家连发多条轰炸群）；
- webhook URL 不落日志（仅记录失败类型与响应 code）。
"""
import base64
import hashlib
import hmac
import threading
import time
from typing import Optional

from utils.logger_loguru import get_logger

logger = get_logger("HandoffNotifier")

_CHANNEL_NAMES = {"douyin": "抖音", "pinduoduo": "拼多多", "taobao": "淘宝"}

# 已提醒过的 session_key -> 提醒截止时间戳（进程级去重）
_notified: dict = {}
_notified_lock = threading.Lock()
# 未启用提示只发一次
_warned_disabled = False


def _get_webhook_config() -> dict:
    from config import get_config
    conf = get_config("handoff.feishu_webhook", None)
    return conf if isinstance(conf, dict) else {}


def _gen_sign(timestamp: int, secret: str) -> str:
    """飞书自定义机器人签名：HMAC-SHA256(key=f"{timestamp}\\n{secret}", msg=空)"""
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def build_message(channel: str, shop_id: str, uid: str, remaining_seconds: int) -> str:
    channel_name = _CHANNEL_NAMES.get(channel, channel or "未知渠道")
    hours, minutes = remaining_seconds // 3600, (remaining_seconds % 3600) // 60
    remain_text = f"{hours}小时{minutes}分" if hours else f"{minutes}分"
    now_text = time.strftime("%H:%M:%S")
    return (
        f"【客服转人工提醒】\n"
        f"渠道：{channel_name}\n"
        f"店铺：{shop_id}\n"
        f"会话：{uid}\n"
        f"时间：{now_text}\n"
        f"AI 已静默，请尽快到客服工作台人工接管（静默约 {remain_text} 后自动恢复）"
    )


def _should_notify(session_key: str, ttl_seconds: int) -> bool:
    now = time.time()
    with _notified_lock:
        until = _notified.get(session_key, 0)
        if until > now:
            return False
        _notified[session_key] = now + max(ttl_seconds, 60)
        # 清理过期去重记录，避免无限增长
        expired = [k for k, v in _notified.items() if v <= now]
        for k in expired:
            _notified.pop(k, None)
        return True


def _post(url: str, secret: str, text: str, timeout: float = 5.0) -> Optional[str]:
    """发送飞书 webhook，返回错误信息（None 表示成功）"""
    import requests
    payload = {"msg_type": "text", "content": {"text": text}}
    if secret:
        ts = int(time.time())
        payload["timestamp"] = str(ts)
        payload["sign"] = _gen_sign(ts, secret)
    resp = requests.post(url, json=payload, timeout=timeout)
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code} 非 JSON 响应"
    code = data.get("code", data.get("StatusCode", -1))
    if code != 0:
        return f"code={code} msg={data.get('msg', data.get('StatusMessage', ''))}"
    return None


def notify_handoff(session_key: str, channel: str, shop_id: str, uid: str,
                   remaining_seconds: int = 14400) -> None:
    """标记转人工后异步推送飞书提醒（未启用/缺配置时跳过，仅提示一次）"""
    conf = _get_webhook_config()
    if not conf.get("enabled") or not conf.get("url"):
        global _warned_disabled
        if not _warned_disabled:
            _warned_disabled = True
            logger.warning("转人工飞书提醒未启用：请到 设置页→转人工提醒 填写 Webhook 并保存")
        return
    if not _should_notify(session_key, 300):
        return

    text = build_message(channel, shop_id, uid, remaining_seconds)
    url, secret = str(conf["url"]), str(conf.get("secret") or "")

    def _send():
        for attempt in (1, 2):
            try:
                err = _post(url, secret, text)
                if err is None:
                    logger.info(f"飞书转人工提醒已发送: session_key={session_key}")
                    return
                logger.warning(
                    f"飞书转人工提醒失败(第{attempt}次): session_key={session_key}, {err}"
                )
            except Exception as e:
                logger.warning(
                    f"飞书转人工提醒异常(第{attempt}次): session_key={session_key}, "
                    f"error_type={type(e).__name__}"
                )
            time.sleep(2)

    threading.Thread(target=_send, daemon=True, name="HandoffFeishuNotify").start()


def clear_dedup(session_key: str) -> None:
    """清除该会话的推送去重记录（界面点"已处理"后允许再次提醒）"""
    with _notified_lock:
        _notified.pop(session_key, None)


def test_notify(url: str, secret: str = "") -> Optional[str]:
    """设置页"发送测试"：同步发送一条测试消息，返回错误信息（None 成功）"""
    text = "【测试】客服自动回复系统的转人工提醒已连通。"
    try:
        return _post(url, secret, text, timeout=8.0)
    except Exception as e:
        return f"error_type={type(e).__name__}"
