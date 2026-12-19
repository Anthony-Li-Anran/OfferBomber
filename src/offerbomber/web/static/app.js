// OfferBomber v1.0 Zero-Node.js Local Dashboard (ES6 Module)
// Security invariant: NEVER use raw HTML injection; always use textContent / createTextNode
// and validate ^https?:// before rendering clickable <a href> links.

const KANBAN_STAGES = [
  "SHORTLISTED",
  "APPLIED",
  "ASSESSMENT",
  "INTERVIEW",
  "OFFER",
  "REJECTED",
];

const ALL_STAGES = [
  "NEW",
  ...KANBAN_STAGES,
  "ARCHIVED",
];

const EDITABLE_APP_STATUSES = new Set(["DRAFT", "APPROVED", "FAILED"]);

const state = {
  activeView: "screening",
  activeApplyTab: "email",
  jobs: [],
  selectedJobIds: new Set(),
  applications: [],
  selectedAppIds: new Set(),
  resumes: [],
  profile: null,
  presets: [],
  accounts: [],
  reviews: [],
  settings: { daily_send_limit: 30, send_interval_seconds: 8.0 },
  summary: null,
  shortlistedEmailJobs: [],
  kanbanJobs: [],
  reviewJobs: [],
  showArchivedKanban: false,
};

// ---------------- Safe DOM & URL Helpers ----------------

function isSafeHttpUrl(raw) {
  if (typeof raw !== "string") return false;
  const trimmed = raw.trim();
  return /^https?:\/\/\S+$/i.test(trimmed);
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, val] of Object.entries(attrs || {})) {
    if (val === null || val === undefined || val === false) continue;
    if (key === "className") {
      node.className = val;
    } else if (key === "text") {
      node.textContent = String(val);
    } else if (key === "dataset" && typeof val === "object") {
      for (const [dk, dv] of Object.entries(val)) {
        node.dataset[dk] = String(dv);
      }
    } else if (key.startsWith("on") && typeof val === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (key === "checked") {
      node.checked = Boolean(val);
    } else if (key === "disabled") {
      node.disabled = Boolean(val);
    } else if (key === "value") {
      node.value = String(val);
    } else if (key === "href") {
      if (isSafeHttpUrl(String(val)) || String(val).startsWith("/api/resumes/")) {
        node.setAttribute("href", String(val).trim());
      }
    } else {
      node.setAttribute(key, String(val));
    }
  }
  const items = Array.isArray(children) ? children : [children];
  for (const child of items) {
    if (child === null || child === undefined || child === false) continue;
    if (child instanceof Node) {
      node.appendChild(child);
    } else {
      node.appendChild(document.createTextNode(String(child)));
    }
  }
  return node;
}

function safeLink(url, labelText, className = "btn btn-ghost btn-sm") {
  const cleaned = (url || "").trim();
  if (!cleaned) return null;
  if (isSafeHttpUrl(cleaned)) {
    return el("a", {
      className,
      href: cleaned,
      target: "_blank",
      rel: "noopener noreferrer",
      text: labelText || cleaned,
    });
  }
  return el("span", {
    className: "badge badge-warn",
    text: `非安全链接已拦截: ${cleaned.slice(0, 48)}`,
  });
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const toast = el("div", {
    className: `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`,
    text: message,
  });
  container.appendChild(toast);
  setTimeout(() => toast.remove(), 3500);
}

async function copyText(text, label = "内容") {
  const val = String(text ?? "");
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(val);
    } else {
      const ta = document.createElement("textarea");
      ta.value = val;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showToast(`已复制 ${label}`, "success");
  } catch {
    showToast(`复制失败，请手动复制 ${label}`, "error");
  }
}

async function api(path, options = {}) {
  const init = { ...options };
  if (init.json !== undefined) {
    init.headers = { "Content-Type": "application/json", ...(init.headers || {}) };
    init.body = JSON.stringify(init.json);
    delete init.json;
  }
  const resp = await fetch(path, init);
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const detail = (data && (data.detail || data.message || data.error)) || `HTTP ${resp.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

function setBanner(id, message, variant = "info") {
  const node = document.getElementById(id);
  if (!message) {
    node.className = "banner hidden";
    node.textContent = "";
    return;
  }
  node.className = `banner banner-${variant}`;
  node.textContent = message;
}

// ---------------- Navigation & Summary ----------------

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `view-${viewName}`);
  });
  if (viewName === "screening") loadJobs();
  if (viewName === "apply") {
    loadApplications();
    loadPortalChecklist();
    loadProfile();
  }
  if (viewName === "kanban") {
    loadKanban();
    loadEmailReviews();
  }
  if (viewName === "profile") {
    loadProfile();
    loadResumes();
    loadEmailAccounts();
    loadSettings();
  }
}

function switchApplyTab(tabName) {
  state.activeApplyTab = tabName;
  document.querySelectorAll(".sub-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.applyTab === tabName);
  });
  document.getElementById("apply-tab-email").classList.toggle("active", tabName === "email");
  document.getElementById("apply-tab-portal").classList.toggle("active", tabName === "portal");
}

async function loadSummary() {
  try {
    const s = await api("/api/summary");
    state.summary = s;
    const ds = s.daily_send || {};
    document.getElementById("kpi-daily-send").textContent =
      `${ds.sent_today ?? 0} / ${ds.daily_limit ?? 30}`;
    document.getElementById("kpi-shortlisted").textContent = String(
      (s.stages && s.stages.SHORTLISTED) ?? 0
    );
    document.getElementById("kpi-pending-drafts").textContent = String(s.pending_drafts ?? 0);
    document.getElementById("kpi-pending-portal").textContent = String(s.pending_portal ?? 0);
    document.getElementById("kpi-pending-reviews").textContent = String(s.pending_email_reviews ?? 0);
    document.getElementById("kpi-email-configured").textContent = s.email_configured ? "已配置" : "未配置";
    document.getElementById("apps-quota-hint").textContent =
      `今日剩余发送额度: ${ds.remaining ?? 0} / ${ds.daily_limit ?? 30} (间隔 ${ds.send_interval_seconds ?? 8}s)`;
  } catch (err) {
    showToast(`刷新概览失败: ${err.message}`, "error");
  }
}

// ---------------- View 1: 岗位筛选库 ----------------

function updateSelectedJobCount() {
  document.getElementById("jobs-selected-count").textContent = `已选 ${state.selectedJobIds.size} 项`;
}

async function loadJobs() {
  const params = new URLSearchParams();
  const stage = document.getElementById("filter-stage").value;
  const channel = document.getElementById("filter-channel").value;
  const location = document.getElementById("filter-location").value.trim();
  const minScore = document.getElementById("filter-min-score").value.trim();
  const q = document.getElementById("filter-query").value.trim();
  if (stage) params.set("stage", stage);
  if (channel) params.set("channel", channel);
  if (location) params.set("location", location);
  if (minScore) params.set("min_score", minScore);
  if (q) params.set("q", q);
  params.set("limit", "200");

  try {
    const res = await api(`/api/jobs?${params.toString()}`);
    state.jobs = res.jobs || [];
    state.selectedJobIds.clear();
    document.getElementById("jobs-select-all").checked = false;
    renderJobsList();
    updateSelectedJobCount();
  } catch (err) {
    showToast(`加载岗位失败: ${err.message}`, "error");
  }
}

function channelBadge(channel) {
  const cls = channel === "email" ? "badge-info" : channel === "both" ? "badge-success" : "badge";
  return el("span", { className: `badge ${cls}`, text: channel || "portal" });
}

function stageBadge(stage) {
  let cls = "badge";
  if (stage === "OFFER") cls = "badge badge-success";
  else if (stage === "INTERVIEW" || stage === "ASSESSMENT") cls = "badge badge-info";
  else if (stage === "SHORTLISTED") cls = "badge badge-warn";
  else if (stage === "REJECTED") cls = "badge badge-danger";
  return el("span", { className: cls, text: stage });
}

function renderJobsList() {
  const container = document.getElementById("jobs-list");
  if (!state.jobs.length) {
    container.replaceChildren(
      el("div", { className: "card muted", text: "当前筛选条件下暂无岗位，请点击右上角「批量导入岗位」或调整筛选条件。" })
    );
    return;
  }

  const cards = state.jobs.map((job) => {
    const cb = el("input", {
      type: "checkbox",
      checked: state.selectedJobIds.has(job.id),
      onChange: (e) => {
        if (e.target.checked) state.selectedJobIds.add(job.id);
        else state.selectedJobIds.delete(job.id);
        updateSelectedJobCount();
      },
    });

    const scoreText = job.match_score !== null && job.match_score !== undefined
      ? `匹配度 ${Number(job.match_score).toFixed(0)}分`
      : "待评估匹配度";

    const badges = el("div", { className: "row-actions" }, [
      stageBadge(job.stage),
      channelBadge(job.channel),
      el("span", { className: "badge badge-info", text: scoreText }),
      job.recommended_resume_label
        ? el("span", { className: "badge", text: `推荐简历: ${job.recommended_resume_label}` })
        : null,
    ]);

    const actions = el("div", { className: "row-actions" }, [
      job.apply_url ? safeLink(job.apply_url, "网申链接") : null,
      job.channel === "email" || job.channel === "both" || job.apply_email
        ? el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: "创建邮件草稿",
            onClick: () => openCreateDraftModal(job),
          })
        : null,
      el("button", {
        type: "button",
        className: "btn btn-ghost btn-sm",
        text: "时间线",
        onClick: () => openTimelineModal(job.id),
      }),
    ]);

    const meta = el("div", { className: "item-meta" }, [
      job.location ? el("span", { text: `地点: ${job.location}` }) : null,
      job.apply_email ? el("span", { text: `投递邮箱: ${job.apply_email}` }) : null,
      job.email_subject_rule ? el("span", { text: `主题格式: ${job.email_subject_rule}` }) : null,
      job.source_type ? el("span", { text: `来源: ${job.source_type}` }) : null,
    ]);

    return el("div", { className: "item-card" }, [
      el("div", { className: "item-card-header" }, [
        el("div", { className: "item-title-group" }, [
          cb,
          el("div", {}, [
            el("div", { className: "item-title", text: `${job.company} · ${job.title}` }),
            meta,
          ]),
        ]),
        badges,
      ]),
      job.match_reason
        ? el("p", { className: "muted small", style: "margin-top:8px;", text: `匹配理由: ${job.match_reason}` })
        : null,
      job.description
        ? el("p", {
            className: "muted small",
            style: "margin-top:6px;",
            text: job.description.length > 220 ? `${job.description.slice(0, 220)}...` : job.description,
          })
        : null,
      el("div", { className: "row-actions", style: "margin-top:10px;" }, [actions]),
    ]);
  });

  container.replaceChildren(...cards);
}

async function batchStageJobs(targetStage) {
  const ids = Array.from(state.selectedJobIds);
  if (!ids.length) {
    showToast("请先勾选至少一个岗位", "error");
    return;
  }
  try {
    const res = await api("/api/jobs/stage", {
      method: "POST",
      json: { job_ids: ids, stage: targetStage, note: `web_batch:${targetStage}` },
    });
    if (targetStage === "SHORTLISTED") {
      showToast(`已将 ${res.updated} 个岗位加入「待投递」，可前往「2. 批量投递与审批台」生成草稿或投递`, "success");
    } else if (targetStage === "ARCHIVED") {
      showToast(`已将 ${res.updated} 个岗位移入「已归档」`, "success");
    } else {
      showToast(`已将 ${res.updated} 个岗位更新为 ${targetStage}`, "success");
    }
    await Promise.all([loadJobs(), loadSummary()]);
  } catch (err) {
    showToast(`批量更新失败: ${err.message}`, "error");
  }
}

function openCreateDraftModal(job) {
  document.getElementById("draft-job-id").value = String(job.id);
  document.getElementById("draft-job-subtitle").textContent = `${job.company} · ${job.title}`;
  document.getElementById("draft-recipient-email").value = job.apply_email || "";
  document.getElementById("draft-recipient-evidence").value =
    job.notes || (job.apply_email ? `岗位 JD 指定的投递邮箱 (${job.apply_email})` : "");
  document.getElementById("draft-subject").value =
    job.email_subject_rule
      ? `${job.email_subject_rule} - ${job.title}`
      : `应聘${job.title} - ${(state.profile && state.profile.name) || "求职者"}`;
  document.getElementById("draft-body").value =
    `您好：\n\n我对贵司「${job.company} - ${job.title}」岗位非常感兴趣，附件为我的个人简历，期待您的回复！`;

  const sel = document.getElementById("draft-resume-id");
  const opts = state.resumes.map((r) =>
    el("option", { value: String(r.id), text: `${r.label} (${r.file_name})${r.is_default ? " [默认]" : ""}` })
  );
  if (!opts.length) {
    opts.push(el("option", { value: "", text: "暂未上传简历（无附件）" }));
  }
  sel.replaceChildren(...opts);
  if (job.recommended_resume_id) {
    sel.value = String(job.recommended_resume_id);
  }
  openModal("modal-create-draft");
}

// ---------------- View 2: 批量投递与审批台 ----------------

function buildDefaultDraftPayload(job) {
  const p = state.profile || {};
  const defaultResume = state.resumes.find((r) => r.is_default) || state.resumes[0] || null;
  const resumeId = job.recommended_resume_id || (defaultResume ? defaultResume.id : null);
  const applicantName = p.name || "求职者";
  const schoolInfo = [p.school, p.major, p.degree, p.graduation_year ? `${p.graduation_year}届` : ""]
    .filter(Boolean)
    .join(" / ");
  const subject = job.email_subject_rule
    ? `应聘${job.title} - ${applicantName}${schoolInfo ? " - " + schoolInfo : ""}`
    : `应聘${job.title} - ${applicantName}`;
  const introBlock = p.self_intro ? `\n\n个人简介：${p.self_intro}` : "";
  const contactLines = [
    p.phone ? `电话：${p.phone}` : "",
    p.email ? `邮箱：${p.email}` : "",
  ].filter(Boolean);
  const footer = contactLines.length ? `\n${contactLines.join("\n")}` : "";
  const body = `您好：\n\n我对贵司「${job.company} · ${job.title}」岗位非常感兴趣，附件为我的个人简历，期待有机会参与面试沟通！${introBlock}\n\n此致\n${applicantName}${footer}`;
  return {
    job_id: job.id,
    recipient_email: (job.apply_email || "").trim(),
    recipient_evidence: job.notes || (job.apply_email ? `岗位公开投递邮箱 (${job.apply_email})` : "JD 来源邮箱"),
    subject,
    body,
    resume_id: resumeId,
  };
}

function renderShortlistedEmailQueue() {
  const container = document.getElementById("shortlisted-email-queue");
  const queued = state.shortlistedEmailJobs || [];
  if (!queued.length) {
    container.replaceChildren();
    return;
  }

  const batchBtn = el("button", {
    type: "button",
    id: "btn-batch-generate-drafts",
    className: "btn btn-primary btn-sm",
    text: "一键全部生成草稿",
    onClick: async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const drafts = queued.filter((j) => (j.apply_email || "").trim()).map(buildDefaultDraftPayload);
        if (!drafts.length) {
          showToast("待投递队列中的岗位缺少投递邮箱，请点击单条「生成草稿」补充", "error");
          return;
        }
        const res = await api("/api/applications/drafts", {
          method: "POST",
          json: { drafts },
        });
        if (res.errors && res.errors.length && !res.created_or_updated) {
          showToast(res.errors.join("; "), "error");
          return;
        }
        showToast(`已为 ${res.created_or_updated} 个待投递岗位生成邮件草稿，请预览后确认发送`, "success");
        await Promise.all([loadApplications(), loadSummary()]);
      } catch (err) {
        showToast(`批量生成草稿失败: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    },
  });

  const rows = queued.map((job) =>
    el("div", { className: "item-card-header", style: "padding:10px 0;border-top:1px solid var(--border);" }, [
      el("div", {}, [
        el("div", { className: "item-title", text: `${job.company} · ${job.title}` }),
        el("div", { className: "item-meta" }, [
          job.apply_email ? el("span", { text: `投递邮箱: ${job.apply_email}` }) : el("span", { className: "badge badge-warn", text: "需填写收件邮箱" }),
          job.email_subject_rule ? el("span", { text: `主题要求: ${job.email_subject_rule}` }) : null,
        ]),
      ]),
      el("button", {
        type: "button",
        className: "btn btn-secondary btn-sm",
        text: "生成草稿",
        onClick: () => openCreateDraftModal(job),
      }),
    ])
  );

  const card = el("div", { className: "card" }, [
    el("div", { className: "section-subheader" }, [
      el("div", {}, [
        el("h3", { text: `已加入待投递、待生成邮件草稿 (${queued.length} 个)` }),
        el("p", {
          className: "muted small",
          text: "这些岗位已成功加入待投递。可点击「一键全部生成草稿」立即生成可编辑草稿，或在聊天框让 AI 帮你撰写个性化邮件。",
        }),
      ]),
      batchBtn,
    ]),
    ...rows,
  ]);
  container.replaceChildren(card);
}

async function loadApplications() {
  const status = document.getElementById("filter-app-status").value;
  const params = new URLSearchParams({ channel: "email", limit: "200" });
  if (status) params.set("status", status);
  try {
    const [appRes, allAppsRes, shortlistedRes, resRes, acctRes, profRes] = await Promise.all([
      api(`/api/applications?${params.toString()}`),
      status ? api("/api/applications?channel=email&limit=200") : Promise.resolve(null),
      api("/api/jobs?stage=SHORTLISTED&limit=200"),
      api("/api/resumes"),
      api("/api/email/accounts"),
      state.profile ? Promise.resolve({ profile: state.profile }) : api("/api/profile"),
    ]);
    state.applications = appRes.applications || [];
    const allEmailApps = allAppsRes ? (allAppsRes.applications || []) : state.applications;
    const existingEmailJobIds = new Set(allEmailApps.map((a) => a.job_id));
    state.resumes = resRes.resumes || [];
    state.accounts = acctRes.accounts || [];
    if (profRes && profRes.profile) state.profile = profRes.profile;
    state.shortlistedEmailJobs = (shortlistedRes.jobs || []).filter(
      (j) => (j.channel === "email" || j.channel === "both" || Boolean(j.apply_email)) && !existingEmailJobIds.has(j.id)
    );
    state.selectedAppIds.clear();
    document.getElementById("apps-select-all").checked = false;
    renderShortlistedEmailQueue();
    renderApplicationsList();
  } catch (err) {
    showToast(`加载投递草稿失败: ${err.message}`, "error");
  }
}

function renderApplicationsList() {
  const container = document.getElementById("applications-list");
  if (!state.applications.length) {
    if (state.shortlistedEmailJobs && state.shortlistedEmailJobs.length) {
      container.replaceChildren();
      return;
    }
    container.replaceChildren(
      el("div", { className: "card muted", text: "暂无邮件投递草稿。可在「岗位筛选库」中勾选岗位点击「加入待投递」或直接创建草稿，也可由 AI 宿主生成。" })
    );
    return;
  }

  const cards = state.applications.map((app) => {
    const editable = EDITABLE_APP_STATUSES.has(app.status);
    const selectable = app.status === "DRAFT" || app.status === "APPROVED" || app.status === "FAILED";

    const cb = el("input", {
      type: "checkbox",
      disabled: !selectable,
      checked: state.selectedAppIds.has(app.id),
      onChange: (e) => {
        if (e.target.checked) state.selectedAppIds.add(app.id);
        else state.selectedAppIds.delete(app.id);
      },
    });

    let statusCls = "badge";
    if (app.status === "SENT") statusCls = "badge badge-success";
    else if (app.status === "APPROVED") statusCls = "badge badge-info";
    else if (app.status === "UNKNOWN_DELIVERY") statusCls = "badge badge-warn";
    else if (app.status === "FAILED") statusCls = "badge badge-danger";

    const recipientInput = el("input", { type: "email", value: app.recipient_email || "", disabled: !editable });
    const evidenceInput = el("input", { type: "text", value: app.recipient_evidence || "", disabled: !editable });
    const subjectInput = el("input", { type: "text", value: app.subject || "", disabled: !editable });
    const bodyInput = el("textarea", { rows: "4", disabled: !editable });
    bodyInput.value = app.body || "";

    const resumeSelect = el("select", { disabled: !editable }, [
      el("option", { value: "", text: "-- 不附带简历 --" }),
      ...state.resumes.map((r) =>
        el("option", { value: String(r.id), text: `${r.label} (${r.file_name})` })
      ),
    ]);
    if (app.resume_id) resumeSelect.value = String(app.resume_id);

    const accountSelect = el("select", { disabled: !editable }, [
      el("option", { value: "", text: "使用默认邮箱" }),
      ...state.accounts.map((a) =>
        el("option", { value: String(a.id), text: `${a.address}${a.is_default ? " [默认]" : ""}` })
      ),
    ]);
    if (app.email_account_id) accountSelect.value = String(app.email_account_id);

    const saveBtn = editable
      ? el("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: "保存草稿修改",
          onClick: async () => {
            try {
              await api(`/api/applications/${app.id}`, {
                method: "PATCH",
                json: {
                  recipient_email: recipientInput.value.trim(),
                  recipient_evidence: evidenceInput.value.trim(),
                  subject: subjectInput.value.trim(),
                  body: bodyInput.value.trim(),
                  resume_id: resumeSelect.value ? Number(resumeSelect.value) : null,
                  email_account_id: accountSelect.value ? Number(accountSelect.value) : null,
                },
              });
              showToast(`草稿 #${app.id} 已保存并重新校验`, "success");
              await loadApplications();
            } catch (err) {
              showToast(`保存失败: ${err.message}`, "error");
            }
          },
        })
      : null;

    const uncertainBar = app.status === "UNKNOWN_DELIVERY"
      ? el("div", { className: "banner banner-warn", style: "margin-top:10px;" }, [
          el("span", { text: "投递结果存疑 (SMTP 超时或断连)，为防重复投递已锁定。请核对发件箱后选择处理方式: " }),
          el("div", { className: "row-actions", style: "margin-top:8px;" }, [
            el("button", {
              type: "button",
              className: "btn btn-success btn-sm",
              text: "确认已发送 (mark_sent)",
              onClick: () => resolveUncertain(app.id, "mark_sent"),
            }),
            el("button", {
              type: "button",
              className: "btn btn-danger-outline btn-sm",
              text: "未发出，允许重试 (allow_retry)",
              onClick: () => resolveUncertain(app.id, "allow_retry"),
            }),
          ]),
        ])
      : null;

    return el("div", { className: "item-card" }, [
      el("div", { className: "item-card-header" }, [
        el("div", { className: "item-title-group" }, [
          cb,
          el("div", {}, [
            el("div", {
              className: "item-title",
              text: `#${app.id} ${app.job_company || ""} · ${app.job_title || ""}`,
            }),
            el("div", { className: "item-meta" }, [
              el("span", { className: "badge badge-info", text: `证据: ${app.recipient_evidence || "无"}` }),
              app.sent_at ? el("span", { text: `发送时间: ${app.sent_at}` }) : null,
              app.error_message ? el("span", { className: "badge badge-danger", text: `错误: ${app.error_message}` }) : null,
            ]),
          ]),
        ]),
        el("div", { className: "row-actions" }, [
          el("span", { className: statusCls, text: app.status }),
          saveBtn,
        ]),
      ]),
      uncertainBar,
      el("div", { className: "draft-editor-grid" }, [
        el("label", { text: "发件账号" }, [accountSelect]),
        el("label", { text: "收件邮箱" }, [recipientInput]),
        el("label", { text: "收件邮箱来源证据" }, [evidenceInput]),
        el("label", { text: "附件 PDF 简历" }, [resumeSelect]),
        el("label", { className: "full-span", text: "邮件主题" }, [subjectInput]),
        el("label", { className: "full-span", text: "邮件正文" }, [bodyInput]),
      ]),
    ]);
  });

  container.replaceChildren(...cards);
}

async function resolveUncertain(appId, action) {
  try {
    await api(`/api/applications/${appId}/resolve-uncertain`, {
      method: "POST",
      json: { action },
    });
    showToast(`已处理存疑投递 #${appId}: ${action}`, "success");
    await Promise.all([loadApplications(), loadSummary()]);
  } catch (err) {
    showToast(`处理失败: ${err.message}`, "error");
  }
}

async function approveSelectedApplications() {
  const ids = Array.from(state.selectedAppIds);
  if (!ids.length) {
    showToast("请先勾选需要审批的邮件草稿", "error");
    return;
  }
  try {
    const res = await api("/api/applications/approve", {
      method: "POST",
      json: { application_ids: ids },
    });
    showToast(`审批完成: 通过 ${res.approved} 封，拦截 ${(res.blocked || []).length} 封`, "success");
    await Promise.all([loadApplications(), loadSummary()]);
  } catch (err) {
    showToast(`审批失败: ${err.message}`, "error");
  }
}

function openSendConfirmModal() {
  const ids = Array.from(state.selectedAppIds);
  if (!ids.length) {
    showToast("请先勾选待发送的邮件草稿", "error");
    return;
  }
  const selected = state.applications.filter((a) => state.selectedAppIds.has(a.id));
  const ds = (state.summary && state.summary.daily_send) || {};

  const summaryItems = [
    el("p", { text: `即将审批并发送 ${selected.length} 封邮件。请再次核对收件人、证据与附件，发送过程将严格遵守频控限制。` }),
    el("p", {
      className: "muted",
      text: `今日已发送: ${ds.sent_today ?? 0} / 上限 ${ds.daily_limit ?? 30}，每封发送间隔约 ${ds.send_interval_seconds ?? 8} 秒。`,
    }),
    el("ul", {}, selected.map((a) =>
      el("li", { text: `#${a.id} ${a.job_company} (${a.job_title}) → ${a.recipient_email} [${a.status}]` })
    )),
  ];
  document.getElementById("send-confirm-body").replaceChildren(...summaryItems);
  openModal("modal-send-confirm");
}

async function executeBatchSend() {
  const ids = Array.from(state.selectedAppIds);
  if (!ids.length) return;
  const btn = document.getElementById("btn-confirm-send-execute");
  btn.disabled = true;
  try {
    await api("/api/applications/approve", {
      method: "POST",
      json: { application_ids: ids },
    });
    const sendRes = await api("/api/applications/send", {
      method: "POST",
      json: { application_ids: ids, confirm: true },
    });
    closeModal("modal-send-confirm");
    const msg =
      `批量发送完成：成功 ${sendRes.sent}，失败 ${sendRes.failed}，` +
      `存疑 ${sendRes.uncertain}，重复拦截 ${sendRes.blocked_duplicate}，触达日限跳过 ${sendRes.skipped_daily_limit}`;
    setBanner("send-result-banner", msg, sendRes.failed || sendRes.uncertain ? "warn" : "success");
    showToast("批量发送任务已执行", "success");
    await Promise.all([loadApplications(), loadSummary()]);
  } catch (err) {
    showToast(`批量发送失败: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

// ---------------- Tab B: 网申半自动清单 ----------------

async function loadPortalChecklist() {
  try {
    const [jobsRes, resRes] = await Promise.all([
      api("/api/jobs?stage=SHORTLISTED&limit=200"),
      api("/api/resumes"),
    ]);
    state.resumes = resRes.resumes || [];
    const portalJobs = (jobsRes.jobs || []).filter(
      (j) => j.channel === "portal" || j.channel === "both"
    );
    renderPortalChecklist(portalJobs);
  } catch (err) {
    showToast(`加载网申清单失败: ${err.message}`, "error");
  }
}

function renderPortalChecklist(jobs) {
  const container = document.getElementById("portal-jobs-list");
  if (!jobs.length) {
    container.replaceChildren(
      el("div", { className: "card muted", text: "暂无需要网页网申的待投递岗位（纯邮箱投递的岗位请切换左侧「邮件批量审批」查看）。" })
    );
    return;
  }

  const defaultResume = state.resumes.find((r) => r.is_default) || state.resumes[0] || null;

  const cards = jobs.map((job) => {
    const recResume = state.resumes.find((r) => r.id === job.recommended_resume_id) || defaultResume;
    const resumeText = recResume ? `${recResume.label} (${recResume.file_name})` : "未绑定简历";
    const copyPathBtn = recResume
      ? el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          text: "复制简历路径",
          onClick: () => copyText(recResume.file_path, "简历路径"),
        })
      : null;

    const openLink = job.apply_url
      ? safeLink(job.apply_url, "一键打开网申链接", "btn btn-secondary btn-sm")
      : el("span", { className: "badge", text: "无网申链接" });

    const markBtn = el("button", {
      type: "button",
      className: "btn btn-primary btn-sm",
      text: "标记已投递",
      onClick: async () => {
        try {
          await api("/api/applications/mark-portal", {
            method: "POST",
            json: { job_id: job.id, resume_id: recResume ? recResume.id : null },
          });
          showToast(`已标记「${job.company} · ${job.title}」为已投递`, "success");
          await Promise.all([loadPortalChecklist(), loadSummary()]);
        } catch (err) {
          showToast(`标记失败: ${err.message}`, "error");
        }
      },
    });

    return el("div", { className: "item-card" }, [
      el("div", { className: "item-card-header" }, [
        el("div", {}, [
          el("div", { className: "item-title", text: `${job.company} · ${job.title}` }),
          el("div", { className: "item-meta" }, [
            job.location ? el("span", { text: `城市: ${job.location}` }) : null,
            channelBadge(job.channel),
            el("span", { text: `推荐简历: ${resumeText}` }),
          ]),
        ]),
        el("div", { className: "row-actions" }, [copyPathBtn, openLink, markBtn]),
      ]),
    ]);
  });

  container.replaceChildren(...cards);
}

function renderQuickCopyCard() {
  const container = document.getElementById("quick-copy-card");
  const p = state.profile || {};
  const entries = [
    ["姓名", p.name],
    ["手机", p.phone],
    ["邮箱", p.email],
    ["学校", p.school],
    ["专业", p.major],
    ["学历", p.degree],
    ["毕业年份", p.graduation_year],
    ["目标岗位", (p.target_roles || []).join(", ")],
    ["意向城市", (p.target_cities || []).join(", ")],
  ];
  for (const [k, v] of Object.entries(p.links || {})) {
    entries.push([`链接 · ${k}`, v]);
  }
  entries.push(["自我介绍", p.self_intro]);

  const rows = entries.map(([label, value]) => {
    const valStr = value ? String(value) : "";
    return el("div", { className: "quick-copy-row" }, [
      el("div", {}, [
        el("div", { className: "quick-copy-key", text: label }),
        el("div", { className: "quick-copy-val", text: valStr || "（未填写）" }),
      ]),
      el("button", {
        type: "button",
        className: "btn btn-ghost btn-sm",
        text: "复制",
        disabled: !valStr,
        onClick: () => copyText(valStr, label),
      }),
    ]);
  });
  container.replaceChildren(...rows);
}

// ---------------- View 3: 投递进度看板 & 邮箱同步 ----------------

async function syncInbox() {
  const btn = document.getElementById("btn-sync-inbox");
  btn.disabled = true;
  try {
    const res = await api("/api/email/sync", { method: "POST", json: { limit: 50 } });
    if (!res.ok) {
      setBanner("sync-result-banner", `同步失败: ${res.message || res.error || "未知错误"}`, "danger");
    } else {
      setBanner(
        "sync-result-banner",
        `同步完成：拉取 ${res.received} 封，新增 ${res.new} 封，重复跳过 ${res.duplicates} 封，` +
          `自动关联 ${res.associated} 封，待人工确认 ${res.human_queue_count} 封。`,
        res.human_queue_count > 0 ? "warn" : "success"
      );
    }
    await Promise.all([loadEmailReviews(), loadKanban(), loadSummary()]);
  } catch (err) {
    setBanner("sync-result-banner", `同步请求失败: ${err.message}`, "danger");
  } finally {
    btn.disabled = false;
  }
}

async function loadEmailReviews() {
  try {
    const [revRes, jobsRes] = await Promise.all([
      api("/api/email/reviews?status=PENDING"),
      api("/api/jobs?limit=200"),
    ]);
    state.reviews = revRes.reviews || [];
    state.reviewJobs = jobsRes.jobs || [];
    document.getElementById("review-queue-count").textContent = String(state.reviews.length);
    renderEmailReviews();
  } catch (err) {
    showToast(`加载待确认回信失败: ${err.message}`, "error");
  }
}

function renderEmailReviews() {
  const container = document.getElementById("email-reviews-list");
  if (!state.reviews.length) {
    container.replaceChildren(el("p", { className: "muted", text: "当前无待人工确认的邮箱回信。" }));
    return;
  }

  const candidateJobs = state.reviewJobs.filter((j) => j.stage !== "ARCHIVED");
  const rows = state.reviews.map((msg) => {
    const jobSel = el("select", {}, [
      el("option", { value: "", text: "-- 选择关联岗位 --" }),
      ...candidateJobs.map((j) =>
        el("option", { value: String(j.id), text: `${j.company} · ${j.title} [${j.stage}]` })
      ),
    ]);
    if (msg.matched_job_id) jobSel.value = String(msg.matched_job_id);

    const stageSel = el("select", {}, [
      el("option", { value: "", text: "按分类自动映射阶段" }),
      ...ALL_STAGES.map((st) => el("option", { value: st, text: st })),
    ]);

    return el("div", { className: "review-item" }, [
      el("div", { className: "item-card-header" }, [
        el("div", {}, [
          el("div", { className: "item-title", text: msg.subject || "(无主题)" }),
          el("div", { className: "item-meta" }, [
            el("span", { text: `发件人: ${msg.sender || "未知"}` }),
            el("span", { className: "badge badge-warn", text: `${msg.category} (${Math.round((msg.confidence || 0) * 100)}%)` }),
          ]),
        ]),
      ]),
      msg.snippet ? el("p", { className: "muted small", style: "margin:6px 0;", text: msg.snippet }) : null,
      el("div", { className: "row-actions", style: "margin-top:8px;" }, [
        jobSel,
        stageSel,
        el("button", {
          type: "button",
          className: "btn btn-primary btn-sm",
          text: "关联并更新阶段",
          onClick: async () => {
            if (!jobSel.value) {
              showToast("请先选择要关联的岗位", "error");
              return;
            }
            try {
              await api(`/api/email/reviews/${msg.id}/resolve`, {
                method: "POST",
                json: {
                  action: "confirm",
                  job_id: Number(jobSel.value),
                  new_stage: stageSel.value || null,
                },
              });
              showToast("已确认关联并更新岗位阶段", "success");
              await Promise.all([loadEmailReviews(), loadKanban(), loadSummary()]);
            } catch (err) {
              showToast(`关联失败: ${err.message}`, "error");
            }
          },
        }),
        el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          text: "忽略",
          onClick: async () => {
            try {
              await api(`/api/email/reviews/${msg.id}/resolve`, {
                method: "POST",
                json: { action: "ignore" },
              });
              showToast("已忽略该邮件", "info");
              await Promise.all([loadEmailReviews(), loadSummary()]);
            } catch (err) {
              showToast(`忽略失败: ${err.message}`, "error");
            }
          },
        }),
      ]),
    ]);
  });
  container.replaceChildren(...rows);
}

async function loadKanban() {
  try {
    const res = await api("/api/jobs?limit=300");
    state.kanbanJobs = res.jobs || [];
    renderKanban();
  } catch (err) {
    showToast(`加载进度看板失败: ${err.message}`, "error");
  }
}

function renderKanban() {
  const board = document.getElementById("kanban-board");
  const cols = state.showArchivedKanban ? [...KANBAN_STAGES, "ARCHIVED"] : KANBAN_STAGES;

  const colNodes = cols.map((stage) => {
    const items = state.kanbanJobs.filter((j) => j.stage === stage);
    const cards = items.map((job) => {
      const stageSelect = el("select", {
        onChange: async (e) => {
          const toStage = e.target.value;
          try {
            await api("/api/jobs/stage", {
              method: "POST",
              json: { job_ids: [job.id], stage: toStage, note: "kanban_move" },
            });
            showToast(`已将「${job.company}」移至 ${toStage}`, "success");
            await Promise.all([loadKanban(), loadSummary()]);
          } catch (err) {
            showToast(`阶段更新失败: ${err.message}`, "error");
          }
        },
      }, ALL_STAGES.map((st) => el("option", { value: st, text: st })));
      stageSelect.value = job.stage;

      return el("div", { className: "kanban-card" }, [
        el("div", { className: "kanban-card-title", text: job.title }),
        el("div", { className: "kanban-card-company", text: `${job.company}${job.location ? ` · ${job.location}` : ""}` }),
        el("div", { className: "row-actions", style: "margin-top:8px;" }, [
          channelBadge(job.channel),
          job.match_score !== null && job.match_score !== undefined
            ? el("span", { className: "badge badge-info", text: `${Math.round(job.match_score)}分` })
            : null,
        ]),
        el("div", { className: "row-actions", style: "margin-top:8px;" }, [
          stageSelect,
          el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            text: "时间线",
            onClick: () => openTimelineModal(job.id),
          }),
        ]),
      ]);
    });

    return el("div", { className: "kanban-col" }, [
      el("div", { className: "kanban-col-header" }, [
        el("span", { text: stage }),
        el("span", { className: "badge", text: String(items.length) }),
      ]),
      el("div", { className: "kanban-cards" }, cards.length ? cards : [el("p", { className: "muted small", text: "暂无" })]),
    ]);
  });

  board.replaceChildren(...colNodes);
}

async function openTimelineModal(jobId) {
  try {
    const res = await api(`/api/jobs/${jobId}/events`);
    const job = res.job;
    document.getElementById("modal-timeline-title").textContent =
      `状态流转时间线 · ${job.company} (${job.title})`;
    const events = res.events || [];
    const nodes = events.map((ev) =>
      el("div", { className: "timeline-item" }, [
        el("div", {
          className: "item-title",
          text: `${ev.from_stage || "(新建)"} → ${ev.to_stage}`,
        }),
        el("div", {
          className: "muted small",
          text: `触发: ${ev.trigger} · 时间: ${ev.created_at}${ev.note ? ` · 备注: ${ev.note}` : ""}`,
        }),
      ])
    );
    document.getElementById("timeline-content").replaceChildren(
      ...(nodes.length ? nodes : [el("p", { className: "muted", text: "暂无流转记录" })])
    );
    openModal("modal-timeline");
  } catch (err) {
    showToast(`获取时间线失败: ${err.message}`, "error");
  }
}

// ---------------- View 4: 个人中心 / 简历 / 邮箱设置 ----------------

async function loadProfile() {
  try {
    const res = await api("/api/profile");
    const p = res.profile || {};
    state.profile = p;
    document.getElementById("prof-name").value = p.name || "";
    document.getElementById("prof-phone").value = p.phone || "";
    document.getElementById("prof-email").value = p.email || "";
    document.getElementById("prof-grad-year").value = p.graduation_year || "";
    document.getElementById("prof-school").value = p.school || "";
    document.getElementById("prof-major").value = p.major || "";
    document.getElementById("prof-degree").value = p.degree || "";
    document.getElementById("prof-roles").value = (p.target_roles || []).join(", ");
    document.getElementById("prof-cities").value = (p.target_cities || []).join(", ");
    document.getElementById("prof-links").value = JSON.stringify(p.links || {}, null, 2);
    document.getElementById("prof-self-intro").value = p.self_intro || "";
    renderQuickCopyCard();
  } catch (err) {
    showToast(`加载个人资料失败: ${err.message}`, "error");
  }
}

async function loadResumes() {
  try {
    const res = await api("/api/resumes");
    state.resumes = res.resumes || [];
    renderResumesList();
  } catch (err) {
    showToast(`加载简历库失败: ${err.message}`, "error");
  }
}

function renderResumesList() {
  const container = document.getElementById("resumes-list");
  if (!state.resumes.length) {
    container.replaceChildren(el("p", { className: "muted", text: "暂未上传 PDF 简历。" }));
    return;
  }

  const rows = state.resumes.map((r) =>
    el("div", { className: "item-card" }, [
      el("div", { className: "item-card-header" }, [
        el("div", {}, [
          el("div", { className: "item-title", text: `${r.label} (${r.file_name})` }),
          el("div", { className: "item-meta" }, [
            r.is_default ? el("span", { className: "badge badge-success", text: "默认简历" }) : null,
            r.extractable
              ? el("span", { className: "badge badge-info", text: "文本可提取" })
              : el("span", { className: "badge badge-warn", text: "扫描件/少文本警告" }),
            ...(r.tags || []).map((t) => el("span", { className: "badge", text: t })),
          ]),
        ]),
        el("div", { className: "row-actions" }, [
          !r.is_default
            ? el("button", {
                type: "button",
                className: "btn btn-secondary btn-sm",
                text: "设为默认",
                onClick: async () => {
                  try {
                    await api(`/api/resumes/${r.id}/default`, { method: "POST" });
                    showToast(`已将「${r.label}」设为默认简历`, "success");
                    await loadResumes();
                  } catch (err) {
                    showToast(`设置默认失败: ${err.message}`, "error");
                  }
                },
              })
            : null,
          el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            text: "预览文本",
            onClick: () => {
              document.getElementById("modal-resume-text-title").textContent = `简历文本预览 · ${r.label}`;
              document.getElementById("resume-text-preview").textContent =
                r.extracted_text || "（未能提取到文本内容，可能是纯图片扫描件）";
              openModal("modal-resume-text");
            },
          }),
          el("a", {
            className: "btn btn-ghost btn-sm",
            href: `/api/resumes/${r.id}/file`,
            target: "_blank",
            rel: "noopener noreferrer",
            text: "下载 PDF",
          }),
          el("button", {
            type: "button",
            className: "btn btn-danger-outline btn-sm",
            text: "删除",
            onClick: async () => {
              try {
                await api(`/api/resumes/${r.id}`, { method: "DELETE" });
                showToast("已删除简历", "info");
                await loadResumes();
              } catch (err) {
                showToast(`删除失败: ${err.message}`, "error");
              }
            },
          }),
        ]),
      ]),
    ])
  );
  container.replaceChildren(...rows);
}

async function loadEmailPresets() {
  try {
    const res = await api("/api/email/presets");
    state.presets = res.presets || [];
    const sel = document.getElementById("email-preset-select");
    sel.replaceChildren(
      el("option", { value: "", text: "自动识别 / 自定义" }),
      ...state.presets.map((p) => el("option", { value: p.key, text: `${p.label} (${p.domains.join(", ")})` }))
    );
  } catch (err) {
    showToast(`加载邮箱预设失败: ${err.message}`, "error");
  }
}

function applyPresetToForm(presetKey) {
  const hint = document.getElementById("email-preset-hint");
  const preset = state.presets.find((p) => p.key === presetKey);
  if (!preset) {
    hint.className = "banner banner-info hidden";
    hint.replaceChildren();
    return;
  }
  document.getElementById("email-imap-host").value = preset.incoming.host;
  document.getElementById("email-imap-port").value = String(preset.incoming.port);
  document.getElementById("email-imap-security").value = preset.incoming.security;
  document.getElementById("email-smtp-host").value = preset.outgoing.host;
  document.getElementById("email-smtp-port").value = String(preset.outgoing.port);
  document.getElementById("email-smtp-security").value = preset.outgoing.security;
  document.getElementById("email-auth-method").value = preset.auth_method;

  hint.className = "banner banner-info";
  const children = [
    el("div", { text: `${preset.label}配置说明: ${preset.setup_note}` }),
  ];
  if (preset.source_url && isSafeHttpUrl(preset.source_url)) {
    children.push(
      el("div", { style: "margin-top:4px;" }, [
        el("a", {
          href: preset.source_url,
          target: "_blank",
          rel: "noopener noreferrer",
          text: `查看官方帮助页: ${preset.source_url}`,
        }),
      ])
    );
  }
  hint.replaceChildren(...children);
}

async function detectPresetFromAddress(address) {
  const domain = (address || "").trim().toLowerCase().split("@").pop();
  if (!domain || !address.includes("@")) return;
  const matched = state.presets.find((p) => p.domains.includes(domain));
  const sel = document.getElementById("email-preset-select");
  if (matched && sel.value !== matched.key) {
    sel.value = matched.key;
    applyPresetToForm(matched.key);
  }
}

async function loadEmailAccounts() {
  try {
    const res = await api("/api/email/accounts");
    state.accounts = res.accounts || [];
    renderEmailAccounts();
  } catch (err) {
    showToast(`加载邮箱账号失败: ${err.message}`, "error");
  }
}

function renderEmailAccounts() {
  const container = document.getElementById("email-accounts-list");
  if (!state.accounts.length) {
    container.replaceChildren(el("p", { className: "muted", text: "暂未配置邮箱账号。" }));
    return;
  }
  const rows = state.accounts.map((a) =>
    el("div", { className: "item-card" }, [
      el("div", { className: "item-card-header" }, [
        el("div", {}, [
          el("div", { className: "item-title", text: a.address }),
          el("div", { className: "item-meta" }, [
            a.is_default ? el("span", { className: "badge badge-success", text: "默认账号" }) : null,
            a.preset ? el("span", { className: "badge badge-info", text: `预设: ${a.preset}` }) : null,
            el("span", { text: `IMAP: ${a.imap_host}:${a.imap_port} (${a.imap_security})` }),
            el("span", { text: `SMTP: ${a.smtp_host}:${a.smtp_port} (${a.smtp_security})` }),
          ]),
        ]),
        el("div", { className: "row-actions" }, [
          el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: "连通性测试",
            onClick: async () => {
              try {
                const doc = await api("/api/email/doctor", {
                  method: "POST",
                  json: { account_id: a.id },
                });
                setBanner(
                  "email-doctor-banner",
                  `[${a.address}] IMAP=${doc.imap_ok ? "OK" : "FAIL"}, SMTP=${doc.smtp_ok ? "OK" : "FAIL"} — ${doc.detail}`,
                  doc.ok ? "success" : "danger"
                );
              } catch (err) {
                setBanner("email-doctor-banner", `[${a.address}] 连通性测试失败: ${err.message}`, "danger");
                showToast(`连通性测试失败: ${err.message}`, "error");
              }
            },
          }),
          el("button", {
            type: "button",
            className: "btn btn-danger-outline btn-sm",
            text: "断开连接",
            onClick: async () => {
              try {
                await api(`/api/email/accounts/${a.id}`, { method: "DELETE" });
                showToast(`已断开邮箱 ${a.address}`, "info");
                await Promise.all([loadEmailAccounts(), loadSummary()]);
              } catch (err) {
                showToast(`断开失败: ${err.message}`, "error");
              }
            },
          }),
        ]),
      ]),
    ])
  );
  container.replaceChildren(...rows);
}

async function loadSettings() {
  try {
    const res = await api("/api/settings");
    state.settings = res;
    document.getElementById("setting-daily-limit").value = String(res.daily_send_limit ?? 30);
    document.getElementById("setting-send-interval").value = String(res.send_interval_seconds ?? 8);
  } catch (err) {
    showToast(`加载设置失败: ${err.message}`, "error");
  }
}

// ---------------- Event Bindings ----------------

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document.querySelectorAll(".sub-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchApplyTab(btn.dataset.applyTab));
  });
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  // View 1
  document.getElementById("jobs-filter-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadJobs();
  });
  document.getElementById("btn-reset-job-filters").addEventListener("click", () => {
    document.getElementById("filter-stage").value = "";
    document.getElementById("filter-channel").value = "";
    document.getElementById("filter-location").value = "";
    document.getElementById("filter-min-score").value = "";
    document.getElementById("filter-query").value = "";
    loadJobs();
  });
  document.getElementById("jobs-select-all").addEventListener("change", (e) => {
    if (e.target.checked) state.jobs.forEach((j) => state.selectedJobIds.add(j.id));
    else state.selectedJobIds.clear();
    renderJobsList();
    updateSelectedJobCount();
  });
  document.getElementById("btn-batch-shortlist").addEventListener("click", () => batchStageJobs("SHORTLISTED"));
  document.getElementById("btn-batch-archive").addEventListener("click", () => batchStageJobs("ARCHIVED"));
  document.getElementById("btn-open-import-modal").addEventListener("click", () => openModal("modal-import"));

  document.getElementById("jobs-import-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawText = document.getElementById("import-raw-text").value;
    const format = document.getElementById("import-format").value;
    const sourceType = document.getElementById("import-source-type").value.trim() || "manual";
    try {
      const res = await api("/api/jobs/import", {
        method: "POST",
        json: { raw_text: rawText, format, source_type: sourceType },
      });
      closeModal("modal-import");
      document.getElementById("import-raw-text").value = "";
      document.getElementById("filter-stage").value = "NEW";
      showToast(`导入完成：新增 ${res.created}，合并 ${res.merged}，跳过 ${res.skipped}`, "success");
      await Promise.all([loadJobs(), loadSummary()]);
    } catch (err) {
      showToast(`导入失败: ${err.message}`, "error");
    }
  });

  document.getElementById("create-draft-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const resumeVal = document.getElementById("draft-resume-id").value;
    try {
      const res = await api("/api/applications/drafts", {
        method: "POST",
        json: {
          drafts: [{
            job_id: Number(document.getElementById("draft-job-id").value),
            recipient_email: document.getElementById("draft-recipient-email").value.trim(),
            recipient_evidence: document.getElementById("draft-recipient-evidence").value.trim(),
            resume_id: resumeVal ? Number(resumeVal) : null,
            subject: document.getElementById("draft-subject").value.trim(),
            body: document.getElementById("draft-body").value.trim(),
          }],
        },
      });
      if (res.errors && res.errors.length && !res.created_or_updated) {
        showToast(res.errors.join("; "), "error");
        return;
      }
      closeModal("modal-create-draft");
      showToast("邮件草稿已创建", "success");
      await Promise.all([loadApplications(), loadSummary()]);
    } catch (err) {
      showToast(`创建草稿失败: ${err.message}`, "error");
    }
  });

  // View 2
  document.getElementById("filter-app-status").addEventListener("change", loadApplications);
  document.getElementById("apps-select-all").addEventListener("change", (e) => {
    state.selectedAppIds.clear();
    if (e.target.checked) {
      state.applications
        .filter((a) => a.status === "DRAFT" || a.status === "APPROVED" || a.status === "FAILED")
        .forEach((a) => state.selectedAppIds.add(a.id));
    }
    renderApplicationsList();
  });
  document.getElementById("btn-approve-selected").addEventListener("click", approveSelectedApplications);
  document.getElementById("btn-open-send-modal").addEventListener("click", openSendConfirmModal);
  document.getElementById("btn-confirm-send-execute").addEventListener("click", executeBatchSend);
  document.getElementById("btn-refresh-portal").addEventListener("click", loadPortalChecklist);

  // View 3
  document.getElementById("btn-sync-inbox").addEventListener("click", syncInbox);
  document.getElementById("toggle-show-archived").addEventListener("change", (e) => {
    state.showArchivedKanban = e.target.checked;
    renderKanban();
  });

  // View 4
  document.getElementById("resume-upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById("resume-file-input");
    if (!fileInput.files || !fileInput.files.length) {
      showToast("请选择 PDF 文件", "error");
      return;
    }
    const formData = new FormData();
    formData.append("file", fileInput.files[0]);
    formData.append("label", document.getElementById("resume-label-input").value.trim());
    formData.append("tags", document.getElementById("resume-tags-input").value.trim());
    formData.append("is_default", document.getElementById("resume-default-input").checked ? "true" : "false");
    try {
      const res = await api("/api/resumes", { method: "POST", body: formData });
      fileInput.value = "";
      document.getElementById("resume-label-input").value = "";
      document.getElementById("resume-tags-input").value = "";
      document.getElementById("resume-default-input").checked = false;
      if (res.duplicate) {
        showToast("检测到相同内容简历（SHA-256 去重），已返回既有简历", "info");
      } else if (!res.extractable) {
        showToast("简历已上传，但提取文本较少（可能是扫描件）", "info");
      } else {
        showToast("简历上传并解析成功", "success");
      }
      await loadResumes();
    } catch (err) {
      showToast(`上传失败: ${err.message}`, "error");
    }
  });

  document.getElementById("profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    let parsedLinks = {};
    const rawLinks = document.getElementById("prof-links").value.trim();
    if (rawLinks) {
      try {
        parsedLinks = JSON.parse(rawLinks);
      } catch {
        showToast("个人链接必须是合法的 JSON 对象", "error");
        return;
      }
    }
    try {
      await api("/api/profile", {
        method: "PUT",
        json: {
          name: document.getElementById("prof-name").value.trim(),
          phone: document.getElementById("prof-phone").value.trim(),
          email: document.getElementById("prof-email").value.trim(),
          graduation_year: document.getElementById("prof-grad-year").value.trim(),
          school: document.getElementById("prof-school").value.trim(),
          major: document.getElementById("prof-major").value.trim(),
          degree: document.getElementById("prof-degree").value.trim(),
          target_roles: document.getElementById("prof-roles").value.trim(),
          target_cities: document.getElementById("prof-cities").value.trim(),
          links: parsedLinks,
          self_intro: document.getElementById("prof-self-intro").value,
        },
      });
      showToast("个人资料已保存", "success");
      await loadProfile();
    } catch (err) {
      showToast(`保存资料失败: ${err.message}`, "error");
    }
  });

  document.getElementById("email-address-input").addEventListener("input", (e) => {
    detectPresetFromAddress(e.target.value);
  });
  document.getElementById("email-preset-select").addEventListener("change", (e) => {
    applyPresetToForm(e.target.value);
  });

  document.getElementById("email-setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const secretVal = document.getElementById("email-secret-input").value;
    try {
      const setupRes = await api("/api/email/accounts", {
        method: "POST",
        json: {
          address: document.getElementById("email-address-input").value.trim(),
          preset: document.getElementById("email-preset-select").value,
          imap_host: document.getElementById("email-imap-host").value.trim(),
          imap_port: Number(document.getElementById("email-imap-port").value || 993),
          imap_security: document.getElementById("email-imap-security").value,
          smtp_host: document.getElementById("email-smtp-host").value.trim(),
          smtp_port: Number(document.getElementById("email-smtp-port").value || 465),
          smtp_security: document.getElementById("email-smtp-security").value,
          auth_method: document.getElementById("email-auth-method").value,
          backend: document.getElementById("email-backend-select").value,
          secret: secretVal || null,
          is_default: document.getElementById("email-is-default").checked,
        },
      });
      document.getElementById("email-secret-input").value = "";
      const docRes = await api("/api/email/doctor", {
        method: "POST",
        json: { account_id: setupRes.id },
      });
      setBanner(
        "email-doctor-banner",
        `已保存 (${setupRes.credential_backend})。连通性测试: IMAP=${docRes.imap_ok ? "OK" : "FAIL"}, ` +
          `SMTP=${docRes.smtp_ok ? "OK" : "FAIL"} — ${docRes.detail}`,
        docRes.ok ? "success" : "warn"
      );
      await Promise.all([loadEmailAccounts(), loadSummary()]);
    } catch (err) {
      setBanner("email-doctor-banner", `配置失败: ${err.message}`, "danger");
    }
  });

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/settings", {
        method: "PUT",
        json: {
          daily_send_limit: Number(document.getElementById("setting-daily-limit").value),
          send_interval_seconds: Number(document.getElementById("setting-send-interval").value),
        },
      });
      showToast("发送频控设置已保存", "success");
      await loadSummary();
    } catch (err) {
      showToast(`保存设置失败: ${err.message}`, "error");
    }
  });
}

async function init() {
  bindEvents();
  await Promise.all([
    loadSummary(),
    loadResumes(),
    loadProfile(),
    loadEmailPresets(),
    loadJobs(),
  ]);
}

document.addEventListener("DOMContentLoaded", init);
