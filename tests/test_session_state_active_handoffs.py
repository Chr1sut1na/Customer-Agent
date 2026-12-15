"""回归测试：SessionState.active_handoffs() 供界面「待人工处理」提醒使用。

要求：
- 返回未过期标记，字段含 channel/shop_id/uid/remaining_seconds；
- 过期标记被剔除且从内存与数据库清除；
- 按过期时间倒序（最新标记排最前）。
"""
import time

from bridge.context import ChannelType, make_handoff_key
from core.session_state import SessionState


def _keys(state):
    return {item["session_key"] for item in state.active_handoffs()}


def test_active_handoffs_returns_parsed_fields():
    state = SessionState()
    key = make_handoff_key(ChannelType.DOUYIN, "douyin_shop_a", "conv_111")
    state.mark_handoff(key, ttl_seconds=3600)
    try:
        items = [i for i in state.active_handoffs() if i["session_key"] == key]
        assert len(items) == 1
        item = items[0]
        assert item["channel"] == "douyin"
        assert item["shop_id"] == "douyin_shop_a"
        assert item["uid"] == "conv_111"
        assert 0 < item["remaining_seconds"] <= 3600
    finally:
        state.clear_handoff(key)


def test_active_handoffs_excludes_expired_and_cleans_up():
    state = SessionState()
    key = make_handoff_key(ChannelType.PINDUODUO, "shop_b", "u_222")
    state.mark_handoff(key, ttl_seconds=1)
    try:
        time.sleep(1.2)
        assert key not in _keys(state)
        # 过期后数据库记录也应被清掉
        assert key not in state._load_all_markers()
    finally:
        state.clear_handoff(key)


def test_active_handoffs_sorted_newest_expiry_first():
    state = SessionState()
    old_key = make_handoff_key(ChannelType.DOUYIN, "shop_c", "u_old")
    new_key = make_handoff_key(ChannelType.DOUYIN, "shop_c", "u_new")
    state.mark_handoff(old_key, ttl_seconds=600)
    time.sleep(0.05)
    state.mark_handoff(new_key, ttl_seconds=7200)
    try:
        keys = [i["session_key"] for i in state.active_handoffs()]
        assert keys.index(new_key) < keys.index(old_key)
    finally:
        state.clear_handoff(old_key)
        state.clear_handoff(new_key)
