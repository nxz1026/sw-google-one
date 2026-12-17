# sw-google-one

统一的个人 Google 全家桶本地镜像与联动服务（`https://shegong.me/calendar/`、`https://shegong.me/notebook/`）。

## 模块
- `sw_google_one/oauth.py`：统一 Google OAuth 2.0 凭据与 Token 刷新（Calendar + Notebook + Drive + Userinfo），携带 `x-goog-user-project`（默认 `nd0104`）。
- `sw_google_one/calendar_router.py`：Google Calendar 镜像（兼容原 `gcal_mirror` 所有端点，供 `social-worker` 与 `/calendar/` 前端使用）。
- `sw_google_one/notebook_router.py`：Google Gemini Notebook (`notebook.googleapis.com/v1`) + Google Drive (`drive/v3`) 联动与轻量文本编辑草稿。
- `sw_google_one/app.py`：FastAPI 入口，默认监听 `127.0.0.1:8088`。
