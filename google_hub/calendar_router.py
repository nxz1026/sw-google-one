"""Google Calendar router (compatible with legacy gcal_mirror endpoints)."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from . import oauth

GCAL_API_BASE = "https://www.googleapis.com/calendar/v3"
CAL_STATIC_DIR = oauth.STATIC_DIR / "calendar"

router = APIRouter()


def _gcal_request(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> Any:
    return oauth.google_request(
        method,
        f"{GCAL_API_BASE}{path}",
        params=params,
        json_body=json_body,
    )


class OAuthConfigBody(BaseModel):
    client_id: str
    client_secret: str
    redirect_uri: Optional[str] = None


class DisconnectBody(BaseModel):
    clear_client: bool = False


class EventCreateBody(BaseModel):
    calendarId: str = "primary"
    summary: str
    start: str
    end: str
    allDay: bool = False
    timeZone: str = "Asia/Shanghai"
    location: Optional[str] = ""
    description: Optional[str] = ""


class EventPatchBody(BaseModel):
    summary: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    allDay: Optional[bool] = None
    timeZone: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None


class AICommandBody(BaseModel):
    prompt: str
    timezone: str = "Asia/Shanghai"
    calendar_ids: List[str] = []
    history: List[Dict[str, str]] = []


@router.get("/")
def index() -> FileResponse:
    return FileResponse(
        str(CAL_STATIC_DIR / "index.html"),
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/status")
def api_status(request: Request) -> Dict[str, Any]:
    data = oauth.load_oauth()
    redirect_uri = data.get("redirect_uri") or oauth.infer_redirect_uri(request)
    client_id = data.get("client_id", "")
    preview = f"{client_id[:12]}...{client_id[-16:]}" if len(client_id) > 30 else client_id
    return {
        "connected": bool(data.get("refresh_token") or data.get("access_token")),
        "email": data.get("email", ""),
        "has_client_config": bool(data.get("client_id") and data.get("client_secret")),
        "client_id_preview": preview,
        "redirect_uri": oauth.infer_redirect_uri(request),
        "saved_redirect_uri": redirect_uri,
        "gcp_project_id": oauth.get_gcp_project(data),
    }


@router.post("/api/oauth/config")
def api_oauth_config(body: OAuthConfigBody, request: Request) -> Dict[str, str]:
    client_id = body.client_id.strip()
    client_secret = body.client_secret.strip()
    if not client_id or not client_secret:
        raise HTTPException(status_code=400, detail="Client ID 和 Client Secret 不能为空")
    data = oauth.load_oauth()
    data["client_id"] = client_id
    data["client_secret"] = client_secret
    redirect_uri = (body.redirect_uri or "").strip() or oauth.infer_redirect_uri(request)
    auth_url = oauth.build_auth_url(data, redirect_uri, post_auth_redirect="/calendar/")
    return {"auth_url": auth_url, "redirect_uri": redirect_uri}


@router.get("/api/oauth/start")
def api_oauth_start(request: Request) -> Dict[str, str]:
    data = oauth.load_oauth()
    if not (data.get("client_id") and data.get("client_secret")):
        raise HTTPException(status_code=400, detail="请先配置 Google OAuth Client ID 与 Client Secret")
    redirect_uri = data.get("redirect_uri") or oauth.infer_redirect_uri(request)
    return {"auth_url": oauth.build_auth_url(data, redirect_uri, post_auth_redirect="/calendar/")}


@router.get("/oauth/callback")
def oauth_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    data = oauth.load_oauth()
    target_base = str(data.get("post_auth_redirect") or "/calendar/")
    if not target_base.endswith("/"):
        target_base += "/"

    if error:
        return RedirectResponse(url=f"{target_base}?auth_error={quote(error)}")
    if not code:
        return RedirectResponse(url=f"{target_base}?auth_error=missing_code")

    expected_state = data.get("oauth_state")
    if not expected_state or state != expected_state:
        return RedirectResponse(url=f"{target_base}?auth_error=invalid_state")

    redirect_uri = data.get("redirect_uri") or oauth.infer_redirect_uri(request)
    resp = requests.post(
        oauth.GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": data["client_id"],
            "client_secret": data["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        return RedirectResponse(url=f"{target_base}?auth_error={quote(resp.text[:200])}")

    token_data = resp.json()
    data["access_token"] = token_data["access_token"]
    data["expires_at"] = time.time() + int(token_data.get("expires_in", 3600))
    if token_data.get("refresh_token"):
        data["refresh_token"] = token_data["refresh_token"]
    if token_data.get("scope"):
        data["granted_scopes"] = str(token_data["scope"]).split()
    data.pop("oauth_state", None)
    data.pop("post_auth_redirect", None)

    try:
        uinfo = requests.get(
            oauth.GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {data['access_token']}"},
            timeout=10,
        )
        if uinfo.ok:
            data["email"] = uinfo.json().get("email", "")
    except Exception:
        pass

    oauth.save_oauth(data)
    return RedirectResponse(url=f"{target_base}?auth_ok=1")


@router.post("/api/oauth/disconnect")
def api_oauth_disconnect(body: DisconnectBody) -> Dict[str, bool]:
    data = oauth.load_oauth()
    if body.clear_client:
        oauth.save_oauth({})
    else:
        for k in ("access_token", "refresh_token", "expires_at", "email", "oauth_state", "granted_scopes"):
            data.pop(k, None)
        oauth.save_oauth(data)
    return {"ok": True}


@router.get("/api/calendars")
def api_calendars() -> Dict[str, Any]:
    res = _gcal_request("GET", "/users/me/calendarList")
    items = []
    for c in res.get("items", []):
        items.append(
            {
                "id": c["id"],
                "summary": c.get("summaryOverride") or c.get("summary") or c["id"],
                "primary": bool(c.get("primary")),
                "backgroundColor": c.get("backgroundColor", "#1a73e8"),
                "foregroundColor": c.get("foregroundColor", "#ffffff"),
                "accessRole": c.get("accessRole", "reader"),
                "timeZone": c.get("timeZone", "UTC"),
            }
        )
    items.sort(key=lambda x: (not x["primary"], x["summary"].lower()))
    return {"calendars": items}


@router.get("/api/events")
def api_events(
    start: str = Query(...),
    end: str = Query(...),
    calendar_ids: str = Query("primary"),
) -> List[Dict[str, Any]]:
    cal_list = [c.strip() for c in calendar_ids.split(",") if c.strip()]
    if not cal_list:
        return []

    cal_meta: Dict[str, Dict[str, str]] = {}
    try:
        meta_res = _gcal_request("GET", "/users/me/calendarList")
        for c in meta_res.get("items", []):
            cal_meta[c["id"]] = {
                "summary": c.get("summaryOverride") or c.get("summary") or c["id"],
                "color": c.get("backgroundColor", "#1a73e8"),
                "accessRole": c.get("accessRole", "reader"),
            }
            if c.get("primary"):
                cal_meta["primary"] = cal_meta[c["id"]]
    except Exception:
        pass

    events_out: List[Dict[str, Any]] = []
    for cid in cal_list:
        params = {
            "timeMin": start,
            "timeMax": end,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 500,
        }
        res = _gcal_request("GET", f"/calendars/{quote(cid, safe='')}/events", params=params)
        meta = cal_meta.get(cid, {"summary": cid, "color": "#1a73e8", "accessRole": "writer"})
        for ev in res.get("items", []):
            if ev.get("status") == "cancelled":
                continue
            st = ev.get("start", {})
            en = ev.get("end", {})
            all_day = "date" in st
            start_val = st.get("date") or st.get("dateTime")
            end_val = en.get("date") or en.get("dateTime")
            events_out.append(
                {
                    "id": ev["id"],
                    "title": ev.get("summary") or "(无标题)",
                    "start": start_val,
                    "end": end_val,
                    "allDay": all_day,
                    "backgroundColor": meta["color"],
                    "borderColor": meta["color"],
                    "editable": meta["accessRole"] in ("owner", "writer"),
                    "extendedProps": {
                        "calendarId": cid,
                        "calendarSummary": meta["summary"],
                        "accessRole": meta["accessRole"],
                        "location": ev.get("location", ""),
                        "description": ev.get("description", ""),
                        "htmlLink": ev.get("htmlLink", ""),
                        "startTimeZone": st.get("timeZone", ""),
                        "endTimeZone": en.get("timeZone", ""),
                    },
                }
            )
    return events_out


def _build_time_payload(start: str, end: str, all_day: bool, tz: str) -> Dict[str, Any]:
    if all_day:
        return {
            "start": {"date": start[:10]},
            "end": {"date": end[:10]},
        }
    return {
        "start": {"dateTime": start, "timeZone": tz},
        "end": {"dateTime": end, "timeZone": tz},
    }


@router.post("/api/events")
def api_create_event(body: EventCreateBody) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "summary": body.summary,
        "location": body.location or "",
        "description": body.description or "",
    }
    payload.update(_build_time_payload(body.start, body.end, body.allDay, body.timeZone))
    created = _gcal_request(
        "POST",
        f"/calendars/{quote(body.calendarId, safe='')}/events",
        json_body=payload,
    )
    return {"event": created}


@router.patch("/api/events/{calendar_id}/{event_id}")
def api_patch_event(calendar_id: str, event_id: str, body: EventPatchBody) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    if body.summary is not None:
        payload["summary"] = body.summary
    if body.location is not None:
        payload["location"] = body.location
    if body.description is not None:
        payload["description"] = body.description
    if body.start is not None and body.end is not None:
        tz = body.timeZone or "Asia/Shanghai"
        payload.update(_build_time_payload(body.start, body.end, bool(body.allDay), tz))

    updated = _gcal_request(
        "PATCH",
        f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
        json_body=payload,
    )
    return {"event": updated}


@router.delete("/api/events/{calendar_id}/{event_id}")
def api_delete_event(calendar_id: str, event_id: str) -> Dict[str, bool]:
    _gcal_request(
        "DELETE",
        f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
    )
    return {"ok": True}


def _read_llm_api_key() -> str:
    key = os.environ.get("LLM_GATEWAY_API_KEY", "").strip()
    if key:
        return key
    env_file = os.path.expanduser("~/.env")
    if os.path.exists(env_file):
        for line in open(env_file, encoding="utf-8"):
            line = line.strip()
            if line.startswith("LLM_GATEWAY_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _extract_json_obj(text: str) -> Dict[str, Any]:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    else:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            s = s[start : end + 1]
    return json.loads(s)


@router.post("/api/ai/command")
def api_ai_command(body: AICommandBody) -> Dict[str, Any]:
    user_prompt = body.prompt.strip()
    if not user_prompt:
        raise HTTPException(status_code=400, detail="请输入日程指令")

    api_key = _read_llm_api_key()
    if not api_key:
        raise HTTPException(status_code=500, detail="未找到 LLM_GATEWAY_API_KEY，无法调用本机 New API 网关")

    try:
        tz_obj = ZoneInfo(body.timezone)
    except Exception:
        tz_obj = ZoneInfo("Asia/Shanghai")
    now_local = datetime.now(tz_obj)

    cals = api_calendars()["calendars"]
    writable_cals = [c for c in cals if c["accessRole"] in ("owner", "writer")]
    target_cids = body.calendar_ids or [c["id"] for c in cals if c["primary"]] or (
        [cals[0]["id"]] if cals else ["primary"]
    )

    t_min = (now_local - timedelta(days=7)).isoformat()
    t_max = (now_local + timedelta(days=60)).isoformat()
    events_ctx = []
    for cid in target_cids[:5]:
        try:
            res = _gcal_request(
                "GET",
                f"/calendars/{quote(cid, safe='')}/events",
                params={
                    "timeMin": t_min,
                    "timeMax": t_max,
                    "singleEvents": "true",
                    "orderBy": "startTime",
                    "maxResults": 100,
                },
            )
            for ev in res.get("items", []):
                if ev.get("status") == "cancelled":
                    continue
                st = ev.get("start", {})
                en = ev.get("end", {})
                events_ctx.append(
                    {
                        "eventId": ev["id"],
                        "calendarId": cid,
                        "summary": ev.get("summary") or "(无标题)",
                        "start": st.get("date") or st.get("dateTime"),
                        "end": en.get("date") or en.get("dateTime"),
                        "allDay": "date" in st,
                        "timeZone": st.get("timeZone", ""),
                        "location": ev.get("location", ""),
                    }
                )
        except Exception:
            continue

    weekday_zh = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now_local.weekday()]
    system_prompt = (
        "你是用户的 Google 日历智能助手。请根据当前时间、用户的日历列表和近期日程，"
        "把用户的自然语言指令解析为严格的 JSON（不要输出任何 markdown 之外的多余解释）。\n"
        "JSON 格式如下：\n"
        "{\n"
        '  "reply": "用简短中文告诉用户已执行什么操作或回答查询",\n'
        '  "operations": [\n'
        "    {\n"
        '      "action": "create" | "update" | "delete" | "answer",\n'
        '      "calendarId": "目标日历ID（新建时默认用主日历ID；修改/删除时必须与现有日程的 calendarId 一致）",\n'
        '      "eventId": "仅 update/delete 时必填，必须精确取自现有日程列表的 eventId",\n'
        '      "event": {\n'
        '        "summary": "日程标题",\n'
        '        "start": "YYYY-MM-DDTHH:MM:SS 或全天 YYYY-MM-DD",\n'
        '        "end": "YYYY-MM-DDTHH:MM:SS 或全天 YYYY-MM-DD（默认比 start 晚 1 小时）",\n'
        '        "allDay": false,\n'
        '        "timeZone": "Asia/Shanghai | Asia/Singapore | Asia/Tokyo | UTC 等 IANA 时区",\n'
        '        "location": "",\n'
        '        "description": ""\n'
        "      }\n"
        "    }\n"
        "  ]\n"
        "}\n"
        "规则：\n"
        "1. 若用户提到东京/日本，timeZone 用 Asia/Tokyo；新加坡用 Asia/Singapore；北京/上海/国内用 Asia/Shanghai；未指明则用用户当前默认时区。\n"
        "2. 若只是查询日程（如「下周有什么课」），action 设为 answer，operations 可为空或一条 answer，把答案写进 reply。\n"
        "3. 修改/删除时若找不到明确匹配的日程，不要瞎猜 eventId，改为 action=answer 并在 reply 中提示未找到匹配日程。"
    )
    user_ctx = {
        "now": now_local.isoformat(),
        "weekday": weekday_zh,
        "defaultTimeZone": str(tz_obj),
        "writableCalendars": [{"id": c["id"], "summary": c["summary"], "primary": c["primary"]} for c in writable_cals],
        "events": events_ctx[:100],
        "userInstruction": user_prompt,
    }

    gateway_url = os.environ.get("LLM_GATEWAY_BASE_URL", "http://127.0.0.1:4001/v1").rstrip("/") + "/chat/completions"
    env_model = os.environ.get("GCAL_AI_MODEL", "").strip()
    candidates = [env_model] if env_model else ["free-chat"]
    llm_resp = None
    last_err = ""
    messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for h in body.history[-10:]:
        role = h.get("role")
        content = (h.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:1000]})
    messages.append({"role": "user", "content": json.dumps(user_ctx, ensure_ascii=False)})

    for model_name in candidates:
        resp = requests.post(
            gateway_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model_name,
                "temperature": 0.1,
                "messages": messages,
            },
            timeout=45,
        )
        if resp.ok:
            llm_resp = resp
            break
        last_err = f"{model_name} ({resp.status_code}): {resp.text[:200]}"
    if llm_resp is None:
        raise HTTPException(status_code=502, detail=f"LLM 网关调用失败: {last_err}")

    raw_content = llm_resp.json()["choices"][0]["message"]["content"]
    try:
        plan = _extract_json_obj(raw_content)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM 返回格式无法解析为 JSON: {exc}")

    ops = plan.get("operations")
    if ops is None and "action" in plan:
        ops = [plan]
    ops = ops or []

    mutated = False
    executed = []
    default_cid = next((c["id"] for c in writable_cals if c["primary"]), writable_cals[0]["id"] if writable_cals else "primary")

    for op in ops:
        act = (op.get("action") or "answer").lower()
        cid = op.get("calendarId") or default_cid
        ev_id = op.get("eventId") or ""
        ev_data = op.get("event") or {}

        if act == "create":
            summary = (ev_data.get("summary") or "").strip()
            start = (ev_data.get("start") or "").strip()
            end = (ev_data.get("end") or "").strip()
            if not (summary and start and end):
                continue
            all_day = bool(ev_data.get("allDay", False)) or (len(start) == 10 and "T" not in start)
            tz = ev_data.get("timeZone") or str(tz_obj)
            payload = {
                "summary": summary,
                "location": ev_data.get("location") or "",
                "description": ev_data.get("description") or "",
            }
            payload.update(_build_time_payload(start, end, all_day, tz))
            created = _gcal_request("POST", f"/calendars/{quote(cid, safe='')}/events", json_body=payload)
            executed.append({"action": "create", "id": created.get("id"), "summary": summary})
            mutated = True

        elif act == "update":
            if not ev_id:
                continue
            payload = {}
            for fld in ("summary", "location", "description"):
                if ev_data.get(fld) is not None:
                    payload[fld] = ev_data[fld]
            if ev_data.get("start") and ev_data.get("end"):
                all_day = bool(ev_data.get("allDay", False)) or (len(ev_data["start"]) == 10 and "T" not in ev_data["start"])
                tz = ev_data.get("timeZone") or str(tz_obj)
                payload.update(_build_time_payload(ev_data["start"], ev_data["end"], all_day, tz))
            if payload:
                updated = _gcal_request(
                    "PATCH",
                    f"/calendars/{quote(cid, safe='')}/events/{quote(ev_id, safe='')}",
                    json_body=payload,
                )
                executed.append({"action": "update", "id": updated.get("id"), "summary": updated.get("summary")})
                mutated = True

        elif act == "delete":
            if not ev_id:
                continue
            _gcal_request("DELETE", f"/calendars/{quote(cid, safe='')}/events/{quote(ev_id, safe='')}")
            executed.append({"action": "delete", "id": ev_id})
            mutated = True

        else:
            executed.append({"action": "answer"})

    return {
        "ok": True,
        "reply": plan.get("reply") or "已完成处理",
        "mutated": mutated,
        "executed": executed,
    }
