"""Google Gemini Notebook (notebook.googleapis.com/v1) + Google Drive router."""
from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import oauth

NOTEBOOK_API_BASE = "https://notebook.googleapis.com/v1"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
NB_STATIC_DIR = oauth.STATIC_DIR / "notebook"
DRAFTS_FILE = oauth.DATA_DIR / "drafts.json"

NOTEBOOK_SCOPE = "https://www.googleapis.com/auth/notebook"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

router = APIRouter()


def _nb_request(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> Any:
    return oauth.google_request(
        method,
        f"{NOTEBOOK_API_BASE}{path}",
        params=params,
        json_body=json_body,
        user_project=True,
        timeout=30,
    )


def _drive_request(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    return oauth.google_request(
        method,
        f"{DRIVE_API_BASE}{path}",
        params=params,
        user_project=False,
        timeout=20,
    )


def _load_drafts() -> List[Dict[str, Any]]:
    if not DRAFTS_FILE.exists():
        return []
    try:
        data = json.loads(DRAFTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_drafts(drafts: List[Dict[str, Any]]) -> None:
    oauth.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DRAFTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(drafts, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DRAFTS_FILE)


def _notebook_id(nb: Dict[str, Any]) -> str:
    if nb.get("notebookId"):
        return str(nb["notebookId"])
    name = str(nb.get("name") or "")
    return name.rsplit("/", 1)[-1] if "/" in name else name


class CreateNotebookBody(BaseModel):
    title: str


class DriveItem(BaseModel):
    id: str
    name: str
    mimeType: str


class ImportDriveBody(BaseModel):
    files: List[DriveItem]


class ImportWebBody(BaseModel):
    url: str
    title: Optional[str] = ""


class ImportTextBody(BaseModel):
    title: str
    content: str


class DraftSaveBody(BaseModel):
    id: Optional[str] = None
    title: str
    content: str
    notebook_id: Optional[str] = ""


@router.get("/")
def index() -> FileResponse:
    return FileResponse(
        str(NB_STATIC_DIR / "index.html"),
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/status")
def api_status(request: Request) -> Dict[str, Any]:
    data = oauth.load_oauth()
    connected = bool(data.get("refresh_token") or data.get("access_token"))
    scopes = oauth.fetch_granted_scopes() if connected else []
    has_nb = NOTEBOOK_SCOPE in scopes
    has_drive = DRIVE_SCOPE in scopes
    return {
        "connected": connected,
        "email": data.get("email", ""),
        "gcp_project_id": oauth.get_gcp_project(data),
        "has_client_config": bool(data.get("client_id") and data.get("client_secret")),
        "granted_scopes": scopes,
        "has_notebook_scope": has_nb,
        "has_drive_scope": has_drive,
        "needs_reauth": connected and not (has_nb and has_drive),
        "redirect_uri": oauth.infer_redirect_uri(request),
    }


@router.get("/api/oauth/start")
def api_oauth_start(request: Request) -> Dict[str, str]:
    data = oauth.load_oauth()
    if not (data.get("client_id") and data.get("client_secret")):
        raise HTTPException(status_code=400, detail="请先在日历或此处配置 Google OAuth Client ID 与 Secret")
    redirect_uri = oauth.infer_redirect_uri(request)
    auth_url = oauth.build_auth_url(
        data,
        redirect_uri,
        post_auth_redirect="/notebook/",
        scopes=oauth.ALL_SCOPES,
    )
    return {"auth_url": auth_url}


@router.get("/api/notebooks")
def api_list_notebooks(page_size: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
    res = _nb_request("GET", "/notebooks", params={"pageSize": page_size})
    raw_items = res.get("notebooks") or []
    items = []
    for nb in raw_items:
        nb_copy = dict(nb)
        nb_copy["id"] = _notebook_id(nb)
        items.append(nb_copy)
    return {"notebooks": items}


@router.post("/api/notebooks")
def api_create_notebook(body: CreateNotebookBody) -> Dict[str, Any]:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="笔记本标题不能为空")
    created = _nb_request("POST", "/notebooks", json_body={"title": title})
    if isinstance(created, dict):
        created["id"] = _notebook_id(created)
    return {"notebook": created}


@router.get("/api/notebooks/{notebook_id}")
def api_get_notebook(notebook_id: str) -> Dict[str, Any]:
    nb = _nb_request("GET", f"/notebooks/{quote(notebook_id, safe='')}")
    if isinstance(nb, dict):
        nb["id"] = _notebook_id(nb)
    return {"notebook": nb}


@router.delete("/api/notebooks/{notebook_id}")
def api_delete_notebook(notebook_id: str) -> Dict[str, bool]:
    _nb_request(
        "POST",
        "/notebooks:batchDelete",
        json_body={"names": [f"notebooks/{notebook_id}"]},
    )
    return {"ok": True}


@router.post("/api/notebooks/{notebook_id}/sources/drive")
def api_import_drive(notebook_id: str, body: ImportDriveBody) -> Dict[str, Any]:
    if not body.files:
        raise HTTPException(status_code=400, detail="请至少选择一个 Google Drive 文件")
    user_contents = [
        {
            "googleDriveContent": {
                "documentId": f.id,
                "mimeType": f.mimeType,
                "sourceName": f.name,
            }
        }
        for f in body.files
    ]
    res = _nb_request(
        "POST",
        f"/notebooks/{quote(notebook_id, safe='')}/sources:batchCreate",
        json_body={"userContents": user_contents},
    )
    return {"result": res, "imported": len(user_contents)}


@router.post("/api/notebooks/{notebook_id}/sources/web")
def api_import_web(notebook_id: str, body: ImportWebBody) -> Dict[str, Any]:
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请输入有效的 http(s) 网址")
    web_obj: Dict[str, Any] = {"url": url}
    if body.title and body.title.strip():
        web_obj["sourceName"] = body.title.strip()
    res = _nb_request(
        "POST",
        f"/notebooks/{quote(notebook_id, safe='')}/sources:batchCreate",
        json_body={"userContents": [{"webContent": web_obj}]},
    )
    return {"result": res}


@router.post("/api/notebooks/{notebook_id}/sources/text")
def api_import_text(notebook_id: str, body: ImportTextBody) -> Dict[str, Any]:
    title = body.title.strip() or "未命名笔记"
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="正文内容不能为空")
    res = _nb_request(
        "POST",
        f"/notebooks/{quote(notebook_id, safe='')}/sources:batchCreate",
        json_body={
            "userContents": [
                {
                    "textContent": {
                        "sourceName": title,
                        "content": content,
                    }
                }
            ]
        },
    )
    return {"result": res}


@router.get("/api/drive/files")
def api_drive_files(
    q: str = Query(""),
    page_token: str = Query(""),
    page_size: int = Query(30, ge=1, le=100),
) -> Dict[str, Any]:
    clauses = ["trashed = false", "mimeType != 'application/vnd.google-apps.folder'"]
    clean_q = q.strip().replace("'", "\\'")
    if clean_q:
        clauses.append(f"name contains '{clean_q}'")
    params: Dict[str, Any] = {
        "q": " and ".join(clauses),
        "pageSize": page_size,
        "orderBy": "modifiedTime desc",
        "fields": "nextPageToken,files(id,name,mimeType,modifiedTime,size,webViewLink)",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    if page_token.strip():
        params["pageToken"] = page_token.strip()
    res = _drive_request("GET", "/files", params=params)
    return {
        "files": res.get("files") or [],
        "nextPageToken": res.get("nextPageToken") or "",
    }


@router.get("/api/drafts")
def api_list_drafts() -> Dict[str, Any]:
    drafts = _load_drafts()
    drafts.sort(key=lambda d: d.get("updated_at", ""), reverse=True)
    return {"drafts": drafts}


@router.post("/api/drafts")
def api_save_draft(body: DraftSaveBody) -> Dict[str, Any]:
    title = body.title.strip() or "未命名草稿"
    now = datetime.now().isoformat(timespec="seconds")
    drafts = _load_drafts()
    did = (body.id or "").strip() or secrets.token_hex(6)
    updated_obj = {
        "id": did,
        "title": title,
        "content": body.content,
        "notebook_id": body.notebook_id or "",
        "updated_at": now,
    }
    idx = next((i for i, d in enumerate(drafts) if d.get("id") == did), None)
    if idx is not None:
        drafts[idx] = updated_obj
    else:
        drafts.insert(0, updated_obj)
    _save_drafts(drafts)
    return {"draft": updated_obj}


@router.delete("/api/drafts/{draft_id}")
def api_delete_draft(draft_id: str) -> Dict[str, bool]:
    drafts = [d for d in _load_drafts() if d.get("id") != draft_id]
    _save_drafts(drafts)
    return {"ok": True}
