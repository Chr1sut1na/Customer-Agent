"""AI 回复的转人工静默闸门。

重点不是「能不能查到标记」，而是「检查侧推导出的 key 与写入侧是否完全一致」——
key 对不上时功能看起来正常，实际标记等于没打。
"""
import asyncio
import unittest
from unittest import mock

from bridge.context import (
    ChannelType,
    Context,
    ContextType,
    make_context_handoff_key,
    make_handoff_key,
)
from core.session_state import SessionState


def _context(shop_id="shop-1", from_uid="conv-9", channel=ChannelType.DOUYIN,
             ctx_type=ContextType.TEXT):
    return Context(
        type=ctx_type,
        content="这个多少钱",
        channel_type=channel,
        kwargs={
            "shop_id": shop_id,
            "user_id": "user-1",
            "from_uid": from_uid,
            "username": "客服",
        },
    )


class HandoffKeyParityTests(unittest.TestCase):
    def test_context_key_matches_marker_side(self):
        """抖音写入侧用 make_handoff_key(channel, shop_id, conv_id)。"""
        context = _context()
        marker_side = make_handoff_key(ChannelType.DOUYIN, "shop-1", "conv-9")
        self.assertEqual(make_context_handoff_key(context), marker_side)

    def test_context_key_matches_lifecycle_marker(self):
        """_mark_handoff_by_merchant 同样用 conv_id 作 uid 维度。"""
        context = _context(shop_id="13800138000", from_uid="conv-abc")
        marker_side = make_handoff_key(
            ChannelType.DOUYIN, "13800138000", "conv-abc"
        )
        self.assertEqual(make_context_handoff_key(context), marker_side)

    def test_pinduoduo_key_uses_buyer_uid(self):
        context = _context(
            shop_id="pdd-shop", from_uid="buyer-42", channel=ChannelType.PINDUODUO
        )
        self.assertEqual(
            make_context_handoff_key(context), "pinduoduo|pdd-shop|buyer-42"
        )

    def test_missing_identity_returns_empty(self):
        self.assertEqual(make_context_handoff_key(None), "")
        self.assertEqual(make_context_handoff_key(_context(shop_id="")), "")
        self.assertEqual(make_context_handoff_key(_context(from_uid="")), "")


class AiHandlerHandoffGateTests(unittest.TestCase):
    def setUp(self):
        from Message.handlers.ai_handler import AIReplyHandler

        self.handler = AIReplyHandler(bot=mock.MagicMock())
        self.context = _context()
        self.session_key = make_context_handoff_key(self.context)
        SessionState().clear_handoff(self.session_key)

    def tearDown(self):
        SessionState().clear_handoff(self.session_key)

    def test_normal_message_is_handled(self):
        self.assertTrue(self.handler.can_handle(self.context))

    def test_handoff_marker_silences_ai(self):
        SessionState().mark_handoff(self.session_key, ttl_seconds=3600)
        self.assertFalse(self.handler.can_handle(self.context))

    def test_expired_marker_does_not_silence(self):
        SessionState().mark_handoff(self.session_key, ttl_seconds=-1)
        self.assertTrue(self.handler.can_handle(self.context))

    def test_marker_for_other_shop_does_not_leak(self):
        SessionState().mark_handoff(
            make_handoff_key(ChannelType.DOUYIN, "other-shop", "conv-9"),
            ttl_seconds=3600,
        )
        try:
            self.assertTrue(self.handler.can_handle(self.context))
        finally:
            SessionState().clear_handoff(
                make_handoff_key(ChannelType.DOUYIN, "other-shop", "conv-9")
            )

    def test_marker_for_other_channel_does_not_leak(self):
        """同一 uid 在另一平台不能误判为已转人工。"""
        SessionState().mark_handoff(
            make_handoff_key(ChannelType.PINDUODUO, "shop-1", "conv-9"),
            ttl_seconds=3600,
        )
        try:
            self.assertTrue(self.handler.can_handle(self.context))
        finally:
            SessionState().clear_handoff(
                make_handoff_key(ChannelType.PINDUODUO, "shop-1", "conv-9")
            )

    def test_non_reply_type_still_rejected(self):
        """类型白名单优先，不因闸门改动而放宽。"""
        self.assertFalse(
            self.handler.can_handle(_context(ctx_type=ContextType.WITHDRAW))
        )

    def test_state_lookup_failure_keeps_ai_working(self):
        """查标记失败时不能吞掉买家消息。"""
        with mock.patch.object(
            SessionState, "is_handoff", side_effect=RuntimeError("db down")
        ):
            self.assertTrue(self.handler.can_handle(self.context))

    def test_handoff_message_is_not_replied_to(self):
        """端到端：命中标记后 handle 不被调用，因此不会产生 LLM 调用。"""
        SessionState().mark_handoff(self.session_key, ttl_seconds=3600)
        bot = self.handler.bot
        bot.async_reply = mock.AsyncMock()
        asyncio.run(self.handler.handle(self.context, {}))
        bot.async_reply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
