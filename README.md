# Customer-Agent

电商 AI 客服桌面应用，基于 PyQt6 构建，支持**拼多多**与**抖音（抖店）**双渠道接入，集成大模型与本地知识库，实现买家消息的自动接收、理解与回复。

> **同作者产品：[回柚](https://huiuai.cn/?utm_source=github&utm_medium=readme&utm_campaign=customer_agent&utm_content=readme_top)**
>
> 贴在聊天窗口旁边的话术面板和 AI 助手，适合由客服选择话术、确认回复的工作方式。支持 Windows 和 macOS；本地话术功能免费，团队版提供 AI 推荐与协作。

## 下载安装

> 普通用户无需配置 Python 环境，直接下载安装包即可使用。

**当前仓库尚未发布 Release**，请按下方「安装」与「构建 Windows 安装包」自行从源码构建。

发布流程就绪后，安装包会出现在仓库 **Releases** 页面的 **Assets** 中，文件名形如 `Agent-Customer-Setup-<版本号>.exe`（约 100 MB），双击运行即可安装：

- 安装到用户目录，**无需管理员权限**
- 双击安装向导（中文）→ 桌面快捷方式 → 装完即用
- 安装包已内置 Playwright 驱动，添加账号时自动调用本机已安装的 **Chrome 或 Edge** 浏览器完成登录，无需额外安装 Playwright 或 Chromium

## 功能特性

### 渠道接入

| 渠道 | 接收方式 | 发送方式 | 说明 |
| --- | --- | --- | --- |
| 拼多多 | 浏览器桥（默认）/ WebSocket | HTTP API | 浏览器桥复用已登录会话，规避风控；同账号双登录会互踢，需纯 WebSocket 时把 `pinduoduo_use_bridge` 设为 `false` |
| 抖音 / 抖店 | 飞鸽 WebSocket（Pigeon 协议）优先，飞鸽网页桥兜底 | Pigeon 协议 / 页面 DOM 操作 | 网页桥由 Playwright 驱动本机 Edge，持久 profile 保登录；首次扫码后长期有效 |

### 核心能力

- **AI 智能回复**：自研 Agent 框架（不依赖 Agno），多轮工具调用 + 会话上下文管理 + 上下文自动压缩
- **双知识库体系**：产品知识库 + 客服知识库，分别检索商品信息与售后 / 物流 / 退款等政策
- **向量检索（RAG）**：jieba 关键词召回与向量语义召回混合，SQLite 为事实来源、Chroma 为派生索引，索引损坏可重建
- **商品知识自动同步**：从平台 API 拉取商品列表，调用多模态 LLM 提取产品知识入库
- **买家图片理解**：买家发送的图片以 image_url 内容块交给多模态模型，图片信息跨会话历史存活
- **关键词转人工**：自动识别用户意图，支持关键词触发转人工；转人工后 AI 进入静默期（默认 4 小时），避免与人工作答冲突
- **消息队列处理**：按账号隔离的异步队列 + 处理器链（预处理 → 关键词 → AI → 兜底）
- **自动重连机制**：WebSocket 连接支持断线自动重连和心跳检测
- **多账号多店铺**：每个账号在独立后台线程运行，配置与状态互不干扰

### AI Agent 可用工具

| 工具名称 | 功能描述 | 副作用 |
| --- | --- | --- |
| `get_shop_products` | 获取店铺商品列表（含价格、库存），用于主动推荐及库存查询 | 否 |
| `send_goods_link` | 向用户发送商品卡片链接，`goods_id` 必须使用列表中的真实商品 ID | 是 |
| `get_product_knowledge` | 查询指定商品的详细知识（成分、规格、用法、价格等） | 否 |
| `search_customer_service_knowledge` | 搜索客服知识库（商品介绍、售后、物流、退换货等） | 否 |
| `query_order_status` | 按买家 UID 直接拉取该买家在本店的订单，支持按订单号精确定位 | 否 |
| `transfer_conversation` | 将当前会话转接给人工客服 | 是 |

## 环境要求

- Python >= 3.11（`.python-version` 锁定 3.11）
- Windows 操作系统（打包为 exe 后可在 Windows 上独立运行）
- 首次登录需本机已安装 Chrome 或 Edge

## 安装

项目使用 [uv](https://docs.astral.sh/uv/) 管理依赖（`uv.lock` 已锁定版本）：

```bash
# 安装依赖并创建虚拟环境
uv sync

# 需要构建能力时（PyInstaller）
uv sync --extra build
```

> 虚拟环境由 uv 创建，默认不包含 `pip`。如需使用 pip，请自行创建标准 venv 后执行 `pip install -e .`。

## 启动

```bash
python app.py
```

启动后主界面包含五个页面：**自动回复**、**关键词管理**、**账号管理**、**知识库**、**日志管理**，以及底部的**设置**。

## 配置

首次运行后会生成 `config.json`（已被 `.gitignore` 排除，不会进入版本库）。推荐在「设置 → LLM 模型配置」中填写 API Key；示例、日志和 CI 都不需要环境变量，也不包含真实密钥。

### LLM 模型配置

应用通过 LiteLLM 直接调用 Chat Completions，不需要单独启动 LiteLLM Proxy。设置页提供以下六个供应商：

| 设置页供应商 | LiteLLM 路由前缀 | 默认 Base URL | Base URL 规则 |
| --- | --- | --- | --- |
| DeepSeek | `deepseek/` | `https://api.deepseek.com` | 可留空使用默认值，或填写 HTTPS 覆盖 |
| 火山引擎 | `volcengine/` | `https://ark.cn-beijing.volces.com/api/v3` | 可留空使用默认值，或填写 HTTPS 覆盖 |
| OpenAI-compatible | `openai/` | 无 | 必须填写符合 Chat Completions 约定的 HTTPS Base URL；模型名可任意填写 |
| Kimi/Moonshot | `moonshot/` | `https://api.moonshot.cn/v1` | 可留空使用默认值，或填写 HTTPS 覆盖 |
| 智谱/Z.AI | `zai/` | `https://open.bigmodel.cn/api/paas/v4` | 可留空使用默认值，或填写 HTTPS 覆盖 |
| Qwen/DashScope | `dashscope/` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | 可留空使用默认值，或填写 HTTPS 覆盖 |

每个供应商都需要手动填写模型标识和 API Key。OpenAI-compatible 不会套用内置供应商的模型命名规则；例如可以填写组织内部模型名和其 HTTPS 端点。

端点安全规则：远程端点必须使用 HTTPS 并保持证书校验；带账号密码的 URL、云实例元数据 / 链路本地地址和跨主机重定向会被拒绝。本地或私有端点（如本机或局域网内的 Ollama、LM Studio，可使用 HTTP）只有在设置页明确选择「允许本地或私有端点」后才可使用。使用自定义端点或能力未知的模型调用工具时，设置页会显示未验证状态并要求基于当前供应商、模型、端点和工具策略确认；明确不支持工具调用的模型不能启用，应用不会静默关闭工具。

旧版本没有 `llm.provider` 的配置会在加载时迁移：历史 Ark / 火山引擎端点迁移为 `volcengine`，其他无法识别的自定义端点迁移为 `openai_compatible`，模型名、端点和 API Key 保持不变。API Key 使用 Windows DPAPI 保护后落盘（形如 `dpapi:v1:...`），明文不会写入配置文件。

保存成功只更新新的 profile。已经运行的账号继续使用自己的 profile 快照，需要按现有账号停止 / 重新启动流程后才会使用新配置。

### 向量检索配置

向量检索使用**独立于聊天模型**的配置段 `embedding`，因为聊天侧的能力校验会把 embedding 模型判为「不支持工具调用」而拒绝。

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `enabled` | `false` | 是否启用向量检索；关闭时退化为 jieba 关键词召回 |
| `vector_backend` | `auto` | `auto` 优先 Chroma、不可用时降级 numpy；`chroma` 缺失即报错；`numpy` 直接读 SQLite 向量 |
| `model_name` | 空 | embedding 模型名，如 `BAAI/bge-m3` |
| `api_key` / `api_base` | 空 | 留空时复用 `llm` 段的对应值 |
| `allow_local_endpoint` | `false` | 允许 http 与本地 / 私有网络端点 |
| `dim` | `0` | 向量维度，`0` 表示按首次返回自动记录 |
| `top_k` / `min_score` | `5` / `0.35` | 向量召回数量与最低余弦相似度 |
| `query_timeout` / `build_timeout` | `1.5` / `60.0` | 在线查询与离线建库单批超时（秒） |
| `batch_size` | `32` | 离线建库时每批文本数量 |

设置页的「向量检索配置」卡片提供参数编辑、连通性自检与索引健康度，并支持重建索引。设计原则是 **SQLite 中的 `knowledge_chunks` 永远完整可读，Chroma 索引丢失可以重建**。

### 数据隐私

产品知识同步与图片理解会把必要的商品文本和图片发送给所选供应商。供应商侧的数据保留、训练、跨境传输和隐私政策由用户与供应商自行确认；应用不会声称可以控制供应商的留存策略，也不会发送 API Key、Cookie、授权头或内部 profile 字段。图片 URL 在交给供应商前会做协议层校验，挡掉内网、回环、链路本地与元数据地址。

## 使用流程

1. **账号管理**：添加店铺账号，扫码登录（复用本机 Chrome / Edge）
2. **知识库**：导入产品知识与客服知识（支持 Markdown、PDF、DOCX、XLSX、CSV），或从平台 API 同步商品知识
3. **关键词管理**：维护触发转人工等行为的关键词
4. **自动回复**：在账号卡片上点「开始回复」，该账号进入独立后台线程处理消息
5. **日志管理**：查看运行日志，排查消息收发与工具调用问题

## 开发规范

### 新增 / 修改接口前

1. **先用 curl 或 Python 脚本测试接口**，确认真实请求参数、请求头、响应结构
2. **根据实际响应结构修改解析代码**，不要凭猜测写字段名
3. **修改后用 mock 数据或真实调用验证解析逻辑**

> 例如：修改 `product_manager.py` 的商品列表接口时，先用 curl 测试接口，确认数据在 `result.onSaleGoods` 字段而非 `result.goodsList`，字段名为驼峰 `goodsId` 而非下划线 `goods_id`，价格单位是「分」需除以 100 转换为「元」

### 测试

```bash
# 运行全部测试
uv run pytest -q

# 或使用虚拟环境中的解释器
.venv\Scripts\python.exe -m pytest -q
```

测试覆盖渠道消息解析、订单查询、发送结果校验、LLM 客户端与传输、RAG 管线、知识库作用域、设置页交互、抖音飞鸽桥去重与重启恢复等场景。

## 构建 Windows 安装包

在 Windows 上运行：

```bash
python scripts/build_win_exe.py --clean
```

该命令会依次完成：

1. 用 PyInstaller 打包应用（产物 `dist/AgentCustomer/`，含内置 Playwright 驱动）
2. 调用 Inno Setup 压缩为单个安装程序（产物 `dist/installer/Agent-Customer-Setup-<版本号>.exe`）

版本号自动从最近的 git tag 读取（去掉前导 `v`），也可用环境变量 `APP_VERSION` 指定。

> 若仅需 PyInstaller 的 onedir 目录、不生成安装程序，加 `--skip-installer`。

更多构建脚本说明见 [`scripts/README.md`](scripts/README.md)。

### CI 自动构建

推送 `v*` 格式的 tag 会触发 GitHub Actions 自动构建并发布 Release：

```bash
git tag v1.4
git push origin v1.4
```

CI 会先执行语法检查、`unittest discover` 与 `pytest`，全部通过后才打包，产物 `Agent-Customer-Setup-<版本号>.exe` 自动上传到该 tag 对应的 Release 页。

## 项目结构

```text
Customer-Agent/
├── Agent/                      # AI 代理模块（自研 Agent 框架）
│   └── CustomerAgent/
│       ├── custom/             # LLM 客户端、会话管理、工具执行器、多模态组装
│       └── tools/              # Agent 工具集（商品/知识/订单/转人工/渠道路由）
├── Channel/                    # 渠道集成
│   ├── pinduoduo/              # 拼多多：浏览器桥 + WebSocket
│   │   ├── core/               # 连接、生命周期、状态、消息处理拆分模块
│   │   └── utils/API/          # 拼多多 API 封装
│   └── douyin/                 # 抖音 / 抖店：Pigeon 协议 + 飞鸽网页桥
│       ├── core/               # 连接、生命周期、状态、消息处理
│       └── utils/API/          # 抖店 API 封装
├── Message/                    # 消息处理（队列 + 处理器链）
│   ├── core/                   # consumer / handlers / queue
│   └── handlers/               # 预处理器、关键词处理器、AI 处理器
├── bridge/                     # 桥接模块（Context / Reply / Sender）
├── core/                       # 核心服务（DI 容器、连接状态、会话状态）
├── database/                   # 数据库（SQLAlchemy 模型、知识服务、商品同步）
├── service/                    # 服务层（账号、关键词、索引、向量存储、文档解析）
├── ui/                         # PyQt6 用户界面
├── utils/                      # 工具模块（日志、LLM 供应商、密钥存储、路径等）
├── scripts/                    # 构建、索引与抓包脚本
├── tests/                      # 测试用例
└── app.py                      # 应用入口
```

> `docs/`、`tools/reverse_probe/`、`user_data/`、`temp/` 等本地资料已被 `.gitignore` 排除，不进入版本库。

## 技术栈

| 类别 | 技术 |
| --- | --- |
| UI 框架 | PyQt6 + pyqt6-fluent-widgets |
| AI 框架 | 自研 Agent 框架 + LiteLLM 直接异步调用 |
| 数据库 | SQLAlchemy + SQLite |
| 向量检索 | ChromaDB（派生索引）+ numpy 降级，jieba 关键词召回 |
| 中文分词 | jieba（知识库检索） |
| Token 统计 | tiktoken |
| 异步通信 | asyncio + websockets + aiohttp |
| 浏览器自动化 | Playwright（驱动本机 Chrome / Edge） |
| 文档解析 | pypdf + python-docx + openpyxl + xlrd |
| 日志 | Loguru |
| 配置 | Pydantic v2 |

## 同作者产品：回柚

如果你的客服工作以人工接待为主，可以看看回柚：它贴在现有聊天窗口旁边，让客服更快找到话术，并参考 AI 建议完成回复。

- **常用话术随手可用**：文字、图片和附件点选发送，支持快捷键。
- **AI 给建议，客服确认发送**：根据商品知识和店铺规则生成带依据的回复，可修改后再发送（团队版）。
- **好回复沉淀给团队**：支持话术同步、客服提交和主管审核（团队版）。
- **Windows / macOS 都能用**：macOS 支持 Apple 芯片；本地话术功能免费，不登录也能使用。

<a href="https://huiuai.cn/?utm_source=github&amp;utm_medium=readme&amp;utm_campaign=customer_agent&amp;utm_content=readme_demo">
  <img src="assets/huiyou/reply-demo.gif" alt="回柚界面演示：识别买家问题、给出带依据的 AI 建议、客服确认填入聊天框" width="340">
</a>

*界面演示中的买家、商品和话术均为演示数据。AI 推荐和团队协作属于团队版，可在官网了解功能与试用方式。*

**[了解回柚并下载免费本地版](https://huiuai.cn/?utm_source=github&utm_medium=readme&utm_campaign=customer_agent&utm_content=readme_intro)**

## License

MIT
