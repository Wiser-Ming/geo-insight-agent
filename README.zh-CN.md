# GEO Insight Agent

**面向生成式搜索优化的证据驱动型 AI 研究与营销决策智能体。**

[English](README.md) · [架构](docs/architecture.md) · [工作流](docs/agent-workflow.md) · [评估与限制](docs/evaluation.md)

![合成演示的研究工作台](assets/screenshots/workspace.png)

> **早期版本 v0.1.0。** 全部展示图和内置演示均明确标注 **Synthetic Demo**，不是真实企业的营销效果。原创代码采用 [Apache-2.0](LICENSE)，第三方组件保留各自许可证。

## 从“给建议”到“交付可以核对的行动”

普通对话可以回答“应该做内容营销”。实际业务还需要回答：为什么选这家企业？问题在哪里？网页原文支持什么？专业方法是否适用？具体发布到哪里？什么内容可以交给专业人员审核？

本项目把真实 AI 回答、品牌与信源统计、企业研究、GEO 知识检索、策略审查、文章及官网改稿串在同一条证据链中。缺资料、审查失败或预算不足时保留有效成果和具体原因，不用通用模板代替业务验收。

## 看一次完整交互

![实际界面操作的合成演示](assets/demo.gif)

左侧管理历史研究；中央展示研究线程、真实事件和结论；底部输入目标、采集平台与采样条件，同时显示模型与费用。点击成果卡片，在可收起的右侧工作区查看企业诊断、专业方法、执行步骤、文章、官网方案与复测计划。证据通过独立侧栏回查。

<details><summary>更多界面，均为 Synthetic Demo</summary>

![合成目标与竞品分析](assets/screenshots/target.png)
![合成知识方法与原文定位](assets/screenshots/knowledge.png)
![合成策略执行步骤](assets/screenshots/strategy.png)
![合成官网前后对照](assets/screenshots/website.png)
![合成完整文章](assets/screenshots/article.png)

</details>

## 业务流程与技术价值

![架构及双证据链](assets/architecture.svg)

```mermaid
flowchart LR
  A[用户目标] --> B[授权豆包真实观测]
  B --> C[品牌与信源分析]
  C --> D[营销机会与目标筛选]
  D --> E[官网及竞品调查]
  E --> F[业务诊断]
  F --> G[专业知识与原文回查]
  G --> H[策略及质量审查]
  H --> I[文章/官网/渠道/复测]
  B -. 企业依据 .-> I
  G -. 方法依据 .-> I
```

- **真实观察与确定性统计**：新会话采样，区分推荐题与知识题、面板来源与答内引用；分子、分母、未知成员和审核覆盖可回查。
- **有机会意识的目标选择**：综合本次出现情况、业务匹配、主体证据、公开资料和可研究差距；未知维度不记作零。
- **证据缺口驱动研究**：按缺口进行有限搜索与网页核对，失败不会变成企业事实。
- **Agentic RAG**：按具体诊断主动检索专业方法，回查原始片段并记录适用范围、排除原因与知识版本。
- **双证据约束**：每项正式策略同时绑定企业事实与专业方法，而非报告末尾附几篇论文链接。
- **有界反馈与恢复**：LangGraph 条件路由、逐项审查、针对性补检，保留已通过项和局部成果。
- **MCP 与运行时 Skills**：只读知识工具与阶段规范有实际调用回执；网页和文献中的文本没有执行权限。
- **真实过程可见**：SSE 事件转为业务进展；不展示私有思维链，不使用定时器伪造进度。
- **费用与版本可审计**：每次请求先预留，未知费用保守占用；报告、工件和原件保留版本与血缘。

DeepSeek负责意图理解、抽取、诊断、策略写作与语义审查；程序负责证据范围、字面引用、统计、权限与预算。前端为原生 HTML/JavaScript，FastAPI 同时提供 API 与静态页面，没有引入 React 或新的后端框架。

## 快速开始：无需密钥的合成演示

准备 Python **3.12** 与 [uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Wiser-Ming/geo-insight-agent.git
cd geo-insight-agent
uv sync --locked
uv run --locked playwright install chromium
uv run --locked geo-insight init --project geo-case --data-dir data/local
uv run --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
```

打开 [本机合成演示](http://127.0.0.1:8768/?demo=1)。演示不调用豆包、模型或搜索服务，不需要原有数据库和账号。打开根路径进入空白真实工作台。无需单独启动前端；无认证模式只绑定回环地址。

## 真实运行配置

把 `.env.example` 复制为 `.env`，填写自己的模型密钥、明确的单次费用上限、独立知识库位置及本人已获授权的浏览器配置。使用 `uv run --env-file .env ...` 显式加载。Windows 启动脚本也可读取用户已有环境变量。

```powershell
.\start-workbench.ps1 -Port 8768 -ModelCostMicros 1500000 `
  -KnowledgeHome .\knowledge_base -KnowledgePython .\knowledge_base\.venv\Scripts\python.exe
```

这里明确设置的是每次运行 **¥1.50 上限**，不代表必定能完成全部流程。请求预留超限时会停止；估算消耗与无法核算的占用分别记录。不要把单次上限误认为多个运行的合计额度。

豆包采样需要本人取得平台访问许可、有效本地记录、账号绑定和专用浏览器。发行版不携带任何登录态或授权文件。出现验证码时暂停采样，由人用鼠标在浏览器完成，输入“已验证”后再检查并恢复。详见[配置文档](docs/configuration.md)。

## 知识库复现

独立目录包含解析、切片、向量/全文/混合检索、结构化方法卡与原文回查代码。发行版只含来源目录与构建脚本，不上传论文全文、书籍、私有培训资料、索引及提炼文本。

```bash
uv sync --project knowledge_base --locked
uv run python scripts/fetch_knowledge_sources.py --source G03
uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm
uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json
```

下载须遵守原站条款；脚本不绕过访问限制。`--no-llm` 仅构建原文检索，不进行付费方法提炼。完整设置及重建限制见[知识库文档](docs/knowledge-base.md)。

## 实际评估与边界

详见[评估记录](docs/evaluation.md)，明确区分工程测试、真实运行、业务质量、行业审核和尚未验证的营销效果。不能用通过的测试数量代替营销质量，也不能把一次 A/B 对照解释为普遍有效。

当前有限追问可按 Run ID 查看已保存的方法、文章、官网和复测；首页支持对指定文章或官网稿件提出修改要求，沿用本轮证据、已审核策略与费用上限，保存新稿和新报告版本，保留其他成果。任意多轮研究尚未开放。公开页面不证明企业已拥有发布账号；条件式渠道仍需确认权限及费用。文章和官网方案仍需行业专业审核，工具不会自动发布或修改线上网站。

平台回答存在随机性。Google/Bing 指南仅在其适用范围内作参考，不等同于豆包内部规则。方案不保证推荐率、排名、引用或收入提升，实际效果需要企业实施后按冻结条件重新采样。

## 开发与目录

```bash
uv run --locked pytest -q
```

`src/geo_insight` 为主工程；`skills` 为阶段业务规范；`knowledge_base` 为独立知识服务；`third_party` 保留浏览器 Skill 上游来源及许可；`tests` 为受控测试和本地 HTML；`docs` 为公开技术文档；`assets` 为原创图与合成演示。

后续重点是竞品研究覆盖、渠道规则覆盖、更丰富的局部修订交互和前瞻效果评估，不能把路线图当作已完成能力。

## 许可及致谢

主工程及独立知识服务的原创代码采用 [Apache-2.0](LICENSE)；第三方说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。交互研究参考 Deep Agents UI、Agent Chat UI、assistant-ui、OpenHands 与 AG-UI；没有复制其品牌、截图或应用代码。
