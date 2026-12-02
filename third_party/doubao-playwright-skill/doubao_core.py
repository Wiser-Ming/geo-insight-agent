"""
豆包浏览器自动化 - 核心库
统一的浏览器控制和对话管理

通过 Playwright 控制豆包 AI 网页端，支持登录态复用、消息收发、
文件上传、对话管理与 URL 持久化等能力。
"""

from collections import Counter
import json
import os
import subprocess
import time
import sys
from pathlib import Path
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

# PATCHED(geo): runtime data lives in a caller-provided private directory, never in the package tree.
PROJECT_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("DOUBAO_SKILL_DATA_DIR") or (Path.home() / ".doubao-skill"))
COOKIES_FILE = DATA_DIR / "cookies.json"
CONVERSATIONS_FILE = DATA_DIR / "conversations.json"


def _normalize_text(value):
    """比较页面可见题干时的明确规范：统一换行、去掉首尾空白，其余逐字比较。"""
    return (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


_ACTIVE_TURN_JS = r"""
  const visible = (node) => !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  const list = document.querySelector('[data-testid="message-list"]');
  const nodes = list ? Array.from(list.querySelectorAll(
    '[data-testid="send_message"], [data-testid="receive_message"]')).filter(visible) : [];
  let userIndex = -1;
  for (let index = nodes.length - 1; index >= 0; index -= 1) {
    if (nodes[index].getAttribute('data-testid') === 'send_message') { userIndex = index; break; }
  }
  const textBox = (node) => node.querySelector('[data-testid="message_text_content"]') || node;
  const textOf = (node) => textBox(node).innerText || '';
  let answerNode = null;
  if (userIndex >= 0) {
    answerNode = nodes.slice(userIndex + 1)
      .find((node) => node.getAttribute('data-testid') === 'receive_message') || null;
  }

  // Each identity belongs to a concrete answer node in this document.
  const identitySlot = Symbol.for('geo.doubao.answer-identity');
  globalThis[identitySlot] ??= {nodes: new WeakMap(), next: 0, documentId: Math.random().toString(36)};
  const identities = globalThis[identitySlot];
  if (answerNode && !identities.nodes.has(answerNode)) {
    identities.nodes.set(answerNode, identities.documentId + ':' + (++identities.next));
  }
  const turnKey = identities.nodes.get(answerNode) || '';
  const userNode = userIndex >= 0 ? nodes[userIndex] : null;
  if (userNode && !identities.nodes.has(userNode)) {
    identities.nodes.set(userNode, identities.documentId + ':' + (++identities.next));
  }
  const userTurnKey = userNode ? identities.nodes.get(userNode) + ':' + userIndex : '';
"""

_TURN_JS = "() => {" + _ACTIVE_TURN_JS + r"""
  if (!list) return null;
  const actions = answerNode ? Array.from(answerNode.querySelectorAll(
    '[data-testid="message_action_copy"], [data-testid="message_action_regenerate"]'))
    .filter(visible)
    .filter((node) => {
      const style = getComputedStyle(node);
      return parseFloat(style.opacity || '1') > 0.1 && style.pointerEvents !== 'none';
    }) : [];
  return {
    session: location.href,
    user: userIndex >= 0 ? textOf(nodes[userIndex]) : '',
    answer: answerNode ? textOf(answerNode) : '',
    has_answer: !!answerNode,
    complete: actions.length > 0,
    generating: !!document.querySelector(
      '[data-testid*="stop"], button[aria-label*="停止"], [aria-label="停止生成"]'),
    turn_key: turnKey,
    user_turn_key: userTurnKey,
  };
}"""


_REFERENCES_JS = "(expected) => {" + _ACTIVE_TURN_JS + r"""
  const sessionKey = url => {
    const value = new URL(url);
    return value.origin + value.pathname.replace(/\/$/, '');
  };
  if (!answerNode || !expected.turn_key || turnKey !== expected.turn_key ||
      sessionKey(location.href) !== sessionKey(expected.session) ||
      textOf(nodes[userIndex]).trim() !== expected.prompt ||
      textOf(answerNode).trim() !== expected.answer) return {bound: false};

  const shown = node => !!(node && visible(node) && !node.closest('[hidden], [aria-hidden="true"]') &&
    getComputedStyle(node).visibility === 'visible');
  const body = textBox(answerNode);
  const noReferences = shown(answerNode.querySelector('[data-testid="message_no_references"]'));
  const scope = answerNode === body ? null : body;
  const markerNodes = scope ? [...scope.querySelectorAll('[data-testid="inline_citation"]')].filter(shown) : [];
  const panelSelector = '[data-testid="reference_panel"]';
  const toggles = [...answerNode.querySelectorAll('[data-testid="message_reference_toggle"]')].filter(shown);
  const toggle = toggles.length === 1 ? toggles[0] : null;
  const control = toggle?.getAttribute('aria-controls');
  const innerPanels = [...answerNode.querySelectorAll(panelSelector)].filter(shown);
  const owned = control ? [...document.querySelectorAll(panelSelector)].filter(node => node.id === control) : innerPanels;
  const visiblePanel = owned.length === 1 && shown(owned[0]) ? owned[0] : null;
  const unboundPanel = visiblePanel && control && !answerNode.contains(visiblePanel) &&
    toggle.getAttribute('aria-expanded') !== 'true';
  const panelNode = unboundPanel ? null : visiblePanel;
  // The consumer search summary expands source links in its own plugin block.
  const searchEntries = [...answerNode.querySelectorAll('[data-plugin-identifier] [data-copy-ignore]')]
    .filter(node => shown(node) && !body.contains(node) && /搜索.{0,50}\d+\s*篇资料/u.test(node.innerText || ''));
  const searchEntry = searchEntries.length === 1 && !toggles.length ? searchEntries[0] : null;
  const searchBlock = searchEntry?.closest('[data-plugin-identifier]');
  const declaredCount = Number(searchEntry?.innerText.match(/(\d+)\s*篇资料/u)?.[1]);
  const searchLink = 'a[data-thinking-box-tool-call][data-tool-call-item-id][href]';
  const searchRows = searchBlock ? [...searchBlock.querySelectorAll(searchLink)] : [];

  const selectionText = range => {
    const selection = document.getSelection();
    if (!selection) return '';
    const previous = Array.from({length: selection.rangeCount}, (_, i) => selection.getRangeAt(i).cloneRange());
    try {
      selection.removeAllRanges();
      selection.addRange(range);
      return selection.toString();
    } finally {
      selection.removeAllRanges();
      for (const prior of previous) selection.addRange(prior);
    }
  };
  const positionOf = (node, text) => {
    if (!text) return {start: null, end: null};
    const range = document.createRange();
    range.selectNodeContents(body);
    range.setEndAfter(node);
    // Selection adds layout line breaks which DOM Range text can omit.
    const prefix = range.toString().trimStart();
    const rendered = expected.answer.startsWith(prefix) && prefix.endsWith(text) ?
      prefix : selectionText(range).trimStart();
    if (!expected.answer.startsWith(rendered) || !rendered.endsWith(text)) return {start: null, end: null};
    return {start: [...rendered.slice(0, -text.length)].length, end: [...rendered].length};
  };
  const inline = markerNodes.filter(node => !node.closest(panelSelector)).map(node => {
    const visibleText = (node.innerText || '').trim();
    const text = visibleText || (node.getAttribute('aria-label') || '').trim();
    const rawOrdinal = node.getAttribute('data-reference-ordinal');
    const ordinal = /^[1-9][0-9]*$/.test(rawOrdinal || '') ? Number(rawOrdinal) : null;
    const link = node.matches('a[href]') ? node : node.querySelector('a[href]');
    return {text, ...positionOf(node, visibleText), url: link?.href || null, panel_ordinal: ordinal};
  });
  const entries = panelNode ? [...panelNode.querySelectorAll('[data-testid="reference_item"]')] : [];
  const rows = panelNode ? (entries.length ? entries : [...panelNode.querySelectorAll('a[href]')]) : searchRows;
  const panel = rows.flatMap((row, index) => {
    if (!shown(row)) return [];
    const link = row.matches('a[href]') ? row : row.querySelector('a[href]');
    const indicated = Number(row.getAttribute('data-reference-ordinal') || row.getAttribute('aria-posinset'));
    const ordinal = Number.isSafeInteger(indicated) && indicated > 0 ? indicated : index + 1;
    return [{ordinal, title: (link?.innerText || row.innerText || '').trim().split('\n')[0],
      url: link && shown(link) ? link.href : null}];
  });
  const inline_state = inline.length ? (inline.every(item => item.start !== null) ? 'observed' : 'unknown') :
    noReferences && scope ? 'not_displayed' : 'unknown';
  const panelComplete = panel.every(item => item.url && item.title) && panel.length === rows.length &&
    new Set(panel.map(item => item.ordinal)).size === panel.length && (!searchBlock || panel.length === declaredCount);
  const panel_state = panel.length ? (panelComplete ? 'observed' : 'unknown') :
    noReferences && !toggles.length && !panelNode && !searchBlock ? 'not_displayed' : 'unknown';
  const waiting_panel = !panelNode && !unboundPanel && (!!toggle || (!!searchEntry && !panel.length));
  const trigger = waiting_panel && toggle?.getAttribute('aria-expanded') !== 'true' ? toggle || searchEntry : null;
  return {bound: true, panel, inline, panel_state, inline_state, trigger, waiting_panel};
}"""


def _unknown_references():
    return {"bound": False, "panel": [], "inline": [], "panel_state": "unknown", "inline_state": "unknown"}

def get_chrome_path():
    """获取用户 Chrome 配置目录（保留上游接口，生产不使用）"""
    local = os.environ.get('LOCALAPPDATA', '')
    return os.path.join(local, 'Google', 'Chrome', 'User Data')


def close_chrome():
    """PATCHED(geo): 不终止任何用户浏览器进程；保留空实现以兼容上游调用方。"""
    return


class DoubaoBrowser:
    """豆包浏览器控制类（GEO 适配版）

    PATCHED(geo):
    - 只管理自身创建的持久化 Profile，不关闭用户浏览器；
    - 不注入规避自动化检测的启动参数；
    - 运行数据目录由调用方指定的私有目录决定；
    - 默认只依赖持久化 Profile 保持登录，不自动读取 cookies.json。
    """

    def __init__(self, headless=False, keep_open=False, *, data_dir=None, channel=None,
                 load_saved_state=False, profile_dir=None):
        self.headless = headless
        # 允许通过环境变量 KEEP_BROWSER=true 保持浏览器打开
        self.keep_open = keep_open or os.environ.get('KEEP_BROWSER', '').lower() == 'true'
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self.profile_dir = Path(profile_dir) if profile_dir else None
        self.channel = channel
        self.load_saved_state = load_saved_state
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None

    def launch(self):
        """启动浏览器并打开豆包（不关闭任何既有浏览器）。"""
        self.playwright = sync_playwright().__enter__()

        profile_dir = self.profile_dir or (self.data_dir / "browser_profile")
        profile_dir.mkdir(parents=True, exist_ok=True)
        options = {"user_data_dir": str(profile_dir), "headless": self.headless}
        if self.headless:
            options["viewport"] = {"width": 1280, "height": 900}
        else:
            # The operator uses the native resizable window for manual verification.
            options["no_viewport"] = True
            options["args"] = ["--start-maximized"]
        if self.channel:
            options["channel"] = self.channel
        self.context = self.playwright.chromium.launch_persistent_context(**options)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()

        if self.load_saved_state:
            self._load_cookies()

        self.page.goto("https://www.doubao.com/chat/", wait_until="domcontentloaded", timeout=60000)
        try:
            self.page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        return self

    def _load_cookies(self):
        """加载 cookies.json 和 local_storage.json 中的登录态

        如果文件不存在则跳过——首次使用需要先运行 tools/save_cookies.py。
        """
        if not COOKIES_FILE.exists():
            print("[INFO] cookies.json not found, will use fresh login")
            return

        try:
            with open(COOKIES_FILE, 'r', encoding='utf-8') as f:
                cookies = json.load(f)
            self.context.add_cookies(cookies)
            print(f"[INFO] Loaded {len(cookies)} cookies")
        except Exception as e:
            print(f"[WARN] Failed to load cookies: {e}")

        # 加载 localStorage（部分登录态保存在这里）
        local_storage_file = DATA_DIR / "local_storage.json"
        if local_storage_file.exists():
            try:
                with open(local_storage_file, 'r', encoding='utf-8') as f:
                    local_storage = json.load(f)
                self.page.evaluate("""(items) => {
                    for (let key in items) {
                        localStorage.setItem(key, items[key]);
                    }
                }""", local_storage)
                print(f"[INFO] Loaded {len(local_storage)} localStorage items")
            except Exception as e:
                print(f"[WARN] Failed to load localStorage: {e}")

    def is_logged_in(self):
        """检测是否已登录豆包。

        PATCHED(geo): 优先以当前输入框是否可用判断；仅在找不到输入框时回退到“登录”文案。
        """
        try:
            if self.page.locator('[data-testid="chat_input_input"]').count():
                return True
            return self.page.get_by_text("登录", exact=True).count() == 0
        except Exception:
            return False

    def wait_for_input_box(self):
        """等待输入框出现并返回可编辑元素（兼容当前与旧版豆包页面）。"""
        editable = self.page.locator('[data-testid="chat_input_input"] [contenteditable="true"]').first
        if editable.count():
            editable.wait_for(state="visible", timeout=10000)
            return editable
        textarea = self.page.locator('textarea.semi-input-textarea').first
        textarea.wait_for(state="visible", timeout=10000)
        return textarea

    def send_message(self, message):
        """准备并发送一次（兼容接口）；仅执行一次发送动作。"""
        self.prepare_message(message)
        return self.send_prepared()

    def prepare_message(self, message):
        """只准备输入，不执行发送。

        PATCHED(geo): 用编辑内容而非逐键输入，避免多行文本中的换行产生 Enter 发送。
        页面重渲染导致输入节点 detached 时，允许在“尚未发送”阶段有界重定位并重填；
        换行与首尾空白规范化后要求完整匹配。
        """
        expected = _normalize_text(message)
        last_error = None
        for attempt in range(2):
            if self.detect_captcha():
                raise RuntimeError("captcha_required")
            try:
                editable = self.wait_for_input_box()
                editable.click(timeout=3000)
                self.page.wait_for_timeout(300)
                editable.fill(message, timeout=3000)
                self.page.wait_for_timeout(300)
                if _normalize_text(editable.inner_text()) != expected:
                    raise RuntimeError("input_not_filled")
                button = self.page.locator('[data-testid="chat_input_send_button"]')
                if button.count():
                    disabled = (button.first.get_attribute("aria-disabled") == "true"
                                or button.first.get_attribute("disabled") is not None)
                    if disabled:
                        # 编辑器已填入但页面尚未接受输入（发送按钮仍禁用）：仍属准备阶段，可重试。
                        raise RuntimeError("send_not_ready")
                self.page.wait_for_timeout(500)
                if _normalize_text(editable.inner_text()) != expected:
                    raise RuntimeError("input_not_filled")
                if button.count():
                    disabled = (button.first.get_attribute("aria-disabled") == "true"
                                or button.first.get_attribute("disabled") is not None)
                    if disabled:
                        raise RuntimeError("send_not_ready")
                return True
            except RuntimeError as error:
                last_error = error
                if attempt:
                    raise
                self.page.wait_for_timeout(1200)
            except Exception as error:
                last_error = error
                if attempt:
                    raise RuntimeError("input_preparation_failed") from error
                self.page.wait_for_timeout(1200)
        raise RuntimeError("input_preparation_failed") from last_error

    def send_prepared(self):
        """对已准备的输入执行恰好一次发送动作，不重试、不二次点击。"""
        button = self.page.locator('[data-testid="chat_input_send_button"]')
        if button.count():
            button.click(timeout=3000)
            return "click"
        self.wait_for_input_box().press('Enter')
        return "enter"

    def read_active_turn(self):
        """读取当前活跃消息列表中最新的“用户题干 + 该轮助手回答”。

        只返回可见、位于 message-list 内的节点；答文必须位于最新用户消息之后。
        - 消息列表尚未挂载（新会话发送前）：返回 None；
        - DOM 读取异常：返回 {"error": True}，调用方保留未决而不是推断完成或空会话。
        """
        try:
            return self.page.evaluate(_TURN_JS)
        except Exception:
            return {"error": True}


    def read_active_references(self, *, session, prompt, answer, turn_key, deadline):
        """Read citation controls for the exact completed answer within the caller's deadline."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _unknown_references()
        # Return the completed checks to the worker before its outer wait expires.
        probe_deadline = deadline - min(0.1, remaining / 5)
        expected = {"session": session, "prompt": _normalize_text(prompt), "answer": answer.strip(),
                    "turn_key": turn_key}
        try:
            snapshot = self.page.evaluate_handle(_REFERENCES_JS, expected)
            try:
                result = snapshot.json_value()
                if not result.get("bound"):
                    return _unknown_references()
                trigger = snapshot.get_property("trigger")
                try:
                    element = trigger.as_element()
                    remaining = probe_deadline - time.monotonic()
                    if element is not None and remaining > 0:
                        try:
                            element.click(timeout=max(1, int(remaining * 1000)), no_wait_after=True)
                        except PlaywrightTimeoutError:
                            result["waiting_panel"] = False
                finally:
                    trigger.dispose()
            finally:
                snapshot.dispose()
            while result["waiting_panel"] and probe_deadline - time.monotonic() > 0.02:
                try:
                    result = self.page.evaluate(_REFERENCES_JS, expected)
                except Exception:
                    break
                if not result.get("bound"):
                    return _unknown_references()
                if result["waiting_panel"]:
                    self.page.wait_for_timeout(min(60, max(0, (probe_deadline - time.monotonic()) * 1000)))
        except Exception:
            return _unknown_references()
        ordinal_counts = Counter(item["ordinal"] for item in result["panel"])
        ordinals = {item["ordinal"] for item in result["panel"]
                    if item["url"] and item["title"] and ordinal_counts[item["ordinal"]] == 1}
        for item in result["inline"]:
            if item["panel_ordinal"] not in ordinals:
                item["panel_ordinal"] = None
        result.pop("trigger", None)
        result.pop("waiting_panel", None)
        return result

    def has_messages(self):
        """当前采样视图是否已有可见的用户或助手消息。

        列表未挂载表示新会话尚未开始，按“无历史消息”处理；读取异常才保守视为有消息。
        """
        turn = self.read_active_turn()
        if turn is None:
            return False
        if turn.get("error"):
            return True
        return bool(turn.get("user") or turn.get("has_answer"))

    def current_user_text(self):
        """当前采样视图中最后一条可见用户消息的正文（列表未挂载时为空）。"""
        turn = self.read_active_turn()
        if not turn or turn.get("error"):
            return ""
        return turn.get("user", "")

    def _assistant_text(self):
        """同一轮次的最新助手答文；不混入历史或隐藏节点。"""
        turn = self.read_active_turn()
        if not turn or turn.get("error"):
            return ""
        return turn.get("answer", "")

    def _generating(self):
        try:
            return bool(self.page.evaluate(
                """() => !!document.querySelector(
                  '[data-testid*="stop"], button[aria-label*="停止"], [aria-label="停止生成"]')"""
            ))
        except Exception:
            return False

    def _captcha_visible(self):
        try:
            return bool(self.page.evaluate("""() => {
                const challenge = /请选择所有符合|请依次点击|拖动滑块|完成验证|安全验证|人机验证/;
                const excluded = '[data-testid="message-list"], [data-testid*="conversation-list"], ' +
                  '[data-testid^="chat_input"], textarea, input, [contenteditable], [role="textbox"]';
                const visible = element => {
                  const bounds = element.getBoundingClientRect();
                  if (bounds.right <= 0 || bounds.bottom <= 0 || bounds.left >= innerWidth ||
                      bounds.top >= innerHeight || !bounds.width || !bounds.height) return false;
                  for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
                    const style = getComputedStyle(ancestor);
                    if (style.opacity === '0' || style.visibility !== 'visible' ||
                        ancestor.hidden || ancestor.getAttribute('aria-hidden') === 'true') return false;
                  }
                  return true;
                };
                if (Array.from(document.querySelectorAll('[data-testid*="captcha"]')).some(element =>
                    !element.closest(excluded) && visible(element))) return true;
                const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                for (let text = texts.nextNode(); text; text = texts.nextNode()) {
                  const parent = text.parentElement;
                  if (parent && challenge.test(text.nodeValue) && !parent.closest(excluded) && visible(parent)) return true;
                }
                return Array.from(document.querySelectorAll('iframe')).some(frame =>
                  visible(frame) && !frame.closest(excluded) &&
                  [frame.title, frame.id, frame.name, frame.getAttribute('src') || '']
                    .some(value => /captcha|验证/i.test(value)));
            }"""))
        except Exception:
            return False

    def upload_file(self, file_path):
        """上传本地文件到豆包

        Args:
            file_path: 本地文件绝对路径

        Returns:
            bool: 是否成功触发上传
        """
        if not os.path.exists(file_path):
            print(f"[FAIL] File not found: {file_path}")
            return False

        try:
            # 1. 点击回形针上传按钮
            upload_btn = self.page.query_selector('button:has(svg path[d*="M17.3977"])')
            if not upload_btn:
                print("[FAIL] Upload button not found")
                return False

            upload_btn.click()
            time.sleep(0.5)
            print(f"[INFO] Upload button clicked")

            # 2. 查找弹出的 file input
            file_input = self.page.query_selector('input[type="file"]')
            if not file_input:
                print("[FAIL] File input not found")
                return False

            # 3. 注入文件
            file_input.set_input_files(file_path)
            print(f"[OK] File uploaded: {os.path.basename(file_path)}")
            return True

        except Exception as e:
            print(f"[FAIL] Upload failed: {e}")
            return False

    def detect_captcha(self):
        """检测页面是否出现验证码（仅检测并交由人工处理，不尝试绕过）。"""
        return self._captcha_visible()

    def wait_for_reply_result(self, timeout=180, idle_polls=2, poll_seconds=1.0, prompt=None):
        """等待同一轮助手回答，并以答文特定的正向完成信号判定完成。

        PATCHED(geo): 只读取当前活跃会话最新用户消息之后的助手答文；完成必须同时满足
        “该答文内存在可见完成控件”“未在生成”“文本稳定”。探测异常、无法绑定该题、
        缺少完成信号、流式未完、部分答文分别上报，均不视为 complete。
        验证码出现时立即交回控制，由调用方保留浏览器并等待人工处理。
        """
        deadline = time.time() + timeout
        expected = _normalize_text(prompt) if prompt is not None else None
        last_text = ""
        stable = 0
        probe_failed = False
        bound = False
        while time.time() < deadline:
            if self.detect_captcha():
                return {"status": "captcha_required", "answer": "", "session": "", "user": ""}
            turn = self.read_active_turn()
            if turn is None:
                # 新会话消息列表尚未挂载；继续等待，不视为探测失败。
                last_text, stable = "", 0
                time.sleep(poll_seconds)
                continue
            if turn.get("error"):
                probe_failed = True
                last_text, stable = "", 0
                time.sleep(poll_seconds)
                continue
            probe_failed = False
            if expected is not None and _normalize_text(turn.get("user", "")) != expected:
                last_text, stable = "", 0
                time.sleep(poll_seconds)
                continue
            bound = True
            answer = turn.get("answer", "")
            if not answer:
                last_text, stable = "", 0
                time.sleep(poll_seconds)
                continue
            if answer == last_text:
                stable += 1
            else:
                last_text, stable = answer, 0
            if turn.get("complete") and not turn.get("generating") and stable >= idle_polls:
                return {"status": "complete", "answer": answer, "session": turn.get("session", ""),
                        "user": turn.get("user", ""), "turn_key": turn.get("turn_key", ""),
                        "user_turn_key": turn.get("user_turn_key", "")}
            time.sleep(poll_seconds)

        turn = self.read_active_turn()
        if turn is None:
            return {"status": "unmounted", "answer": "", "session": "", "user": "",
                    "inline": [], "panel": []}
        if turn.get("error") or probe_failed:
            return {"status": "probe_failed", "answer": "", "session": "", "user": "",
                    "inline": [], "panel": []}
        answer = turn.get("answer", "")
        common = {"answer": answer, "session": turn.get("session", ""),
                  "user": turn.get("user", ""), "inline": turn.get("inline", []),
                  "panel": turn.get("panel", [])}
        if self.detect_captcha():
            return {"status": "captcha_required", **common}
        if expected is not None and not bound:
            return {"status": "turn_mismatch", **common}
        if turn.get("generating"):
            return {"status": "streaming", **common}
        if answer and not turn.get("complete"):
            return {"status": "unconfirmed", **common}
        if answer:
            return {"status": "partial", **common}
        return {"status": "timeout", **common}

    def wait_for_reply(self, timeout=180, prompt=None):
        """兼容上游签名：只有完整回答才返回成功。"""
        result = self.wait_for_reply_result(timeout=timeout, prompt=prompt)
        return result["status"] == "complete", result["answer"]

    def _extract_reply(self, page_text):
        """从完整页面文本中提取当前对话的回复内容（去除 UI 框架和历史记录）"""
        lines = page_text.split('\n')
        result = []
        in_conversation = False

        # UI 元素黑名单（这些是页面侧边栏/导航/按钮等非对话内容）
        skip_patterns = ['新对话', 'AI 创作', '云盘', '更多', '历史对话',
                        '快速', '图像生成', '超能模式', 'Beta', 'PPT 生成',
                        '帮我写作', '内容由豆包 AI 生成', '豆包',
                        '手机版对话']

        # 历史对话标题特征（短、可能是项目符号）
        skip_chars = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0']

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # 跳过 UI 元素
            if any(pattern in line for pattern in skip_patterns):
                continue

            # 跳过纯数字和项目符号开头的历史记录
            if line.isdigit():
                continue
            if len(line) <= 15 and any(line.startswith(c) for c in skip_chars):
                continue

            # 检测是否到达当前回复区域（"内容由豆包 AI 生成"之后）
            if '内容由豆包 AI 生成' in line:
                in_conversation = True
                continue

            # 在对话区域内，只保留有实质内容的行
            if in_conversation:
                if len(line) < 3:
                    continue
                result.append(line)

        # 如果没找到特定区域，返回过滤后的全部内容
        if not result:
            for line in lines:
                line = line.strip()
                if len(line) < 5:
                    continue
                if any(pattern in line for pattern in skip_patterns):
                    continue
                result.append(line)

        return '\n'.join(result)

    def get_conversations(self):
        """获取左侧对话列表

        Returns:
            list: [{'index': int, 'title': str, 'element': ElementHandle}, ...]
        """
        try:
            history_btn = self.page.query_selector('text="历史对话"')
            if history_btn:
                history_btn.click()
                time.sleep(1)
        except Exception:
            pass

        time.sleep(1)

        items = self.page.query_selector_all('[data-testid="chat_list_thread_item"]')
        conversations = []
        for i, item in enumerate(items):
            title = item.inner_text().split('\n')[0]
            conversations.append({'index': i, 'title': title, 'element': item})

        return conversations

    def switch_to_conversation(self, target):
        """切换到指定对话

        Args:
            target: 索引(int) 或 标题(str，模糊匹配)

        Returns:
            bool: 是否切换成功
        """
        convs = self.get_conversations()
        if not convs:
            print("[WARN] No conversations found")
            return False

        if isinstance(target, int):
            if 0 <= target < len(convs):
                conv = convs[target]
            else:
                print(f"[FAIL] Invalid index {target}, range: 0-{len(convs)-1}")
                return False
        else:
            matches = [c for c in convs if target in c['title']]
            if not matches:
                print(f"[FAIL] No conversation with: {target}")
                return False
            conv = matches[0]

        conv['element'].click()
        time.sleep(2)
        print(f"[OK] Switched to: {conv['title']}")
        return True

    def create_new_conversation(self):
        """创建新对话，并由调用方核对会话是否真正切换。

        PATCHED(geo): 优先使用当前页面的新建按钮，不再仅凭一次点击就认定成功。
        """
        before = self.get_current_url()
        clicked = False
        for selector in ('[data-testid="create_conversation_button"]', 'text="新对话"'):
            if self.detect_captcha():
                return False
            locator = self.page.locator(selector).first
            if locator.count():
                try:
                    locator.click(timeout=3000)
                    clicked = True
                    break
                except Exception:
                    continue
        if not clicked:
            return False
        try:
            self.page.wait_for_function("(url) => location.href !== url", arg=before, timeout=3000)
        except Exception:
            pass
        self.wait_for_input_box()
        return True

    def read_current_conversation(self):
        """只读取当前最后一条助手回答正文，不做关键词过滤。"""
        return self._assistant_text()

    def read_conversations_preview(self, n=5):
        """读取前 n 个对话的预览内容

        Args:
            n: 读取前几个对话，默认 5

        Returns:
            list: [{'index', 'title', 'content', 'preview'}, ...]
        """
        convs = self.get_conversations()
        if not convs:
            print("[WARN] No conversations found")
            return []

        results = []
        current_title = None
        try:
            current_title = convs[0]['title'] if convs else None
        except Exception:
            pass

        # 只读取前 n 个
        for i, conv in enumerate(convs[:n]):
            title = conv['title']
            print(f"[INFO] 读取对话 {i}: {title}...")

            conv['element'].click()
            time.sleep(1.5)

            content = self.read_current_conversation()
            preview = content[:200] + "..." if len(content) > 200 else content

            results.append({
                'index': i,
                'title': title,
                'content': content,
                'preview': preview
            })

            print(f"[INFO] 获取到 {len(content)} 字符")

        # 切回第一个对话
        if current_title:
            self.switch_to_conversation(0)
            print(f"[INFO] 已返回对话: {current_title}")

        return results

    def interactive_select(self):
        """交互式选择对话（命令行提示输入序号或标题）

        Returns:
            bool: 是否成功选择
        """
        convs = self.get_conversations()
        if not convs:
            print("[WARN] No conversations found")
            return False

        print("\n=== 选择对话 ===")
        for c in convs:
            print(f"  [{c['index']}] {c['title']}")
        print("  [q] 取消")

        choice = input("\n请输入序号: ").strip()
        if choice.lower() == 'q':
            print("[CANCEL] 取消选择")
            return False

        try:
            idx = int(choice)
            if 0 <= idx < len(convs):
                self.switch_to_conversation(idx)
                return True
            else:
                print(f"[FAIL] 序号 {idx} 超出范围")
                return False
        except ValueError:
            if self.switch_to_conversation(choice):
                return True
            print(f"[FAIL] 无法识别: {choice}")
            return False

    def interactive_choose_conversation(self):
        """交互式选择：创建新对话还是使用旧对话

        流程：打开浏览器 → 列出对话 → 用户选择 → 返回结果
        """
        self.launch()
        if not self.is_logged_in():
            print("[FAIL] Not logged in")
            return None

        print("\n=== 选择对话 ===")
        convs = self.get_conversations()

        print(f"\n发现 {len(convs)} 个对话：")
        for c in convs:
            print(f"  [{c['index']}] {c['title']}")
        print("  [n] 创建新对话")
        print("  [q] 取消")

        while True:
            choice = input("\n请选择: ").strip().lower()

            if choice == 'q':
                print("[CANCEL] 取消")
                return None

            if choice == 'n':
                print("[INFO] 创建新对话...")
                try:
                    new_conv_btn = self.page.query_selector('text="新对话"')
                    if new_conv_btn:
                        new_conv_btn.click()
                        time.sleep(2)
                        print("[OK] 新对话已创建")
                        return "new"
                    else:
                        print("[WARN] 未找到新对话按钮")
                except Exception as e:
                    print(f"[WARN] 创建新对话失败: {e}")
                return None

            try:
                idx = int(choice)
                if 0 <= idx < len(convs):
                    self.switch_to_conversation(idx)
                    return convs[idx]['title']
                else:
                    print(f"[FAIL] 序号 {idx} 超出范围 (0-{len(convs)-1})")
            except ValueError:
                print("[FAIL] 请输入序号或 n/q")

    def interactive_select_and_send(self, message):
        """选择对话并发送消息

        Args:
            message: 要发送的消息

        Returns:
            tuple: (success, reply_text) 或 (None, None) 如果取消
        """
        result = self.interactive_choose_conversation()
        if result is None:
            return None, None

        if result == "new":
            conv_title = "新对话"
        else:
            conv_title = result

        print(f"\n[INFO] 在「{conv_title}」中发送消息...")
        self.send_message(message)
        print("[INFO] 等待回复...")

        success, reply = self.wait_for_reply()

        if success:
            print(f"\n=== 豆包回复 ===\n{reply}\n")
        else:
            print("\n[WARN] 未收到有效回复")

        return success, reply

    def interactive_chat(self):
        """交互式聊天（不关闭浏览器，持续对话）

        流程：
        1. 选择对话
        2. 输入消息
        3. 发送并等待回复
        4. 循环或退出（输入 q 退出，s 切换对话）
        """
        self.launch()
        if not self.is_logged_in():
            print("[FAIL] Not logged in")
            return

        print("\n=== 豆包自动化 - 交互模式 ===")
        print("浏览器已打开，可以随时查看")
        print("输入 q 退出，输入 s 切换对话\n")

        current_conv = None

        while True:
            if current_conv is None:
                print("\n--- 选择对话 ---")
                if self.interactive_select():
                    convs = self.get_conversations()
                    current_conv = convs[0]['title'] if convs else None
                else:
                    continue

            print(f"\n[当前对话: {current_conv}]")
            print("输入 q 退出，输入 s 切换对话")
            message = input("请输入消息: ").strip()

            if message.lower() == 'q':
                print("\n[BYE] 再见！")
                break

            if message.lower() == 's':
                current_conv = None
                continue

            if not message:
                print("[WARN] 消息不能为空")
                continue

            print("\n[INFO] 发送中...")
            self.send_message(message)
            print("[INFO] 等待回复...")

            success, reply = self.wait_for_reply()

            if success:
                print(f"\n=== 豆包回复 ===\n{reply}\n")
            else:
                print("\n[WARN] 未收到有效回复")

    def save_conversation(self, title, reply=""):
        """保存当前对话到 Markdown 文件"""
        safe_title = title[:20].replace('/', '_').replace('\\', '_').replace(':', '_')
        filename = f"conversation_{safe_title}.md"
        filepath = PROJECT_DIR / filename

        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(f"# {title}\n\n")
            if reply:
                f.write(f"## 最新回复\n\n{reply}\n\n")
            f.write("---\n")

        print(f"[OK] Saved to: {filename}")
        return filepath

    def get_current_url(self):
        """获取当前页面的 URL（对话 URL）"""
        return self.page.url

    def save_conversation_url(self, title=None):
        """保存当前对话 URL 到本地 conversations.json

        为什么要存 URL：每次启动浏览器默认是新对话，
        通过 URL 跳转可以恢复到历史对话。

        Args:
            title: 对话标题（可选，不传则尝试从页面推断）

        Returns:
            str: 保存的 URL
        """
        url = self.get_current_url()

        if not title:
            try:
                page_text = self.page.inner_text('body')
                lines = page_text.split('\n')
                for line in lines[:10]:
                    line = line.strip()
                    if line and len(line) > 2 and len(line) < 50:
                        title = line
                        break
            except Exception:
                title = "未命名对话"

        convos = []
        if CONVERSATIONS_FILE.exists():
            try:
                with open(CONVERSATIONS_FILE, 'r', encoding='utf-8') as f:
                    convos = json.load(f)
            except Exception:
                convos = []

        # 检查是否已存在
        for c in convos:
            if c['url'] == url:
                c['title'] = title
                break
        else:
            convos.append({
                'title': title,
                'url': url,
                'saved_at': time.strftime('%Y-%m-%d %H:%M:%S')
            })

        with open(CONVERSATIONS_FILE, 'w', encoding='utf-8') as f:
            json.dump(convos, f, ensure_ascii=False, indent=2)

        print(f"[OK] URL已保存: {title}")
        print(f"     {url}")
        return url

    def get_saved_conversations(self):
        """获取本地保存的所有对话 URL"""
        if not CONVERSATIONS_FILE.exists():
            return []
        try:
            with open(CONVERSATIONS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []

    def goto_conversation_by_url(self, url):
        """通过 URL 直接跳转到指定对话"""
        try:
            self.page.goto(url, wait_until='networkidle', timeout=30000)
            time.sleep(2)
            print(f"[OK] 已跳转到: {url}")
            return True
        except Exception as e:
            print(f"[FAIL] 跳转失败: {e}")
            return False

    def switch_to_saved_conversation(self, index_or_title):
        """跳转到已保存的对话

        Args:
            index_or_title: 索引(int) 或 标题(str)
        """
        convos = self.get_saved_conversations()
        if not convos:
            print("[WARN] 没有已保存的对话")
            return False

        if isinstance(index_or_title, int):
            if 0 <= index_or_title < len(convos):
                target = convos[index_or_title]
            else:
                print(f"[FAIL] 索引超出范围 (0-{len(convos)-1})")
                return False
        else:
            matches = [c for c in convos if index_or_title in c['title']]
            if not matches:
                print(f"[FAIL] 未找到包含 '{index_or_title}' 的对话")
                return False
            target = matches[0]

        return self.goto_conversation_by_url(target['url'])

    def close(self):
        """关闭浏览器和 Playwright"""
        try:
            if self.context:
                self.context.close()
        except Exception as e:
            print(f"[WARN] Close context error: {e}")
        try:
            if self.playwright:
                self.playwright.stop()
        except Exception as e:
            print(f"[WARN] Stop playwright error: {e}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def send(conv_title, message):
    """快速发送消息（切换对话 + 发送 + 等待回复）

    Args:
        conv_title: 对话标题（模糊匹配），传空字符串则在当前对话发送
        message: 要发送的消息
    """
    with DoubaoBrowser() as browser:
        browser.launch()

        if not browser.is_logged_in():
            print("[FAIL] Not logged in")
            return

        browser._message_sent = False

        if conv_title:
            browser.switch_to_conversation(conv_title)

        browser.send_message(message)
        print(f"[INFO] Waiting for reply...")

        success, reply = browser.wait_for_reply()

        if success:
            print(f"\n豆包回复:\n{reply}")
            browser.save_conversation(conv_title or "未命名", reply)
        else:
            print("[WARN] No reply received")

        return reply


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description='豆包浏览器自动化')
    parser.add_argument('action', choices=['send', 'list', 'switch', 'save'],
                        help='操作类型')
    parser.add_argument('target', nargs='?', help='对话标题或索引')
    parser.add_argument('message', nargs='?', help='消息内容（send 时需要）')

    args = parser.parse_args()

    with DoubaoBrowser() as browser:
        browser.launch()

        if args.action == 'list':
            convs = browser.get_conversations()
            print("\n=== 对话列表 ===")
            for c in convs:
                print(f"  [{c['index']}] {c['title']}")

        elif args.action == 'switch':
            if args.target:
                try:
                    idx = int(args.target)
                    browser.switch_to_conversation(idx)
                except ValueError:
                    browser.switch_to_conversation(args.target)

        elif args.action == 'send':
            conv = args.target or ""
            msg = args.message or ""
            if not msg:
                print("[FAIL] Message required")
            else:
                if conv:
                    browser.switch_to_conversation(conv)
                browser.send_message(msg)
                success, reply = browser.wait_for_reply()
                if success:
                    print(f"\n豆包回复:\n{reply}")

        elif args.action == 'save':
            if args.target:
                browser.switch_to_conversation(args.target)
            time.sleep(2)
            browser.save_conversation(args.target or "未命名")
