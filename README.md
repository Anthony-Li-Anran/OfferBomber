# OfferBomber v1.0

**零门槛、本地优先、一站式的国内求职与实习批量筛选、投递和进度管理系统。**  
*Local-First, All-in-One Domestic Job & Internship Screening, Batch Application, and Status Management System.*

找工作和实习时，不用再一个一个复制粘贴、记 Excel、翻邮箱漏看面试通知。把你平时就在用的 AI 助手（**WorkBuddy / DeepSeek Harness / Codex / Claude Code**）和 OfferBomber 的本地网页看板连在一起：**脏活累活在聊天框里交给 AI，批量勾选、审批发邮件、看进度看板在浏览器里一键完成。**

---

## 10 秒零门槛开用（完全不懂技术也能用）

不需要懂 Python，不需要装 Node.js，也不需要自己敲任何命令行。  
打开你正在用的 **WorkBuddy / DeepSeek Harness / Codex / Claude Code**，直接复制发送下面这一句话：

> **请帮我把 https://github.com/Anthony-Li-Anran/OfferBomber 下载到本地，先阅读项目里的 `SKILL.md`，按里面的全自动配置流程帮我装好并启动 OfferBomber 本地网页看板，然后一步步带我开始找工作/实习。**

AI 助手会读取项目内置的 [`SKILL.md`](SKILL.md)、[`AGENTS.md`](AGENTS.md) 与 [`CLAUDE.md`](CLAUDE.md)，自动完成：
- 检查并准备 Python 3.12+ 环境（缺失时自动通过 `uv` 补齐，国内网络自动切换清华源）
- 初始化本地数据库并**脱离终端独立后台启动**网页看板（`http://127.0.0.1:8765`）
- 聊天收集你的 PDF 简历与求职意向并自动入库、填好资料卡

### 完整求职只要 4 步

1. **把简历发给 AI，邮箱授权码只在本地网页填**  
   直接把你的 1～N 份 PDF 简历发进聊天框（不同方向各一份也没问题），AI 自动提取内容、填好资料卡；如需批量发邮件或自动同步回信，只需在打开的网页「个人中心」里填一次邮箱客户端授权码（**绝不发进聊天框**）。
2. **搜岗 / 丢内推帖，自动中文去重 + 对照简历打分**  
   对 AI 说“帮我找上海后端/私募/产品实习”，或者直接把牛客、小红书、公众号内推帖和校招表丢给它，AI 会自动去重入库、区分邮箱直投/官网网申，并按你的简历打出 0～100 匹配分与推荐理由。
3. **双渠道批量投递（不经你点头绝不偷发）**  
   - **邮箱直投**：AI 严格按各家规定的邮件标题格式和你的真实经历批量写好邮件草稿；你在网页「批量投递与审批台」预览/微调后，勾选点 **「确认批量发送」**，自动限速、防风控、拦截重复投递。
   - **网申半自动清单**：官网/牛客/Boss/实习僧等网申岗集中展示，旁边自带「网申快捷资料卡」一键复制姓名/学校/电话/链接/自我介绍，投完一键标记已投递。
4. **全流程状态看板 + 一键同步邮箱回信**  
   从「待筛选 → 待投递 → 已投递 → 笔试/测评 → 面试 → Offer / 已结束」一目了然；点一下「一键同步邮箱回信」，自动拉取新邮件并识别笔面试/拒信/Offer，高置信度自动关联，拿不准的放进「待人工确认回信区」。

---

## 核心亮点与安全底线

- **零额外大模型 API Key**：仓库内置 **0** 个大模型调用适配层，所有理解、打分和写邮件草稿全部复用你自己的 AI 宿主能力。
- **零 Node.js 前端构建**：纯 Python 单包分发，内置原生 HTML/CSS/JS 单页看板，默认只绑定本机 `127.0.0.1`。
- **绝不偷发邮件**：MCP 接口**不暴露任何发信工具**；AI 只能生成 `DRAFT` 草稿（且必须附带来自 JD/官网的收件邮箱证据），必须由用户在网页或本地终端明确确认后才发送，并通过 `uq_app_active_job_recipient` 唯一索引防止重复投递。
- **隐私与凭据安全**：简历、岗位、投递记录全部保存在你自己的 `.offerbomber/offerbomber.db`；邮箱授权码只保存在系统 Keyring 或 `0600` 权限受保护的本地文件中，**绝不写入 `config.yaml`、SQLite、日志或聊天记录**。
- **国内常用邮箱开箱即用**：内置 `QQ/Foxmail`、`163`、`126`、`139`、`189`、`Outlook` 预设参数及自定义 IMAP/SMTP 支持。

---

## 系统架构

```mermaid
flowchart TB
    subgraph Host["AI 宿主层（零额外 API Key）"]
        H["WorkBuddy / DeepSeek Harness / Codex / Claude Code"]
        S["SKILL.md / AGENTS.md / CLAUDE.md"]
        M["Stdio MCP Server（14 个工具，无发信工具）"]
    end

    subgraph Interface["本地交互层"]
        CLI["Typer CLI（7 组命令，全 --json，支持后台守护启停）"]
        UI["内置零 Node.js Web 看板（offerbomber ui --background）"]
    end

    subgraph Engine["确定性 Python 引擎"]
        Resumes["多份 PDF 简历库（PyMuPDF 提取）"]
        Jobs["岗位库与中文安全去重"]
        Apply["草稿 / 人工审批 / 限速防重发信"]
        Sync["IMAP 增量同步与中英回信分类"]
    end

    subgraph Storage["本地存储与密钥"]
        DB[("SQLite（8 张核心表 + Alembic）")]
        Creds["OS Keyring / 0600 本地凭据文件"]
        Mail["IMAP / SMTP（QQ / 163 / 126 / 139 / 189 / Outlook / 自定义）"]
    end

    H --> S
    S --> CLI
    H --> M
    M --> Engine
    CLI --> Engine
    UI --> Engine
    Engine --> DB
    Apply --> Creds
    Apply --> Mail
    Sync --> Creds
    Sync --> Mail
```

---

## 本地网页看板 4 大视图（`http://127.0.0.1:8765`）

1. **岗位筛选库**：批量导入 JSON/CSV/文本岗位，按阶段、投递渠道、城市、最低匹配分和关键词过滤，查看匹配分/推荐理由/推荐简历，批量加入「待投递」或「已归档」。
2. **批量投递与审批台**：
   - *Tab A · 邮件批量审批*：顶部直接展示已加入待投递、尚待写草稿的岗位（支持一键全部生成草稿），下方在线预览/编辑收件人、来源证据、主题、正文和附件 PDF，勾选后 **「确认批量发送」**。
   - *Tab B · 网申半自动清单*：待网申岗位集中展示，一键打开链接、复制推荐简历路径、右侧常驻快捷资料卡一键复制字段、点击「标记已投递」。
3. **投递进度看板**：按阶段追踪全部申请并查看状态流转时间线，支持 **「一键同步邮箱回信」** 和 **「待人工确认回信区」**。
4. **个人中心与邮箱设置**：上传/预览/管理多份 PDF 简历，编辑求职偏好与快捷资料卡，配置国内邮箱授权码并一键测试连通性，调整每日发信上限与发送间隔。

---

## 开发者参考（手动安装与接口）

### 手动安装（可选，需要 Python 3.12+）

```bash
git clone https://github.com/Anthony-Li-Anran/OfferBomber.git
cd OfferBomber
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .                   # 国内网络慢可加: -i https://pypi.tuna.tsinghua.edu.cn/simple
offerbomber init
offerbomber ui --background --json # 脱离终端后台启动；关闭用: offerbomber ui --stop
```

运行测试与代码检查：

```bash
pip install -e ".[dev]"
ruff check src tests
pytest -q
```

### CLI 命令树（7 组，均支持 `--config` 与 `--json`）

| 命令组 | 子命令 | 说明 |
|---|---|---|
| `offerbomber init` | *(顶层)* | 创建 `config.yaml`、`.offerbomber/resumes/` 与 8 表 SQLite 数据库。 |
| `offerbomber ui` | `--background` / `--status` / `--stop` / `--port` / `--no-browser` | 启停本地 Web 看板（默认仅绑定 `127.0.0.1:8765`，`--background` 脱离终端保活并等待健康检查）。 |
| `offerbomber resume` | `add`, `list`, `show`, `delete`, `set-default`, `profile` | 管理 1～N 份 PDF 简历（PyMuPDF 文本提取与 SHA-256 去重）及个人资料卡。 |
| `offerbomber jobs` | `import`, `list`, `show`, `score`, `stage` | 导入岗位、中文安全去重、回写匹配分/推荐理由/推荐简历、批量流转阶段。 |
| `offerbomber apply` | `draft`, `list`, `send`, `mark-portal` | 创建/查询邮件草稿、人工确认限速发信（`--yes`）、标记网申已完成。 |
| `offerbomber email` | `setup`, `list`, `doctor`, `sync`, `disconnect` | 邮箱预设配置（Keyring / `0600` 文件）、连通性探测、增量 IMAP 同步与解绑。 |
| `offerbomber mcp` | `serve` | 启动 14 工具 stdio MCP Server（环境变量 `OFFERBOMBER_MCP_CONFIG`）。 |

### MCP 工具清单（14 个，`stdio`，无发信工具）

1. `get_profile_and_resumes` — 读取个人资料卡与全部 PDF 简历（元数据 + 提取文本）
2. `update_profile` — 从对话直接更新个人求职意向与网申快捷资料卡
3. `add_resume` — 将本地 PDF 简历入库（SHA-256 去重 + PyMuPDF 文本提取）
4. `import_jobs` — 批量导入岗位列表、本地 CSV/JSON 文件或原始文本（中文安全去重）
5. `list_jobs` — 按阶段、渠道、城市、最低匹配分及关键词分页查询
6. `update_job_fields` — 更新单个岗位的备注、投递邮箱、网申链接、标题格式等
7. `update_job_matches` — 回写匹配分、匹配理由与推荐简历 ID
8. `update_job_stage` — 批量流转岗位阶段并写入时间线
9. `create_application_drafts` — 创建或更新 `DRAFT` 邮件草稿（强制校验来源证据与防重）
10. `mark_portal_applied` — 标记网申岗位已完成投递
11. `list_applications` — 查询草稿、审批、已发送、失败、存疑及网申记录
12. `sync_inbox` — 增量 IMAP 同步 + 中英回信分类，返回人工待确认队列
13. `resolve_email_review` — 处理人工确认队列（关联岗位/阶段或忽略）
14. `get_dashboard_summary` — 汇总各阶段统计、今日发送额度与待处理提醒

### 8 张核心数据库表

由 Alembic 统一管理（`src/offerbomber/migrations/versions/0001_v1_initial_schema.py`）：

`user_profile` · `resumes` · `jobs` · `applications`（含 `uq_app_active_job_recipient` 防重唯一索引）· `email_accounts`（仅存 `credential_ref`，零明文密码）· `email_messages` · `status_events` · `app_settings`

---

## 更多文档与开源许可

- [`SKILL.md`](SKILL.md) — 通用 AI 宿主自动配置与全流程操作协议
- [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md) — Codex / WorkBuddy / DeepSeek Harness / Claude Code 自动加载规则
- [`docs/HOST_SETUP.md`](docs/HOST_SETUP.md) — 各宿主手动 MCP 配置与完整流程走查
- [`docs/V1_PRD_AND_ARCHITECTURE.md`](docs/V1_PRD_AND_ARCHITECTURE.md) — v1.0 产品需求与精简架构规范
- [`config.example.yaml`](config.example.yaml) — 极简配置模板

## License

Apache License 2.0（[`LICENSE`](LICENSE)）。
