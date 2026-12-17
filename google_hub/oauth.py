"""Unified Google OAuth 2.0 credential and API request helpers."""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests
from fastapi import HTTPException, Request

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
OAUTH_FILE = DATA_DIR / "oauth.json"
STATIC_DIR = BASE_DIR / "static"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"

DEFAULT_GCP_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "nd0104").strip() or "nd0104"

ALL_SCOPES: List[str] = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/notebook",
    "https://www.googleapis.com/auth/drive.readonly",
]


def load_oauth() -> Dict[str, Any]:
    if not OAUTH_FILE.exists():
        return {}
    try:
        data = json.loads(OAUTH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_oauth(data: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OAUTH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(OAUTH_FILE)


def get_gcp_project(data: Optional[Dict[str, Any]] = None) -> str:
    d = data if data is not None else load_oauth()
    return str(d.get("gcp_project_id") or DEFAULT_GCP_PROJECT).strip() or DEFAULT_GCP_PROJECT


def infer_redirect_uri(request: Request) -> str:
    env_uri = os.environ.get("GCAL_REDIRECT_URI") or os.environ.get("GOOGLE_HUB_REDIRECT_URI")
    if env_uri:
        return env_uri
    data = load_oauth()
    saved = str(data.get("redirect_uri") or "").strip()
    if saved and "shegong.me" in saved:
        return saved
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "127.0.0.1:8088"))
    prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
    return f"{proto}://{host}{prefix}/oauth/callback"


def refresh_access_token(data: Dict[str, Any]) -> str:
    refresh_token = data.get("refresh_token")
    client_id = data.get("client_id")
    client_secret = data.get("client_secret")
    if not (refresh_token and client_id and client_secret):
        raise HTTPException(status_code=401, detail="Google 账号未授权或缺少 refresh_token，请重新连接。")

    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=401,
            detail=f"刷新 Google Token 失败 ({resp.status_code}): {resp.text}",
        )
    token_data = resp.json()
    data["access_token"] = token_data["access_token"]
    data["expires_at"] = time.time() + int(token_data.get("expires_in", 3600))
    if token_data.get("refresh_token"):
        data["refresh_token"] = token_data["refresh_token"]
    if token_data.get("scope"):
        data["granted_scopes"] = str(token_data["scope"]).split()
    save_oauth(data)
    return data["access_token"]


def get_valid_token(force_refresh: bool = False) -> str:
    data = load_oauth()
    if not data.get("refresh_token") and not data.get("access_token"):
        raise HTTPException(status_code=401, detail="尚未连接 Google 账号")
    if not force_refresh and data.get("access_token") and float(data.get("expires_at", 0)) > time.time() + 60:
        return str(data["access_token"])
    return refresh_access_token(data)


def fetch_granted_scopes(force: bool = False) -> List[str]:
    data = load_oauth()
    if not force and isinstance(data.get("granted_scopes"), list) and data["granted_scopes"]:
        return [str(s) for s in data["granted_scopes"]]
    if not data.get("refresh_token") and not data.get("access_token"):
        return []
    try:
        token = get_valid_token()
        resp = requests.get(GOOGLE_TOKENINFO_URL, params={"access_token": token}, timeout=10)
        if resp.ok:
            scopes = str(resp.json().get("scope") or "").split()
            if scopes:
                data["granted_scopes"] = scopes
                save_oauth(data)
            return scopes
    except Exception:
        pass
    return []


def google_request(
    method: str,
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    user_project: bool = False,
    timeout: int = 20,
) -> Any:
    token = get_valid_token()
    headers: Dict[str, str] = {"Authorization": f"Bearer {token}"}
    if user_project:
        headers["x-goog-user-project"] = get_gcp_project()

    resp = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)
    if resp.status_code == 401:
        token = get_valid_token(force_refresh=True)
        headers["Authorization"] = f"Bearer {token}"
        resp = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)

    if resp.status_code == 204:
        return {"ok": True}
    if not resp.ok:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)
    if not resp.text.strip():
        return {"ok": True}
    return resp.json()


def build_auth_url(
    data: Dict[str, Any],
    redirect_uri: str,
    *,
    post_auth_redirect: str = "/calendar/",
    scopes: Optional[List[str]] = None,
) -> str:
    state = secrets.token_urlsafe(24)
    data["oauth_state"] = state
    data["redirect_uri"] = redirect_uri
    data["post_auth_redirect"] = post_auth_redirect
    save_oauth(data)
    params = {
        "client_id": data["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes or ALL_SCOPES),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"
