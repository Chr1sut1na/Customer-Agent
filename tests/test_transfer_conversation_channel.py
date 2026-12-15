"""回归测试：transfer_conversation 必须按渠道路由。

Bug 现场（2026-12-07 日志）：抖音会话买家发「转人工」，LLM 正确调用
transfer_conversation，但工具内 `get_sender()` 不传 channel_type，按
bridge/sender.py 的历史默认回退到拼多多发送器——拿抖音 shop_id 去调
拼多多 getAssignCsList，账号表查无此店，一路 ConnectionError + 误判
会话过期，最终报「无法获取客服列表」。而探测日志证明抖音侧真人客服
当时在线，转接本应有降级出路。

期望行为：
1. channel_type=douyin 时绝不触碰拼多多 sender（工具参数模型必须声明
   channel_type，由 tool_decorator 受信任注入）；
2. 抖音转接协议尚未逆向（move_conversation 必然降级）时，工具应把会话
   静默标记转人工（SessionState.mark_handoff），阻止 AI 继续抢答；
3. 拼多多渠道行为不变。
"""
from unittest import mock

from Agent.CustomerAgent.tools import move_conversation as mc
from bridge.context import ChannelType, make_handoff_key
from bridge.sender import DouyinSender, PinduoduoSender
from core.session_state import SessionState

SHOP = "douyin_test_shop"
USER = "douyin_13800000000"
CONV = "conv_abc123"


def _douyin_params():
    return mc.TransferConversationParams(
        channel_type="douyin", shop_id=SHOP, user_id=USER, recipient_uid=CONV
    )


def _pdd_boom(*args, **kwargs):
    raise AssertionError("抖音会话不得调用拼多多 sender")


def _cleanup(key):
    try:
        SessionState().clear_handoff(key)
    except Exception:
        pass


def test_douyin_transfer_never_calls_pdd_sender():
    """核心回归：抖音 conversation 走抖音 sender，失败时静默标记转人工。"""
    key = make_handoff_key(ChannelType.DOUYIN, SHOP, CONV)
    _cleanup(key)
    try:
        with mock.patch.object(PinduoduoSender, "get_cs_list", side_effect=_pdd_boom), \
             mock.patch.object(DouyinSender, "get_cs_list", return_value=None):
            result = mc.transfer_conversation(_douyin_params())
        # 修复前：get_sender() 回退拼多多 → 异常被工具捕获 → 返回
        # 「转接失败，请稍后重试」且不打 handoff 标记，AI 继续抢答。
        assert "转接失败，请稍后重试" not in result
        assert SessionState().is_handoff(key) is True, (
            f"抖音转接不可用时应静默标记转人工，实际返回: {result!r}"
        )
        assert "人工" in result
    finally:
        _cleanup(key)


def test_douyin_transfer_success_when_protocol_available():
    """未来协议逆向后：真实转接成功应返回成功且不打 handoff 标记。"""
    key = make_handoff_key(ChannelType.DOUYIN, SHOP, CONV)
    _cleanup(key)
    try:
        cs = {"cs_human_1": {"username": "人工客服"}}
        with mock.patch.object(PinduoduoSender, "get_cs_list", side_effect=_pdd_boom), \
             mock.patch.object(DouyinSender, "get_cs_list", return_value=cs), \
             mock.patch.object(DouyinSender, "transfer_to_cs", return_value={"success": True}):
            result = mc.transfer_conversation(_douyin_params())
        assert result == "会话转接成功"
        assert SessionState().is_handoff(key) is False
    finally:
        _cleanup(key)


def test_pdd_transfer_still_routes_to_pdd():
    """拼多多行为不变：channel_type=pinduoduo 仍走拼多多 sender 并成功。"""
    cs = {"cs_other": {"username": "小王"}}
    with mock.patch.object(PinduoduoSender, "get_cs_list", return_value=cs) as pdd_list, \
         mock.patch.object(PinduoduoSender, "transfer_to_cs", return_value={"success": True}) as pdd_transfer:
        result = mc.transfer_conversation(mc.TransferConversationParams(
            channel_type="pinduoduo", shop_id="123456", user_id="789", recipient_uid="u1"
        ))
    assert result == "会话转接成功"
    pdd_list.assert_called_once()
    pdd_transfer.assert_called_once()
