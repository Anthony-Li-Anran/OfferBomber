# OfferBomber v1 产品需求与精简架构规范（PRD & Architecture）

> **文档状态**：需求对齐完成（待确认后启动 M1 重构）  
> **目标版本**：OfferBomber v1.0（开源重构版，基于 `0.5.0rc1` 瘦身演进）  
> **核心定位**：面向国内求职与实习场景的**轻量化、零门槛、All-in-One 批量筛选、投递与状态管理系统**

---

## 1. 项目定位与核心问题（Positioning & Problem）

### 1.1 要解决的痛点
当前学生和求职者在找国内全职或实习岗位时，普遍面临以下繁琐、割裂的流程：
1. **岗位分散**：校招官网、牛客/内推帖、小红书、公众号、汇总表格到处是信息，难以统一汇总与去重。
2. **逐个筛选与投递耗时**：需要重复对照不同岗位的 JD 挑简历、写不同的求职邮件、逐个复制个人基本资料填网申。
3. **投后状态失控**：投了多少家、哪些发过邮件、哪些还没填网申、哪个收到了笔试/面试邀请或拒信，全靠 Excel 或脑记，容易漏掉回复或重复投递。
4. **原有架构过重**：`0.5.0rc1` 积累了大量重型后端模块（Reactive Resume 外接、25+ 表经历事实版本库、反向模型适配器、36 个 MCP 工具、无人值守后台 worker 等），导致普通用户配置门槛高、维护成本大、与国内实际求职流程脱节。

### 1.2 OfferBomber v1 的核心定位
OfferBomber v1 是一款**开源、本地优先（Local-First）的一站式求职管理与批量投递系统**：
- **主流 AI 宿主即装即用**：用户无需单独学习复杂工具，直接通过 **WorkBuddy / DeepSeek Harness / Codex / Claude Code** 等宿主读取项目并拉取到本地，由宿主 AI 对话引导完成初始化、搜岗、筛选和邮件草稿撰写。
- **零额外大模型 API Key**：OfferBomber 本身不内置大模型调用链，所有理解、抽取、打分、写邮件正文等推理工作全部交给宿主 Agent 自身模型完成。
- **零 Node.js 前端构建依赖**：内置纯 Python 本地 Web 看板，一行命令启动并在浏览器打开，专门承接「批量勾选筛选、批量预览审批发信、网申快捷清单、投递状态看板与邮箱回信同步」等高信息密度交互。
- **安全与可控底线**：批量发信强制经过**人工批量确认**；同一岗位防重投；收件箱/发件授权码严禁明文写入配置文件或数据库。

---

## 2. 明确的非目标与 v1 边界（Non-Goals）

为了保证 v1 真正做到轻量化与高可用，以下能力**明确不纳入 v1 范围**：

| 维度 | v1 明确砍掉 / 不做 | 原因与替代方案 |
|---|---|---|
| **AI 改简历 / 生成简历** | 不做 Reactive Resume 集成，不做复杂经历事实拆解与版本控制 | v1 直接让用户上传 1～N 份自己的 PDF 简历，由宿主根据 JD 匹配最合适的一份投递 |
| **内置大模型适配层** | 不保留 `workbuddy` / `deepseek_harness` / `openai_compatible` / `mock` 反向模型调用代码 | 宿主 AI 本身就是模型执行者，通过 `SKILL.md` + 精简 CLI/MCP 驱动本地引擎，无需用户额外配 Key |
| **强反爬国内平台爬虫** | 不做 Boss 直聘、牛客、实习僧等需登录/滑块验证的强反爬专用爬虫 | 采用「宿主联网搜集解析 + 用户导入/粘贴 CSV、JSON、内推帖、官网链接」双通道，稳定可靠 |
| **海外 ATS 抓取优先** | Greenhouse / Lever / Ashby 不再作为核心重点模块保留 | 聚焦国内求职与实习（邮箱直投 + 国内校招/社招网申清单） |
| **无人值守全自动投递** | 砍掉后台常驻定时 `worker`、任务队列和 `AutomationGrant` 自动发信授权 | 采用「批量人工预览确认 → 一键安全限速发送」，兼顾省事与防止发错邮件翻车 |
| **浏览器自动填网申** | v1 不做 Playwright/浏览器自动填表与自动打招呼（留待 v2） | v1 通过「待网申半自动清单 + 快捷资料卡一键复制」解决高耗时痛点 |

---

## 3. 端到端核心用户旅程（All-in-One Workflow）

```
[1. 零门槛初始化]
   上传多份 PDF 简历 + 填写求职偏好与快捷资料卡 + 配置国内常用邮箱（授权码存 Keyring）
        │
        ▼
[2. 岗位汇总与去重]
   宿主联网搜集岗位 / 用户丢入校招表、内推帖、官网链接 → 结构化解析 + 中文安全去重入库
        │
        ▼
[3. 宿主初筛 + 批量勾选]
   宿主结合偏好与多份简历纯文本打分推荐 → 用户在本地 Web 看板批量勾选待投/淘汰
        │
        ├─────────────────────────────┐
        ▼                             ▼
[4A. 邮件直投全链路]            [4B. 网申半自动清单]
宿主批量写个性化邮件草稿         集中展示待网申链接 + 推荐简历
并绑定推荐的 PDF 简历            + 快捷资料卡字段一键复制
        │                             │
Web 看板统一预览收件人/附件      人工在浏览器快速完成填表
勾选后一键「确认批量发送」        点击「标记已投递」
        │                             │
        └──────────────┬──────────────┘
                       ▼
[5. 状态管理看板 + 一键同步回信]
   全流程看板追踪：待筛选 → 待投递 → 已投递 → 笔试/测评 → 面试 → Offer / 已结束
   支持按钮「一键同步邮箱回信」：IMAP 拉取新邮件 → 中英文分类 → 关联岗位 / 待人工确认区
```

### Step 1：初始化、多简历库与邮箱配置
- **一键初始化**：执行 `offerbomber init`（或由宿主引导），创建本地 SQLite 数据库并打开配置向导。
- **多份 PDF 简历管理**：用户上传自己的多份成品简历（例如 `后端实习_字节版.pdf`、`AI算法实习_通用版.pdf`），系统使用 PyMuPDF（`pdf.py`）自动提取纯文本并保存标签/备注，供宿主模型做岗-人匹配与简历推荐。
- **个人求职画像与网申快捷资料卡**：保存目标城市、岗位方向、期望薪资/到岗时间、个人基本资料（姓名、电话、邮箱、学校/专业/毕业时间、GitHub/作品集链接、常用自我介绍），供筛选打分和网申快速复制使用。
- **国内邮箱零门槛配置**：沿用现有 `email_presets.py` 预设（QQ/Foxmail、163、126、139、189、Outlook 及自定义 IMAP/SMTP），引导开启客户端授权码，连通性通过 `doctor` 真实探测；授权码仅存操作系统 Keyring 或受保护本地文件（`0600`），绝不写入 `config.yaml` 或 SQLite。

### Step 2：国内岗位获取与中文去重
- **通道 A（宿主搜集解析）**：用户在对话框提出找岗需求（如“帮我找北京 2026 暑期大模型/后端实习，整理能邮箱直投和官网网申的岗位”），宿主通过自带联网搜索整理结果并调用导入命令/MCP 批量写入本地库。
- **通道 B（用户导入/粘贴）**：用户直接把校招汇总表（CSV/JSON）、牛客/小红书内推帖全文、公众号招聘文或企业官网链接丢给宿主（或在 Web 看板直接导入），由宿主抽取标准化岗位字段，尤其是**区分投递渠道（`email` / `portal` / `both`）、提取招聘邮箱与投递格式要求（如邮件标题规范）或网申 URL**。
- **中文安全去重**：复用并精简 `dedup.py` 的规则（平台+外部 ID → 规范化 URL → 归一化公司+岗位+城市+JD 文本相似度），多来源同一岗位自动合并或标记，避免重复投递。

### Step 3：宿主初筛与本地 Web 看板批量筛选
- **宿主智能打分与匹配**：宿主读取 `NEW` 状态岗位与用户各份简历文本，批量写入：
  - `match_score`（0～100 匹配度）
  - `match_reason`（简明推荐/风险理由）
  - `recommended_resume_id`（最适合该岗位的 PDF 简历）
- **Web 看板批量筛选**：用户在本地网页按匹配分、城市、投递方式（有邮箱优先 / 网申）、关键词过滤，支持全选/多选批量标记为「加入待投递（`SHORTLISTED`）」或「淘汰归档（`ARCHIVED`）」。

### Step 4：双渠道批量投递
- **渠道 A：邮件直投（全链路闭环）**
  1. **批量生成草稿**：宿主针对所有 `SHORTLISTED` 且具备招聘邮箱的岗位，结合岗位命名规范、公司名和用户推荐简历，批量生成个性化邮件主题、正文草稿和附件绑定，存入 `applications`（状态 `DRAFT`）。
  2. **Web 看板批量预览与审批**：用户在 Web 看板「批量审批台」逐条或展开检查：发件邮箱、收件邮箱（展示来源证据）、邮件主题、正文（支持在线微调编辑）、附件 PDF 文件名。
  3. **确认并安全批量发送**：用户勾选要发的草稿，点击「确认批量发送」：
     - 同一 `(job_id, recipient_email)` 存在已发送记录时强制拦截，绝不重复发送。
     - 未通过收件人证据校验或超过每日发送上限时拒绝/截断提示。
     - 执行发送时带可控随机间隔（防邮箱风控封号），记录每次发送审计结果；发送成功自动将岗位和投递状态流转为 `APPLIED`。
- **渠道 B：网申 / 平台岗位（半自动清单）**
  - 无法邮件直投的官网、牛客、Boss、实习僧岗位统一进入 Web 看板「待网申清单」。
  - 每条卡片展示：公司、岗位、推荐携带的简历 PDF（可一键复制文件路径或预览）、网申链接（「一键打开」）、以及侧边「网申快捷资料卡」（姓名、手机、邮箱、学历、项目简介、自我介绍一键复制按钮）。
  - 用户在外部网页填完后，回到看板点击「标记已投递」即纳入后续统一状态追踪。

### Step 5：全流程状态管理看板 + 一键手动同步邮箱回信
- **统一状态流转**：
  - `NEW`（待筛选）→ `SHORTLISTED`（待投递）→ `APPLIED`（已投递）→ `ASSESSMENT`（笔试/测评）→ `INTERVIEW`（面试中）→ `OFFER`（已录用） / `REJECTED`（已淘汰） / `ARCHIVED`（已忽略或关闭）
  - 看板同时支持拖拽或下拉手动流转状态，并记录每一步时间戳与备注（`status_events`）。
- **一键手动同步邮箱回信**：
  - 在看板或 CLI 点击「同步邮箱回信」，调用保留的 `feedback/sync.py` 与 `feedback/classifier.py`：
    - 通过 IMAP 游标增量拉取新邮件，避免每次全量扫描。
    - 用中英文规则识别回信类型（收到确认、笔试/测评邀请、面试邀请、约时间、补充材料、拒信、Offer）。
    - **高置信度关联**：精确匹配到已投递公司/岗位/线程时，高亮提示并生成待确认或自动更新建议；**低置信度/无法明确归属/疑似非招聘邮件**：安全落入「待人工确认回信区」，由用户在看板点击关联到对应岗位或忽略，绝不胡乱改写状态。

---

## 4. 精简技术架构

### 4.1 架构分层图

```mermaid
flowchart TB
    subgraph Hosts["AI 宿主入口层（零额外模型 Key）"]
        H1["WorkBuddy / DeepSeek Harness / Codex / Claude Code"]
        S1["通用 SKILL.md（首选工作流规范）"]
        M1["精简 MCP Server（stdio，约 10 个核心工具）"]
    end

    subgraph Interface["本地交互与接口层"]
        CLI["精简 Typer CLI（支持 --json 输出）"]
        WebUI["内置零 Node.js 本地 Web 看板<br/>(offerbomber ui → 浏览器单页控制台)"]
    end

    subgraph Core["OfferBomber v1 确定性核心引擎"]
        ResumeMgr["多简历 PDF 库<br/>(PyMuPDF 文本提取)"]
        JobMgr["岗位库 & 中文去重<br/>(导入解析 / 筛选状态)"]
        ApplyMgr["批量投递与审批引擎<br/>(草稿 / 幂等防重 / 限速发信)"]
        MailSync["邮箱回信同步与分类<br/>(IMAP 增量 / 中英识别)"]
    end

    subgraph Infra["基础设施与安全层"]
        DB[("SQLite 本地库<br/>(8 张核心表 + Alembic)")]
        Keyring["OS Keyring / 0600 受保护凭据文件<br/>(授权码永不落明文)"]
        SMTP_IMAP["IMAP / SMTP 客户端<br/>(QQ/163/126/139/189/Outlook/自定义)"]
    end

    H1 --> S1
    S1 --> CLI
    H1 --> M1
    M1 --> Core
    CLI --> Core
    WebUI --> Core

    Core --> DB
    ApplyMgr --> Keyring
    ApplyMgr --> SMTP_IMAP
    MailSync --> Keyring
    MailSync --> SMTP_IMAP
```

### 4.2 本地 Web 看板设计原则（零前端构建）
- **技术选型**：纯 Python 轻量 ASGI Web 服务（如 `starlette` / `fastapi` + `uvicorn`，或 Python 标准库/超轻路由，最终由 `pyproject.toml` 打包），前端静态页面（HTML + 原生 ES Module JS + 轻量 CSS）直接作为 package data 内置在 `src/offerbomber/web/static/` 中。**用户安装 `pip install -e .` 或 `uvx/pipx` 即可运行，完全不需要 Node.js / npm / 前端编译步骤。**
- **启动方式**：运行 `offerbomber ui` 自动在本地回环地址（`127.0.0.1:<port>`，随机或固定可用端口）启动服务并自动打开默认浏览器，**默认不监听 `0.0.0.0` 公网端口**，保障本地数据安全。
- **核心 4 个视图**：
  1. **岗位筛选库**：批量导入弹窗（支持粘贴 CSV/JSON）、多维度过滤（状态/城市/投递方式/匹配分）、全选批量加入待投递或归档。
  2. **批量投递与审批台**：双 Tab 切换——
     - *Tab 1 邮件批量审批*：草稿列表、一键预览邮件正文与附件、就地修改收件人/主题/正文、勾选并「确认批量发送」（实时显示限速进度与发送结果）。
     - *Tab 2 网申半自动清单*：待网申岗位列表、一键打开链接、推荐简历提示、右侧常驻快捷资料卡（一键复制）、点击标记「已投递」。
  3. **投递进度看板**：按阶段看板视图（已投递 / 笔试测评 / 面试 / Offer / 已结束），顶部提供「一键同步邮箱回信」按钮；未自动归属的回信在顶部或侧栏「待确认回信区」集中处理。
  4. **个人中心（简历 / 资料 / 邮箱）**：上传与删除 PDF 简历并查看提取预览、编辑网申快捷资料卡与求职偏好、查看邮箱配置与一键连通性测试。

---

## 5. 精简数据模型（8 张核心表）

从现有 25+ 张复杂表精简重构为 **8 张职责清晰的核心表**（支持后续平滑迁移）：

| 表名 | 用途 | 核心字段与设计说明 |
|---|---|---|
| `user_profile` | 个人资料、求职偏好与快捷资料卡 | `id`, `name`, `phone`, `email`, `school`, `major`, `degree`, `graduation_year`, `target_roles`(JSON), `target_cities`(JSON), `self_intro`, `links`(JSON), `updated_at` |
| `resumes` | 用户上传的 PDF 简历库 | `id`, `label`(如“后端实习版”), `file_name`, `file_path`, `file_sha256`, `extracted_text`, `tags`(JSON), `is_default`, `created_at` |
| `jobs` | 标准化岗位主表（去重后） | `id`, `title`, `company`, `location`, `job_type`(全职/实习), `channel`(`email`/`portal`/`both`), `apply_email`, `apply_url`, `email_subject_rule`, `description`, `source_type`(宿主搜索/CSV/帖子等), `source_url`, `external_id`, `dedup_key`, `match_score`, `match_reason`, `recommended_resume_id`, `stage`(`NEW`/`SHORTLISTED`/`APPLIED`/`ASSESSMENT`/`INTERVIEW`/`OFFER`/`REJECTED`/`ARCHIVED`), `notes`, `created_at`, `updated_at` |
| `applications` | 投递草稿与发信/网申执行记录 | `id`, `job_id`, `channel`(`email`/`portal`), `resume_id`, `email_account_id`, `recipient_email`, `recipient_evidence`, `subject`, `body`, `status`(`DRAFT`/`APPROVED`/`SENDING`/`SENT`/`FAILED`/`APPLIED_MANUAL`), `idempotency_key`, `message_id`, `error_message`, `sent_at`, `created_at` |
| `email_accounts` | 邮箱账号元信息（**绝不存密码/授权码**） | `id`, `address`, `preset`(qq/163/126/139/189/outlook/custom), `imap_host`, `imap_port`, `imap_security`, `smtp_host`, `smtp_port`, `smtp_security`, `auth_method`, `credential_ref`, `last_uidvalidity`, `last_synced_uid`, `is_default`, `created_at` |
| `email_messages` | IMAP 拉取的招聘回信记录与分类结果 | `id`, `email_account_id`, `uid`, `message_id`, `in_reply_to`, `sender`, `subject`, `snippet`, `body_text`, `received_at`, `category`, `confidence`, `needs_human_review`, `matched_job_id`, `review_status`(`PENDING`/`CONFIRMED`/`IGNORED`), `created_at` |
| `status_events` | 岗位全流程状态流转时间线 | `id`, `job_id`, `from_stage`, `to_stage`, `trigger`(`user`/`email_sync`/`batch_send`), `note`, `created_at` |
| `app_settings` | 全局轻量运行配置键值表 | `key`, `value`（如每日最大发信数 `daily_send_limit=30`、发信最小间隔秒数 `send_interval_seconds=8` 等） |

---

## 6. 精简接口契约（Skill / CLI / MCP）

### 6.1 精简 CLI 命令树（7 组直观命令）
所有面向宿主调用的数据查询与写入命令统一支持 `--json`，便于 WorkBuddy / Codex / DeepSeek Harness 直接解析：

| 命令组 | 核心子命令 | 说明 |
|---|---|---|
| `offerbomber init` | — | 初始化本地工作区与 SQLite 数据库 |
| `offerbomber ui` | `[--port] [--no-browser]` | 启动本地零 Node.js Web 看板并打开浏览器 |
| `offerbomber resume` | `add` / `list` / `show` / `delete` | 上传多份 PDF 简历（自动提取纯文本）及管理标签 |
| `offerbomber jobs` | `import` / `list` / `show` / `score` / `stage` | 批量导入岗位（JSON/CSV）、去重、写入宿主匹配分与流转状态 |
| `offerbomber apply` | `draft` / `list` / `send` / `mark-portal` | 创建邮件草稿、按审批状态安全限速发信、标记网申完成 |
| `offerbomber email` | `setup` / `list` / `doctor` / `sync` / `disconnect` | 邮箱向导配置、连通性诊断、一键 IMAP 回信同步 |
| `offerbomber mcp` | `serve` | 启动精简版 stdio MCP Server（可选扩展方式） |

### 6.2 精简 MCP Server（约 10 个核心工具）
保留标准 `stdio` MCP Server 作为 CLI 之外的原生结构化接入补充，遵循**「宿主可写草稿与筛选数据，最终发信默认由本地 Web 看板或本地终端人工触发」**的安全原则：

1. `get_profile_and_resumes` — 读取用户求职偏好、快捷资料卡与多份 PDF 简历元数据及纯文本
2. `import_jobs` — 批量导入结构化岗位并执行中文去重，返回新增/合并统计
3. `list_jobs` — 按阶段、渠道、匹配分、关键词分页查询岗位
4. `update_job_matches` — 批量写入宿主评估的 `match_score`、`match_reason`、`recommended_resume_id`
5. `update_job_stage` — 批量更新岗位阶段（如加入 `SHORTLISTED` 或淘汰 `ARCHIVED`）
6. `create_application_drafts` — 批量创建或更新邮件投递草稿（绑定 `resume_id` 与收件人来源证据）
7. `list_applications` — 查询待审批草稿与已投递记录
8. `sync_inbox` — 触发一次 IMAP 增量回信拉取与分类，返回新邮件及待人工确认清单
9. `resolve_email_review` — 将人工确认后的回信关联到岗位或忽略
10. `get_dashboard_summary` — 获取各阶段岗位统计、今日已发信额度与待处理提醒

### 6.3 通用 `SKILL.md` 规范（多宿主一键使用）
在仓库根目录或标准技能路径提供开箱即用的 `SKILL.md`（兼容 Codex / WorkBuddy / DeepSeek Harness / Claude Code）：
- **角色分工明确**：
  - 宿主 AI 负责：引导环境初始化、帮用户联网搜索或解析粘贴的校招表/内推帖/网页文本为标准 JSON、结合用户简历文本为岗位打分、批量撰写有针对性的求职邮件草稿、引导用户打开 `offerbomber ui` 进行最终批量勾选和确认发信。
  - OfferBomber 引擎负责：数据落库、中文去重、防重发校验、安全限速 SMTP 发送、IMAP 回信同步与分类、可视化看板展示。
- **零幻觉与安全红线**：宿主严禁绕过 `DRAFT` 状态或编造未在岗位证据中出现的招聘邮箱；提示邮箱授权码只在用户本地终端或 Web 面板输入，不粘贴进 AI 对话上下文。

---

## 7. 现有仓库资产盘点（保留 / 重构 / 彻底清理清单）

为了将仓库彻底瘦身到可长期维护的开源项目形态，对当前 `src/offerbomber/` 及根目录文件盘点如下（**注：旧代码与历史文档全部保留在 Git 历史中，清理后主分支保持干净清晰**）：

### 7.1 保留并直接复用（高价值资产）
- `src/offerbomber/applications/email_presets.py` — 国内主流邮箱（QQ/163/126/139/189/Outlook）经过验证的 IMAP/SMTP 参数与引导说明。
- `src/offerbomber/applications/email_provider.py` — 稳健的 IMAP/SMTP 底层收发适配、Keyring 与 `0600` 受保护文件凭证读取、真实连接探测能力。
- `src/offerbomber/core/dedup.py` — Unicode / 中文安全的岗位去重器（适配简化字段后直接复用）。
- `src/offerbomber/feedback/classifier.py` — 中英文招聘回信分类规则。
- `src/offerbomber/feedback/sync.py` — 经过 loopback 大批量与断点测试的 IMAP UID 增量同步、UIDVALIDITY 变更恢复、岗位关联逻辑。
- `src/offerbomber/profile/pdf.py` — 基于 PyMuPDF 的 PDF 纯文本提取工具。
- `src/offerbomber/storage/base.py` — SQLite Session 管理基础。

### 7.2 大幅精简并重构
- `src/offerbomber/storage/models.py` & `migrations/` — 从 25+ 张表精简重构为 8 张核心表，清理历史冗余迁移链路（在 v1 重构时规划干净基线迁移）。
- `src/offerbomber/applications/pipeline.py` & `email_service.py` — 去掉无人值守 AUTO `AutomationGrant` 与后台调度依赖，强化「批量审批 + 限速安全发信 + 幂等防重」。
- `src/offerbomber/cli.py` & `src/offerbomber/config.py` — 从 1187 行 / 11 组命令压缩为 7 组直观命令与极简配置。
- `src/offerbomber/integrations/mcp/` — 从 36 个复杂工具与旧式审批账本精简重构为 ~10 个核心工具（`server.py`、`toolkit.py`）。
- `pyproject.toml` & `README.md` & `config.example.yaml` — 更新依赖（加入轻量 Web 服务依赖如 `fastapi`/`uvicorn` 或 `starlette`）、清理无效依赖与过时说明，重写开源项目主页文档。

### 7.3 彻底移除（Git 历史随时可查）
- **内置模型反向调用层**：`src/offerbomber/models/` 全目录（`base.py`、`workbuddy.py`、`deepseek_harness.py`、`openai_compatible.py`、`mock.py`、`factory.py`）。
- **Reactive Resume 与复杂简历规划/审计层**：
  - `src/offerbomber/integrations/reactive_resume.py`、`src/offerbomber/integrations/schema_mapper.py`
  - `src/offerbomber/core/` 下的 `smart_planning.py`、`resume_plan.py`、`reranking.py`、`job_analysis.py`、`company_discovery.py`、`retrieval.py`、`matching.py`、`discovery_service.py`、`policies.py`、`job_schema.py`
  - `src/offerbomber/profile/` 除 `pdf.py` 外的复杂解析与版本库模块（`importer.py`、`model_parser.py`、`parsing.py`、`schema.py`、`service.py`）
  - `src/offerbomber/storage/fts.py`（v1 阶段暂不需要经历库 FTS5 检索）
- **海外 ATS 与搜索抓取器**：`src/offerbomber/discovery/` 下的 `greenhouse.py`、`lever.py`、`ashby.py`、`official.py`、`search_source.py`、`custom_source.py`、`http.py`（仅保留或内联去重所需的轻量岗位结构与 normalize 工具）。
- **后台常驻调度、日报与通知模块**：`src/offerbomber/scheduling/`、`src/offerbomber/reporting/`、`src/offerbomber/notifications/`。
- **过时文档与历史残留文件**：
  - `docs/PHASE2_REPORT.md`、`docs/PHASE3_REPORT.md`、`docs/PHASE4_6_REPORT.md`、`docs/RELEASE_050RC1.md`、`docs/MCP_INTEGRATION.md`（重写为新版集成指南）
  - `CAPABILITY_STATUS`
  - 根目录及环境残留：`.ci-page.html`、`.rc1-ci-env/`、`.wbapp_g6i2xVD3Mx26RqIEibEFUB.genie`、`.workbuddy/`、`output/`（确保 `.gitignore` 覆盖临时环境与本地运行产物）
- **旧版冗余测试**：配合新模块清理并重构 `tests/`，保留并迁移高价值的邮箱预设、IMAP loopback 同步、中文去重、防重发信等核心测试。

---

## 8. 分阶段重构落地路线图（M1–M4 + v2 展望）

### M1：仓库大瘦身与核心底座重建
- 清理上述 7.3 清单中的冗余代码、历史文档和环境残留文件，打扫 `.gitignore`。
- 实现全新精简 8 表 SQLite 模型与干净的数据库初始化/迁移。
- 迁移并跑通基础单元测试（PDF 文本提取、中文岗位去重、邮箱预设与凭据存储）。

### M2：数据导入、多简历库与宿主接口（CLI / MCP / Skill）
- 完成多 PDF 简历管理（上传、文本提取、标签/默认设置）与个人快捷资料卡接口。
- 完成结构化岗位批量导入（JSON/CSV + 去重）与匹配分/状态流转接口。
- 落地精简版 7 组 CLI（全 `--json` 支持）、精简版 ~10 工具 MCP Server 与通用 `SKILL.md`。

### M3：内置零 Node 本地 Web 看板与投递/回信闭环
- 在 `src/offerbomber/web/` 中实现纯 Python Web API + 零构建单页前端，打通 `offerbomber ui` 一键启动。
- 实现 4 大视图（岗位筛选库、批量审批与网申清单、全流程状态看板、个人/简历/邮箱设置）。
- 串联批量限速发信（含幂等防重与每日上限）与一键手动 IMAP 同步回信（含人工待确认区），补齐 loopback 协议与端到端集成测试。

### M4：开源发布准备与多宿主实测验证
- 重写 `README.md` 与 `docs/HOST_SETUP.md`，提供清晰的 GIF/截图说明以及 **WorkBuddy / DeepSeek Harness / Codex / Claude Code** 一键安装与使用示例。
- 验证干净 Python 3.12+ 虚拟环境 `pip install -e .` 零额外报错启动、GitHub Actions CI 全绿通过。

### v2 演进方向（v1 稳定后再扩展）
- **浏览器半自动填网申**：集成轻量浏览器扩展或 Playwright 辅助填充国内主流校招/招聘系统网申表单（登录/验证码交由人工）。
- **本地无外置服务简历微调**：在不依赖外部服务的前提下，支持基于模板或本地渲染微调简历亮点顺序并导出 PDF。
- **社区可插拔公开数据源**：开放国内开源校招汇总仓库、RSS 或公开聚合站点的轻量导入插件规范。
