"""回归测试：抖音关键词命中 → 直接静默转人工+固定话术，不再交给 AI。

背景：LLM 曾在"在吗"上幻觉回复"已转人工"，且工具路径依赖模型心情不调用；
关键词路径必须确定性完成：标记转人工（触发飞书提醒）+ 固定回复 + 拦截。
"""
import asyncio
from types import SimpleNamespace
from unittest import mock

from bridge.context import ChannelType, Context, ContextType
from Message.handlers.keyword_handler import KeywordDetectionHandler


def _make_context():
    ctx = Context(
        content="转人工",
        type=ContextType.TEXT,
        channel_type=ChannelType.DOUYIN,
    )
    ctx.kwargs = SimpleNamespace(
        shop_id="douyin_测试店", user_id="u1", from_uid="buyer_1"
    )
    return ctx


def test_douyin_keyword_marks_handoff_and_intercepts():
    handler = KeywordDetectionHandler()
    sender = mock.Mock()
    sender.get_cs_list.return_value = {"cs_x": {"username": "客服甲"}}
    sender.transfer_to_cs.return_value = None  # 抖音转接未逆向，必然失败

    with mock.patch(
        "Message.handlers.keyword_handler.get_sender", return_value=sender
    ), mock.patch("core.session_state.SessionState.mark_handoff") as mark:
        result = asyncio.run(handler.handle(_make_context(), {}))

    assert result is True, "抖音关键词命中必须拦截，不再交给 AI"
    assert mark.called, "必须标记转人工（同时触发飞书提醒）"
    sent_texts = [c.args[3] for c in sender.send_text.call_args_list]
    assert any("人工客服" in t for t in sent_texts), f"应发送固定转接话术: {sent_texts}"


def test_pdd_no_available_cs_keeps_old_apology_behavior():
    handler = KeywordDetectionHandler()
    sender = mock.Mock()
    sender.get_cs_list.return_value = {}

    with mock.patch(
        "Message.handlers.keyword_handler.get_sender", return_value=sender
    ), mock.patch("core.session_state.SessionState.mark_handoff") as mark:
        result = asyncio.run(handler.handle(_pdd_context(), {}))

    assert result is False  # 拼多多行为不变，继续走后续处理器
    assert not mark.called


def _pdd_context():
    ctx = Context(content="转人工", type=ContextType.TEXT,
                  channel_type=ChannelType.PINDUODUO)
    ctx.kwargs = SimpleNamespace(shop_id="shop_b", user_id="u2", from_uid="b2")
    return ctx


def test_ai_handler_blocks_hallucinated_handoff_claim():
    """幻觉护栏：AI 声称已登记人工但会话无标记 → 拦截，走备用回复"""
    from Message.handlers.ai_handler import AIReplyHandler

    handler = AIReplyHandler.__new__(AIReplyHandler)
    handler.logger = mock.Mock()
    handler.preprocessor = mock.Mock()
    ctx = _make_context()

    with mock.patch("core.session_state.SessionState.is_handoff", return_value=False), \
         mock.patch.object(AIReplyHandler, "_get_ai_reply",
                           new=mock.AsyncMock(return_value="已为您登记人工处理，稍后会有专人跟进哦～")), \
         mock.patch.object(AIReplyHandler, "_send_reply",
                           new=mock.AsyncMock(return_value=True)) as send, \
         mock.patch.object(AIReplyHandler, "_handle_fallback",
                           new=mock.AsyncMock(return_value=True)) as fb, \
         mock.patch.object(AIReplyHandler, "log_message",
                           new=mock.AsyncMock(return_value=None)):
        assert asyncio.run(handler.handle(ctx, {})) is True
        send.assert_not_called()   # 幻觉话术没有直达买家
        fb.assert_called_once()    # 改用备用回复


def test_ai_handler_allows_handoff_claim_when_marked():
    """本轮真实调用过转接工具（会话已标记）→ 声称人工的回复放行"""
    from Message.handlers.ai_handler import AIReplyHandler

    handler = AIReplyHandler.__new__(AIReplyHandler)
    handler.logger = mock.Mock()
    handler.preprocessor = mock.Mock()
    ctx = _make_context()

    # 注意：入口静默检查会拦截已标记会话，这里模拟"工具在本轮内先标记"
    # 的场景——生成时未标记、发送校验时已标记，用 side_effect 实现
    states = iter([False, True])
    with mock.patch("core.session_state.SessionState.is_handoff",
                    side_effect=lambda k: next(states)), \
         mock.patch.object(AIReplyHandler, "_get_ai_reply",
                           new=mock.AsyncMock(return_value="已为您转接人工客服～")), \
         mock.patch.object(AIReplyHandler, "_send_reply",
                           new=mock.AsyncMock(return_value=True)) as send, \
         mock.patch.object(AIReplyHandler, "log_message",
                           new=mock.AsyncMock(return_value=None)):
        assert asyncio.run(handler.handle(ctx, {})) is True
        send.assert_called_once()


def test_ai_handler_silenced_while_marked_and_resumes_after_clear():
    """核心链路：标记期间 AI 静默；清除标记（点已处理/到期）后 AI 恢复接管"""
    from Message.handlers.ai_handler import AIReplyHandler

    handler = AIReplyHandler.__new__(AIReplyHandler)
    handler.logger = mock.Mock()
    handler.preprocessor = mock.Mock()
    ctx = _make_context()

    with mock.patch("core.session_state.SessionState.is_handoff", return_value=True), \
         mock.patch.object(AIReplyHandler, "_get_ai_reply") as ai:
        assert asyncio.run(handler.handle(ctx, {})) is True
        ai.assert_not_called()  # 静默期：完全不调 AI

    with mock.patch("core.session_state.SessionState.is_handoff", return_value=False), \
         mock.patch.object(AIReplyHandler, "_get_ai_reply",
                           new=mock.AsyncMock(return_value="在的～")), \
         mock.patch.object(AIReplyHandler, "_send_reply",
                           new=mock.AsyncMock(return_value=True)), \
         mock.patch.object(AIReplyHandler, "log_message",
                           new=mock.AsyncMock(return_value=None)):
        assert asyncio.run(handler.handle(ctx, {})) is True
        handler.preprocessor.process.assert_called_once()  # 清除后恢复接管
