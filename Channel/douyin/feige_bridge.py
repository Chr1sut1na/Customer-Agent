#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
飞鸽网页版浏览器桥（抖音方案A传输层）
=====================================
通过 Playwright 驱动本机 Edge（持久 profile 保登录）常驻抖店飞鸽客服工作台：
  - 接收：轮询会话列表 + 聊天区 DOM，提取买家新消息 -> 事件队列
  - 发送：切换到对应会话 -> 输入框填文本 -> 点发送按钮
  - 登录：复用 tools/reverse_probe/douyin/profile_v2 的登录态（首次扫码后长期有效）

线程模型：
  Playwright 同步 API 非线程安全，所有页面操作都在独立 worker 线程内完成。
  对外通过线程安全队列通信：
    - 事件队列（收到买家消息 -> 供 channel 消费）
    - 命令队列（send_text 等 -> 交给 worker 执行）

用法（独立自测）：
  python feige_bridge.py --self-test      # 打开飞鸽，扫描会话，向当前会话发一条测试消息

接入：
  channel（async）:
    bridge = FeigeBridge.instance()
    bridge.start()
    event = await asyncio.to_thread(bridge.get_event, timeout=3.0)
    bridge.send_text(buyer_name, reply)   # 阻塞到发送完成/超时
"""
import os
import sys
import time
import json
import queue
import logging
import threading
import concurrent.futures

# 路径常量（相对项目根）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

FEIGE_PROFILE = os.path.join(
    _PROJECT_ROOT, "tools", "reverse_probe", "douyin", "profile_v2"
)
WORKSPACE_URL = "https://im.jinritemai.com/pc_seller_v2/main/workspace"

_EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _find_edge():
    for c in _EDGE_CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def _logger():
    lg = logging.getLogger("FeigeBridge")
    if not lg.handlers:
        h = logging.StreamHandler()
        h.setFormatter(logging.Formatter("%(asctime)s [FeigeBridge] %(levelname)s %(message)s"))
        lg.addHandler(h)
        # 同时转发到 Loguru，使桥日志进入 app.log 与 UI「日志管理」页面，
        # 便于排查「是否读到买家消息」「为何未回复」等问题。
        try:
            from utils.logger_loguru import app_logger

            class _LoguruForwarder(logging.Handler):
                def emit(self, record):
                    try:
                        app_logger.log(record.levelno, record.getMessage())
                    except Exception:
                        pass

            lg.addHandler(_LoguruForwarder())
        except ImportError:
            pass
        lg.setLevel(logging.INFO)
    return lg


# ---------------- 注入页面的 JS ----------------
JS_LIST_CONVS = """
() => {
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('div[title]')) {
    const t = (el.getAttribute('title') || '').trim();
    if (!t || t.length > 20 || seen.has(t)) continue;
    // 买家名一般不含空格/换行；UI 标题一般含空格或更长
    if (/\\s/.test(t)) continue;
    // 纯数字 title 是未读角标/页码之类 UI 元素，不是买家会话；
    // 误判会产生幽灵会话（如 title="1"），回复时又找不到而报错
    if (/^\\d+$/.test(t)) continue;
    let unread = 0;
    // 统计该列表项内未读角标数字
    const b = el.querySelector('.auxo-badge sup, .auxo-badge');
    if (b) {
      const m = (b.textContent || '').match(/\\d+/);
      if (m) unread = parseInt(m[0], 10);
    }
    const preview = (el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
    seen.add(t);
    out.push({title: t, unread: unread, preview: preview});
  }
  return out;
}
"""

JS_READ_CHAT = """
() => {
  const out = [];
  for (const el of document.querySelectorAll('[class*="messageNotMe"],[class*="messageMe"]')) {
    const cls = el.className || '';
    const pre = el.querySelector('pre');
    const span = el.querySelector('span');
    let text = (pre ? pre.textContent : (span ? span.textContent : el.textContent)) || '';
    text = text.trim();
    if (!text) continue;
    const isMe = cls.indexOf('messageMe') >= 0;
    const notMe = cls.indexOf('messageNotMe') >= 0;
    out.push({from: isMe ? 'me' : (notMe ? 'buyer' : 'unknown'), text: text});
  }
  return out;
}
"""

JS_ACTIVE_TITLE = """
() => {
  // 1) 左栏活动会话项（data-btm-id 含 current）内的 [title]
  // 注意：未读角标也是 [title]（如 title="1"）且在 DOM 序中靠前，
  // 必须按与 JS_LIST_CONVS 相同的规则过滤，否则会得到幽灵会话名。
  const cur = [...document.querySelectorAll('[data-btm-id*="current"]')];
  for (const el of cur) {
    if (!el.querySelectorAll) continue;
    for (const t of el.querySelectorAll('[title]')) {
      const v = (t.getAttribute('title') || '').trim();
      if (v && v.length <= 20 && !/\\s/.test(v) && !/^\\d+$/.test(v)) return v;
    }
  }
  // 2) 兜底：输入框 placeholder "发送给 X，..."
  const ta = document.querySelector('textarea');
  if (ta && ta.placeholder) {
    const m = ta.placeholder.match(/发送给\\s*(.+?)[，,]/);
    if (m) return m[1].trim();
  }
  return null;
}
"""

JS_CLICK_CONV = """
(name) => {
  const el = [...document.querySelectorAll('div[title]')].find(e => e.getAttribute('title') === name);
  if (el) { el.click(); return true; }
  return false;
}
"""

JS_FILL_AND_SEND = """
() => {
  const ta = document.querySelector('textarea');
  return !!ta;
}
"""

JS_PAGE_STATE = """
() => {
  const ta = document.querySelector('textarea');
  const url = location.href;
  const title = document.title || '';
  const bodyText = (document.body ? document.body.innerText : '').slice(0, 300);
  const hasLoginHint = /扫码|登录|二维码|验证|短信|手机号/.test(bodyText);
  return {url: url, title: title, hasInput: !!ta, hasLoginHint: hasLoginHint, body: bodyText};
}
"""


class FeigeBridge:
    """飞鸽浏览器桥单例。"""

    _instance = None
    _lock = threading.Lock()

    @classmethod
    def instance(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = FeigeBridge()
            return cls._instance

    def __init__(self):
        self.log = _logger()
        self._stop = threading.Event()
        self._thread = None
        self._page = None
        self._ctx = None
        self._ready = threading.Event()
        self._event_q = queue.Queue()
        self._cmd_q = queue.Queue()
        self._seen = {}          # title -> {文本: 已见出现次数} 去重计数
        self._active_title = None
        self._pending_prime = False  # 预热因列表未加载被延后时置位

    # ---------- 生命周期 ----------
    def start(self, headless=False):
        if self._thread and self._thread.is_alive():
            self.log.warning("bridge already running")
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker, args=(headless,), daemon=True, name="feige-bridge"
        )
        self._thread.start()
        self._ready.wait(timeout=120)
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    @property
    def is_ready(self):
        return self._ready.is_set() and not self._stop.is_set()

    # ---------- 对外事件/命令 ----------
    def get_event(self, timeout=1.0):
        """取一条事件；超时返回 None。事件: {kind, session, content, msg_id, ts}"""
        try:
            return self._event_q.get(timeout=timeout)
        except queue.Empty:
            return None

    def send_text(self, session, text, timeout=60):
        """发送文本消息到指定买家会话（阻塞到完成）。返回 True/False。"""
        fut = concurrent.futures.Future()
        self._cmd_q.put(("send_text", (session, text), fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            self.log.error("send_text 超时")
            return False

    # ---------- worker ----------
    def _worker(self, headless):
        try:
            from playwright.sync_api import sync_playwright

            edge = _find_edge()
            self.log.info("启动飞鸽桥浏览器: %s", edge)
            with sync_playwright() as p:
                ctx = p.chromium.launch_persistent_context(
                    FEIGE_PROFILE,
                    executable_path=edge,
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled", "--disable-notifications"],
                )
                self._ctx = ctx
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._page = page
                try:
                    page.goto(WORKSPACE_URL, wait_until="domcontentloaded", timeout=60000)
                except Exception as e:
                    self.log.warning("goto 异常: %s", repr(e))
                # 等待工作台就绪（已登录；有无打开的具体会话都算就绪）
                ok = self._wait_ready(page, timeout=90)
                if ok:
                    self.log.info("飞鸽工作台就绪（已登录）")
                    self._ready.set()
                else:
                    self.log.error("未进入飞鸽工作台（可能未登录或页面异常），请检查浏览器窗口")
                    self._ready.set()  # 仍然标记 ready，让上层知道已启动但可能未登录
                # 预热：把当前已显示的买家消息标记为已见，避免启动时追发历史消息
                try:
                    self._prime_seen(page)
                except Exception as e:
                    self.log.warning("预热失败: %s", repr(e))
                self._poll_loop(page)
        except Exception as e:
            self.log.error("worker 异常退出: %s", repr(e))
        finally:
            self._ready.set()

    def _wait_ready(self, page, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._stop.is_set():
                return False
            try:
                st = page.evaluate(JS_PAGE_STATE)
                if st:
                    url = st.get("url", "") or ""
                    title = st.get("title", "") or ""
                    # 进入工作台且非登录页（有无打开的具体会话都视为就绪）
                    if "workspace" in url and not st.get("hasLoginHint"):
                        if "飞鸽" in title or st.get("hasInput"):
                            return True
            except Exception:
                pass
            time.sleep(2)
        return False

    def _poll_loop(self, page):
        while not self._stop.is_set():
            # 1. 先处理外部命令（发送等）
            self._drain_commands(page)
            # 2. 扫描新买家消息
            try:
                self._receive_cycle(page)
            except Exception as e:
                self.log.error("receive_cycle 异常: %s", repr(e))
            time.sleep(2.0)

    def scan_convs(self, timeout=30):
        """扫描会话列表（在工作线程内执行）。返回 [{title, unread, preview}]。"""
        fut = concurrent.futures.Future()
        self._cmd_q.put(("scan_convs", (), fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return []

    def read_chat(self, session, timeout=30):
        """读指定会话聊天区（工作线程内执行）。返回 [{from, text}, ...]。"""
        fut = concurrent.futures.Future()
        self._cmd_q.put(("read_chat", (session,), fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return None

    def get_state(self, timeout=30):
        """读取页面登录态（工作线程内执行）。返回 {url, title, hasInput, hasLoginHint, body}。"""
        fut = concurrent.futures.Future()
        self._cmd_q.put(("get_state", (), fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return None

    def js_eval(self, expr, timeout=30):
        """在工作线程内执行任意 JS 表达式（诊断/调试用）。返回求值结果。"""
        fut = concurrent.futures.Future()
        self._cmd_q.put(("js_eval", (expr,), fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return None

    def _drain_commands(self, page):
        for _ in range(50):
            if self._stop.is_set():
                return
            try:
                cmd, args, fut = self._cmd_q.get_nowait()
            except queue.Empty:
                return
            try:
                if cmd == "send_text":
                    ok = self._do_send_text(page, *args)
                    fut.set_result(ok)
                elif cmd == "scan_convs":
                    fut.set_result(page.evaluate(JS_LIST_CONVS))
                elif cmd == "read_chat":
                    session = args[0]
                    page.evaluate(JS_CLICK_CONV, session)
                    time.sleep(1.0)
                    fut.set_result(page.evaluate(JS_READ_CHAT))
                elif cmd == "get_state":
                    fut.set_result(page.evaluate(JS_PAGE_STATE))
                elif cmd == "js_eval":
                    expr = args[0]
                    if isinstance(expr, str):
                        fut.set_result(page.evaluate(expr))
                    else:
                        fut.set_result(page.evaluate(expr))
                else:
                    fut.set_result(False)
            except Exception as e:
                self.log.error("命令 %s 执行异常: %s", cmd, repr(e))
                fut.set_result(False)

    # ---------- 接收 ----------
    def _prime_seen(self, page, convs=None):
        """启动预热：把当前可见的买家消息全部标记为已见（不产生事件）。

        去重键为「文本 -> 已见出现次数」：买家重复发送同一文本时，
        渲染列表里该文本的累计出现次数会超过已见计数，从而被识别为新消息。
        （纯文本集合会把重复消息永久吞掉。）
        """
        # 工作台首屏为异步渲染，刚就绪时列表可能还是空的；
        # 若不等待就预热，历史消息会在首个轮询周期被当成新消息刷屏回复。
        convs = list(convs) if convs else []
        if not convs:
            for _ in range(15):
                try:
                    convs = page.evaluate(JS_LIST_CONVS)
                except Exception as e:
                    self.log.debug("预热读会话列表异常: %s", repr(e))
                if convs:
                    break
                time.sleep(1.0)
        if not convs:
            # 列表超时仍为空：延后到首个能看到会话的轮询周期再预热
            self._pending_prime = True
            self.log.warning("预热暂未发现会话（列表未加载或确无会话），延后到轮询中预热")
            return
        for c in convs:
            try:
                page.evaluate(JS_CLICK_CONV, c["title"])
            except Exception as e:
                self.log.warning("预热点击会话 %s 失败: %s", c["title"], repr(e))
                continue
            # 等聊天区渲染稳定再读取：飞鸽历史消息是分批懒加载的，
            # 首次非空时往往只渲染了尾部几条；若就此标记，几秒后
            # 列表补全，旧消息会被轮询当成新消息触发回复（刷屏）。
            msgs = []
            prev_len = -1
            for _ in range(6):
                time.sleep(0.8)
                try:
                    msgs = page.evaluate(JS_READ_CHAT) or []
                except Exception:
                    msgs = []
                if msgs and len(msgs) == prev_len:
                    break
                prev_len = len(msgs)
            counts = self._seen.setdefault(c["title"], {})
            for m in msgs:
                if m["from"] == "buyer":
                    counts[m["text"]] = counts.get(m["text"], 0) + 1
            self.log.info(
                "预热会话 %s: 已标记 %d 条历史消息",
                c["title"], sum(counts.values()),
            )

    def _receive_cycle(self, page):
        convs = page.evaluate(JS_LIST_CONVS)
        if not convs:
            return
        # 预热被延后过：首次看到会话列表时先补做预热，本周期不产生事件
        if self._pending_prime:
            self._pending_prime = False
            self.log.info("轮询中补做历史消息预热")
            self._prime_seen(page, convs=convs)
            return
        # 活动会话
        try:
            self._active_title = page.evaluate(JS_ACTIVE_TITLE)
        except Exception:
            self._active_title = None
        # 优先切到有未读的会话（跳过正在处理的）
        for c in convs:
            if c["unread"] > 0 and c["title"] != self._active_title:
                self.log.info("切换到有未读的会话: %s", c["title"])
                try:
                    clicked = page.evaluate(JS_CLICK_CONV, c["title"])
                except Exception as e:
                    self.log.warning("点击会话 %s 异常: %s", c["title"], repr(e))
                    continue
                if not clicked:
                    # 点击失败时聊天区仍是别的会话，按此名字读取会张冠李戴
                    self.log.warning("点击会话失败，跳过: %s", c["title"])
                    continue
                time.sleep(1.0)
                self._read_and_emit(page, c["title"])
        # 读当前活动会话：标题必须能对上可见会话列表，防止
        # 角标等 UI 元素产生的幽灵标题把聊天区内容错误归属
        conv_titles = {c["title"] for c in convs if c.get("title")}
        if self._active_title and self._active_title in conv_titles:
            self._read_and_emit(page, self._active_title)

    def _read_and_emit(self, page, title):
        try:
            msgs = page.evaluate(JS_READ_CHAT)
        except Exception as e:
            self.log.error("读聊天区异常: %s", repr(e))
            return
        counts = self._seen.setdefault(title, {})
        running = {}
        for m in msgs:
            if m["from"] != "buyer":
                continue
            text = m["text"]
            running[text] = running.get(text, 0) + 1
            # 仅当该文本在渲染列表中的累计出现次数超过已见计数时才算新消息，
            # 支持买家重复发送同一文本（如「在吗」）逐条触发。
            if running[text] <= counts.get(text, 0):
                continue
            counts[text] = running[text]
            ev = {
                "kind": "buyer_msg",
                "session": title,
                "content": text,
                "msg_id": "dy_%s_%s" % (
                    title, abs(hash((title, text, running[text]))) % 10**10
                ),
                "ts": int(time.time()),
            }
            self.log.info("新买家消息 [%s]: %s", title, m["text"])
            self._event_q.put(ev)

    # ---------- 发送 ----------
    def _do_send_text(self, page, session, text):
        try:
            # 1. 切到目标会话
            ok = page.evaluate(JS_CLICK_CONV, session)
            if not ok:
                self.log.error("未找到会话: %s", session)
                return False
            time.sleep(1.2)
            # 2. 确认输入框 placeholder 指向该买家（防止切错）
            ph = ""
            try:
                ph = page.evaluate("() => (document.querySelector('textarea')||{}).placeholder || ''")
            except Exception:
                pass
            if session not in ph:
                self.log.warning("输入框指向可能不符 (ph=%s, want=%s)，重试一次", ph, session)
                page.evaluate(JS_CLICK_CONV, session)
                time.sleep(1.2)
            # 3. 填文本 + 发送
            ta = page.locator("textarea")
            ta.fill(str(text))
            time.sleep(0.3)
            btn = page.locator('[data-qa-id="qa-send-message-button"]')
            if btn.count() > 0:
                btn.first.click()
            else:
                ta.press("Enter")
            time.sleep(1.0)
            self.log.info("已发送 -> [%s]: %s", session, text)
            return True
        except Exception as e:
            self.log.error("发送失败: %s", repr(e))
            return False


def self_test():
    bridge = FeigeBridge.instance()
    bridge.start()
    if not bridge._ready.wait(timeout=120):
        print("[FAIL] 桥未就绪")
        return
    time.sleep(3)
    print("[OK] 桥已就绪")
    convs = bridge.scan_convs()
    print("[会话列表]", json.dumps(convs, ensure_ascii=False))
    if convs:
        target = convs[0]["title"]
        print("[发送测试] -> %s" % target)
        ok = bridge.send_text(target, "[桥自测] 自动回复链路测试")
        print("[发送结果]", ok)
    bridge.stop()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        bridge = FeigeBridge.instance()
        bridge.start()
        print("飞鸽桥已启动。按 Ctrl+C 停止。")
        try:
            while True:
                ev = bridge.get_event(timeout=1.0)
                if ev:
                    print("EVENT:", ev)
        except KeyboardInterrupt:
            bridge.stop()
            print("已停止")
