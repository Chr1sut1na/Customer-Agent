"""
AI回复处理器
专注的AI处理，移除复杂预处理和发送逻辑
"""

import asyncio
import re
from typing import Dict, Any, Optional
from bridge.context import Context, ContextType
from .base import BaseHandler
from .preprocessor import MessagePreprocessor
from Agent.bot import Bot

# 声称"已转接/登记人工"的话术模式（发送前幻觉校验用）
_HANDOFF_CLAIM_RE = re.compile(
    r"转接人工|人工转接|登记.{0,4}人工|转.{0,4}人工|安排.{0,4}人工"
    r"|人工(客服|专员).{0,8}(跟进|接管|处理|联系)"
)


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
        return context.type in self.auto_reply_types

    async def handle(self, context: Context, metadata: Dict[str, Any]) -> bool:
        """处理AI回复"""
        try:
            # 0. 人工接管静默：会话已标记转人工时 AI 不抢话
            #（历史缺陷：mark_handoff 只写不读，静默形同虚设）
            if self._is_handoff_silent(context):
                self.logger.debug("会话处于人工接管静默期，跳过AI应答")
                return True

            # 1. 预处理消息
            processed_content = self.preprocessor.process(context.content, context.type)

            # 2. 调用AI生成回复
            reply = await self._get_ai_reply(processed_content, context)
            if not reply:
                self.logger.warning("AI回复生成失败，使用备用回复")
                return await self._handle_fallback(context, metadata)

            # 2.5 幻觉护栏：真实转人工必然已打标记（关键词路径/工具路径都会
            # mark_handoff）；若回复声称人工处理但会话无标记，说明是 LLM
            # 续写历史话术的幻觉，拦截并改用备用回复。
            if _HANDOFF_CLAIM_RE.search(reply) and not self._is_handoff_silent(context):
                self.logger.warning(
                    f"拦截幻觉转人工话术（会话未标记人工）: reply={reply[:40]}"
                )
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

    def _is_handoff_silent(self, context: Context) -> bool:
        """会话是否处于转人工静默期（与标记端同 key：channel|shop_id|from_uid）"""
        try:
            if context.channel_type is None:
                return False
            kwargs = context.kwargs
            shop_id = getattr(kwargs, 'shop_id', None) or (kwargs.get('shop_id') if isinstance(kwargs, dict) else None)
            from_uid = getattr(kwargs, 'from_uid', None) or (kwargs.get('from_uid') if isinstance(kwargs, dict) else None)
            if not shop_id or not from_uid:
                return False
            from bridge.context import make_handoff_key
            from core.session_state import SessionState
            return SessionState().is_handoff(
                make_handoff_key(context.channel_type, str(shop_id), str(from_uid))
            )
        except Exception:
            return False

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
