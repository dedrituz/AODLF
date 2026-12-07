import { apiFetch, getToken } from "./api.js?v=0.4.3";
import {
  bindCodeCopyButtons,
  bootstrapAuthenticatedPage,
  esc,
  formatBytes,
  formatDisplayDate,
  renderMarkdownSafe,
} from "./shell.js?v=0.4.3";

async function downloadMaterialPdf(materialId, fallbackTitle) {
  const token = getToken();
  const res = await fetch(`/api/materials/${encodeURIComponent(materialId)}/download`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    let msg = `Download failed (${res.status})`;
    try {
      const data = await res.json();
      if (data?.detail) msg = data.detail;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const disp = res.headers.get("content-disposition") || "";
  const match = disp.match(/filename="([^"]+)"/i);
  const filename = match ? match[1] : `${fallbackTitle || "material"}.pdf`;
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
}

function buildMaterialEditorController(mat, { onSaved, onStatus }) {
  const state = {
    mat: JSON.parse(JSON.stringify(mat)),
    mdText: mat.markdown_content || "",
    quiz: mat.material_type === "quiz"
      ? JSON.parse(JSON.stringify(mat.content || { title: mat.title, questions: [], answer_key_notes: "" }))
      : null,
    cards: mat.material_type === "flashcards"
      ? JSON.parse(JSON.stringify((mat.content && mat.content.cards) || []))
      : null,
  };

  function renderQuizQuestionsEditor(container) {
    const qs = state.quiz.questions || [];
    container.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <strong class="small">Questions (${qs.length})</strong>
        <button type="button" class="btn btn-secondary btn-sm" data-ed-add-q>+ Add Question</button>
      </div>
      <div class="stack-form">
        ${qs.map((q, qIdx) => `
          <div class="quiz-question-card">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
              <strong class="small">Question ${qIdx + 1}</strong>
              <button type="button" class="btn btn-danger btn-sm" data-ed-del-q="${qIdx}">Remove</button>
            </div>
            <label><span>Prompt</span><textarea rows="2" data-ed-q="${qIdx}">${esc(q.question || "")}</textarea></label>
            <div class="small" style="margin:6px 0 4px;">Choices (radio selects correct answer):</div>
            ${(q.options || []).map((opt, oIdx) => `
              <div class="row-actions" style="margin-bottom:4px;align-items:center;">
                <input type="radio" name="ed-corr-${qIdx}" value="${oIdx}" ${Number(q.correct_index) === oIdx ? "checked" : ""} />
                <input type="text" data-ed-opt="${qIdx}:${oIdx}" value="${esc(opt)}" style="flex:1;" />
                <button type="button" class="icon-btn" data-ed-del-opt="${qIdx}:${oIdx}" title="Remove choice">✕</button>
              </div>
            `).join("")}
            <button type="button" class="btn btn-secondary btn-sm" data-ed-add-opt="${qIdx}" style="margin-top:4px;">+ Add Choice</button>
          </div>
        `).join("")}
      </div>
    `;

    const sync = () => {
      state.quiz.questions = (state.quiz.questions || []).map((q, qIdx) => {
        const opts = (q.options || []).map((_, oIdx) => container.querySelector(`[data-ed-opt="${qIdx}:${oIdx}"]`)?.value || "");
        const checked = container.querySelector(`input[name="ed-corr-${qIdx}"]:checked`);
        return {
          ...q,
          id: q.id || `q${qIdx + 1}`,
          question: container.querySelector(`[data-ed-q="${qIdx}"]`)?.value || "",
          options: opts,
          correct_index: checked ? Number(checked.value) : Number(q.correct_index || 0),
        };
      });
    };

    container.querySelectorAll("[data-ed-q], [data-ed-opt], input[type='radio']").forEach((el) => {
      el.addEventListener("change", sync);
    });
    container.querySelector("[data-ed-add-q]")?.addEventListener("click", () => {
      sync();
      state.quiz.questions.push({
        id: `q${state.quiz.questions.length + 1}`,
        question: "New question",
        options: ["Option A", "Option B", "Option C", "Option D"],
        correct_index: 0,
        explanation: "",
      });
      renderQuizQuestionsEditor(container);
    });
    container.querySelectorAll("[data-ed-del-q]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sync();
        state.quiz.questions.splice(Number(btn.dataset.edDelQ), 1);
        renderQuizQuestionsEditor(container);
      });
    });
    container.querySelectorAll("[data-ed-add-opt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sync();
        const qi = Number(btn.dataset.edAddOpt);
        state.quiz.questions[qi].options.push(`Option ${state.quiz.questions[qi].options.length + 1}`);
        renderQuizQuestionsEditor(container);
      });
    });
    container.querySelectorAll("[data-ed-del-opt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sync();
        const [qi, oi] = btn.dataset.edDelOpt.split(":").map(Number);
        if (state.quiz.questions[qi].options.length <= 2) {
          if (onStatus) onStatus("Each question must have at least 2 choices.", "error");
          return;
        }
        state.quiz.questions[qi].options.splice(oi, 1);
        if (state.quiz.questions[qi].correct_index >= state.quiz.questions[qi].options.length) {
          state.quiz.questions[qi].correct_index = 0;
        }
        renderQuizQuestionsEditor(container);
      });
    });
  }

  function renderQuizAnswerKeyEditor(container) {
    const qs = state.quiz.questions || [];
    container.innerHTML = `
      <div class="stack-form">
        ${qs.map((q, qIdx) => {
          const opts = q.options || [];
          const corrIdx = Number(q.correct_index || 0);
          return `
            <div class="quiz-question-card">
              <div class="small"><strong>Q${qIdx + 1}:</strong> ${esc(q.question)}</div>
              <label style="margin-top:6px;">
                <span>Correct Answer</span>
                <select data-ak-corr="${qIdx}">
                  ${opts.map((o, oIdx) => `<option value="${oIdx}" ${oIdx === corrIdx ? "selected" : ""}>${String.fromCharCode(97 + oIdx)}. ${esc(o)}</option>`).join("")}
                </select>
              </label>
              <label style="margin-top:6px;">
                <span>Explanation</span>
                <textarea rows="2" data-ak-exp="${qIdx}">${esc(q.explanation || "")}</textarea>
              </label>
            </div>
          `;
        }).join("")}
        <label>
          <span>Overall Answer Key Notes</span>
          <textarea rows="3" id="ak-overall-notes">${esc(state.quiz.answer_key_notes || "")}</textarea>
        </label>
      </div>
    `;
    const sync = () => {
      (state.quiz.questions || []).forEach((q, qIdx) => {
        const sel = container.querySelector(`[data-ak-corr="${qIdx}"]`);
        const exp = container.querySelector(`[data-ak-exp="${qIdx}"]`);
        if (sel) q.correct_index = Number(sel.value);
        if (exp) q.explanation = exp.value;
      });
      const notes = container.querySelector("#ak-overall-notes");
      if (notes) state.quiz.answer_key_notes = notes.value;
    };
    container.querySelectorAll("select, textarea").forEach((el) => el.addEventListener("change", sync));
  }

  function renderFlashcardsEditor(container) {
    container.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <strong class="small">Flash Cards (${state.cards.length})</strong>
        <button type="button" class="btn btn-secondary btn-sm" data-fc-add>+ Add Card</button>
      </div>
      <div class="stack-form">
        ${state.cards.map((c, idx) => `
          <div class="quiz-question-card">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
              <strong class="small">Card ${idx + 1}</strong>
              <button type="button" class="btn btn-danger btn-sm" data-fc-del="${idx}">Remove</button>
            </div>
            <label><span>Question</span><input type="text" data-fc-q="${idx}" value="${esc(c.question || "")}" /></label>
            <label><span>Solution</span><input type="text" data-fc-s="${idx}" value="${esc(c.solution || "")}" /></label>
            <label><span>Explanation</span><textarea rows="2" data-fc-e="${idx}">${esc(c.explanation || "")}</textarea></label>
          </div>
        `).join("")}
      </div>
    `;
    const sync = () => {
      state.cards = state.cards.map((c, idx) => ({
        id: c.id || `c${idx + 1}`,
        question: container.querySelector(`[data-fc-q="${idx}"]`)?.value || "",
        solution: container.querySelector(`[data-fc-s="${idx}"]`)?.value || "",
        explanation: container.querySelector(`[data-fc-e="${idx}"]`)?.value || "",
      }));
    };
    container.querySelectorAll("input, textarea").forEach((el) => el.addEventListener("change", sync));
    container.querySelector("[data-fc-add]")?.addEventListener("click", () => {
      sync();
      state.cards.push({ id: `c${state.cards.length + 1}`, question: "", solution: "", explanation: "" });
      renderFlashcardsEditor(container);
    });
    container.querySelectorAll("[data-fc-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sync();
        state.cards.splice(Number(btn.dataset.fcDel), 1);
        renderFlashcardsEditor(container);
      });
    });
  }

  async function saveAll(titleVal, maxMarksVal) {
    const payload = { title: titleVal || state.mat.title };
    if (state.mat.material_type === "assignment") {
      if (maxMarksVal === "") payload.clear_max_marks = true;
      else if (maxMarksVal != null) payload.max_marks = Number(maxMarksVal);
    }
    if (state.mat.material_type === "assignment" || state.mat.material_type === "revision_notes") {
      payload.markdown_content = state.mdText;
    } else if (state.mat.material_type === "quiz") {
      state.quiz.title = payload.title;
      payload.content_json = state.quiz;
    } else if (state.mat.material_type === "flashcards") {
      payload.content_json = { title: payload.title, cards: state.cards };
    }
    const updated = await apiFetch(`/api/materials/${encodeURIComponent(state.mat.id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
    state.mat = updated;
    if (onSaved) onSaved(updated);
    return updated;
  }

  return {
    state,
    renderQuizQuestionsEditor,
    renderQuizAnswerKeyEditor,
    renderFlashcardsEditor,
    saveAll,
  };
}

function openMultiTabMaterialEditor(mat) {
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";

  const mtype = mat.material_type;
  const tabs =
    mtype === "quiz"
      ? [
          { id: "questions", label: "Questions" },
          { id: "answer_key", label: "Answer Key" },
          { id: "settings", label: "Settings" },
        ]
      : mtype === "flashcards"
      ? [
          { id: "cards", label: "Edit Cards" },
          { id: "preview", label: "Student Preview" },
          { id: "settings", label: "Settings" },
        ]
      : [
          { id: "edit", label: "Edit Markdown" },
          { id: "preview", label: "Preview" },
          { id: "settings", label: "Settings" },
        ];

  let activeTab = tabs[0].id;
  let titleValue = mat.title || "";
  let maxMarksValue = mat.max_marks != null ? String(mat.max_marks) : "";
  const canDl = mtype === "assignment" || mtype === "revision_notes";

  backdrop.innerHTML = `
    <div class="modal-dialog multitab-modal" role="dialog" aria-modal="true">
      <div class="modal-header">
        <div>
          <h3 style="margin:0;" id="mt-modal-title">${esc(mat.title)}</h3>
          <div class="small muted">${esc(mtype.replace("_", " "))} · Visibility: <strong id="mt-vis-label">${esc(mat.visibility)}</strong></div>
        </div>
        <div class="row-actions">
          ${canDl ? `<button type="button" id="mt-dl-btn" class="btn btn-secondary btn-sm">⬇ Download PDF</button>` : ""}
          <button type="button" id="mt-vis-btn" class="btn btn-secondary btn-sm">${mat.visibility === "visible" ? "Hide" : "Make Visible"}</button>
          <button type="button" class="icon-btn" data-mt-close>✕</button>
        </div>
      </div>
      <div class="multitab-bar" id="mt-tab-bar"></div>
      <div id="mt-status" class="alert alert-info hidden" style="margin:8px 0;"></div>
      <div id="mt-tab-body" class="multitab-body"></div>
      <div class="modal-actions">
        <button type="button" class="btn btn-secondary btn-sm" data-mt-close>Close</button>
        <button type="button" class="btn btn-primary btn-sm" id="mt-save-btn">Save Changes</button>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const statusEl = backdrop.querySelector("#mt-status");
  const setStatus = (msg, tone = "info") => {
    if (!msg) {
      statusEl.classList.add("hidden");
      statusEl.textContent = "";
      return;
    }
    statusEl.className = `alert alert-${tone}`;
    statusEl.textContent = msg;
  };

  const ctrl = buildMaterialEditorController(mat, {
    onSaved: (updated) => {
      backdrop.querySelector("#mt-modal-title").textContent = updated.title;
      backdrop.querySelector("#mt-vis-label").textContent = updated.visibility;
      backdrop.querySelector("#mt-vis-btn").textContent = updated.visibility === "visible" ? "Hide" : "Make Visible";
    },
    onStatus: setStatus,
  });

  const tabBarEl = backdrop.querySelector("#mt-tab-bar");
  const bodyEl = backdrop.querySelector("#mt-tab-body");

  const renderTabBody = () => {
    tabBarEl.innerHTML = tabs
      .map((t) => `<button type="button" class="multitab-item ${activeTab === t.id ? "active" : ""}" data-mt-tab="${esc(t.id)}">${esc(t.label)}</button>`)
      .join("");
    tabBarEl.querySelectorAll("[data-mt-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeTab = btn.dataset.mtTab;
        renderTabBody();
      });
    });

    if (activeTab === "edit") {
      bodyEl.innerHTML = `<textarea id="mt-md-textarea" rows="16" style="width:100%;font-family:var(--font-mono);">${esc(ctrl.state.mdText)}</textarea>`;
      bodyEl.querySelector("#mt-md-textarea").addEventListener("input", (e) => {
        ctrl.state.mdText = e.target.value;
      });
    } else if (activeTab === "preview") {
      if (mtype === "flashcards") {
        bodyEl.innerHTML = `
          <div class="flashcard-grid">
            ${(ctrl.state.cards || []).map((c, idx) => `
              <div class="flashcard-tile">
                <div class="flashcard-front">
                  <div class="small muted">Card ${idx + 1}</div>
                  <div class="flashcard-question">${esc(c.question)}</div>
                  <button type="button" class="btn btn-secondary btn-sm" data-pv-fc="${idx}">Unhide</button>
                </div>
                <div class="flashcard-answer-panel" id="pv-fc-${idx}">
                  <div class="flashcard-solution"><strong>Solution:</strong> ${esc(c.solution)}</div>
                  ${c.explanation ? `<div class="flashcard-explanation small muted"><strong>Explanation:</strong> ${esc(c.explanation)}</div>` : ""}
                </div>
              </div>
            `).join("")}
          </div>
        `;
        bodyEl.querySelectorAll("[data-pv-fc]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const p = document.getElementById(`pv-fc-${btn.dataset.pvFc}`);
            if (!p) return;
            const on = p.classList.toggle("is-revealed");
            btn.textContent = on ? "Hide" : "Unhide";
          });
        });
      } else {
        bodyEl.innerHTML = `<div class="md-rendered">${renderMarkdownSafe(ctrl.state.mdText)}</div>`;
        bindCodeCopyButtons(bodyEl);
      }
    } else if (activeTab === "questions") {
      ctrl.renderQuizQuestionsEditor(bodyEl);
    } else if (activeTab === "answer_key") {
      ctrl.renderQuizAnswerKeyEditor(bodyEl);
    } else if (activeTab === "cards") {
      ctrl.renderFlashcardsEditor(bodyEl);
    } else if (activeTab === "settings") {
      bodyEl.innerHTML = `
        <div class="stack-form">
          <label><span>Title</span><input type="text" id="mt-set-title" value="${esc(titleValue)}" /></label>
          ${mtype === "assignment" ? `<label><span>Max Marks (optional)</span><input type="number" step="any" min="0" id="mt-set-marks" value="${esc(maxMarksValue)}" placeholder="Unset" /></label>` : ""}
          <div class="small muted">
            <div>Provider: <code>${esc(ctrl.state.mat.provider_id || "—")}</code> · Model: <code>${esc(ctrl.state.mat.model_id || "—")}</code></div>
            ${ctrl.state.mat.prompt_instructions ? `<div style="margin-top:6px;">Instructions: ${esc(ctrl.state.mat.prompt_instructions)}</div>` : ""}
          </div>
        </div>
      `;
      bodyEl.querySelector("#mt-set-title").addEventListener("input", (e) => { titleValue = e.target.value; });
      bodyEl.querySelector("#mt-set-marks")?.addEventListener("input", (e) => { maxMarksValue = e.target.value; });
    }
  };

  renderTabBody();

  backdrop.querySelectorAll("[data-mt-close]").forEach((b) => b.addEventListener("click", () => backdrop.remove()));
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) backdrop.remove(); });

  backdrop.querySelector("#mt-dl-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await downloadMaterialPdf(ctrl.state.mat.id, titleValue || ctrl.state.mat.title);
    } catch (err) {
      setStatus(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  backdrop.querySelector("#mt-vis-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const nextVis = ctrl.state.mat.visibility === "visible" ? "hidden" : "visible";
    btn.disabled = true;
    btn.textContent = "Updating...";
    try {
      const updated = await apiFetch(`/api/materials/${encodeURIComponent(ctrl.state.mat.id)}`, {
        method: "PATCH",
        body: JSON.stringify({ visibility: nextVis }),
      });
      ctrl.state.mat = updated;
      backdrop.querySelector("#mt-vis-label").textContent = updated.visibility;
      btn.textContent = updated.visibility === "visible" ? "Hide" : "Make Visible";
      setStatus(`Visibility changed to ${updated.visibility}.`, "success");
    } catch (err) {
      setStatus(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  backdrop.querySelector("#mt-save-btn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Saving...";
    try {
      await ctrl.saveAll(titleValue.trim(), maxMarksValue.trim());
      setStatus("Material changes saved.", "success");
    } catch (err) {
      setStatus(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Save Changes";
    }
  });
}

async function openViewLogModal() {
  const logs = await apiFetch("/api/materials/logs");
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal-dialog modal-dialog-wide" role="dialog" aria-modal="true">
      <div class="modal-header">
        <h3 style="margin:0;">Generated Material Log</h3>
        <button type="button" class="icon-btn" data-log-close>✕</button>
      </div>
      <p class="small muted" style="margin:0 0 10px;">Click any completed generated material below to view and edit it in a multi-tab pop-up editor.</p>
      <div class="source-file-picker" style="max-height:55vh;">
        ${!logs.length ? `<p class="muted small">No generated material history yet.</p>` : `
          <table class="data-table">
            <thead><tr><th>Title</th><th>Classroom</th><th>Type</th><th>Model</th><th>Status</th><th>When</th></tr></thead>
            <tbody>
              ${logs.map((l) => `
                <tr class="${l.material_id ? "clickable-row" : ""}" ${l.material_id ? `data-open-log-mat="${esc(l.material_id)}"` : ""}>
                  <td><strong>${esc(l.title)}</strong>${l.error_message ? `<div class="small" style="color:var(--danger);">${esc(l.error_message)}</div>` : ""}</td>
                  <td class="small">${esc(l.classroom_name || "—")}</td>
                  <td><span class="pill">${esc(l.material_type)}</span></td>
                  <td class="small">${esc(l.model_id || l.provider_id || "—")}</td>
                  <td><span class="chip-tag ${l.status === "completed" ? "chip-tag-rag" : "chip-tag-hidden"}">${esc(l.status)}</span></td>
                  <td class="small">${esc(formatDisplayDate(l.created_at))}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        `}
      </div>
      <div class="modal-actions">
        <button type="button" class="btn btn-secondary btn-sm" data-log-close>Close</button>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  backdrop.querySelectorAll("[data-log-close]").forEach((b) => b.addEventListener("click", () => backdrop.remove()));
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) backdrop.remove(); });
  backdrop.querySelectorAll("[data-open-log-mat]").forEach((row) => {
    row.addEventListener("click", async () => {
      const matId = row.dataset.openLogMat;
      try {
        const mat = await apiFetch(`/api/materials/${encodeURIComponent(matId)}`);
        openMultiTabMaterialEditor(mat);
      } catch (err) {
        alert(err.message);
      }
    });
  });
}

async function init() {
  const me = await bootstrapAuthenticatedPage("generate-material");
  if (!me) return;

  const statusBanner = document.getElementById("gm-status-banner");
  const classroomSel = document.getElementById("gm-classroom-select");
  const workspaceWrap = document.getElementById("gm-workspace-form-wrap");
  const sourcePickerEl = document.getElementById("gm-source-picker");
  const typeSel = document.getElementById("gm-type-select");
  const providerSel = document.getElementById("gm-provider-select");
  const modelSel = document.getElementById("gm-model-select");
  const maxQWrap = document.getElementById("gm-max-q-wrap");
  const maxMarksWrap = document.getElementById("gm-max-marks-wrap");
  const extraFilesInput = document.getElementById("gm-extra-files");
  const extraFilesList = document.getElementById("gm-extra-files-list");
  const submitBtn = document.getElementById("gm-submit-btn");
  const resultSection = document.getElementById("gm-result-section");

  const setBanner = (msg, tone = "info") => {
    if (!msg) {
      statusBanner.classList.add("hidden");
      statusBanner.textContent = "";
      return;
    }
    statusBanner.className = `alert alert-${tone}`;
    statusBanner.textContent = msg;
  };

  document.getElementById("gm-view-log-btn").addEventListener("click", openViewLogModal);

  const [eligibleClassrooms, providersData] = await Promise.all([
    apiFetch("/api/materials/eligible-classrooms"),
    apiFetch("/api/providers"),
  ]);

  if (!eligibleClassrooms.length) {
    setBanner("You need at least one owned/moderated classroom with uploaded resources or a linked repository containing files.", "warning");
    return;
  }

  eligibleClassrooms.forEach((cr) => {
    const opt = document.createElement("option");
    opt.value = cr.id;
    opt.textContent = `${cr.name} (${cr.member_role})`;
    classroomSel.appendChild(opt);
  });

  const providers = Array.isArray(providersData.providers) ? providersData.providers : [];
  const connectedProviders = providers.filter((p) => p.configured && p.connected);
  const availProviders = connectedProviders.length ? connectedProviders : providers.filter((p) => p.configured);
  if (!availProviders.length) {
    providerSel.innerHTML = `<option value="">No provider configured</option>`;
  } else {
    providerSel.innerHTML = availProviders
      .map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.id)}${p.connected ? "" : " (offline)"}</option>`)
      .join("");
    if (providersData.default_provider && availProviders.some((p) => p.id === providersData.default_provider)) {
      providerSel.value = providersData.default_provider;
    }
  }

  async function loadModelsForProvider(pid) {
    modelSel.innerHTML = `<option value="">Auto (Best Available)</option>`;
    if (!pid) return;
    try {
      const data = await apiFetch(`/api/models?provider_id=${encodeURIComponent(pid)}`);
      const models = Array.isArray(data.models) ? data.models : [];
      models.forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = m.display_name || m.id;
        modelSel.appendChild(opt);
      });
    } catch {
      // keep Auto
    }
  }

  providerSel.addEventListener("change", () => loadModelsForProvider(providerSel.value));
  await loadModelsForProvider(providerSel.value);

  typeSel.addEventListener("change", () => {
    maxQWrap.classList.toggle("hidden", typeSel.value !== "quiz");
    maxMarksWrap.classList.toggle("hidden", typeSel.value !== "assignment");
  });

  extraFilesInput.addEventListener("change", () => {
    const files = Array.from(extraFilesInput.files || []);
    extraFilesList.textContent = files.length
      ? `Attached draft file(s): ${files.map((f) => `${f.name} (${formatBytes(f.size)})`).join(", ")}`
      : "";
  });

  let selectedRefs = new Map();

  async function loadSourcesForClassroom(crId) {
    selectedRefs.clear();
    if (!crId) {
      workspaceWrap.classList.add("hidden");
      return;
    }
    workspaceWrap.classList.remove("hidden");
    sourcePickerEl.innerHTML = `<div class="small muted">Loading classroom &amp; repository files...</div>`;
    const data = await apiFetch(`/api/materials/classrooms/${encodeURIComponent(crId)}/sources`);
    const repos = data.repositories || [];
    const indep = data.independent_files || [];

    let html = "";
    repos.forEach((r) => {
      const files = r.files || [];
      html += `
        <div class="source-section">
          <div class="source-section-header">
            <strong>📦 Repository: ${esc(r.name)}</strong>
            <span class="small muted">${files.length} file(s)</span>
          </div>
          ${files.length === 0 ? `<div class="small muted" style="padding:6px 0;">No files in this repository.</div>` : files.map((f) => {
            const key = `repository:${r.id}:${f.id}`;
            return `
              <label class="source-file-row">
                <input type="checkbox" data-src-key="${esc(key)}" data-src-type="repository" data-src-scope="${esc(r.id)}" data-src-att="${esc(f.id)}" />
                <span>${esc(f.original_filename)}</span>
                <span class="small muted">${esc(formatBytes(f.size_bytes))} · ${esc(f.visibility)}</span>
              </label>
            `;
          }).join("")}
        </div>
      `;
    });

    html += `
      <div class="source-section">
        <div class="source-section-header">
          <strong>📄 Independent Classroom Files</strong>
          <span class="small muted">${indep.length} file(s)</span>
        </div>
        ${indep.length === 0 ? `<div class="small muted" style="padding:6px 0;">No independent classroom files uploaded.</div>` : indep.map((f) => {
          const key = `classroom:${crId}:${f.id}`;
          return `
            <label class="source-file-row">
              <input type="checkbox" data-src-key="${esc(key)}" data-src-type="classroom" data-src-scope="${esc(crId)}" data-src-att="${esc(f.id)}" />
              <span>${esc(f.original_filename)}</span>
              <span class="small muted">${esc(formatBytes(f.size_bytes))} · ${esc(f.visibility)}</span>
            </label>
          `;
        }).join("")}
      </div>
    `;

    sourcePickerEl.innerHTML = html;
    sourcePickerEl.querySelectorAll("input[data-src-key]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const key = cb.dataset.srcKey;
        if (cb.checked) {
          selectedRefs.set(key, {
            scope_type: cb.dataset.srcType,
            scope_id: cb.dataset.srcScope,
            attachment_id: cb.dataset.srcAtt,
          });
        } else {
          selectedRefs.delete(key);
        }
      });
    });
  }

  classroomSel.addEventListener("change", () => loadSourcesForClassroom(classroomSel.value));

  document.getElementById("gm-select-all-btn").addEventListener("click", () => {
    sourcePickerEl.querySelectorAll("input[data-src-key]").forEach((cb) => {
      cb.checked = true;
      cb.dispatchEvent(new Event("change"));
    });
  });
  document.getElementById("gm-clear-all-btn").addEventListener("click", () => {
    sourcePickerEl.querySelectorAll("input[data-src-key]").forEach((cb) => {
      cb.checked = false;
      cb.dispatchEvent(new Event("change"));
    });
  });

  function renderGeneratedResult(mat) {
    resultSection.classList.remove("hidden");
    const canDl = mat.material_type === "assignment" || mat.material_type === "revision_notes";
    resultSection.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-bottom:12px;">
        <div>
          <div class="row-actions" style="margin-bottom:6px;">
            <span class="pill">${esc(mat.material_type.replace("_", " "))}</span>
            <span class="chip-tag ${mat.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}" id="gm-res-vis-pill">${esc(mat.visibility)}</span>
            <span class="pill">${esc(mat.model_id || mat.provider_id || "AI")}</span>
          </div>
          <h3 style="margin:0;" id="gm-res-title-heading">${esc(mat.title)}</h3>
        </div>
        <div class="row-actions">
          ${canDl ? `<button type="button" id="gm-res-dl-btn" class="btn btn-secondary btn-sm">⬇ Download PDF</button>` : ""}
          <button type="button" id="gm-res-vis-btn" class="btn btn-secondary btn-sm">${mat.visibility === "visible" ? "Hide" : "Make Visible"}</button>
          <button type="button" id="gm-res-pop-btn" class="btn btn-secondary btn-sm">Open Multi-Tab Editor</button>
          <button type="button" id="gm-res-save-btn" class="btn btn-primary btn-sm">Save Changes</button>
        </div>
      </div>
      <div id="gm-res-msg" class="alert alert-info hidden" style="margin-bottom:10px;"></div>
      <div class="stack-form" style="margin-bottom:12px;">
        <label><span>Title</span><input type="text" id="gm-res-title-input" value="${esc(mat.title)}" /></label>
        ${mat.material_type === "assignment" ? `<label><span>Max Marks (optional)</span><input type="number" step="any" min="0" id="gm-res-marks-input" value="${mat.max_marks != null ? esc(mat.max_marks) : ""}" /></label>` : ""}
      </div>
      <div id="gm-res-editor-area"></div>
    `;

    const msgEl = document.getElementById("gm-res-msg");
    const setResMsg = (msg, tone = "info") => {
      msgEl.className = `alert alert-${tone}`;
      msgEl.textContent = msg;
      msgEl.classList.remove("hidden");
    };

    const ctrl = buildMaterialEditorController(mat, {
      onSaved: (updated) => {
        document.getElementById("gm-res-title-heading").textContent = updated.title;
        const visPill = document.getElementById("gm-res-vis-pill");
        visPill.textContent = updated.visibility;
        visPill.className = `chip-tag ${updated.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}`;
        document.getElementById("gm-res-vis-btn").textContent = updated.visibility === "visible" ? "Hide" : "Make Visible";
      },
      onStatus: setResMsg,
    });

    const editorArea = document.getElementById("gm-res-editor-area");
    if (mat.material_type === "assignment" || mat.material_type === "revision_notes") {
      editorArea.innerHTML = `
        <div class="tab-row" style="margin-bottom:8px;">
          <button type="button" class="tab-btn active" id="gm-ed-tab-edit">Edit Markdown</button>
          <button type="button" class="tab-btn" id="gm-ed-tab-prev">Preview</button>
        </div>
        <div id="gm-ed-md-pane">
          <textarea id="gm-res-md-area" rows="16" style="width:100%;font-family:var(--font-mono);">${esc(ctrl.state.mdText)}</textarea>
        </div>
        <div id="gm-ed-prev-pane" class="hidden md-rendered"></div>
      `;
      const mdArea = document.getElementById("gm-res-md-area");
      const editPane = document.getElementById("gm-ed-md-pane");
      const prevPane = document.getElementById("gm-ed-prev-pane");
      mdArea.addEventListener("input", () => { ctrl.state.mdText = mdArea.value; });
      document.getElementById("gm-ed-tab-edit").addEventListener("click", (e) => {
        e.currentTarget.classList.add("active");
        document.getElementById("gm-ed-tab-prev").classList.remove("active");
        editPane.classList.remove("hidden");
        prevPane.classList.add("hidden");
      });
      document.getElementById("gm-ed-tab-prev").addEventListener("click", (e) => {
        e.currentTarget.classList.add("active");
        document.getElementById("gm-ed-tab-edit").classList.remove("active");
        prevPane.innerHTML = renderMarkdownSafe(ctrl.state.mdText);
        bindCodeCopyButtons(prevPane);
        editPane.classList.add("hidden");
        prevPane.classList.remove("hidden");
      });
    } else if (mat.material_type === "quiz") {
      editorArea.innerHTML = `
        <div class="tab-row" style="margin-bottom:8px;">
          <button type="button" class="tab-btn active" id="gm-qz-tab-q">Questions</button>
          <button type="button" class="tab-btn" id="gm-qz-tab-ak">Answer Key</button>
        </div>
        <div id="gm-qz-pane"></div>
      `;
      const qPane = document.getElementById("gm-qz-pane");
      ctrl.renderQuizQuestionsEditor(qPane);
      document.getElementById("gm-qz-tab-q").addEventListener("click", (e) => {
        e.currentTarget.classList.add("active");
        document.getElementById("gm-qz-tab-ak").classList.remove("active");
        ctrl.renderQuizQuestionsEditor(qPane);
      });
      document.getElementById("gm-qz-tab-ak").addEventListener("click", (e) => {
        e.currentTarget.classList.add("active");
        document.getElementById("gm-qz-tab-q").classList.remove("active");
        ctrl.renderQuizAnswerKeyEditor(qPane);
      });
    } else if (mat.material_type === "flashcards") {
      ctrl.renderFlashcardsEditor(editorArea);
    }

    document.getElementById("gm-res-dl-btn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        await downloadMaterialPdf(ctrl.state.mat.id, document.getElementById("gm-res-title-input").value.trim());
      } catch (err) {
        setResMsg(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("gm-res-vis-btn").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const nextVis = ctrl.state.mat.visibility === "visible" ? "hidden" : "visible";
      btn.disabled = true;
      try {
        const updated = await apiFetch(`/api/materials/${encodeURIComponent(ctrl.state.mat.id)}`, {
          method: "PATCH",
          body: JSON.stringify({ visibility: nextVis }),
        });
        ctrl.state.mat = updated;
        document.getElementById("gm-res-vis-pill").textContent = updated.visibility;
        document.getElementById("gm-res-vis-pill").className = `chip-tag ${updated.visibility === "hidden" ? "chip-tag-hidden" : "chip-tag-rag"}`;
        btn.textContent = updated.visibility === "visible" ? "Hide" : "Make Visible";
        setResMsg(`Material is now ${updated.visibility}.`, "success");
      } catch (err) {
        setResMsg(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("gm-res-pop-btn").addEventListener("click", async () => {
      const fresh = await apiFetch(`/api/materials/${encodeURIComponent(ctrl.state.mat.id)}`);
      openMultiTabMaterialEditor(fresh);
    });

    document.getElementById("gm-res-save-btn").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "Saving...";
      try {
        const tVal = document.getElementById("gm-res-title-input").value.trim();
        const mVal = document.getElementById("gm-res-marks-input")?.value.trim();
        await ctrl.saveAll(tVal, mVal);
        setResMsg("Changes saved.", "success");
      } catch (err) {
        setResMsg(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Save Changes";
      }
    });

    resultSection.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  document.getElementById("gm-generate-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const crId = classroomSel.value;
    if (!crId) {
      setBanner("Please select a classroom first.", "error");
      return;
    }
    const refs = Array.from(selectedRefs.values());
    const extras = Array.from(extraFilesInput.files || []);
    if (!refs.length && !extras.length) {
      setBanner("Please select at least one repository/classroom file or attach a draft file.", "error");
      return;
    }

    const origBtnText = submitBtn.textContent;
    submitBtn.disabled = true;
    submitBtn.textContent = "Indexing files & generating...";
    setBanner("Indexing selected files into RAG and generating material. Please wait...", "info");

    try {
      const fd = new FormData();
      fd.append("classroom_id", crId);
      fd.append("material_type", typeSel.value);
      if (providerSel.value) fd.append("provider_id", providerSel.value);
      if (modelSel.value) fd.append("model_id", modelSel.value);
      fd.append("instructions", document.getElementById("gm-instructions").value.trim());
      fd.append("title", document.getElementById("gm-title-input").value.trim());
      if (typeSel.value === "quiz") {
        const mq = document.getElementById("gm-max-questions").value.trim();
        if (mq) fd.append("max_questions", mq);
      }
      if (typeSel.value === "assignment") {
        const mm = document.getElementById("gm-max-marks").value.trim();
        if (mm !== "") fd.append("max_marks", mm);
      }
      fd.append("source_refs_json", JSON.stringify(refs));
      extras.forEach((f) => fd.append("extra_files", f));

      const generated = await apiFetch("/api/materials/generate", {
        method: "POST",
        body: fd,
      });
      setBanner("Material generated and indexed! Review and edit below, or make it visible to classroom members.", "success");
      renderGeneratedResult(generated);
    } catch (err) {
      setBanner(`Generation failed: ${err.message}`, "error");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = origBtnText;
    }
  });

  const params = new URLSearchParams(window.location.search);
  const preCr = params.get("classroom");
  if (preCr && eligibleClassrooms.some((c) => c.id === preCr)) {
    classroomSel.value = preCr;
    await loadSourcesForClassroom(preCr);
  }
}

init();
