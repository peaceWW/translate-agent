# AcademicTranslate Agent

面向学术论文和技术手册的 PDF 翻译工作台。系统结合原生 PDF 坐标、页面图像和大语言模型翻译，在原文页面上回填译文，并提供逐页预览、双语对照和 PDF 导出。目前主要面向英文到中文的文档翻译。

> 架构核对日期：2026-10-14。先按 senior-architect 核对代码、依赖清单、启动脚本和 ADR，再按 software-architect 复核职责与依赖。本文描述当前工作区实现；部署环境是否已安装该版本需另行确认。P1/P2 已按 ADR-0004 完成一轮渐进修复，当前状态见文末；服务端凭据保持原状；后续按明确要求对全部账户强制使用 DeepSeek。

## 个人空间与自定义翻译

- 注册/登录后只显示本人上传文档；预览、下载、结果和删除接口均检查归属。
- 上传不再自动翻译；详情页支持页码范围（如 `1-3,5,8-10`），未选页保留此前译文，没有译文的页面显示原文。
- “我的术语库”支持新增、编辑、删除不翻译的词汇，任务启动时固定快照。
- 所有账户的推理、翻译和视觉模型统一固定为 DeepSeek，具体见“配置说明”。
- 删除会移除原文、译文及相关页面文件；正在处理的任务不可删除。
- 账户及权限使用 MySQL（DATABASE_URL），开发可使用 SQLite；旧文档默认无归属、不可见。

详细设计、数据库配置及接口见 个人空间与选页翻译（本地文档：`docs/个人空间与选页翻译.md`）。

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
| OSS 上传 | 支持 S3 兼容对象存储；本地译文可自动或手动上传并校验，失败可重试，本地模式保留可下载文件 |
| 几何区域识别 | 原生文本解析后进行同行碎片、段落、列表与栏边界划分，后续合并复用同一边界约束 |
| 问题追踪 | 页底折叠展示处理结果；详细 QA、排版判断和耗时保存在结果文件及日志中 |

## 技术栈（当前实现）

| 层次 | 技术与依据 |
| --- | --- |
| 前端 | React 19、TypeScript 6、React Router 7、Vite 8；版本范围见 [package.json](frontend/package.json)，安装解析版本见 lock 文件 |
| HTTP 与数据模型 | Python ≥3.13、FastAPI 0.115.6、Uvicorn 0.34.0、Pydantic 2.10.4、pydantic-settings；后端安装以 [requirements.txt](backend/requirements.txt) 为准 |
| PDF 与图像 | PyMuPDF 1.25.1、Pillow、NumPy、Matplotlib；原生 PDF 文本提取、渲染、字体测量与回填 |
| 模型集成 | OpenAI Python SDK 1.58.1，通过兼容的 Chat Completions 接口调用模型；asyncio 控制并发与请求预算 |
| 账户与文件元数据 | SQLAlchemy Core 2.0.36；SQLite 开发默认、MySQL/PyMySQL 可配置；由 `schema_migrations` 管理版本 1 基线，支持旧无版本数据库检查与登记 |
| 文件与任务状态 | 本地 PDF/JSON；boto3 访问 S3 兼容 OSS，数据库记录对象归属、位置、摘要与状态 |
| 启动与部署 | Windows PowerShell/bat；Linux Jenkins + shell + systemd；生产 FastAPI 同端口托管构建后的 SPA |
| 验证 | Python unittest、前端 TypeScript/Vite 构建、依赖样本和服务的浏览器检查脚本 |

`backend/requirements.txt` 是后端直接依赖的唯一来源；根目录 `pyproject.toml` 动态读取该文件，`uv.lock` 已同步。可以沿用 requirements 安装，也可在根目录使用 `uv sync --locked`（此时解释器位于根目录 `.venv`，Windows 管理脚本仍使用 `backend/.venv`）。当前无 Redis、独立持久任务队列或微服务部署。

## 项目架构（当前实现）

这是带有分层目录的单体应用：浏览器调用 HTTP API，API 通过惰性 `DocumentAgent` 兼容门面访问应用实例并编排任务；PDF、模型和存储能力以 Python 模块集成。目录体现职责分组；任务仓储、账户/文件数据访问、HTTP 认证、文件发布及 PDF 保护校验已分离，并有静态边界/无循环测试。编排与算法仍在同一进程，没有引入完整领域驱动架构。

```mermaid
flowchart TD
    UI[React 阅读工作台与个人配置] -->|同源 API 和会话 Cookie| API[FastAPI 路由与归属校验]
    API --> Auth[HTTP 认证适配]
    Auth --> Accounts[AccountRepository]
    API --> Accounts
    Accounts --> DB[(SQLite 或 MySQL)]
    API -->|asyncio.create_task 进程内执行| Agent[DocumentAgent]
    Agent --> Parser[PDFParser 与 pdf_regions]
    Parser --> Blocks[LayoutBlock 与原文坐标]
    Blocks --> Pipeline[有界页面准备与按序发布]
    Pipeline --> Annotator[规则与模型版面标注]
    Annotator --> Translate[视觉或结构化文本翻译]
    Translate --> Validate[内容校验与补译修复]
    Validate --> Composer[PDFComposer 试排与保护检查]
    Composer --> Publish[单页结果与全文组装]
    Annotator --> LLM[LLMService]
    Translate --> LLM
    Validate -->|需要修复时| LLM
    LLM --> External[配置的外部模型服务]
    Agent --> Tasks[TaskRepository 原子快照]
    Tasks --> Local[(本地任务 JSON 与 PDF)]
    Publish --> Local
    Agent --> Publication[UploadCoordinator 状态与版本校验]
    Publication -->|受控线程| Objects[ObjectFiles 上传与完整性校验]
    Objects --> Metadata[ObjectRepository]
    Metadata --> DB
    Objects --> OSS[(私有 S3 兼容 OSS)]
    API -->|预览或下载| Local
    API -->|S3 模式缓存恢复| Objects
```

图中的页面准备与发布由 `DocumentAgent` 实现，并非独立服务。`models/schemas.py` 的 Pydantic 类型在 API、编排和算法间共享。预览、渲染和排版由 `pdf_runtime.py` 的进程级锁协调。对象存储模式仍需要本地工作目录，不能只备份 OSS 就恢复全部任务。

### 核心模块

下表中 `agents/`、`services/` 均相对 `backend/app/`；这些模块通过普通 Python 导入和方法调用协作。

| 模块 | 主要职责 |
| --- | --- |
| `frontend/src/pages/` | 翻译列表、历史记录、文档详情、模型配置 |
| `backend/app/api/` | 上传、任务启动、进度查询、页面预览、下载和模型配置接口 |
| `agents/orchestrator.py` | 固定任务模型配置，编排解析、翻译、QA、逐页发布和最终组装 |
| `agents/layout_annotator.py` | 结合规则及模型识别样式；默认仅对不确定区域调用模型 |
| `agents/vision_translator.py`、`translator.py` | 页面视觉翻译和文本翻译/回退 |
| `agents/page_repair.py` | 对页面中的问题区块进行修复尝试 |
| `services/pdf_regions.py`、`pdf_background.py` | 几何边界与背景识别；解析、后续合并及保护逻辑共享规则 |
| `api/auth.py`、`services/account_repository.py` | HTTP 会话/归属检查与账户、术语、配置数据访问分离；`services/accounts.py` 保留兼容导出 |
| `services/database.py`、`schema_migrations.py` | SQLAlchemy 表及引擎、串行初始化、有序 schema 基线版本 |
| `services/task_repository.py` | 原子 JSON 快照、任务路径、已发布页有效性核对与跨进程工作目录锁 |
| `services/file_publication.py` | 上传状态协调、运行版本检查、异步线程适配；上传失败保留本地结果 |
| `services/object_storage.py`、`object_repository.py` | S3 上传/校验/下载/删除，与对象元数据事务分离 |
| `services/pdf_validation.py`、`terms_layout.py` | PDF 像素保护检查与共用术语 HTML 格式化，不依赖上层策略 |
| `services/pdf_parser.py`、`semantic_builder.py` | 提取文本、字体、行框及图片信息，构建可翻译区块和段落结构 |
| `services/layout_strategy.py`、`document_structure.py` | 选择排版策略，识别命令、字段列表和目录等结构 |
| `services/translation_validation.py`、`qa.py`、`protection.py` | 校验译文覆盖、受保护标记、数字、单位、引用和科学符号 |
| `services/pdf_composer.py` | 在原 PDF 副本中替换文字，试排译文，检查元素保留情况 |
| `services/pdf_fonts.py`、`toc_layout.py`、`math_layout.py` | 中文字体、目录排版、换行与数学内容处理 |
| `services/page_pipeline.py`、`pdf_runtime.py` | 有界页面并发、按序消费结果，以及原生 PDF 操作串行保护 |
| `services/llm.py` | 模型配置、请求限流、超时、重试与耗时记录 |
| `services/layout_rebuild.py` | 将已有译文重新绑定到新解析的区域，支持不调用模型的重排 |

### 翻译处理流程

1. **上传与归属**：检查 PDF、文件大小、打开密码和页数，保存源文件并关联当前用户；上传本身不启动翻译。S3 模式还上传原文并校验。
2. **启动与解析**：校验所选页码，固定个人配置和术语快照，生成运行 ID；后台任务解析原文，产生文字、行框、字号、图片和区域元数据。当前编排将所选页传入解析器，仅解析本次选中的页面，后续翻译和排版沿用该范围。
3. **识别样式**：使用规则处理明确的结构，对不确定区域结合页面图像进行模型判断，生成样式及排版策略。
4. **翻译区块**：显式选择视觉或自动模式命中视觉模型判定时采用页面视觉翻译；否则使用文本流程。通过区块 ID 将译文绑定回原区域。
5. **校验与回退**：检查空译文、遗漏、受保护内容及结构；对问题区域尝试文本回退或修复，记录仍未解决的问题。
6. **实际试排**：按标题、正文、目录、字段列表等策略回填，利用允许的空白并在字号下限内调整。无法安全容纳的内容保留原文。
7. **发布结果**：仅所选页进入翻译、排版和本次完成统计。单页通过检查后按页序发布；此前已译页面继续保留，未译页面显示原文。组装时合并新译文、此前译文和原页，保持总页数和顺序。
8. **存储与导出**：保存全文译文及报告；按存储模式决定是否上传 OSS 以及上传失败是否阻止发布，见下表。只有任务完成且 `output_ready=true` 才开放整份译文下载。

每次翻译生成独立的 `translation_run_id`，避免重试时混用上一轮页面。模型配置在任务开始时固定，任务中途修改配置不会改变该任务的模型快照。

### 数据流与存储边界

| 数据 | 当前持久化位置与流向 |
| --- | --- |
| 用户、会话、归属 | `AccountRepository` → `users`、`sessions`、`document_owners` 等关系表；文档接口依赖 `document_access` 校验归属 |
| 个人模型与术语 | `personal_model_configs`、`personal_terms`；任务启动读取副本，术语快照进入任务元数据 |
| 任务索引与进度 | `DocumentAgent._docs` 内存 + `TaskRepository` 原子保存 `DATA_DIR/documents.json`；该索引为发布权威，启动独占锁后恢复中断状态，没有独立调度器 |
| 解析与翻译结果 | `LayoutBlock` → `TranslatedBlock` → QA/排版报告；写入 `layout.json`、`result.json`，同时保留内存缓存 |
| 原文、页面与最终文件 | 本地 `source.pdf` → 运行目录单页 PDF → `translated.pdf`；预览渲染实际源文件或已发布页 |
| OSS 对象 | `ObjectFiles.put()` → `users/{user_id}/{doc_id}/{source或translated}.pdf`；`user_files` 保存 endpoint、bucket、key、大小、SHA256、pending/active/deleting 状态 |
| 模型输入 | 原文文本、上下文和启用视觉路径时的页面图像发送到所配置服务；本地保存不等于离线处理 |

| 模式 | 原文与译文行为 | 上传失败语义 |
| --- | --- | --- |
| `STORAGE_BACKEND=local`，自动上传关闭 | 本地处理和下载；完成后仍可手动上传译文 | 手动上传失败保留本地译文 |
| `local` + `UPLOAD_TRANSLATED_TO_OSS=true` | 完整译文生成后调用现有 OSS 上传与校验；原文仍本地保存 | 翻译仍可完成和下载，独立记录上传失败，可点“重试上传 OSS” |
| `STORAGE_BACKEND=s3` | 上传原文；完成后上传译文，读取时按需恢复本地缓存 | 上传为发布条件，失败不报告完整译文已就绪 |

上传后会从 OSS 读取对象计算摘要；相同内容再次上传会校验已有对象。逐页 PDF、版面 JSON 和任务状态目前仍保存在本地。删除文档会处理关联远端对象及本地文件；启用版本控制的 bucket 会被当前彻底删除逻辑拒绝，部署前需确认此约束。详细约定见 对象存储 ADR（本地文档：`docs/adr/0001-user-object-storage.md`） 与 本地上传补充（本地文档：`docs/adr/0001-user-files-local-oss-upload.md`）。

### 版面与内容保护

- **几何区域**：`pdf_regions` 先合并同行碎片再组成区域，保留来源和边界原因；后续语义合并复用边界判断。该规则是项目独立实现，运行时不调用 WPS、REA 或 Ghidra，也不宣称复刻 WPS 完整算法。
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

- 默认同时准备 2 页，同一事件循环内各 `LLMService` 实例共享模型并发上限 3；预取窗口默认为 4 页，语义单元并发默认为 3；页面按顺序发布，PDF 原生操作使用串行保护。
- 明确的样式优先用规则识别；复用有效译文及重复内容缓存，减少模型请求。
- 模型排队预算默认 60 秒，请求预算默认 150 秒（包含 SDK 重试）；日志区分排队与请求耗时。PDF 日志新增锁等待与执行耗时，补译日志记录页面与待修复块数量。
- 字体数据及页面渲染使用缓存；全文输出执行字体优化。
- 详情页运行期间约每 2 秒查询轻量进度接口，仅结果版本变化时拉取完整结果；完成或失败后停止定时轮询。
- 列表存在运行任务时约每 3 秒刷新，否则约每 15 秒刷新。

## 目录结构

```text
Translate-Agent/
├── backend/
│   ├── app/
│   │   ├── agents/          # 文档编排、样式识别、翻译与修复
│   │   ├── api/             # 账户、术语、文档与模型接口
│   │   ├── core/            # 环境配置与日志
│   │   ├── models/          # 数据结构
│   │   └── services/        # PDF、排版、校验、模型请求与并发
│   ├── scripts/             # 区域诊断与历史文件迁移 OSS
│   ├── tests/               # 单元和 PDF 回归测试
│   ├── data/                # 运行时数据，首次运行后生成
│   ├── .env.example
│   └── requirements.txt
├── frontend/
│   ├── src/                 # React 页面、阅读组件、API 与样式
│   └── checks/              # 浏览器检查脚本
├── scripts/                 # Windows 管理脚本与 Linux Jenkins 构建部署
├── deploy/                  # systemd 服务与 sudoers 模板
├── Jenkinsfile              # 构建、测试、归档、部署流水线
├── docs/                    # 设计方案与问题修复记录
├── .runtime/                # 本地服务日志及 PID
├── manage.bat
└── README.md
```

## Jenkins 部署（Linux，无 Docker）

仓库已提供 [Jenkinsfile](Jenkinsfile)，在 Jenkins 中选择 Pipeline from SCM，脚本路径保持 `Jenkinsfile` 即可加载构建、测试和部署流程。流水线使用 `agent any`，默认要求执行节点主机名与 `TARGET_HOST=sh-AI-WS121` 匹配，前端与 API 共用 `9010` 端口。节点依赖、权限及操作说明见 Jenkins 部署文档（本地文档：`docs/Jenkins部署.md`）。

## 快速开始

### 部署拓扑与发布流程（当前实现）

```mermaid
flowchart LR
    Dev[开发浏览器] --> Vite[Vite 5173]
    Vite -->|代理 API| Main[app.main 9010]
    Jenkins[Jenkins 执行节点] --> Build[后端 unittest 与前端构建]
    Build --> Release[发布包与 releases 目录]
    Release --> Current[current 链接与 systemd 单 worker]
    Prod[生产浏览器] --> Web[app.web 9010]
    Current --> Web
    Web --> Shared[shared 数据 配置 日志]
    Web --> Remote[数据库 OSS 模型服务]
```

开发入口为 `app.main:app`，前端另起 Vite；生产入口为 [app.web](backend/app/web.py)，使用 `FRONTEND_DIST` 托管前端构建产物。`vite preview` 未配置 API 代理，不能直接替代上述完整启动方式。

[部署脚本](scripts/jenkins.sh)执行依赖安装、中文字体检查、后端测试、`npm ci`/构建及发布包校验。UAT 与 PRD 都用对应 SSH 凭据上传发布包：UAT 为 `wuzhiyuan@192.168.21.121:/software_team/app/academic-translate`，PRD 为 `webmaster@10.1.5.220:/home/webmaster/app/academic-translate`。目标机只解压本次构建、切换 `current` 并重启服务，不搬迁旧目录。健康检查失败时恢复上一版代码。持久数据与配置位于 `shared/`；回滚代码不等于回滚数据库或任务文件。服务模板见 [systemd 服务](deploy/academic-translate.service)。不要通过增加 Uvicorn worker 数量扩容当前共享 JSON 状态的实现。

#### Jenkins 首次发布准备

1. 构建节点使用 sshpass 和临时 Python 3.13 环境运行测试。目标机需管理员预装 Python 3.13、venv、pip 及 Noto CJK 字体。发布只校验依赖并将每个版本的 .venv 链接到 shared/.venv。依赖升级前备份旧虚拟环境，代码回滚不会自动恢复依赖。将同一提交的 backend/requirements.txt 上传到目标机，以部署账号在该文件所在目录执行以下命令。若已有运行中的服务，先安排维护窗口，避免原地修改运行中的依赖。

   ```bash
   APP=/home/webmaster/app/academic-translate  # UAT 改为 /software_team/app/academic-translate
   mkdir -p "$APP"/{releases,shared/{data,logs,fonts}}
   python3.13 -m venv "$APP/shared/.venv"
   "$APP/shared/.venv/bin/python" -m pip install -r requirements.txt
   "$APP/shared/.venv/bin/python" -m pip check
   ```

2. 管理员备份数据库和应用数据，暂停旧服务写入，核对 shared 中配置、证书、数据及绝对路径。处理旧 current 链接和 deploy.lock 的属主。不要将指向 /data/jenkins 的链接作为回滚版本。核对数据库版本兼容性后再切换。
3. 在目标应用目录准备 releases、shared/{data,logs,fonts} 和 shared/backend.env，部署用户须可写目录并可读配置。限制应用目录权限为 0750，配置文件为 0600。禁止共享可写的应用根目录。
4. 管理员按环境安装 deploy/academic-translate.service 和 deploy/academic-translate.sudoers。模板默认 UAT，PRD 将用户替换为 webmaster、根路径替换为 /home/webmaster/app，服务端口和反向代理上游由 9011 改为 9012。核对字体路径与端口，用 visudo -cf 校验 sudoers，配置文件由 root 持有，sudoers 权限 0440。执行 systemctl daemon-reload 和 systemctl enable academic-translate，首次发布由流水线启动。
5. 先关闭 DEPLOY 验证构建。日常发布仅允许重启或停止该服务，不自动安装服务或搬迁数据。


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

PowerShell 也可执行 `.\scripts\manage.ps1 start`。详细说明见 本地项目管理脚本（本地文档：`docs/本地项目管理脚本.md`）。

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
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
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

所有账户统一使用服务端固定的 DeepSeek 配置：推理、翻译、视觉均为 `deepseek-flash`，地址为 `https://api.deepseek.com/v1`，输出上限 `16384`。前端不再提供其他模型选项，后端对读取、保存及实际调用统一强制归一化；旧个人模型、地址和密钥不能覆盖服务端预设。服务启动时重置数据库中全部账户配置，并补齐缺失记录；也可在 `backend/` 运行 `python -m scripts.reset_models` 立即执行重置。查询及保存响应仍遮蔽密钥。

当前 `core/config.py` 存在非空的硬编码 DeepSeek 密钥默认值；本文不复制其内容。`DEEPSEEK_API_KEY` 可由环境覆盖，但移除源码凭据仍是待实施的 P0 建议。翻译方式可显式设置为 `text` 或 `vision`；`auto` 保留按模型名判断的兼容逻辑。服务端是否实际支持图片输入需用目标服务验证。采样温度由请求代码固定，不提供温度配置项。

以下性能参数可在 `backend/.env` 中配置，修改后重启后端：

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `PAGE_CONCURRENCY` | `2` | 单任务页面准备并发，范围 1–3 |
| `PAGE_PREFETCH` | `4` | 页面预取窗口，范围 1–12，实际不少于准备并发；限制待发布结果占用 |
| `SEMANTIC_CONCURRENCY` | `3` | 单页文本语义单元并发，范围 1–6 |
| `LLM_QUEUE_TIMEOUT_SECONDS` | `60` | 模型请求等待并发名额的最长时间（秒） |
| `LLM_CONCURRENCY` | `3` | 模型请求并发上限，范围 1–12 |
| `LLM_TIMEOUT_SECONDS` | `120` | 模型请求超时（秒） |
| `LLM_REQUEST_BUDGET_SECONDS` | `150` | 取得并发名额后的请求预算，含 SDK 重试，不含排队（秒） |
| `LLM_MAX_RETRIES` | `1` | 请求重试次数，范围 0–2 |
| `LAYOUT_ONLY_UNCERTAIN` | `true` | 仅对不确定区域请求模型辅助样式识别 |
| `DATA_DIR` | `./data` | 数据目录，相对后端工作目录解析 |
| `PDF_REGION_ANALYSIS` | `true` | 启用几何区域分析 |
| `DATABASE_URL` | 空 | 空时使用 DATA_DIR/accounts.sqlite3；可设置 MySQL 连接串 |
| `STORAGE_BACKEND` | `local` | local 或 s3；后者要求完整 OSS 配置 |
| `UPLOAD_TRANSLATED_TO_OSS` | 代码默认 false；示例 true | 本地模式完整译文自动上传开关 |
| `S3_ENDPOINT_URL`、`S3_ACCESS_KEY`、`S3_SECRET_KEY` | 空 | S3 兼容服务与服务端凭据；不填真实凭据到版本库 |
| `S3_BUCKET`、`S3_REGION` | academic-translate-files / us-east-1 | 现有 bucket 与签名区域 |
| `CJK_SANS_REGULAR/BOLD`、`CJK_SERIF_REGULAR/BOLD` | 由字体查找逻辑决定 | 指定中文字体文件；Linux systemd 模板使用 Noto CJK |
| `FRONTEND_DIST` | 生产入口必须提供 | app.web 的前端构建目录 |
| `BACKEND_LOG` | 由日志初始化逻辑决定 | 可指定运行日志文件 |

配置从进程环境及当前工作目录的 `.env` 加载，生产使用 systemd `EnvironmentFile`；修改后重启后端。个人模型配置中的 `translation_mode=auto/text/vision` 是界面/API 字段，不是环境变量。复制示例会开启本地自动上传，但仍需填写 OSS 地址和凭据，开关本身不代表上传已成功。

提高并发受模型服务限流、网络、内存和 PDF 排版速度影响，不保证等比例提速。

## 数据与诊断

默认数据位于 `backend/data/`：

```text
data/
├── documents.json                 # 文档索引、状态与进度
├── accounts.sqlite3              # 未配置 DATABASE_URL 时的账户数据库
├── llm_config.json                # 旧全局配置/内部 load_config 路径，非个人配置主存储
└── docs/{doc_id}/
    ├── source.pdf                 # 原文
    ├── layout.json                # 区块坐标、结构与样式
    ├── result.json                # 译文、QA 和排版报告
    ├── translated.pdf             # 最终译文
    └── runs/{run_id}/page-{n}.pdf  # 当前/历史运行的逐页输出
```

`result.json` 中的 `layout_report` 记录排版策略、实际字号、保留原文原因、区块处理结果和保护检查等信息。排查问题时，应同时检查源文件、对应页的区块数据、译文及最终渲染，不只依赖模型输出文字。

代码或样式策略更新后，可以通过维护接口 `POST /api/documents/{id}/rebuild-layout` 复用已有译文重排，不产生模型调用。该接口要求任务已完成，当前用户详情页不显示重排按钮。重排不能补回本来缺失的译文；服务重启会把中断任务转成失败可重试，保留经文件核对的已发布页，并把中断上传标为可重试；不会自动重复调用模型。任务入口拒绝重复认领和旧运行结果写入，上传/重排/重译期间拒绝同文档冲突操作。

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
| `POST` | `/api/documents/{id}/upload-translated` | 上传或重试上传当前已完成译文，无需重新翻译 |
| `POST` | `/api/documents/{id}/rebuild-layout` | 维护用途：复用译文重排 |
| `POST` | `/api/documents/{id}/blocks/{source_id}/retranslate` | 维护用途：区块重译或手动替换 |
| `POST` | `/api/documents/chat` | 文档问答接口，当前主界面未提供入口 |
| `GET` / `PUT` | `/api/llm/config` | 查询 / 保存模型配置 |
| `POST` | `/api/llm/test` | 测试模型连接 |

请求体和完整接口定义以运行中的 `/docs` 为准。个人术语管理接口为 `/api/terminology`，详见上方个人空间说明。

## 测试与验证

Jenkins 构建测试的应用日志写入工作区 `ci-output/backend-test.log`，阶段输出写入 `ci-output/build.log`，均由流水线归档。部署后的服务日志写入 `$HOME/academic-translate/shared/logs/backend.log`；本地启动默认使用 `.runtime/backend.log`。构建时的日志路径不表示服务访问地址或部署目录。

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
- 当前仍采用单后端进程内任务编排和本地 JSON 状态；启动时的 OS 文件锁会拒绝另一进程占用同一 DATA_DIR。不同 DATA_DIR 实例之间没有分布式任务协调。
- 尚未提供术语自动推荐、向量检索问答、持久化任务队列及人工审校工作流。

## 架构问题与改进建议

### 当前实现：复核结论与证据

项目已有可复用的 PDF 服务、统一 Pydantic 类型、模型请求封装及数据库访问技术选型，适合先在单体内部整理边界。SQLAlchemy + 本地文件 + OSS 是已有存储分工，不是“多个 ORM”问题；真正需要改善的是跨存储一致性与职责归属。

初次静态审查定位到 P0/P1/P2 后，按 ADR-0004（本地文档：`docs/adr/0004-task-storage-and-module-boundaries.md`） 完成以下修复。P0 按要求未修改；表中的后续限制不是已实现功能。

| 优先级 | 原问题 | 当前修复与代码证据 | 验证与剩余边界 |
| --- | --- | --- | --- |
| P0 | 硬编码服务端凭据与固定预设 | **凭据未改，策略已统一**：[core/config.py](backend/app/core/config.py)、[llm.py](backend/app/services/llm.py) 的凭据保持原状；后续按要求将 DeepSeek 归一化扩展为所有账户强制执行 | 单独保留凭据治理建议；不在本次 P1/P2 范围内 |
| P1 | 中断任务停留运行态、重复执行与多进程写入 | [TaskRepository/WorkspaceLease](backend/app/services/task_repository.py) + [启动生命周期](backend/app/main.py)；恢复中断态、保留有效已发布页、拒绝重复任务和旧 run_id 写入 | 覆盖中断、无效页、重复执行、旧版本及跨进程锁；不自动续跑模型，不支持多 worker |
| P1 | 文件、任务及 OSS 发布状态不一致 | 索引/布局/结果使用临时文件、fsync、原子替换；先落盘页与结果再发布索引；启动时校验结果运行版本；对象 pending/active/deleting 状态保留可重试记录 | 写盘失败不破坏上一快照；恢复会保守拒绝未完成发布，不承诺跨存储事务 |
| P1 | 同步 OSS 阻塞 async 路由 | [UploadCoordinator/FilePublication](backend/app/services/file_publication.py) 分离网络与状态；HTTP/翻译在线程上传，完成后校验 run_id；取消等待仍保护在途上传 | 慢上传时健康请求可响应；上传期间拒绝翻译/删除/重排，失败可重试；S3 完整读回校验仍保留 |
| P1 | 慢页阻塞与 PDF 争锁不透明 | [page_pipeline.py](backend/app/services/page_pipeline.py) 独立有界预取窗口；[structured_translator.py](backend/app/services/structured_translator.py) 有界单元并发并按原序归并；[pdf_runtime.py](backend/app/services/pdf_runtime.py) 记录锁耗时 | 测试慢首页面、有界预取、顺序发布与取消；保留 PDF 原生锁，尚未引入 PDF 多进程 |
| P2 | 编排、持久化、发布与校验耦合 | 拆出 TaskRepository、UploadCoordinator、FilePublication、[pdf_validation.py](backend/app/services/pdf_validation.py)；API 不再调用编排器私有文件写入方法 | 静态边界测试 + PDF 回归；编排器仍承担流程控制，算法进一步拆分可渐进进行 |
| P2 | HTTP、账户表及对象 SQL 混杂 | [api/auth.py](backend/app/api/auth.py)、[account_repository.py](backend/app/services/account_repository.py)、[object_repository.py](backend/app/services/object_repository.py)、[database.py](backend/app/services/database.py) 分离；保留 accounts 兼容入口 | 账户隔离、上传/删除失败和补偿回归；仍统一使用 SQLAlchemy |
| P2 | 排版与数学模块双向依赖 | 共用术语解析/格式化下沉至 [terms_layout.py](backend/app/services/terms_layout.py) | AST 内部导入无循环检查，术语/数学排版回归 |
| P2 | 模型能力误判、限流不共享、无限排队 | 个人配置新增 `translation_mode`；[llm.py](backend/app/services/llm.py) 在同事件循环共享限流，分别控制排队和请求预算 | 显式模式覆盖名称推断、跨实例限流、排队超时释放验证；`auto` 与 P0 预设保持兼容 |
| P2 | 依赖来源不一致、数据库无版本 | 根 pyproject 动态读取 requirements，uv.lock 同步；[schema_migrations.py](backend/app/services/schema_migrations.py) 新增版本 1 基线与不兼容检查 | wheel 构建、全新数据库、旧无版本库保留数据、重复迁移测试；SQLite 已测，MySQL 实际部署仍需验证 |

建议继续采用模块化单体。当前恢复策略是“保留已发布结果并允许重试”；需要跨机器调度、自动续跑或多进程扩容时，仍应先设计持久队列、租约及数据库任务状态机，并新增 ADR。

### 数据库升级与验证

在后端工作目录执行 `python -m scripts.migrate_database`，会按环境中的 DATABASE_URL 使用现有数据库；未配置时使用本地 SQLite。首次运行添加 `schema_versions` 并登记版本 1，不删除旧用户/归属/文件数据；缺少所需列或版本高于程序支持范围时拒绝继续。后端首次初始化数据库也执行相同检查。部署前应备份数据库、确认目标连接，再运行迁移；Jenkins 构建阶段仅对隔离 SQLite 执行迁移和测试。

新增 [架构回归测试](backend/tests/test_architecture.py) 被现有 unittest discovery/CI 自动执行。通用全量测试与前端构建命令保持不变；模型快照测试显式使用自定义 provider，避免把既有 DeepSeek 归一化行为误判为回归。

### 待确认事项

- **部署状态**：Jenkins/systemd 文件说明仓库具备部署路径，不证明目标主机正在运行本次代码；需要核对部署版本、共享目录和服务状态。
- **OSS 连通性**：已有上传逻辑和测试不证明当前环境上传成功；需核对实际 endpoint/bucket、凭据注入、数据库归属记录、bucket 版本控制及网络访问。不要在 README 写入真实密钥。
- **模型能力与凭据策略**：预设名称不证明服务支持视觉输入；需实测图片请求，并确认服务端共享预设是否符合产品的个人配置预期。
- **恢复与运维目标**：并发用户数、文档规模、备份周期、恢复时间和存储保留期未形成可验证契约；不能据此承诺水平扩容或故障自动恢复。
- **性能与外部集成**：本次已执行隔离后端回归、前端及 Python 包构建；没有用真实模型重新跑整份用户文档，也没有真实 OSS/MySQL 压测。并发调度修复不能作为固定提速比例的承诺。

## 设计资料

- P1/P2 改造方案与验证边界（本地文档：`docs/adr/0004-task-storage-and-module-boundaries.md`）
- 架构决策索引（本地文档：`docs/adr/README.md`）
- PDF 区域分析工具（本地文档：`docs/pdf-region-analysis.md`）
- 整体解决方案（本地文档：`docs/整体解决方案.md`）
- 视觉大模型翻译方案（本地文档：`docs/v6-视觉大模型翻译方案.md`）
- 样式识别与回填修复方案（本地文档：`docs/样式识别与回填修复方案.md`）
- 全文漏译与溢出排查及修改方案（本地文档：`docs/全文漏译与溢出排查及修改方案.md`）

设计文档记录了不同阶段的方案，部分内容可能包含规划；当前功能请以代码及本 README 为准。

## License

原 README 标注 MIT；当前未发现独立 LICENSE 文件，授权文本及第三方依赖许可需维护者确认。

> 仓库管理：根目录 docs/ 为本地文档目录，不随 Git 提交；上述本地文档仅在保留了该目录的工作区可用。用户数据、临时诊断结果和构建缓存同样不入库。

## 项目文档与协作入口

初始化核对日期：2026-10-16。[AI 工作入口](AGENTS.md) · [业务](docs/business/BUSINESS.md) · [架构](docs/architecture/ARCHITECTURE.md) · [长期测试基线](docs/testing/TESTING.md) · [运行手册](docs/operations/OPERATIONS.md) · [六阶段流程](docs/process/lifecycle.md) · [技能清单](docs/skill-management/installed-skills.md) · [文档审计](docs/document-audit.md) · [初始化报告](docs/document-generation-report.md)。

当前 `.gitignore` 保留 `/docs/` 忽略规则，以上 docs 内容仅在本地保存，需单独备份。本文历史提及的中文设计文档及 ADR 在当前工作区缺失，不能作为可读取的已验证依据；当前事实以新主文档及源码证据为准。

### CHG-001 单体架构优化（本地已验收，未部署）

生命周期、页面准备、按序翻译流程与发布拆分到 `backend/app/application/`，排版规划提取到 `services/compose_strategies.py`。新增有序快照、取消收尾、惰性构造与应用关闭管理，保留当前 HTTP 接口、JSON 格式和单 worker 约束。`SNAPSHOT_MAX_PENDING` 默认 32。前端核心 DTO/状态通过 `scripts/generate_contracts.py` 生成，使用后端解释器运行，`--check` 检查漂移。完整验证和已知取舍见 [CHG-001](docs/changes/CHG-001/testing.md)。

## Keycloak 统一登录（CHG-20261021-017）

生产默认 AUTH_MODE=sso；未配置统一认证时拒绝登录，不自动退回本地密码。
参考 oidc.env.example 配置同 Realm 的独立 academic-translate Client：
授权码+PKCE S256，回调 APP_PUBLIC_URL/api/auth/oidc/callback，
退出回跳 APP_PUBLIC_URL/api/auth/oidc/logged-out，后台注销 /api/auth/oidc/backchannel-logout。
生产使用HTTPS9010→回环9011；Nginx模板见 deploy/academic-translate-nginx.conf。
只信任回环代理，使用公司CA，不关闭TLS验证。回调URI精确匹配，禁用Implicit和Direct Access Grants。
每个Keycloak身份按issuer+sub创建独立本地资产ID，数据库不再管理其登录密码。
本地会话最长300秒并受ID Token到期限制；过期通过已有Keycloak会话自动重建。
后台注销及时失效，禁用账号的未通知会话最迟300秒失效。
统一退出可能要求Keycloak确认，并影响同Realm其他系统。
开发模式须显式 AUTH_MODE=local，禁止将其部署到生产；测试账户隐私用例明确隔离此模式。

用户已授权清空旧账号及全部旧资产：清理不在启动/迁移中自动执行。
先停止翻译服务，核对独立数据库和DATA_DIR，在backend运行：
python -m scripts.reset_for_sso --expect-database <database-name> --backup <private-backup-outside-data-dir>
检查只读统计后加 --apply 执行；工具保存私密数据库、文件和OSS备份，再移除原资产和账号。
要求数据目录独占锁、无运行任务、无软链接、无外部系统表；不处理版本化OSS bucket。
备份含敏感资产，应按企业备份保留策略受控保存，禁止提交Git。
schema v2回滚须使用可识别v2的构建或停机恢复已核对的数据库备份，不能直接用v1程序读v2。
前端build/lint和后端unittest须使用隔离数据；真实双系统浏览器SSO仍需单独验收。


### 统一退出返回门户（CHG019）

SSO 部署须设置 `PORTAL_ALLOWED_ORIGIN` 和 `PORTAL_LOGIN_URL`，见 `oidc.env.example`。前者是受信任的 HTTPS 门户源（无路径），后者必须为同源 `/signin?reauth=1`。缺少或不匹配配置时，新版 SSO 服务启动检查失败；先发布支持该入口的门户，再发布翻译应用。正常单点进入仍不强制输入密码。

翻译 Client 独立保留原回调，只设置 `login_theme=enterprise-portal-v1` 复用已安装主题。统一退出完成后经一次性回调进入门户统一登录页，再次认证回门户首页。失败页提供受控重试，不自动回到翻译工作台。Keycloak 可能要求确认注销；登录页出现不代表所有应用会话已撤销，须联调 backchannel。

数据库版本 3 新增独立注销事务表，不清理账号或资产。启动前备份数据库，升级后验证版本 1/2/3。回滚到版本 2 的旧程序前必须停止翻译服务并持有工作区维护锁：核对目标数据库及备份，在事务内仅移除 `schema_versions` 中版本 3 的记录（保留新表及所有业务数据），再恢复旧程序；否则旧程序会拒绝新版 schema。重新升级会幂等建立版本 3。若迁移异常或版本高于 3，应停止并诊断，不能批量删除版本记录。应用自动回滚不能代替此维护步骤。
