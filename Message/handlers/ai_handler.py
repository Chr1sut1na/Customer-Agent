"""
AI回复处理器
专注的AI处理，移除复杂预处理和发送逻辑
"""

import asyncio
from typing import Dict, Any, Optional
from bridge.context import Context, ContextType
from .base import BaseHandler
from .preprocessor import MessagePreprocessor
from Agent.bot import Bot


class AIReplyHandler(BaseHandler):
    """专注的AI回复处理器"""

    def __init__(self, bot: Bot = None, auto_reply_types: set = None):
        super().__init__("AIReplyHandler")
        # 从 DI 容器获取 CustomerAgent 单例（如果未传入）
        if bot is None:
            from core.di_container import container
            from Agent.CustomerAgent.custom.customer_agent import CustomerAgent
            bot = container.get(CustomerAgent)
        self.bot = bot
        self.preprocessor = MessagePreprocessor()
        self.auto_reply_types = auto_reply_types or self._default_reply_types()

    @staticmethod
    def _default_reply_types() -> set:
        """默认白名单，来自拼多多动作表（单一事实来源）。

        改为推导而非手写，避免此前的漂移：入队集合含 GOODS_CARD
        而这里不含，导致消息入队后无人处理。

        延迟导入：Message 层不应在导入期依赖 Channel 层。
        """
        try:
            from Channel.pinduoduo.message_rules import CUSTOMER_REPLY_CONTEXT_TYPES
            return set(CUSTOMER_REPLY_CONTEXT_TYPES)
        except ImportError:
            # 非拼多多场景或模块缺失时的安全回退
            return {
                ContextType.TEXT,
                ContextType.GOODS_INQUIRY,
                ContextType.GOODS_SPEC,
                ContextType.ORDER_INFO,
                ContextType.IMAGE,
                ContextType.VIDEO,
                ContextType.EMOTION,
            }

    def can_handle(self, context: Context) -> bool:
        """检查是否可以处理该消息"""
        # 支持多种消息类型
        if context.type not in self.auto_reply_types:
            return False
        # 已转人工的会话必须静默：人工客服接手后 AI 继续抢答会直接打架。
        return not self._is_handoff(context)

    def _is_handoff(self, context: Context) -> bool:
        """判断该会话是否处于转人工静默期。

        标记由渠道层写入（抖音的两处 mark_handoff），这里负责消费。
        key 必须用 ``make_context_handoff_key`` 推导，与写入侧保持同一规则，
        否则标记等于没打。查询失败按未转人工处理，不能因此吞掉买家消息。
        """
        try:
            from bridge.context import make_context_handoff_key
            from core.session_state import SessionState

            session_key = make_context_handoff_key(context)
            if not session_key:
                return False
            if SessionState().safe_is_handoff(session_key):
                self.logger.info(
                    f"会话处于转人工静默期，跳过 AI 回复: "
                    f"session_key={session_key}, type={context.type}"
                )
                return True
            return False
        except Exception as exc:
            self.logger.warning(
                f"转人工状态检查失败，按未转人工继续: "
                f"error_type={type(exc).__name__}"
            )
            return False

    async def handle(self, context: Context, metadata: Dict[str, Any]) -> bool:
        """处理AI回复"""
        try:
            # 防御性复检：消费者会先调 can_handle，但 handle 也可能被直接调用
            # （测试、脚本、其它调用方）。转人工静默期必须在这里也拦住，
            # 否则一次误用就会让 AI 抢在人工客服前面回复。
            if self._is_handoff(context):
                return True  # 已按预期静默，视为处理完成，不再降级到备用回复

            # 1. 预处理消息
            processed_content = self.preprocessor.process(context.content, context.type)

            # 2. 调用AI生成回复
            reply = await self._get_ai_reply(processed_content, context)
            if not reply:
                self.logger.warning("AI回复生成失败，使用备用回复")
                return await self._handle_fallback(context, metadata)

            # 3. 发送回复
            success = await self._send_reply(context, reply, metadata)
            if success:
                await self.log_message(context, "AI回复发送成功", f"回复: {reply}...")
            else:
                self.logger.warning("AI回复发送失败")
                return await self._handle_fallback(context, metadata)

            return True

        except Exception as e:
            self.logger.error(
                f"AI回复处理失败: error_type={type(e).__name__}"
            )
            return await self._handle_fallback(context, metadata)

    async def _get_ai_reply(self, query: str, context: Context) -> Optional[str]:
        """获取AI回复"""
        if not self.bot:
            return None

        try:
            # 优先使用异步接口，其次回退到同步接口
            if hasattr(self.bot, 'async_reply'):
                res = await self.bot.async_reply(query, context)
                return getattr(res, 'content', str(res))
            elif hasattr(self.bot, 'reply'):
                res = self.bot.reply(query, context)
                return getattr(res, 'content', str(res))
            else:
                self.logger.warning("Bot不支持reply或async_reply方法")
                return None

        except Exception as e:
            self.logger.error(
                f"AI Bot调用失败: error_type={type(e).__name__}"
            )
            return None

    async def _send_reply(self, context: Context, reply: str, metadata: Dict[str, Any]) -> bool:
        """发送回复"""
        try:
            # 从metadata中提取必要信息
            shop_id = metadata.get('shop_id')
            user_id = metadata.get('user_id')
            from_uid = metadata.get('from_uid')

            if not all([shop_id, user_id, from_uid]):
                self.logger.warning(f"缺少发送信息: shop_id={shop_id}, user_id={user_id}, from_uid={from_uid}")
                return False

            # 通过发送器抽象发送（同步 HTTP + DB，放工作线程避免阻塞事件循环）
            from bridge.sender import get_sender
            sender = get_sender(context.channel_type)
            if not sender:
                self.logger.warning(f"无可用发送器: channel_type={context.channel_type}")
                return False
            result = await asyncio.to_thread(sender.send_text, shop_id, user_id, from_uid, reply)
            if isinstance(result, dict) and result.get("success"):
                return True
            return False

        except Exception as e:
            self.logger.error(
                f"发送回复失败: error_type={type(e).__name__}"
            )
            return False

    async def _handle_fallback(self, context: Context, metadata: Dict[str, Any]) -> bool:
        """备用回复处理"""
        try:
            # 简单的自动回复
            reply_text = "亲，感谢您的咨询！客服正在为您处理，请稍等片刻。"

            # 记录备用回复
            self.logger.info("使用备用回复")

            # 尝试发送备用回复
            success = await self._send_reply(context, reply_text, metadata)
            if not success:
                # 如果发送失败，记录日志并返回False让下游有机会处理
                await self.log_message(context, "备用回复发送失败", f"内容: {reply_text}")
                return False

            await self.log_message(context, "备用回复发送成功", f"内容: {reply_text}")
            return True

        except Exception as e:
            self.logger.error(
                f"备用回复处理失败: error_type={type(e).__name__}"
            )
            return False
