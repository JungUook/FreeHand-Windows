"""File paths as they occur in saved answers, nested projects and the document preview."""
import base64
import io
import json
import os
import zipfile
from urllib.parse import quote

import pytest

import test_web_attachments as attach
import test_web_e2e as e2e
import test_web_files as files
import test_web_preview as previews
from test_web_file_review import office_examples
from test_workbench import git
from browser_ui import click, key

client = files.client
chrome_page = e2e.chrome_page
page = attach.page
attachments = attach.attachments
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


def test_unambiguous_nested_project_and_explicit_roots(client):
    base = "/api/sessions/" + client.request("/api/sessions", {})[1]["id"] + "/"
    cwd = client.hub.cwd
    for name in ("one", "two"):
        repo = cwd / name
        (repo / ".git").mkdir(parents=True)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "chart.png").write_bytes(PNG)
        (docs / "report.md").write_text(name)
        for route, file in (("file-info", "report.md"), ("file-preview", "report.md"),
                            ("file", "chart.png"), ("download", "chart.png")):
            path = base + route + "?path=docs/" + file
            if name == "one":
                assert client.raw(path)[1]
            else:
                assert client.request(path)[0] in (404, 409)
    (cwd / "docs").mkdir()
    (cwd / "docs" / "report.md").write_text("direct")
    assert client.request(base + "file-preview?path=docs/report.md")[1]["text"] == "direct"
    assert client.request(base + "file-preview?path=report.md")[0] == 404
    assert client.request(base + "file-preview?path=missing/../report.md")[0] == 404


def test_escaped_paths_percent_literals_and_korean_documents(client):
    cwd = client.hub.cwd
    base = "/api/sessions/" + client.request("/api/sessions", {})[1]["id"] + "/"
    for name, enc in [("연구 (2).md", "utf-8"), ("결과%20.csv", "cp949"), ("log.txt", "utf-16")]:
        (cwd / name).write_bytes("서울".encode(enc))
        for url in [name, (cwd / name).as_uri(), str(cwd / name)]:
            code, data = client.request(base + "file-preview?path=" + quote(url, safe=""))
            assert code == 200
            assert data["rows"] == [["서울"]] if name.endswith(".csv") else data["text"] == "서울"
    (cwd / "a b.png").write_bytes(PNG)
    for name in ("a%20b.png", (cwd / "a b.png").as_uri(), "a b.png#sample"):
        assert client.raw(base + "file?path=" + quote(name, safe=""))[1] == PNG
    for name in ("log.txt#L1", "log.txt:1:3"):
        assert client.request(base + "file-preview?path=" + quote(name, safe=""))[1]["text"] == "서울"


def test_office_preview_extracts_read_only_content(client):
    office_examples(client.hub.cwd)
    base = "/api/sessions/" + client.request("/api/sessions", {})[1]["id"] + "/"
    for name in ("document.docx", "workbook.xlsx", "slides.pptx"):
        code, data = client.request(base + "file-preview?path=" + name)
        assert code == 200 and data["kind"] == "office"
        assert data["sections"] and data["sections"][0]["rows"]
        assert "preview" in json.dumps(data["sections"]).lower()


def test_selected_document_only_accepts_valid_file_bytes(client):
    def document(xml):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("content.xml", xml)
        return {"extension": ".odt", "content": base64.b64encode(stream.getvalue()).decode()}

    url = "/api/attachment-preview"
    xml = '<root xmlns:t="urn:text"><t:p>한글 &lt;img onerror="alert()"&gt;</t:p></root>'
    assert client.request(url, document(xml), token=False)[0] == 403
    status, data = client.request(url, document(xml))
    assert status == 200
    assert data["sections"][0]["rows"] == [['한글 <img onerror="alert()">']]
    assert client.request(url, document('<!DOCTYPE root SYSTEM "file:///missing">' + xml))[0] == 415
    assert client.request(url, {"extension": ".docx", "content": "***"})[0] == 415
    assert client.request(url, {"extension": ".docx", "path": "other.docx"})[0] == 400
    assert client.request(url, {"extension": ".zip", "content": ""})[0] == 400


def test_draft_and_sent_documents_are_clickable_without_sending_the_contents(attachments, tmp_path):
    browser, model = attachments
    office_examples(tmp_path)
    doc = base64.b64encode((tmp_path / "document.docx").read_bytes()).decode()
    browser.eval(f"attach([new File([Uint8Array.from(atob('{doc}'), c => c.charCodeAt(0))], 'a.docx')])")
    click(browser, ".file-card-name")
    browser.wait_for("dialog.querySelector('.document-line')?.textContent.includes('preview review')")
    key(browser, "Escape")
    assert browser.eval("view.files.length === 1 && !dialog.open")
    assert not model.requests
    browser.eval("send()")
    browser.wait_for("document.body.textContent.includes('Read the file reference.') && !view.state.busy")
    sent = model.requests[0]["input"][0]["content"][0]["text"]
    assert sent.endswith(attach.PREFIX + "a.docx") and doc not in sent and "preview review" not in sent
    click(browser, ".you .sent-file")
    browser.wait_for("dialog.open && dialog.querySelector('.document-line')?.textContent.includes('preview review')")


def test_draft_pdf_and_text_are_local_and_removable(attachments):
    browser, model = attachments
    pdf = base64.b64encode(previews.sample_pdf()).decode()
    browser.eval(f"attach([new File([Uint8Array.from(atob('{pdf}'), c => c.charCodeAt(0))], 'a.pdf'), "
                 "new File(['<img src=x>'], 'notes.txt', {type:'text/plain'})])")
    browser.wait_for("view.files.length === 2")
    click(browser, "#thumbs .file .file-name")
    browser.wait_for("dialog.querySelector('pre')?.textContent === '<img src=x>' && !dialog.querySelector('img')")
    click(browser, ".attachment-header .icon")
    click(browser, "#thumbs .file button")
    assert browser.eval("view.files.length === 1 && !dialog.open")
    browser.eval("document.querySelector('.file-card-info').focus()")
    key(browser, "Enter")
    browser.wait_for("dialog.open && dialog.querySelector('.preview-pdf')?.src.startsWith('blob:')")
    key(browser, "Escape")
    click(browser, ".file-card-remove")
    assert browser.eval("view.files.length === 0 && !dialog.open")
    assert not model.requests


def test_reply_and_nested_markdown_resolve_relative_to_the_document(client, chrome_page):
    page, _, cwd = previews.load_preview(client, chrome_page)
    docs = cwd / "작업 (1)"
    docs.mkdir()
    (docs / "그림 (1).png").write_bytes(PNG)
    (docs / "설명.md").write_text("[자료](부록.txt#L1)\n\n![사진](<그림 (1).png>)", encoding="utf8")
    (docs / "부록.txt").write_text("correct")
    (cwd / "부록.txt").write_text("wrong")
    page.eval("log.append(sayNode('[문서](작업 (1)/설명.md)\\n\\n![그림](작업 (1)/그림 (1).png)'))")
    assert page.eval("!!log.querySelector('.file-open[data-file$=\"설명.md\"]')")
    page.wait_for("log.querySelector('.md-img[alt=그림]')?.naturalWidth === 1", timeout=4)
    page.eval("log.querySelector('.file-open[data-file$=\"설명.md\"]').click()")
    page.wait_for("activeFile?.panel?.querySelector('.md-img')?.naturalWidth === 1", timeout=4)
    page.eval("activeFile.panel.querySelector('.file-open').click()")
    page.wait_for("activeFile?.data?.text === 'correct'", timeout=4)
    assert not page.exceptions


def test_reopen_retries_after_file_is_created(client, chrome_page):
    page, _, cwd = previews.load_preview(client, chrome_page)
    page.eval("log.append(sayNode('[Late](late.txt)\\n\\n![Late](later.png)')); "
              "log.querySelector('[data-file=\"late.txt\"]').click()")
    page.wait_for("!!activeFile?.error && !!log.querySelector('.md-img-error')", timeout=4)
    (cwd / "late.txt").write_text("ready")
    (cwd / "later.png").write_bytes(PNG)
    page.eval("log.querySelector('[data-file=\"late.txt\"]').click()")
    page.wait_for("activeFile?.data?.text === 'ready'", timeout=4)
    page.eval("log.querySelector('.md-img-error').click()")
    page.wait_for("dialog.open && dialog.querySelector('.picture-stage img')?.naturalWidth === 1", timeout=4)
    assert not page.exceptions


def test_image_dialog_can_retry_a_missing_file(client, chrome_page):
    browser, _, cwd = previews.load_preview(client, chrome_page)
    browser.eval("previewFile(view.session, 'unwritten.png')")
    browser.wait_for("!!dialog.querySelector('.picture-retry')")
    (cwd / "unwritten.png").write_bytes(PNG)
    click(browser, ".picture-retry")
    browser.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 1")
    assert not browser.exceptions


def test_file_browser_uses_exact_path_and_links_keep_spaces(client, chrome_page):
    page, _, cwd = previews.load_preview(client, chrome_page)
    (cwd / "picture%20test.png").write_bytes(PNG)
    (cwd / "파일%20문서.md").write_text("# Correct", encoding="utf8")
    for name in ["파일%20문서.md", "picture%20test.png"]:
        page.eval("void freehandWorkbench.open('files')")
        page.wait_for("!!document.querySelector('.file-row .file-name')", timeout=5)
        page.eval("[...document.querySelectorAll('.file-row .file-name')]"
                  ".find(b=>b.textContent === " + json.dumps(name) + ").closest('.file-row').querySelector('.sub')"
                  ".click()")
        if name.endswith(".md"):
            page.wait_for("activeFile?.data?.text === '# Correct'", timeout=4)
        else:
            page.wait_for("dialog.open && dialog.querySelector('.picture-stage img')?.naturalWidth === 1", timeout=4)
    assert not page.exceptions


def test_changes_and_git_open_current_files_without_launching_an_editor(client, chrome_page):
    browser, _, cwd = previews.load_preview(client, chrome_page)
    git(cwd, "init", "-b", "main")
    git(cwd, "add", ".")
    git(cwd, "commit", "-m", "initial")
    (cwd / "new.png").write_bytes(PNG)
    browser.eval("freehandWorkbench.open('git')")
    browser.wait_for("!!document.querySelector('.git-files [data-path=\"new.png\"] .file-name')")
    click(browser, '.git-files [data-path="new.png"] .file-name')
    browser.wait_for("dialog.open && dialog.querySelector('.picture-stage img')?.naturalWidth === 1")
    key(browser, "Escape")
    data = {"files": [{"path": "new.png", "binary": True, "status": "A", "added": 0, "deleted": 0}],
            "patch": "", "label": "test", "cut": True}
    browser.eval(f"showChanges(null, null, false, {json.dumps(data)})")
    click(browser, ".d-list button")
    browser.wait_for("dialog.open && dialog.querySelector('.picture-stage img')?.naturalWidth === 1")
    key(browser, "Escape")
    data["patch"] = "diff --git a/notes.md b/notes.md\n@@ -0,0 +1 @@\n+# Preview notes"
    data["files"][0].update(path="notes.md", binary=False, added=1)
    browser.eval(f"showChanges(null, null, false, {json.dumps(data)})")
    click(browser, ".d-tools .preview-change")
    browser.wait_for("activeFile?.panel?.querySelector('h1')?.textContent === 'Preview notes'")
    assert not browser.exceptions


def test_svg_is_only_used_as_an_image_and_never_as_an_app_document(client, chrome_page):
    browser, sid, cwd = previews.load_preview(client, chrome_page)
    (cwd / "diagram.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="37" height="15">'
                                     '<script>window.previewScriptRan=true</script>'
                                     '<rect width="15" height="10"/></svg>')
    assert client.request(f"/api/sessions/{sid}/file?path=diagram.svg")[0] == 404
    browser.eval("log.replaceChildren(sayNode('![Diagram](diagram.svg) [Diagram](diagram.svg)'))")
    browser.wait_for("log.querySelector('img.md-img')?.naturalWidth === 37")
    click(browser, ".file-open")
    browser.wait_for("dialog.open && dialog.querySelector('.picture-stage img')?.naturalWidth === 37")
    assert browser.eval("!window.previewScriptRan && !log.querySelector('script')")
    assert not browser.exceptions


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows drive path parsing")
def test_windows_markdown_accepts_native_and_git_bash_paths(client, chrome_page):
    page, _, root = previews.load_preview(client, chrome_page)
    doc = root / "한글 (file).md"
    doc.write_text("ok")
    posix = doc.as_posix()
    for path in [str(doc), posix, "/" + posix, "/" + posix[0].lower() + posix[2:], doc.as_uri()]:
        page.eval("log.replaceChildren(sayNode(" + json.dumps(f"[file]({path})") + "))")
        assert page.eval("!!log.querySelector('.file-open')")
        page.eval("log.querySelector('.file-open').click()")
        page.wait_for("!activeFile?.loading", timeout=4)
        assert page.eval("activeFile?.data?.text") == "ok"
