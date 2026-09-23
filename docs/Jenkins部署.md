# Jenkins 无 Docker 部署

## 当前服务器配置

当前 Jenkinsfile 为 `sh-AI-WS121` 配置了 `/opt/nodejs/bin` 和 `/opt/academic-translate-tools/bin`，Python 3.13 独立安装，不替换系统 Python。

`SYSTEMD_PREINSTALLED=true` 表示 `academic-translate.service` 已由管理员预装并启用开机启动，固定监听 9010。Jenkins 仅有重启、停止本项目服务的 sudo 权限，不需要安装服务文件或通用 sudo 权限。部署仍会构建新版本、切换 current、健康检查并在失败时回退。修改端口需要同时更新管理员维护的服务配置。

代码仓库：[内网 GitLab](http://192.168.21.121:8929/root/AcademicTranslate-Agent)。流水线：[Jenkins](http://192.168.21.121:8090/job/AcademicTranslate-Agent/)。Jenkins 使用仅限本项目的 read_repository 部署令牌（到期日 2027-09-23），不存储 GitLab 管理员密码。

当前部署目录为 `/data/jenkins/academic-translate`。应用入口为 `http://192.168.21.121:9010`。

## 导入步骤

1. 新建 Pipeline 任务，选择 **Pipeline script from SCM**。
2. 选择 Git，填写本项目仓库、分支及已有凭据。
3. Script Path 保持 `Jenkinsfile`，保存并构建。

流水线内置环境检查、后端测试、前端构建、打包归档、发布、健康检查和启动失败回退，无需逐条配置构建命令。需要 Jenkins 已有 Pipeline、Git 插件。

默认部署到 **当前执行节点**，核对主机名为 `sh-AI-WS121`，不会自动 SSH 到工作站。多节点 Jenkins 请将 Jenkinsfile 的 `agent any` 改为目标工作站已有的节点标签。仓库凭据、执行节点、系统权限不能由项目脚本自行创建。

## 自动生成的构建参数

| 参数 | 默认值 | 作用 |
| --- | --- | --- |
| DEPLOY | true | 构建后部署；关闭则仅测试构建和归档 |
| TARGET_HOST | sh-AI-WS121 | 部署主机核对 |
| APP_PORT | 9010 | 网页和 API 共用端口 |
| PYTHON_BIN | python3.13 | 节点上的 Python 程序 |

## 节点一次性准备

- Linux x86_64、systemd、Python 3.13（含 venv）。不要覆盖 EL8 系统 Python。
- Node.js 20.19+（20.x）或 22.12+、npm、Git、curl、tar、flock。
- Noto Sans CJK 和 Noto Serif CJK 的 Regular、Bold 字体。
- 能访问 Git、Python/npm 包源及模型接口；端口 9010 可用并允许内网访问。
- 当前预安装模式：管理员安装 `deploy/academic-translate.service` 和 `deploy/academic-translate.sudoers`，确认路径与机器环境一致，使用 visudo 校验，再启用服务。Jenkins 只需本服务的 restart/stop 权限。
- 仅在 `SYSTEMD_PREINSTALLED=false` 的通用模式下，部署脚本才需要额外的服务文件安装及 systemctl 管理权限。

脚本不会修改软件源、系统 Python 或防火墙，也不会静默安装系统软件。缺少前提时会停止并报错。因此仅导入 Jenkinsfile 不能替代执行节点的环境准备。

字体从 `/usr/share/fonts` 或 `$HOME/academic-translate/shared/fonts` 查找，支持标准名称 `NotoSansCJK-Regular.ttc` 或 `NotoSansCJKsc-Regular.otf`，以及对应的 Serif、Bold 文件。未找到字体时构建前即失败。即使关闭 DEPLOY，排版测试也需要字体。

## 部署结构

```text
$HOME/academic-translate/
├── current -> releases/当前版本
├── releases/时间-构建号/     # 应用、dist、独立 Python 虚拟环境
└── shared/
    ├── backend.env          # 环境配置，首次创建后保留
    ├── data/                # 文档、译文、模型配置
    ├── fonts/               # 可选字体
    └── logs/backend.log     # 应用日志
```

HOME 为 Jenkins 执行账户的主目录，不是工作区。前端使用 npm ci 和 npm run build；后端每个版本独立安装 requirements.txt。发布包只包含应用、依赖清单、前端 dist 和脚本，不包含密钥、PDF、用户数据、虚拟环境。依赖安装仍需访问包源，此包不是完全离线安装包。

systemd 服务名称为 `academic-translate`，使用 Jenkins 执行账户、单个 worker、不启用热重载。生产入口为 `app.web:app`，同一端口提供前端与 API，无需单独安装 Nginx 或运行 Vite。支持前端路由刷新，未知 API 和缺失资源返回 404。需要 HTTPS、认证时可接入公司网关。

首次访问 `http://sh-AI-WS121:9010`，在模型配置页面填写连接信息。配置与用户文档保存在 shared/data，升级不会覆盖。本机 Windows 历史文档不会自动迁移。

Linux 字体通过 CJK_SANS_REGULAR、CJK_SANS_BOLD、CJK_SERIF_REGULAR、CJK_SERIF_BOLD 传入；yahei/simsun 分别映射到提供的无衬线/衬线字体。字体宽度可能与 Windows 不同，上线需复核样本 PDF。

## 发布保护与回退

- 新版本构建、测试、安装依赖和字体检查完成后才切换。
- 使用文件锁避免多个任务同时发布到同一目录。
- 检查旧服务是否存在运行中的翻译/重排任务，若有则拒绝发布。
- 检查与重启之间仍存在短暂竞争窗口，须在维护时段发布，期间不要提交新任务；重启会短暂中断访问。
- 切换后检查 API 和首页；失败恢复旧版本链接及服务配置。首次发布失败则停止服务，没有旧版本可回退。
- 回退只针对应用，不回滚共享数据。历史版本不自动删除，由管理员确认后清理。

## 日志与维护

Jenkins 自动归档阶段日志、tar.gz 发布包和 SHA-256 文件。阶段日志位于 ci-output；详细应用日志位于 shared/logs，服务启动错误可查 journalctl。

```bash
systemctl status academic-translate
journalctl -u academic-translate -n 200 --no-pager
sudo systemctl restart academic-translate
sudo systemctl stop academic-translate
```

这些日志覆盖发布过程，不代表已完成所有业务操作的日志改造。

## 验收

检查 Jenkins 测试通过、字体预检通过、首页/API 可访问；上传样本并验证中文排版、下载、重启后的历史记录。真实 PDF 样本不在仓库时，对应测试会跳过。

应用没有用户认证，仅适用于可信内网；不要公开模型配置接口到互联网。
