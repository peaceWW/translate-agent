# AcademicTranslate Agent

面向学术论文和技术手册的 PDF 翻译工作台。系统结合原生 PDF 坐标、页面图像和大语言模型翻译，在原文页面上回填译文，并提供逐页预览和双语对照。目前主要面向英文到中文的文档翻译。

> 架构核对日期：2026-10-14。先按 senior-architect 核对代码、依赖清单、启动脚本和 ADR，再按 software-architect 复核职责与依赖。本文描述当前工作区实现；部署环境是否已安装该版本需另行确认。P1/P2 已按 ADR-0004 完成一轮渐进修复，当前状态见文末；服务端凭据保持原状；后续按明确要求对全部账户强制使用 DeepSeek。

## 个人空间与自定义翻译

- 单机模式（`auth_mode: none`，本地默认）无需登录：所有请求视为同一本机用户，不隔离文档归属，历史文档继续可见。
- 账号模式（`auth_mode: local`）与统一登录（`auth_mode: sso`）下，登录后只显示本人上传文档；预览、结果和删除接口均检查归属。
- 上传不再自动翻译；详情页支持页码范围（如 `1-3,5,8-10`），未选页保留此前译文，没有译文的页面显示原文。
- “我的术语库”支持新增、编辑、删除不翻译的词汇，任务启动时固定快照。
- 所有账户共用配置文件中的模型连接，具体见“配置说明”。
- 删除会移除原文、译文及相关页面文件；正在处理的任务不可删除。
- 账户、会话、归属、术语和对象元数据统一存于 SQLAlchemy 数据库：单机默认 `database.url` 留空并使用数据目录内的 SQLite，部署环境可配置 MySQL。

详细设计、数据库配置及接口见 个人空间与选页翻译（本地文档：`docs/个人空间与选页翻译.md`）。

## 主要功能

| 功能 | 说明 |
| --- | --- |
| 文档上传 | 单文件或批量上传 PDF，每个文件不超过 100 MB；支持查看任务状态和删除文档 |
| 逐页展示 | 每页完成翻译、校验及排版后即可阅读；任务失败时保留已完成页面 |
| 阅读与对照 | 原文、译文、双语对照模式，支持翻页和缩放；预览直接渲染实际 PDF |
| 侧栏导航 | 左侧菜单提供翻译列表、我的术语库、模型配置（管理员）和当前文档详情；列表支持按文件名/状态筛选与分页，已完成任务可直接下载译文，创建翻译任务通过上传弹窗完成；历史记录页已隐藏（`/history` 跳转翻译列表） |
| 模型配置 | 账号与统一登录模式下由管理员查看全局配置、测试连接并保存；单机模式不提供该菜单，连接写在 YAML 的 `llm` 段 |
| 版面处理 | 识别标题、正文、目录、字段列表、图标、公式等，按类型选择回填策略 |
| 内容保护 | 校验数字、单位、引用和图表编号；保护已识别的公式、图片及命令等内容 |
| OSS 上传 | 支持 S3 兼容对象存储；单机默认关闭（仅本地保存），需要时可开启自动或手动上传并校验 |
| 几何区域识别 | 原生文本解析后进行同行碎片、段落、列表与栏边界划分，后续合并复用同一边界约束 |
| 问题追踪 | 页底折叠展示处理结果；详细 QA、排版判断和耗时保存在结果文件及日志中 |

## 技术栈（当前实现）

| 层次 | 技术与依据 |
| --- | --- |
| 前端 | React 19、TypeScript 6、React Router 7、Vite 8；版本范围见 [package.json](frontend/package.json)，安装解析版本见 lock 文件 |
| HTTP 与数据模型 | Python ≥3.13、FastAPI 0.115.6、Uvicorn 0.34.0、Pydantic 2.10.4、pydantic-settings；后端安装以 [requirements.txt](backend/requirements.txt) 为准 |
| PDF 与图像 | PyMuPDF 1.25.1、Pillow、NumPy、Matplotlib；原生 PDF 文本提取、渲染、字体测量与回填 |
| 模型集成 | OpenAI Python SDK 1.58.1，通过兼容的 Chat Completions 接口调用模型；asyncio 控制并发与请求预算 |
| 账户与文件元数据 | SQLAlchemy Core 2.0.36；单机默认 SQLite、MySQL/PyMySQL 可配置；由 `schema_migrations` 管理版本 1 基线，支持旧无版本数据库检查与登记 |
| 文件与任务状态 | 本地 PDF/JSON；boto3 访问 S3 兼容 OSS，数据库记录对象归属、位置、摘要与状态 |
| 启动与部署 | Windows PowerShell/bat；Linux Jenkins + Shell + Uvicorn；生产 FastAPI 同端口托管构建后的 SPA |
| 验证 | Python unittest、前端 TypeScript/Vite 构建、依赖样本和服务的浏览器检查脚本 |

`backend/requirements.txt` 是后端直接依赖的唯一来源。本地安装使用 `manage.bat setup` 或 `manage.sh setup`，解释器位于 `backend/.venv`。当前无 Redis、独立持久任务队列或微服务部署。

## 项目架构（当前实现）

这是带有分层目录的单体应用：浏览器调用 HTTP API，API 通过惰性 `DocumentAgent` 兼容门面访问应用实例并编排任务；PDF、模型和存储能力以 Python 模块集成。目录体现职责分组；任务仓储、账户/文件数据访问、HTTP 认证、文件发布及 PDF 保护校验已分离，并以单元测试约束系统代码对翻译业务的依赖方向。编排与算法仍在同一进程，没有引入完整领域驱动架构。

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
    API -->|渲染预览| Local
    API -->|S3 模式缓存恢复| Objects
```

图中的页面准备与发布由 `DocumentAgent` 实现，并非独立服务。`models/schemas.py` 的 Pydantic 类型在 API、编排和算法间共享。预览、渲染和排版由 `pdf_runtime.py` 的进程级锁协调。对象存储模式仍需要本地工作目录，不能只备份 OSS 就恢复全部任务。

### 核心模块

| 路径 | 修改范围 |
| --- | --- |
| backend/app/main.py、web.py、serve.py | FastAPI 装配、SPA 托管和按环境启动 |
| backend/app/system/config.py、yaml_config.py | 配置模型、校验、YAML 加载与模型设置写入 |
| backend/app/system/auth/ | 单机模式、本地会话、Keycloak、管理员身份、账户仓储与登录接口 |
| backend/app/system/db/ | SQLAlchemy 连接、表定义、数据库版本与迁移 |
| backend/app/system/model/、storage/ | 模型请求限流、运行配置、S3、本地存储和对象元数据 |
| backend/app/system/logging_setup.py、middleware.py、request_context.py、trace.py | 运行日志、请求 ID、网关和诊断日志写入 |
| backend/app/translation/api/ | 文档接口、文档归属校验和个人术语接口 |
| backend/app/translation/application/、agents/ | 用例编排、任务版本与按页发布、模型翻译和修复 |
| backend/app/translation/services/、schemas.py | PDF 解析/排版/QA、任务快照和业务数据类型 |
| frontend/src/shell/、system/、translation/ | 应用导航、会话与模型设置、翻译工作台和业务 API |

后端依赖方向为翻译业务调用系统服务。认证判断用户身份，文档归属和术语范围由翻译业务判断。前端由页面入口和导航组合系统界面及业务页面，业务接口通过 system/http.ts 发起请求。

### 翻译处理流程

1. **上传与归属**：检查 PDF、文件大小、打开密码和页数，保存源文件并关联当前用户；上传本身不启动翻译。S3 模式还上传原文并校验。
2. **启动与解析**：校验所选页码，固定个人配置和术语快照，生成运行 ID；后台任务解析原文，产生文字、行框、字号、图片和区域元数据。当前编排将所选页传入解析器，仅解析本次选中的页面，后续翻译和排版沿用该范围。
3. **识别样式**：使用规则处理明确的结构，对不确定区域结合页面图像进行模型判断，生成样式及排版策略。
4. **翻译区块**：显式选择视觉或自动模式命中视觉模型判定时采用页面视觉翻译；否则使用文本流程。通过区块 ID 将译文绑定回原区域。
5. **校验与回退**：检查空译文、遗漏、受保护内容及结构；对问题区域尝试文本回退或修复，记录仍未解决的问题。
6. **实际试排**：按标题、正文、目录、字段列表等策略回填，利用允许的空白并在字号下限内调整。无法安全容纳的内容保留原文。
7. **发布结果**：仅所选页进入翻译、排版和本次完成统计。单页通过检查后按页序发布；此前已译页面继续保留，未译页面显示原文。组装时合并新译文、此前译文和原页，保持总页数和顺序。
8. **存储与发布**：保存全文译文供逐页预览，并保存报告。存储模式决定是否上传 OSS 以及上传失败是否阻止发布。

每次翻译生成独立的 `translation_run_id`，避免重试时混用上一轮页面。模型配置在任务开始时固定，任务中途修改配置不会改变该任务的模型快照。

### 数据流与存储边界

| 数据 | 当前持久化位置与流向 |
| --- | --- |
| 用户、会话、归属 | `AccountRepository` → `users`、`sessions`、`document_owners` 等关系表；文档接口依赖 `document_access` 校验归属 |
| 全局模型与个人术语 | 模型连接来自当前环境 YAML 的 `llm` 段；个人术语仍在 `personal_terms`。任务启动读取副本，术语快照进入任务元数据 |
| 任务索引与进度 | `DocumentAgent._docs` 内存 + `TaskRepository` 原子保存 `DATA_DIR/documents.json`；该索引为发布权威，启动独占锁后恢复中断状态，没有独立调度器 |
| 解析与翻译结果 | `LayoutBlock` → `TranslatedBlock` → QA/排版报告；写入 `layout.json`、`result.json`，同时保留内存缓存 |
| 原文、页面与最终文件 | 本地 `source.pdf` → 运行目录单页 PDF → `translated.pdf`；预览渲染实际源文件或已发布页 |
| OSS 对象 | `ObjectFiles.put()` → `users/{user_id}/{doc_id}/{source或translated}.pdf`；`user_files` 保存 endpoint、bucket、key、大小、SHA256、pending/active/deleting 状态 |
| 模型输入 | 原文文本、上下文和启用视觉路径时的页面图像发送到所配置服务；本地保存不等于离线处理 |

| 模式 | 原文与译文行为 | 上传失败语义 |
| --- | --- | --- |
| `STORAGE_BACKEND=local`，自动上传关闭 | 本地处理和预览；完成后仍可手动上传译文 | 手动上传失败保留本地译文 |
| `local` + `UPLOAD_TRANSLATED_TO_OSS=true` | 完整译文生成后调用现有 OSS 上传与校验；原文仍本地保存 | 翻译仍可完成并预览，独立记录上传失败，可点“重试上传 OSS” |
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

- 页面准备、预取、语义单元和模型并发由 YAML 配置。各模型客户端实例共用当前进程的请求预算；页面按顺序发布，PDF 原生操作使用串行保护。
- 明确的样式优先用规则识别；复用有效译文及重复内容缓存，减少模型请求。
- 模型排队预算默认 60 秒，请求预算默认 150 秒（包含 SDK 重试）；日志区分排队与请求耗时。PDF 日志新增锁等待与执行耗时，补译日志记录页面与待修复块数量。
- 字体数据及页面渲染使用缓存；全文输出执行字体优化。
- 详情页运行期间约每 2 秒查询轻量进度接口，仅结果版本变化时拉取完整结果；完成或失败后停止定时轮询。
- 列表存在运行任务时约每 3 秒刷新，否则约每 15 秒刷新。

## 目录结构

- `backend/app/system/` 放运行配置、认证、日志、数据库和外部服务适配。
- `backend/app/translation/` 放文档与术语的 HTTP 接口、翻译编排、PDF 处理和 QA。
- `backend/application.defaults.yml` 是统一的配置参考和本地默认值。运行 YAML 同样位于 `backend/`。OIDC 公共 CA 位于 `backend/config/<环境>/`。
- `backend/tests/` 放后端回归测试。
- `frontend/src/` 按应用外壳 `shell/`、账户和设置 `system/`、翻译工作台 `translation/` 划分。浏览器检查位于 `frontend/checks/`。
- 根目录 `scripts/` 放构建与安装脚本：`build-linux-package.sh` 打离线包，`package/` 是随包分发的安装、启停、状态与卸载脚本。根目录 `manage.sh` 和 `manage.bat` 是开发/部署服务管理入口。
- `backend/data/`、`logs/`、`.runtime/` 保存运行数据、日志和进程状态。项目文档位于 `docs/`。

## Jenkins 部署

构建与发布定义由 Jenkins 服务端的 [UAT 任务](http://192.168.21.121:8090/job/uat/job/AcademicTranslate-Agent/) 和 [PRD 任务](http://192.168.21.121:8090/job/prd/job/AcademicTranslate-Agent/) 管理。发布分支以对应任务的检出配置为准。DEPLOY 默认关闭，执行验证、构建和归档。启用 DEPLOY 后，Jenkins 上传后端源码、前端 dist 和运行所需文件，调用仓库中的 manage.sh 管理服务。Git 与 SSH 凭据由 Jenkins 管理。

| 环境 | 服务目录 | 默认回环端口 |
| --- | --- | --- |
| UAT | `/software_team/app/academic-translate` | 9011 |
| PRD | `/home/webmaster/app/academic-translate` | 9012 |

1. Jenkins 在工作区检出源码、验证后端并编译前端。将 Git 中的前后端项目文件和构建后的 `frontend/dist` 一起打包。运行数据与依赖缓存由各环境单独管理。
2. Jenkins 通过 SSH 将整包上传到目标应用目录下的暂存目录并核对清单，安装 `manage.sh` 后调用它停止当前目录的旧服务。
3. 解包安装完整项目，逐项报告落地路径。Jenkins 通过 SSH 单独上传 Git 中对应环境的运行 YAML，首次以权限 600 安装，后续发布保留服务器已有的运行配置。
4. manage.sh 启动单进程，再检查 API 与 SPA。任一步失败时 Jenkins 返回非零，按流水线输出和服务日志人工排查。

构建节点需要 Linux、Python 3.13、Node.js 及 SSH/SCP/sshpass。目标机需要 Python 3.13（含 venv）、tar、curl 和中文字体，并配置 Nginx 的 HTTPS 与回环代理。UAT/PRD 的数据库、SSO、日志和数据目录由各自的 YAML 管理，发布保留当前目录的私有配置与数据。

在 Jenkins 保持 `DEPLOY=false` 并选择 `CHECK_TARGET=true`，可检查目标机上的配置与文件是否可读。

在目标应用目录执行以下命令，将 `uat` 换成实际环境：

```bash
bash manage.sh status uat
bash manage.sh restart uat
```

启动失败查看 `logs/uvicorn.log` 及应用日志。恢复上一版本时重新发布对应的 Git 提交。主机准备和故障处理见[运行手册](docs/operations/OPERATIONS.md)。

## Linux 单机安装包（离线）

面向“一台 Linux 机器、一个模型服务、不需要账号体系”的交付形态：安装包自带 CPython 运行时、全部 wheel、构建好的前端页面和 Noto CJK 兜底字体，目标机**不需要 Python、不需要联网、不需要 root、不注册开机自启**。

在 Linux x86_64 构建机（需 Node.js 与可访问的 pip 镜像）执行：

```bash
cd <仓库根目录>
PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
  bash scripts/build-linux-package.sh --version 20261223-1
# 产物：../translate-agent-dist/translate-agent-single-<版本>-linux-x86_64.tar.gz
```

参数：`--out DIR` 产物目录；`--skip-frontend` 复用已有 `frontend/dist`；`--no-bundle-fonts` 不打包兜底字体。运行时默认取 `/opt/academic-translate-python/cpython-*-linux-x86_64-gnu`，也可用 `PYTHON_RUNTIME` 指定。

目标机安装与运行：

```bash
tar xzf translate-agent-single-<版本>-linux-x86_64.tar.gz
cd translate-agent-single-<版本>-linux-x86_64
bash install.sh --prefix ~/academic-translate --port 9010

bash ~/academic-translate/app/scripts/start.sh
bash ~/academic-translate/app/scripts/status.sh
bash ~/academic-translate/app/scripts/stop.sh
```

安装过程会创建 `<prefix>/{app,data,logs,run}`，用包内运行时创建虚拟环境并离线安装 wheel；随后探测系统字体（fontconfig、Noto/文泉驿常见路径），没有则使用包内 Noto CJK，并写入 `backend/application-local.yml` 的 `fonts` 段。安装检查策略：

默认监听 `0.0.0.0`（任意地址），安装时会写 `server.allow_remote_bind: true`，因此局域网内其他机器可以直接用 `http://<服务器IP>:<端口>/` 访问，不需要 Nginx；需要只给本机用时传 `--host 127.0.0.1`。UAT/PRD 的部署校验仍默认要求回环监听，除非显式设置 `allow_remote_bind: true`。

| 检查 | 失败处理 |
| --- | --- |
| 中文字体 | 硬失败（系统与包内都没有才失败） |
| 数据目录可写、端口可用 | 硬失败 |
| 模型服务连通（一次极小探测） | 默认警告并继续，`--strict-llm` 时失败 |
| 字体与模型同时不可用 | 失败 |

升级时保留 `data/` 与 `logs/`，旧程序移到 `<prefix>/app.old-<时间戳>`。脚本以 `APP_CONFIG_STRICT=1` 运行，确保 YAML 是唯一配置来源——否则登录 shell 里的 `HOST`（tcsh 默认导出）会覆盖监听地址。卸载：`bash <prefix>/app/scripts/uninstall.sh`（加 `--purge` 连数据一起删）。

## 快速开始

### 环境准备

- Python 3.13；后端依赖以 `backend/requirements.txt` 为准。
- Node.js 20.19+（20.x）或 22.12+；当前 Vite 包的要求为 `^20.19.0 || >=22.12.0`。
- 可访问的模型服务；视觉翻译需要模型支持图片输入。
- 中文字体：Windows 自动查找微软雅黑/宋体；Linux 需在 YAML 的 `fonts` 段指向 Noto CJK 等字体（单机安装包会自动探测并写入）。

### 本地项目管理脚本

在项目根目录执行。Windows 使用 `manage.bat`，Linux 使用 `manage.sh`：

```bat
manage.bat setup
manage.bat start
manage.bat status
```

```bash
bash manage.sh setup
bash manage.sh start
bash manage.sh status
```

停止或重启：

```bat
manage.bat stop
manage.bat restart
manage.bat restart backend
```

本地启停使用 `manage.bat` 或 `manage.sh`。

- 前端：<http://127.0.0.1:5173>
- API 文档：<http://127.0.0.1:9010/docs>
- 健康检查：<http://127.0.0.1:9010/api/health>
- 日志：后端 `logs/AcademicTranslate-年月日时分秒.log`，前端 `.runtime/frontend.log`

首次打开后直接进入翻译列表上传 PDF；单机模式的模型连接来自 `application-local.yml` 的 `llm` 段，可调用 `POST /api/llm/test` 自检，改配置后重启后端。账号与统一登录模式仍在“模型配置”菜单里测试和保存连接。进入详情页后可选页翻译和阅读译文。

### 手动启动

后端，在一个 PowerShell 窗口中执行：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.serve local start --reload
```

前端，在另一个窗口中执行：

```powershell
cd frontend
npm install
npm run dev
```

前端开发服务器默认将 API 请求代理至本机后端 9010 端口。管理脚本会把 YAML 中的实际端口传给 Vite，手动启动时可设置 DEV_BACKEND_PORT。默认监听 `0.0.0.0`；局域网设备可访问 `http://<服务机器的局域网 IP>:5173`，需要系统防火墙允许访问。若本机已存在 `frontend/dist`，后端 local 启动会自动同端口托管该页面（与安装包行为一致）；删掉 dist 即回到纯 API 模式。

本地默认是单机版本：`auth_mode: none`，打开页面即进入工作台，不需要注册登录，也不上传 OSS；需要账户隔离或统一登录时再改回 `local`/`sso`。`none` 只能用于 local，部署入口会拒绝该模式。页面图像和待译文字仍会发送给配置的模型服务，本地存储不等于完全离线翻译；不要把当前实现直接作为公开互联网服务部署。

## 配置说明

所有应用配置 YAML 都在 backend/ 下。[application.defaults.yml](backend/application.defaults.yml) 列出完整字段，也是全新本地环境的无凭据默认配置。

| 环境 | 运行文件 | 监听与认证 |
| --- | --- | --- |
| local | backend/application-local.yml，缺失时读取公共默认配置 | 默认 0.0.0.0:9010，单机模式免登录（`auth_mode: none`） |
| uat | UAT 主机的 backend/application-uat.yml | 127.0.0.1:9011，使用统一登录 |
| prd | PRD 主机的 backend/application-prd.yml | 127.0.0.1:9012，使用统一登录 |

首次部署时，以公共默认配置为参考，在目标服务器准备对应的私有 YAML，设置 profile、监听和认证项，再补全该环境的连接参数。私有文件由 Git 忽略。UAT/PRD 只读取各自的运行文件，local 可以使用环境变量覆盖配置。

| 配置段 | 职责与可选项 |
| --- | --- |
| `app`、`oidc` | 认证实现 `none`（单机免登录，仅 local）、`local`（账号登录）或 `sso`（统一登录），以及管理员身份、Keycloak、会话时间与专用 CA。UAT/PRD 走统一登录 |
| `server` | 监听主机及端口、数据目录与 SPA 路径。Jenkins 发布的 SPA 位于 `frontend/dist`。`allow_remote_bind: true` 表示不再要求回环 + 反向代理，单机版默认开启 |
| `log` | 日志级别、目录、文件名、文件日志开关、单文件大小和保留份数 |
| `database` | 当前环境数据库连接。单机留空即用数据目录内的 SQLite；部署环境填写 MySQL |
| `app.storage_backend`、`s3` | 本地或 S3 兼容存储。单机默认 `local` 且 `upload_translated_to_oss: false`，也可为 `local` 开启一份译文上传 |
| `app.model_provider`、`llm` | 模型适配器默认 `openai_compat`。支持模型地址、密钥、请求预算、并发、熔断和 `auto/text/vision` |
| `runtime`、`pdf`、`fonts` | 页面并发、快照队列、版面识别及中文字体 |

文件路径以 `backend/` 为基准。UAT 使用随源码发布的 Keycloak CA，PRD 使用目标服务器上 YAML 指定的 CA。站点 HTTPS 证书由 Nginx 管理。修改多数配置项后重启后端。账号与统一登录模式的管理员通过界面保存全局模型设置时，服务将结果回写到当前环境的私有 YAML；单机模式只在 YAML 的 `llm` 段维护。翻译和视觉角色继承主模型，新任务读取最新设置，运行中的任务使用已有快照。

## 数据与诊断

默认数据位于 `backend/data/`：

```text
data/
├── documents.json                 # 文档索引、状态与进度
├── accounts.sqlite3              # local 的 database.url 留空时使用的账户数据库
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
| `POST` | `/api/documents/{id}/upload-translated` | 上传或重试上传当前已完成译文，无需重新翻译 |
| `POST` | `/api/documents/{id}/rebuild-layout` | 维护用途：复用译文重排 |
| `POST` | `/api/documents/{id}/blocks/{source_id}/retranslate` | 维护用途：区块重译或手动替换 |
| `POST` | `/api/documents/chat` | 文档问答接口，当前主界面未提供入口 |
| `GET` | `/api/llm/config` | 查询脱敏的全局模型配置 |
| `PUT` | `/api/llm/config` | 管理员更新全局模型配置；密钥留空或 `****` 时保持原值 |
| `GET` | `/api/admin/diagnostics` | 管理员查看脱敏后的最近运行日志 |
| `POST` | `/api/llm/test` | 测试模型连接 |

请求体和完整接口定义以运行中的 `/docs` 为准。个人术语管理接口为 `/api/terminology`，详见上方个人空间说明。

## 测试与验证

Jenkins 在流程日志中输出验证及服务状态，并保留上传包。应用文件日志默认写到根目录的 `logs/AcademicTranslate-年月日时分秒.log`，可在 YAML 的 `log` 段调整。

- 在 `backend/` 执行 `python -m unittest discover -s tests -v`。
- 在 `frontend/` 执行 `npm run build` 和 `npm run lint`。
- 接口响应字段变更时，同步核对 `frontend/src/translation/api.ts` 中实际使用的 TypeScript 类型。

本工作区的单测覆盖系统与业务的依赖方向、YAML 配置、SPA、账户权限、术语及文档归属。涉及排版时，使用 `frontend/checks/pdf-browser-check.mjs` 和实际 PDF 样本验证页面渲染。

### 选页解析优化

选页翻译只解析本次所选页的文字、坐标、图片和字体；未选页直接保留原页或已有译文。
仅在翻译失败、需要页级修复时，按需解析相邻页作为上下文；这些页面不加入本次翻译，且同一任务内复用解析结果。
日志 `parse_start.pages` 记录初始解析范围，`context_parse_start.pages` 记录补充上下文范围。
供预览使用的全文 PDF 保留完整页数，因此原页复制和全文合并仍有开销。

### 翻译过程诊断日志

每次翻译生成独立的 UTF-8 JSONL 文件：`DATA_DIR/docs/<doc_id>/runs/<run_id>/translation.jsonl`。
记录原文解析、页面渲染、版面识别、视觉翻译、文本/结构化回退、页面修复、完整性校验、排版及最终拼装。
每条记录含时间、文档和任务标识；模块记录附页码及区块标识，模型请求通过 `request_id` 关联输入、响应和耗时。
可查看完整原文、提示词、模型返回内容、失败原因和排版结果，确定内容在哪一步丢失。
API 密钥与图片二进制内容会脱敏或省略；日志包含文档正文，仅供有服务器访问权限的维护人员排查，随文档删除，不在用户页面公开。
日志仅对新增翻译任务生成，不补写历史任务。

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
| P0 | 硬编码服务端凭据与固定预设 | **凭据未改，策略已统一**：[core/config.py](backend/app/system/config.py)、[llm.py](backend/app/system/model/client.py) 的凭据保持原状；后续按要求将 DeepSeek 归一化扩展为所有账户强制执行 | 单独保留凭据治理建议；不在本次 P1/P2 范围内 |
| P1 | 中断任务停留运行态、重复执行与多进程写入 | [TaskRepository/WorkspaceLease](backend/app/translation/services/task_repository.py) + [启动生命周期](backend/app/main.py)；恢复中断态、保留有效已发布页、拒绝重复任务和旧 run_id 写入 | 覆盖中断、无效页、重复执行、旧版本及跨进程锁；不自动续跑模型，不支持多 worker |
| P1 | 文件、任务及 OSS 发布状态不一致 | 索引/布局/结果使用临时文件、fsync、原子替换；先落盘页与结果再发布索引；启动时校验结果运行版本；对象 pending/active/deleting 状态保留可重试记录 | 写盘失败不破坏上一快照；恢复会保守拒绝未完成发布，不承诺跨存储事务 |
| P1 | 同步 OSS 阻塞 async 路由 | [UploadCoordinator/FilePublication](backend/app/translation/services/file_publication.py) 分离网络与状态；HTTP/翻译在线程上传，完成后校验 run_id；取消等待仍保护在途上传 | 慢上传时健康请求可响应；上传期间拒绝翻译/删除/重排，失败可重试；S3 完整读回校验仍保留 |
| P1 | 慢页阻塞与 PDF 争锁不透明 | [page_pipeline.py](backend/app/translation/services/page_pipeline.py) 独立有界预取窗口；[structured_translator.py](backend/app/translation/services/structured_translator.py) 有界单元并发并按原序归并；[pdf_runtime.py](backend/app/translation/services/pdf_runtime.py) 记录锁耗时 | 测试慢首页面、有界预取、顺序发布与取消；保留 PDF 原生锁，尚未引入 PDF 多进程 |
| P2 | 编排、持久化、发布与校验耦合 | 拆出 TaskRepository、UploadCoordinator、FilePublication、[pdf_validation.py](backend/app/translation/services/pdf_validation.py)；API 不再调用编排器私有文件写入方法 | 静态边界测试 + PDF 回归；编排器仍承担流程控制，算法进一步拆分可渐进进行 |
| P2 | HTTP、账户表及对象 SQL 混杂 | [api/auth.py](backend/app/system/auth/dependencies.py)、[account_repository.py](backend/app/system/auth/repository.py)、[object_repository.py](backend/app/system/storage/repository.py)、[database.py](backend/app/system/db/database.py) 分离；保留 accounts 兼容入口 | 账户隔离、上传/删除失败和补偿回归；仍统一使用 SQLAlchemy |
| P2 | 排版与数学模块双向依赖 | 共用术语解析/格式化下沉至 [terms_layout.py](backend/app/translation/services/terms_layout.py) | AST 内部导入无循环检查，术语/数学排版回归 |
| P2 | 模型能力误判、限流不共享、无限排队 | 全局配置支持 `translation_mode`；[llm.py](backend/app/system/model/client.py) 在同事件循环共享限流，分别控制排队和请求预算 | 显式模式覆盖名称推断、跨实例限流、排队超时释放验证；`auto` 与 P0 预设保持兼容 |
| P2 | 依赖来源不一致、数据库无版本 | 后端依赖统一到 [requirements.txt](backend/requirements.txt)；[schema_migrations.py](backend/app/system/db/schema_migrations.py) 新增版本 1 基线与不兼容检查 | 全新数据库、旧无版本库保留数据、重复迁移测试；SQLite 已测，MySQL 实际部署仍需验证 |

建议继续采用模块化单体。当前恢复策略是“保留已发布结果并允许重试”；需要跨机器调度、自动续跑或多进程扩容时，仍应先设计持久队列、租约及数据库任务状态机，并新增 ADR。

### 数据库升级与验证

后端初始化数据库时会检查 schema 版本并应用所需迁移。连接地址来自当前环境的 `database.url`，local 配置留空时使用 SQLite。部署前确认环境及目标数据库。

[系统与业务边界测试](backend/tests/test_system_and_translation_boundaries.py) 由 unittest 与 Jenkins 自动执行。通用全量测试与前端构建命令保持不变；模型快照测试显式使用自定义 provider，避免把既有 DeepSeek 归一化行为误判为回归。

### 待确认事项

- **部署状态**：线上版本以 Jenkins 构建记录与目标机 manage.sh status 输出为准。
- **OSS 连通性**：已有上传逻辑和测试不证明当前环境上传成功；需核对实际 endpoint/bucket、凭据注入、数据库归属记录、bucket 版本控制及网络访问。不要在 README 写入真实密钥。
- **模型能力与凭据策略**：预设名称不证明服务支持视觉输入；需实测图片请求。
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

生命周期、页面准备、按序翻译流程与发布拆分到 `backend/app/translation/application/`，排版规划提取到 `services/compose_strategies.py`。新增有序快照、取消收尾、惰性构造与应用关闭管理，保留当前 HTTP 接口、JSON 格式和单 worker 约束。`SNAPSHOT_MAX_PENDING` 默认 32。前端的响应类型和状态映射分别维护在 `translation/api.ts` 与 `translation/documentStatus.ts`。完整验证和已知取舍见 [CHG-001](docs/changes/CHG-001/testing.md)。

## Keycloak 统一登录（CHG-20261021-017）

生产默认 AUTH_MODE=sso；未配置统一认证时拒绝登录，不自动退回本地密码。
参考对应环境 YAML 的 oidc 段配置同 Realm 的独立 academic-translate Client：
授权码+PKCE S256，回调 APP_PUBLIC_URL/api/auth/oidc/callback，
退出回跳 APP_PUBLIC_URL/api/auth/oidc/logged-out，后台注销 /api/auth/oidc/backchannel-logout。
生产使用HTTPS9010→回环9011；HTTPS 由服务器上的 Nginx 配置管理，该段记录历史发布。
只信任回环代理，使用公司CA，不关闭TLS验证。回调URI精确匹配，禁用Implicit和Direct Access Grants。
每个Keycloak身份按issuer+sub创建独立本地资产ID，数据库不再管理其登录密码。
本地会话最长300秒并受ID Token到期限制；过期通过已有Keycloak会话自动重建。
后台注销及时失效，禁用账号的未通知会话最迟300秒失效。
统一退出可能要求Keycloak确认，并影响同Realm其他系统。
开发模式须显式 AUTH_MODE=local，禁止将其部署到生产；测试账户隐私用例明确隔离此模式。

历史账户和资产清理记录见 [CHG017](docs/changes/CHG-20261021-017/status.yaml)。


### 统一退出返回门户（CHG019）

SSO 部署须在 YAML 的 oidc 段设置 `portal_allowed_origin` 和 `portal_login_url`。前者是受信任的 HTTPS 门户源（无路径），后者必须为同源 `/signin?reauth=1`。缺少或不匹配配置时，新版 SSO 服务启动检查失败；先发布支持该入口的门户，再发布翻译应用。正常单点进入仍不强制输入密码。

翻译 Client 独立保留原回调，只设置 `login_theme=enterprise-portal-v1` 复用已安装主题。统一退出完成后经一次性回调进入门户统一登录页，再次认证回门户首页。失败页提供受控重试，不自动回到翻译工作台。Keycloak 可能要求确认注销；登录页出现不代表所有应用会话已撤销，须联调 backchannel。

数据库版本 3 新增独立注销事务表，不清理账号或资产。启动前备份数据库，升级后验证版本 1/2/3。回滚到版本 2 的旧程序前必须停止翻译服务并持有工作区维护锁：核对目标数据库及备份，在事务内仅移除 `schema_versions` 中版本 3 的记录（保留新表及所有业务数据），再恢复旧程序；否则旧程序会拒绝新版 schema。重新升级会幂等建立版本 3。若迁移异常或版本高于 3，应停止并诊断，不能批量删除版本记录。应用自动回滚不能代替此维护步骤。
