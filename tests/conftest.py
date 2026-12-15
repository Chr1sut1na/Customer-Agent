"""全局测试夹具。

关键防护：测试中大量用例调用真实的 SessionState.mark_handoff()，
而 _notify_human 钩子会读取真实 config.json 的飞书 webhook 配置。
若用户已启用 webhook，跑测试会向真实飞书群推送垃圾消息。
统一在测试环境强制关闭推送（handoff_notifier 自身的用例不受影响，
它们通过 mock.patch.object 显式控制配置）。
"""
import pytest


@pytest.fixture(autouse=True)
def _disable_feishu_push_in_tests(monkeypatch):
    import service.handoff_notifier as hn
    monkeypatch.setattr(hn, "_get_webhook_config", lambda: {})
