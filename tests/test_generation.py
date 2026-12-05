"""M3 acceptance tests with synthetic sources and real persistence."""
import json
from pathlib import Path

import pytest
from test_queue import make_pdf, make_png, make_text, run_child

from academic_notes_automation import queue as queue_module
from academic_notes_automation.content_validation import has_errors, validate_content
from academic_notes_automation.documents import chapter_from_paths
from academic_notes_automation.prompts import effective_settings
from academic_notes_automation.providers import MockProvider, ProviderTimeout
from academic_notes_automation.queue import Queue


@pytest.fixture
def fake_renderer(monkeypatch):
    def render(html, destination, channel, *, width, height):
        make_png(destination, width, height)

    monkeypatch.setattr(queue_module, "render_png", render)


def add(q, root, paths, *, number=1, provider="mock", settings=None, template="academic",
        version="1", pages=None, channel=None):
    chapter = chapter_from_paths(paths, pages, number=number, title=f"Chapter {number}")
    return q.add(chapter, root / "out", provider=provider, template=template,
                 prompt_version=version, prompt_config=settings, channel=channel,
                 render_config={"width": 640, "height": 480})


def response(q, task, ordinal, body="### Definition\n\nA synthetic explanation."):
    return body + "\n\n" + q.generation.preview(task, ordinal)["completion_marker"]


def test_template_snapshot(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    q.generation.add_template("custom", "1", "Master v1")
    t = add(q, tmp_path, [p], template="custom",
            settings={"course_prompt": "Course instructions", "chapter_instructions": "Chapter instructions"})
    q.generation.add_template("custom", "2", "Master v2")
    with pytest.raises(ValueError, match="immutable"):
        q.generation.add_template("custom", "1", "changed")
    assert q.run() == [t]
    preview = q.generation.preview(t, 1)
    assert "Master v1" in preview["prompt"] and "Master v2" not in preview["prompt"]
    assert preview["prompt"].index("Master v1") < preview["prompt"].index("Course instructions")
    assert "Chapter instructions" in preview["prompt"]
    assert q.verify(t)
    manifest = json.loads((Path(q.get(t)["output_dir"]) / "manifest.json").read_text())
    assert manifest["generation"]["snapshot_sha256"] == q.generation.state(t)["sha256"]


@pytest.mark.parametrize("body,code", [
    ("", "EMPTY"), ("unfinished", "INCOMPLETE"),
    ("# Wrong\n\nText\n\nEND", "HEADING_SCOPE"),
    ("Math $x\n\nEND", "MATH_DELIMITER"),
    ("Math \\(x\n\nEND", "MATH_DELIMITER"),
    ("~~~python\nx=1\n\nEND", "FENCE"),
])
def test_validation(body, code):
    assert code in {i["code"] for i in validate_content(body, marker="END", section=True)}


def test_manual_resume_review_and_selective_retry(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    a = make_text(tmp_path / "a.txt", "Alpha")
    b = make_text(tmp_path / "b.md", "Beta")
    t = add(q, tmp_path, [a, b], provider="manual", settings={"require_review": True})
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    assert len(q.generation.sections(t)) == 2
    package = q.generation.export(t, 1, tmp_path / "request.json")
    with pytest.raises(FileExistsError):
        q.generation.export(t, 1, package)
    assert has_errors(q.supply(t, "truncated", 1))
    assert not has_errors(q.supply(t, response(q, t, 1), 1))
    q = Queue(q.database)
    assert q.get(t)["status"] == "Awaiting User"
    assert q.get(t)["output_dir"] is None
    with pytest.raises(ValueError):
        q.generation.approve(t)
    assert not has_errors(q.supply(t, response(q, t, 2, "Second explanation."), 2))
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    assert q.generation.state(t)["review"] == "waiting"
    q.generation.approve(t)
    q.run()
    assert q.verify(t)
    old = q.get(t)
    first_hash = q.generation.sections(t)[0]["body_hash"]
    q.generation.retry_section(t, 2)
    q.run()
    assert q.generation.sections(t)[0]["body_hash"] == first_hash
    assert q.get(t)["output_dir"] == old["output_dir"]
    q.supply(t, response(q, t, 2, "Corrected second explanation."), 2)
    q.run()
    q.generation.approve(t)
    q.run()
    assert q.verify(t)
    assert q.get(t)["output_dir"] != old["output_dir"]
    assert Path(old["output_dir"]).exists()
    assert q.check_integrity()


def test_large_plan_no_truncation_and_retry(tmp_path, fake_renderer, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    text = "Persian فارسی source content.\n" * 170
    p = make_text(tmp_path / "large.txt", text)
    t = add(q, tmp_path, [p], settings={"context_bytes": 4096,
            "output_reserve_bytes": 1200, "max_attempts": 2})
    original = MockProvider.generate
    calls = []

    def interrupted(self, request):
        calls.append(request.marker)
        if request.marker.endswith(":2"):
            raise ProviderTimeout("synthetic timeout")
        return original(self, request)

    monkeypatch.setattr(MockProvider, "generate", interrupted)
    q.run()
    assert q.get(t)["status"] == "Failed"
    sections = q.generation.sections(t)
    assert len(sections) > 2 and sections[0]["body_hash"]
    assert sections[1]["attempts"] == 2
    with q.transaction() as db:
        rows = db.execute("SELECT source FROM generation_sections ORDER BY ordinal").fetchall()
        assert "".join(r[0] for r in rows) == text.strip()
    monkeypatch.setattr(MockProvider, "generate", original)
    q.control(t, "retry")
    q.run()
    assert q.get(t)["status"] == "Completed"
    assert q.generation.sections(t)[0]["attempts"] == 1
    assert q.verify(t)
    for section in q.generation.sections(t):
        preview = q.generation.preview(t, section["ordinal"])
        assert preview["input_bytes"] + preview["output_reserve_bytes"] <= preview["context_bytes"]
    old = q.get(t)
    q.control(t, "rerender", render_config={"width": 800})
    q.run()
    assert q.verify(t)
    assert q.get(t)["markdown_hash"] == old["markdown_hash"]
    assert q.generation.sections(t)[0]["attempts"] == 1
    assert q.run() == []


def test_missing_source_and_context_overflow(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p])
    p.unlink()
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    assert json.loads(q.generation.state(t)["report"])[0]["code"] == "SOURCE_UNAVAILABLE"
    make_text(p, "Example")
    q.generation.resume_source(t)
    q.run()
    assert q.verify(t)
    t2 = add(q, tmp_path, [p], number=2, settings={"context_bytes": 4096,
             "output_reserve_bytes": 1000, "course_prompt": "x" * 6000})
    q.run()
    assert q.get(t2)["status"] == "Failed"
    assert json.loads(q.generation.state(t2)["report"])[0]["code"] == "CONTEXT_BUDGET"
    assert q.get(t2)["output_dir"] is None


def test_plan_tamper_blocks_publication(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "word " * 1200)
    t = add(q, tmp_path, [p], provider="manual",
            settings={"context_bytes": 4096, "output_reserve_bytes": 1000})
    q.run()
    run = q.generation.state(t)
    with q.transaction() as db:
        db.execute("DELETE FROM generation_sections WHERE run_id=? AND ordinal=(SELECT "
                   "MAX(ordinal) FROM generation_sections WHERE run_id=?)", (run["id"], run["id"]))
    with pytest.raises(ValueError, match="integrity"):
        q.generation.preview(t, 1)
    assert q.get(t)["output_dir"] is None


def test_crash_after_section_commit(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "content " * 500)
    t = add(q, tmp_path, [p], settings={"context_bytes": 4096, "output_reserve_bytes": 1000})
    code = """
import os,sys
from pathlib import Path
from academic_notes_automation.queue import Queue
from academic_notes_automation.providers import MockProvider
q=Queue(Path(sys.argv[1]))
original=MockProvider.generate
def crash(self, req):
    if req.marker.endswith(':2'):
        os._exit(29)
    return original(self,req)
MockProvider.generate=crash
q.run()
"""
    result = run_child(code, str(q.database))
    assert result.returncode == 29, result.stderr
    reopened = Queue(q.database)
    assert reopened.get(t)["status"] == "Generating"
    assert reopened.generation.sections(t)[0]["body_hash"]
    reopened.run()
    assert reopened.verify(t)
    assert reopened.generation.sections(t)[0]["attempts"] == 1


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_control_during_section_generation(tmp_path, fake_renderer, monkeypatch, action):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "content " * 500)
    t = add(q, tmp_path, [p], settings={"context_bytes": 4096, "output_reserve_bytes": 1000})
    original = MockProvider.generate

    def stop(self, req):
        if req.marker.endswith(":2"):
            Queue(q.database).control(t, action)
        return original(self, req)

    monkeypatch.setattr(MockProvider, "generate", stop)
    q.run()
    assert q.get(t)["status"] == ("Paused" if action == "pause" else "Cancelled")
    assert q.generation.sections(t)[0]["body_hash"]
    assert q.get(t)["output_dir"] is None
    monkeypatch.setattr(MockProvider, "generate", original)
    q.control(t, "resume" if action == "pause" else "restart")
    q.run()
    assert q.verify(t)


def test_real_multichapter_m3(tmp_path):
    q = Queue(tmp_path / "db.sqlite3")
    pdf = make_pdf(tmp_path / "source.pdf", ["Intro", "Regression"])
    txt = make_text(tmp_path / "extra.txt", "Additional content")
    md = make_text(tmp_path / "source.md", "Other content")
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    channel = "chrome" if chrome.exists() else None
    q.generation.add_template("custom", "2", "Explain selected source clearly.")
    t1 = add(q, tmp_path, [pdf, txt], pages=["2:2", "all"], channel=channel)
    t2 = add(q, tmp_path, [md], number=2, provider="manual", template="custom",
             version="2", channel=channel)
    assert q.run() == [t1, t2]
    assert q.verify(t1)
    assert q.get(t2)["status"] == "Awaiting User"
    q.supply(t2, response(q, t2, 1, "### Concept\n\nA synthetic explanation."))
    assert q.run() == [t2]
    for t in (t1, t2):
        assert q.verify(t)
        task = q.get(t)
        manifest = json.loads((Path(task["output_dir"]) / "manifest.json").read_text())
        assert manifest["generation"]["academic_correctness"] == "not_assessed"
        assert task["status"] == "Completed"
    assert q.check_integrity()


def test_settings_validation():
    with pytest.raises(ValueError):
        effective_settings({"context_bytes": 100})
    with pytest.raises(ValueError):
        effective_settings({"unsupported": True})


def test_prepare_correction_reconfigure_and_historical_verification(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p], settings={"require_review": True})
    assert len(q.generation.prepare(t)) == 1
    assert q.get(t)["status"] == "Pending"
    assert q.generation.sections(t)[0]["attempts"] == 0
    assert q.generation.preview(t, 1)["template"] == "academic"
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    first_run = q.generation.state(t)["id"]
    with pytest.raises(ValueError, match="Correction failed"):
        q.generation.retry_section(t, 1, "# Wrong heading")
    assert q.generation.state(t)["id"] == first_run
    q.generation.retry_section(t, 1, "### Corrected definition\n\nHuman-reviewed text.")
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    assert "Human-reviewed" in q.generation.review_content(t)[0]["body"]
    q.generation.approve(t)
    q.run()
    assert q.verify(t)
    old_dir = Path(q.get(t)["output_dir"])
    old_manifest = (old_dir / "manifest.json").read_bytes()
    old_run = q.generation.state(t)["id"]
    q.generation.add_template("custom", "2", "New master instructions")
    q.generation.reconfigure(t, "custom", "2", {"require_review": False}, "manual")
    assert q.verify(t)
    assert q.get(t)["prompt_version"] == "2"
    assert q.get(t)["status"] == "Pending"
    assert q.generation.review_content(t, old_run)[0]["body"].endswith("Human-reviewed text.")
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    assert q.verify(t)
    q.supply(t, response(q, t, 1, "Replacement notes."))
    q.run()
    assert q.verify(t)
    assert q.get(t)["output_dir"] != str(old_dir)
    assert (old_dir / "manifest.json").read_bytes() == old_manifest
    assert len(q.generation.history(t)) == 3


def test_blank_pdf_page_requires_action_and_replacement(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    pdf = make_pdf(tmp_path / "source.pdf", ["Text", ""])
    t = add(q, tmp_path, [pdf], pages=["2:2"])
    q.run()
    assert q.get(t)["status"] == "Awaiting User"
    report = json.loads(q.generation.state(t)["report"])
    assert report[0]["code"] == "SOURCE_UNAVAILABLE"
    assert q.get(t)["output_dir"] is None
    p = make_text(tmp_path / "ocr.txt", "Explicit replacement text")
    q.generation.replace_sources(t, chapter_from_paths([p]))
    assert q.get(t)["status"] == "Pending"
    q.run()
    assert q.verify(t)
    assert len(q.generation.history(t)) == 2
    assert q.chapter(t).references()[0]["format"] == "txt"


def test_context_overflow_reconfigure(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p], settings={"context_bytes": 4096,
             "output_reserve_bytes": 1000, "course_prompt": "x" * 6000})
    with pytest.raises(ValueError, match="Context budget"):
        q.generation.prepare(t)
    assert q.get(t)["status"] == "Failed"
    q.generation.reconfigure(t, "academic", "1", {"context_bytes": 16000})
    q.run()
    assert q.verify(t)


def test_provider_interface_and_timeout(monkeypatch):
    from academic_notes_automation import providers
    from academic_notes_automation.providers import ProviderContextError, ProviderInputRequired

    req = providers.Request("Prompt", json.dumps("Example"), "END", 4096, 1000, 1)
    provider = providers.provider_for("mock")
    assert provider.generate(req) == provider.generate(req)
    assert not provider.capabilities.external
    with pytest.raises(ProviderInputRequired):
        providers.provider_for("manual").generate(req)
    with pytest.raises(ProviderContextError):
        providers.Request("x" * 5000, '"Example"', "END", 4096, 1000, 1).check_budget()
    times = iter((0.0, 2.0))
    monkeypatch.setattr(providers, "monotonic", lambda: next(times))
    with pytest.raises(ProviderTimeout):
        provider.generate(req)


def test_invalid_provider_result_and_failure_history(tmp_path, fake_renderer, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p])
    original = MockProvider.generate

    def fail(*args):
        raise RuntimeError("Private source text must not be logged")

    monkeypatch.setattr(MockProvider, "generate", fail)
    q.run()
    assert q.get(t)["status"] == "Failed"
    section = q.generation.sections(t)[0]
    assert section["attempts"] == 1
    assert section["report"][0]["code"] == "ProviderExecutionError"
    monkeypatch.setattr(MockProvider, "generate", original)
    q.control(t, "retry")
    q.run()
    assert q.verify(t)
    with q.transaction() as db:
        rows = db.execute("SELECT response,report,metadata FROM generation_responses "
                          "ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["response"] == ""
    assert "Private source" not in rows[0]["report"]
    assert json.loads(rows[0]["metadata"])["outcome"] == "provider_error"
    assert json.loads(rows[1]["metadata"])["outcome"] == "accepted"


@pytest.mark.parametrize("body,code", [
    ("### Heading only", "NO_BODY"),
    ("~~~markdown\nText\n~~~", "WRAPPED_RESPONSE"),
    ("<html><body>Text</body></html>", "HTML_DOCUMENT"),
    ("Math \\)x\\(", "MATH_DELIMITER"),
    ("Math $x \\(y$ \\)", "MATH_DELIMITER"),
    ("Another marker\nANA-END:other:1", "WRONG_SECTION"),
])
def test_additional_structural_errors(body, code):
    assert code in {i["code"] for i in validate_content(
        body + "\n\nEND", marker="END", section=True)}


def test_validation_code_and_duplicate_warning():
    paragraph = "A sufficiently long paragraph about synthetic scientific content. " * 2
    body = paragraph + "\n\n" + paragraph + "\n\nMath \\(x\\). Inline `$bad`."
    issues = validate_content(body, section=True)
    assert not has_errors(issues)
    assert "DUPLICATE" in {i["code"] for i in issues}


def test_m3_worker_exclusion(tmp_path, fake_renderer, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p])
    original = MockProvider.generate
    code = """
import sys
from pathlib import Path
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_lock import WorkerBusyError
q=Queue(Path(sys.argv[1]))
try:
    getattr(q,sys.argv[2])()
except WorkerBusyError:
    sys.exit(17)
"""

    def compete(self, req):
        assert q.get(t)["status"] == "Generating"
        for action in ("run", "recover"):
            result = run_child(code, str(q.database), action)
            assert result.returncode == 17, result.stderr
        return original(self, req)

    monkeypatch.setattr(MockProvider, "generate", compete)
    q.run()
    assert q.verify(t)


def test_m3_recovery_of_prepared_publication(tmp_path, fake_renderer):
    q = Queue(tmp_path / "db.sqlite3")
    p = make_text(tmp_path / "source.txt", "Example")
    t = add(q, tmp_path, [p])
    test_helpers = Path(__file__).with_name("test_queue.py")
    code = """
import os,runpy,sys
from pathlib import Path
from academic_notes_automation import queue
make_png=runpy.run_path(sys.argv[2])["make_png"]
queue.render_png=lambda html,path,channel,*,width,height: make_png(path,width,height)
q=queue.Queue(Path(sys.argv[1]))
q._finish_publication=lambda *args: os._exit(31)
q.run()
"""
    result = run_child(code, str(q.database), str(test_helpers))
    assert result.returncode == 31, result.stderr
    q = Queue(q.database)
    assert q.get(t)["status"] == "Exporting"
    assert q.run() == [t]
    assert q.verify(t)
    assert q.generation.sections(t)[0]["attempts"] == 1
    assert len(q.publications(t)) == 1
    assert q.run() == []


def test_versioned_cli_commands(tmp_path, fake_renderer, capsys):
    from academic_notes_automation.queue_cli import main

    db = tmp_path / "cli.sqlite3"
    text = make_text(tmp_path / "source.txt", "Example")
    config = make_text(tmp_path / "settings.json", json.dumps({"require_review": True}))
    master = make_text(tmp_path / "template.txt", "Custom academic instructions")
    package = tmp_path / "request.ana-request.json"
    answer = tmp_path / "answer.md"

    def cli(*args, expected=0):
        assert main(["--database", str(db), *map(str, args)]) == expected
        return json.loads(capsys.readouterr().out)

    assert {row["name"] for row in cli("providers")} == {"mock", "manual"}
    cli("template-add", "custom", "1", master)
    assert cli("template-show", "custom", "1")["body"] == "Custom academic instructions"
    assert any(row["name"] == "custom" for row in cli("templates"))
    task = cli("add", text, "--template", "custom", "--provider", "manual",
               "--prompt-config-file", config, "--output", tmp_path / "out",
               "--width", 640, "--height", 480)["id"]
    assert cli("prepare", task)["status"] == "Pending"
    assert cli("sections", task)[0]["attempts"] == 0
    preview = cli("preview", task, 1)
    assert cli("manual-export", task, 1, package)["path"] == str(package)
    assert json.loads(package.read_text(encoding="utf-8")) == preview
    assert cli("run")[0]["status"] == "Awaiting User"
    make_text(answer, "Incomplete")
    assert has_errors(cli("supply", task, answer, "--section", 1, expected=1)["issues"])
    assert has_errors(cli("validation", task)["sections"][0]["report"])
    make_text(answer, "Valid explanation.\n\n" + preview["completion_marker"])
    cli("supply", task, answer)
    assert cli("run")[0]["status"] == "Awaiting User"
    assert cli("review-content", task)[0]["body"] == "Valid explanation."
    cli("approve", task)
    assert cli("run")[0]["status"] == "Completed"
    assert cli("verify", task)["verified"]
    cli("retry-section", task, 1)
    assert cli("run")[0]["status"] == "Awaiting User"
    make_text(answer, "Explicit correction.")
    cli("correct-section", task, 1, answer)
    cli("run")
    cli("approve", task)
    assert cli("run")[0]["status"] == "Completed"
    cli("reconfigure", task, "academic", "1", "--provider", "mock",
        "--prompt-config-file", make_text(config, '{"require_review":false}'))
    assert cli("verify", task)["verified"]
    assert cli("run")[0]["status"] == "Completed"
    assert len(cli("generation-history", task)) == 4
    assert cli("show", task)["generation"]["template"] == "academic"
    assert cli("check")["integrity"]
