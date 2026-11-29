const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.join(__dirname, "..", "CI", "CD", "LocalWeb", "static");
const app = fs.readFileSync(path.join(root, "app.js"), "utf8");
const conversation = fs.readFileSync(path.join(root, "conversation.js"), "utf8");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");

function functionSource(source, startName, nextName) {
  const start = source.indexOf(`function ${startName}(`);
  const end = source.indexOf(`\nfunction ${nextName}(`, start);
  assert.ok(start >= 0 && end > start);
  return source.slice(start, end);
}

function classList() { return { add() {}, remove() {}, toggle() {} }; }

test("favicon and request form expose the checklist count and all settings", () => {
  assert.match(html, /rel="icon"[^>]*favicon\.png/);
  assert.ok(fs.statSync(path.join(root, "assets", "favicon.png")).size > 0);
  assert.doesNotMatch(html, /id="request-advanced"/);
  for (const id of ["game-builder", "agent-harness-settings", "output-directory", "custom-image", "feature-checklist-count"]) {
    assert.ok(html.includes(`id="${id}"`));
  }
  for (const count of [10, 20, 30, 40, 50]) assert.ok(html.includes(`value="${count}"`));
  assert.match(app, /feature_checklist_count: Number\(form\.get\("feature_checklist_count"\)\)/);
  for (const id of ["feature-search", "feature-origin-filter", "feature-change-summary", "result-summary"]) {
    assert.ok(html.includes(`id="${id}"`));
  }
});

test("Feature review filters by origin and highlights Reject changes", () => {
  const rendered = [];
  const context = vm.createContext({
    featureComparison: { jobId: "job-1", revision: 0, features: new Map([["Movement", "Move"], ["Removed", "Old"]]) },
    featureSearch: { value: "attack" },
    featureOriginFilter: { value: "user" },
    featureChangeSummary: { hidden: true, textContent: "" },
    featureVisibleCount: { textContent: "" },
    featureEmpty: { hidden: true },
    featureCount: { textContent: "" },
    featureDecisionArea: { classList: classList() },
    featureHeading: { textContent: "" },
    featureSectionLabel: { textContent: "" },
    featureHelp: { textContent: "" },
    featureWorkflowState: { textContent: "", className: "" },
    featureControls: { hidden: false },
    featureList: { classList: classList() },
    gameAssembly: { classList: classList() },
    featureViewMode: "cards",
    featureMergeTimer: null,
    window: { clearTimeout() {} },
    renderFeatures: features => rendered.push(features),
  });
  vm.runInContext(functionSource(app, "renderFeatureWorkspace", "renderFeatures"), context);
  context.renderFeatureWorkspace({
    job_id: "job-1", status: "awaiting_confirmation", feature_revision: 1,
    feature_validation_complete: false,
    features: [
      { feature_id: "F1", name: "Movement", description: "Move faster", origin: "user" },
      { feature_id: "F2", name: "Attack", description: "Attack enemies", origin: "user" },
      { feature_id: "F3", name: "Defense", description: "Defend", origin: "genre_inferred" },
    ],
  });
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0].length, 1);
  assert.equal(rendered[0][0].name, "Attack");
  assert.equal(rendered[0][0].changeLabel, "새 Feature");
  assert.equal(context.featureVisibleCount.textContent, "1/3개 표시");
  assert.equal(context.featureChangeSummary.hidden, false);
  assert.match(context.featureChangeSummary.textContent, /추가 2개 · 내용 변경 1개 · 제거 1개/);
});

test("sidebar distinguishes review, running, and terminal project states", () => {
  const start = conversation.indexOf("  function projectStatusLabel(");
  const end = conversation.indexOf("\n  function renderList(", start);
  assert.ok(start >= 0 && end > start);
  const context = vm.createContext({});
  vm.runInContext(conversation.slice(start, end), context);
  assert.equal(context.projectStatusLabel({ jobId: null }, null), "입력 대기");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "awaiting_confirmation" }), "검토 필요");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "running" }), "게임 생성 중");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "failed" }), "실패");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "completed", revision_status: "completed", source_sync_status: "pending" }), "원본 반영 중");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "completed", revision_status: "completed", source_sync_status: "failed" }), "원본 반영 실패");
  assert.equal(context.projectStatusLabel({ jobId: "x" }, { status: "completed", revision_status: "completed", source_sync_status: "unverified" }), "원본 확인 중");
});

test("revision completion notification waits for imported source publication", () => {
  const events = [];
  const context = vm.createContext({
    observedNotificationStates: new Map([["job", { status: "completed", revision_status: "running" }]]),
    notifyJobMilestone: (_job, milestone) => events.push(milestone),
  });
  vm.runInContext(functionSource(app, "observeJobNotifications", "notifyJobMilestone"), context);
  const job = { job_id: "job", status: "completed", revision_status: "completed" };
  context.observeJobNotifications({ ...job, source_sync_status: "pending" });
  context.observeJobNotifications({ ...job, source_sync_status: "unverified" });
  assert.deepEqual(events, []);
  context.observeJobNotifications({ ...job, source_sync_status: "synced" });
  assert.deepEqual(events, ["revision"]);
});

test("Preview keeps the clicked project while source synchronization is pending", async () => {
  let finishSync;
  const sync = new Promise(resolve => { finishSync = resolve; });
  let closed = false;
  const opened = [];
  const previewWindow = {
    opener: {}, close() { closed = true; },
    location: { assign(url) { opened.push(url); } },
  };
  const context = vm.createContext({
    currentJobId: "A", currentJob: { preview_status: "ready", preview_url: "/preview/A/" },
    window: { open: () => previewWindow, prepareImportedProject: () => sync },
    showToast() {},
  });
  vm.runInContext(`async ${functionSource(app, "openOrBuildPreview", "renderFeatureWorkspace")}`, context);
  const pending = context.openOrBuildPreview();
  context.currentJobId = "B";
  context.currentJob = { preview_status: "ready", preview_url: "/preview/B/" };
  finishSync(false);
  await pending;
  assert.equal(closed, true);
  assert.deepEqual(opened, []);
});

test("initial result explanation stays directly below its log and names the failed stage", () => {
  assert.match(conversation, /resultSummary\.after\(messages\)/);
  assert.match(html, /id="result-summary" class="chat-message chat-message--assistant result-summary"/);
  assert.doesNotMatch(html, /result-summary-actions|result-preview|result-open-unity|result-revise|result-retry|작업 결과/);
  const context = vm.createContext({
    resultSummary: { hidden: true, dataset: {} },
    resultAgentName: { textContent: "" },
    resultSummaryTitle: { textContent: "" },
    resultSummaryMessage: { textContent: "" },
    resultSummaryDetail: { textContent: "", hidden: true },
    workflowLogTurns: job => ({ initial: job.logs }),
  });
  vm.runInContext(functionSource(app, "renderResultSummary", "formatDuration"), context);
  context.renderResultSummary({
    status: "failed", revision_status: "completed", project_id: "project-1", game_builder: "codex_cli",
    logs: ["[RESULT] 실패 단계: game_validation", "[RESULT] 오류 요약: Play Mode 스모크 테스트 실패"],
  });
  assert.equal(context.resultSummary.hidden, false);
  assert.match(context.resultSummaryMessage.textContent, /Unity 실행 검증 단계/);
  assert.match(context.resultSummaryMessage.textContent, /Play Mode 스모크 테스트 실패/);
  assert.match(context.resultSummaryDetail.textContent, /아래 채팅으로 요청/);
  assert.equal(context.resultAgentName.textContent, "Codex");
});
