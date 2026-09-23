# AcademicTranslate Agent

面向学术论文和技术手册的 PDF 翻译工作台。系统结合原生 PDF 坐标、页面图像和大语言模型翻译，在原文页面上回填译文，并提供逐页预览、双语对照和 PDF 导出。目前主要面向英文到中文的文档翻译。

## 个人空间与自定义翻译

- 注册/登录后只显示本人上传文档；预览、下载、结果和删除接口均检查归属。
- 上传不再自动翻译；详情页支持页码范围（如 `1-3,5,8-10`），未选页保留原文。
- “我的术语库”支持新增、编辑、删除不翻译的词汇，任务启动时固定快照。
- 模型配置改为用户私有，旧全局密钥不向新账户开放。
- 删除会移除原文、译文及相关页面文件；正在处理的任务不可删除。
- 账户及权限使用 MySQL（DATABASE_URL），开发可使用 SQLite；旧文档默认无归属、不可见。

详细设计、数据库配置及接口见 [个人空间与选页翻译](docs/个人空间与选页翻译.md)。

## 主要功能

| 功能 | 说明 |
| --- | --- |
| 文档上传 | 单文件或批量上传 PDF，每个文件不超过 100 MB；支持查看任务状态和删除文档 |
| 逐页展示 | 每页完成翻译、校验及排版后即可阅读；任务失败时保留已完成页面 |
| 阅读与对照 | 原文、译文、双语对照模式，支持翻页和缩放；预览直接渲染实际 PDF |
| 固定导航 | 顶部提供翻译列表、历史记录、模型配置和当前文档详情标签 |
| 译文导出 | 文档完成且输出可用后，点击“导出译文”并确认下载，文件名为 `原文件名_chinese.pdf` |
| 模型配置 | 配置模型服务、模型名称、Base URL、API Key、输出长度、字体等，并测试连接 |
| 版面处理 | 识别标题、正文、目录、字段列表、图标、公式等，按类型选择回填策略 |
| 内容保护 | 校验数字、单位、引用和图表编号；保护已识别的公式、图片及命令等内容 |
| 问题追踪 | 页底折叠展示处理结果；详细 QA、排版判断和耗时保存在结果文件及日志中 |

## 项目架构

前端负责上传和阅读，后端负责文档编排，模型服务负责样式辅助识别与翻译。文档和版面状态保存在本地文件中；账户、会话、文档归属及个人术语使用 MySQL（开发可用 SQLite）。当前不依赖 Redis 或独立任务队列。

```mermaid
flowchart TD
    UI[React + TypeScript 阅读工作台] --> API[FastAPI 文档与模型接口]
    API --> Agent[DocumentAgent 任务编排]
    Agent --> Parser[PDFParser 原生文本与坐标解析]
    Parser --> Pipeline[有界逐页处理流水线]
    Pipeline --> Layout[规则与模型辅助样式识别]
    Layout --> Translate[页面视觉翻译 / 文本翻译]
    Translate --> QA[覆盖检查、回退与修复]
    QA --> Composer[PDFComposer 试排与回填]
    Composer --> Guard[文字、图片与保护区检查]
    Guard --> Publish[按页发布与全文组装]
    Publish --> Store[本地 PDF、JSON 与页面缓存]
    Store --> API
    Layout --> LLM[OpenAI 兼容模型服务]
    Translate --> LLM
    QA --> LLM
```

技术栈：前端使用 React 19、TypeScript、Vite 和 React Router；后端使用 FastAPI、Pydantic 与 asyncio；PDF 解析和回填使用 PyMuPDF，辅助图像及公式处理使用 Pillow、NumPy 和 Matplotlib；模型请求通过 OpenAI 兼容客户端发送。

### 核心模块

| 模块 | 主要职责 |
| --- | --- |
| `frontend/src/pages/` | 翻译列表、历史记录、文档详情、模型配置 |
| `backend/app/api/` | 上传、任务启动、进度查询、页面预览、下载和模型配置接口 |
| `agents/orchestrator.py` | 固定任务模型配置，编排解析、翻译、QA、逐页发布和最终组装 |
| `agents/layout_annotator.py` | 结合规则及模型识别样式；默认仅对不确定区域调用模型 |
| `agents/vision_translator.py`、`translator.py` | 页面视觉翻译和文本翻译/回退 |
| `agents/page_repair.py` | 对页面中的问题区块进行修复尝试 |
| `services/pdf_parser.py`、`semantic_builder.py` | 提取文本、字体、行框及图片信息，构建可翻译区块和段落结构 |
| `services/layout_strategy.py`、`document_structure.py` | 选择排版策略，识别命令、字段列表和目录等结构 |
| `services/translation_validation.py`、`qa.py`、`protection.py` | 校验译文覆盖、受保护标记、数字、单位、引用和科学符号 |
| `services/pdf_composer.py` | 在原 PDF 副本中替换文字，试排译文，检查元素保留情况 |
| `services/pdf_fonts.py`、`toc_layout.py`、`math_layout.py` | 中文字体、目录排版、换行与数学内容处理 |
| `services/page_pipeline.py`、`pdf_runtime.py` | 有界页面并发、按序消费结果，以及原生 PDF 操作串行保护 |
| `services/llm.py` | 模型配置、请求限流、超时、重试与耗时记录 |
| `services/layout_rebuild.py` | 将已有译文重新绑定到新解析的区域，支持不调用模型的重排 |

### 翻译处理流程

1. **上传并解析**：保存源文件，提取文字、行框、字号和图片等信息，识别需保护的内容。
2. **识别样式**：使用规则处理明确的结构，对不确定区域结合页面图像进行模型判断，生成样式及排版策略。
3. **翻译区块**：配置可用视觉模型时采用页面视觉翻译；否则使用文本流程。通过区块 ID 将译文绑定回原区域。
4. **校验与回退**：检查空译文、遗漏、受保护内容及结构；对问题区域尝试文本回退或修复，记录仍未解决的问题。
5. **实际试排**：按标题、正文、目录、字段列表等策略回填，利用允许的空白并在字号下限内调整。无法安全容纳的内容保留原文。
6. **发布结果**：单页通过检查后按页序发布。全部完成后组装全文，校验保存后的文件，再开放导出。

每次翻译生成独立的 `translation_run_id`，避免重试时混用上一轮页面。模型配置在任务开始时固定，任务中途修改配置不会改变该任务的模型快照。

### 版面与内容保护

- **段落与双栏**：结合行坐标和缩进识别自然段落；不将整栏无条件合并为一个段落。
- **单行正文**：原文文字的紧包围框不直接等同于可用栏宽；在有相邻段落依据时利用同栏右侧空白，同时避开其他文字、图片和栏边界。
- **字段列表**：Library、Cell、View、Application 等字段分别起行，长字段值允许自动换行。
- **命令和路径**：保留已识别的命令及字面内容，例如 `tar xfz ...`、`cd ...`；周围操作说明仍可翻译。
- **目录**：检查条目数量与页码；仅在条目对应关系完整时补回缺失页码，避免错误覆盖相邻行。
- **图片和行内图标**：保留原图片对象，区分固定在列表前的图标和随文字排布的图标，并检查图片实例是否缺失。
- **公式与科学内容**：保护已识别的公式区域，检查数字、单位、上下标、引用及图表编号；部分视觉翻译中的符号差异作为告警记录。
- **输出校验**：检查页数、尺寸、文字完整性、区域重叠及已识别保护区的像素。保护内容受损时阻止发布；不适合安全回填的区块保留原文并说明原因。

自动检查不能替代人工语义审校，也不代表任意 PDF 都能完全保真。“保留原文”会出现在处理结果中，不会被当作成功翻译隐藏。

### 性能策略

- 默认同时准备 2 页，模型请求并发上限为 3；页面按顺序发布，PDF 原生操作使用串行保护。
- 明确的样式优先用规则识别；复用有效译文及重复内容缓存，减少模型请求。
- 模型请求设置超时、总预算和有限重试，日志记录排队与请求耗时。
- 字体数据及页面渲染使用缓存；全文输出执行字体优化。
- 详情页运行期间约每 2 秒查询轻量进度接口，仅结果版本变化时拉取完整结果；完成或失败后停止定时轮询。
- 列表存在运行任务时约每 3 秒刷新，否则约每 15 秒刷新。

## 目录结构

```text
Translate-Agent/
├── backend/
│   ├── app/
│   │   ├── agents/          # 文档编排、样式识别、翻译与修复
│   │   ├── api/             # 文档与模型接口
│   │   ├── core/            # 环境配置与日志
│   │   ├── models/          # 数据结构
│   │   └── services/        # PDF、排版、校验、模型请求与并发
│   ├── tests/               # 单元和 PDF 回归测试
│   ├── data/                # 运行时数据，首次运行后生成
│   ├── .env.example
│   └── requirements.txt
├── frontend/
│   ├── src/                 # React 页面、阅读组件、API 与样式
│   └── checks/              # 浏览器检查脚本
├── scripts/                 # Windows 初始化、启停、重启和状态查询
├── docs/                    # 设计方案与问题修复记录
├── .runtime/                # 本地服务日志及 PID
├── manage.bat
└── README.md
```

## Jenkins 部署（Linux，无 Docker）

仓库已提供 [Jenkinsfile](Jenkinsfile)，在 Jenkins 中选择 Pipeline from SCM，脚本路径保持 `Jenkinsfile` 即可加载构建、测试和部署流程。默认部署到当前执行节点 `sh-AI-WS121`，前端与 API 共用 `9010` 端口。节点依赖、权限及操作说明见 [Jenkins 部署文档](docs/Jenkins部署.md)。

## 快速开始

### 环境准备

- Python 3.13（根目录 `pyproject.toml` 声明 `>=3.13`）；后端依赖以 `backend/requirements.txt` 为准。
- Node.js 20.19+（20.x）或 22.12+；当前 Vite 包的要求为 `^20.19.0 || >=22.12.0`。
- 可访问的模型服务及 API Key；视觉翻译需要模型支持图片输入。
- 中文字体：当前字体处理优先查找 Windows 字体，可使用微软雅黑或宋体配置。其他系统需自行准备字体并验证排版效果。

### Windows 项目管理脚本

在项目根目录执行：

```bat
manage.bat setup
manage.bat start
manage.bat status
```

停止或重启：

```bat
manage.bat stop
manage.bat restart
manage.bat restart backend
```

PowerShell 也可执行 `.\scripts\manage.ps1 start`。详细说明见 [本地项目管理脚本](docs/本地项目管理脚本.md)。

- 前端：<http://127.0.0.1:5173>
- API 文档：<http://127.0.0.1:9010/docs>
- 健康检查：<http://127.0.0.1:9010/api/health>
- 日志：`.runtime/backend.log`、`.runtime/frontend.log`

首次打开后，在“模型配置”中填写连接信息并测试，然后返回翻译列表上传 PDF。完成后进入详情页阅读或导出译文。

### 手动启动

后端，在一个 PowerShell 窗口中执行：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# 仅首次初始化时执行，已有 .env 时保留原配置
Copy-Item .env.example .env
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 9010
```

前端，在另一个窗口中执行：

```powershell
cd frontend
npm install
npm run dev
```

前端开发服务器将 `/api` 请求代理至本机后端 `9010` 端口。默认监听 `0.0.0.0`；局域网设备可访问 `http://<服务机器的局域网 IP>:5173`，需要系统防火墙允许访问。

当前服务提供账户登录及个人数据隔离；个人模型编辑接口仅向已登录的配置所有者返回完整配置。不要直接作为公开互联网服务部署。页面图像和待译文字会发送给配置的模型服务，本地存储不等于完全离线翻译。

## 配置说明

个人模型配置通过界面保存到数据库 `personal_model_configs`；新账户没有模型密钥，需要在自己的模型配置页面填写。API Key 不应提交到版本库。采样温度在服务端固定为 `0`，`.env.example` 中遗留的 `LLM_TEMPERATURE` 不控制实际请求。

以下性能参数可在 `backend/.env` 中配置，修改后重启后端：

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `PAGE_CONCURRENCY` | `2` | 单任务页面准备并发，范围 1–3 |
| `LLM_CONCURRENCY` | `3` | 模型请求并发上限，范围 1–12 |
| `LLM_TIMEOUT_SECONDS` | `120` | 模型请求超时（秒） |
| `LLM_REQUEST_BUDGET_SECONDS` | `150` | 模型调用总时间预算（秒） |
| `LLM_MAX_RETRIES` | `1` | 请求重试次数，范围 0–2 |
| `LAYOUT_ONLY_UNCERTAIN` | `true` | 仅对不确定区域请求模型辅助样式识别 |
| `DATA_DIR` | `./data` | 数据目录，相对后端工作目录解析 |

提高并发受模型服务限流、网络、内存和 PDF 排版速度影响，不保证等比例提速。

## 数据与诊断

默认数据位于 `backend/data/`：

```text
data/
├── documents.json                 # 文档索引、状态与进度
├── llm_config.json                # 模型配置
└── docs/{doc_id}/
    ├── source.pdf                 # 原文
    ├── layout.json                # 区块坐标、结构与样式
    ├── result.json                # 译文、QA 和排版报告
    ├── translated.pdf             # 最终译文
    └── runs/{run_id}/page-{n}.pdf  # 当前/历史运行的逐页输出
```

`result.json` 中的 `layout_report` 记录排版策略、实际字号、保留原文原因、区块处理结果和保护检查等信息。排查问题时，应同时检查源文件、对应页的区块数据、译文及最终渲染，不只依赖模型输出文字。

代码或样式策略更新后，可以通过维护接口 `POST /api/documents/{id}/rebuild-layout` 复用已有译文重排，不产生模型调用。该接口要求任务已完成，当前用户详情页不显示重排按钮。重排不能补回本来缺失的译文；翻译和重排也不是可在服务重启后自动恢复的持久任务队列。

## API 摘要

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/api/documents/upload` | 上传一个 PDF，批量上传由前端逐个发起 |
| `GET` | `/api/documents` | 文档列表 |
| `GET` / `DELETE` | `/api/documents/{id}` | 详情 / 删除文档及关联文件 |
| `POST` | `/api/documents/{id}/translate` | 启动翻译 |
| `GET` | `/api/documents/{id}/progress` | 轻量进度及结果版本 |
| `GET` | `/api/documents/{id}/layout` | 布局区块 |
| `GET` | `/api/documents/{id}/result` | 译文与处理报告 |
| `GET` | `/api/documents/{id}/pages/{page}.png?kind=source` | 原文页面预览；`kind=target` 为译文 |
| `GET` | `/api/documents/{id}/source.pdf` | 原文 PDF |
| `GET` | `/api/documents/{id}/translated.pdf` | 下载完成且可用的译文 |
| `POST` | `/api/documents/{id}/rebuild-layout` | 维护用途：复用译文重排 |
| `POST` | `/api/documents/{id}/blocks/{source_id}/retranslate` | 维护用途：区块重译或手动替换 |
| `POST` | `/api/documents/chat` | 文档问答接口，当前主界面未提供入口 |
| `GET` / `PUT` | `/api/llm/config` | 查询 / 保存模型配置 |
| `POST` | `/api/llm/test` | 测试模型连接 |

请求体和完整接口定义以运行中的 `/docs` 为准。个人术语管理接口为 `/api/terminology`，详见上方个人空间说明。

## 测试与验证

后端测试，在 `backend/` 下运行：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试覆盖翻译完整性、增量发布、重试隔离、样式策略、段落、目录、命令、字段换行、单行宽度以及图片保护。部分真实 PDF 回归测试依赖本地样本，样本不存在时会跳过。

前端构建，在 `frontend/` 下运行：

```powershell
npm run build
```

`frontend/checks/pdf-browser-check.mjs` 提供依赖本地样本和运行中服务的浏览器检查；使用前请核对脚本中的目标文档与运行参数。涉及排版的修改还应渲染目标页，检查截图与最终 PDF 的实际效果。

### 选页解析优化

选页翻译只解析本次所选页的文字、坐标、图片和字体；未选页直接保留原页或已有译文。
仅在翻译失败、需要页级修复时，按需解析相邻页作为上下文；这些页面不加入本次翻译，且同一任务内复用解析结果。
日志 `parse_start.pages` 记录初始解析范围，`context_parse_start.pages` 记录补充上下文范围。
最终导出的 PDF 仍保留完整页数，因此原页复制和全文合并仍有开销。

### 翻译过程诊断日志

每次翻译生成独立的 UTF-8 JSONL 文件：`DATA_DIR/docs/<doc_id>/runs/<run_id>/translation.jsonl`。
记录原文解析、页面渲染、版面识别、视觉翻译、文本/结构化回退、页面修复、完整性校验、排版及最终拼装。
每条记录含时间、文档和任务标识；模块记录附页码及区块标识，模型请求通过 `request_id` 关联输入、响应和耗时。
可查看完整原文、提示词、模型返回内容、失败原因和排版结果，确定内容在哪一步丢失。
API 密钥与图片二进制内容会脱敏或省略；日志包含文档正文，仅供有服务器访问权限的维护人员排查，随文档删除，不在用户页面公开。
日志仅对新增翻译任务生成，不补写历史任务。

第 5 页漏译的独立离线回归测试（在 `backend/` 执行，设置 `OPTICAL_RECEIVER_PDF` 为该 PDF 的本地路径）：

```bash
python -m unittest discover -s tests -p test_optical_page5_coverage.py -v
```

测试验证 PDF 解析保留整段原文、视觉请求不截断长段落，并用截图中的不完整译文模拟模型响应，验证漏掉 70%、35% 等信息时会被拒绝并进入已有回退流程。测试不调用外部模型；样本不存在时跳过。百分比校验能发现这一类遗漏，不能代替完整的语义审校。


## 适用范围与限制

- 主要支持含可提取文字的原生 PDF；目前没有完整的扫描件 OCR 翻译链路。
- 双栏、目录、字段、公式和图标处理都有规则支持，但复杂混排、特殊字体、未识别结构仍可能需要人工核对。
- 字体、译文长度和原文空间共同影响排版；无法安全容纳时保留原文，避免覆盖其他元素。
- 当前采用单后端进程内任务编排和本地 JSON 状态，不宜直接启动多个 worker 共享写入同一数据目录。
- 尚未提供术语自动推荐、向量检索问答、持久化任务队列及人工审校工作流。

## 设计资料

- [整体解决方案](docs/整体解决方案.md)
- [视觉大模型翻译方案](docs/v6-视觉大模型翻译方案.md)
- [样式识别与回填修复方案](docs/样式识别与回填修复方案.md)
- [全文漏译与溢出排查及修改方案](docs/全文漏译与溢出排查及修改方案.md)

设计文档记录了不同阶段的方案，部分内容可能包含规划；当前功能请以代码及本 README 为准。

## License

MIT
