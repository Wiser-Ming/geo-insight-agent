# Vendored upstream: doubao-playwright-skill

## 来源

| 项 | 值 |
|---|---|
| 仓库 | https://github.com/zynieie/doubao-playwright-skill |
| 固定提交 | `c106ee9e139f7e1b4122b15e7a8a495c0886d784`（2026-06-16，`docs: polish README and USAGE wording`） |
| 引入时间 | 2026-11-30 |
| 许可证 | Apache-2.0（见本目录 `LICENSE`） |
| 引入方式 | 完整源码 vendoring（复制上游文件，不带 `.git`） |

上游原始文件清单：

```
.gitignore
cookies.example.json
doubao_bot.py
doubao_controller.py
doubao_core.py
doubao_manager.py
quick_send.py
requirements.txt
README.md
LICENSE
docs/COOKIE_GUIDE.md
docs/SETUP.md
docs/USAGE.md
examples/basic_chat.py
tools/save_cookies.py
```

## 本地修改（相对上游 `c106ee9`）

所有修改都以 `PATCHED(geo)` 注释标记，仅覆盖下列文件：

### `doubao_core.py`

| 修改 | 原因 |
|---|---|
| 删除 `taskkill /F /IM chrome.exe`，`close_chrome()` 改为空操作 | 上游会强制结束用户所有 Chrome 进程，可能造成数据丢失；集成后只允许管理自身创建的专用浏览器 |
| 移除 `--disable-blink-features=AutomationControlled` | 不引入规避平台检测/风控的参数 |
| `launch()` 不再调用 `close_chrome()`；新增 `data_dir`、`channel`、`load_saved_state` 参数 | 使用项目私有数据目录与专用浏览器通道；默认只依赖持久化 Profile 保持登录 |
| `PROJECT_DIR` 不再用于运行数据；`COOKIES_FILE`/`CONVERSATIONS_FILE`/`local_storage.json` 指向私有数据目录 | 敏感登录态不得写入源码目录 |
| 输入框改为优先 `[data-testid="chat_input_input"] [contenteditable="true"]`，保留旧 `textarea.semi-input-textarea` 回退 | 上游仅支持旧版豆包 DOM |
| 发送拆分为 `prepare_message()` + `send_prepared()`；`send_message()` 仅作兼容包装 | 区分“可重试的准备”和“最多一次的真实发送”；删除上游第二次点击 |
| `prepare_message()` 只在发送前重定位/重填，换行与首尾空白规范化后要求完整匹配；`send_prepared()` 每次调用只执行一次点击或一次 Enter，不重试 | 一次槽位最多一个发送动作；结果不明由上层保留未决 |
| `prepare_message()` 用编辑内容填充（`fill`）而不是逐键输入 | 多行题干中的换行不得产生 Enter 键事件并触发提前发送；重填保持幂等 |
| 新增 `read_active_turn()`：只读 `message-list` 内可见节点，取最新用户消息及其后第一条助手消息；答文、答内链接与参考链接均来自该节点 | 回执、答文和引用必须属于同一活跃会话的同一轮；隐藏节点和历史答文不得复用 |
| `read_active_turn()`/`has_messages()` 区分“消息列表尚未挂载”（返回 `None`，按新会话无历史处理）与“DOM 读取异常”（返回 `error`，保守视为有消息/未决）；`wait_for_reply_result` 对未挂载返回 `unmounted` | 真实新会话可在首条消息发送后才挂载消息列表，不得因此提前拦截发送 |
| `wait_for_reply_result(prompt=...)` 要求当前用户题干与冻结槽位完整匹配；完成必须有该答文内可见完成控件（`message_action_bar`/`message_action_copy`/`message_action_regenerate`），同时未生成且文本稳定 | 仅凭文本稳定或无停止标记不得判定完成；探测异常、缺少完成标记、题干不匹配分别返回 `probe_failed`/`unconfirmed`/`turn_mismatch` |
| 完成控件按真实页面状态过滤：只认 `message_action_copy`/`message_action_regenerate`，且计算样式 `opacity>0.1`、`pointer-events!=none` | 生成中的操作栏为 `opacity-0 pointer-events-none` 且没有复制/重新生成按钮，不能作为完成证据 |
| `prepare_message()` 在填入并复核后还检查发送按钮未禁用，并间隔 500ms 复核文本仍在；新建会话后调用方先等待 1.2s 稳定 | 真实页面在新建会话后仍会重渲染，过早填入会导致按钮禁用或内容丢失，点击成为空动作 |
| 新增 `has_messages()`、`current_user_text()` | 采样开始校验新会话为空；回执要求当前视图的完整用户题干匹配 |
| 发送按钮在 `send_prepared()` 中点击 `[data-testid="chat_input_send_button"]`，无按钮时回退一次 Enter | 当前豆包需要点击发送按钮；两种方式互斥且总共最多一次 |
| `detect_captcha()` 增加当前验证码文案与 `[data-testid*="captcha"]` 检测 | 上游标记覆盖不到实机验证码 |
| `read_current_conversation()` 只返回助手正文 | 避免把历史对话或侧边栏当作回答 |
| `create_new_conversation()` 优先 `[data-testid="create_conversation_button"]`，点击后等待 URL 变化 | 当前页面结构；调用方仍需自行核验独立会话 |

### `doubao_manager.py` / `doubao_bot.py` / `tools/save_cookies.py`

| 修改 | 原因 |
|---|---|
| 删除 `taskkill` 调用（改为空操作/无调用） | 不终止用户浏览器 |
| 移除自动化隐藏启动参数 | 不规避平台检测 |
| 运行数据目录改为 `DOUBAO_SKILL_DATA_DIR` 或 `~/.doubao-skill` | 不向源码目录写 cookies / session / profile |

## GEO Adapter 语义（GEO-FIX-001 / R1）

- `collect`：健康检查 → 新建会话并确认 `has_messages()==false` → `prepare_message()`（只准备、可有界重定位）
  → 权限/租约/意图回调 → `send_prepared()` 恰好一次 → 以**稳定后的数字会话 URL** 且**当前视图完整用户题干**确认回执
  → `after_submit(session)` → 等待 `complete`。真实页会先把新会话放在 `/chat/local_*` 再跳到 `/chat/<数字>`；
  只有后者作为回执身份。侧栏首个链接不再作为回执；无法确认时以 `submission_unconfirmed` 保留未决。
- 单次尝试共享一个单调截止时间：准备、意图、发送、回执、导航、等答、最终取证都受同一票据约束。
  发送前超时为零动作；发送后超时保留意图和已确认回执；超期到达的完整答文不生成观测。
- 等答与引用只使用 `read_active_turn()` 返回的同一会话、同一轮数据；答文/引用与回执会话不一致时
  以 `session_changed` 拒绝。只有该答文内出现正向完成控件且文本稳定才返回 `complete`。
- `reconcile`：导航到已知会话 URL，要求最终 URL 与该 URL 一致、当前视图题干完整匹配，然后等待
  `complete`；`streaming`/`unconfirmed`/`probe_failed`/`partial`/`timeout`/重定向分别返回不同原因，
  均不写正式观测。
- 题干比较规范：统一 `\r\n`/`\r` 为 `\n` 并去掉首尾空白，其余逐字完整匹配；子串不算匹配。

## 生产启用范围

GEO Insight Agent 只通过 `src/geo_insight/collection/skill_adapter.py` 使用本模块的以下能力：

`launch()` / `is_logged_in()` / `create_new_conversation()` / `send_message()` /
`wait_for_reply_result()` / `read_current_conversation()` / `get_current_url()` /
`detect_captcha()` / `close()`。

以下上游能力**不注册**为 Agent 工具，也不在自动采样中调用：文件上传、历史私人对话批量归档、
`read_conversations_preview()`、交互式选择、`save_cookies.py`、`doubao_bot.py` 的聊天入口。

## 上游升级方式

1. 拉取目标提交到临时目录并核对 `git log`、`LICENSE` 与文件清单；
2. 用本文件列出的补丁点逐一重新应用，新增补丁必须在此登记原因；
3. 运行 `tests/test_skill_adapter.py` 与受控 DOM 夹具；
4. 更新本文件的提交 SHA、引入时间与修改清单；
5. 不覆盖 `PROJECT_HANDOFF.md` 中记录的真实采验收状态。
