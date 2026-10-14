# OSS 文件存储与历史迁移

## 存储范围
原文 source.pdf 和成功发布的全文 translated.pdf 保存至私有 S3 bucket。user_files 保存 doc_id、user_id、kind、endpoint、bucket、object_key、SHA256、大小与状态；位置为 endpoint/bucket/object_key，不保存会过期的签名 URL。访问继续使用现有登录会话和 document_owners 校验，不开放 bucket 公共访问。

PDF 引擎需要本地路径，因此处理期间下载校验后的缓存。布局 JSON、逐页译文、图片和任务状态仍在 DATA_DIR 工作目录。这些不是原文的永久存储。不要直接清空 DATA_DIR，它仍承载任务状态。

## 配置
安装 backend/requirements.txt。生产 backend.env 配置：

```dotenv
STORAGE_BACKEND=s3
S3_ENDPOINT_URL=http://192.168.21.121:8333
S3_BUCKET=academic-translate-files
S3_REGION=us-east-1
S3_ACCESS_KEY=<访问密钥>
S3_SECRET_KEY=<私有密钥>
DATABASE_URL=<现有 MySQL URL>
```

凭据仅写服务器受限环境文件，不提交仓库。应用使用 accounts.engine，自动创建 user_files；保留现有用户、会话和文档归属表。新 bucket 必须关闭版本控制，否则普通 DeleteObject 只写删除标记，不能保证物理删除。

## 历史迁移
先暂停文档上传、翻译和删除，在部署版本的 backend 目录执行。迁移脚本读取 DATA_DIR/documents.json，用户归属从现有 MySQL document_owners 读取。缺失用户归属或文件时报告失败，不猜测和分配用户。

```bash
python scripts/migrate_files_to_oss.py --report migration-preview.json
python scripts/migrate_files_to_oss.py --apply --report migration-applied.json
python scripts/migrate_files_to_oss.py --apply --prune-local --report migration-pruned.json
```

默认不上传、不删除 PDF；第一次数据库连接可能初始化缺失表。--apply 上传且校验，--prune-local 在完整性校验成功后删除本地原文和完整译文。迁移可重跑，已有同 SHA256 active 文件验证后跳过；pending 上传可重试；deleting 文件必须先完成删除流程。原文不允许覆盖，译文可以随重排更新。

确认所有条目成功、无 running/pending/deleting 异常后，部署应用改动并启用 STORAGE_BACKEND=s3。开启前必须完成历史迁移；S3 模式不会回退读取未迁移的本地原文。

## 故障处理
新上传失败会尝试删除对象并回滚归属，补偿失败时保留 pending/deleting 记录，避免对象位置丢失。历史迁移失败可重跑；无任务的残留记录需运维按 user_files 的 bucket/key 检查并清理。删除失败保留 deleting 与归属记录，用户重试删除可继续。只有对象删除、可见性检查、本地清理和数据库清理成功才返回成功。数据库与 OSS 无分布式事务，服务应使用单进程部署并避免迁移与业务并行。

## 验证
自动测试覆盖归属、对象校验、缓存损坏恢复、上传失败、删除重试、迁移预览和幂等执行；上线前验证真实 OSS/MySQL 读写删除。S3 客户端基于 [Boto3 官方文档](https://docs.aws.amazon.com/boto3/latest/guide/s3.html)。
