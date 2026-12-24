# 功能报告关联任务接口

用于本机安装的 `nami-feature-market-report` 技能：生成单文件 HTML 后，把报告上传并关联到用户提供的已有任务。任务列表、负责人视图、编辑框和详情显示的任务ID均为已有 `Task.id`，不会新增任务或额外编号。

## 调用顺序

1. 通过现有 `POST /api/auth/login`（`username`、`password`）取得普通用户 access token；已有会话可复用，过期通过 `/api/auth/refresh` 刷新。
2. `GET /api/tasks/{task_id}` 核对任务标题、项目及 `can_upload_feature_report`。未登录拒绝访问；访客可读取但不能上传。
3. `PUT /api/tasks/{task_id}/feature-report` 上传报告，使用用户 `Authorization: Bearer <access_token>`，不使用设备 token。
4. `GET /api/tasks/{task_id}/feature-report` 鉴权下载保存的附件，核对 SHA-256 后记录成功回执。

上传请求 JSON：

```json
{"name":"功能报告.html","content":"<!doctype html><html><body>完整报告与内嵌截图</body></html>"}
```

成功响应示例（摘要仅为格式说明）：

```json
{"code":0,"data":{"task_id":123,"task_title":"需求标题","project_id":1,"filename":"功能报告.html","sha256":"完整SHA-256十六进制摘要","size_bytes":1024,"unchanged":false}}
```

附件槽与编辑任务中的「功能说明 → 上传本地 HTML」相同；日报合并功能继续读取同一字段。上传只替换这个任务的 HTML 附件，保留文字功能说明、状态、负责人、需求文档和派单信息，不创建任务、不发送派单通知。同名同内容重试返回 `unchanged: true`。上传权限为项目 admin/member 或平台管理员。

文件校验沿用现有 `FeatureHtmlUpload`：UTF-8 `.html`/`.htm`，最多 30 MiB，须有 HTML 正文，拒绝非法文件名、NUL 和无效内容。报告中的每个 `<img>` 都必须使用 `data:image/...;base64,...` 内嵌数据；本地路径、`file://`、远程 URL、空 `src` 会返回 422，并在错误中列出图片序号和原始 `src`，不会覆盖原有报告。下载以附件返回，设置 `nosniff`、`sandbox` 和私有不缓存。

错误：401 会话过期；403 无项目权限/不能编辑；404 任务或报告不存在（旧平台也可能尚无接口）；422 文件校验失败；413 通常来自网关。断线发生在提交之后时，结果可能已写入，应保留同一任务和文件重试并回读，不能直接宣称未上传。

## 发布与验证

无需数据库迁移。部署后端新增接口并重新构建前端后，线上才能显示任务ID并接收报告。独立的本机技能位于用户技能目录，未修改仓库中的技能副本。新技能遇到旧平台会保留本地报告并说明接口尚未发布。

后端：`cd backend && PYTHONPATH=. python scripts/test_task_feature_report.py`，使用独立内存数据库、真实登录和项目角色校验，验证关联现有任务、附件回读、重复提交和无权限拒绝。
