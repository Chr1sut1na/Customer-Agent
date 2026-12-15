"""飞书转人工提醒：报文格式、签名、去重、未启用不发。"""
import time
from unittest import mock

from service import handoff_notifier as hn


def test_disabled_sends_nothing():
    with mock.patch.object(hn, "_get_webhook_config", return_value={"enabled": False}), \
         mock.patch("requests.post") as post:
        hn.notify_handoff("douyin|s1|c1", "douyin", "s1", "c1", 3600)
        time.sleep(0.1)
    post.assert_not_called()


def test_post_payload_with_sign():
    resp = mock.Mock()
    resp.json.return_value = {"code": 0, "msg": "success"}
    with mock.patch("requests.post", return_value=resp) as post:
        err = hn._post("https://open.feishu.cn/hook/x", "mysecret", "hello")
    assert err is None
    payload = post.call_args.kwargs["json"]
    assert payload["msg_type"] == "text"
    assert payload["content"]["text"] == "hello"
    assert payload.get("sign") and payload.get("timestamp")


def test_post_payload_without_sign():
    resp = mock.Mock()
    resp.json.return_value = {"code": 0}
    with mock.patch("requests.post", return_value=resp) as post:
        err = hn._post("https://open.feishu.cn/hook/x", "", "hi")
    assert err is None
    payload = post.call_args.kwargs["json"]
    assert "sign" not in payload


def test_post_returns_error_on_bad_code():
    resp = mock.Mock()
    resp.json.return_value = {"code": 19001, "msg": "param invalid"}
    with mock.patch("requests.post", return_value=resp):
        err = hn._post("https://x", "", "hi")
    assert err and "19001" in err


def test_dedup_same_key_once():
    hn._notified.clear()
    assert hn._should_notify("douyin|s|c", 3600) is True
    assert hn._should_notify("douyin|s|c", 3600) is False
    assert hn._should_notify("douyin|s|other", 3600) is True
    hn._notified.clear()


def test_build_message_fields():
    text = hn.build_message("douyin", "douyin_测试店", "conv_9", 7325)
    assert "抖音" in text
    assert "douyin_测试店" in text
    assert "conv_9" in text
    assert "2小时2分" in text


def test_notify_handoff_sends_in_background():
    hn._notified.clear()
    conf = {"enabled": True, "url": "https://open.feishu.cn/hook/y", "secret": ""}
    resp = mock.Mock()
    resp.json.return_value = {"code": 0}
    with mock.patch.object(hn, "_get_webhook_config", return_value=conf), \
         mock.patch("requests.post", return_value=resp) as post:
        hn.notify_handoff("pinduoduo|shopA|u1", "pinduoduo", "shopA", "u1", 600)
        hn.notify_handoff("pinduoduo|shopA|u1", "pinduoduo", "shopA", "u1", 600)  # 去重
        for _ in range(40):
            if post.called:
                break
            time.sleep(0.05)
        time.sleep(0.1)
    assert post.call_count == 1
    hn._notified.clear()
