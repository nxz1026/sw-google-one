"""Google Hub FastAPI entrypoint."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import calendar_router, notebook_router, oauth

app = FastAPI(title="SW Google One")

# Static assets
app.mount("/static", StaticFiles(directory=str(oauth.STATIC_DIR / "calendar")), name="cal_static_root")
app.mount("/calendar/static", StaticFiles(directory=str(oauth.STATIC_DIR / "calendar")), name="cal_static")
app.mount("/notebook/static", StaticFiles(directory=str(oauth.STATIC_DIR / "notebook")), name="nb_static")

# Mount Calendar at both root (backward compatibility for /calendar/ nginx proxy & social-worker) and /calendar
app.include_router(calendar_router.router)
app.include_router(calendar_router.router, prefix="/calendar")

# Mount Notebook + Drive at /notebook
app.include_router(notebook_router.router, prefix="/notebook")
