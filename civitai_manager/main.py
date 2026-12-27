import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, unquote, urlencode

import httpx
from fastapi import FastAPI, Form, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from server_admin.web_security import (
    LoginThrottle,
    RequireLogin,
    SameOriginOnly,
    configure_logging,
    cookies_need_https,
    safe_next,
    wait_message,
)

from . import config, downloads, metadata_store
from .aria2_client import Aria2Client
from .aria2_client import TERMINAL_STATUSES as ARIA2_TERMINAL_STATUSES
from .civitai_client import CivitAIClient
from .errors import summarize_upstream_error
from .formatting import format_commercial_use
from .invokeai_client import InvokeAIClient
from .sanitize import html_to_text
from .urls import is_civitai_url

# Set up here (not in a __main__ guard) because uvicorn imports this
# module directly rather than running it as a script — this is the only
# place the process-wide root logger gets configured. Output goes to
# stdout/stderr, which the Server Admin supervisor already redirects to
# /tmp/server-admin/logs/civitai-manager.log.
configure_logging(config.LOG_LEVEL)
logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"completed", "error", "cancelled"}
MAX_STATUS_POLL_ERRORS = 5

# CivitAI has no published enum for this — curated to the base models that
# actually show up most often in search results today.
BASE_MODEL_CHOICES = [
    "SD 1.5",
    "SDXL 1.0",
    "Pony",
    "Illustrious",
    "NoobAI",
    "Anima",
    "Flux.1 D",
    "SD 3.5",
    "Other",
]

INSTALL_METADATA_POLL_SECONDS = 2.0
INSTALL_METADATA_MAX_POLL_SECONDS = 1800.0  # give up after 30 minutes of polling

# Checkpoints can be tens of GB over a slow link, so downloads get a much
# longer poll ceiling than installs.
DOWNLOAD_TRACK_POLL_SECONDS = 2.0
DOWNLOAD_TRACK_MAX_POLL_SECONDS = 6 * 3600.0  # give up after 6 hours of polling

# asyncio.create_task() does not keep a strong reference to the task itself —
# if nothing else holds one, the task can be garbage-collected mid-await
# (e.g. during the poll loop's asyncio.sleep), silently aborting it. Keep
# background install-tracking tasks alive here until they finish.
_background_install_tasks: set[asyncio.Task] = set()
# Same reasoning, for the background aria2-tracking tasks started below.
_background_download_tasks: set[asyncio.Task] = set()


def _build_sidecar_metadata(model: dict, version_id: int) -> dict:
    version = next((v for v in model.get("modelVersions", []) if v.get("id") == version_id), None)
    creator = model.get("creator") or {}
    return {
        "civitai_model_id": model.get("id"),
        "civitai_version_id": version_id,
        "civitai_url": f"https://civitai.com/models/{model['id']}" if model.get("id") else None,
        "model_name": model.get("name"),
        "type": model.get("type"),
        "base_model": version.get("baseModel") if version else None,
        "creator_username": creator.get("username"),
        "description": model.get("description"),
        "trigger_words": (version.get("trainedWords") if version else None) or [],
        "tags": [t.get("name") if isinstance(t, dict) else t for t in (model.get("tags") or [])],
        "stats": model.get("stats"),
        "allowCommercialUse": model.get("allowCommercialUse"),
        "allowDerivatives": model.get("allowDerivatives"),
        "nsfw": model.get("nsfw"),
        "publishedAt": model.get("publishedAt"),
        "versions": [
            {
                "id": v.get("id"),
                "name": v.get("name"),
                "images": (v.get("images") or [])[:1],
            }
            for v in model.get("modelVersions", [])
        ],
        "installed_version_id": version_id,
        "installed_version_name": version.get("name") if version else None,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_installed_path(job: dict) -> str | None:
    # Confirmed against a live pod: a completed ModelInstallJob's config_out.path
    # holds the installed model's on-disk path for local-source (inplace) installs.
    # Only this field has been observed directly — the other fallbacks below are
    # speculative, kept for payload shapes (e.g. URL-sourced installs) not yet
    # confirmed against a live server.
    config_out = job.get("config_out") if isinstance(job.get("config_out"), dict) else None
    if config_out and config_out.get("path"):
        return config_out["path"]
    config_in_speculative = job.get("config") if isinstance(job.get("config"), dict) else None
    if config_in_speculative and config_in_speculative.get("path"):
        return config_in_speculative["path"]
    if job.get("path"):
        return job["path"]
    return None


async def _wait_for_completed_job(invokeai: "InvokeAIClient", job_id: str) -> dict | None:
    # Shared by every background install-tracking task below. Runs
    # independently of any client connection so this doesn't depend on a
    # browser tab staying open/visible for the entire install — see
    # docs/superpowers/specs/2026-07-19-installed-page-mirror-design.md,
    # "Server-side install-completion tracking". Returns the completed job
    # dict on success; returns None (having already logged why) if the job
    # errored, failed, or never reached a terminal status within the bound.
    max_attempts = int(INSTALL_METADATA_MAX_POLL_SECONDS / INSTALL_METADATA_POLL_SECONDS)
    for _ in range(max_attempts):
        await asyncio.sleep(INSTALL_METADATA_POLL_SECONDS)
        try:
            job = await invokeai.get_install_job(job_id)
        except httpx.HTTPError:
            logger.warning("Lost contact with InvokeAI tracking install job %s", job_id, exc_info=True)
            return None
        if job.get("status") not in TERMINAL_STATUSES:
            continue
        if job.get("status") != "completed":
            logger.info("Install job %s did not complete successfully (status=%s)", job_id, job.get("status"))
            return None
        return job
    logger.warning(
        "Install job %s did not reach a terminal status within %s seconds; giving up",
        job_id, INSTALL_METADATA_MAX_POLL_SECONDS,
    )
    return None


async def _apply_civitai_fields(
    invokeai: "InvokeAIClient", job: dict, trigger_words: list[str] | None, civitai_url: str | None
) -> None:
    # InvokeAI doesn't keep trigger_phrases/source_url sent with an install
    # (see InvokeAIClient.update_model_config), so both install paths set them
    # on the finished model record. Harmless on model types without trigger
    # phrases (e.g. TextualInversion): InvokeAI just doesn't add the key.
    config_out = job.get("config_out") if isinstance(job.get("config_out"), dict) else {}
    model_key = config_out.get("key")
    changes = {k: v for k, v in {"trigger_phrases": trigger_words, "source_url": civitai_url}.items() if v}
    if not (model_key and changes):
        return
    try:
        await invokeai.update_model_config(model_key, changes)
        logger.info("Applied %s to model %s after install", list(changes), model_key)
    except httpx.HTTPError:
        logger.warning("Failed to apply %s to model %s after install", list(changes), model_key, exc_info=True)
        installed_path = _extract_installed_path(job)
        if installed_path:
            metadata_store.write_background_error(
                installed_path, "Trigger words/source link may not have saved to InvokeAI."
            )


async def _track_install_metadata(app: FastAPI, job_id: str, model_id: int, version_id: int) -> None:
    invokeai: InvokeAIClient = app.state.invokeai
    civitai: CivitAIClient = app.state.civitai
    job = await _wait_for_completed_job(invokeai, job_id)
    if job is None:
        return
    installed_path = _extract_installed_path(job)
    if not installed_path:
        logger.warning(
            "Install job %s completed but no installed path found in job payload; "
            "skipping metadata capture. job=%s", job_id, job,
        )
        return
    try:
        model = await civitai.get_model(model_id)
    except httpx.HTTPError:
        logger.warning(
            "Failed to fetch CivitAI model %s for metadata capture after install",
            model_id, exc_info=True,
        )
        metadata_store.write_background_error(
            installed_path, "Couldn't fetch CivitAI details after install — metadata is missing on this model's page."
        )
        return
    metadata = _build_sidecar_metadata(model, version_id)
    metadata_store.write_sidecar(installed_path, metadata)
    await _apply_civitai_fields(invokeai, job, metadata["trigger_words"], metadata["civitai_url"])
    logger.info(
        "Captured install metadata for model_id=%s version_id=%s at %s",
        model_id, version_id, installed_path,
    )


async def _track_download_install(
    app: FastAPI,
    job_id: str,
    civitai_model_id: int | None,
    civitai_version_id: int | None,
    trigger_words: list[str] | None,
    civitai_url: str | None,
) -> None:
    # Two follow-ups that only apply to installs started from the Downloads
    # page (POST /downloads/{filename}/install) — unlike the direct "Install"
    # button, that flow already has CivitAI metadata captured at download
    # time and passes it as install-time config overrides:
    #
    #   1. InvokeAI drops trigger_phrases/source_url from that install-time
    #      config, so apply them afterwards (_apply_civitai_fields).
    #   2. This install path was never wired into the Installed-page
    #      metadata sidecar capture that POST /install already gets via
    #      _track_install_metadata — do the same capture here.
    invokeai: InvokeAIClient = app.state.invokeai
    civitai: CivitAIClient = app.state.civitai
    job = await _wait_for_completed_job(invokeai, job_id)
    if job is None:
        return

    # Computed once, up front, so both follow-ups below can attach a
    # background error to the right model even if the metadata-capture
    # follow-up never runs (e.g. no civitai_model_id was passed).
    installed_path = _extract_installed_path(job)

    await _apply_civitai_fields(invokeai, job, trigger_words, civitai_url)

    if not (civitai_model_id and civitai_version_id):
        return
    if not installed_path:
        logger.warning(
            "Download-install job %s completed but no installed path found in job payload; "
            "skipping metadata capture. job=%s", job_id, job,
        )
        return
    try:
        model = await civitai.get_model(civitai_model_id)
    except httpx.HTTPError:
        logger.warning(
            "Failed to fetch CivitAI model %s for metadata capture after download-install",
            civitai_model_id, exc_info=True,
        )
        metadata_store.write_background_error(
            installed_path, "Couldn't fetch CivitAI details after install — metadata is missing on this model's page."
        )
        return
    metadata_store.write_sidecar(installed_path, _build_sidecar_metadata(model, civitai_version_id))
    logger.info(
        "Captured download-install metadata for model_id=%s version_id=%s at %s",
        civitai_model_id, civitai_version_id, installed_path,
    )


def _download_progress(job: dict) -> dict:
    completed = int(job.get("completedLength") or 0)
    total = int(job.get("totalLength") or 0)
    verified = int(job.get("verifiedLength") or 0)
    # aria2 keeps a checksummed job in "active" status while it hashes the
    # completed file — completedLength/downloadSpeed alone make that phase
    # look identically stalled to a genuine stuck transfer, so surface
    # verifiedLength (only meaningful once verifying) as its own progress bar.
    verifying = bool(total) and completed >= total and job.get("status") not in ARIA2_TERMINAL_STATUSES
    return {
        "progress_pct": round(completed / total * 100, 1) if total else None,
        "verifying": verifying,
        "verify_pct": round(verified / total * 100, 1) if verifying and total else None,
    }


async def _track_download(app: FastAPI, gid: str) -> None:
    # Runs independently of any client connection, same rationale as
    # _wait_for_completed_job above — without this, a download's terminal
    # status (and the aria2 control-file cleanup that depends on it) was only
    # ever discovered by the one browser tab polling GET /download/{gid}/status,
    # so navigating away left the file invisible on the Downloads page
    # (list_downloaded_files() hides anything with a `.aria2` control file
    # next to it) until someone happened to reopen that exact status view.
    aria2: Aria2Client = app.state.aria2
    active: dict[str, dict] = app.state.active_downloads
    max_attempts = int(DOWNLOAD_TRACK_MAX_POLL_SECONDS / DOWNLOAD_TRACK_POLL_SECONDS)
    for _ in range(max_attempts):
        try:
            job = await aria2.tell_status(gid)
        except httpx.HTTPError:
            logger.warning("Lost contact with aria2 tracking download gid=%s", gid, exc_info=True)
            active.pop(gid, None)
            return
        if gid in active:
            active[gid]["job"] = job
        if job.get("status") in ARIA2_TERMINAL_STATUSES:
            logger.info("Download gid=%s reached terminal status %s (background tracker)", gid, job.get("status"))
            await aria2.cleanup_control_file(gid)
            active.pop(gid, None)
            return
        await asyncio.sleep(DOWNLOAD_TRACK_POLL_SECONDS)
    logger.warning(
        "Download gid=%s did not reach a terminal status within %s seconds; giving up tracking",
        gid, DOWNLOAD_TRACK_MAX_POLL_SECONDS,
    )
    active.pop(gid, None)


def _active_downloads_view(app: FastAPI) -> list[dict]:
    rows = []
    for gid, entry in list(app.state.active_downloads.items()):
        job = entry.get("job", {})
        rows.append({
            "gid": gid,
            "filename": entry.get("filename"),
            "metadata": entry.get("metadata") or {},
            "job": job,
            "queued_at": entry.get("queued_at"),
            **_download_progress(job),
        })
    rows.sort(key=lambda r: r["queued_at"] or datetime.min.replace(tzinfo=timezone.utc))
    return rows


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("civitai_manager starting up")
    app.state.civitai = CivitAIClient()
    app.state.invokeai = InvokeAIClient()
    app.state.aria2 = Aria2Client()
    # gid -> {filename, metadata, queued_at, job}; populated by POST /download,
    # kept fresh by _track_download, and read by the Downloads page so
    # in-flight downloads are visible even after the page that started them
    # has been closed.
    app.state.active_downloads = {}
    try:
        yield
    finally:
        await app.state.civitai.aclose()
        await app.state.invokeai.aclose()
        await app.state.aria2.aclose()
        logger.info("civitai_manager shutting down")


login_throttle = LoginThrottle()

app = FastAPI(lifespan=lifespan)
# The last one added runs first, so RequireLogin can read request.session.
app.add_middleware(RequireLogin, config=config, variables=("CIVITAI_MANAGER_USERNAME", "CIVITAI_MANAGER_PASSWORD"))
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    session_cookie="civitai_manager_session",
    https_only=cookies_need_https(os.environ),
    # Not "strict", which would show the login page after every click on a link
    # in RunPod's console. SameOriginOnly is what stops other sites' requests.
    same_site="lax",
)
app.add_middleware(SameOriginOnly)
BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/browse"):
    return templates.TemplateResponse(request, "login.html", {"next": next, "error": None})


@app.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/browse")
):
    next = safe_next(next, "/browse")
    if wait_s := login_throttle.wait_seconds():
        error, headers = wait_message(wait_s)
        return templates.TemplateResponse(
            request, "login.html", {"next": next, "error": error}, status_code=429, headers=headers
        )
    if (
        config.AUTH_USERNAME
        and config.AUTH_PASSWORD
        and secrets.compare_digest(username.encode(), config.AUTH_USERNAME.encode())
        and secrets.compare_digest(password.encode(), config.AUTH_PASSWORD.encode())
    ):
        login_throttle.succeeded()
        request.session["authenticated"] = True
        logger.info("Login succeeded")
        return RedirectResponse(url=next, status_code=303)
    login_throttle.failed()
    logger.warning("Login failed for user %r", username[:64])
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "error": "Invalid username or password."}, status_code=401
    )


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login")


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def render_error(request: Request, message: str, status_code: int = 200) -> HTMLResponse:
    template = "_error.html" if is_htmx(request) else "error.html"
    return templates.TemplateResponse(
        request, template, {"message": message}, status_code=status_code
    )


@app.exception_handler(httpx.HTTPError)
async def httpx_error_handler(request: Request, exc: httpx.HTTPError) -> HTMLResponse:
    # This is the only place the real exception is visible — the generic
    # user-facing message alone can't tell you which upstream call failed or
    # why. Logging it here means the log viewer shows the actual cause
    # instead of requiring a manual curl against InvokeAI/aria2 to diagnose.
    logger.exception("Unhandled upstream error on %s %s", request.method, request.url.path, exc_info=exc)
    # CivitAI's own search backend periodically returns 503 under load
    # (confirmed live: "Model search is temporarily overloaded — please
    # retry.", independent of anything on our side — plain listing without a
    # text query keeps working). Every InvokeAI/aria2 call already has its
    # own local try/except with a tailored message, so in practice only
    # CivitAI calls (browse, model_detail) ever reach this global handler —
    # but check the host rather than assume that stays true.
    if (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code == 503
        and exc.request.url.host == "civitai.com"
    ):
        detail = None
        try:
            detail = exc.response.json().get("error")
        except (ValueError, AttributeError):
            pass
        message = "CivitAI is temporarily unavailable"
        if detail:
            message += f" ({detail})"
        message += " — this is on CivitAI's end, not the app. Try again in a few minutes."
        return render_error(request, message, status_code=502)
    return render_error(request, summarize_upstream_error(exc, "CivitAI"), status_code=502)


@app.get("/")
async def index():
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/browse")


@app.get("/browse", response_class=HTMLResponse)
async def browse(
    request: Request,
    q: str = "",
    types: str = "",
    base_model: str = "",
    sort: str = "Most Downloaded",
    period: str = "AllTime",
    # CivitAI excludes NSFW-flagged models unless `nsfw=true` is explicitly
    # sent — defaulting to "true" here so listings include NSFW out of the box.
    nsfw: str = "true",
    cursor: str = "",
    prev: str = "",
    refresh: bool = False,
):
    # CivitAI's search API only supports cursor-based pagination (a `page`
    # number can't be combined with a text `query`), so "Prev" is implemented
    # by keeping a stack of visited cursors in the `prev` query param.
    type_list = [t for t in types.split(",") if t]
    base_model_list = [base_model] if base_model else None
    nsfw_bool = nsfw != "false"
    results = await request.app.state.civitai.search_models(
        query=q,
        types=type_list,
        base_models=base_model_list,
        sort=sort,
        period=period,
        nsfw=nsfw_bool,
        cursor=cursor,
        refresh=refresh,
    )
    # "_root_" is a sentinel for "the first page" (cursor=""), since an empty
    # string can't be told apart from "no entry" once joined into the `prev`
    # query param's comma-separated stack.
    prev_stack = [c for c in prev.split(",") if c]
    prev_target = prev_stack[-1] if prev_stack else ""
    # Carried through model card links so "Back to Browse" restores this exact
    # search/filter/page state instead of resetting to a blank first page.
    return_to = quote(
        urlencode({
            "q": q, "types": types, "base_model": base_model, "sort": sort,
            "period": period, "nsfw": nsfw, "cursor": cursor, "prev": prev,
        }),
        safe="",
    )
    context = {
        "request": request,
        "active_nav": "browse",
        "models": results.get("items", results.get("models", [])),
        "metadata": results.get("metadata", {}),
        "q": q,
        "types": types,
        "base_model": base_model,
        "base_model_choices": BASE_MODEL_CHOICES,
        "sort": sort,
        "period": period,
        "nsfw": nsfw,
        "cursor": cursor,
        "has_prev": bool(prev_stack),
        "prev_cursor": "" if prev_target == "_root_" else prev_target,
        "prev_param": ",".join(prev_stack[:-1]),
        "next_prev_param": ",".join([*prev_stack, cursor or "_root_"]),
        "return_to": return_to,
        "has_active_filters": bool(
            q or type_list or base_model or sort != "Most Downloaded" or period != "AllTime" or nsfw == "false"
        ),
    }
    template = "browse_results.html" if is_htmx(request) else "browse.html"
    return templates.TemplateResponse(request, template, context)


@app.get("/models/{model_id}", response_class=HTMLResponse)
async def model_detail(
    request: Request,
    model_id: int,
    refresh: bool = False,
    return_to: str = "",
    version: int = 0,
):
    model = await request.app.state.civitai.get_model(model_id, refresh=refresh)
    model = {**model, "allowCommercialUse_display": format_commercial_use(model.get("allowCommercialUse"))}

    back_url = f"/browse?{unquote(return_to)}" if return_to else "/browse"
    versions = model.get("modelVersions", [])
    active_version = next((v for v in versions if v["id"] == version), versions[0] if versions else None)

    context = {
        "request": request,
        "model": model,
        "active_nav": "browse",
        "back_url": back_url,
        "return_to": return_to,
        "versions": versions,
        "active_version": active_version,
        "civitai_url": f"https://civitai.com/models/{model_id}",
    }
    # Version tab clicks hx-get this same route — the partial swaps the version
    # body via hx-target/hx-select and relocates the sidebar install panel via
    # an out-of-band swap, both driven from the one response.
    template = "_version_update.html" if is_htmx(request) else "model_detail.html"
    return templates.TemplateResponse(request, template, context)


@app.get("/models/{model_id}/versions/{version_id}/gallery", response_class=HTMLResponse)
async def version_gallery(request: Request, model_id: int, version_id: int, refresh: bool = False):
    # Lazily enriches a version's thumbnails with generation metadata (prompt,
    # sampler, etc.) — only fetched once a version is actually expanded, since
    # fetching this for every version up front doesn't scale to models with
    # dozens of versions (one extra request per version).
    try:
        images = await request.app.state.civitai.get_version_images(version_id, refresh=refresh)
    except httpx.HTTPError as exc:
        logger.warning(
            "Failed to load gallery for model_id=%s version_id=%s", model_id, version_id, exc_info=True
        )
        return templates.TemplateResponse(
            request, "_gallery.html",
            {
                "images": [], "error": summarize_upstream_error(exc, "CivitAI"),
                "retry_url": f"/models/{model_id}/versions/{version_id}/gallery",
            },
        )
    return templates.TemplateResponse(request, "_gallery.html", {"images": images, "error": None})


@app.post("/install", response_class=HTMLResponse)
async def install(
    request: Request,
    download_url: str = Form(...),
    model_id: str = Form(""),
    version_id: str = Form(""),
):
    if not is_civitai_url(download_url):
        logger.warning("Refused an address that is not on CivitAI: %s", download_url[:200])
        return render_error(request, "That is not a CivitAI download address.")
    logger.info("Install requested: %s", download_url)
    try:
        job = await request.app.state.invokeai.install_model(
            download_url, config.CIVITAI_API_TOKEN
        )
    except httpx.HTTPError as exc:
        logger.warning("Install request rejected by InvokeAI for %s", download_url, exc_info=True)
        return render_error(request, summarize_upstream_error(exc, "InvokeAI"))
    logger.info("Install job %s started for %s (status=%s)", job.get("id"), download_url, job.get("status"))
    # InvokeAI numbers its jobs from 0, so test for None.
    if job.get("id") is not None and model_id and version_id:
        task = asyncio.create_task(
            _track_install_metadata(request.app, job["id"], int(model_id), int(version_id))
        )
        _background_install_tasks.add(task)
        task.add_done_callback(_background_install_tasks.discard)
    return templates.TemplateResponse(
        request,
        "_install_status.html",
        {"job": job, "terminal": job.get("status") in TERMINAL_STATUSES},
    )


@app.get("/install/{job_id}/status", response_class=HTMLResponse)
async def install_status(request: Request, job_id: int, error_streak: int = 0):
    try:
        job = await request.app.state.invokeai.get_install_job(job_id)
    except httpx.HTTPError as exc:
        error_streak += 1
        logger.warning(
            "Lost contact with InvokeAI polling install job %s (streak=%s)", job_id, error_streak, exc_info=True
        )
        return templates.TemplateResponse(
            request, "_install_status.html",
            {
                "job": {"id": job_id, "status": "unknown"},
                "terminal": False,
                "poll_error": summarize_upstream_error(exc, "InvokeAI"),
                "error_streak": error_streak,
                "can_retry": error_streak >= MAX_STATUS_POLL_ERRORS,
            },
        )
    if job.get("status") in TERMINAL_STATUSES:
        logger.info("Install job %s reached terminal status %s", job_id, job.get("status"))
    return templates.TemplateResponse(
        request, "_install_status.html",
        {"job": job, "terminal": job.get("status") in TERMINAL_STATUSES, "poll_error": None, "error_streak": 0, "can_retry": False},
    )


@app.post("/download", response_class=HTMLResponse)
async def download(
    request: Request,
    download_url: str = Form(...),
    filename: str = Form(...),
    sha256: str = Form(""),
    model_id: str = Form(""),
    model_name: str = Form(""),
    model_type: str = Form(""),
    version_id: str = Form(""),
    base_model: str = Form(""),
    civitai_url: str = Form(""),
    description: str = Form(""),
    trigger_words: str = Form(""),
    thumbnail_url: str = Form(""),
):
    if not is_civitai_url(download_url):
        logger.warning("Refused an address that is not on CivitAI: %s", download_url[:200])
        return render_error(request, "That is not a CivitAI download address.")
    logger.info("Download-to-folder requested: %s -> %s", download_url, filename)
    try:
        gid = await request.app.state.aria2.add_download(download_url, filename, sha256 or None)
        job = await request.app.state.aria2.tell_status(gid)
    except httpx.HTTPError as exc:
        logger.warning("aria2 daemon unreachable queueing download for %s", filename, exc_info=True)
        return render_error(request, summarize_upstream_error(exc, "the download daemon"))
    # aria2 sanitizes `filename` down to a bare basename before writing the
    # file (see aria2_client._sanitize_filename) — the sidecar must be keyed
    # off the actual on-disk name reported in the job, or it won't be found
    # by list_downloaded_files() later. Fall back to a `.name`-only version of
    # the client-supplied `filename` (never the raw form value) so a missing
    # `files` entry in the aria2 response can't be used to write a sidecar
    # outside CIVITAI_DOWNLOAD_DIR via a "../"-laden filename.
    actual_names = [Path(f["path"]).name for f in job.get("files", [])]
    actual_name = actual_names[0] if actual_names else Path(filename).name
    # civitai_url is echoed back from a hidden form field, which any client
    # can freely edit before submitting — validate the scheme before it's
    # persisted and later rendered as an <a href> on the Downloads page.
    if civitai_url and not civitai_url.startswith(("http://", "https://")):
        civitai_url = ""
    if thumbnail_url and not thumbnail_url.startswith(("http://", "https://")):
        thumbnail_url = ""
    trigger_words_list = [w for w in (w.strip() for w in trigger_words.split(",")) if w]
    metadata = {
        "model_id": model_id or None,
        "model_name": model_name or None,
        "model_type": model_type or None,
        "version_id": version_id or None,
        "base_model": base_model or None,
        "civitai_url": civitai_url or None,
        "description": description or None,
        "trigger_words": trigger_words_list,
        "sha256": sha256 or None,
        "thumbnail_url": thumbnail_url or None,
    }
    metadata = {k: v for k, v in metadata.items() if v is not None}
    sidecar_target = (Path(config.CIVITAI_DOWNLOAD_DIR) / actual_name).resolve()
    download_dir = Path(config.CIVITAI_DOWNLOAD_DIR).resolve()
    logger.debug("Download /download: received trigger_words=%r, parsed to=%s, final metadata=%s", trigger_words, trigger_words_list, metadata)
    if metadata and sidecar_target.parent == download_dir:
        downloads.write_sidecar(sidecar_target, metadata)
        logger.debug("Sidecar written to %s with keys: %s", sidecar_target, list(metadata.keys()))
    if job.get("status") in ARIA2_TERMINAL_STATUSES:
        await request.app.state.aria2.cleanup_control_file(gid)
    else:
        request.app.state.active_downloads[gid] = {
            "filename": actual_name,
            "metadata": metadata,
            "queued_at": datetime.now(timezone.utc),
            "job": job,
        }
        task = asyncio.create_task(_track_download(request.app, gid))
        _background_download_tasks.add(task)
        task.add_done_callback(_background_download_tasks.discard)
    logger.info("Download gid=%s queued for %s (status=%s)", gid, filename, job.get("status"))
    return templates.TemplateResponse(
        request,
        "_download_status.html",
        {
            "job": job,
            "terminal": job.get("status") in ARIA2_TERMINAL_STATUSES,
            **_download_progress(job),
        },
    )


@app.get("/download/{gid}/status", response_class=HTMLResponse)
async def download_status(
    request: Request, gid: Annotated[str, PathParam(pattern=r"^[0-9a-fA-F]{1,16}$")], error_streak: int = 0
):
    try:
        job = await request.app.state.aria2.tell_status(gid)
    except httpx.HTTPError as exc:
        error_streak += 1
        logger.warning(
            "Lost contact with aria2 polling gid=%s (streak=%s)", gid, error_streak, exc_info=True
        )
        return templates.TemplateResponse(
            request, "_download_status.html",
            {
                "job": {"gid": gid, "status": "unknown"},
                "terminal": False,
                "poll_error": summarize_upstream_error(exc, "the download daemon"),
                "error_streak": error_streak,
                "can_retry": error_streak >= MAX_STATUS_POLL_ERRORS,
            },
        )
    active = request.app.state.active_downloads
    if job.get("status") in ARIA2_TERMINAL_STATUSES:
        logger.info("Download gid=%s reached terminal status %s", gid, job.get("status"))
        await request.app.state.aria2.cleanup_control_file(gid)
        active.pop(gid, None)
    elif gid in active:
        active[gid]["job"] = job
    return templates.TemplateResponse(
        request, "_download_status.html",
        {
            "job": job,
            "terminal": job.get("status") in ARIA2_TERMINAL_STATUSES,
            "poll_error": None,
            "error_streak": 0,
            "can_retry": False,
            **_download_progress(job),
        },
    )


@app.get("/downloads", response_class=HTMLResponse)
async def downloads_list(request: Request):
    files = downloads.list_downloaded_files(Path(config.CIVITAI_DOWNLOAD_DIR))
    try:
        installed_models = await request.app.state.invokeai.list_models()
        installed_paths = {
            str(Path(m["path"]).resolve()) for m in installed_models if m.get("path")
        }
        invokeai_error = None
    except httpx.HTTPError:
        installed_paths = set()
        invokeai_error = "InvokeAI is not reachable right now — install status is unknown."
    for f in files:
        f["installed"] = str(f["path"].resolve()) in installed_paths
    return templates.TemplateResponse(
        request,
        "downloads.html",
        {
            "files": files,
            "error": invokeai_error,
            "active_nav": "downloads",
            "active": _active_downloads_view(request.app),
        },
    )


@app.get("/downloads/active", response_class=HTMLResponse)
async def downloads_active(request: Request, known_gids: str = ""):
    active = _active_downloads_view(request.app)
    current_gids = {row["gid"] for row in active}
    previously_known = {g for g in known_gids.split(",") if g}
    # A gid the client was watching that has since dropped out of the active
    # registry just finished (or errored out) — refresh the completed-files
    # table too, since that's the only signal this fragment has that
    # something new belongs there now.
    finished = bool(previously_known - current_gids)
    context = {"active": active, "known_gids": ",".join(sorted(current_gids))}
    if finished:
        files = downloads.list_downloaded_files(Path(config.CIVITAI_DOWNLOAD_DIR))
        try:
            installed_models = await request.app.state.invokeai.list_models()
            installed_paths = {
                str(Path(m["path"]).resolve()) for m in installed_models if m.get("path")
            }
        except httpx.HTTPError:
            installed_paths = set()
        for f in files:
            f["installed"] = str(f["path"].resolve()) in installed_paths
        context["files"] = files
        context["refresh_table"] = True
    return templates.TemplateResponse(request, "_active_downloads.html", context)


@app.get("/downloads/{filename}", response_class=HTMLResponse)
async def download_detail(request: Request, filename: str):
    download_dir = Path(config.CIVITAI_DOWNLOAD_DIR).resolve()
    target = (download_dir / filename).resolve()
    if download_dir not in target.parents or not target.is_file():
        return render_error(request, "That file could not be found.", status_code=404)
    metadata = downloads.read_sidecar(target)
    try:
        installed_models = await request.app.state.invokeai.list_models()
        installed = str(target) in {
            str(Path(m["path"]).resolve()) for m in installed_models if m.get("path")
        }
        invokeai_error = None
    except httpx.HTTPError:
        installed = None
        invokeai_error = "InvokeAI is not reachable right now — install status is unknown."
    context = {
        "request": request,
        "file": {
            "name": target.name,
            "size": target.stat().st_size,
            "installed": installed,
            "invokeai_error": invokeai_error,
        },
        "metadata": metadata,
        "active_nav": "downloads",
    }
    return templates.TemplateResponse(request, "download_detail.html", context)


@app.post("/downloads/{filename}/install", response_class=HTMLResponse)
async def downloads_install(request: Request, filename: str):
    download_dir = Path(config.CIVITAI_DOWNLOAD_DIR).resolve()
    target = (download_dir / filename).resolve()
    if download_dir not in target.parents or not target.is_file():
        return render_error(request, "That file could not be found.", status_code=404)

    metadata = downloads.read_sidecar(target) or {}
    logger.debug("Install /downloads/{filename}/install: read sidecar metadata=%s", metadata)
    install_config = {
        "name": metadata.get("model_name"),
        "description": html_to_text(metadata.get("description")),
        "trigger_phrases": metadata.get("trigger_words"),
        "source_url": metadata.get("civitai_url"),
    }
    install_config = {k: v for k, v in install_config.items() if v is not None}
    logger.debug("Install built config (after filtering)=%s", install_config)

    logger.info("Install-from-download requested: %s", target)
    try:
        job = await request.app.state.invokeai.install_model(
            str(target), inplace=True, config=install_config
        )
    except httpx.HTTPError as exc:
        logger.warning("Install request rejected by InvokeAI for %s", target, exc_info=True)
        return render_error(request, summarize_upstream_error(exc, "InvokeAI"))
    logger.info("Install job %s started for %s (status=%s)", job.get("id"), target, job.get("status"))
    if job.get("id") is not None:
        raw_model_id = metadata.get("model_id")
        raw_version_id = metadata.get("version_id")
        task = asyncio.create_task(
            _track_download_install(
                request.app,
                job["id"],
                int(raw_model_id) if raw_model_id else None,
                int(raw_version_id) if raw_version_id else None,
                metadata.get("trigger_words"),
                metadata.get("civitai_url"),
            )
        )
        _background_install_tasks.add(task)
        task.add_done_callback(_background_install_tasks.discard)
    return templates.TemplateResponse(
        request,
        "_install_status.html",
        {"job": job, "terminal": job.get("status") in TERMINAL_STATUSES},
    )


@app.get("/installed", response_class=HTMLResponse)
async def installed(request: Request):
    try:
        models = await request.app.state.invokeai.list_models()
    except httpx.HTTPError:
        return templates.TemplateResponse(
            request,
            "installed.html",
            {"models": [], "error": "InvokeAI is not reachable right now.", "active_nav": "installed"},
        )
    for m in models:
        path = m.get("path")
        m["metadata"] = metadata_store.read_sidecar(path) if path else None
        m["path_hash"] = metadata_store.path_hash(path) if path else None
        m["background_error"] = metadata_store.read_background_error(path) if path else None
    return templates.TemplateResponse(
        request,
        "installed.html",
        {"models": models, "error": None, "active_nav": "installed"},
    )


@app.get("/installed/{path_hash}", response_class=HTMLResponse)
async def installed_detail(request: Request, path_hash: str, return_to: str = ""):
    try:
        models = await request.app.state.invokeai.list_models()
    except httpx.HTTPError as exc:
        return render_error(request, summarize_upstream_error(exc, "InvokeAI"), status_code=502)
    model = next(
        (m for m in models if m.get("path") and metadata_store.path_hash(m["path"]) == path_hash),
        None,
    )
    if model is None:
        return render_error(request, "That installed model could not be found.", status_code=404)
    metadata = metadata_store.read_sidecar(model["path"])
    context = {
        "request": request,
        "model": model,
        "metadata": metadata,
        "active_nav": "installed",
        "path_hash": path_hash,
        "background_error": metadata_store.read_background_error(model["path"]),
        "back_url": f"/installed?{unquote(return_to)}" if return_to else "/installed",
        "civitai_url": metadata.get("civitai_url") if metadata else None,
        "commercial_use_display": (
            format_commercial_use(metadata.get("allowCommercialUse")) if metadata else None
        ),
    }
    return templates.TemplateResponse(request, "installed_detail.html", context)


@app.post("/installed/{path_hash}/background-error/dismiss", response_class=HTMLResponse)
async def dismiss_background_error(request: Request, path_hash: str):
    error_path = Path(config.CIVITAI_METADATA_DIR) / f"{path_hash}.error.json"
    try:
        error_path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Failed to clear background error %s", error_path, exc_info=True)
        return render_error(request, "Could not dismiss the sync issue right now.", status_code=500)
    toast_module = templates.env.get_template("_toast.html").module
    return HTMLResponse(str(toast_module.toast("ok", "Dismissed.")))


@app.get("/health")
async def health():
    return {"status": "ok"}
