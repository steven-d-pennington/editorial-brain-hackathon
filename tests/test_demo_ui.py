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
        "report-context",
        "runs-list",
        "finding-list",
        "finding-detail",
    } <= parser.ids
    assert parser.scripts == ["app.js"]
    assert parser.stylesheets == ["styles.css"]
    assert all((UI / asset).is_file() for asset in parser.scripts + parser.stylesheets)


def test_ui_uses_safe_text_rendering_and_names_trace_gaps():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert ".innerHTML" not in script
    assert "textContent" in script
    assert "Candidate ranking unavailable" in script
    assert "Reviewer disposition unavailable" in script
    assert "Open for trace" in script
    assert "disposition.safe_context" in script
    assert "Producing Git revision unavailable" in script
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


def test_ui_recognizes_the_completed_locked_run_without_an_authenticated_session():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert "function isCurrentLockedRun(run)" in script
    assert 'startsWith("1011-stage-e-")' in script
    assert "state.runs.some(isCurrentLockedRun)" in script
    assert "The different locked sample has completed and is selected." in script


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


def test_ui_submits_only_the_allowlisted_scenario_and_labels_fixture_replay():
    script = (UI / "app.js").read_text(encoding="utf-8")

    assert 'JSON.stringify({ scenario_id: state.scenario.scenario_id })' in script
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


def test_ui_gives_judges_a_calm_path_and_findings_an_evidence_path():
    script = (UI / "app.js").read_text(encoding="utf-8")
    markup = (UI / "index.html").read_text(encoding="utf-8")

    assert 'class="judge-path"' in markup
    assert "See the result" in markup
    assert "Inspect the memory" in markup
    assert "Run it live — optional" in markup
    assert "function evidencePath(finding)" in script
    assert "No citation recorded" in script
    assert '"Trace boundary", trace' in script
    assert "finding.trace.limitations" in script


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
