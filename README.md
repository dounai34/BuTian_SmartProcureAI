# 补天采购

基于 LangGraph 的供应商比选与合规审查平台。支持发布需求、处理报价附件、按准入规则和权重生成供应商排名，以及对照制度条文复核合同风险。

[技术设计说明书](docs/补天采购技术设计说明书.md)

## 本机运行

### 后端使用 PyCharm

需要 Python 3.11+ 和 uv。首次运行时，在项目根目录执行：

```powershell
cd backend
uv sync
uv run alembic upgrade head
```

用 PyCharm 打开 `SmartProcureAI` 根目录，将项目解释器设为 `backend/.venv/Scripts/python.exe`。在运行配置中选择 **SmartProcure API**，点击运行或调试。本机运行配置提供采购员 `local-buyer-demo`、需求人 `local-requester-demo`、审批员 `local-approver-demo`。

后端监听 `127.0.0.1:8000`。如端口已被此前的终端启动占用，先停止旧的后端进程。也可以从 `backend` 目录运行 `uv run python main.py`。直接运行 `main.py` 时，如果未设置采购员和需求人密钥，入口会启用本机演示密钥。自定义密钥时，可在 `backend/.env` 单独配置 `SMARTPROCURE_APPROVER_KEY`。容器入口仍使用环境变量提供的密钥。接口文档位于 [FastAPI Swagger](http://127.0.0.1:8000/docs)。默认使用本地 SQLite 文件。连接 PostgreSQL 时在运行配置及迁移终端中设置同一 `DATABASE_URL`。

### 前端使用 Nginx

首次构建或修改前端后，从项目根目录执行：

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

在资源管理器打开 `frontend/nginx`，双击 `nginx.exe`，再打开 [采购工作台](http://127.0.0.1)。项目内带有 Windows Nginx 1.24.0、配置和许可证。它读取 `frontend/dist`，并将 `/api/` 转发到 `127.0.0.1:8000`。前端重新构建后刷新页面即可。

需要停止或重载时，在 `frontend/nginx` 目录运行 `.\nginx.exe -s quit` 或 `.\nginx.exe -s reload`。双击后页面打不开时，可查看 `frontend/nginx/logs/error.log`。Docker Compose 与本机 Nginx 共用 80 端口，选择一种方式运行。

演示权限中，需求人可创建项目和需求草稿，采购员可发布需求并管理报价。需求人创建的项目自动分配给演示采购员，采购员创建的项目仅该采购员可见。演示密钥通过服务进程环境变量提供。每个供应商在单个项目内按名称登记，报价统一使用人民币，税口径单独记录。

### 采购项目回收站

采购人员可点击左侧采购项目旁的 **删除**，确认后将该项目移入回收站。从列表下方进入 **项目回收站**，在发起彻底删除前可点击 **恢复**。

回收站按北京时间显示预计彻底删除时间，为移入回收站后 15 天。采购员可点击 **彻底删除** 并确认提前清理。Document Worker 每 30 秒扫描到期项目，同时处理手动请求。已有审批历史的项目按归档保留，页面显示原因。已开始清理的项目无法恢复，遇到暂时性存储错误会重试。

清理覆盖项目业务数据、独占附件、项目需求书及补件原件、MinerU 解析产物和评估检查点。其他项目仍引用的原件会保留。OSS 需要对相关项目对象具备删除权限。启用 OSS 版本控制时，历史对象版本由 Bucket 生命周期规则管理。本地旧附件移入系统回收站。组织审计保留一次彻底删除操作记录。

采购人员可在项目标题下方点击 **编辑项目资料**。名称变更会保留已送审快照中的名称。修改品类后须按新类目重新评估及审查。待审批申请可由原送审人撤回或由审批员退回。采购审计保留变更前后的值。

### 流程总览

在采购项目的 **流程总览** 启动流程。Worker 检查已发布需求和报价材料，自动发起供应商评估，并接续人工核验产生的评估版本。选定合同后进入制度与合同审查。采购员仍需人工送审，审批人员完成决定后由 Worker 归档报告。补件后可从当前阶段继续，或重跑评估、合同审查。重跑创建新的业务快照，原评估和审批记录可继续查阅。

### 需求书导入、准入门槛和补件

在 **采购需求 → 需求版本**，需求人和采购员可通过 **编辑草稿** 修改未发布版本，或从已发布版本 **复制为草稿** 后修订。复制会带入需求项、门槛与原件引用，并记录来源版本。修改交付截止日期时，原日期引用会解除。发布仍由采购员确认。多人操作同一草稿时，系统会提示刷新后再编辑或发布。

在 **采购需求 → 需求书 PDF 导入** 上传 PDF。文档 Worker 通过 MinerU 提取摘录。选中需求项后编辑草稿，确认规格、数量、单位、截止日期和强制性，再由采购员发布。需求版本保留原件页码。OSS 凭据需要对 `smartprocure/requirements/` 下的对象具有读写权限。勾选最多 40 段后，可明确授权已配置的模型做语义提取。合并多段或多页时保留全部摘录引用。缺项留空并由采购人员校对。

在需求草稿填写预算上限、预算税口径和交期上限，发布后冻结到新评估。系统按报价登记值比较，等于上限可通过，超过则不合格，税口径不一致保持待核。准入未通过的供应商不参与评分。

采购员在 **补件清单** 查看最新报价的附件和解析状态、评估条件及待核项、合同审查和审批退回理由。通过 **前往处理** 打开对应模块。采购员可以将事项分派给已启用的项目采购员或需求人并设置截止日期。责任人补交说明及可选附件后，采购员复核关闭或退回。任务历史记录操作者、时间和说明，待核与准入规则继续独立执行。

### 上传与解析报价附件

在报价 V1 的附件对话框里打开 **查看回收站**，可选择 **永久删除**。文档 Worker 清理附件和独占的 OSS 原件，已生成的 PDF 解析归档也会清理。其他报价版本仍使用的对象会保留。评估、审查、审批或补件记录引用的附件在回收站显示保留原因，仍可恢复。清理过程中会显示状态，存储暂时不可用时由 Worker 重试。

更新依赖和数据库后，运行 **SmartProcure API**，再单独运行 **SmartProcure Document Worker**。也可以从 `backend` 目录启动 Worker：

```powershell
uv run python -m app.modules.documents.worker
```

以采购人员登录，进入 **采购项目 → 供应商报价 → 报价版本所在行 → 上传附件**。每个附件最大 10 MB。同一报价版本重复上传相同内容会复用已有附件。提取值与登记报价独立保存，便于复核时比对。 采购人员可以将附件移入该报价版本的回收站，并从回收站恢复。此操作保留原始对象与解析记录。如果原件已经在 OSS 控制台删除，恢复附件记录后仍需重新上传原件。

- XLSX 示例在可见工作表 A 列逐行填写「报价总额」「交期（天）」「税口径」，B 列分别填写人民币数字、天数整数和「含税」或「未税」。空值、同字段多处出现、公式或不符合口径时显示待核。可查看工作表名和单元格，或下载原件。
- PDF 由 MinerU 解析。使用托管 API 时在 **Worker** 的运行环境中设置 `MINERU_API_TOKEN`。设置后重启 Worker，已失败的 PDF 可以从页面重试。文件会提交给配置的 MinerU 云端服务。可打开证据所在原页，能明确识别的金额需带人民币或人民币符号，其他格式或证据不足时进入待核。 [MinerU API 文档](https://mineru.net/doc/docs/index_en/)
- 新上传的报价原件、MinerU 解析归档写入阿里云 OSS，路径前缀为 `smartprocure/quotations/`。在后端目录 `backend/.env` 填写 `OSS_REGION`、`OSS_BUCKET`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`。Bucket 需提前创建，凭证只需该前缀的对象读写权限。`OSS_ENDPOINT` 可留空，由 SDK 按地域选择公网入口。使用 STS 时另填 `OSS_SECURITY_TOKEN`。保存后重启 API 和 Worker。 [阿里云 OSS Python SDK 文档](https://www.alibabacloud.com/help/en/oss/developer-reference/2-0-manual-preview-version/)
- OSS 配置未补齐或写入失败时，页面提示原因，上传不落盘。之前上传的原件仍可从旧存储查看。配置 OSS 后重新上传同一版本、同一内容可将该附件切到 OSS 并保留解析记录，原先留下的本地文件不会自动删除。

### 供应商评估

在 PyCharm 运行 **SmartProcure Evaluation Worker**，或在 `backend` 目录运行：

```powershell
uv run python -m app.modules.evaluation.worker
```

采购人员从 **采购项目 → 供应商评估 → 发起评估** 启动。系统冻结最新已发布需求、每家供应商的最新报价、附件证据和评分参数。待核项可以打开「核验证据」，引用原文件页码或单元格，保存后会创建一条新的评估记录。采购人员可以在原有记录中回看当时的报价、材料和结论。

- 强制需求存在不通过项时判定不合格。缺少人工核验的强制需求时保留待核。这两类供应商均不参与计分和基准计算。
- 默认演示权重为价格 50%、交期 30%、需求匹配 20%，发起时可调整。价格和交期按同组可比较候选的最低报价或最短交期除以自身值。需求匹配按已通过条目占全部条目的比例计算。最低值为零时，同为零得满分，非零得零分。总分按两位小数四舍五入，并列共享名次。
- 价格权重大于零时，报价税口径必须与本次评估口径一致。需求匹配权重大于零时，可选项仍未核验的候选暂缓排名。模型建议仅提供证据引用。采购人员需依据原件填写核验说明，由规则计算结论和分数。
- 可在 `backend/.env` 设置 `SMARTPROCURE_MATCH_MODEL`、`SMARTPROCURE_MATCH_BASE_URL`、`SMARTPROCURE_MATCH_API_KEY` 以接入支持 JSON 模式的 OpenAI 兼容模型服务。重启 API 和评估 Worker 后，在发起评估时勾选发送证据摘录。配置缺失时可直接开展人工核验。一次最多 20 家供应商，单家冻结最新 120 条证据，模型建议覆盖其中前 30 条证据和前 40 条需求。 [LangGraph 并行编排](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LangChain 模型接口](https://docs.langchain.com/oss/python/integrations/chat/openai)

### 制度与合同风险审查

更新后，在 `backend` 目录运行 `uv run alembic upgrade head`，随后启动 API 和 **SmartProcure Evaluation Worker**。该 Worker 同时处理供应商评估和合同风险审查。

1. 在 **采购项目 → 风险审查 → 项目制度** 录入原条文编号、内容、来源和生效日期。保存草稿后发布。同一项目内，相同编号的制度按版本编号递增。按基准日选取已发布且已开始生效的最新版本，失效日当日仍适用。新版失效后旧版不会自动恢复。
2. 先生成供应商评估，然后在 **发起审查** 里选择已完成的评估及对应报价下的合同附件。合同可以在评估完成后补传，选中的附件需先解析完成。审查保存适用制度、报价版本和合同摘录的快照。每次最多选择 40 份合同，每家供应商保留最多 100 条摘录。
3. 打开审查结果，展开条文以对照制度出处及合同页码或工作表单元格。采购人员可人工确认风险、记录未见风险或保留待核。确认风险和未见风险须引用该供应商的证据，所有提交记录说明、操作者和时间。

默认使用本地条文检索。在 PostgreSQL 环境配置 `SMARTPROCURE_RAG_EMBED_MODEL`、`SMARTPROCURE_RAG_EMBED_BASE_URL` 和 `SMARTPROCURE_RAG_EMBED_API_KEY` 可启用 1024 维向量。迁移会创建 `vector` 扩展，数据库需安装 pgvector 且迁移账号拥有创建扩展的权限，或由管理员预先安装扩展。模型风险提示复用 `SMARTPROCURE_MATCH_*` 配置。发起时勾选授权后，才会发送条文和合同摘录给配置的嵌入或生成服务。检索候选和模型提示均需人工复核。

### RAG 离线评测

在 `backend` 执行 `uv run --locked python -m evaluation.rag_eval`。合成标注集包含 15 对制度与候选合同，覆盖直述、同义改写、条款冲突、无合同和无相关证据。输出 Recall@3、MRR@3、候选证据精确率、无答案误召回数和自动定案数。合成集的词法基线为 Recall@3 57.14%、MRR@3 0.5714、候选证据精确率 100%，8 对无答案样本均未召回证据。词法基线对同义改写有漏召回。

如需对同一标注集比较向量和混合检索，指定独立 PostgreSQL/pgvector 测试库 `SMARTPROCURE_RAG_EVAL_DATABASE_URL`，配置 `SMARTPROCURE_RAG_EMBED_*` 并添加 `--embedding`。评测只向嵌入服务发送内置合成片段，运行期间在测试库建独立 schema，结束后移除该 schema。测试库需预先安装 `vector` 扩展。输出的耗时是单次本机运行结果，变更模型或标注集后应重新运行。

版本 `0021` 用实际配置的嵌入服务和 pgvector 0.8.7 重跑同一合成集。词法、向量和混合模式分别召回 4/7、7/7 和 7/7 个有答案用例。三种模式均未给 8 个无答案用例返回证据。结果适用于该合成集。

### 采购审批、正式报告与审计

运行 `uv run alembic upgrade head` 后重启 API 和 **SmartProcure Evaluation Worker**。送审后 Worker 写入 LangGraph 检查点，随后审批员可以处理。决定入库后 Worker 恢复原线程，批准时自动生成报告。

1. 以采购员登录，在 **审批与报告 → 提交采购建议** 选择已完成的供应商评估、基于同一评估的合同审查和已有排名的推荐供应商，填写理由。同一项目同一时间只允许一条待审批任务。演示规则要求推荐供应商的适用条文均已人工复核为「未见风险」，并引用合同证据。
2. 退出后以审批员登录，打开送审项目。核对冻结的报价、排名、需求核验和合同证据，填写说明后批准、驳回或退回。材料在待审批期间发生变化时，原送审人可在审批记录点击 **撤回送审**，填写原因后按最新材料重新提交。撤回后的申请保留已签意见和审计记录。
3. 批准后等待 Worker 归档，然后点击 **下载正式报告（HTML）**。升级前已批准的记录仍可按原入口生成。报告包含评分规则、排名、审批结论和证据定位。系统保存固定的报告内容与 SHA-256。重复生成返回同一份报告。默认将报告归档在业务数据库。启用 OSS 归档后，新报告正文写入 OSS，数据库保存对象键和 SHA-256。
4. 打开历史审批的需求核验或合同风险复核，可预览或下载快照引用的原件。移入附件回收站的原件也能通过此入口回查，项目权限继续生效。打开 **采购审计** 可查看送审、撤回、审批决定和报告归档。每条记录都可关联审批任务和冻结快照，报告事件还记录内容哈希。

用于作品集演示时，可用预算不超过 1,200 元的一条强制需求和一份 1,000 元报价。XLSX 第一列依次填写「报价总额」「交期（天）」「税口径」，第二列填写 `1000`、`10`、「含税」。使用合成报价和制度做证据核验，可演示从待核、确认依据到两种身份协作和导出报告。

审批检查点在 PostgreSQL 使用 LangGraph 的持久表，由 Worker 启动时初始化。在本地开发模式使用 SQLite 数据库旁的 `.langgraph` 文件。图状态保存任务 ID、快照哈希和结果，审批事实以业务数据库为准。归档出错会重试，已完成的图可直接重试归档。备份本地演示时，应停止 API 和 Worker，并一起保存业务库和检查点文件。 [LangGraph 审批中断](https://docs.langchain.com/oss/python/langgraph/interrupts)

### 任务运行监控

有 Redis 时，在 `backend/.env` 设置 `SMARTPROCURE_REDIS_URL` 后重启 API 和两个 Worker。Compose 为 Worker 提供独立 Redis。上传、重试、评估、合同审查和审批会在同一业务事务内记录出站事件。投递线程把事件送入 Redis，任务执行仍以数据库状态及租约为准。Redis 不可用时继续轮询，连接恢复后补发未确认的事件。

使用管理员登录查看 **运行监控**，每 5 秒刷新 Worker 心跳、投递积压、任务状态及审批重试数。API 日志提供请求 ID 和耗时，Worker 日志提供任务 ID、结果与耗时。 [redis-py 错误处理](https://redis.io/docs/latest/develop/clients/redis-py/error-handling/)

### 企业账号与项目权限

- 本机 PyCharm 演示管理员密钥为 `local-admin-demo`。自定义环境使用 `SMARTPROCURE_ADMIN_KEY`。在 **账号管理** 创建采购员、需求人、审批员或审计员，复制一次性展示的访问密钥，账号使用人用该密钥登录。停用和轮换会使旧密钥失效。
- 采购员在 **项目权限** 添加账号，可指定单人或配置最多五级审批。每一级可配置最多五名审批员，全部批准后进入下一级，任一退回或驳回均结束该次审批。送审时冻结人员及顺序，每位审批员手工提交决定，签署记录写入审计和报告。演示采购员可沿用演示审批员。审计员可以查看获授权项目的审计事件和已归档报告。
- 采购员可从顶部 **供应商档案** 查看跨项目报价历史。按登记名称汇总，只覆盖有权访问且未进入回收站的项目。名称用于浏览，供应商主数据按组织和统一社会信用代码去重。

### 组织、供应商主数据和报告归档

管理员在 **账号管理** 创建组织，再为新账号选择组织。旧账号与项目自动归入默认组织。采购员从项目的 **项目权限** 调整成员在当前项目的角色。账号可以在同组织的不同项目承担不同角色。历史记录继续显示原操作者。

采购员从顶部 **供应商档案** 登记企业及统一社会信用代码、资质来源与有效期。新报价可选择主数据，历史报价可手工关联。在 **查看档案 → 历史履约** 可登记交付、验收或违约事实及其来源。评估会冻结已关联供应商截至基准日的最近 20 条记录，供人工复核和报告追溯。支持上传单份 PDF 履约原件，OSS 需对 `smartprocure/fulfillment/` 授权。迟交率以有交付结果的记录为分母，验收通过率以有验收结果的记录为分母，零样本保持待核。延期、验收不通过及违约提示可回查对应记录。资质参与评估时按已发布规则集和评估基准日判定。可上传 PDF 原件、续期、作废和查看变更历史。续期后须补交更新后的原件，补齐前匹配到该资质的评估项保持待核。历史原件与变更原因可回查。

在后端 `.env` 设置 `SMARTPROCURE_REPORT_STORAGE=oss`，将 OSS 凭据权限扩展到 `smartprocure/reports/` 的读取和写入，重启 API 和评估 Worker。报告按任务和内容哈希保存，下载前做权限和完整性校验，旧数据库报告仍可下载。外部写入失败时审批决定保留，Worker 重试归档。

### 比价、补件和正式报告

- **供应商报价 → 作废报价** 需要记录原因。作废报价退出新评估和默认比价，历史版本、附件和审批快照仍可查阅。供应商重新报价时可点 **登记新版报价**。作废和重新登记均写入采购审计。

- **供应商报价 → 对比报价明细** 支持按最新已发布需求比较 2 至 8 个报价版本，展示缺项、匹配歧义、数量不足及单价差。规格、单位或税口径不适合直接比较时，单价差保持待核。也可切换到原表明细视图。XLSX 在可见工作表的 A–E 列填写「品名」「规格型号」「数量」「单位」「单价（人民币）」表头，从证据可跳到高亮单元格。价格或数量为公式时保留待核。
- 报价附件的总额、交期和税口径均有可定位的提取证据时，采购员可在最新版本点击 **确认生成新版报价**。新版保留对原文件的引用和独立的证据编号，上一版及其核验记录可回查。
- **采购需求 → 新增需求草稿** 支持精确规格、下限、上限和区间。采购人员在评估中引用报价证据并填写原文中的值和单位。缺值、无证据及单位不一致均待核，强制项数值不达标直接阻止计分。同分规则可选择保留并列、低价优先或短交期优先。设置随评估快照冻结。
- **补件清单** 的责任人可直接补交 PDF 或引用同一报价版本已有附件。采购员复核时指定是报价还是合同材料。已采纳的原件纳入相应报价版本并进入解析。已启动的流程会对变更的报价材料重评，或保留原评估并对变更的合同材料重审。材料待复核、相关解析未完成或仍引用旧快照时，系统阻止送审或批准。现有待审批任务可由原送审人撤回或由审批人退回，随后续跑。直接补交需 OSS 凭据对 `smartprocure/gaps/` 具有读写权限。**采购流程 → 流程历史** 可查看此前的评估、审查和审批记录。
- **供应商档案 → 历史履约** 支持 UTF-8 CSV 批量导入、按日期筛选的分月统计及临时阈值核验。CSV 表头为 `kind,occurred_on,reference,source,notes`。同一供应商中重复导入的相同记录会跳过。
- **审批与报告** 支持 HTML、PDF、Word、Excel 和批量 ZIP 下载。正式归档仍保存带哈希的 HTML，其他格式从审批快照和签署记录生成。PDF 嵌入中文字体。Docker 镜像包含文泉驿正黑，本机 Windows 优先使用微软雅黑。自定义环境可设置 `SMARTPROCURE_PDF_FONT_PATH` 指向可嵌入的中文 TrueType 字体。 [ReportLab 字体说明](https://docs.reportlab.com/reportlab/userguide/ch3_fonts/)

### 历史指标与告警

管理员可在 **运行监控** 查看最近 24 小时的 P95、失败或重试次数和服务返回的模型 Token 用量。窗口最多取最近 5,000 条记录。按请求 ID 或任务 ID 可查询 API、Worker 和已埋点的 LangGraph 节点。历史采样保留七天。

如需接收告警，在 `backend/.env` 配置 `SMARTPROCURE_ALERT_WEBHOOK` 为支持 `{"text":"..."}` 的 HTTPS 地址。运行 `uv run --locked python -m app.modules.operations.alerts`，或使用 `docker compose --profile alerts up -d`。同一故障至少间隔 15 分钟再提醒。当前告警覆盖 Worker 心跳、投递积压及长时间审批归档重试。

### 采购规则、组织制度与审计

- 采购人员从 **采购配置 → 评估规则集** 创建并发布版本。规则集包含品类、权重、税口径和必备资质。发起评估时可选用该版本。既有的手动权重模式仍可使用。
- 资质按评估基准日校验，生效日和到期日均包含在有效期内。存在有效证书时通过。只有已确认过期的证书时不合格。未关联供应商、缺证、到期日缺失或尚未生效时待核。只有通过准入的候选进入评分和基准计算。送审与批准时会检查推荐供应商的资质是否变化。
- **采购配置 → 组织制度库** 支持发布组织内通用或特定品类的制度，风险审查会与项目制度一起取生效版本。必审条款须有人工确认及合同证据，选审条款可保留待核，已确认的风险均会阻止提交。可通过 **制度 PDF 导入** 上传原件，由 MinerU 异步提取摘录。选取摘录并校对后保存草稿，人工确认才能发布。制度库、风险审查和审批报告保留原件页码。
- **采购审计** 可检索项目操作。**采购配置 → 组织审计** 可查看规则集、组织制度及供应商资质登记。新事件随业务事务写入，既有审批审计记录继续可查。

资质原件和制度解析材料使用项目中已配置的私有 OSS Bucket。凭据需要对 `smartprocure/qualifications/` 和 `smartprocure/policies/` 的对象具有读写权限。制度 PDF 由文档 Worker 使用 `MINERU_API_TOKEN` 异步解析。

### 评估恢复与接口重试

评估 Worker 使用 `evaluation:<运行 ID>` 保存 LangGraph 检查点。已完成的并行分支可复用，暂时失败的节点由 Worker 在预算内重试。SQLite 部署应备份数据库及同名 `.langgraph` 检查点文件。PostgreSQL 部署应将 LangGraph 检查点表与业务表一起备份。

关键 JSON 写接口支持 `Idempotency-Key`。同组织、账号和接口使用相同键与相同请求体时复用成功结果。相同键用于不同内容时返回 HTTP 409。成功记录保留七天。前端在网络失败时沿用该键重试一次。

### 合成演示与验收

从 `backend` 在独立数据库中初始化，不要指向日常数据库。

```powershell
uv run --locked python -m delivery.demo demo.sqlite3
$env:DATABASE_URL = 'sqlite:///./demo.sqlite3'
$env:SMARTPROCURE_OBJECT_DIR = (Resolve-Path .\demo.sqlite3.objects).Path
uv run --locked python main.py
```

演示库包含三个供应商、准入三态、两份可回看 XLSX 证据、人工复核及一份正式报告。使用本机演示角色密钥登录。只查看现有演示结果时可以只启动 API 和 Nginx。演示原件是合成数据，保存在独立的 `.objects` 目录。

版本 `0021` 在独立 PostgreSQL 库中完成真实服务验收。两份合成 PDF 上传到 OSS，由 MinerU 返回第 1 页证据。合同审查使用混合检索和模型建议，条款在人工复核前保持待核。使用独立审批角色批准后，归档报告可从 OSS 下载，其 SHA-256 与数据库记录一致。

```powershell
uv run --locked python -m delivery.verify load http://127.0.0.1 --requests 100 --concurrency 8
uv run --locked python -m delivery.verify restore-test demo.sqlite3 backup.sqlite3 restored.sqlite3
```

备份恢复演练前暂停演示 API 和 Worker。脚本校验数据库完整性，并复制 SQLite 检查点及合成附件目录。以上压测仅测本机健康接口。PostgreSQL 可用 `pg_dump --format=custom` 备份并用 `pg_restore --exit-on-error` 恢复到空库。验证业务表、迁移版本和 LangGraph 检查点。OSS 原件与解析产物使用 Bucket 版本管理或独立备份，恢复后按数据库记录比对对象键和 SHA-256。Compose 启动后可运行 `docker compose exec api python -m delivery.compose_acceptance http://127.0.0.1:8000`，复核迁移、pgvector、API 与 Redis Worker 心跳。前端从本机 80 端口访问。

## Docker Compose

设置数据库密码和采购员密钥。数据库密码使用 URL 安全字符，以便能直接写入数据库连接地址。

```powershell
$env:SMARTPROCURE_DB_PASSWORD = 'replace-with-url-safe-password'
$env:SMARTPROCURE_ADMIN_KEY = 'replace-with-admin-key'
$env:SMARTPROCURE_BUYER_KEY = 'replace-with-buyer-key'
$env:SMARTPROCURE_REQUESTER_KEY = 'replace-with-requester-key'
$env:SMARTPROCURE_APPROVER_KEY = 'replace-with-approver-key'
docker compose up --build
```

打开 [采购工作台](http://127.0.0.1)。Compose 启动 PostgreSQL（pgvector 镜像）、Redis、数据库迁移、文档 Worker、评估 Worker、API 和 Web。API 和 Worker 从 `backend/.env` 接收 OSS 配置。如果需要解析 PDF，在 `backend/.env` 中添加 `MINERU_API_TOKEN`，由 Worker 使用。

## 后端目录

- `backend/app/core` 保存配置和演示访问控制。
- `backend/app/infra` 管理数据库连接和会话。
- `backend/app/common` 提供共享模型和契约。
- `backend/app/modules/procurement` 按路由、服务、仓储、模型和契约组织采购模块。
- `backend/migrations` 管理 Alembic 迁移。

## 验证

从 `backend` 运行 `uv run python -m pytest`，验证空库迁移、权限、发布、报价修订及重启后的数据持久性。从 `frontend` 运行 `npm.cmd run build`，验证前端生产构建。附件集成测试覆盖上传去重、权限、公式待核、原件读取，并使用模拟 OSS 和 MinerU 响应验证远程归档、PDF 解析和重试。供应商评估测试覆盖快照、证据权限、准入三态和确定性评分。合同审查测试覆盖制度基准日、跨项目隔离、冻结证据、缺少材料时的待核结论及人工复核历史。审批集成测试从 XLSX 上传开始，覆盖待核阻断、分权、重启后审批、并发决定、退回重提、报告幂等、内容哈希和审计查询。
