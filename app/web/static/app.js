const BASE = (document.documentElement.dataset.base || "").replace(/\/$/, "");

async function postJSON(url, body) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data && typeof data.detail === "string") msg = data.detail;
    } catch {}
    throw new Error(msg);
  }
  return resp.json();
}

const MARK_LABELS = {
  is_read: ["✓ 已读", "○ 标为已读"],
  bookmarked: ["★ 已收藏", "☆ 收藏"],
};
function styleMarkBtn(btn, active, activeCls) {
  const labels = MARK_LABELS[btn.dataset.field];
  if (labels) btn.textContent = labels[active ? 0 : 1];
  if (active) {
    btn.dataset.value = "false";
    btn.classList.add(...activeCls);
  } else {
    btn.dataset.value = "true";
    btn.classList.remove(...activeCls);
  }
}

const escHtml = (s) =>
  String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

const inlineMd = (s) => {
  let h = escHtml(s);
  h = h.replace(
    /`([^`\n]+)`/g,
    '<code class="px-1 py-0.5 rounded bg-slate-200/70 text-[13px] font-mono text-rose-600">$1</code>'
  );
  h = h.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  h = h.replace(
    /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener" class="text-brand-600 underline">$1</a>'
  );
  return h;
};

function blockMd(parent, text) {
  const lines = String(text).split(/\n/);
  const flushPara = (buf) => {
    if (!buf.length) return;
    const p = document.createElement("p");
    p.className = "my-1 leading-relaxed";
    p.innerHTML = buf.map(inlineMd).join("<br>");
    parent.appendChild(p);
  };
  let para = [];
  for (let i = 0; i < lines.length; ) {
    const t = lines[i].trim();
    if (!t) {
      flushPara(para);
      para = [];
      i++;
      continue;
    }
    let m = t.match(/^(#{1,4})\s+(.+)$/);
    if (m) {
      flushPara(para);
      para = [];
      const h = document.createElement("div");
      h.className = "font-bold mt-2 mb-1 text-slate-900";
      h.innerHTML = inlineMd(m[2]);
      parent.appendChild(h);
      i++;
      continue;
    }
    m = t.match(/^[-*•]\s+(.+)$/);
    if (m) {
      flushPara(para);
      para = [];
      const ul = document.createElement("ul");
      ul.className = "list-disc pl-5 my-1 leading-relaxed";
      while (i < lines.length) {
        const mm = lines[i].trim().match(/^[-*•]\s+(.+)$/);
        if (!mm) break;
        const li = document.createElement("li");
        li.innerHTML = inlineMd(mm[1]);
        ul.appendChild(li);
        i++;
      }
      parent.appendChild(ul);
      continue;
    }
    m = t.match(/^\d+[.、)]\s+(.+)$/);
    if (m) {
      flushPara(para);
      para = [];
      const ol = document.createElement("ol");
      ol.className = "list-decimal pl-5 my-1 leading-relaxed";
      while (i < lines.length) {
        const mm = lines[i].trim().match(/^\d+[.、)]\s+(.+)$/);
        if (!mm) break;
        const li = document.createElement("li");
        li.innerHTML = inlineMd(mm[1]);
        ol.appendChild(li);
        i++;
      }
      parent.appendChild(ol);
      continue;
    }
    para.push(t);
    i++;
  }
  flushPara(para);
}

document.addEventListener("click", async (e) => {
  const btn = e.target.closest(".mark-btn");
  if (!btn) return;
  const paperId = btn.dataset.paperId;
  const field = btn.dataset.field;
  const value = btn.dataset.value === "true";
  const activeCls = field === "bookmarked" ? ["bg-amber-100", "text-amber-700", "border-amber-300"] : ["bg-emerald-100", "text-emerald-700", "border-emerald-300"];
  btn.disabled = true;
  try {
    const result = await postJSON(`${BASE}/api/papers/${paperId}/mark`, { [field]: value });
    styleMarkBtn(btn, result[field], activeCls);
    document.querySelectorAll(`.mark-btn[data-paper-id="${paperId}"][data-field="${field}"]`).forEach((other) => {
      if (other !== btn) styleMarkBtn(other, result[field], activeCls);
    });
  } catch (err) {
    console.error(err);
  } finally {
    btn.disabled = false;
  }
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-run-sub]");
  if (!btn) return;
  const subId = btn.dataset.runSub;
  btn.disabled = true;
  const original = btn.innerHTML;
  btn.innerHTML = '<span class="spin inline-block">⏳</span> 运行中…';
  try {
    await postJSON(`${BASE}/api/subscriptions/${subId}/run`);
    const poll = setInterval(async () => {
      try {
        const statuses = await (await fetch(`${BASE}/api/status`)).json();
        const st = statuses[subId];
        if (!st || st.state !== "running") {
          clearInterval(poll);
          window.location.reload();
        }
      } catch {
        clearInterval(poll);
        btn.innerHTML = original;
        btn.disabled = false;
      }
    }, 2500);
  } catch (err) {
    alert("启动失败: " + err.message);
    btn.innerHTML = original;
    btn.disabled = false;
  }
});

function syncRatingWidgets(paperId, rating) {
  document.querySelectorAll(`.rating-stars[data-paper-id="${paperId}"]`).forEach((w) => {
    w.dataset.rating = rating;
    w.querySelectorAll("[data-rate]").forEach((s) => {
      const on = Number(s.dataset.rate) <= rating;
      s.textContent = on ? "★" : "☆";
      s.classList.toggle("text-amber-400", on);
      s.classList.toggle("text-slate-300", !on);
    });
  });
}

document.addEventListener("click", async (e) => {
  const star = e.target.closest("[data-rate]");
  if (!star) return;
  const widget = star.closest(".rating-stars");
  if (!widget) return;
  const paperId = widget.dataset.paperId;
  const current = Number(widget.dataset.rating || 0);
  const n = Number(star.dataset.rate);
  const rating = current === n ? 0 : n; // 再点同一颗星 = 清除评级
  syncRatingWidgets(paperId, rating);
  try {
    const result = await postJSON(`${BASE}/api/papers/${paperId}/mark`, { rating });
    syncRatingWidgets(paperId, result.rating);
  } catch (err) {
    console.error(err);
    syncRatingWidgets(paperId, current);
  }
});

document.addEventListener("click", (e) => {
  const del = e.target.closest("[data-confirm]");
  if (del && !confirm(del.dataset.confirm)) e.preventDefault();
});

document.addEventListener("change", (e) => {
  const sel = e.target.closest("[data-goto]");
  if (sel && sel.value) window.location.href = sel.value;
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-trash]");
  if (!btn) return;
  const paperId = btn.dataset.trash;
  const trashed = btn.dataset.mode !== "restore";
  btn.disabled = true;
  try {
    await postJSON(`${BASE}/api/papers/${paperId}/trash`, { trashed });
    btn.closest("article")?.remove();
  } catch (err) {
    console.error(err);
    btn.disabled = false;
  }
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-resum]");
  if (!btn) return;
  const paperId = btn.dataset.resum;
  const orig = btn.textContent;
  const compact = btn.hasAttribute("data-compact"); // 右上角图标按钮只显示状态符号
  btn.disabled = true;
  btn.textContent = compact ? "⏳" : "⏳ 生成中…";
  try {
    const res = await fetch(`${BASE}/api/papers/${paperId}/resummarize`, { method: "POST" });
    if (!res.ok) throw new Error((await res.json()).detail || res.status);
    const data = await res.json();
    const el = document.querySelector(`[data-summary-for="${paperId}"]`);
    if (el) {
      el.textContent = data.summary_zh || "（生成结果为空，请再试一次）";
      el.classList.remove("text-slate-400");
    }
    btn.textContent = compact ? "✓" : "✓ 已更新";
    setTimeout(() => {
      btn.textContent = orig;
      btn.disabled = false;
    }, 1200);
  } catch (err) {
    btn.textContent = orig;
    btn.disabled = false;
    alert("重新生成失败：" + err.message);
  }
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-empty-trash]");
  if (!btn) return;
  if (!confirm(`确定清空回收站？将永久删除 ${btn.dataset.count || "所有"} 篇论文，不可恢复。`)) return;
  btn.disabled = true;
  try {
    await postJSON(`${BASE}/api/trash/empty`, {});
    window.location.reload();
  } catch (err) {
    console.error(err);
    btn.disabled = false;
  }
});

document.addEventListener("click", (e) => {
  const card = e.target.closest("[data-href]");
  if (!card) return;
  if (e.target.closest("a,button,form,input,select,textarea,label")) return;
  window.location.href = card.dataset.href;
});

let readPaperId = null;
let researchPollTimer = null;

function showToast(msg) {
  const t = document.getElementById("read-toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function launchResearch(paperId, question) {
  if (!question) return;
  try {
    const data = await postJSON(`${BASE}/api/research`, {
      paper_id: paperId ? Number(paperId) : null,
      question,
    });
    showToast(`已发起调研任务 #${data.id}，完成后可在顶部「调研」页查看`);
    startResearchBadge();
  } catch (err) {
    showToast("调研任务发起失败：" + err.message);
  }
}

function startResearchBadge() {
  const badge = document.getElementById("read-research");
  if (!badge || !readPaperId) return;
  clearInterval(researchPollTimer);
  const tick = async () => {
    const panel = document.getElementById("read-panel");
    if (!panel || panel.classList.contains("hidden") || !readPaperId) {
      badge.classList.add("hidden");
      return;
    }
    try {
      const res = await fetch(`${BASE}/api/research/tasks?paper_id=${readPaperId}`);
      if (!res.ok) return;
      const data = await res.json();
      const running = (data.tasks || []).filter((t) => t.status === "running");
      if (running.length) {
        badge.textContent = `🔍 调研中 ${running.length}`;
        badge.href = `${BASE}/research/${running[0].id}`;
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
        clearInterval(researchPollTimer);
      }
    } catch {}
  };
  tick();
  researchPollTimer = setInterval(tick, 5000);
}

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-research-del]");
  if (!btn) return;
  e.preventDefault();
  if (!confirm("确定删除该调研任务？简报与来源记录将一并删除；仅由该调研引入的论文会移入回收站。")) return;
  const id = btn.dataset.researchDel;
  btn.disabled = true;
  try {
    const resp = await fetch(`${BASE}/api/research/${id}`, { method: "DELETE" });
    if (!resp.ok) throw new Error(resp.status);
    const stats = await resp.json().catch(() => ({}));
    const parts = [];
    if (stats.trashed) parts.push(`${stats.trashed} 篇来源论文移入回收站`);
    if (stats.untagged) parts.push(`${stats.untagged} 篇仅移除标签`);
    if (btn.hasAttribute("data-redirect")) {
      window.location.href = `${BASE}/research`;
    } else {
      btn.closest(".research-card")?.remove();
      if (parts.length) showToast(`调研已删除：${parts.join("，")}`);
    }
  } catch (err) {
    showToast("删除失败：" + err.message);
    btn.disabled = false;
  }
});

// 首页归档：删除单期报告（论文保留在文献库）
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-report-del]");
  if (!btn) return;
  e.preventDefault();
  if (!confirm("确定删除这期报告？论文本身不受影响，仍保留在文献库。")) return;
  btn.disabled = true;
  try {
    const resp = await fetch(`${BASE}/api/reports/${btn.dataset.reportDel}`, { method: "DELETE" });
    if (!resp.ok) throw new Error(resp.status);
    const section = btn.closest("section");
    btn.closest(".group")?.remove();
    if (section) {
      const left = section.querySelectorAll("[data-report-del]").length;
      const cnt = section.querySelector("h2 span");
      if (cnt) cnt.textContent = `${left} 期`;
      if (!left) section.remove();
    }
    showToast("报告已删除 🗑️");
  } catch (err) {
    showToast("删除失败：" + err.message);
    btn.disabled = false;
  }
});

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-note-del]");
  if (!btn) return;
  e.preventDefault();
  if (!confirm("确定删除这条笔记？")) return;
  const id = btn.dataset.noteDel;
  btn.disabled = true;
  try {
    const resp = await fetch(`${BASE}/api/notes/${id}`, { method: "DELETE" });
    if (!resp.ok) throw new Error(resp.status);
    const card = btn.closest(".note-card");
    card?.remove();
  } catch (err) {
    showToast("删除失败：" + err.message);
    btn.disabled = false;
  }
});

// ✍️ 写笔记弹窗：陪读面板 ✍️ 与笔记页 ✏️ 编辑共用，每篇论文至多一篇手写笔记
const noteEditorCtx = { paperId: null, noteId: null };
// 论文维度的写笔记入口（报告页/文献库卡片按钮）：先拉已有笔记，没有则新建
const openPaperNote = async (paperId, paperTitle) => {
  let noteId = null;
  let content = "";
  try {
    const resp = await fetch(`${BASE}/api/papers/${paperId}/note`);
    if (resp.ok) {
      const data = await resp.json();
      if (data && data.id) { noteId = data.id; content = data.content || ""; }
    }
  } catch { /* 拉取已有笔记失败按新建处理，保存走 POST */ }
  openNoteEditor(paperId, paperTitle, noteId, content);
};
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".note-write-btn");
  if (btn) openPaperNote(btn.dataset.paperId, btn.dataset.title || "");
});
// mermaid 渲染失败会在 body 留下 #d{tempId} 错误占位 div，bfcache 返回（后退）时会露出来
const sweepMermaidTemp = () => {
  document.body?.querySelectorAll(':scope > [id^="dread-mmd"]').forEach((n) => n.remove());
};
window.addEventListener("pageshow", sweepMermaidTemp);
function updateNoteCount() {
  const text = document.getElementById("note-editor-text");
  const count = document.getElementById("note-editor-count");
  if (text && count) count.textContent = `${text.value.length} 字`;
}
function openNoteEditor(paperId, paperTitle, noteId, content) {
  const editor = document.getElementById("note-editor");
  if (!editor) return;
  noteEditorCtx.paperId = paperId ?? null;
  noteEditorCtx.noteId = noteId ?? null;
  const text = document.getElementById("note-editor-text");
  document.getElementById("note-editor-paper").textContent = paperTitle || "";
  text.value = content || "";
  updateNoteCount();
  editor.classList.remove("hidden");
  text.focus();
}
function bindNoteEditor() {
  const editor = document.getElementById("note-editor");
  if (!editor) return;
  const text = document.getElementById("note-editor-text");
  const saveBtn = document.getElementById("note-editor-save");
  const close = () => editor.classList.add("hidden");
  let busy = false;
  text.addEventListener("input", updateNoteCount);
  document.getElementById("note-editor-close")?.addEventListener("click", close);
  document.getElementById("note-editor-cancel")?.addEventListener("click", close);
  editor.addEventListener("mousedown", (e) => { if (e.target === editor) close(); });
  saveBtn?.addEventListener("click", async () => {
    const content = text.value.trim();
    if (!content) { showToast("先写点内容再保存吧"); return; }
    if (busy) return;
    busy = true;
    saveBtn.disabled = true;
    try {
      let resp;
      if (noteEditorCtx.noteId) {
        resp = await fetch(`${BASE}/api/notes/${noteEditorCtx.noteId}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        });
      } else {
        if (!noteEditorCtx.paperId) throw new Error("缺少论文信息");
        resp = await fetch(`${BASE}/api/notes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ paper_id: Number(noteEditorCtx.paperId), content, kind: "manual" }),
        });
        if (resp.ok) noteEditorCtx.noteId = (await resp.json()).id;
      }
      if (!resp.ok) throw new Error(resp.status);
      showToast("笔记已保存 ✍️");
      close();
      // 笔记页内编辑：就地更新卡片内容
      if (noteEditorCtx.noteId) {
        const btn = document.querySelector(`[data-note-edit="${noteEditorCtx.noteId}"]`);
        btn?.closest(".note-card")?.querySelector(".note-content")?.replaceChildren(content);
      }
    } catch (err) {
      showToast("保存失败：" + err.message);
    } finally {
      busy = false;
      saveBtn.disabled = false;
    }
  });
}

// 原文失效后的链接修复：卡片 🔗 按钮弹窗改 url_abs / url_pdf，保存后卡片就地更新
const linkEditorCtx = { paperId: null };
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-link-edit]");
  if (!btn) return;
  const editor = document.getElementById("link-editor");
  if (!editor) return;
  linkEditorCtx.paperId = btn.dataset.paperId;
  document.getElementById("link-editor-paper").textContent = btn.dataset.title || "";
  const absInput = document.getElementById("link-editor-abs");
  const pdfInput = document.getElementById("link-editor-pdf");
  absInput.value = btn.dataset.urlAbs || "";
  pdfInput.value = btn.dataset.urlPdf || "";
  document.getElementById("link-editor-err").classList.add("hidden");
  editor.classList.remove("hidden");
  absInput.focus();
});
function bindLinkEditor() {
  const editor = document.getElementById("link-editor");
  if (!editor) return;
  const absInput = document.getElementById("link-editor-abs");
  const pdfInput = document.getElementById("link-editor-pdf");
  const errEl = document.getElementById("link-editor-err");
  const saveBtn = document.getElementById("link-editor-save");
  const close = () => editor.classList.add("hidden");
  let busy = false;
  document.getElementById("link-editor-close")?.addEventListener("click", close);
  document.getElementById("link-editor-cancel")?.addEventListener("click", close);
  editor.addEventListener("mousedown", (e) => { if (e.target === editor) close(); });
  const refreshCard = (card, urlAbs, urlPdf) => {
    if (!card) return;
    const footer = card.querySelector(".flex.flex-wrap.items-center.gap-2.mt-3.pt-3");
    const label = (u) => (u.includes("arxiv.org") ? "arXiv" : "原文");
    const mkAnchor = (cls, href, text) => {
      const a = document.createElement("a");
      a.href = href;
      a.target = "_blank";
      a.className = `${cls} text-xs px-2.5 py-1 rounded border border-slate-200 hover:bg-slate-50`;
      a.textContent = text;
      return a;
    };
    let absEl = card.querySelector(".card-link-abs");
    let pdfEl = card.querySelector(".card-link-pdf");
    if (urlAbs) {
      if (absEl) { absEl.href = urlAbs; absEl.textContent = `${label(urlAbs)} ↗`; }
      else { absEl = mkAnchor("card-link-abs", urlAbs, `${label(urlAbs)} ↗`); footer?.prepend(absEl); }
    } else absEl?.remove();
    if (urlPdf) {
      if (pdfEl) pdfEl.href = urlPdf;
      else { pdfEl = mkAnchor("card-link-pdf", urlPdf, "PDF ↗"); absEl ? absEl.after(pdfEl) : footer?.prepend(pdfEl); }
    } else pdfEl?.remove();
    const editBtn = card.querySelector("[data-link-edit]");
    if (editBtn) { editBtn.dataset.urlAbs = urlAbs || ""; editBtn.dataset.urlPdf = urlPdf || ""; }
    card.querySelector(".read-btn")?.setAttribute("data-pdf", urlPdf || "");
  };
  saveBtn?.addEventListener("click", async () => {
    if (busy) return;
    const urlAbs = absInput.value.trim();
    const urlPdf = pdfInput.value.trim();
    errEl.classList.add("hidden");
    if (!urlAbs && !urlPdf) { errEl.textContent = "至少填一个链接（留空提交没有意义）"; errEl.classList.remove("hidden"); return; }
    for (const u of [urlAbs, urlPdf].filter(Boolean)) {
      if (!/^https?:\/\//.test(u)) { errEl.textContent = "链接必须以 http:// 或 https:// 开头"; errEl.classList.remove("hidden"); return; }
    }
    busy = true;
    saveBtn.disabled = true;
    try {
      const resp = await fetch(`${BASE}/api/papers/${linkEditorCtx.paperId}/urls`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url_abs: urlAbs, url_pdf: urlPdf }),
      });
      if (!resp.ok) throw new Error(await resp.text().catch(() => resp.status));
      showToast("链接已修复 🔗");
      close();
      refreshCard(document.querySelector(`article[id="paper-${linkEditorCtx.paperId}"]`), urlAbs, urlPdf);
    } catch (err) {
      errEl.textContent = "保存失败：" + err.message.slice(0, 120);
      errEl.classList.remove("hidden");
    } finally {
      busy = false;
      saveBtn.disabled = false;
    }
  });
}


function bindReadPanel() {
  const panel = document.getElementById("read-panel");
  if (!panel) return;
  const msgsEl = document.getElementById("read-messages");
  const input = document.getElementById("read-input");
  const sendBtn = document.getElementById("read-send");
  const titleEl = document.getElementById("read-title");
  const sessionSel = document.getElementById("read-sessions");
  const newBtn = document.getElementById("read-new");
  const quickEl = document.getElementById("read-quick");
  const WELCOME =
    "你好！我来陪你精读这篇论文。可以问我：核心思想是什么、方法具体怎么实现、实验结论如何、" +
    "和已有工作的区别、某个术语的含义，或者让我用更通俗的方式解释某一段。";
  const QUICK_PROMPTS = [
    ["📝 总结内容", "帮我总结一下这篇文章的内容"],
    ["💡 核心创新", "这篇文章的核心创新点是什么？和已有工作的区别在哪里？"],
    ["🧩 方法拆解", "论文的方法具体是怎么实现的？请分步骤讲清楚"],
    ["📊 实验结论", "实验结果如何？支撑了论文的哪些结论？有什么局限性？"],
    ["🗺️ 文章结构", "帮我梳理这篇文章的结构，各章节分别在讲什么"],
    ["📐 画结构图", "请用 Mermaid 流程图画出这篇论文的模型结构和整体流程（数据如何流动、各模块如何连接），节点标签用简短中文，图后配一段简短说明。"],
    ["🧠 全文思维导图", "请用 Mermaid mindmap 画出这篇论文的整体结构：核心问题、方法的各组成部分、实验与结论，节点用简短中文。"],
    ["🌱 新手入门", "我是这个方向的新手，读这篇论文前需要先了解哪些背景知识？"],
  ];
  let paperId = null;
  let paperTitle = "AI 陪读";
  let sessionId = null;
  let history = [];
  let busy = false;
  let showThinking = localStorage.getItem("aprShowThinking") !== "0";
  const thinkToggle = document.getElementById("read-think-toggle");
  const applyThinkToggle = () => {
    if (!thinkToggle) return;
    thinkToggle.classList.toggle("off", !showThinking);
    thinkToggle.title = showThinking ? "折叠思考过程" : "展开思考过程";
    // 只切换已有思考框的折叠态，不能 render() 重画，否则流式生成中的直播元素会被清掉
    msgsEl.querySelectorAll("details.think-box").forEach((d) => { d.open = showThinking; });
  };
  applyThinkToggle();
  thinkToggle?.addEventListener("click", () => {
    showThinking = !showThinking;
    localStorage.setItem("aprShowThinking", showThinking ? "1" : "0");
    applyThinkToggle();
  });

  // 原文 PDF 分屏：pdf.js 自渲染（跨域 iframe 无法程序化搜索定位），左侧对话右侧 PDF，分割线可拖拽
  const pdfToggle = document.getElementById("read-pdf-toggle");
  const pdfSide = document.getElementById("read-pdf-side");
  const pdfDivider = document.getElementById("read-divider");
  const pdfView = document.getElementById("read-pdf-view");
  const pdfLink = document.getElementById("read-pdf-link");
  const pdfCloseBtn = document.getElementById("read-pdf-close");
  const pdfStatus = document.getElementById("read-pdf-status");
  const pdfNav = document.getElementById("read-pdf-nav");
  const pdfPos = document.getElementById("read-pdf-pos");
  const splitHost = document.getElementById("read-split");
  let currentPdfUrl = "";
  let splitOpen = false;

  let pdfjsLibP = null;
  const loadPdfjs = () => {
    if (!pdfjsLibP)
      pdfjsLibP = (async () => {
        const lib = await import(`${BASE}/static/vendor/pdf.min.mjs`);
        lib.GlobalWorkerOptions.workerSrc = `${BASE}/static/vendor/pdf.worker.min.mjs`;
        globalThis.pdfjsLib = lib; // 官方 viewer 组件从全局取主库，避免加载两份
        const web = await import(`${BASE}/static/vendor/pdf_viewer.mjs`);
        return { lib, web };
      })();
    return pdfjsLibP;
  };

  // 一页的文本 item 拼成可搜索串：小写 + 折叠空白 + 连字符换行合并；map[i] = 第 i 个字符所属 item 序号
  const buildPageText = (items) => {
    let norm = "";
    const map = [];
    const starts = [];
    items.forEach((it, idx) => {
      const str = it.str || "";
      if (/[-‐]$/.test(norm) && /^[a-z]/.test(str)) {
        norm = norm.slice(0, -1);
        map.pop();
      }
      starts[idx] = norm.length;
      for (const ch of str) {
        if (/\s/.test(ch)) {
          if (!norm.endsWith(" ")) { norm += " "; map.push(idx); }
        } else { norm += ch.toLowerCase(); map.push(idx); }
      }
      if (!norm.endsWith(" ")) { norm += " "; map.push(idx); }
    });
    return { norm, map, starts };
  };
  const normQuery = (q) => q.toLowerCase().replace(/\s+/g, " ").trim();

  // 官方 PDFViewer：文本层原生支持选中/复制，懒渲染与 HiDPI 内置；搜索索引与高亮仍自管
  const pdfViewer = {
    lib: null, web: null, view: null, eventBus: null, linkService: null,
    doc: null, task: null, pages: [], matches: [], matchIdx: -1, gen: 0, readyP: null,
    async load(pid) {
      const gen = ++this.gen;
      this.task?.destroy?.();
      this.doc?.destroy?.();
      this.doc = null; this.task = null;
      this.pages = []; this.matches = []; this.matchIdx = -1;
      this.clearHl(); updatePdfNav();
      pdfStatus.textContent = "加载中…";
      this.readyP = (async () => {
        try {
          const { lib, web } = await loadPdfjs();
          if (gen !== this.gen) return;
          this.lib = lib; this.web = web;
          if (!this.view) {
            const holder = document.createElement("div");
            holder.className = "pdfViewer";
            pdfView.appendChild(holder);
            this.eventBus = new web.EventBus();
            this.linkService = new web.PDFLinkService({ eventBus: this.eventBus });
            this.linkService.externalLinkTarget = web.LinkTarget.BLANK;
            this.view = new web.PDFViewer({
              container: pdfView,
              viewer: holder,
              eventBus: this.eventBus,
              linkService: this.linkService,
              removePageBorders: true,
            });
            this.linkService.setViewer(this.view);
            this.eventBus.on("pagerendered", (evt) => this.redrawHl(evt.source.pageNumber));
          }
          const task = lib.getDocument({ url: `${BASE}/api/papers/${pid}/pdf` });
          this.task = task;
          const doc = await task.promise;
          if (gen !== this.gen) { doc.destroy(); return; }
          this.doc = doc;
          this.linkService.setDocument(doc);
          this.view.setDocument(doc);
          await new Promise((resolve) => {
            const h = () => { this.eventBus.off("pagesinit", h); resolve(); };
            this.eventBus.on("pagesinit", h);
          });
          if (gen !== this.gen) return;
          this.view.currentScaleValue = "page-width";
          const n = doc.numPages;
          for (let i = 1; i <= n; i++) {
            if (gen !== this.gen) return;
            const page = await doc.getPage(i);
            const vp1 = page.getViewport({ scale: 1 });
            const tc = await page.getTextContent();
            const built = buildPageText(tc.items || []);
            this.pages.push({ num: i, vp1, items: tc.items || [], norm: built.norm, map: built.map, starts: built.starts });
          }
          if (gen !== this.gen) return;
          pdfStatus.textContent = `${n} 页`;
        } catch (err) {
          if (gen !== this.gen) return;
          pdfStatus.textContent = "加载失败";
          showToast("PDF 加载失败：" + (err?.message || err));
        }
      })();
      return this.readyP;
    },
    unload() {
      this.gen++;
      this.task?.destroy?.();
      this.task = null;
      this.linkService?.setDocument(null);
      this.view?.setDocument(null);
      this.doc?.destroy?.();
      this.doc = null;
      this.pages = []; this.matches = []; this.matchIdx = -1;
      pdfStatus.textContent = "";
      this.clearHl(); updatePdfNav();
    },
    whenReady() { return this.readyP || Promise.resolve(); },
    pageView(p) { return this.view?.getPageView?.(p.num - 1) || null; },
    relayout() {
      if (!this.view || !this.doc) return;
      this.view.currentScaleValue = "page-width"; // 按分屏宽度重算
      this.view.update();
      if (this.matches[this.matchIdx]) this.gotoMatch(this.matchIdx, true);
    },
    clearHl() { pdfView.querySelectorAll(".pdf-hl").forEach((d) => d.remove()); },
    // 页面重渲染（缩放/滚动）后，把当前命中的高亮画回该页
    redrawHl(pageNumber) {
      const m = this.matches[this.matchIdx];
      if (!m || m.p.num !== pageNumber) return;
      const pv = this.pageView(m.p);
      if (!pv?.div) return;
      pv.div.querySelectorAll(".pdf-hl").forEach((d) => d.remove());
      this.rectsFor(m.p, m.start, m.end).forEach((d) => pv.div.appendChild(d));
    },
    // 命中区间 → 文本 item 的近似高亮矩形（比例映射宽度，够定位用）
    rectsFor(p, s, e) {
      const rects = [];
      const pv = this.pageView(p);
      const scale = pv?.scale || 1;
      let i = s;
      while (i < e && rects.length < 80) {
        const idx = p.map[i];
        let j = i + 1;
        while (j < e && p.map[j] === idx) j++;
        const it = p.items[idx];
        if (it && /\S/.test(it.str || "")) {
          const len = (it.str || "").length || 1;
          const cs = Math.max(0, Math.min(len, i - p.starts[idx]));
          const ce = Math.max(cs + 1, Math.min(len, j - p.starts[idx]));
          const tx = this.lib.Util.transform(p.vp1.transform, it.transform);
          const fh = Math.hypot(tx[2], tx[3]) || 10;
          const left = tx[4] * scale;
          const top = (tx[5] - fh) * scale;
          const wFull = (it.width || 0) * scale;
          const x0 = left + (wFull * cs) / len;
          const x1 = left + (wFull * ce) / len;
          const div = document.createElement("div");
          div.className = "pdf-hl";
          div.style.cssText =
            `position:absolute;left:${x0.toFixed(1)}px;top:${top.toFixed(1)}px;` +
            `width:${Math.max(6, x1 - x0).toFixed(1)}px;height:${(fh * scale * 1.25).toFixed(1)}px;` +
            "background:rgba(250,204,21,.45);border-radius:2px;pointer-events:none;";
          div.dataset.top = String(top);
          rects.push(div);
        }
        i = j;
      }
      return rects;
    },
    search(queries) {
      this.clearHl();
      this.matches = []; this.matchIdx = -1;
      updatePdfNav();
      const cands = [];
      for (const q of queries) {
        const nq = normQuery(q);
        if (nq.length >= 3 && !cands.includes(nq)) cands.push(nq);
      }
      cands.sort((a, b) => b.length - a.length);
      for (const q of cands) {
        for (const p of this.pages) {
          if (!p.norm) continue;
          let i = p.norm.indexOf(q);
          while (i !== -1) {
            this.matches.push({ p, start: i, end: i + q.length });
            i = p.norm.indexOf(q, i + q.length);
          }
        }
        if (this.matches.length) break; // 短语从长到短，最长命中即采用
      }
      if (!this.matches.length) {
        // 兜底：token 聚类，找 tokens 出现最密集的位置
        const STOP = new Set("the a an of and or in to for with on by is are was were be been we our this that from as at it its not can".split(" "));
        const tokens = [];
        for (const q of cands)
          for (const t of q.split(/[^a-z0-9.\-]+/))
            if (t.length >= 2 && !STOP.has(t) && !tokens.includes(t)) tokens.push(t);
        tokens.length = Math.min(tokens.length, 12);
        if (tokens.length >= 2) {
          let best = null;
          for (const p of this.pages) {
            if (!p.norm) continue;
            const positions = new Map();
            for (const t of tokens) {
              const arr = [];
              let i = p.norm.indexOf(t);
              while (i !== -1) { arr.push(i); i = p.norm.indexOf(t, i + t.length); }
              if (arr.length) positions.set(t, arr);
            }
            if (positions.size < 2) continue;
            const [rareT, rareArr] = [...positions.entries()].sort((a, b) => a[1].length - b[1].length)[0];
            for (const c of rareArr) {
              let hit = 0;
              for (const arr of positions.values()) if (arr.some((x) => x >= c - 250 && x <= c + 250)) hit++;
              const score = hit / tokens.length;
              if (!best || score > best.score) best = { p, start: c, end: c + rareT.length, score };
            }
          }
          if (best && best.score >= 0.5) this.matches.push(best);
        }
      }
      if (!this.matches.length) return 0;
      this.matches.sort((a, b) => a.p.num - b.p.num || a.start - b.start);
      this.gotoMatch(0, true);
      return this.matches.length;
    },
    gotoMatch(i, instant = false) {
      const m = this.matches[i];
      if (!m) return;
      this.matchIdx = i;
      updatePdfNav();
      const pv = this.pageView(m.p);
      if (!pv?.div) return;
      this.clearHl();
      const rects = this.rectsFor(m.p, m.start, m.end);
      rects.forEach((d) => pv.div.appendChild(d));
      const top = rects[0] ? Number(rects[0].dataset.top) : 0;
      pdfView.scrollTo({ top: Math.max(0, pv.div.offsetTop + top - pdfView.clientHeight * 0.35), behavior: instant ? "auto" : "smooth" });
    },
  };
  // ctrl/cmd + 滚轮缩放（触控板双指捏合同样走 ctrl+wheel）
  pdfView?.addEventListener("wheel", (e) => {
    if (!(e.ctrlKey || e.metaKey) || !pdfViewer.view) return;
    e.preventDefault();
    const cur = pdfViewer.view.currentScale || 1;
    pdfViewer.view.currentScale = Math.min(4, Math.max(0.5, cur * (e.deltaY < 0 ? 1.1 : 1 / 1.1)));
  }, { passive: false });

  const updatePdfNav = () => {
    const n = pdfViewer.matches.length;
    pdfNav?.classList.toggle("hidden", !n);
    pdfNav?.classList.toggle("flex", !!n);
    if (n) pdfPos.textContent = `${pdfViewer.matchIdx + 1}/${n}`;
  };
  document.getElementById("read-pdf-prev")?.addEventListener("click", () => {
    const n = pdfViewer.matches.length;
    if (n) pdfViewer.gotoMatch((pdfViewer.matchIdx - 1 + n) % n);
  });
  document.getElementById("read-pdf-next")?.addEventListener("click", () => {
    const n = pdfViewer.matches.length;
    if (n) pdfViewer.gotoMatch((pdfViewer.matchIdx + 1) % n);
  });

  const applySplit = () => {
    pdfSide.classList.toggle("hidden", !splitOpen);
    pdfSide.classList.toggle("flex", splitOpen);
    pdfDivider.classList.toggle("hidden", !splitOpen);
    pdfToggle?.classList.toggle("off", !splitOpen);
  };
  const refreshSplit = () => {
    const pct = Number(localStorage.getItem("aprPdfSplitPct")) || 55;
    pdfSide.style.flex = `0 0 ${pct}%`;
    pdfLink.href = currentPdfUrl;
    splitOpen = true;
    applySplit();
    if (paperId) pdfViewer.load(paperId);
  };
  const closeSplit = () => {
    splitOpen = false;
    pdfViewer.unload();
    applySplit();
  };
  pdfToggle?.addEventListener("click", () => (splitOpen ? closeSplit() : refreshSplit()));
  pdfCloseBtn?.addEventListener("click", closeSplit);
  let dragging = false;
  // 拖拽结束依赖三重保障：setPointerCapture（窗外松手仍送达 pointerup）、e.buttons 兜底（错过
  // pointerup 时，下一次移动发现左键已松开立即结束）、window blur。否则 dragging 卡死、光标一动分屏跟着动
  const endDrag = () => {
    if (!dragging) return;
    dragging = false;
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    const m = /([\d.]+)%/.exec(pdfSide.style.flexBasis || "");
    if (m) localStorage.setItem("aprPdfSplitPct", m[1]);
    pdfViewer.relayout();
  };
  pdfDivider?.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    dragging = true;
    e.preventDefault();
    try { pdfDivider.setPointerCapture(e.pointerId); } catch {}
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  });
  document.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    if (!(e.buttons & 1)) { endDrag(); return; }
    const host = splitHost.getBoundingClientRect();
    const pct = Math.min(75, Math.max(25, ((host.right - e.clientX) / host.width) * 100));
    pdfSide.style.flex = `0 0 ${pct}%`;
  });
  document.addEventListener("pointerup", endDrag);
  document.addEventListener("pointercancel", endDrag);
  window.addEventListener("blur", endDrag);

  let locating = false;
  // 划词→原文定位：不再跳 PDF，改为以聊天回答的形式给出原文对应段落
  const locateAsAnswer = async (text) => {
    if (locating) return;
    locating = true;
    const userMsg = { role: "user", content: `📄 原文定位：\n${text}` };
    const replyMsg = { role: "assistant", content: "正在全文 AI 对齐定位（约 10-30 秒）…" };
    history.push(userMsg, replyMsg);
    render(history);
    try {
      const resp = await fetch(`${BASE}/api/papers/${paperId}/locate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ q: text }),
      });
      if (resp.status === 404) throw new Error("论文没有 PDF，无法读取原文");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const quotes = (await resp.json()).quotes || [];
      replyMsg.content = quotes.length
        ? `在原文中找到 ${quotes.length} 处对应内容：\n${quotes.map((q, i) => `\n**${i + 1}.** ${q}`).join("")}`
        : "在原文中没有找到与这段内容对应的文字。这段可能来自 AI 的概括改写，或对应原文中的图表/公式。";
    } catch (err) {
      replyMsg.content = `定位失败：${err.message}`;
    }
    render(history);
    // 与普通回答一致：写入会话持久化
    try {
      const resp = await fetch(`${BASE}/api/papers/${paperId}/chat/append`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, messages: [userMsg, replyMsg] }),
      });
      if (resp.ok) {
        const d = await resp.json();
        sessionId = d.session_id;
        history = d.messages || history;
        fillSessions(d.sessions || []);
        render(history);
      }
    } catch { /* 持久化失败不影响本次展示 */ }
    locating = false;
  };

  const DIAGRAM_BASE =
    "请用 Mermaid 图画出这篇论文相关的内容，按需求选最合适的图类型"
    "（结构/流程用 flowchart、交互顺序用 sequenceDiagram、结构梳理用 mindmap、"
    "组件依赖用 classDiagram、状态流转用 stateDiagram-v2、发展脉络用 timeline、"
    "占比用 pie、方法对比用 quadrantChart、数值对比用 xychart-beta），"
    "节点标签用简短中文，语法严格合法（节点 id 用英文；标签内避免括号；"
    "stateDiagram 的标签内禁止出现连字符 -，可用 · 或空格分隔），图后配一段简短说明。";

  let mermaidSeq = 0;
  let mermaidChain = Promise.resolve(); // 串行渲染：mermaid 并发 render 会因临时元素竞争互踩
  // LLM 生成的图代码常见语法坑自动修补：stateDiagram 标签内的 - 会被解析器当成语法符号
  const repairMermaid = (code) => {
    let c = code;
    if (/^\s*stateDiagram/i.test(c)) {
      c = c.replace(/\[([^\]\n]*)\]/g, (m, inner) => (inner.includes("-") ? `[${inner.replace(/-/g, "·")}]` : m));
    }
    // flowchart 未加引号的 [..] 标签里出现英文圆括号会截断标签
    c = c.replace(/\[([^\]\n]*)\]/g, (m, inner) =>
      /[()]/.test(inner) ? `[${inner.replace(/\(/g, "（").replace(/\)/g, "）")}]` : m,
    );
    return c;
  };
  const renderMermaidSvg = async (code) => {
    mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "loose" });
    const { svg } = await mermaid.render(`read-mmd-${++mermaidSeq}`, code);
    return svg;
  };
  const drawMermaid = (holder) => {
    const code = (holder.dataset.mmd || "").trim();
    if (!code) return Promise.resolve();
    if (typeof mermaid === "undefined" || !mermaid.render) {
      holder.textContent = code;
      return Promise.resolve();
    }
    const run = async () => {
      let svg = null;
      let err = null;
      try {
        svg = await renderMermaidSvg(code);
      } catch (e1) {
        const fixed = repairMermaid(code);
        if (fixed !== code) {
          try { svg = await renderMermaidSvg(fixed); } catch (e2) { err = e2; }
        } else {
          err = e1;
        }
      } finally {
        sweepMermaidTemp();
      }
      if (!holder.isConnected) return;
      if (svg) {
        holder.innerHTML = svg;
        return;
      }
      holder.innerHTML = "";
      holder.className = "my-2 bg-rose-50 border border-rose-100 rounded-lg p-3 text-left";
      const d = document.createElement("details");
      d.className = "text-xs text-slate-400";
      const s = document.createElement("summary");
      s.textContent = "图表渲染失败，点开查看原因与源码";
      const errMsg = document.createElement("div");
      errMsg.className = "mt-1 text-rose-400 whitespace-pre-wrap";
      errMsg.textContent = String(err && (err.str || err.message || err)).slice(0, 300);
      const pre = document.createElement("pre");
      pre.className = "whitespace-pre-wrap mt-1";
      pre.textContent = code;
      d.appendChild(s);
      d.appendChild(errMsg);
      d.appendChild(pre);
      holder.appendChild(d);
    };
    mermaidChain = mermaidChain.then(run, run);
    return mermaidChain;
  };

  const appendMsg = (parent, m, withTools) => {
    if (m.role === "user") {
      const div = document.createElement("div");
      div.className = "ml-16 bg-brand-600 text-white rounded-xl rounded-tr-sm px-3.5 py-2";
      div.style.whiteSpace = "pre-wrap";
      div.textContent = m.content;
      parent.appendChild(div);
      return;
    }
    if (m.thinking) {
      const thinkWrap = document.createElement("div");
      thinkWrap.className = "mr-16";
      const det = document.createElement("details");
      det.className = "think-box";
      det.open = showThinking;
      const s = document.createElement("summary");
      s.textContent = "💭 思考过程";
      const body = document.createElement("div");
      body.className = "text-xs text-slate-400 whitespace-pre-wrap leading-relaxed";
      body.textContent = m.thinking;
      det.appendChild(s);
      det.appendChild(body);
      thinkWrap.appendChild(det);
      parent.appendChild(thinkWrap);
    }
    const bubble = document.createElement("div");
    bubble.className = "bg-slate-100 text-slate-800 rounded-xl rounded-tl-sm px-3.5 py-2";
    const parts = String(m.content || "").split(/```mermaid\s*\n([\s\S]*?)```/g);
    for (let i = 0; i < parts.length; i++) {
      if (i % 2 === 0) {
        if (!parts[i]) continue;
        const t = document.createElement("div");
        blockMd(t, parts[i]);
        bubble.appendChild(t);
      } else {
        const holder = document.createElement("div");
        holder.className = "mermaid-box my-2 bg-white border border-slate-200 rounded-lg p-3 overflow-x-auto text-center text-slate-400 text-xs";
        holder.dataset.mmd = parts[i];
        holder.textContent = "🎨 绘制图表…";
        bubble.appendChild(holder);
      }
    }
    if (!withTools) {
      parent.appendChild(bubble);
      return;
    }
    const wrap = document.createElement("div");
    wrap.className = "mr-16 relative group";
    const btn = document.createElement("button");
    btn.className =
      "absolute -right-2 -top-2 hidden group-hover:flex items-center justify-center text-xs text-slate-400 hover:text-brand-600 bg-white border border-slate-200 rounded-full w-6 h-6";
    btn.title = "针对这条回复发起外部调研";
    btn.textContent = "🔍";
    btn.addEventListener("click", () => {
      const text = (m.content || "")
        .replace(/```mermaid[\s\S]*?```/g, "")
        .trim()
        .slice(0, 300);
      if (text) launchResearch(paperId, text);
    });
    wrap.appendChild(bubble);
    wrap.appendChild(btn);
    parent.appendChild(wrap);
  };

  const render = (list) => {
    msgsEl.innerHTML = "";
    (list || []).forEach((m) => appendMsg(msgsEl, m, true));
    msgsEl.querySelectorAll("[data-mmd]").forEach(drawMermaid);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  };

  const delSessBtn = document.getElementById("read-del-session");
  const fillSessions = (sessions) => {
    sessionSel.innerHTML = "";
    if (!sessions || !sessions.length) {
      sessionSel.classList.add("hidden");
      delSessBtn?.classList.add("hidden");
      return;
    }
    sessions.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = `${(s.updated_at || "").slice(5, 16)} · ${s.count}条 · ${s.preview}`;
      sessionSel.appendChild(opt);
    });
    sessionSel.classList.remove("hidden");
    const hasActive = sessionId != null && sessions.some((s) => s.id === sessionId);
    sessionSel.value = hasActive ? String(sessionId) : "";
    delSessBtn?.classList.toggle("hidden", !hasActive);
  };

  const open = async (id, t, pdfUrl) => {
    paperId = id;
    readPaperId = id;
    paperTitle = t || "AI 陪读";
    titleEl.textContent = "💬 " + paperTitle;
    currentPdfUrl = pdfUrl || "";
    pdfToggle?.classList.toggle("hidden", !currentPdfUrl);
    if (splitOpen) (currentPdfUrl ? refreshSplit : closeSplit)();
    panel.classList.remove("hidden");
    sessionId = null;
    history = [];
    fillSessions([]);
    render([{ role: "assistant", content: "加载对话记录…" }]);
    try {
      const res = await fetch(`${BASE}/api/papers/${id}/chat`);
      if (!res.ok) throw new Error(res.status);
      const data = await res.json();
      sessionId = data.session_id;
      history = data.messages || [];
      fillSessions(data.sessions || []);
    } catch {
      history = [];
    }
    render(history.length ? history : [{ role: "assistant", content: WELCOME }]);
    startResearchBadge();
    input.focus();
  };

  const switchSession = async () => {
    const v = sessionSel.value;
    if (!v || !paperId) return;
    sessionId = Number(v);
    history = [];
    render([{ role: "assistant", content: "加载对话记录…" }]);
    try {
      const res = await fetch(`${BASE}/api/papers/${paperId}/chat?session_id=${v}`);
      if (!res.ok) throw new Error(res.status);
      history = (await res.json()).messages || [];
    } catch {
      history = [];
    }
    render(history.length ? history : [{ role: "assistant", content: "这个会话是空的，问点什么吧。" }]);
  };

  const send = async () => {
    const q = input.value.trim();
    if (!q || !paperId || busy) return;
    if (q.startsWith("/调研")) {
      const question = q.replace(/^\/调研[:：]?\s*/, "").trim();
      if (!question) {
        showToast("用法：/调研 你的问题");
        return;
      }
      input.value = "";
      hideCmds();
      await launchResearch(paperId, question);
      return;
    }
    let question = q;
    if (q.startsWith("/图示")) {
      const desc = q.replace(/^\/图示[:：]?\s*/, "").trim();
      question = desc ? `${DIAGRAM_BASE}\n按以下要求绘制：${desc}` : DIAGRAM_BASE;
    }
    busy = true;
    sendBtn.disabled = true;
    input.value = "";
    input.style.height = "";
    hideCmds();
    history.push({ role: "user", content: q });
    render(history);

    // 直播元素：思考折叠框 + 纯文本正文气泡（完成后整体重渲染为 Markdown）
    const liveWrap = document.createElement("div");
    liveWrap.className = "mr-16";
    const thinkDet = document.createElement("details");
    thinkDet.className = "think-box is-waiting";
    thinkDet.open = showThinking;
    const thinkSum = document.createElement("summary");
    thinkSum.textContent = "💭 思考中…";
    const thinkBody = document.createElement("div");
    thinkBody.className = "text-xs text-slate-400 whitespace-pre-wrap leading-relaxed";
    thinkDet.appendChild(thinkSum);
    thinkDet.appendChild(thinkBody);
    const liveBubble = document.createElement("div");
    liveBubble.className =
      "bg-slate-100 text-slate-800 rounded-xl rounded-tl-sm px-3.5 py-2 whitespace-pre-wrap";
    liveWrap.appendChild(thinkDet);
    liveWrap.appendChild(liveBubble);
    liveBubble.classList.add("hidden");
    msgsEl.appendChild(liveWrap);
    msgsEl.scrollTop = msgsEl.scrollHeight;

    const scrollBottom = () => {
      msgsEl.scrollTop = msgsEl.scrollHeight;
    };
    let contentStarted = false;
    let gotThinking = false;
    let streamErr = null;
    let finished = false;
    try {
      const res = await fetch(`${BASE}/api/papers/${paperId}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, session_id: sessionId }),
      });
      if (!res.ok) throw new Error((await res.json()).detail || res.status);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done: rDone } = await reader.read();
        if (rDone) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const frame = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          if (!frame.startsWith("data: ")) continue;
          let ev;
          try {
            ev = JSON.parse(frame.slice(6));
          } catch {
            continue;
          }
          if (ev.type === "thinking") {
            gotThinking = true;
            thinkBody.textContent += ev.delta;
            scrollBottom();
          } else if (ev.type === "content") {
            liveBubble.classList.remove("hidden");
            if (!contentStarted) {
              contentStarted = true;
              thinkDet.classList.remove("is-waiting");
              thinkDet.open = false;
              thinkSum.textContent = "💭 思考过程";
              if (!gotThinking) thinkDet.classList.add("hidden");
            }
            liveBubble.textContent += ev.delta;
            scrollBottom();
          } else if (ev.type === "done") {
            finished = true;
            sessionId = ev.session_id;
            history = ev.messages || history;
            fillSessions(ev.sessions || []);
          } else if (ev.type === "error") {
            streamErr = ev.detail || "LLM failed";
          }
        }
      }
      if (!finished) throw new Error(streamErr || "流式响应中断");
    } catch (err) {
      liveWrap.remove();
      // 回退到非流式接口
      try {
        const res = await fetch(`${BASE}/api/papers/${paperId}/chat`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question, session_id: sessionId }),
        });
        if (!res.ok) throw new Error((await res.json()).detail || res.status);
        const data = await res.json();
        sessionId = data.session_id;
        history = data.messages || history;
        fillSessions(data.sessions || []);
      } catch (err2) {
        history.pop();
        alert("发送失败：" + err2.message);
      }
    } finally {
      render(history);
      busy = false;
      sendBtn.disabled = false;
      input.focus();
    }
  };

  panel.addEventListener("click", (e) => {
    if (e.target.closest("[data-read-close]")) panel.classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || panel.classList.contains("hidden")) return;
    const noteEd = document.getElementById("note-editor");
    if (noteEd && !noteEd.classList.contains("hidden")) { noteEd.classList.add("hidden"); return; }
    document.getElementById("sel-actions")?.classList.add("hidden");
    panel.classList.add("hidden");
  });
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".read-btn");
    if (btn) open(btn.dataset.paperId, btn.dataset.title, btn.dataset.pdf);
  });
  delSessBtn?.addEventListener("click", async () => {
    if (!sessionId || !paperId) return;
    const opt = sessionSel.options[sessionSel.selectedIndex];
    if (!confirm(`确定删除当前会话吗？\n${opt ? opt.textContent : ""}\n删除后不可恢复。`)) return;
    try {
      const resp = await fetch(`${BASE}/api/papers/${paperId}/chat/${sessionId}`, { method: "DELETE" });
      if (!resp.ok) throw new Error(resp.status);
      const sessions = (await resp.json()).sessions || [];
      if (sessions.length) {
        sessionId = sessions[0].id;
        render([{ role: "assistant", content: "加载对话记录…" }]);
        try {
          const res = await fetch(`${BASE}/api/papers/${paperId}/chat?session_id=${sessionId}`);
          history = res.ok ? (await res.json()).messages || [] : [];
        } catch {
          history = [];
        }
        fillSessions(sessions);
        render(history.length ? history : [{ role: "assistant", content: "这个会话是空的，问点什么吧。" }]);
      } else {
        sessionId = null;
        history = [];
        fillSessions([]);
        render([{ role: "assistant", content: WELCOME }]);
      }
    } catch (err) {
      showToast("删除会话失败：" + err.message);
    }
  });
  const exportBtn = document.getElementById("read-export");
  exportBtn?.addEventListener("click", async () => {
    const msgs = history.filter((m) => m.content && m.content !== WELCOME && m.content !== "思考中…");
    if (!msgs.length) {
      showToast("当前会话还没有可导出的内容");
      return;
    }
    const root = document.createElement("div");
    root.id = "print-root";
    const head = document.createElement("div");
    head.className = "print-head";
    const h1 = document.createElement("h1");
    h1.textContent = paperTitle;
    const meta = document.createElement("div");
    meta.className = "print-meta";
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    meta.textContent =
      `AI 陪读记录 · ${msgs.length} 条消息 · 导出于 ${now.getFullYear()}-${pad(now.getMonth() + 1)}-` +
      `${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
    head.appendChild(h1);
    head.appendChild(meta);
    root.appendChild(head);
    const body = document.createElement("div");
    msgs.forEach((m) => appendMsg(body, m, false));
    root.appendChild(body);
    document.body.appendChild(root);
    await Promise.all(Array.from(root.querySelectorAll("[data-mmd]")).map(drawMermaid));
    const prevTitle = document.title;
    document.title = `陪读记录 - ${paperTitle}`;
    const cleanup = () => {
      window.removeEventListener("afterprint", cleanup);
      root.remove();
      document.title = prevTitle;
    };
    window.addEventListener("afterprint", cleanup);
    window.print();
    setTimeout(cleanup, 60000); // afterprint 未触发时的兜底
  });
  newBtn.addEventListener("click", () => {
    sessionId = null;
    history = [];
    sessionSel.selectedIndex = -1;
    delSessBtn?.classList.add("hidden");
    render([{ role: "assistant", content: WELCOME }]);
    input.focus();
  });
  if (quickEl) {
    QUICK_PROMPTS.forEach(([label, q]) => {
      const b = document.createElement("button");
      b.className =
        "text-xs px-2 py-1 rounded-full border border-slate-200 text-slate-500 hover:border-brand-200 hover:bg-brand-50 hover:text-brand-600";
      b.textContent = label;
      b.addEventListener("click", () => {
        if (busy || !paperId) return;
        input.value = q;
        send();
      });
      quickEl.appendChild(b);
    });
  }
  const selBox = document.getElementById("sel-actions");
  if (selBox) {
    const researchBtn = document.getElementById("sel-research");
    const noteBtn = document.getElementById("sel-note");
    const locateBtn = document.getElementById("sel-locate");
    const hideSel = () => selBox.classList.add("hidden");
    const showSel = () => {
      if (panel.classList.contains("hidden")) return hideSel();
      const sel = window.getSelection();
      const text = sel ? sel.toString().trim() : "";
      if (!text || text.length < 2 || !sel.rangeCount || sel.isCollapsed) return hideSel();
      const node = sel.getRangeAt(0).commonAncestorContainer;
      const el = node.nodeType === 1 ? node : node.parentElement;
      if (!el || !msgsEl.contains(el)) return hideSel();
      const rect = sel.getRangeAt(0).getBoundingClientRect();
      if (!rect || (!rect.width && !rect.height)) return hideSel();
      locateBtn?.classList.toggle("hidden", !currentPdfUrl);
      selBox.style.left = Math.max(60, rect.left + rect.width / 2) + "px";
      selBox.style.top = Math.max(8, rect.top - 36) + "px";
      selBox.style.transform = "translateX(-50%)";
      selBox.classList.remove("hidden");
    };
    selBox.addEventListener("mousedown", (e) => e.preventDefault()); // 点击按钮时保住划选
    locateBtn?.addEventListener("click", () => {
      const text = window.getSelection().toString().trim();
      hideSel();
      if (text && currentPdfUrl) locateAsAnswer(text);
    });
    researchBtn?.addEventListener("click", () => {
      const text = window.getSelection().toString().trim();
      hideSel();
      if (text) launchResearch(paperId, text);
    });
    noteBtn?.addEventListener("click", async () => {
      const text = window.getSelection().toString().trim();
      hideSel();
      if (!text || !paperId) return;
      try {
        const resp = await fetch(`${BASE}/api/notes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ paper_id: Number(paperId), content: text }),
        });
        if (!resp.ok) throw new Error(resp.status);
        showToast("已记入笔记 📝");
      } catch (err) {
        showToast("记笔记失败：" + err.message);
      }
    });
    document.addEventListener("mouseup", (e) => {
      if (e.target.closest("input,textarea,select,#sel-actions")) return;
      setTimeout(showSel, 0); // 等选区稳定后再定位
    });
    document.addEventListener("selectionchange", showSel);
    document.addEventListener("click", (e) => {
      if (e.target.closest("#sel-actions")) return;
      // 划词后浏览器会补发 click（目标为公共祖先），若此时仍有活动选区则不要隐藏，
      // 否则按钮会被刚刚触发的 selectionchange 显示、又被这个 click 立刻藏掉
      const sel = window.getSelection();
      if (sel && !sel.isCollapsed && sel.toString().trim()) return;
      hideSel();
    });
  }

  // ✍️ 写笔记：自由撰写读后感悟（每篇论文至多一篇，再次打开即编辑）
  document.getElementById("read-note-btn")?.addEventListener("click", () => {
    if (paperId) openPaperNote(paperId, paperTitle);
  });

  sessionSel.addEventListener("change", switchSession);
  sendBtn.addEventListener("click", send);

  const cmdsEl = document.getElementById("read-cmds");
  const COMMANDS = [
    { cmd: "/调研", arg: true, hint: "对外部资料发起调研，用法：/调研 你的问题" },
    { cmd: "/图示", arg: true, hint: "用 Mermaid 画图（流程/时序/思维导图/饼图等，可指定类型），用法：/图示 用思维导图画全文结构" },
    { cmd: "/总结", hint: "帮我总结一下这篇文章的内容", question: "帮我总结一下这篇文章的内容" },
    { cmd: "/创新", hint: "核心创新点是什么？和已有工作的区别在哪里？", question: "这篇文章的核心创新点是什么？和已有工作的区别在哪里？" },
    { cmd: "/方法", hint: "方法具体怎么实现？分步骤讲清楚", question: "论文的方法具体是怎么实现的？请分步骤讲清楚" },
    { cmd: "/实验", hint: "实验结果、结论与局限性", question: "实验结果如何？支撑了论文的哪些结论？有什么局限性？" },
    { cmd: "/结构", hint: "梳理文章结构与各章节内容", question: "帮我梳理这篇文章的结构，各章节分别在讲什么" },
    { cmd: "/入门", hint: "读这篇论文前需要的背景知识", question: "我是这个方向的新手，读这篇论文前需要先了解哪些背景知识？" },
  ];
  let cmdActive = -1;
  const cmdRows = () => (cmdsEl ? Array.from(cmdsEl.querySelectorAll(".cmd-row")) : []);
  const hideCmds = () => {
    if (cmdsEl) cmdsEl.classList.add("hidden");
    cmdActive = -1;
  };
  const applyCmd = (c) => {
    input.value = c.arg ? c.cmd + " " : c.question || c.cmd;
    hideCmds();
    input.focus();
  };
  const renderCmds = (typed) => {
    if (!cmdsEl) return;
    const matches = COMMANDS.filter((c) => c.cmd.startsWith(typed));
    cmdsEl.innerHTML = "";
    matches.forEach((c) => {
      const b = document.createElement("button");
      b.className = "cmd-row w-full text-left px-3 py-2 text-sm flex items-baseline gap-2 hover:bg-brand-50";
      const s1 = document.createElement("span");
      s1.className = "font-medium text-brand-600 shrink-0";
      s1.textContent = c.cmd + (c.arg ? " …" : "");
      const s2 = document.createElement("span");
      s2.className = "text-xs text-slate-400 truncate";
      s2.textContent = c.hint;
      b.appendChild(s1);
      b.appendChild(s2);
      b.addEventListener("click", () => applyCmd(c));
      cmdsEl.appendChild(b);
    });
    cmdActive = -1;
    cmdsEl.classList.toggle("hidden", !matches.length);
  };
  if (cmdsEl) {
    input.addEventListener("input", () => {
      const m = input.value.match(/^\/[^\s]*$/);
      if (m) renderCmds(input.value);
      else hideCmds();
    });
    input.addEventListener("blur", () => setTimeout(hideCmds, 150));
  }

  // Safari 上结束拼音组合的那个 Enter 的 keydown 晚于 compositionend 且 isComposing=false，需组合事件 + 229 双保险
  let composing = false;
  input.addEventListener("compositionstart", () => { composing = true; });
  input.addEventListener("compositionend", () => { composing = false; });
  input.addEventListener("input", () => {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 128) + "px";
  });
  input.addEventListener("keydown", (e) => {
    if (e.isComposing || composing || e.keyCode === 229) return;
    if (cmdsEl && !cmdsEl.classList.contains("hidden")) {
      const rows = cmdRows();
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!rows.length) return;
        cmdActive =
          e.key === "ArrowDown"
            ? (cmdActive + 1) % rows.length
            : cmdActive <= 0
              ? rows.length - 1
              : cmdActive - 1;
        rows.forEach((r, i) => r.classList.toggle("bg-brand-50", i === cmdActive));
        rows[cmdActive].scrollIntoView({ block: "nearest" });
        return;
      }
      if (e.key === "Enter" && cmdActive >= 0 && rows[cmdActive]) {
        e.preventDefault();
        rows[cmdActive].click();
        return;
      }
      if (e.key === "Escape") {
        e.stopPropagation(); // 只收起命令菜单，不让外层 ESC 处理器把整个面板关掉
        hideCmds();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
}
document.addEventListener("DOMContentLoaded", bindReadPanel);
document.addEventListener("DOMContentLoaded", bindNoteEditor);
document.addEventListener("DOMContentLoaded", bindLinkEditor);

function bindHomeActions() {
  const researchModal = document.getElementById("home-research-modal");
  const paperModal = document.getElementById("home-paper-modal");
  if (!researchModal && !paperModal) return;
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-modal-close]")) {
      e.target.closest(".home-modal")?.classList.add("hidden");
    }
  });
  document.getElementById("home-new-research")?.addEventListener("click", () => {
    researchModal?.classList.remove("hidden");
    document.getElementById("home-research-q")?.focus();
  });
  const researchGo = document.getElementById("home-research-go");
  researchGo?.addEventListener("click", async () => {
    const q = (document.getElementById("home-research-q")?.value || "").trim();
    const err = document.getElementById("home-research-err");
    err?.classList.add("hidden");
    if (!q) {
      err?.classList.remove("hidden");
      err.textContent = "请输入调研问题";
      return;
    }
    researchGo.disabled = true;
    researchGo.textContent = "创建中…";
    try {
      const data = await postJSON(`${BASE}/api/research`, { question: q });
      window.location.href = `${BASE}/research/${data.id}`;
    } catch (e) {
      err?.classList.remove("hidden");
      err.textContent = "创建失败：" + (e.message || e);
      researchGo.disabled = false;
      researchGo.textContent = "开始调研";
    }
  });

  document.getElementById("home-add-paper")?.addEventListener("click", () => {
    paperModal?.classList.remove("hidden");
    document.getElementById("home-paper-q")?.focus();
  });
  const paperGo = document.getElementById("home-paper-go");
  paperGo?.addEventListener("click", async () => {
    const q = (document.getElementById("home-paper-q")?.value || "").trim();
    const result = document.getElementById("home-paper-result");
    if (!q || !result) return;
    result.className = "text-xs mt-2 rounded-lg px-3 py-2 bg-slate-50 text-slate-500";
    result.textContent = "正在抓取文献信息…";
    paperGo.disabled = true;
    try {
      const data = await postJSON(`${BASE}/api/papers/add`, { query: q });
      result.className = "text-xs mt-2 rounded-lg px-3 py-2 bg-emerald-50 text-emerald-700 border border-emerald-100";
      result.textContent = "";
      result.append(
        `${data.created ? "✅ 已入库" : "ℹ️ 文献库中已存在"}：${data.title}（AI 摘要后台生成中） `
      );
      const link = document.createElement("a");
      link.href = `${BASE}/library?tag=${encodeURIComponent("手动添加")}`;
      link.className = "underline";
      link.textContent = "去文献库查看";
      result.appendChild(link);
      document.getElementById("home-paper-q").value = "";
    } catch (e) {
      result.className = "text-xs mt-2 rounded-lg px-3 py-2 bg-rose-50 text-rose-600 border border-rose-100";
      result.textContent = "❌ 添加失败，请检查链接格式（支持 arXiv 链接/ID、DOI）";
    } finally {
      paperGo.disabled = false;
    }
  });
}
document.addEventListener("DOMContentLoaded", bindHomeActions);

function bindNotesPage() {
  const btn = document.getElementById("notes-tag-btn");
  if (!btn) return;

  const tick = async () => {
    try {
      const s = await (await fetch(`${BASE}/api/notes/tag/status`)).json();
      if (s && s.running) {
        btn.disabled = true;
        btn.textContent = `🤖 AI 生成建议中 ${s.done}/${s.total}…`;
        setTimeout(tick, 3000);
      } else {
        window.location.reload();
      }
    } catch {
      setTimeout(tick, 3000);
    }
  };
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    btn.textContent = "🤖 启动中…";
    try {
      const data = await postJSON(`${BASE}/api/notes/suggest`, {});
      if (!data.started) {
        showToast("没有需要生成建议的笔记");
        btn.disabled = false;
        btn.textContent = "🤖 AI 建议标签";
        return;
      }
      tick();
    } catch (e) {
      showToast("启动失败：" + e.message);
      btn.disabled = false;
      btn.textContent = "🤖 AI 建议标签";
    }
  });
  // 页面加载时若已有任务在跑，直接续上进度显示
  fetch(`${BASE}/api/notes/tag/status`)
    .then((r) => r.json())
    .then((s) => {
      if (s && s.running) tick();
    })
    .catch(() => {});

  // AI 建议标签：点击切换是否入库
  document.addEventListener("click", (e) => {
    const chip = e.target.closest(".sugg-chip");
    if (chip) chip.classList.toggle("is-on");
  });

  const applyBtn = document.getElementById("notes-apply-sugg");
  applyBtn?.addEventListener("click", async () => {
    const byId = {};
    document.querySelectorAll(".sugg-chip.is-on").forEach((c) => {
      const id = Number(c.dataset.id);
      (byId[id] = byId[id] || []).push(c.dataset.tag);
    });
    const items = Object.entries(byId).map(([id, tags]) => ({ id: Number(id), tags }));
    if (!items.length) {
      showToast("没有勾选任何 AI 建议标签");
      return;
    }
    applyBtn.disabled = true;
    try {
      await postJSON(`${BASE}/api/notes/apply`, { items });
      window.location.reload();
    } catch (e) {
      showToast("入库失败：" + e.message);
      applyBtn.disabled = false;
    }
  });

  document.getElementById("notes-discard-sugg")?.addEventListener("click", async () => {
    if (!confirm("丢弃全部 AI 建议标签？")) return;
    try {
      await postJSON(`${BASE}/api/notes/suggest/discard`, {});
      window.location.reload();
    } catch (e) {
      showToast("操作失败：" + e.message);
    }
  });

  // 手动批量打标
  const checks = () => Array.from(document.querySelectorAll(".note-check"));
  const countEl = document.getElementById("notes-check-count");
  const manualBtn = document.getElementById("notes-manual-apply");
  const manualInput = document.getElementById("notes-manual-tag");
  const refresh = () => {
    const n = checks().filter((c) => c.checked).length;
    if (countEl) countEl.textContent = String(n);
    manualBtn.disabled = n === 0 || !(manualInput?.value || "").trim();
  };
  document.addEventListener("change", (e) => {
    if (e.target.classList.contains("note-check")) refresh();
    if (e.target.id === "notes-check-all") {
      checks().forEach((c) => (c.checked = e.target.checked));
      refresh();
    }
  });
  manualInput?.addEventListener("input", refresh);
  manualBtn?.addEventListener("click", async () => {
    const ids = checks().filter((c) => c.checked).map((c) => Number(c.dataset.id));
    const tag = (manualInput?.value || "").trim();
    if (!ids.length || !tag) return;
    manualBtn.disabled = true;
    try {
      await postJSON(`${BASE}/api/notes/tag-manual`, { ids, tag });
      window.location.reload();
    } catch (e) {
      showToast("打标失败：" + e.message);
      manualBtn.disabled = false;
    }
  });

  // ✏️ 编辑手写笔记（弹窗与陪读面板共用）
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-note-edit]");
    if (!btn) return;
    const card = btn.closest(".note-card");
    openNoteEditor(
      btn.dataset.paperId || null,
      btn.dataset.title || "",
      Number(btn.dataset.noteEdit),
      card?.querySelector(".note-content")?.textContent || "",
    );
  });
}
document.addEventListener("DOMContentLoaded", bindNotesPage);

function bindDirectionRows() {
  const container = document.getElementById("direction-rows");
  if (!container) return;
  const addBtn = document.getElementById("add-direction");
  const reindex = () => {
    container.querySelectorAll(".direction-row").forEach((row, i) => {
      row.querySelectorAll("input,textarea").forEach((el) => {
        el.name = el.name.replace(/_\d+$/, `_${i}`);
      });
      row.querySelector(".row-label").textContent = `方向 ${i + 1}`;
    });
  };
  container.addEventListener("click", async (e) => {
    const row = e.target.closest(".direction-row");
    if (e.target.closest(".remove-direction") && container.querySelectorAll(".direction-row").length > 1) {
      row.remove();
      reindex();
      return;
    }
    const draftBtn = e.target.closest(".draft-direction");
    if (draftBtn && row) {
      const desc = row.querySelector("textarea[name^='direction_desc_']").value.trim();
      if (!desc) {
        alert("请先在上方填写方向的自然语言描述");
        return;
      }
      const label = draftBtn.textContent;
      draftBtn.disabled = true;
      draftBtn.textContent = "AI 规划中…（约 10-20 秒）";
      try {
        const res = await fetch(`${BASE}/api/directions/draft`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ description: desc }),
        });
        if (!res.ok) throw new Error((await res.json()).detail || res.status);
        const data = await res.json();
        const idx = Array.from(container.querySelectorAll(".direction-row")).indexOf(row);
        if (data.keywords?.length)
          row.querySelector(`[name="direction_keywords_${idx}"]`).value = data.keywords.join(", ");
        if (data.categories?.length)
          row.querySelector(`[name="direction_categories_${idx}"]`).value = data.categories.join(", ");
        if (data.topics?.length)
          row.querySelector(`[name="direction_topics_${idx}"]`).value = data.topics.map((t) => t.id).join(", ");
        const unresolved = data.unresolved_topics?.length
          ? `\n未解析出的 topic（已跳过）：${data.unresolved_topics.join("、")}`
          : "";
        alert(
          `已生成：${data.keywords.length} 个关键词、${data.categories.length} 个类目、` +
            `${data.topics.length} 个 topic（${data.topics.map((t) => t.name).join("、")}）` +
            `${unresolved}\n可手动微调后再保存。`
        );
      } catch (err) {
        alert("生成失败：" + err.message);
      } finally {
        draftBtn.disabled = false;
        draftBtn.textContent = label;
      }
    }
  });
  if (addBtn) {
    addBtn.addEventListener("click", () => {
      const template = container.querySelector(".direction-row");
      const clone = template.cloneNode(true);
      clone.querySelectorAll("input,textarea").forEach((el) => (el.value = ""));
      container.appendChild(clone);
      reindex();
    });
  }
}
document.addEventListener("DOMContentLoaded", bindDirectionRows);
