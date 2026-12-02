<div align="center">

# GEO Insight Agent

**让 AI 搜索中的品牌表现，转化为有依据、可执行、可复测的营销行动。**

从回答采集、信源研究到策略制定、内容生成与官网优化，在一个工作台完成 GEO 研究。

[English](README.md) · [快速开始](#快速开始) · [系统架构](docs/architecture.md) · [Agent 工作流](docs/agent-workflow.md) · [配置指南](docs/configuration.md)

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![LangGraph](https://img.shields.io/badge/Agent-LangGraph-173554)
![Knowledge Retrieval](https://img.shields.io/badge/Knowledge-Hybrid_RAG-0F766E)

</div>

![成都离婚律师推荐的真实研究工作台](assets/live/01-overview.jpg)

*真实运行：成都离婚律师推荐 · 已入库 10 条回答 · 成果待专业审核。*

## 项目介绍

GEO（Generative Engine Optimization，生成式引擎优化）关注企业与内容如何在 AI 生成的回答中被理解、提及和引用。对于实际业务，仅知道“品牌出现了几次”还不够：团队需要理解回答推荐了谁、引用了什么、企业缺少哪些信息，以及接下来应该修改哪个页面、撰写什么内容、选择什么发布渠道。

GEO Insight Agent 是围绕这条业务链构建的研究与决策工具。它将授权平台上的回答、公开网页、品牌统计和专业知识组织为可回查的依据，再生成具体的行动方案、文章、官网修改建议和复测计划。

适用于品牌营销人员、内容运营团队、企业官网负责人，以及需要为客户交付研究和执行方案的 GEO 服务团队。当前消费端网页采集集成面向豆包；专业知识与业务证据分别管理，便于核对策略的事实基础和方法来源。

## 一次真实运行，看完整链路

下面展示项目中保存的一次豆包研究：**5 个问题 × 2 轮，10 条回答入库，形成 3 项诊断、7 项知识依据、2 项策略，以及文章和官网修改方案。**

![真实采集问题与回答入库状态](assets/live/02-sampling.jpg)

随后将问题与回答转成分组统计、来源分析和业务诊断。推荐意图 6 条与知识咨询 4 条分别统计，尚未核对的品牌提取保留其状态。

![真实分析发现与来源口径](assets/live/03-analysis.jpg)

策略进一步落实为具体页面的修改对照和可阅读的内容成果。下图是该次研究保存的官网方案；对外内容仍需专业审核与企业确认。

![真实官网优化方案](assets/live/07-website.jpg)

[按顺序查看九张真实运行截图、文章正文与结果摘要 →](docs/live-walkthrough.md)

## 它帮助解决什么问题

| 业务问题 | 工作台提供的回答 | 可交付成果 |
| --- | --- | --- |
| 用户向 AI 询问某类服务时，品牌是否出现？ | 按冻结的问题与轮次采样，查看提及、推荐、引用及其统计口径 | 采样记录、指标快照、回答明细 |
| 为什么值得研究这家企业？ | 结合出现情况、业务匹配、主体资料和可研究差距，解释目标选择依据 | 企业研究、目标机会、对比参照 |
| AI 回答依赖哪些信息？ | 区分回答内引用与参考来源面板，核对页面内容、主体和服务信息 | 信源分析、网页证据、事实缺口 |
| 下一步具体应该做什么？ | 将业务诊断与专业方法关联，明确动作、前提、渠道、负责人角色和验收方式 | 可执行策略清单 |
| 内容怎么写、官网怎么改？ | 根据已通过审查的策略生成文章，并对实际采集页面给出前后对照 | 完整文章、页面修改方案、发布条件 |
| 实施后如何判断有效？ | 保留基线问题、样本成员和指标定义，安排相同条件下的复测 | 复测问题集与评估计划 |

## 一条贯通的研究流程

以“成都离婚律师推荐”为例，输入目标并选择豆包、题数与轮次后，工作台会围绕以下问题逐步展开研究：

1. **建立采样计划**：将目标展开为可独立回答的问题，区分推荐需求与知识需求，固定本轮采样条件。
2. **采集真实回答**：在授权浏览器中逐题发问，保存回答、可见引用、时间和采样状态；需要人工验证时暂停并提示接管。
3. **分析品牌与信源**：展示出现的机构、推荐情况、引用来源与统计成员，解释已确认信息和待核对信息。
4. **研究具体企业**：核对企业身份、官网与服务资料，识别可研究的机会，建立后续策略使用的业务事实。
5. **检索专业方法**：针对诊断查找 GEO 方法与原文，判断适用平台、实施条件和限制。
6. **形成执行策略**：把“发现的问题”转成“为什么做、做什么、在哪里做、如何验收”的行动清单。
7. **生成业务成果**：整理研究答复、完整文章、官网修改方案、渠道条件和复测计划。
8. **继续核对与修改**：从结论打开原始依据，或指定一篇文章、一个官网方案提出修改要求并保存新版本。

律师服务只是一个使用场景。具体内容始终围绕实际问题、可获取资料和行业要求生成；法律等专业领域的对外内容应由相应专业人员审核。

![从采集到人工实施的业务全流程](assets/visuals/business-flow.png)

<details>
<summary>展开原有 Agent 技术流程图</summary>

![Agent 研究与交付流程](assets/diagrams/workflow.svg)

</details>

## 交付的不只是分析结论

### 企业与信源诊断

研究结果将平台观察、网页事实和模型判断分别表达。用户可以看到候选企业为什么进入研究、哪些页面支持其服务能力、哪些信息仍然缺失，以及缺口如何影响策略。一次网页访问失败会保留为研究状态，不会成为“企业没有这项服务”的结论。

品牌分析保留分子、分母和实际样本成员；推荐题与知识题分别处理。尚未完成核对的抽取结果保留审核状态，避免把未知误读为未出现。引用分析区分回答正文中的引用和来源面板中的页面，便于理解不同证据能支持什么。

### 可执行的营销策略

策略围绕具体诊断组织，并绑定企业事实和专业方法。每项行动说明预期解决的问题、实施前提、执行步骤、适用渠道与验收方式。来源于专业资料的方法保留原文位置和适用范围，方便团队在实施前核对。

信源分析与发布规划分别处理：一个网站被 AI 引用，可以成为研究线索；是否适合作为发布渠道，还需要核对主体权限、平台规则和内容条件。自有官网、可申请的外部渠道以及条件尚未确认的渠道会分别呈现。

### 内容与官网优化

文章围绕用户问题、企业事实和已审查策略生成完整正文。官网方案以实际采集的页面为对象，提供对应位置的原文与建议修改，帮助编辑人员理解修改意图。针对标题等局部修改，系统保留不相关的既有内容。

首页支持对指定文章或官网方案继续提出修改要求。修订沿用本轮证据、策略和费用上限，保存新的成果与报告版本，方便比较与回查。对外发布和线上网站修改由用户审核后执行。

### 可比较的复测计划

复测方案保留基线问题、平台、轮次和样本口径，让后续实施效果可以在可比条件下检查。分析指标与业务结果分别看待：品牌提及、推荐或引用的变化需要真实复测，线索和转化则需要结合企业自身数据评估。

## 围绕研究任务组织的工作台

![内置示例的工作台交互演示](assets/demo.gif)

| 区域 | 用户可以完成的工作 |
| --- | --- |
| 底部输入区 | 输入研究问题、选择采集平台与采样条件，查看当前模型和本轮费用 |
| 中央研究线程 | 持续查看采集、研究、知识检索、策略审查和成果生成的业务进展 |
| 最终研究答复 | 从关键发现进入执行建议、内容成果和复测安排 |
| 成果工作区 | 阅读文章、官网前后对照、行动步骤和方法依据，并提出局部修改要求 |
| 证据详情 | 从结论回查回答、网页片段、指标成员或专业资料原文 |
| 历史研究 | 返回已保存的研究任务、报告与成果版本 |

进展来自服务端记录的实际阶段事件。人工验证、资料不足和预算停止等情况会给出对应状态，便于用户决定下一步。

<details>
<summary>查看内置示例的企业研究、知识依据、策略、官网和文章界面</summary>

### 企业研究

![企业研究示例](assets/screenshots/target.png)

### 专业方法与原文依据

![知识检索示例](assets/screenshots/knowledge.png)

### 行动策略

![执行策略示例](assets/screenshots/strategy.png)

### 官网前后对照

![官网优化示例](assets/screenshots/website.png)

### 内容成果

![完整文章示例](assets/screenshots/article.png)

</details>

## 系统架构

系统采用本地工作台、Agent 应用、独立知识服务和本地存储的结构。FastAPI 提供页面、业务接口与事件流；LangGraph 协调采集、统计、研究及交付；知识库在独立 Python 环境中提供原文和方法检索。

![直观的系统分层架构](assets/visuals/system-map.png)

这张图按用户层、Agent 层、数据与知识层、外部服务层阅读。豆包访问、公开网页研究和模型请求由相应适配器承担；知识服务通过本地只读桥接接入。

<details>
<summary>展开原有容器与服务技术架构图</summary>

![系统容器与服务架构](assets/diagrams/containers.svg)

</details>

| 层次 | 核心组件 | 主要职责 |
| --- | --- | --- |
| 交互层 | 原生 HTML / JavaScript | 研究线程、底部输入、成果阅读、证据回查、修订与人工接管 |
| 应用层 | FastAPI、SSE | 项目范围内的请求处理、状态读取、持久化事件推送与访问控制 |
| 编排层 | LangGraph | 组织阶段依赖、策略审查、有界补检和局部重写 |
| 业务层 | 采集、统计、研究、策略与交付服务 | 将平台回答和公开资料转成诊断、策略及内容成果 |
| 模型层 | DeepSeek 适配器 | 目标理解、信息抽取、诊断、策略写作与语义审查 |
| 知识层 | 独立知识服务、混合检索 | 文档切片、向量与全文检索、方法卡和原文定位 |
| 数据层 | SQLite、本地证据文件、LanceDB | 运行与费用记录、统计快照、成果版本、证据血缘及知识索引 |
| 工具接口 | 项目范围内的只读 MCP 工具 | 向兼容客户端提供受控的证据与知识读取能力 |

模型承担理解与生成，程序负责统计口径、证据标识、引用校验、权限、预算与版本约束。主应用通过本地 JSON-lines 桥接独立知识环境；MCP 是另外提供的只读工具接口。

[查看完整架构说明与六类图示 →](docs/architecture.md)

## 知识驱动与双证据链

策略需要回答两个问题：**企业为什么需要这项行动，以及专业方法为什么适用于这个问题。**

- **业务依据**来自平台回答、品牌统计和公开页面，支持对企业现状与问题的判断。
- **方法依据**来自专业资料及原文片段，支持行动设计、适用条件和评估方式。

知识服务提供向量检索、关键词/全文检索与 RRF 融合。Agent 根据诊断构造检索问题，再回查原文、核对引用和知识版本，并审查平台与行业适用范围。结构化方法卡可帮助定位方法，原始片段用于核对具体表述。

![业务依据与方法依据如何支撑成果](assets/visuals/evidence-map.png)

<details>
<summary>展开原有知识检索技术流程图</summary>

![知识检索与策略依据](assets/diagrams/knowledge.svg)

</details>

检索相关性与方法适用性分别判断。Google、Bing 等平台的公开指南按其适用范围使用，不能直接解释为豆包的内部排序规则。完整方法见[知识库指南](docs/knowledge-base.md)。

## 数据化与可溯源

每个阶段保留能够支持下一步判断的数据，而不是只保存最后一篇报告。

| 数据对象 | 保存内容 | 核对方式 |
| --- | --- | --- |
| 采样计划 | 问题、意图分组、平台、轮次和运行条件 | 对照本轮采样任务与槽位 |
| 回答观察 | 实际问题、回答、时间、可见引用状态和原件摘要 | 打开对应采样记录 |
| 指标快照 | 计算结果、分子/分母成员和审核覆盖 | 回查样本与统计定义 |
| 企业事实 | 页面来源、原文片段与采集状态 | 对照网页证据 |
| 专业方法 | 来源、切片位置、引用、适用范围和知识版本 | 回查资料原文 |
| 策略与成果 | 使用的诊断、事实、方法及修订关系 | 从文章或官网方案反向追溯 |
| 运行记录 | 阶段事件、请求尝试、费用占用和停止原因 | 查看本轮运行状态 |

报告与成果采用版本化引用。导出材料包含清单和摘要，便于核对文件完整性；原始采样、专业依据与后续修改可以沿证据关系连接。详见[证据追溯说明](docs/evidence-lineage.md)。

## 快速开始

需要 **Python 3.12** 和 [uv](https://docs.astral.sh/uv/)。

~~~bash
git clone https://github.com/Wiser-Ming/geo-insight-agent.git
cd geo-insight-agent
uv sync --locked
uv run --locked playwright install chromium
uv run --locked geo-insight init --project geo-case --data-dir data/local
uv run --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
~~~

打开[示例工作台](http://127.0.0.1:8768/?demo=1)体验完整界面，无需模型密钥。打开[研究工作台](http://127.0.0.1:8768/)进入自己的研究空间。页面由主服务直接提供，无需另行启动前端。

### 配置真实研究

将 `.env.example` 复制为 `.env`，填写自己的模型、费用上限、知识库和浏览器配置：

| 配置项 | 用途 |
| --- | --- |
| DEEPSEEK_API_KEY | 本人的模型服务密钥 |
| DEEPSEEK_BASE_URL、DEEPSEEK_MODEL | 模型服务地址与模型名称 |
| GEO_LIVE_MODEL_PROJECT | 与启动参数一致的项目标识 |
| GEO_LIVE_MODEL_COST_MICROS | 单次运行的费用上限，单位为微元 |
| GEO_COLLECTION_BROWSER_CONFIG | 本地浏览器与授权配置记录 |
| GEO_COLLECTION_PROFILE_ROOT | 准备浏览器时使用的数据根目录，详见配置指南 |
| GEO_KNOWLEDGE_HOME、GEO_KNOWLEDGE_PYTHON | 已构建知识库的位置及独立环境解释器 |

例如将 GEO_LIVE_MODEL_COST_MICROS 设置为 1500000，表示单次研究费用上限为 ¥1.50。模型请求会先进行预算预留；已用费用、预留和暂不能确认的费用分别记录。额度不足时保留已完成成果，停止新增付费请求。

使用以下命令显式加载环境文件：

~~~bash
uv run --env-file .env --locked geo-insight serve --project geo-case --data-dir data/local --port 8768
~~~

Windows 也可使用启动脚本，明确指定独立知识环境：

~~~powershell
.\start-workbench.ps1 -Port 8768 -ModelCostMicros 1500000 `
  -KnowledgeHome .\knowledge_base -KnowledgePython .\knowledge_base\.venv\Scripts\python.exe
~~~

### 准备采集浏览器

在取得平台与账号所需授权后，创建专用浏览器配置：

~~~bash
uv run --locked geo-insight collect prepare --project geo-case --data-dir data/local --account-alias my-account
~~~

完成登录后，按[配置指南](docs/configuration.md)绑定可见账号、填写本地授权 JSON 并运行预检。采集中如出现验证码，工作台会暂停并提示操作；在实际浏览器中用鼠标完成验证，再在工作台输入“已验证”恢复检查与采样。

### 构建知识库

知识服务使用独立环境，可根据来源目录导入有权使用的资料。以下命令以目录中一个公开指南为例：

~~~bash
uv sync --project knowledge_base --locked
uv run python scripts/fetch_knowledge_sources.py --source G03
uv run --project knowledge_base --locked geo-kb build --only G03 --no-llm
uv run --project knowledge_base --locked geo-kb search "helpful reliable content" --mode keyword --json
~~~

--no-llm 构建原文检索，不调用付费模型提炼方法卡；首次使用本地嵌入模型可能需要下载权重。将主应用的知识目录与解释器指向该环境后，即可连接检索服务。来源管理、方法卡及检索模式见[知识库指南](docs/knowledge-base.md)。

## 使用与部署说明

- 消费端采集使用本人已获授权的账号和专用浏览器；登录与验证码由用户完成。
- 默认以回环地址提供本地工作台。需要访问令牌时配置 GEO_INSIGHT_WORKBENCH_TOKEN，不要直接公开无认证服务。
- 模型费用按单次运行管理；知识库的可选付费方法提炼需要单独配置。
- 内容与官网方案在审核后由用户实施；工具保留依据和版本，帮助团队交接与复测。
- AI 回答存在随机性，策略效果应通过实施后的可比采样及业务指标评估。

## 技术栈与项目目录

| 技术 | 用途 |
| --- | --- |
| Python 3.12、FastAPI、Pydantic | 应用服务、接口和数据约束 |
| LangGraph、SQLite Checkpointer | 阶段编排与检查点 |
| Playwright | 授权网页采样与浏览器交互 |
| DeepSeek | 结构化理解、诊断、写作和语义审查 |
| haiku.rag 适配、sentence-transformers、LanceDB | 本地知识处理与混合检索 |
| SQLite、本地文件存储 | 业务记录、费用、证据与成果版本 |
| HTML、JavaScript、SSE、MCP | 用户工作台、事件流和只读工具接入 |

~~~text
geo-insight-agent/
├── src/geo_insight/
│   ├── web/           # 工作台、业务 API 与事件流
│   ├── agent/         # 研究编排、模型调用与知识驱动策略
│   ├── collection/    # 采样计划、浏览器采集与人工验证
│   ├── analytics/     # 抽取、指标与统计口径
│   ├── casework/      # 公开资料研究
│   ├── delivery/      # 策略、内容、官网与报告版本
│   ├── knowledge/     # 独立知识环境桥接
│   └── core/          # 数据存储、范围与引用
├── knowledge_base/    # 独立知识服务与来源目录
├── skills/            # Agent 阶段规范
├── third_party/       # 浏览器工具及上游说明
├── tests/             # 自动化检查
├── docs/              # 架构与使用说明
└── assets/            # 界面示例与可编辑架构图
~~~

本地检查命令：

~~~bash
uv run --locked pytest -q
uv run python scripts/verify_release.py
~~~

## 文档导航

| 文档 | 主要内容 |
| --- | --- |
| [系统架构](docs/architecture.md) | 系统上下文、容器分层、核心模块、知识与数据边界 |
| [真实运行图解](docs/live-walkthrough.md) | 九张真实截图串起采样、分析、诊断、策略、文章与官网成果 |
| [Agent 工作流](docs/agent-workflow.md) | 阶段输入输出、策略审查、人工验证和成果修订 |
| [证据追溯](docs/evidence-lineage.md) | 指标口径、双证据关系、版本与导出 |
| [指标与复测](docs/evaluation.md) | 可见度指标、审核覆盖、基线与效果比较 |
| [运行配置](docs/configuration.md) | 模型、预算、浏览器、知识环境与访问设置 |
| [知识库指南](docs/knowledge-base.md) | 来源导入、索引构建、检索和原文回查 |
| [界面说明](docs/ui-design.md) | 工作台布局与成果阅读方式 |

## 许可证

本项目采用 [Apache-2.0](LICENSE) 许可证。第三方组件说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
