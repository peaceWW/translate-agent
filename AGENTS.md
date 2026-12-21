# AI 工作入口

项目为 AcademicTranslate Agent：Python/FastAPI PDF 翻译后端与 React/TypeScript 阅读工作台。

开始任务先读 README.md、[文档审计](docs/document-audit.md)、[流程](docs/process/lifecycle.md)、[交接契约](docs/process/stage-contracts.md)。涉及具体变更时先恢复 docs/changes/<change_id>/status.yaml，核对实际代码和未提交修改。

- 业务规则读 [BUSINESS](docs/business/BUSINESS.md)；模块和接口读 [ARCHITECTURE](docs/architecture/ARCHITECTURE.md)；测试读 [TESTING](docs/testing/TESTING.md)；部署读 [运行手册](docs/operations/OPERATIONS.md)。
- 技能选择读 [清单](docs/skill-management/installed-skills.md)、catalog.yaml、routing.yaml。用户级技能并不随仓库分发；实际执行前确认技能可用并阅读依赖规范。
- 保持 API 认证与归属校验、服务层仓储边界、任务运行版本和页面发布一致性；不绕过 PDF 内容保护与 QA。
- 系统能力放在 `backend/app/system/`，文档、术语及 PDF 翻译放在 `backend/app/translation/`。系统包不依赖翻译包。前端按 `shell/`、`system/`、`translation/` 维护。新增模块先核对 README 的职责表。
- 独立脚本集中在根目录 `scripts/`。
- 应用 YAML 共用 `backend/`。`application.defaults.yml` 维护配置说明和本地默认值；`application-<环境>.yml` 是该环境的私有运行配置，由 Git 忽略。
- 修改后按影响执行后端 unittest、前端 build/lint；只发现命令不代表已经验证。不要为文档初始化启动服务、迁移数据库或部署。
- 需求→产品→研发→测试→归档→交付；按授权推进，必要确认沿用已有证据，不重复询问。小改动可以裁剪文档，须记录理由与替代验证。
- 业务、架构、长期测试各一份主文档；变更过程和运行日志进入 changes。已生效变更归档时增量同步长期文档。
- 保护用户修改，不写入凭据或私人文档。当前 .gitignore 明确忽略 docs/：本地文档需单独备份，未获任务指示不修改忽略策略。
- 状态如实区分已生成、已检查、已确认、已发布；不把技能定义当后台调度器。
