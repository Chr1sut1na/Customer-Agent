"""
会话转接工具

将当前会话转接给人工客服。
"""
from typing import Optional, Union
from pydantic import BaseModel, Field

from Agent.CustomerAgent.custom.tool_decorator import agent_tool
from Agent.CustomerAgent.tools.channel_router import normalize_channel
from bridge.context import ChannelType, make_handoff_key
from bridge.sender import get_sender
from core.session_state import SessionState
from utils.logger_loguru import get_logger

logger = get_logger("TransferConversationTool")


class TransferConversationParams(BaseModel):
    """会话转接参数（channel_type 由 tool_decorator 受信任注入）"""
    channel_type: Optional[str] = Field(default=None, description="渠道类型（受信任注入）")
    shop_id: Optional[Union[str, int]] = Field(default=None, description="店铺ID")
    user_id: Optional[Union[str, int]] = Field(default=None, description="用户ID（账号ID）")
    recipient_uid: Optional[str] = Field(default=None, description="接收转接的用户UID")


def _mark_douyin_handoff(params: TransferConversationParams) -> str:
    """抖音转接不可用时的降级：把会话静默标记转人工。

    抖音的会话转接协议尚未逆向（SendMessage.move_conversation 必然降级
    返回 success=False），不标记的话买家会一直收到 AI 抢答。标记后
    ai_handler 按 is_handoff 停止回复该会话（有效期 config.handoff.valid_hours），
    人工客服在飞鸽工作台直接接管即可。
    """
    try:
        session_key = make_handoff_key(
            ChannelType.DOUYIN, str(params.shop_id), str(params.recipient_uid)
        )
        SessionState().mark_handoff(session_key)
        logger.info(f"抖音转接不可用，会话已静默转人工: session_key={session_key}")
        return (
            "抖音暂不支持自动转接，该会话已标记为等待人工处理"
            "（系统一段时间内不会自动回复此买家）。"
            "请告知买家稍后会有人工客服跟进。"
        )
    except Exception as e:
        logger.error(f"标记转人工失败: {type(e).__name__}")
        return "会话转接失败：无法获取客服列表"


@agent_tool(
    name="transfer_conversation",
    description=(
        "将当前会话转接给人工客服。仅当买家明确表达要人工客服/转人工诉求时才可调用；"
        "严禁在未调用本工具的情况下向买家声称已转接人工。"
    ),
    param_model=TransferConversationParams,
    side_effect=True,
)
def transfer_conversation(params: TransferConversationParams) -> str:
    """
    将当前会话转接给人工客服（仅买家明确要求人工时调用）。
    """
    try:
        if not all([params.shop_id, params.user_id, params.recipient_uid]):
            return "转接失败：缺少必要的会话信息"

        # 必须按渠道路由：get_sender() 不传渠道会回退到拼多多（历史默认），
        # 导致抖音会话拿 douyin shop_id 去调拼多多 getAssignCsList 必然失败。
        sender = get_sender(params.channel_type or None)
        if not sender:
            return "转接失败：渠道无可用发送器"
        is_douyin = normalize_channel(params.channel_type) == "douyin"

        cs_list = sender.get_cs_list(str(params.shop_id), str(params.user_id))
        my_cs_uid = f"cs_{params.shop_id}_{params.user_id}"
        if cs_list and isinstance(cs_list, dict):
            # 过滤掉自己，不转接给自己
            available_cs_uids = [uid for uid in cs_list.keys() if uid != my_cs_uid]

            if available_cs_uids:
                # 选择第一个可用的客服
                cs_uid = available_cs_uids[0]
                # 转移会话
                transfer_result = sender.transfer_to_cs(str(params.shop_id), str(params.user_id), params.recipient_uid, cs_uid)

                if transfer_result and transfer_result.get('success'):
                    logger.info("会话转接成功")
                    return "会话转接成功"
                if is_douyin:
                    return _mark_douyin_handoff(params)
                logger.warning(f"会话转接失败: transfer_result={transfer_result}")
                return "会话转接失败"
            if is_douyin:
                return _mark_douyin_handoff(params)
            logger.warning("会话转接失败: 当前无可用的人工客服")
            return "当前无可用的人工客服"
        if is_douyin:
            # 抖音 get_cs_list 目前是观察模式（恒 None），转接协议也未逆向，
            # 直接走静默转人工，避免买家留在 AI 抢答状态。
            return _mark_douyin_handoff(params)
        logger.warning("会话转接失败：无法获取客服列表")
        return "会话转接失败：无法获取客服列表"

    except Exception as e:
        logger.error(f"转接过程中发生错误: {type(e).__name__}")
        return "转接失败，请稍后重试"
