/* Project navigation reuses the existing generation workflow and API. */
(() => {
  const key = "mainflow.conversations.v1";
  const dialog = document.querySelector("#settings-dialog");
  const list = document.querySelector("#project-conversations");
  const title = document.querySelector("#conversation-title");
  let projects = [];
  try { projects = JSON.parse(localStorage.getItem(key) || "[]"); } catch { /* use an empty workspace */ }
  if (!Array.isArray(projects)) projects = [];
  projects = projects.filter(p => p && typeof p.id === "string" && typeof p.name === "string");
  let selected = null;
  window.getMobileRequestId = () => {
    const project = projects.find(item => item.id === selected);
    return project?.id.startsWith("mobile-") ? project.id.slice("mobile-".length) : null;
  };
  let submitting = false;
  let renameInput = null;
  let pendingDeleteId = null;
  let pendingBottomJob = null;
  function scrollConversationToBottom(projectId) {
    // Wait for the workflow renderer and browser layout to finish after switching.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (selected !== projectId) return;
      window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "instant" });
    }));
  }
  let listSignature = "";
  const projectStates = new Map();
  const activeProjectExports = new Map();
  const pendingRevisionRequests = new Set();
  const missingJobs = new Set();
  const conversationSyncs = new Map();
  const conversationVersions = new Map();
  const publishingRevisions = new Map();
  const failedPublications = new Map();
  const publicationStates = new Map();
  const publicationChecks = new Map();
  window.enrichImportedJob = job => {
    const project = projects.find(item => item.jobId === job?.job_id && item.importedSource);
    if (!project || job.revision_status !== "completed" || !job.project_id) return job;
    const version = `${job.job_id}:${job.revision_messages?.length || 0}`;
    const key = `${job.project_id}:${version}`;
    const cached = publicationStates.get(key);
    if ((!cached || (!["synced", "cancelled"].includes(cached.status) && Date.now() - cached.checkedAt > 3000)) && !publicationChecks.has(key)) {
      const check = fetch("http://127.0.0.1:8769/publication-status", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_id: job.project_id, version }),
      }).then(async response => {
        const result = await response.json();
        if (!response.ok) {
          result.status = "failed";
          result.error ||= "호스트 반영 상태 확인 실패";
        }
        publicationStates.set(key, { ...result, checkedAt: Date.now() });
        const latest = projectStates.get(job.job_id);
        if (!latest || `${latest.job_id}:${latest.revision_messages?.length || 0}` !== version) return;
        const verified = { ...latest, source_sync_status: result.status, source_sync_error: result.error || null };
        projectStates.set(job.job_id, verified);
        if (currentJobId === job.job_id) renderJob(verified);
        else {
          observeJobNotifications({ ...verified, conversation_name: project.name });
          void exportProject(project, verified);
          renderList();
        }
      }).catch(() => {
        publicationStates.set(key, { status: "unverified", checkedAt: Date.now() });
      }).finally(() => publicationChecks.delete(key));
      publicationChecks.set(key, check);
    }
    return cached ? { ...job, source_sync_status: cached.status, source_sync_error: cached.error || null } : job;
  };
  async function syncImportedProject(project, direction, version = null) {
    if (!project?.importedSource) return;
    const job = projectStates.get(project.jobId);
    if (!job?.project_id) return;
    const response = await fetch("http://127.0.0.1:8769/sync-project", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: job.project_id, direction, version }),
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.error || "원본 프로젝트 동기화에 실패했습니다.");
    }
    const result = await response.json();
    if (result.status !== "synced") throw new Error("원본 프로젝트 연결 정보를 찾지 못했습니다.");
    return Boolean(result.changed);
  }
  async function publishImportedRevision(project, job, retry = false) {
    if (!project?.importedSource || job?.revision_status !== "completed") return;
    const version = `${job.job_id}:${job.revision_messages?.length || 0}`;
    if (project.discardedRevisionVersion === version || job.source_sync_status === "cancelled") return;
    if (!retry && project.publishedRevisionVersion === version) return;
    if (!retry && failedPublications.get(project.id) === version) return;
    if (!publishingRevisions.has(project.id)) {
      const publication = syncImportedProject(project, "publish", version)
        .then(() => { failedPublications.delete(project.id); project.publishedRevisionVersion = version; persist(); })
        .catch(error => { failedPublications.set(project.id, version); throw error; })
        .finally(() => publishingRevisions.delete(project.id));
      publishingRevisions.set(project.id, publication);
    }
    await publishingRevisions.get(project.id);
  }
  window.prepareImportedProject = async jobId => {
    const project = projects.find(item => item.jobId === jobId);
    if (!project?.importedSource) return false;
    const job = projectStates.get(jobId);
    const version = `${job?.job_id}:${job?.revision_messages?.length || 0}`;
    if (project.discardedRevisionVersion === version || job?.source_sync_status === "cancelled") return false;
    await publishImportedRevision(project, job, true);
    return syncImportedProject(project, "prepare");
  };
  function syncConversation(project) {
    if (!project.jobId || !projectStates.get(project.jobId)?.project_id) return;
    clearTimeout(conversationSyncs.get(project.id));
    const jobId = project.jobId;
    const name = project.name;
    const draft = { ...project.draft };
    const version = JSON.stringify({ jobId, name, draft });
    if (conversationVersions.get(project.id) === version) return;
    conversationSyncs.set(project.id, setTimeout(() => {
      conversationSyncs.delete(project.id);
      void api(`/api/jobs/${jobId}/conversation`, { method: "PUT", body: JSON.stringify({ name, draft }) })
        .then(async () => { await syncImportedProject(project, "metadata"); conversationVersions.set(project.id, version); })
        .catch(error => { if (selected === project.id) showToast(`대화 저장 실패: ${error.message}`, true); });
    }, 400));
  }
  function isWorking(job) {
    return ["analyzing_features", "running", "cancelling"].includes(job?.status)
      || job?.revision_status === "running" || job?.preview_status === "building";
  }
  function observeProject(project, job) {
    job = window.enrichImportedJob?.(job) || job;
    if (!project.manuallyNamed && job.suggested_project_name && project.namedForJob !== job.job_id) {
      project.name = job.suggested_project_name;
      project.namedForJob = job.job_id;
      if (selected === project.id) title.textContent = project.name;
      persist();
    }
    projectStates.set(job.job_id, job);
    syncConversation(project);
    if (project.importedSource && job.revision_status === "completed") {
      void publishImportedRevision(project, job)
        .catch(error => showToast(`원본 프로젝트 반영 실패: ${error.message}`, true));
    }
    const notification = { ...job, conversation_name: project.name };
    observeJobNotifications(notification);
    void exportProject(project, job);
    renderList();
  }
  let backgroundPolling = false;
  async function pollOtherProjects() {
    if (backgroundPolling) return;
    backgroundPolling = true;
    try {
      await Promise.allSettled(projects.filter(project => {
        if (!project.jobId || project.jobId === currentJobId || missingJobs.has(project.jobId)) return false;
        const last = projectStates.get(project.jobId);
        return !last || isWorking(last) || ["pending", "failed", "unverified"].includes(last.source_sync_status) || !["completed", "failed", "cancelled"].includes(last.status);
      }).map(async project => {
        try {
          const response = await fetch(`/api/jobs/${encodeURIComponent(project.jobId)}?detail_features=`);
          if (response.status === 404) { missingJobs.add(project.jobId); return; }
          if (!response.ok) return;
          const job = await response.json();
          if (projects.includes(project) && project.jobId === job.job_id) observeProject(project, job);
        } catch { /* Retry transient network failures on the next poll. */ }
      }));
    } finally { backgroundPolling = false; }
  }
  const deleteDialog = document.querySelector("#delete-project-dialog");
  document.querySelector("#cancel-delete-project").addEventListener("click", () => deleteDialog.close());
  deleteDialog.addEventListener("close", () => { pendingDeleteId = null; });
  document.querySelector("#confirm-delete-project").addEventListener("click", () => {
    if (submitting || !pendingDeleteId) return;
    const id = pendingDeleteId;
    projects = projects.filter(p => p.id !== id);
    deleteDialog.close();
    if (selected === id) { selected = null; if (projects.length) select(projects[0].id); else create(); }
    persist(); renderList();
  });
  const persist = () => {
    try { localStorage.setItem(key, JSON.stringify(projects)); } catch { showToast("브라우저 저장 공간이 부족해 프로젝트 목록을 저장하지 못했습니다.", true); }
    const project = projects.find(p => p.id === selected);
    if (project) syncConversation(project);
  };
  const requestPanel = requestForm.closest("section");
  const logPanel = workflowLog.closest("section");
  const connectionPanels = {
    codex: codexAuthPanel,
    claude: claudeAuthPanel,
    gemini: geminiAuthPanel,
  };
  const connectionSettings = document.querySelector("#connection-settings");
  connectionSettings.append(...Object.values(connectionPanels));
  for (const [provider, panel] of Object.entries(connectionPanels)) {
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", `${provider}-tab`);
  }
  document.querySelector("#ai-settings").append(document.querySelector("#models-heading").closest("section"));
  const selectConnection = provider => {
    if (!connectionPanels[provider]) return;
    for (const [name, panel] of Object.entries(connectionPanels)) {
      const selected = name === provider;
      panel.hidden = !selected;
      document.querySelector(`#${name}-tab`).setAttribute("aria-selected", String(selected));
    }
  };
  const openSettings = provider => {
    if (typeof provider === "string") selectConnection(provider);
    if (!dialog.open) dialog.showModal();
  };
  selectConnection("codex");
  document.querySelector("#open-settings").addEventListener("click", () => openSettings());
  document.querySelector("#close-settings").addEventListener("click", () => dialog.close());
  for (const provider of Object.keys(connectionPanels)) {
    document.querySelector(`#${provider}-tab`).addEventListener("click", () => selectConnection(provider));
  }
  const theme = document.querySelector("#dark-mode-toggle");
  try { theme.checked = localStorage.getItem("mainflow.darkMode") === "true"; } catch {}
  function applyTheme() {
    document.body.classList.toggle("dark-mode", theme.checked);
    try { localStorage.setItem("mainflow.darkMode", String(theme.checked)); } catch {}
  }
  theme.addEventListener("change", applyTheme);
  applyTheme();
  try { localStorage.removeItem("mainflow.sidebarCollapsed"); } catch {}
  const localFolders = new Map();
  const exports = new WeakMap();
  const folderStatus = document.querySelector("#local-folder-status");
  const outputInput = document.querySelector("#output-directory");
  document.querySelector("#choose-output-directory").addEventListener("click", async () => {
    if (!window.showDirectoryPicker) {
      showToast("폴더 선택은 localhost 또는 HTTPS의 Chrome·Edge에서 지원합니다.", true); return;
    }
    const id = selected;
    try {
      const handle = await window.showDirectoryPicker({ mode: "readwrite", id: "unity-project-output" });
      const project = projects.find(p => p.id === id);
      if (!project) return;
      localFolders.set(id, handle);
      project.localFolderName = handle.name;
      if (selected === id) {
        outputInput.value = handle.name;
        outputInput.dataset.localFolder = "true";
        folderStatus.textContent = "생성 완료 후 선택한 폴더 안에 Unity 프로젝트를 저장합니다. 이 페이지를 열어두세요.";
        saveDraft();
      }
      persist();
      const job = projectStates.get(project.jobId);
      if (job) void exportProject(project, job, true);
    } catch (error) { if (error.name !== "AbortError") showToast(`폴더 선택 실패: ${error.message}`, true); }
  });
  document.querySelector("#reset-output-directory").addEventListener("click", () => {
    localFolders.delete(selected);
    const project = projects.find(p => p.id === selected);
    if (project) delete project.localFolderName;
    outputInput.value = ""; delete outputInput.dataset.localFolder;
    folderStatus.textContent = "기본 저장 위치를 사용합니다."; saveDraft();
  });
  async function exportProject(project, job, retry = false) {
    const handle = localFolders.get(project.id);
    const revisionStatus = job.revision_status || "idle";
    const validated = (revisionStatus === "completed" && !["pending", "failed", "unverified"].includes(job.source_sync_status)) || (revisionStatus === "idle" && job.status === "completed");
    if (!handle || !validated || job.preview_status === "building" || pendingRevisionRequests.has(job.job_id)) return;
    let history = exports.get(handle);
    if (!history) { history = new Map(); exports.set(handle, history); }
    const version = `${job.job_id}:${job.revision_messages?.length || 0}`;
    if (history.get(version) && !(retry && history.get(version) === "failed")) return;
    history.set(version, "saving");
    activeProjectExports.set(job.job_id, (activeProjectExports.get(job.job_id) || 0) + 1);
    refreshProjectComposer(job.job_id);
    const status = text => {
      if (selected === project.id && localFolders.get(project.id) === handle) folderStatus.textContent = text;
    };
    let snapshot = null;
    try {
      if (await handle.queryPermission({ mode: "readwrite" }) !== "granted") {
        throw new Error("폴더 선택 버튼을 다시 눌러 저장 권한을 허용하세요.");
      }
      status("Unity 프로젝트를 선택한 폴더에 저장하고 있습니다…");
      await api(`/api/jobs/${job.job_id}/conversation`, {
        method: "PUT", body: JSON.stringify({ name: project.name, draft: project.draft || {} }),
      });
      const manifest = await api(`/api/jobs/${job.job_id}/project-files`);
      snapshot = manifest.snapshot;
      if (!snapshot) throw new Error("내보내기용 프로젝트 ID를 받지 못했습니다.");
      const target = await handle.getDirectoryHandle(`Unity-${job.project_id}-${Date.now()}`, { create: true });
      for (const path of manifest.files) {
        const parts = path.split("/"); let directory = target;
        for (const part of parts.slice(0, -1)) directory = await directory.getDirectoryHandle(part, { create: true });
        const response = await fetch(`/api/jobs/${job.job_id}/project-file?path=${encodeURIComponent(path)}&snapshot=${encodeURIComponent(snapshot)}`);
        if (!response.ok) throw new Error(`파일 다운로드 실패: ${path}`);
        const file = await directory.getFileHandle(parts.at(-1), { create: true });
        const writable = await file.createWritable();
        try { await writable.write(await response.blob()); await writable.close(); }
        catch (error) { await writable.abort().catch(() => {}); throw error; }
      }
      history.set(version, "saved"); status(`${handle.name}/${target.name} 저장 완료`);
    } catch (error) {
      history.set(version, "failed"); status(`저장 실패: ${error.message} 폴더를 다시 선택하면 재시도합니다.`);
    } finally {
      if (snapshot) {
        try { await api(`/api/jobs/${job.job_id}/project-files/${encodeURIComponent(snapshot)}`, { method: "DELETE" }); }
        catch { /* Server cleanup can be retried without changing the export result. */ }
      }
      const remaining = activeProjectExports.get(job.job_id) - 1;
      if (remaining > 0) activeProjectExports.set(job.job_id, remaining);
      else activeProjectExports.delete(job.job_id);
      refreshProjectComposer(job.job_id);
    }
  }
  const messages = document.createElement("section");
  messages.className = "conversation-messages";
  messages.setAttribute("aria-live", "polite");
  resultSummary.after(messages);
  const composer = document.querySelector("#project-message");
  const send = document.querySelector("#send-project-message");
  const attach = document.querySelector("#attach-project-image");
  const imageInput = document.querySelector("#revision-image-input");
  const imagePreview = document.querySelector("#revision-image-preview");
  let selectedImage = null;
  let imagePreviewUrl = null;
  let chatJob = null;
  function clearSelectedImage() {
    selectedImage = null;
    imageInput.value = "";
    imagePreview.hidden = true;
    imagePreview.replaceChildren();
    if (imagePreviewUrl) URL.revokeObjectURL(imagePreviewUrl);
    imagePreviewUrl = null;
  }
  attach.addEventListener("click", () => { if (!attach.disabled) imageInput.click(); });
  imageInput.addEventListener("change", () => {
    const file = imageInput.files[0];
    if (!file) return;
    if (!["image/png", "image/jpeg"].includes(file.type) || file.size > 10 * 1024 * 1024) {
      clearSelectedImage();
      showToast("PNG/JPG 이미지만 첨부할 수 있으며 크기는 10 MiB 이하여야 합니다.", true);
      return;
    }
    clearSelectedImage();
    selectedImage = file;
    imagePreviewUrl = URL.createObjectURL(file);
    const thumbnail = document.createElement("img"); thumbnail.src = imagePreviewUrl; thumbnail.alt = "첨부 이미지 미리보기";
    const name = document.createElement("span"); name.textContent = file.name;
    const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "×"; remove.setAttribute("aria-label", "첨부 이미지 제거");
    remove.addEventListener("click", clearSelectedImage);
    imagePreview.append(thumbnail, name, remove);
    imagePreview.hidden = false;
  });
  function resizeComposer() {
    const style = getComputedStyle(composer);
    const lineHeight = parseFloat(style.lineHeight);
    const border = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
    const verticalPadding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const minimum = Math.ceil(lineHeight * 2 + verticalPadding + border);
    const maximum = Math.ceil(lineHeight * 5 + verticalPadding + border);
    composer.style.height = `${minimum}px`;
    composer.style.height = `${Math.min(maximum, Math.max(minimum, composer.scrollHeight + border))}px`;
  }
  composer.addEventListener("input", resizeComposer);
  window.addEventListener("resize", resizeComposer);
  resizeComposer();
  function refreshProjectComposer(jobId) {
    if (chatJob?.job_id === jobId && currentJobId === jobId) renderChat(chatJob);
  }
  function updateComposerButton(job) {
    const working = isWorking(job);
    send.classList.toggle("composer-stop", working);
    send.setAttribute("aria-label", working ? "개발 중지" : "메시지 보내기");
    send.title = working ? "진행 중인 작업 중지" : "메시지 보내기";
    send.innerHTML = working
      ? '<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1" fill="currentColor" /></svg>'
      : '<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M12 19V5m-6 6 6-6 6 6" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" /></svg>';
    send.disabled = working ? job.status === "cancelling" : composer.disabled;
  }
  function renderChat(job) {
    chatJob = job;
    const saving = activeProjectExports.has(job?.job_id);
    const requesting = pendingRevisionRequests.has(job?.job_id);
    const enabled = ["completed", "failed"].includes(job?.status) && Boolean(job?.project_id) && job.project_available !== false && job.preview_status !== "building"
      && job.revision_status !== "running" && !["pending", "failed", "unverified"].includes(job.source_sync_status) && !saving && !requesting && ["codex_cli", "claude_code"].includes(job.game_builder);
    composer.disabled = !enabled; send.disabled = !enabled; attach.disabled = !enabled; imageInput.disabled = !enabled;
    updateComposerButton(job);
    composer.placeholder = enabled ? job.status === "failed" ? "생성 오류 수정을 요청하세요. Enter 전송 · Shift+Enter 줄바꿈" : "추가 요청을 입력하세요. Enter 전송 · Shift+Enter 줄바꿈" : "수정할 Unity 프로젝트가 생성되면 추가 요청을 보낼 수 있습니다.";
    document.querySelector("#composer-help").textContent = saving ? "프로젝트를 폴더에 저장하고 있습니다. 저장이 끝나면 추가 요청을 보낼 수 있습니다."
      : requesting ? "수정 요청을 전송하고 있습니다…"
      : job?.revision_status === "running" ? "에이전트가 프로젝트를 수정하고 있습니다…"
      : job?.source_sync_status === "failed" ? "원본 반영 충돌을 해결한 뒤 다시 시도하세요."
      : job?.source_sync_status === "unverified" ? "Windows 호스트에서 원본 반영 상태를 확인하고 있습니다…"
      : job?.source_sync_status === "pending" ? "수정 결과를 원본 프로젝트에 반영하고 있습니다…" : "Enter 전송 · Shift+Enter 줄바꿈";
    messages.replaceChildren();
    const turns = job ? workflowLogTurns(job) : null;
    for (const [index, message] of (job?.revision_messages || []).entries()) {
      const bubble = document.createElement("article");
      bubble.className = `chat-message chat-message--${message.role}`;
      const heading = document.createElement("strong"); heading.textContent = message.role === "user" ? "나" : job.game_builder === "claude_code" ? "Claude Code" : "Codex";
      bubble.append(heading);
      if (message.content) {
        const content = document.createElement("p"); content.textContent = message.content;
        bubble.append(content);
      }
      if (message.role === "user" && message.attachment?.id) {
        const image = document.createElement("img"); image.className = "chat-message__image";
        image.src = `/api/jobs/${encodeURIComponent(job.job_id)}/attachments/${encodeURIComponent(message.attachment.id)}`;
        image.alt = message.attachment.name || "첨부 이미지";
        image.loading = "lazy";
        bubble.append(image);
      }
      messages.append(bubble);
      if (message.role === "user") {
        const section = document.createElement("section"); section.className = "conversation-activity revision-activity";
        section.setAttribute("aria-label", "추가 요청 작업 기록");
        const caption = document.createElement("div"); caption.className = "activity-caption"; caption.textContent = "추가 요청 작업 기록";
        const log = document.createElement("div"); log.className = "workflow-log";
        const key = `${job.job_id}:revision:${index}`;
        const lines = turns.revisions.get(index) || [];
        renderActivityRows(log, lines, key);
        const actions = document.createElement("div"); actions.className = "log-view-actions";
        const toggle = document.createElement("button"); toggle.type = "button"; toggle.className = "secondary-button compact-button";
        const copy = document.createElement("button"); copy.type = "button"; copy.className = "secondary-button compact-button"; copy.textContent = "전체 로그 복사";
        copy.addEventListener("click", () => void copyWorkflowLog(lines));
        const label = () => { toggle.textContent = compactLogJobs.has(key) ? "자세히 보기" : "간단히 보기"; toggle.setAttribute("aria-expanded", String(!compactLogJobs.has(key))); copy.hidden = compactLogJobs.has(key); };
        label();
        toggle.addEventListener("click", () => {
          const before = toggle.getBoundingClientRect().top;
          if (compactLogJobs.has(key)) compactLogJobs.delete(key); else compactLogJobs.add(key);
          renderActivityRows(log, lines, key); label();
          window.scrollBy({ top: toggle.getBoundingClientRect().top - before, behavior: "instant" });
        });
        actions.append(toggle, copy); section.append(caption, log, actions); messages.append(section);
      }
    }
    if (["pending", "failed", "unverified", "cancelled"].includes(job?.source_sync_status)) {
      const notice = document.createElement("article");
      notice.className = "chat-message chat-message--assistant";
      const heading = document.createElement("strong"); heading.textContent = "원본 프로젝트 반영";
      const content = document.createElement("p");
      content.textContent = job.source_sync_status === "failed"
        ? `수정한 Unity 프로젝트를 원본 폴더에 반영하지 못했습니다. ${job.source_sync_error || "원본 파일을 확인해 주세요."}`
        : job.source_sync_status === "cancelled" ? "원본 반영을 취소했습니다. 원본은 변경되지 않았고 작업 공간의 수정본은 보존됩니다. 추가 요청을 계속할 수 있습니다."
        : job.source_sync_status === "unverified" ? "Windows 호스트에서 원본 반영 완료 여부를 확인하고 있습니다…"
        : "Unity 검증이 끝났습니다. 수정한 파일을 원본 폴더에 반영하고 있습니다…";
      notice.append(heading, content);
      if (job.source_sync_status === "failed") {
        const retry = document.createElement("button"); retry.type = "button";
        retry.className = "secondary-button compact-button"; retry.textContent = "원본 반영 다시 시도";
        retry.addEventListener("click", () => {
          const project = projects.find(item => item.jobId === job.job_id);
          if (!project) return;
          retry.disabled = true;
          void publishImportedRevision(project, job, true)
            .then(() => showToast("원본 프로젝트 반영이 완료되었습니다."))
            .catch(error => showToast(`원본 프로젝트 반영 실패: ${error.message}`, true))
            .finally(() => { retry.disabled = false; });
        });
        notice.append(retry);
        const cancel = document.createElement("button"); cancel.type = "button";
        cancel.className = "secondary-button compact-button"; cancel.textContent = "원본 반영 취소";
        cancel.addEventListener("click", async () => {
          const project = projects.find(item => item.jobId === job.job_id);
          if (!project || !job.project_id) return;
          const version = `${job.job_id}:${job.revision_messages?.length || 0}`;
          cancel.disabled = true;
          try {
            const response = await fetch("http://127.0.0.1:8769/cancel-publication", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ project_id: job.project_id, version }),
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || "원본 반영을 취소하지 못했습니다.");
            project.discardedRevisionVersion = version;
            failedPublications.delete(project.id);
            publicationStates.set(`${job.project_id}:${version}`, { status: "cancelled", checkedAt: Date.now() });
            const latest = projectStates.get(job.job_id) || job;
            const updated = { ...latest, source_sync_status: "cancelled", source_sync_error: null };
            projectStates.set(job.job_id, updated);
            persist(); renderJob(updated);
            showToast("원본 반영을 취소했습니다. 작업 공간의 수정본은 보존됩니다.");
          } catch (error) {
            showToast(error.message, true);
            cancel.disabled = false;
          }
        });
        notice.append(cancel);
      }
      messages.append(notice);
    }
  }
  async function sendMessage() {
    if (composer.disabled || (!composer.value.trim() && !selectedImage) || !chatJob) return;
    const id = currentJobId;
    if (activeProjectExports.has(id) || pendingRevisionRequests.has(id)) return;
    const project = projects.find(project => project.jobId === id && project.id === selected);
    if (!project) return;
    const message = composer.value.trim();
    const imageFile = selectedImage;
    pendingRevisionRequests.add(id);
    composer.disabled = true; send.disabled = true; attach.disabled = true; imageInput.disabled = true;
    try {
      await window.prepareImportedProject(id);
      const image = imageFile ? await fileToPayload(imageFile) : null;
      const job = await api(`/api/jobs/${id}/messages`, { method: "POST", body: JSON.stringify({ message, image }) });
      if (!projects.includes(project) || project.jobId !== id) return;
      observeProject(project, job);
      if (id !== currentJobId) return;
      lastAppliedPollSequence = ++pollRequestSequence;
      composer.value = ""; clearSelectedImage(); resizeComposer(); renderJob(job); startPolling();
    } catch (error) { if (id === currentJobId) showToast(error.message, true); }
    finally {
      pendingRevisionRequests.delete(id);
      refreshProjectComposer(id);
      if (projects.includes(project) && project.jobId === id) {
        const latest = projectStates.get(id);
        if (latest) void exportProject(project, latest);
      }
    }
  }
  send.addEventListener("click", async () => {
    if (!isWorking(chatJob)) { void sendMessage(); return; }
    const id = currentJobId;
    send.disabled = true;
    await stopJob();
    if (id === currentJobId) updateComposerButton(currentJob);
  });
  window.addEventListener("mainflow:job-unavailable", () => {
    if (chatJob) projectStates.set(chatJob.job_id, { ...chatJob, status: "failed", revision_status: "failed", preview_status: "failed" });
    renderChat(null); renderList();
  });
  composer.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); void sendMessage(); }
  });
  const defaults = Object.fromEntries(new FormData(requestForm));
  function saveDraft() {
    const project = projects.find(p => p.id === selected);
    if (!project) return;
    project.draft = Object.fromEntries(new FormData(requestForm));
    delete project.draft.custom_image;
    persist();
  }
  function projectStatusLabel(project, job) {
    if (!project.jobId) return "입력 대기";
    if (!job) return "상태 확인 중";
    const revision = job.revision_status;
    if (revision === "running") return "수정 중";
    if (job.source_sync_status === "pending") return "원본 반영 중";
    if (job.source_sync_status === "unverified") return "원본 확인 중";
    if (job.source_sync_status === "failed") return "원본 반영 실패";
    if (revision === "completed") return "수정 완료";
    if (revision === "failed") return "수정 실패";
    if (job.status === "awaiting_confirmation") return "검토 필요";
    if (job.status === "analyzing_features") return "Feature 분석 중";
    if (job.status === "running") return "게임 생성 중";
    if (job.status === "cancelling") return "중단 중";
    return { completed: "완료", failed: "실패", cancelled: "중단됨" }[job.status] || "상태 확인 중";
  }
  function renderList() {
    // Polling must not replace the input while the user is typing a project name.
    if (renameInput?.isConnected) return;
    const signature = JSON.stringify([selected, submitting, projects.map(p => [p.id, p.name, projectStatusLabel(p, projectStates.get(p.jobId))])]);
    if (signature === listSignature) return;
    listSignature = signature;
    list.replaceChildren();
    for (const project of projects) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = project.name;
      button.setAttribute("aria-current", project.id === selected ? "page" : "false");
      button.addEventListener("click", () => select(project.id));
      const info = document.createElement("div"); info.className = "project-row__info";
      const status = document.createElement("span"); status.className = "project-row__status";
      status.textContent = projectStatusLabel(project, projectStates.get(project.jobId));
      info.append(button, status);
      const row = document.createElement("div"); row.className = "project-row";
      row.classList.toggle("selected", project.id === selected);
      const working = isWorking(projectStates.get(project.jobId));
      row.classList.toggle("project-row--working", working);
      row.setAttribute("aria-label", `${project.name} · ${status.textContent}`);
      if (working) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.classList.add("project-progress-border");
        svg.setAttribute("aria-hidden", "true");
        const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        rect.setAttribute("x", "1"); rect.setAttribute("y", "1");
        rect.setAttribute("width", "calc(100% - 2px)"); rect.setAttribute("height", "calc(100% - 2px)");
        rect.setAttribute("rx", "3");
        svg.append(rect); row.append(svg);
      }
      row.addEventListener("click", event => {
        if (event.target.closest("button, input")) return;
        select(project.id);
      });
      const rename = document.createElement("button"); rename.type = "button"; rename.textContent = "✎"; rename.setAttribute("aria-label", `${project.name} 이름 수정`);
      rename.addEventListener("click", () => {
        if (submitting) return;
        const input = document.createElement("input");
        input.className = "project-name-input";
        input.value = project.name; input.maxLength = 100;
        input.setAttribute("aria-label", "프로젝트 이름");
        let finished = false;
        function finish(save) {
          if (finished) return;
          finished = true; renameInput = null; listSignature = "";
          if (save && input.value.trim()) {
            project.name = input.value.trim(); project.manuallyNamed = true;
            persist();
            syncConversation(project);
            if (selected === project.id) title.textContent = project.name;
          }
          renderList();
        }
        input.addEventListener("keydown", event => {
          if (event.isComposing) return;
          if (event.key === "Enter") { event.preventDefault(); finish(true); }
          if (event.key === "Escape") { event.preventDefault(); finish(false); }
        });
        input.addEventListener("blur", () => finish(true));
        button.replaceWith(input); renameInput = input;
        input.focus(); input.select();
      });
      const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "×"; remove.setAttribute("aria-label", `${project.name} 삭제`);
      remove.addEventListener("click", () => {
        if (submitting) return;
        pendingDeleteId = project.id;
        document.querySelector("#delete-project-name").textContent = project.name;
        deleteDialog.showModal();
      });
      row.prepend(info, rename, remove); list.append(row);
    }
  }
  function select(id, scrollToBottom = true) {
    if (submitting) return;
    saveDraft();
    clearSelectedImage();
    selected = id;
    const project = projects.find(p => p.id === id);
    window.clearInterval(pollTimer);
    window.clearTimeout(featureMergeTimer);
    currentJobId = project.jobId || null;
    pendingBottomJob = scrollToBottom ? currentJobId : null;
    currentJob = null;
    renderChat(null);
    expandedFeatureIds = new Set(); openedCriteriaByFeature = new Map(); checklistScrollByFeature = new Map();
    lastFeatureRenderKey = null; featureViewMode = "cards";
    title.textContent = project.name;
    requestForm.reset();
    for (const [name, value] of Object.entries(project.draft || defaults)) {
      const control = requestForm.elements.namedItem(name);
      if (!control || control.type === "file") continue;
      if (control.type === "checkbox") control.checked = Boolean(value);
      else control.value = value;
    }
    outputInput.dataset.localFolder = "true";
    outputInput.value = project.localFolderName || "";
    folderStatus.textContent = project.localFolderName
      ? localFolders.has(project.id) ? `선택한 폴더: ${project.localFolderName}` : `${project.localFolderName} — 페이지가 새로 열렸으므로 폴더를 다시 선택하세요.`
      : "기본 저장 위치를 사용합니다.";
    updateAgentHarnessSettings({ restore: project.draft || {} });
    restoreReferencePhoto(project.referencePhoto || null);
    featurePanel.classList.add("is-hidden");
    resultSummary.hidden = true;
    featureSearch.value = "";
    featureOriginFilter.value = "all";
    logPanel.hidden = !currentJobId;
    workflowLog.textContent = "프로젝트 실행 정보를 불러오는 중입니다...";
    phaseBadge.textContent = currentJobId ? "불러오는 중" : "입력 대기";
    setRunButtons(Boolean(currentJobId));
    stopButton.classList.add("is-hidden");
    openUnityButton.classList.add("is-hidden"); openProjectFolderButton.classList.add("is-hidden"); previewButton.classList.add("is-hidden");
    document.querySelector("#project-tools").hidden = true;
    document.querySelector("#composer-workflow-bar").hidden = true;
    renderList();
    const cachedJob = projectStates.get(currentJobId);
    if (cachedJob) renderJob(cachedJob);
    if (scrollToBottom) scrollConversationToBottom(id);
    if (currentJobId) startPolling();
  }
  function create() {
    if (submitting) return;
    const project = { id: crypto.randomUUID(), name: `새 프로젝트 ${projects.length + 1}`, draft: {} };
    projects.push(project); select(project.id, false); persist();
    requestPanel.scrollIntoView({ block: "start", behavior: "smooth" });
  }
  document.querySelector("#new-conversation").addEventListener("click", create);
  const importButton = document.querySelector("#import-conversation");
  importButton.addEventListener("click", async () => {
    if (window.mainflowRemoteClient) {
      showToast("기존 Unity 폴더 가져오기는 호스트 PC의 LocalWeb에서 실행해 주세요.", true);
      return;
    }
    importButton.disabled = true;
    try {
      const response = await fetch("http://127.0.0.1:8769/choose-project-folder", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      });
      const selection = await response.json();
      if (!response.ok) throw new Error(selection.error || "프로젝트 폴더를 불러오지 못했습니다.");
      if (selection.status === "cancelled") return;
      const imported = await api(`/api/projects/import?project_id=${encodeURIComponent(selection.project_id)}`, { method: "POST", body: "{}" });
      const existing = projects.find(p => p.jobId === imported.job.job_id);
      const project = existing || { id: crypto.randomUUID(), name: imported.name, draft: imported.draft, jobId: imported.job.job_id, manuallyNamed: true, importedSource: Boolean(selection.imported_copy) };
      if (existing) {
        existing.importedSource = Boolean(selection.imported_copy);
        delete existing.publishedRevisionVersion;
      }
      if (selection.cancelled_revision_version) {
        project.discardedRevisionVersion = selection.cancelled_revision_version;
      }
      if (project.importedSource && imported.job.revision_status === "completed" && !selection.pending_publish && !selection.cancelled_revision_version) {
        project.publishedRevisionVersion = `${imported.job.job_id}:${imported.job.revision_messages?.length || 0}`;
      }
      if (!existing) projects.push(project);
      projectStates.set(imported.job.job_id, imported.job);
      select(project.id);
      persist();
      showToast("Unity 프로젝트를 불러왔습니다.");
    } catch (error) {
      showToast(error instanceof TypeError ? "Windows 폴더 선택 연결을 시작하려면 tools\\start_local_web.ps1을 실행하세요." : error.message, true);
    } finally { importButton.disabled = false; }
  });
  requestForm.addEventListener("change", saveDraft);
  window.addEventListener("mainflow:job", event => {
    const project = projects.find(p => p.id === selected);
    if (!project) return;
    const job = event.detail;
    if (pendingBottomJob === job.job_id) {
      pendingBottomJob = null;
      scrollConversationToBottom(project.id);
    }
    void exportProject(project, job);
    renderChat(job);
    project.jobId = job.job_id;
    observeProject(project, job);
    title.textContent = project.name;
    logPanel.hidden = false;
    saveDraft(); renderList();
  });
  window.addEventListener("mainflow:settings", event => openSettings(event.detail?.connection));
  window.addEventListener("mainflow:job-update", event => {
    const job = event.detail;
    const project = projects.find(project => project.jobId === job.job_id);
    if (project) observeProject(project, job);
  });
  window.addEventListener("mainflow:submitting", event => {
    submitting = event.detail;
    document.querySelector("#new-conversation").disabled = submitting;
    importButton.disabled = submitting;
    for (const button of list.querySelectorAll("button")) button.disabled = submitting;
  });
  if (projects.length) select(projects[projects.length - 1].id); else create();
  const intakeDialog = document.querySelector("#mobile-intake-dialog");
  const intakeStatus = document.querySelector("#mobile-intake-status");
  const intakeQR = document.querySelector("#mobile-intake-qr");
  const intakeLink = document.querySelector("#mobile-intake-link");
  let intakeReady = false;
  let receivingMobile = false;

  async function configureMobileIntake() {
    const config = await api("/api/mobile-intake/config");
    intakeReady = config.enabled;
    intakeQR.hidden = !intakeReady;
    intakeLink.hidden = !intakeReady;
    if (intakeReady) {
      intakeQR.src = "/api/mobile-intake/qr";
      intakeLink.querySelector("a").href = config.url;
      intakeStatus.textContent = "QR을 스캔해 보내면 프로젝트 목록에 초안이 추가됩니다.";
    } else {
      intakeStatus.textContent = "Vercel 접수 주소와 접수 토큰을 설정한 뒤 WebUI를 다시 시작해 주세요.";
    }
  }

  const intakeOpen = document.querySelector("#mobile-intake-open");
  const intakeTitlebar = document.querySelector("#mobile-intake-titlebar");
  let qrDrag = null;

  function positionIntakeDialog(left, top) {
    const rect = intakeDialog.getBoundingClientRect();
    const viewport = document.documentElement;
    const maxLeft = Math.max(0, viewport.clientWidth - rect.width);
    const maxTop = Math.max(0, viewport.clientHeight - rect.height);
    intakeDialog.style.inset = `${Math.max(0, Math.min(top, maxTop))}px auto auto ${Math.max(0, Math.min(left, maxLeft))}px`;
  }

  function keepIntakeDialogVisible() {
    if (!intakeDialog.open) return;
    const { left, top } = intakeDialog.getBoundingClientRect();
    positionIntakeDialog(left, top);
  }

  intakeTitlebar.addEventListener("pointerdown", event => {
    if (qrDrag || !event.isPrimary || event.button !== 0 || event.target.closest("button")) return;
    const { left, top } = intakeDialog.getBoundingClientRect();
    qrDrag = { id: event.pointerId, x: event.clientX - left, y: event.clientY - top };
    intakeTitlebar.setPointerCapture(event.pointerId);
    intakeDialog.classList.add("is-dragging");
  });
  intakeTitlebar.addEventListener("pointermove", event => {
    if (qrDrag?.id !== event.pointerId) return;
    positionIntakeDialog(event.clientX - qrDrag.x, event.clientY - qrDrag.y);
  });
  intakeTitlebar.addEventListener("lostpointercapture", event => {
    if (qrDrag?.id !== event.pointerId) return;
    qrDrag = null;
    intakeDialog.classList.remove("is-dragging");
  });
  window.addEventListener("resize", keepIntakeDialogVisible);
  new ResizeObserver(keepIntakeDialogVisible).observe(intakeDialog);

  document.querySelector("#mobile-intake-close").addEventListener("click", () => intakeDialog.close());
  intakeDialog.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      intakeDialog.close();
    }
  });
  intakeDialog.addEventListener("close", () => {
    if (qrDrag && intakeTitlebar.hasPointerCapture(qrDrag.id)) {
      intakeTitlebar.releasePointerCapture(qrDrag.id);
    }
    qrDrag = null;
    intakeDialog.classList.remove("is-dragging");
    intakeOpen.setAttribute("aria-expanded", "false");
  });

  intakeOpen.addEventListener("click", () => {
    if (intakeDialog.open) {
      intakeDialog.close();
      return;
    }
    intakeDialog.show();
    intakeOpen.setAttribute("aria-expanded", "true");
    keepIntakeDialogVisible();
    void configureMobileIntake().then(receiveMobileRequests).catch(error => {
      intakeStatus.textContent = error.message;
    });
  });

  window.addEventListener("mainflow:reference-removed", () => {
    const project = projects.find(item => item.id === selected);
    if (!project?.referencePhoto) return;
    delete project.referencePhoto;
    persist();
  });

  async function receiveMobileRequests() {
    if (!intakeReady || receivingMobile || submitting) return;
    receivingMobile = true;
    try {
      const { requests, unavailable } = await api("/api/mobile-intake/requests");
      let added = 0;
      let receiptFailed = false;
      for (const request of requests) {
        const id = "mobile-" + request.id;
        if (!projects.some(project => project.id === id)) {
          const project = {
            id, name: `모바일 요청 · ${request.draft.genre}`,
            draft: { ...defaults, ...request.draft },
          };
          if (request.photo_type) {
            const type = request.photo_type;
            project.referencePhoto = {
              url: `/api/mobile-intake/photo/${request.id}?media_type=${encodeURIComponent(type)}`,
              type, name: type === "image/png" ? "모바일 참고 사진.png" : "모바일 참고 사진.jpg",
            };
          }
          // Confirm receipt only after the browser has saved the new project.
          localStorage.setItem(key, JSON.stringify([...projects, project]));
          projects.push(project);
          added += 1;
          renderList();
        }
        try {
          await api("/api/mobile-intake/receipt", { method: "POST", body: JSON.stringify({ id: request.id }) });
        } catch {
          receiptFailed = true;
        }
      }
      if (added) showToast(`모바일 요청 ${added}개를 프로젝트 목록에 추가했습니다.`);
      if (unavailable) intakeStatus.textContent = `참고 사진을 가져오지 못한 요청이 ${unavailable}개 있습니다. 다시 확인하는 중입니다.`;
      else if (receiptFailed) intakeStatus.textContent = "수신 확인을 다시 보내는 중입니다.";
      else intakeStatus.textContent = "QR을 스캔해 보내면 프로젝트 목록에 초안이 추가됩니다.";
    } catch (error) {
      intakeStatus.textContent = error.message;
    } finally {
      receivingMobile = false;
    }
  }

  void configureMobileIntake().then(receiveMobileRequests).catch(error => {
    intakeStatus.textContent = error.message;
  });
  window.setInterval(receiveMobileRequests, 3500);
  window.setInterval(pollOtherProjects, 3000);
  void pollOtherProjects();
  try {
    if (!localStorage.getItem("mainflow.setupSeen")) {
      openSettings(); localStorage.setItem("mainflow.setupSeen", "true");
    }
  } catch { openSettings(); }
})();
