"""Google Hub unit tests (Calendar + Notebook + Drive + Drafts)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from sw_google_one import calendar_router, notebook_router, oauth  # noqa: E402


def _fake_request():
    return SimpleNamespace(
        headers={"x-forwarded-proto": "https", "x-forwarded-host": "shegong.me"},
        url=SimpleNamespace(scheme="http"),
    )


def test_calendar_and_notebook_status(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "DATA_DIR", tmp_path)
    monkeypatch.setattr(oauth, "OAUTH_FILE", tmp_path / "oauth.json")
    monkeypatch.setattr(notebook_router, "DRAFTS_FILE", tmp_path / "drafts.json")

    oauth.save_oauth({
        "client_id": "12345678901234567890.apps.googleusercontent.com",
        "client_secret": "secret",
        "refresh_token": "rt_1",
        "email": "nd0104@gmail.com",
        "granted_scopes": [
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/userinfo.email",
        ],
    })

    cal_st = calendar_router.api_status(_fake_request())
    assert cal_st["connected"] is True
    assert cal_st["gcp_project_id"] == "nd0104"

    nb_st = notebook_router.api_status(_fake_request())
    assert nb_st["connected"] is True
    assert nb_st["needs_reauth"] is True
    assert nb_st["has_notebook_scope"] is False


def test_notebook_and_drive_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "DATA_DIR", tmp_path)
    monkeypatch.setattr(oauth, "OAUTH_FILE", tmp_path / "oauth.json")
    monkeypatch.setattr(notebook_router, "DRAFTS_FILE", tmp_path / "drafts.json")

    calls = []

    def fake_google_request(method, url, *, params=None, json_body=None, user_project=False, timeout=20):
        calls.append((method, url, user_project, json_body))
        if url.endswith("/notebooks") and method == "GET":
            return {"notebooks": [{"name": "notebooks/nb123", "title": "惠民项目分析"}]}
        if url.endswith("/notebooks") and method == "POST":
            return {"name": "notebooks/nb999", "title": json_body["title"]}
        if url.endswith("/sources:batchCreate"):
            return {"sources": [{"name": "notebooks/nb123/sources/s1"}]}
        if "/drive/v3/files" in url:
            return {"files": [{"id": "drv1", "name": "计划书.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}]}
        return {"ok": True}

    monkeypatch.setattr(oauth, "google_request", fake_google_request)

    nbs = notebook_router.api_list_notebooks(page_size=50)["notebooks"]
    assert nbs[0]["id"] == "nb123"
    assert calls[0][2] is True

    drv = notebook_router.api_drive_files(q="", page_token="", page_size=30)["files"]
    assert drv[0]["id"] == "drv1"

    imp = notebook_router.api_import_drive(
        "nb123",
        notebook_router.ImportDriveBody(
            files=[notebook_router.DriveItem(id="drv1", name="计划书.docx", mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document")]
        ),
    )
    assert imp["imported"] == 1

    txt = notebook_router.api_import_text(
        "nb123",
        notebook_router.ImportTextBody(title="草稿", content="活动总结要点"),
    )
    assert "result" in txt

    d1 = notebook_router.api_save_draft(
        notebook_router.DraftSaveBody(title="周报草稿", content="内容1")
    )["draft"]
    assert len(notebook_router.api_list_drafts()["drafts"]) == 1
    assert notebook_router.api_delete_draft(d1["id"]) == {"ok": True}
    assert len(notebook_router.api_list_drafts()["drafts"]) == 0
