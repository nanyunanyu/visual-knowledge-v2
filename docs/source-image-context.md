# 网站图片说明辅助知识点生成

## 行为与范围

新盘点、编写采集脚本时，Agent 检查逐图图注、关联说明、详情页和 API 描述，输出提取与对应规则。普通采集继续使用已激活脚本。旧脚本仍通过站点详情中的“AI 盘点 / 编脚本”手动更新。

采集条目继续使用可选 description，新增可选 description_meta：

~~~json
{
  "description": "当前图片对应的图注或说明",
  "description_meta": {
    "source_kind": "figcaption",
    "source_url": "https://example.org/item/1",
    "match_method": "same_figure",
    "confidence": "high"
  }
}
~~~

没有这些字段的旧脚本仍可采集。缺少明确对应元数据时，置信度按低处理。HTTP / 浏览器探测优先读取单图 figure 的 figcaption、aria-describedby，其次读取只含一张图片的条目文字，最后降级为 alt。多图容器的公共介绍不自动分配给各图；专门的采集脚本可按图片 ID、详情页或 API 记录建立对应关系。

原始说明保留在 Asset.raw_description，新表 asset_source_contexts 保存说明快照、出处、对应规则、置信度、模型判断和提示词使用记录。说明与最终知识点分开保存。

## 评估与提示词

| 状态 | 含义 | 后续识别 / 生成提供原文 |
| --- | --- | --- |
| missing | 没有说明 | 否 |
| unassessed | 待判断 | 是，用于评估 |
| helpful | 对应可靠且可辅助生成 | 是 |
| limited | 仅有有限背景帮助 | 是，要求谨慎使用 |
| rejected | 矛盾、公共介绍或对应不明 | 否，保留拒绝原因 |

说明始终标记为外部参考数据，可以辅助定位主题和解释术语，不能替代可见图像证据，不能让模糊、损坏或缺少专业细节的图片通过。自定义提示词即便没有 context_label 占位符，系统也会附加说明参考块和使用约束。

初筛、生成、扩写和审核修正会保存说明判断。说明被拒绝后，后续请求不再发送原文。prompt_injected 表示最近一次完成评估的识别或生成请求是否实际包含说明，与模型是否采用分别记录；last_prompt_injected_at 保留最后实际注入时间。审核读取上下文，不覆盖这一记录。

历史图片已有 raw_description、尚无新表记录时，以后正常生成按 unassessed 使用并保存评估结果。不补抓缺失说明，不批量重生成历史知识点。单图上传保持原流程，七列 CSV / ZIP 导出保持不变。

## 文件与模块边界

新增文件：

| 文件 | 职责 |
| --- | --- |
| backend/app/source_context/__init__.py | 对外暴露说明处理接口 |
| backend/app/source_context/service.py | 标准化、统计、上下文构建、判断解析和持久化 |
| backend/sandbox_runner/image_context.py | 独立 HTML 逐图说明抽取器，不依赖应用数据库 |
| backend/migrations/versions/0006_asset_source_context.py | 新表、索引及回滚 |
| frontend/src/components/assets/SourceContextPanel.vue | 说明面板、中文状态及来源链接 |
| backend/tests/test_source_context.py | 抽取、兼容、判断规则和严格 Schema 测试 |
| backend/tests/test_source_context_pipeline.py | 入库、历史兼容、生成、拒绝、修正及迁移回滚测试 |
| docs/source-image-context.md | 本说明 |

修改文件：

| 文件 | 改动 |
| --- | --- |
| backend/app/db/models.py | 增加 AssetSourceContext 模型 |
| backend/app/collection/ingest.py | 同事务保存说明和出处 |
| backend/app/collection/script_author.py | 可选采集契约和逐图对应要求 |
| backend/app/collection/verifier.py | 复用说明模块生成试采统计 |
| backend/app/llm/agent.py | SiteManifest 增加可为 null 的说明提取策略 |
| backend/app/prompts.py | 盘点、编脚本和视觉提示词说明规范 |
| backend/app/vision/service.py | 上下文接入、评估保存及拒绝后原文排除 |
| backend/app/assets/service.py | 说明接口和历史图片兼容视图 |
| backend/sandbox_runner/probes.py | 调用 HTML 抽取器，补充浏览器 DOM 说明 |
| backend/pyproject.toml | 声明本地探测的 Beautiful Soup 依赖 |
| frontend/src/views/AssetDetailView.vue | 挂载说明组件 |
| frontend/src/views/SiteDetailView.vue | 覆盖率、置信度、样本及重复说明提示 |
| README.md | 文档入口 |

采集层获取和保存来源；说明模块集中处理字段与使用规则；视觉服务负责模型调用和流程编排；独立前端组件只展示数据。沙箱抽取器与应用解耦，试采验证器复用统计函数。

## 部署与验证

重建后端、沙箱和前端，先迁移再启动服务：

~~~bash
docker compose build api script-sandbox frontend
docker compose run --rm migrations
docker compose up -d api collector vision maintenance notifications beat script-sandbox frontend
~~~

迁移只新增表，不回填历史资产。部署后，需要新抽取逻辑的旧站点，通过现有入口手动重新编写并验证脚本。具体站点的可靠说明覆盖率，以探测和试采样本为准。

~~~bash
cd backend
pytest -q
cd ../frontend
npm run build
~~~

后端测试在独立 PostgreSQL schema 中执行迁移，并以模拟模型响应验证生成、拒绝、扩写、修正和质量门槛。没有调用线上模型，真实站点覆盖率与模型判断质量仍需通过试采检查。
