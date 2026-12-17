# Visual Knowledge Workbench v2 (`visual-knowledge-v2`)

Production-grade multi-disciplinary visual knowledge collection, verification, AI vision generation/audit, and batch delivery workbench.

## Architecture

- **Web Workbench**: Vue 3 + TypeScript + Tailwind CSS v4 + Reka UI (`frontend/`)
- **Control Plane & API**: FastAPI + SQLAlchemy 2.0 + Alembic (`backend/app/`)
- **Database**: PostgreSQL 16 (3-layer domain model: `Site` / `SiteScope` ↔ `CollectionRun` ↔ `DeliveryBatch` / `ImageAsset` / `AssetAnnotation`)
- **Async Execution**: Redis 7.4 + Celery (4 isolated queues: `collection`, `vision`, `maintenance`, `notifications` + Celery Beat)
- **Script Isolation**: Dedicated `script-sandbox` container + `egress-proxy` (blocks private/loopback/metadata IPs, allows TCP 80/443 public egress only)
- **Object Storage**: `BlobStorage` (`STORAGE_BACKEND=local|s3`) stores primary asset images in `batch_1`, `batch_2`, and subsequent directories or S3 prefixes, with up to 3,000 images each.

## Quick Start (Docker Compose)

1. Copy configuration files:
   ```bash
   cp .env.example .env
   # Optional: copy compose.override.example.yaml compose.override.yaml for local mounts/overrides
   ```
2. Start the full stack (ports configured to avoid colliding with v1: UI `18081`, PostgreSQL `15433`, Redis `16379`):
   ```bash
   docker compose up -d --build
   ```
3. Run database migrations and sync repo-managed collectors:
   ```bash
   docker compose exec api alembic upgrade head
   docker compose exec api python -m app.commands.cli sync-collectors
   ```
4. Open `http://127.0.0.1:18081` (configure LLM / VLM providers in **Model management**).

## Production Server Deployment Notes

- **Optional password gate**: Set `AUTH_PASSWORD="your-strong-password"` in the Git-ignored `.env`. The workbench shows an in-page password dialog and protects API access with a signed, HttpOnly session cookie. Leave the setting empty to disable the gate. After changing the password, run `docker compose up -d --no-deps --build api frontend` to apply it.
- **Persistent Secrets**: Set `STORAGE_BACKEND` / environment config cleanly and persist `DATA_DIR/.secrets/provider.key` before configuring provider API keys.
- **Object Storage**: Set `STORAGE_BACKEND=s3`, `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, and `S3_SECRET_ACCESS_KEY` to store image blobs in S3/MinIO instead of local disk.
- **Queue Workers**: Scale `worker-collection` and `worker-vision` independently according to site crawling vs. VLM throughput needs.

## Migrating Data from v1 (`visual-knowledge-collection`)

To place existing assets into the numbered directories after upgrading to `0014_asset_image_batches`, run `docker compose exec api python -m app.commands.cli rebatch-images`. Keep the old image storage accessible while the command runs. Each group of database references is updated after its new files have been written. The command can be run again after an interruption and leaves the source files in place.

Dry-run against a live v1 PostgreSQL instance (or SQLite file via `--from-sqlite`) and verify row counts without committing changes:

```bash
cd backend
python -m app.commands.cli migrate-v1 \
  --from-pg postgresql://workbench:workbench-local-dev@127.0.0.1:15432/visual_knowledge \
  --v1-secrets-dir /path/to/visual-knowledge-collection/data/.secrets \
  --image-mode in-place \
  --dry-run
```

Run the live migration (remove `--dry-run`, optionally pass `--v1-images-dir` with `--image-mode in-place|copy|hardlink` and `--verify-images`):

```bash
python -m app.commands.cli migrate-v1 \
  --from-pg postgresql://workbench:workbench-local-dev@127.0.0.1:15432/visual_knowledge \
  --v1-images-dir /path/to/vk-images \
  --v1-secrets-dir /path/to/visual-knowledge-collection/data/.secrets \
  --image-mode in-place
```

## Syncing Git-Managed Collectors

Collectors under `collectors/<slug>/` (`manifest.json` + `collect.py`) are versioned in git and synced into `sites`:

```bash
cd backend
python -m app.commands.cli sync-collectors
```

## 图片来源、验收和续编

升级到 `0013_resume_snapshot` 后需要同时更新后端、沙箱和前端。现有已激活的旧脚本保留原执行范围。V3 验收以栏目为单位，只有独立验证通过的栏目和入口可以运行。待核查栏目保留采集进度。新版本覆盖减少时，请在脚本实验室核对通过和待核查列表，再手动切换。

- 普通图片和官方静态 SVG 直接输出 `image_url`。SVG 由沙箱在禁止网络请求的页面内转换，默认长边 2048 像素，最长边上限 4096。PNG 用于识图、预览和交付，SVG 原件通过资产详情下载。
- 对于用记录 ID 构造图片地址的 JSON API，在 `extraction` 中指定 `id_path`、同源 `image_template` 和可选 `detail_template`，模板仅允许一个 `{id}`。脚本返回同一 ID 的 `stable_id`。可用 `required_path` 指定必要图片数据，值为空的记录返回 `{"event":"skip","reason":"missing_image","stable_id":"…"}`。网络异常不能当作缺图跳过。
- 对网页元素，在 `extraction` 中指定 `items_css`，`capture_method` 选 `browser_download`、`inline_svg` 或 `element_screenshot`。脚本返回同名方式、等于 `items_css` 的 `selector`、从 0 开始的 `index`、`page_url`、唯一的 `stable_id` 以及去除原片段并追加 `#element-序号` 的 `image_url`。沙箱重新定位并采集，目标应能在来源页重现。旧脚本仍可运行本地文件模式，新版本需提供可复核的来源。
- 编写前优先抽样，取得可执行的提取规则后就试跑。试跑、修正和分批验收共用任务预算。默认总探测 120 次，其中编写预留 16 次、独立验收预留 24 次。任务最长 60 分钟，最多试跑 8 次、修正 4 次。报告中的缓存读取量已包含在输入 Token 中。
- 首批独立验收通过后，脚本可通过 `discover_scopes(ctx)` 返回包含 `scope_key`、`entry_url` 和 `label` 的栏目。系统默认每批补验 8 个同站入口，仅将已验证的栏目加入可采范围。同类结构问题最多集中修正一次。部分通过不代表全站已采全。
- 补验期间点击“结束补验并采集”会在当前栏目结束后交接，接口为 `POST /api/v1/sites/{site_id}/author/{job_id}/collect-after`，参数沿用采集接口。未提出该请求时，编写任务不会自动发起正式采集。
- “继续编写”调用 `POST /api/v1/sites/{site_id}/author` 并传入 `resume_report_id`。不指定报告时默认恢复同站点、同入口的可用进度，传入 `fresh_start=true` 可从头编写。恢复时重新核对关键样本，旧凭据仅供参考。模型单次请求默认限时 300 秒，可在「采集策略 → 高级预算」调整。传输中断或超时后最多重试两次，分别等待 2 秒和 5 秒。每次重试重新计算请求时限，所有尝试受当前阶段剩余时间限制。预算耗尽后需手动续编。
- 在仓库根目录运行 `docker compose run --rm --no-deps -T script-sandbox python - < backend/tests/browser_capture_smoke.py`，可用本地图表验证 Canvas、WebGL、内联 SVG 和空白截图拦截。

## Local Development & Tests

网站图片说明辅助知识点生成的字段契约、模块清单、兼容范围与部署步骤见 [功能说明](docs/source-image-context.md)。

```bash
# Backend tests (requires PostgreSQL; default TEST_DATABASE_URL points to local port 15433)
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
pytest

# Frontend build check
cd ../frontend
npm install
npm run build
```


## 服务商与任务模型

在 **系统设置 → 服务商与模型（/settings/models）** 保存服务商连接，再拉取并勾选模型，或手动填写上游模型 ID。模型可登记类型、输入输出模态、工具与推理能力和上下文长度。Pi 使用所选模型的上下文长度安排输出与压缩。在 **任务绑定（/settings/models/tasks）** 为主 Agent、子 Agent、视觉和审核分别绑定模型并设置思考强度。审核可跟随视觉模型，思考强度也可单独设置。API Key 使用现有密钥文件加密，需随数据卷一同保留。

保存任务绑定后可手动测试。Agent 测试验证工具调用和结果回传，视觉及审核用合成图片验证识图和 JSON 输出。结果展示实际使用的协议，连接、模型、密钥或思考强度变化后显示待验证。待验证或失败的状态仍允许任务运行。探索的网页搜索能力通过主 Agent 下方的专用检查验证。

升级时自动显示已有模型配置。未被设置页接管的字段继续使用原数据库配置及 `.env` 默认值。新服务商与任务绑定沿用现有数据库表。连接费用所需的调用归属字段由迁移 `0010_connection_billing` 创建，升级后重建 API、worker、Pi Agent 和前端。旧模型设置的写入接口已迁移至 `/api/v1/settings/llm`。回滚到旧版本会回到升级前的配置，使用新设置页保存的绑定由新版本读取。

## 模型调用记录

左侧 **模型调用记录（/model-calls）** 页面提供服务端分页检索，可按时间、服务商、模型、阶段、状态和站点筛选。新调用仅永久保存摘要：模型与服务商、阶段与操作、关联站点/资产/任务、状态、时间、耗时、HTTP 状态、Token、费用与单价快照、尝试链、图片元数据和最多 1000 字符的脱敏错误摘要。关键词搜索覆盖这些摘要字段；已有完整记录仍支持按原有正文搜索并在详情抽屉展开和复制。

新调用不保存提示词、请求参数、结构化响应、原始响应或事件流，也不会把这些正文复制到关键词索引。图片只保留 MIME、大小、SHA-256 和可用的资产关联，Base64 字节、认证头和密钥不保存。已有正文保留，不执行清理或重写。摘要、图片元数据及其索引仍会随调用次数增长，但不再随新调用的提示词和响应长度增长。

每次推理请求会先将 `started` 记录及关联的 `model_usage` 账单行持久化，再检查任务租约并发出请求；数据库不可写时不外呼。进程退出前未完成的请求保留为进行中记录。连接测试、重试、兼容性探测和参数回退均记录，单纯的 `GET /models` 不记录。每次实际请求各计一次调用，Token 和费用只按服务商返回的已知用量计算。

迁移 `0008_model_call_logs` 创建调用审计表和索引，并将既有 `model_usage` 回填为历史摘要；旧账单没有提示词、响应、耗时或 HTTP 状态，无法追溯补录。此次摘要存储调整不新增迁移，更新 API 和所有模型调用 worker 即可生效。

## 费率、预算与定时用量汇总

在 **系统设置 → 预警与通知（/settings/alerts）** 配置生产异常规则、预算预警、定时用量汇总和邮件通知。在工作台的 **告警记录（/alerts）** 查看、确认告警或查看已恢复的记录，可通过「预警设置」直达配置。模型单价在模型详情和 **费率总览（/settings/models/rates）** 维护，仪表盘和预算预警均可直达费率总览。

### 生产异常规则

两项规则分别提供全局开关和整数阈值，默认均启用，保持升级前的预警行为：

- **未成功入库预警**：默认 3 小时，可设置 1–720 小时。只监控存在排队或运行中采集任务的站点，以活动任务开始时间（未开始时使用排队时间）与最近新增入库时间的较晚者计时。达到阈值时触发提醒；仅开启定时采集但当前空闲的站点不会触发。
- **大量 Token 消耗但无新增数据**：默认 500,000 token，可设置 1–1,000,000,000,000 的整数。按站点累计最近一次新增入库后的已知输入与输出 token，包含采集、识图和审核等阶段，任务结束后仍持续监控；从未入库时以站点创建时间为起点。达到阈值时触发严重预警。缓存读取 token 已包含在输入内，不重复相加，未知用量不参与累计。

新增数据指成功创建新的 Asset，去重、过滤和失败均不算新增。已删除站点不参与评估。保存配置后由现有维护任务在下一次评估时生效，通常一分钟内；关闭规则、提高阈值或新增入库后，不再满足条件的预警标记为已恢复，并复用现有恢复邮件机制。持续中的同一预警不重复发送触发邮件。规则开关和生产预警邮件开关独立。

新增接口（带 `/api/v1` 前缀）：`GET /alerts/rules-settings` 和 `PUT /alerts/rules-settings`。输入与响应字段为 `no_ingest_enabled`、`no_ingest_hours`、`token_without_ingest_enabled`、`token_without_ingest_threshold`；数值字段只接受整数，拒绝字符串、布尔值及小数。配置使用现有 AppSetting 的 `alerts.production_rules` 键保存，无需新增迁移或环境变量。缺少配置或配置内容损坏时采用默认值。

模块边界：`alerts/contracts.py` 定义共享类型；`rules_settings.py` 仅负责配置校验与持久化；`queries.py` 只读生产快照；`rules.py` 仅进行纯规则计算；`service.py` 编排评估并复用预警生命周期。规则模块不依赖数据库、邮件、API 或任务队列。前端由独立的 `ProductionAlertRulesSettings.vue` 卡片加载和保存，页面只组合组件，采集和模型记账流程无需感知规则配置。

### 模型与单价

在「费率总览」按上游模型 ID 设置通用费率，所有服务商连接均可使用。新调用优先使用当前连接、当前账单币种的模型专属费率，缺省时按完整模型 ID 匹配通用费率。两者均未设置时显示未定价。更改账单币种后，原币种专属价保留，待按新币种重新确认。历史费用沿用调用时的快照。

升级时，只有一条旧费率的模型自动沿用该价格作为通用费率。同一模型 ID 在多个 API 地址下都有旧费率时，暂时按原地址匹配。请在「费率总览」为该 ID 保留一条通用费率，其他价格可在对应连接的模型详情中保存为专属费率。

“获取模型”可选择任意已保存密钥的服务商连接。服务端拉取上游目录并补入本地手动添加的模型，API Key 不返回浏览器。当前服务商价格适配支持 OpenRouter 的 pricing.prompt／pricing.completion；缺少服务商价格时，从 LiteLLM 公开目录按完整模型 ID 精确匹配 USD 参考价，不猜测模型别名。输入／输出价格均转换为每百万 token 单价；缓存读取价可手动填写，留空时沿用输入价。公开目录缓存一小时，网络超时十秒。

结果勾选后才添加到表单，按模型 ID 去重，已有手动费率保留。价格缺失时留空并在保存前要求补齐，不能自动按零计费。币种不一致时在获取结果中展示参考价，添加到表单后需手动填写目标币种单价，不自动换汇。自动价格记录来源、获取时间和参考价标识，手动修改后标记为手动配置。

### 汇总发送

先在同一页面下方保存 SMTP、发件人和收件人，再启用汇总。汇总与生产预警邮件的开关独立，共用 SMTP 和收件人。默认关闭、每小时一次；可选择分钟／小时／天，输入正整数，范围为 1 分钟至 365 天。启用或修改间隔后等待一个完整间隔；重复保存相同配置不重置计时。“立即发送”无需启用周期汇总，提交后显示排队和投递状态。

可多选当天、本月和累计统计范围，默认当天与累计；下次发送时间可按北京时间设置，后续继续按已选间隔发送。“当天”和“本月”按 Asia/Shanghai 日历边界划分；token 为输入与输出之和，缓存读取 token 已包含在输入 token 内；费用按币种分别列出，并使用调用时保存的价格快照。未知用量、未定价调用单独提示，零消耗仍发送。

配置、下一次执行时间和邮件快照保存在 PostgreSQL。维护任务仅生成汇总，notifications worker 负责投递，避免汇总 SMTP 阻塞维护任务。调度使用事务锁及唯一去重键，停机恢复只生成一份最新汇总。投递使用三分钟租约，最多尝试五次，重试间隔为 30 秒、1 分钟、2 分钟、4 分钟；重试复用原始快照。关闭或修改周期配置会取消尚未发送的旧周期记录，已经开始的 SMTP 发送可能完成。SMTP 采用至少一次投递语义，远端接收成功但本地未记录成功时仍可能重发。

### 部署

更新代码后先构建镜像、执行数据库迁移，再启动各服务：

```bash
docker compose build api frontend
docker compose run --rm migrations
docker compose up -d api collector vision maintenance notifications beat frontend
```

迁移 0004_usage_reports 新增汇总投递表及其索引；迁移 0005_cached_token_billing 增加缓存读取 token 与价格快照字段；迁移 0008_model_call_logs 新增模型调用审计记录，0010_connection_billing 补充调用归属。这些迁移均保留已有费率、SMTP 密码密文和历史调用费用。无需新增环境变量。运行定时汇总需要 maintenance、beat、notifications 三个服务在线。

### 模块及文件清单

新增目录与文件：

| 位置 | 文件和职责 |
| --- | --- |
| backend/app/billing/ | __init__.py；settings.py（费率、预算及校验）；catalog.py（模型目录编排）；pricing.py（价格适配和缓存）；statistics.py（只读聚合） |
| backend/app/notifications/ | __init__.py；smtp.py（共享配置、加密凭据和 SMTP 发送） |
| backend/app/usage_reports/ | __init__.py；settings.py（持久化配置与状态）；service.py（调度、快照与邮件内容）；delivery.py（租约、投递与重试） |
| backend/migrations/versions/ | 0004_usage_reports.py（汇总投递表与索引） |
| frontend/src/api/ | alerts.ts（计费和汇总接口的类型、请求方法） |
| frontend/src/components/alerts/ | BillingSettingsCard.vue、BillingModelPicker.vue、UsageReportSettings.vue |
| backend/tests/ | test_billing_catalog.py、test_usage_summary.py、test_usage_reports.py、test_usage_report_api.py |

修改的现有文件：

| 文件 | 改动 |
| --- | --- |
| frontend/src/views/SettingsView.vue | 移除计费卡片与状态逻辑 |
| frontend/src/views/AlertsView.vue | 组合计费、汇总和邮件组件，保存 SMTP 后刷新可用状态 |
| frontend/src/views/DashboardView.vue | 费率入口改为 /alerts |
| frontend/src/components/alerts/AlertEmailSettings.vue | 说明 SMTP 共用关系并发出保存事件 |
| backend/app/usage.py | 保留调用记账，兼容原有计费导出 |
| backend/app/llm/client.py | 提供保留元数据的模型目录，兼容原列表响应 |
| backend/app/api/alerts.py | 新增计费、模型目录与汇总接口 |
| backend/app/api/overview.py | 复用统一用量统计 |
| backend/app/alerts/email.py | 预警投递复用共享 SMTP |
| backend/app/db/models.py | 新增 UsageReportDelivery 模型 |
| backend/app/jobs/service.py | 维护任务生成到期汇总 |
| backend/app/jobs/celery_app.py | 注册独立汇总投递任务和周期扫描 |
| compose.yaml | 新增 notifications worker |
| backend/tests/test_alerts_api.py | 验证计费新旧接口兼容 |
| backend/tests/test_alert_email.py | 将 SMTP 测试替身指向共享模块 |
| README.md | 配置、统计、投递、部署与文件说明 |

依赖方向：调用记账依赖计费配置；汇总依赖只读统计与共享 SMTP；任务层只负责调用服务。原有 GET /api/v1/settings 的 billing 字段及 POST /api/v1/settings/billing 继续兼容。

新增接口（均带 /api/v1 前缀）：GET／PUT /alerts/billing-settings、POST /alerts/billing-models、GET／PUT /alerts/usage-reports/settings、POST /alerts/usage-reports/send（返回 202）。汇总配置字段为 enabled 和 interval_minutes；模型目录输入为 kind（agent、vision、audit）。
