"use strict";

const state = {
  runs: [],
  run: null,
  selectedRunId: null,
  selectedFindingIndex: null,
  severity: "all",
  check: "all",
  scenario: null,
  demoJob: null,
  visitorToken: null,
  campaign: null,
  producerAccessToken: null,
  runCache: new Map(),
  replayActive: false,
  mobilePane: "findings",
};

const nodes = {
  sourceNotice: document.querySelector("#source-notice"),
  reportContext: document.querySelector("#report-context"),
  runCount: document.querySelector("#run-count"),
  runsState: document.querySelector("#runs-state"),
  runsList: document.querySelector("#runs-list"),
  runHeader: document.querySelector("#run-header"),
  filters: document.querySelector("#filters"),
  severityFilter: document.querySelector("#severity-filter"),
  checkFilter: document.querySelector("#check-filter"),
  queueState: document.querySelector("#queue-state"),
  findingList: document.querySelector("#finding-list"),
  findingDetail: document.querySelector("#finding-detail"),
  producerDemo: document.querySelector("#producer-demo"),
  producerHeading: document.querySelector("#producer-heading"),
  producerAuth: document.querySelector("#producer-auth"),
  producerAuthHeading: document.querySelector("#producer-auth-heading"),
  producerAuthMessage: document.querySelector("#producer-auth-message"),
  producerSignIn: document.querySelector("#producer-sign-in"),
  producerSignOut: document.querySelector("#producer-sign-out"),
  completedReplay: document.querySelector("#completed-replay"),
  completedReplayHeading: document.querySelector("#completed-replay-heading"),
  completedReplayMessage: document.querySelector("#completed-replay-message"),
  producerReplay: document.querySelector("#producer-replay"),
  judgeActionLabel: document.querySelector("#judge-action-label"),
  judgeActionDetail: document.querySelector("#judge-action-detail"),
  producerForm: document.querySelector("#producer-form"),
  producerShow: document.querySelector("#producer-show"),
  producerTitle: document.querySelector("#producer-title"),
  producerArchive: document.querySelector("#producer-archive"),
  producerChecks: document.querySelector("#producer-checks"),
  producerCampaign: document.querySelector("#producer-campaign"),
  producerNickname: document.querySelector("#producer-nickname"),
  producerPreview: document.querySelector("#producer-preview"),
  producerIntegrity: document.querySelector("#producer-integrity"),
  producerSubmit: document.querySelector("#producer-submit"),
  workflowProgress: document.querySelector("#workflow-progress"),
  workflowHeading: document.querySelector("#workflow-heading"),
  workflowMode: document.querySelector("#workflow-mode"),
  workflowNotice: document.querySelector("#workflow-notice"),
  workflowTelemetry: document.querySelector("#workflow-telemetry"),
  telemetryActivity: document.querySelector("#telemetry-activity"),
  telemetryMemory: document.querySelector("#telemetry-memory"),
  telemetryModel: document.querySelector("#telemetry-model"),
  telemetryCalls: document.querySelector("#telemetry-calls"),
  telemetryTokens: document.querySelector("#telemetry-tokens"),
  telemetryLatency: document.querySelector("#telemetry-latency"),
  telemetryRetries: document.querySelector("#telemetry-retries"),
  telemetryReasoning: document.querySelector("#telemetry-reasoning"),
  telemetryUpdated: document.querySelector("#telemetry-updated"),
  stageHistorySummary: document.querySelector("#stage-history-summary"),
  workflowStages: document.querySelector("#workflow-stages"),
  openFindings: document.querySelector("#open-findings"),
  memoryReceipt: document.querySelector("#memory-receipt"),
  producerInputDetails: document.querySelector("#producer-input-details"),
  workflowDetails: document.querySelector("#workflow-details"),
  workspace: document.querySelector("#workspace"),
  mobileSeeResult: document.querySelector("#mobile-see-result"),
  mobileRunSample: document.querySelector("#mobile-run-sample"),
  mobileNavRuns: document.querySelector("#mobile-nav-runs"),
  mobileNavFindings: document.querySelector("#mobile-nav-findings"),
  mobileNavEvidence: document.querySelector("#mobile-nav-evidence"),
  mobileBackRuns: document.querySelector("#mobile-back-runs"),
  mobileBackFindings: document.querySelector("#mobile-back-findings"),
};

const checkNames = {
  C1: "Continuity",
  C2: "Contradiction",
  C3: "Character consistency",
  C4: "Style",
};

const completedReplayStages = [
  {
    key: "input",
    label: "Sample input verified",
    safe_detail: "Recorded completion: the pinned synthetic input passed its allowlist and integrity checks.",
  },
  {
    key: "parse",
    label: "Draft parsed",
    safe_detail: "Recorded completion: the known draft was prepared for the configured editorial checks.",
  },
  {
    key: "continuity",
    label: "Continuity retrieval",
    safe_detail: "Recorded completion: episodic memory was searched for prior coverage.",
  },
  {
    key: "contradiction",
    label: "Contradiction adjudication",
    safe_detail: "Recorded completion: retrieved prior claims were evaluated for conflict.",
  },
  {
    key: "style",
    label: "House-style checks",
    safe_detail: "Recorded completion: deterministic style rules were applied to the draft.",
  },
  {
    key: "report",
    label: "Report committed",
    safe_detail: "Recorded completion: the allowlisted four-finding report became available for inspection.",
  },
];

const apiBase = (document.querySelector("#api-base")?.content || "").replace(/\/$/, "");
const producerApiBase = (document.querySelector("#producer-api-base")?.content || "").replace(/\/$/, "");
const cognitoDomain = (document.querySelector("#cognito-domain")?.content || "").replace(/\/$/, "");
const cognitoClientId = document.querySelector("#cognito-client-id")?.content || "";
const authConfigured = Boolean(producerApiBase && cognitoDomain && cognitoClientId);
const authSessionKey = "editorial-brain-judge-session";
const oauthStateKey = "editorial-brain-oauth-state";
const oauthVerifierKey = "editorial-brain-oauth-verifier";
const visitorSessionKey = "editorial-brain-demo-visitor";
const mobileMedia = window.matchMedia("(max-width: 700px)");

function isMobileLayout() {
  return mobileMedia.matches;
}

function setMobilePane(pane, { scroll = false } = {}) {
  if (!["runs", "findings", "evidence"].includes(pane)) return;
  state.mobilePane = pane;
  nodes.workspace.dataset.mobilePane = pane;
  const navButtons = {
    runs: nodes.mobileNavRuns,
    findings: nodes.mobileNavFindings,
    evidence: nodes.mobileNavEvidence,
  };
  for (const [key, button] of Object.entries(navButtons)) {
    if (key === pane) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (scroll && isMobileLayout()) {
    nodes.workspace.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function syncResponsiveDisclosures() {
  const open = !isMobileLayout();
  nodes.memoryReceipt.open = open;
  nodes.producerInputDetails.open = open;
  nodes.workflowDetails.open = open;
}

function showProducerAction() {
  const target = [nodes.producerForm, nodes.producerAuth, nodes.completedReplay]
    .find((node) => node && !node.hidden) || nodes.producerDemo;
  target.scrollIntoView({ behavior: "smooth", block: "start" });
}

function apiPath(path) {
  return `${apiBase}${path}`;
}

function producerApiPath(path) {
  return `${producerApiBase}${path}`;
}

function element(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.attrs) {
    for (const [name, value] of Object.entries(options.attrs)) {
      if (value !== null && value !== undefined) node.setAttribute(name, String(value));
    }
  }
  for (const child of children) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

function replace(node, ...children) {
  node.replaceChildren(...children.filter((child) => child !== null && child !== undefined));
}

function setReportContext(kind, label, message) {
  nodes.reportContext.className = `report-context ${kind}`;
  replace(
    nodes.reportContext,
    element("span", { className: "report-context-label", text: label }),
    element("span", { attrs: { id: "report-context-message" }, text: message })
  );
}

async function requestJson(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { Accept: "application/json", ...(options.headers || {}) },
  });
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error?.message || `Request failed (${response.status})`);
  }
  return payload.data;
}

async function requestProducerJson(path, options = {}) {
  if (!state.producerAccessToken) throw new Error("Sign in to use the bounded review launcher.");
  const response = await fetch(producerApiPath(path), {
    ...options,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${state.producerAccessToken}`,
      ...(state.visitorToken ? { "X-Demo-Visitor": state.visitorToken } : {}),
      ...(options.headers || {}),
    },
  });
  const payload = await response.json();
  if (!response.ok) {
    if (response.status === 401 || response.status === 403) clearProducerSession();
    throw new Error(payload.error?.message || `Request failed (${response.status})`);
  }
  return payload.data;
}

async function requestLocalProducerJson(path, options = {}) {
  return requestJson(apiPath(path), {
    ...options,
    headers: {
      ...(state.visitorToken ? { "X-Demo-Visitor": state.visitorToken } : {}),
      ...(options.headers || {}),
    },
  });
}

function callbackUrl() {
  return new URL("/", window.location.origin).toString();
}

function base64Url(bytes) {
  let raw = "";
  for (const byte of bytes) raw += String.fromCharCode(byte);
  return btoa(raw).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

async function sha256Base64Url(value) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return base64Url(new Uint8Array(digest));
}

function randomUrlToken(length = 32) {
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  return base64Url(bytes);
}

function clearProducerSession() {
  state.producerAccessToken = null;
  sessionStorage.removeItem(authSessionKey);
}

function restoreProducerSession() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(authSessionKey) || "null");
    if (saved?.access_token && Number(saved.expires_at) > Date.now() + 5000) {
      state.producerAccessToken = saved.access_token;
      return;
    }
  } catch (_error) {
    // A malformed browser session is treated as signed out.
  }
  clearProducerSession();
}

async function exchangeAuthorizationCode() {
  if (!authConfigured) return;
  const query = new URLSearchParams(window.location.search);
  const code = query.get("code");
  if (!code) {
    restoreProducerSession();
    return;
  }
  const expectedState = sessionStorage.getItem(oauthStateKey);
  const verifier = sessionStorage.getItem(oauthVerifierKey);
  if (!expectedState || !verifier || query.get("state") !== expectedState) {
    clearProducerSession();
    throw new Error("The sign-in response could not be verified. Please sign in again.");
  }
  const body = new URLSearchParams({
    grant_type: "authorization_code",
    client_id: cognitoClientId,
    code,
    redirect_uri: callbackUrl(),
    code_verifier: verifier,
  });
  const response = await fetch(`${cognitoDomain}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
  if (!response.ok) throw new Error("Sign-in token exchange failed. Please try again.");
  const payload = await response.json();
  const session = {
    access_token: payload.access_token,
    expires_at: Date.now() + Number(payload.expires_in || 900) * 1000,
  };
  sessionStorage.setItem(authSessionKey, JSON.stringify(session));
  sessionStorage.removeItem(oauthStateKey);
  sessionStorage.removeItem(oauthVerifierKey);
  state.producerAccessToken = session.access_token;
  window.history.replaceState({}, "", `${window.location.pathname}${window.location.hash}`);
}

async function signInProducer() {
  const oauthState = randomUrlToken();
  const verifier = randomUrlToken(48);
  sessionStorage.setItem(oauthStateKey, oauthState);
  sessionStorage.setItem(oauthVerifierKey, verifier);
  const authorize = new URL(`${cognitoDomain}/login`);
  authorize.search = new URLSearchParams({
    client_id: cognitoClientId,
    response_type: "code",
    scope: "openid",
    redirect_uri: callbackUrl(),
    state: oauthState,
    code_challenge_method: "S256",
    code_challenge: await sha256Base64Url(verifier),
  });
  window.location.assign(authorize.toString());
}

function signOutProducer() {
  clearProducerSession();
  const logout = new URL(`${cognitoDomain}/logout`);
  logout.search = new URLSearchParams({ client_id: cognitoClientId, logout_uri: callbackUrl() });
  window.location.assign(logout.toString());
}

function completedLockedRun() {
  if (state.demoJob?.state !== "complete" || !state.demoJob.result_run_id) return null;
  return state.runs.find((run) => (
    run.status === "complete" && run.run_id === state.demoJob.result_run_id
  )) || null;
}

function configureCompletedReplay() {
  const run = completedLockedRun();
  nodes.completedReplay.hidden = !run;
  if (!run) return;

  const isLive = String(run.episode_ref || "").startsWith("1011-stage-e-");
  nodes.completedReplayHeading.textContent = isLive
    ? "Replay the completed live workflow"
    : "Replay the completed local workflow";
  nodes.completedReplayMessage.textContent = isLive
    ? "This replays the recorded stages from the completed live review. It does not start a new job, database write, or model call."
    : "This replays the recorded stages from the completed local fixture. It does not start a server request or model call.";
  nodes.judgeActionLabel.textContent = "Replay the workflow";
  nodes.judgeActionDetail.textContent = "Walk through the completed review without another model call.";
  nodes.producerReplay.disabled = state.replayActive;
}

function replayStageState(activeIndex) {
  return completedReplayStages.map((stage, index) => ({
    ...stage,
    status: index < activeIndex ? "complete" : index === activeIndex ? "running" : "pending",
  }));
}

async function replayCompletedWorkflow() {
  const run = completedLockedRun();
  if (!run || state.replayActive || !state.runCache.has(run.run_id)) return;

  state.replayActive = true;
  nodes.producerReplay.disabled = true;
  nodes.producerReplay.textContent = "Replaying…";
  nodes.producerHeading.textContent = "Replay the completed locked review";
  nodes.producerForm.hidden = true;
  nodes.workflowProgress.hidden = false;
  nodes.workflowTelemetry.hidden = true;
  nodes.workflowMode.textContent = "Completed workflow replay";
  nodes.workflowHeading.textContent = "Replaying prior execution";
  nodes.workflowNotice.textContent =
    "Paced walkthrough only — no new review job, database write, or model call is occurring.";
  nodes.openFindings.hidden = true;
  setReportContext(
    "current",
    "Completed run replay",
    "Walking through the recorded stages from the completed review — no new model call."
  );

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  for (let index = 0; index < completedReplayStages.length; index += 1) {
    replace(
      nodes.workflowStages,
      ...replayStageState(index).map((stage) => workflowStage({
        ...stage,
        receipt_text: stage.status === "running" ? "Replay step" : undefined,
      }))
    );
    if (!reducedMotion) await new Promise((resolve) => window.setTimeout(resolve, 650));
  }
  replace(
    nodes.workflowStages,
    ...completedReplayStages.map((stage) => workflowStage({
      ...stage,
      status: "complete",
      receipt_text: "Recorded completion",
    }))
  );
  nodes.stageHistorySummary.textContent = "Completed review walkthrough · no live work performed";

  state.selectedRunId = run.run_id;
  state.run = state.runCache.get(run.run_id);
  state.selectedFindingIndex = null;
  renderRuns();
  renderRun();
  nodes.workflowHeading.textContent = "Replay complete";
  nodes.workflowNotice.textContent =
    "This was a replay of the completed review. The actual four-finding report is selected below.";
  nodes.openFindings.hidden = false;
  nodes.openFindings.textContent = "View completed findings";
  nodes.producerReplay.textContent = "Replay again";
  state.replayActive = false;
  nodes.producerReplay.disabled = false;
  setReportContext(
    "current",
    "Replay complete",
    "The actual completed run is selected. The original example remains available in Review runs."
  );
}

async function loadProducerDemo() {
  // A Stage D-only build has a report origin but no authenticated producer configuration.
  if (apiBase && !authConfigured) {
    nodes.producerDemo.hidden = true;
    return;
  }
  nodes.producerDemo.hidden = false;
  nodes.producerAuth.hidden = !authConfigured;
  nodes.producerForm.hidden = authConfigured && !state.producerAccessToken;
  if (authConfigured && !state.producerAccessToken) return;
  try {
    state.visitorToken = sessionStorage.getItem(visitorSessionKey);
    const data = authConfigured
      ? await requestProducerJson("/api/demo/scenario")
      : await requestLocalProducerJson("/api/demo/scenario");
    if (data.visitor_token) {
      state.visitorToken = data.visitor_token;
      sessionStorage.setItem(visitorSessionKey, state.visitorToken);
    }
    state.scenario = data.scenario;
    state.demoJob = data.job || null;
    state.campaign = data.campaign || null;
    nodes.producerShow.value = state.scenario.show;
    nodes.producerTitle.value = state.scenario.title;
    nodes.producerArchive.value = `${state.scenario.archive_episode_count} synthetic aired episodes`;
    nodes.producerChecks.value = state.scenario.checks.join(" · ");
    nodes.producerPreview.value = state.scenario.script || state.scenario.preview;
    nodes.producerCampaign.value = state.campaign
      ? `${state.campaign.remaining_executions} of ${state.campaign.maximum_executions} live runs remain`
      : "Bounded campaign";
    nodes.producerIntegrity.textContent =
      `Server-pinned fixture ${state.scenario.fixture_sha256_prefix} · browser edits are never accepted`;
    if (authConfigured) {
      nodes.producerAuthHeading.textContent = "Judge access verified";
      nodes.producerAuthMessage.textContent =
        "This session can start only the server-pinned synthetic review. Tokens remain in this browser tab.";
      nodes.producerSignIn.hidden = true;
      nodes.producerSignOut.hidden = false;
    }
    if (state.demoJob) {
      nodes.producerForm.hidden = true;
      nodes.workflowProgress.hidden = false;
      renderWorkflow();
      if (state.demoJob.state === "complete" && state.demoJob.result_run_id) {
        await promoteCompletedReport(state.demoJob.result_run_id);
      } else if (!["complete", "failed"].includes(state.demoJob.state)) {
        setReportContext(
          "previous",
          "New review in progress",
          "The completed example remains available while the new locked sample is safely processed."
        );
        await pollWorkflow();
      } else {
        setReportContext(
          "previous",
          "Completed example preserved",
          "The locked review stopped safely. The completed example below remains available."
        );
      }
    } else {
      nodes.producerHeading.textContent = "Start your assigned synthetic review";
      nodes.producerForm.hidden = false;
      nodes.workflowProgress.hidden = true;
      setReportContext(
        "previous",
        "Completed example",
        authConfigured
          ? "Your different locked sample has not been run yet. Start it to add a second review."
          : "A different locked sample is ready above. Run it to add a second review."
      );
    }
  } catch (error) {
    if (authConfigured) {
      nodes.producerAuthHeading.textContent = "Judge session unavailable";
      nodes.producerAuthMessage.textContent = error.message;
      nodes.producerSignIn.hidden = false;
      nodes.producerSignOut.hidden = true;
      nodes.producerForm.hidden = true;
    } else {
      nodes.producerDemo.hidden = true;
    }
  }
}

async function startProducerDemo(event) {
  event.preventDefault();
  if (!state.scenario) return;
  nodes.producerSubmit.disabled = true;
  nodes.producerSubmit.textContent = "Starting review…";
  nodes.workflowProgress.hidden = false;
  setReportContext(
    "previous",
    "New review in progress",
    authConfigured
      ? "The completed example remains available while the new authenticated review is safely processed."
      : "The completed example remains available while the different local sample is replayed."
  );
  nodes.workflowNotice.textContent = authConfigured
    ? "Validating the immutable scenario with the authenticated demo service..."
    : "Validating the immutable scenario with the local demo server...";
  try {
    const request = authConfigured
      ? requestProducerJson
      : requestLocalProducerJson;
    const nickname = nodes.producerNickname.value.trim();
    const data = await request("/api/demo/reviews", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scenario_id: state.scenario.scenario_id,
        ...(nickname ? { nickname } : {}),
      }),
    });
    state.demoJob = data.job;
    state.campaign = data.campaign || state.campaign;
    if (state.campaign) {
      nodes.producerCampaign.value =
        `${state.campaign.remaining_executions} of ${state.campaign.maximum_executions} live runs remain`;
    }
    renderWorkflow();
    await pollWorkflow();
  } catch (error) {
    nodes.workflowHeading.textContent = "The sample review could not start";
    nodes.workflowNotice.textContent = error.message;
    nodes.producerSubmit.disabled = false;
    nodes.producerSubmit.textContent = "Try again";
  }
}

async function pollWorkflow() {
  while (!["complete", "failed"].includes(state.demoJob?.state)) {
    await new Promise((resolve) => window.setTimeout(resolve, authConfigured ? 5000 : 650));
    try {
      const path = `/api/demo/jobs/${encodeURIComponent(state.demoJob.job_id)}`;
      const data = authConfigured
        ? await requestProducerJson(path)
        : await requestLocalProducerJson(path);
      state.demoJob = data.job;
      renderWorkflow();
    } catch (error) {
      nodes.workflowHeading.textContent = "Progress became unavailable";
      nodes.workflowNotice.textContent = error.message;
      nodes.producerSubmit.disabled = false;
      nodes.producerSubmit.textContent = "Resume sample review";
      return;
    }
  }
  if (state.demoJob.state === "complete" && state.demoJob.result_run_id) {
    await promoteCompletedReport(state.demoJob.result_run_id);
  } else if (state.demoJob.state === "failed") {
    setReportContext(
      "previous",
      "Completed example preserved",
      "The new review stopped safely. The completed example below remains available."
    );
  }
}

function renderWorkflow() {
  const job = state.demoJob;
  if (!job) return;
  nodes.producerHeading.textContent = job.state === "complete"
    ? "Review the completed locked sample"
    : job.state === "failed"
      ? "Review the locked sample status"
      : "Watch the locked review run";
  nodes.workflowMode.textContent = job.mode === "live_execution"
    ? "Live execution"
    : job.mode === "synthetic_fixture_replay"
      ? "Synthetic fixture replay"
      : "Unknown execution mode";
  nodes.workflowHeading.textContent = job.state === "complete"
    ? "This locked review is complete"
    : job.state === "failed"
      ? "The locked review stopped safely"
      : "New locked review in progress";
  nodes.workflowNotice.textContent = job.notice;
  renderTelemetry(job.telemetry);
  const historyByStage = new Map((job.stage_history || []).map((item) => [item.key, item]));
  replace(
    nodes.workflowStages,
    ...job.stages.map((stage) => workflowStage(stage, historyByStage.get(stage.key)))
  );
  const retained = job.stages.filter((stage) => stage.status === "complete").length;
  nodes.stageHistorySummary.textContent = retained
    ? `${retained} of ${job.stages.length} completion states retained`
    : "Waiting for the first retained completion";
  nodes.openFindings.hidden = job.state !== "complete" || !job.result_run_id;
  const terminal = ["complete", "failed"].includes(job.state);
  nodes.producerSubmit.disabled = !terminal || job.state === "complete";
  nodes.producerSubmit.textContent = job.state === "complete"
    ? "Review already completed"
    : job.state === "failed" ? "Review stopped safely" : "Review running...";
}

function renderTelemetry(telemetry) {
  if (!telemetry || !state.scenario) {
    nodes.workflowTelemetry.hidden = true;
    return;
  }
  nodes.workflowTelemetry.hidden = false;
  const stage = state.demoJob?.stages?.find((item) => item.key === telemetry.active_check);
  const progress = telemetry.unit_total > 0
    ? ` · ${formatNumber(telemetry.unit_cursor)} of ${formatNumber(telemetry.unit_total)} units complete`
    : "";
  nodes.telemetryActivity.textContent = `${stage?.label || "Preparing review"}${progress}`;
  nodes.telemetryMemory.textContent =
    `${formatNumber(state.scenario.archive_episode_count)} indexed synthetic episodes · CockroachDB vector memory`;
  nodes.telemetryModel.textContent = telemetry.model ? friendlyModel(telemetry.model) : "Not called yet";
  nodes.telemetryModel.title = telemetry.model || "";
  nodes.telemetryCalls.textContent = formatNumber(telemetry.model_calls);
  nodes.telemetryTokens.textContent =
    `${formatNumber(telemetry.input_tokens)} in / ${formatNumber(telemetry.output_tokens)} out`;
  nodes.telemetryLatency.textContent = `${(Number(telemetry.provider_latency_ms || 0) / 1000).toFixed(1)}s`;
  nodes.telemetryRetries.textContent = formatNumber(telemetry.recovered_retries);
  nodes.telemetryReasoning.textContent = telemetry.reasoning_mode === "standard"
    ? "Standard · no extended thinking"
    : labelStatus(telemetry.reasoning_mode);
  nodes.telemetryUpdated.textContent = formatDate(telemetry.last_updated_at);
}

function friendlyModel(modelId) {
  const value = String(modelId);
  if (value.includes("claude-haiku-4-5")) return "Claude Haiku 4.5";
  if (value.includes("claude-sonnet-4-5")) return "Claude Sonnet 4.5";
  if (value.includes("claude-sonnet-4")) return "Claude Sonnet 4";
  return value;
}

function formatNumber(value) {
  return new Intl.NumberFormat().format(Number(value || 0));
}

function workflowStage(stage, history = null) {
  const receipt = stage.receipt_text || (
    history?.timing === "recorded_transition" && history.completed_at
      ? `Recorded ${formatClock(history.completed_at)}`
      : history?.timing === "replay_schedule"
        ? `Replay ${formatClock(history.completed_at)}`
        : stage.status === "complete"
          ? "Completion retained"
          : stage.status === "running" ? "In progress" : "Waiting"
  );
  return element("li", { className: `workflow-stage ${stage.status}` }, [
    element("span", {
      className: "stage-marker",
      text: stage.status === "complete" ? "✓" : stage.status === "running" ? "●" : "○",
      attrs: { "aria-hidden": "true" },
    }),
    element("div", {}, [
      element("div", { className: "stage-label", text: stage.label }),
      element("p", { text: stage.safe_detail }),
      element("span", { className: "stage-receipt", text: receipt }),
    ]),
  ]);
}

function formatClock(value) {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "time unavailable";
  return parsed.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
}

async function openDemoFindings() {
  const runId = state.demoJob?.result_run_id || completedLockedRun()?.run_id;
  if (!runId) return;
  await selectRun(runId);
  setMobilePane("findings", { scroll: true });
  if (!isMobileLayout()) nodes.workspace.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function promoteCompletedReport(runId) {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    await loadRuns(runId);
    if (state.runs.some((run) => run.run_id === runId)) {
      setReportContext(
        "current",
        "New review added",
        "The new run is selected. The original completed example remains available in Review runs."
      );
      return;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 750));
  }
  setReportContext(
    "pending",
    "Review complete — publishing result",
    "The trusted job completed, but its read-only report is not visible yet. Refresh shortly; no result is being fabricated."
  );
}

function formatDate(value) {
  if (!value) return "Time unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

function labelStatus(status) {
  return String(status || "unknown").replaceAll("_", " ");
}

function displayRunTitle(run) {
  if (run.draft_title) return run.draft_title;
  if (String(run.episode_ref || "").startsWith("1011-stage-e-")) return "The Verification Tax";
  if (String(run.episode_ref || "").startsWith("1010-stage-e-")) return "The Provenance Trap";
  const episodeNumber = String(run.episode_ref || "").match(/^(\d{3,})/)?.[1];
  return episodeNumber ? `Synthetic review ${episodeNumber}` : "Synthetic review";
}

function isCurrentVisitorRun(run) {
  return state.demoJob?.state === "complete" && state.demoJob.result_run_id === run.run_id;
}

function findingHeadline(finding) {
  if (finding.check === "C1") return "Prior coverage may need acknowledgment";
  if (finding.check === "C2") return "Contradiction with a prior episode";
  if (finding.check === "C4") {
    return String(finding.message || "Style issue")
      .split(/\s+Offending text:|\s+Used \d+ times/)[0]
      .replace(/\.$/, "");
  }
  return `${checkNames[finding.check] || "Editorial"} finding`;
}

function traceChip(status, sourcesLinked = true) {
  const detailRequired = status === "detail_required";
  return element("span", {
    className: `trace-chip ${
      status === "complete" ? "" : detailRequired ? "detail-required" : sourcesLinked ? "evidence-linked" : "partial"
    }`.trim(),
    text: status === "complete"
      ? "Audit trace complete"
      : detailRequired
        ? "Open for evidence"
        : sourcesLinked
          ? "Core evidence linked"
          : "Source review needed",
  });
}

function runRoleChip(run) {
  const isNew = isCurrentVisitorRun(run);
  return element("span", {
    className: `run-role-chip ${isNew ? "current" : "example"}`,
    text: isNew ? "Just processed" : "Completed example",
  });
}

async function loadRuns(preferredRunId = null) {
  try {
    const data = await requestJson(apiPath("/api/runs"));
    state.runs = data.runs || [];
    if (data.source?.notice) nodes.sourceNotice.textContent = data.source.notice;
    renderRuns();
    if (state.runs.length) {
      const selected = state.runs.some((run) => run.run_id === preferredRunId)
        ? preferredRunId
        : state.runs[0].run_id;
      await selectRun(selected);
    }
    configureCompletedReplay();
  } catch (error) {
    nodes.runsState.textContent = `Could not load review runs: ${error.message}`;
    nodes.sourceNotice.textContent = "Read-only report source unavailable. No review data is being shown.";
  }
}

function renderRuns() {
  nodes.runCount.textContent = state.runs.length;
  nodes.runsState.textContent = state.runs.length ? "" : "No review runs are available.";
  replace(nodes.runsList, ...state.runs.map(runButton));
}

function runButton(run) {
  const button = element("button", {
    className: "run-card",
    attrs: {
      type: "button",
      "aria-current": run.run_id === state.selectedRunId ? "true" : "false",
    },
  });
  button.addEventListener("click", async () => {
    await selectRun(run.run_id);
    setMobilePane("findings", { scroll: true });
  });
  const title = displayRunTitle(run);
  const severity = run.summary?.by_severity || {};
  button.append(
    element("div", { className: "run-card-inner" }, [
      element("div", { className: "card-topline" }, [
        element("span", { className: "status-badge", text: labelStatus(run.status) }),
        runRoleChip(run),
      ]),
      element("h3", { text: title }),
      element("div", { className: "run-reference", text: run.episode_ref }),
      element("p", { text: formatDate(run.started_at) }),
      element("div", { className: "run-meta" }, [
        element("span", { text: `${run.summary?.total || 0} findings` }),
        element("span", { text: `${severity.error || 0} errors` }),
        run.resumed ? element("span", { text: "Resumed" }) : null,
      ]),
    ])
  );
  return button;
}

async function selectRun(runId) {
  state.selectedRunId = runId;
  state.selectedFindingIndex = null;
  nodes.queueState.textContent = "Loading the editorial finding queue…";
  replace(nodes.findingList);
  renderRuns();
  try {
    const cached = state.runCache.get(runId);
    if (cached) {
      state.run = cached;
    } else {
      const data = await requestJson(apiPath(`/api/runs/${encodeURIComponent(runId)}`));
      state.run = data.run;
      state.runCache.set(runId, state.run);
    }
    nodes.sourceNotice.textContent = state.run.source.notice;
    renderRun();
  } catch (error) {
    state.run = null;
    nodes.queueState.textContent = `Could not load this review: ${error.message}`;
  }
}

function renderRun() {
  const run = state.run;
  const severity = run.summary.by_severity;
  const sourcesLinked = run.findings.every((finding) => (finding.citations || []).length > 0);
  replace(
    nodes.runHeader,
    element("p", { className: "section-kicker", text: "Selected review" }),
    element("div", { className: "trace-title-row" }, [
      element("h2", {
        text: displayRunTitle(run),
        attrs: { id: "queue-heading" },
      }),
      traceChip(run.trace_status, sourcesLinked),
    ]),
    element("div", { className: "run-reference", text: run.episode_ref }),
    element("div", { className: "run-facts" }, [
      element("span", { text: labelStatus(run.status) }),
      element("span", { text: formatDate(run.started_at) }),
      element("span", { text: `${run.summary.total} findings` }),
      element("span", { text: `${severity.error || 0} errors` }),
      run.resumed ? element("span", { text: "Resumed from checkpoint" }) : null,
    ])
  );
  nodes.filters.hidden = false;
  renderFindings();
}

function filteredFindings() {
  if (!state.run) return [];
  return state.run.findings
    .map((finding, index) => ({ finding, index }))
    .filter(({ finding }) => state.severity === "all" || finding.severity === state.severity)
    .filter(({ finding }) => state.check === "all" || finding.check === state.check);
}

function renderFindings() {
  const matches = filteredFindings();
  nodes.queueState.textContent = matches.length
    ? ""
    : state.run.findings.length
      ? "No findings match the active filters."
      : "No configured check produced a finding. This does not establish that the draft is factually correct.";
  replace(nodes.findingList, ...matches.map(({ finding, index }) => findingButton(finding, index)));
  if (matches.length && state.selectedFindingIndex === null) selectFinding(matches[0].index);
  if (!matches.length) renderNoFinding();
}

function findingButton(finding, index) {
  const button = element("button", {
    className: `finding-card ${finding.severity}`,
    attrs: {
      type: "button",
      "aria-current": index === state.selectedFindingIndex ? "true" : "false",
    },
  });
  button.addEventListener("click", () => {
    selectFinding(index);
    setMobilePane("evidence", { scroll: true });
  });
  button.append(
    element("div", { className: "finding-card-inner" }, [
      element("div", { className: "finding-meta" }, [
        element("span", {
          className: `severity-label ${finding.severity}`,
          text: `${finding.severity} · ${checkNames[finding.check] || "Check"} (${finding.check})`,
        }),
        element("span", {
          className: `trace-chip ${
            finding.trace.status === "complete" ? "" : (finding.citations || []).length ? "evidence-linked" : "partial"
          }`.trim(),
          text: finding.trace.status === "complete"
            ? "Audit trace complete"
            : (finding.citations || []).length
              ? "Source linked"
              : "Source needed",
        }),
      ]),
      element("h3", { text: findingHeadline(finding) }),
      element("p", { className: "finding-excerpt", text: finding.draft_excerpt || "Draft excerpt unavailable" }),
    ])
  );
  return button;
}

function selectFinding(index) {
  state.selectedFindingIndex = index;
  renderFindingsListOnly();
  renderFinding(state.run.findings[index]);
}

function renderFindingsListOnly() {
  const matches = filteredFindings();
  replace(nodes.findingList, ...matches.map(({ finding, index }) => findingButton(finding, index)));
}

function renderNoFinding() {
  replace(
    nodes.findingDetail,
    element("div", { className: "detail-empty" }, [
      element("p", { className: "section-kicker", text: "Finding trace" }),
      element("h2", { text: "No finding selected" }),
      element("p", { text: "Adjust the filters or choose another review run." }),
    ])
  );
}

function renderFinding(finding) {
  const heading = `${checkNames[finding.check] || "Finding"} (${finding.check})`;
  replace(
    nodes.findingDetail,
    element("header", { className: "detail-header" }, [
      element("div", { className: "finding-meta" }, [
        element("span", {
          className: `severity-label ${finding.severity}`,
          text: finding.severity,
        }),
        element("span", {
          className: `trace-chip ${
            finding.trace.status === "complete" ? "" : (finding.citations || []).length ? "evidence-linked" : "partial"
          }`.trim(),
          text: finding.trace.status === "complete"
            ? "Audit trace complete"
            : (finding.citations || []).length
              ? "Source linked"
              : "Source needed",
        }),
      ]),
      element("h2", { className: "detail-title", text: heading, attrs: { id: "detail-heading" } }),
      element("p", { className: "detail-message", text: finding.message }),
      finding.draft_excerpt
        ? element("blockquote", { className: "draft-quote", text: finding.draft_excerpt })
        : null,
    ]),
    evidencePath(finding),
    citationsSection(finding),
    candidateSection(finding),
    decisionSection(finding),
    reviewerOutcomeSection(finding),
    auditDetailsSection(finding)
  );
}

function evidencePath(finding) {
  const citation = (finding.citations || [])[0];
  const source = citation?.episode_id !== undefined
    ? `Episode ${citation.episode_id}${citation.segment_id ? ` · segment ${citation.segment_id}` : ""}`
    : citation?.rule_id !== undefined
      ? `Style rule ${citation.rule_id}`
      : "No citation recorded";
  const trace = finding.trace.status === "complete"
    ? "Full audit trace recorded"
    : (finding.citations || []).length
      ? "Core evidence recorded"
      : "Source needs review";
  const steps = [
    ["Draft evidence", finding.draft_seq !== null && finding.draft_seq !== undefined
      ? `Segment ${finding.draft_seq}` : "Excerpt recorded"],
    ["Check applied", `${checkNames[finding.check] || "Editorial check"} (${finding.check})`],
    [finding.rule_id ? "Recorded rule" : "Recorded source", source],
    ["Evidence status", trace],
  ];
  return element("section", { className: "evidence-path", attrs: { "aria-label": "Finding evidence path" } },
    steps.map(([label, value], index) => element("div", { className: "evidence-step" }, [
      element("span", { className: "evidence-step-number", text: index + 1, attrs: { "aria-hidden": "true" } }),
      element("div", {}, [
        element("span", { className: "evidence-step-label", text: label }),
        element("strong", { text: value }),
      ]),
    ]))
  );
}

function citationsSection(finding) {
  const citations = finding.citations || [];
  const list = element("ul", { className: "citation-list" });
  if (!citations.length) {
    list.append(element("li", { className: "unavailable-card", text: "No source citation was recorded." }));
  } else {
    for (const citation of citations) list.append(citationCard(citation));
  }
  return element("section", { className: "trace-section" }, [
    element("div", { className: "trace-title-row" }, [
      element("h3", { text: finding.rule_id ? "Rule citation" : "Cited source" }),
      element("span", {
        className: `trace-chip ${citations.length ? "evidence-linked" : "partial"}`,
        text: citations.length ? (finding.rule_id ? "Rule recorded" : "Source recorded") : "Source missing",
      }),
    ]),
    list,
  ]);
}

function citationCard(citation) {
  if (citation.episode_id === undefined) {
    return element("li", { className: "citation-card" }, [
      element("div", { className: "citation-label", text: `Style rule ${citation.rule_id ?? "unknown"}` }),
      element("div", { className: "citation-meta", text: "Deterministic rule match" }),
      citation.span ? element("blockquote", { className: "citation-quote", text: citation.span }) : null,
    ]);
  }
  const identity = [
    citation.segment_id
      ? `segment ${citation.segment_id}`
      : citation.seq !== undefined
        ? `archive segment ${citation.seq}`
        : null,
    citation.claim_id ? `claim ${citation.claim_id}` : null,
    citation.speaker || null,
    citation.similarity !== undefined ? `similarity ${Number(citation.similarity).toFixed(2)}` : null,
  ].filter(Boolean).join(" · ");
  return element("li", { className: "citation-card" }, [
    element("div", {
      className: "citation-label",
      text: `Episode ${citation.episode_id}${citation.episode_title ? ` — ${citation.episode_title}` : ""}`,
    }),
    element("div", { className: "citation-meta", text: identity || "Episode-level source citation" }),
    citation.prior_claim || citation.quote
      ? element("blockquote", { className: "citation-quote", text: citation.prior_claim || citation.quote })
      : null,
  ]);
}

function candidateSection(finding) {
  const candidateSet = finding.trace.candidate_set;
  if (candidateSet.status !== "available") return null;
  const content = candidateSet.items.length
    ? candidateList(candidateSet.items)
    : element("div", { className: "citation-card", text: "No retrieval candidates met the persisted selection policy." });
  return element("section", { className: "trace-section" }, [
    element("div", { className: "trace-title-row" }, [
      element("h3", { text: "How the source was selected" }),
      element("span", { className: "trace-chip evidence-linked", text: "Candidate set recorded" }),
    ]),
    content,
  ]);
}

function candidateList(items) {
  const list = element("ol", { className: "citation-list" });
  for (const item of items) {
    list.append(
      element("li", { className: "citation-card" }, [
        element("div", { className: "citation-label", text: `Rank ${item.rank ?? "?"} · ${item.selected ? "selected" : "not selected"}` }),
        element("div", { className: "citation-meta", text: item.score === undefined ? "Score not recorded" : `Score ${item.score}` }),
        item.rationale ? element("p", { text: item.rationale }) : null,
      ])
    );
  }
  return list;
}

function decisionSection(finding) {
  const trace = finding.trace;
  const events = trace.decision.events || [];
  const list = element("ul", { className: "audit-list" });
  if (events.length) {
    for (const event of events) list.append(auditCard(event));
  }

  const values = trace.configuration.values || {};
  const config = element("ul", { className: "config-list" });
  for (const [key, value] of Object.entries(values)) {
    config.append(
      element("li", {}, [
        element("span", { className: "config-key", text: key.replaceAll("_", " ") }),
        element("span", { className: "config-value", text: value }),
      ])
    );
  }

  if (!events.length && !config.childElementCount) {
    if (finding.check !== "C4") return null;
    return element("section", { className: "trace-section" }, [
      element("div", { className: "trace-title-row" }, [
        element("h3", { text: "How this was detected" }),
        element("span", { className: "trace-chip evidence-linked", text: "Deterministic rule" }),
      ]),
      element("p", {
        text: "The quoted draft span matched the recorded house-style rule directly. Retrieval ranking was not required for this check.",
      }),
    ]);
  }

  return element("section", { className: "trace-section" }, [
    element("div", { className: "trace-title-row" }, [
      element("h3", { text: "Recorded run information" }),
      element("span", {
        className: `trace-chip ${trace.decision.status === "direct" ? "" : "detail-required"}`,
        text: trace.decision.status === "direct" ? "Finding linked" : "Run-level record",
      }),
    ]),
    element("p", {
      text: events.length
        ? "These sanitized model records belong to this review run. A direct finding-to-event link is listed under additional audit details when it has not yet been recorded."
        : "The configuration below was recorded for this review run.",
    }),
    list,
    config.childElementCount ? config : null,
  ]);
}

function auditCard(event) {
  const detail = event.detail || {};
  const tokens = (detail.input_tokens ?? null) !== null
    ? `${detail.input_tokens} input / ${detail.output_tokens ?? 0} output tokens`
    : "Token counts not recorded";
  return element("li", { className: "audit-card" }, [
    element("div", { className: "audit-action", text: event.action || "Audit event" }),
    element("div", { className: "audit-meta", text: `${event.model || "No model"} · ${formatDate(event.timestamp)}` }),
    element("div", { className: "audit-meta", text: detail.prompt_hash ? `${tokens} · prompt hash ${detail.prompt_hash}` : tokens }),
  ]);
}

function reviewerOutcomeSection(finding) {
  const trace = finding.trace;
  const disposition = trace.reviewer_disposition;
  if (!disposition || disposition.status === "unavailable") return null;
  return element("section", { className: "trace-section" }, [
    element("div", { className: "trace-title-row" }, [
      element("h3", { text: "Editorial outcome" }),
      element("span", { className: "trace-chip evidence-linked", text: "Reviewer recorded" }),
    ]),
    element("ul", { className: "citation-list" }, [
      element("li", {
        className: "citation-card",
        text: `Reviewer disposition: ${disposition.disposition}${disposition.safe_context ? ` — ${disposition.safe_context}` : ""}`,
      }),
    ]),
  ]);
}

function auditDetailsSection(finding) {
  const trace = finding.trace;
  const revision = trace.code_revision;
  const disposition = trace.reviewer_disposition;
  const gaps = trace.limitations || [];
  if (trace.status === "complete" && !gaps.length) return null;
  const list = element("ul", { className: "limitation-list" });
  for (const limitation of gaps) {
    list.append(element("li", { text: limitation }));
  }
  const facts = element("ul", { className: "audit-boundary-list" }, [
    element("li", {
      text: revision
        ? `Code revision: ${revision.git_sha}${revision.dirty ? " (local changes present)" : ""}`
        : "Code revision is not attached to this finding record.",
    }),
    element("li", {
      text: disposition?.status === "unavailable"
        ? "Private reviewer workflow is planned; no reviewer decision is claimed for this finding."
        : `Reviewer disposition: ${disposition?.disposition || disposition?.status || "recorded"}.`,
    }),
    element("li", {
      text: trace.evidence_ref
        ? `Redacted evidence reference: ${trace.evidence_ref}`
        : "A redacted evidence reference is not attached to this finding record.",
    }),
  ]);
  return element("details", { className: "trace-disclosure" }, [
    element("summary", {}, [
      element("span", { text: "Additional audit details" }),
      element("span", {
        className: "trace-chip detail-required",
        text: `${gaps.length} ${gaps.length === 1 ? "planned field" : "planned fields"}`,
      }),
    ]),
    element("p", {
      text: "The finding and its cited evidence are inspectable above. These additional provenance fields are not yet complete and are not being inferred or fabricated.",
    }),
    facts,
    list,
  ]);
}

nodes.severityFilter.addEventListener("change", (event) => {
  state.severity = event.target.value;
  state.selectedFindingIndex = null;
  renderFindings();
});

nodes.checkFilter.addEventListener("change", (event) => {
  state.check = event.target.value;
  state.selectedFindingIndex = null;
  renderFindings();
});

nodes.producerForm.addEventListener("submit", startProducerDemo);
nodes.openFindings.addEventListener("click", openDemoFindings);
nodes.producerSignIn.addEventListener("click", signInProducer);
nodes.producerSignOut.addEventListener("click", signOutProducer);
nodes.producerReplay.addEventListener("click", replayCompletedWorkflow);
nodes.mobileSeeResult.addEventListener("click", () => setMobilePane("findings", { scroll: true }));
nodes.mobileRunSample.addEventListener("click", showProducerAction);
nodes.mobileNavRuns.addEventListener("click", () => setMobilePane("runs", { scroll: true }));
nodes.mobileNavFindings.addEventListener("click", () => setMobilePane("findings", { scroll: true }));
nodes.mobileNavEvidence.addEventListener("click", () => setMobilePane("evidence", { scroll: true }));
nodes.mobileBackRuns.addEventListener("click", () => setMobilePane("runs", { scroll: true }));
nodes.mobileBackFindings.addEventListener("click", () => setMobilePane("findings", { scroll: true }));
if (typeof mobileMedia.addEventListener === "function") {
  mobileMedia.addEventListener("change", syncResponsiveDisclosures);
} else {
  mobileMedia.addListener(syncResponsiveDisclosures);
}

async function initialize() {
  syncResponsiveDisclosures();
  setMobilePane(state.mobilePane);
  try {
    await exchangeAuthorizationCode();
  } catch (error) {
    nodes.producerDemo.hidden = false;
    nodes.producerAuth.hidden = false;
    nodes.producerAuthHeading.textContent = "Sign-in could not be completed";
    nodes.producerAuthMessage.textContent = error.message;
  }
  await Promise.all([loadRuns(), loadProducerDemo()]);
}

initialize();
