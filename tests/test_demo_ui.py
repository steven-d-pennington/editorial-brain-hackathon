"""Static UI contract checks that require no Node/browser dependency."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"


class _Document(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.scripts: list[str] = []
        self.stylesheets: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(str(values["id"]))
        if tag == "script" and values.get("src"):
            self.scripts.append(str(values["src"]))
        if tag == "link" and values.get("rel") == "stylesheet" and values.get("href"):
            self.stylesheets.append(str(values["href"]))


def test_ui_entry_point_has_the_three_mvp_surfaces():
    parser = _Document()
    parser.feed((UI / "index.html").read_text(encoding="utf-8"))

    assert {
        "api-base",
        "producer-api-base",
        "cognito-domain",
        "cognito-client-id",
        "producer-demo",
        "producer-auth",
        "completed-replay",
        "producer-replay",
        "producer-form",
        "memory-receipt-heading",
        "workflow-stages",
        "workflow-telemetry",
        "telemetry-activity",
        "telemetry-memory",
        "stage-history-summary",
        "report-context",
        "runs-list",
        "finding-list",
        "finding-detail",
    } <= parser.ids
    assert parser.scripts == ["app.js"]
    assert parser.stylesheets == ["styles.css"]
    assert all((UI / asset).is_file() for asset in parser.scripts + parser.stylesheets)


def test_ui_uses_safe_text_rendering_and_presents_trace_gaps_without_looking_broken():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert ".innerHTML" not in script
    assert "textContent" in script
    assert "Additional audit details" in script
    assert "Private reviewer workflow is planned" in script
    assert "Core evidence linked" in script
    assert "Source linked" in script
    assert "Open for evidence" in script
    assert "disposition.safe_context" in script
    assert "Code revision is not attached" in script
    assert "not being inferred or fabricated" in script
    assert "Candidate ranking unavailable" not in script
    assert "Reviewer disposition unavailable" not in script
    assert "Trace partial" not in script
    assert "/api/runs" in script
    assert 'attrs: { id: "queue-heading" }' in script


def test_ui_keeps_technical_references_secondary_and_finding_summaries_concise():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert "function displayRunTitle(run)" in script
    assert "function findingHeadline(finding)" in script
    assert 'element("div", { className: "run-reference", text: run.episode_ref })' in script
    assert 'element("h3", { text: findingHeadline(finding) })' in script
    assert 'return "The Verification Tax"' in script
    assert 'return "The Provenance Trap"' in script


def test_ui_ties_just_processed_and_replay_to_the_current_visitor_job():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert "function isCurrentVisitorRun(run)" in script
    assert "state.demoJob.result_run_id === run.run_id" in script
    assert "function isCurrentLockedRun(run)" not in script
    assert "state.runs.some(isCurrentLockedRun)" not in script
    completed_run = script[script.index("function completedLockedRun"):script.index("function configureCompletedReplay")]
    assert 'state.demoJob?.state !== "complete"' in completed_run
    assert "run.run_id === state.demoJob.result_run_id" in completed_run


def test_ui_replays_a_completed_run_without_new_work_or_fabricated_telemetry():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert "function completedLockedRun()" in script
    assert "function replayCompletedWorkflow()" in script
    assert "completedReplayStages" in script
    assert "Completed workflow replay" in script
    assert "no new review job, database write, or model call is occurring" in script
    assert "state.runCache.has(run.run_id)" in script
    assert "state.demoJob?.result_run_id || completedLockedRun()?.run_id" in script
    assert "nodes.workflowTelemetry.hidden = true" in script
    replay_function = script[
        script.index("async function replayCompletedWorkflow"):
        script.index("async function loadProducerDemo")
    ]
    assert "requestProducerJson" not in replay_function
    assert "requestJson" not in replay_function
    assert "fetch(" not in replay_function
    assert 'id="completed-replay"' in markup
    assert 'id="producer-replay"' in markup


def test_ui_submits_only_the_assigned_scenario_and_private_nickname_and_labels_fixture_replay():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert "scenario_id: state.scenario.scenario_id" in script
    assert "...(nickname ? { nickname } : {})" in script
    assert '"X-Demo-Visitor": state.visitorToken' in script
    assert 'id="producer-nickname"' in markup
    assert 'id="producer-campaign"' in markup
    assert "Complete assigned synthetic script" in markup
    assert "synthetic_fixture_replay" in script
    assert "Synthetic fixture replay" in script
    assert "script_key" not in script
    assert "if (apiBase && !authConfigured)" in script
    assert "code_challenge_method: \"S256\"" in script
    assert "sessionStorage" in script
    assert "localStorage" not in script
    assert "Authorization: `Bearer ${state.producerAccessToken}`" in script
    assert "Completed example" in script
    assert "Just processed" in script
    assert "New review in progress" in script
    assert "New review added" in script
    assert "promoteCompletedReport" in script


def test_ui_renders_safe_live_telemetry_without_raw_reasoning():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert "function renderTelemetry(telemetry)" in script
    assert "CockroachDB vector memory" in script
    assert "units complete" in script
    assert "Standard · no extended thinking" in markup
    assert "Prompts, draft text, model responses, and hidden reasoning are never streamed" in markup
    assert "raw thinking" not in script.lower()
    assert "completion states retained" in script
    assert "Completion retained" in script
    assert "Recorded stage history" in markup


def test_ui_gives_judges_a_calm_path_and_findings_an_evidence_path():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert 'class="judge-path"' in markup
    assert "See the result" in markup
    assert "Inspect the memory" in markup
    assert "Run it live — optional" in markup
    assert "function evidencePath(finding)" in script
    assert "No citation recorded" in script
    assert '"Evidence status", trace' in script
    assert "trace.limitations" in script


def test_ui_explains_the_synthetic_memory_receipt_without_a_public_ingest_surface():
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert "How this memory was built" in markup
    assert "Public synthetic episodes" in markup
    assert "Private S3 archive" in markup
    assert "Ingest Lambda" in markup
    assert "Amazon Bedrock" in markup
    assert "CockroachDB memory" in markup
    assert "9 episodes" in markup
    assert "117 segments" in markup
    assert "115 claims" in markup
    assert "2 vector indexes" in markup
    assert "Titan Text Embeddings V2" in markup
    assert "(1024 dimensions)" in markup
    assert "Claude Haiku 4.5" in markup
    assert "Claude Sonnet 5" not in markup
    assert "<em>Source</em>" in markup
    assert "<em>Live proof</em>" in markup
    assert "cannot upload material or" in markup
    assert "start ingestion" in markup


def test_desktop_review_surfaces_share_the_producer_content_width():
    styles = (UI / "styles.css").read_text(encoding="utf-8")

    assert "--content-max: 1180px;" in styles
    assert styles.count("max-width: var(--content-max);") == 3
    assert styles.count("width: calc(100% - 2rem);") == 2
    assert "margin-inline: auto;" in styles
    assert "border-inline: 1px solid var(--line);" in styles
    assert "margin: 0.9rem auto 0.75rem;" in styles


def test_ui_uses_progressive_disclosure_and_focused_navigation_on_small_screens():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")
    styles = (UI / "styles.css").read_text(encoding="utf-8")

    assert {
        "mobile-see-result",
        "mobile-run-sample",
        "producer-input-details",
        "workflow-details",
        "mobile-nav-runs",
        "mobile-nav-findings",
        "mobile-nav-evidence",
        "mobile-back-runs",
        "mobile-back-findings",
        "runs-panel",
        "queue-panel",
        "detail-panel",
    } <= _ids(markup)
    assert 'window.matchMedia("(max-width: 700px)")' in script
    assert "function setMobilePane" in script
    assert "function syncResponsiveDisclosures" in script
    assert 'state.mobilePane = "findings"' not in script
    assert 'mobilePane: "findings"' in script
    assert '@media (max-width: 1100px)' in styles
    assert '@media (max-width: 700px)' in styles
    assert '.workspace[data-mobile-pane="runs"] .queue-panel' in styles
    assert '.workspace[data-mobile-pane="evidence"] .queue-panel' in styles
    assert "position: sticky;" in styles


def _ids(markup: str) -> set[str]:
    parser = _Document()
    parser.feed(markup)
    return parser.ids


def test_ui_explains_internal_check_codes_without_implying_a_standard_or_scale():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert "About check codes" in markup
    assert "Editorial Brain check families, not severity or confidence levels" in markup
    assert "Continuity — prior coverage" in markup
    assert "Contradiction — conflicting assertions" in markup
    assert "Character consistency — planned" in markup
    assert "Style — house-rule matches" in markup
    assert "Continuity (C1)" in markup
    assert "Contradiction (C2)" in markup
    assert "Style (C4)" in markup
    assert '${checkNames[finding.check] || "Check"} (${finding.check})' in script
    assert '${checkNames[finding.check] || "Finding"} (${finding.check})' in script
