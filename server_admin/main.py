import asyncio
import html
import json
import os
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import config, env_vars
from .formatting import format_bytes, format_rate, format_uptime, sparkline_points
from .logs import log_file_path, search_log, tail_log
from .severity import compute_health
from .supervisor import SERVICES, LoginNotConfigured, monitor_loop, service_manager
from .telemetry import broadcast, gpu as gpu_telemetry, health as health_telemetry, history
from .telemetry.gpu import get_gpu_telemetry
from .telemetry.network import get_network_telemetry
from .telemetry.system import get_system_telemetry
from .web_security import (
    LoginThrottle,
    RequireLogin,
    SameOriginOnly,
    cookies_need_https,
    safe_next,
    wait_message,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    gpu_telemetry.init_nvml()
    producer_task = asyncio.create_task(broadcast.producer_loop())
    health_task = asyncio.create_task(health_telemetry.health_loop())
    crash_task = asyncio.create_task(monitor_loop())
    try:
        yield
    finally:
        for task in (producer_task, health_task, crash_task):
            task.cancel()
        for task in (producer_task, health_task, crash_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        gpu_telemetry.shutdown_nvml()


login_throttle = LoginThrottle()

app = FastAPI(lifespan=lifespan)
# The last one added runs first, so RequireLogin can read request.session.
app.add_middleware(RequireLogin, config=config, variables=("SERVER_ADMIN_USERNAME", "SERVER_ADMIN_PASSWORD"))
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    session_cookie="server_admin_session",
    https_only=cookies_need_https(os.environ),
    # Not "strict", which would show the login page after every click on a link
    # in RunPod's console. SameOriginOnly is what stops other sites' requests.
    same_site="lax",
)
app.add_middleware(SameOriginOnly)

BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.filters["format_bytes"] = format_bytes
templates.env.filters["format_rate"] = format_rate
templates.env.filters["format_uptime"] = format_uptime
templates.env.filters["sparkline_points"] = sparkline_points


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def render_error(request: Request, message: str, status_code: int = 200) -> HTMLResponse:
    template = "_error.html" if is_htmx(request) else "error.html"
    return templates.TemplateResponse(request, template, {"message": message}, status_code=status_code)


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/dashboard"):
    return templates.TemplateResponse(request, "login.html", {"next": next, "error": None})


@app.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/dashboard")
):
    next = safe_next(next, "/dashboard")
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
        return RedirectResponse(url=next, status_code=303)
    login_throttle.failed()
    print(f"[server-admin] Login failed for user {username[:64]!r}", file=sys.stderr)
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "error": "Invalid username or password."}, status_code=401
    )


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def index():
    return RedirectResponse(url="/dashboard")


@app.get("/status-strip", response_class=HTMLResponse)
async def status_strip(request: Request):
    system = await run_in_threadpool(get_system_telemetry)
    gpu = get_gpu_telemetry()
    health = compute_health(system, gpu)
    return templates.TemplateResponse(request, "_status_strip.html", {"health": health})


def _to_gb(size: int | None) -> float | None:
    return None if size is None else size / 1024**3


def _compute_kpis(system, gpu, network, statuses):
    """Compute KPI data for dashboard."""
    # Services status
    running_count = sum(1 for s in statuses.values() if s.running)
    crashed_count = sum(1 for s in statuses.values() if s.crashed)
    total_services = len(statuses)

    # GPU stats
    gpu_available = gpu.get("available", False)
    gpu_util = 0
    gpu_vram_used = 0
    gpu_vram_total = 0
    gpu_temp = None

    if gpu_available and gpu.get("gpus"):
        gpus = gpu["gpus"]
        if gpus:
            gpu_util = gpus[0].get("utilization_gpu", 0)
            gpu_vram_used = sum(g.get("memory_used_mb", 0) for g in gpus) / 1024
            gpu_vram_total = sum(g.get("memory_total_mb", 0) for g in gpus) / 1024
            gpu_temp = gpus[0].get("temperature_c")

    # Capacity headroom (estimate time to 90% GPU usage)
    gpu_history = history.get_gpu_history(0, tier="raw")
    gpu_trend = 0
    if len(gpu_history) >= 2:
        recent_utils = [u for t, u in gpu_history[-10:]]
        if recent_utils:
            gpu_trend = (recent_utils[-1] - recent_utils[0]) / max(len(recent_utils), 1)

    # None when the driver doesn't report utilization (MIG slices).
    capacity_headroom_pct = None if gpu_util is None else max(0, 90 - gpu_util)
    time_to_limit_hours = None
    if gpu_trend > 0.1 and capacity_headroom_pct is not None:
        time_to_limit_hours = capacity_headroom_pct / (gpu_trend * 60)

    # System status classification
    status = compute_health(system, gpu)

    # Uptime
    if statuses:
        oldest_uptime = max((s.uptime_s for s in statuses.values() if s.uptime_s), default=0)
    else:
        oldest_uptime = 0

    return {
        "services": {
            "running": running_count,
            "total": total_services,
            "crashed": crashed_count,
        },
        "gpu": {
            "utilization": gpu_util,
            "vram_used_gb": gpu_vram_used,
            "vram_total_gb": gpu_vram_total,
            "temperature_c": gpu_temp,
            "available": gpu_available,
        },
        "capacity": {
            "headroom_pct": capacity_headroom_pct,
            "time_to_limit_hours": time_to_limit_hours,
        },
        "system": {
            "cpu_percent": system.get("cpu_percent", 0),
            "mem_percent": system.get("mem_percent", 0),
            "disk_percent": system.get("disk_percent", 0),
            "mem_used_mb": system.get("mem_used", 0) / (1024 * 1024),
            "mem_total_mb": system.get("mem_total", 0) / (1024 * 1024),
            "disk_used_gb": _to_gb(system.get("disk_used", 0)),
            "disk_total_gb": _to_gb(system.get("disk_total", 0)),
        },
        "network": {
            "download_mbps": network.get("recv_rate_bps", 0) / (1024 * 1024),
            "upload_mbps": network.get("send_rate_bps", 0) / (1024 * 1024),
        },
        "status": status,
        "uptime_seconds": oldest_uptime,
    }


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    system = await run_in_threadpool(get_system_telemetry)
    gpu = get_gpu_telemetry()
    network = await run_in_threadpool(get_network_telemetry)
    statuses = await run_in_threadpool(service_manager.all_statuses)
    kpis = _compute_kpis(system, gpu, network, statuses)
    return templates.TemplateResponse(
        request, "dashboard.html",
        {"active_nav": "dashboard", "kpis": kpis, "statuses": statuses}
    )


def _sse_event(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/dashboard/stream")
async def dashboard_stream(request: Request):
    async def event_gen():
        q = broadcast.subscribe()
        try:
            yield _sse_event("snapshot", history.get_full_snapshot())
            while True:
                if await request.is_disconnected():
                    break
                payload = await q.get()
                yield _sse_event(payload["type"], payload["data"])
        finally:
            broadcast.unsubscribe(q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # RunPod's reverse proxy buffers responses by default — without
            # this header the stream appears dead until the buffer flushes.
            # This is the most likely "works locally, silently broken on the
            # pod" failure mode for this feature.
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/dashboard/gpu", response_class=HTMLResponse)
async def dashboard_gpu(request: Request):
    statuses = await run_in_threadpool(service_manager.all_statuses)
    pid_to_service = {status.pid: key for key, status in statuses.items() if status.pid is not None}
    gpu = get_gpu_telemetry(pid_to_service)
    gpu_history = {g["index"]: history.get_gpu_history(g["index"]) for g in gpu["gpus"]}
    return templates.TemplateResponse(
        request, "_dashboard_gpu.html", {"gpu": gpu, "gpu_history": gpu_history, "services": SERVICES}
    )


def _service_rows() -> list[dict]:
    rows = []
    for key, status in service_manager.all_statuses().items():
        spec = SERVICES[key]
        usage = service_manager.get(key).resource_usage(status.pid) if status.running and status.pid else None
        rows.append(
            {
                "key": key,
                "display_name": spec.display_name,
                "running": status.running,
                "pid": status.pid,
                "uptime_s": status.uptime_s,
                "crashed": status.crashed,
                "auto_restart": key in config.AUTO_RESTART_SERVICES,
                "cpu_percent": usage["cpu_percent"] if usage else None,
                "rss_mb": usage["rss_mb"] if usage else None,
            }
        )
    return rows


def _environment_row_context(spec: env_vars.EnvVarSpec, *, revealed: bool = False, editing: bool = False) -> dict:
    value = env_vars.current_value(spec.key)
    display_value = value if (not spec.sensitive or revealed) else env_vars.mask(value)
    return {
        "spec": spec,
        "value": value,
        "display_value": display_value,
        "revealed": revealed,
        "editing": editing,
        "has_override": env_vars.has_override(spec.key),
    }


@app.get("/services", response_class=HTMLResponse)
async def services(request: Request):
    return templates.TemplateResponse(request, "services.html", {"active_nav": "services"})


@app.get("/services/list", response_class=HTMLResponse)
async def services_list(request: Request):
    return templates.TemplateResponse(request, "_services_list.html", {"services": _service_rows()})


@app.post("/services/{key}/{action}", response_class=HTMLResponse)
async def services_control(request: Request, key: str, action: str):
    if action not in {"start", "stop", "restart"}:
        return render_error(request, f"Unknown action: {action}", status_code=400)
    try:
        svc = service_manager.get(key)
    except KeyError:
        return render_error(request, f"Unknown service: {key}", status_code=404)

    try:
        await run_in_threadpool(getattr(svc, action))
    except LoginNotConfigured as exc:
        return render_error(request, f"{exc}. Set it on the Environment page, or restart the pod.")
    return templates.TemplateResponse(request, "_services_list.html", {"services": _service_rows()})


@app.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request, service: str = "invokeai", lines: int = config.LOG_TAIL_LINES):
    lines = min(lines, config.MAX_LOG_TAIL_LINES)
    try:
        log_lines = await run_in_threadpool(tail_log, service, lines)
    except KeyError:
        return render_error(request, f"Unknown service: {service}", status_code=404)
    return templates.TemplateResponse(
        request,
        "logs.html",
        {"active_nav": "logs", "services": SERVICES, "selected": service, "lines": log_lines, "tail_lines": lines},
    )


@app.get("/logs/tail", response_class=HTMLResponse)
async def logs_tail(request: Request, service: str = "invokeai", lines: int = config.LOG_TAIL_LINES):
    lines = min(lines, config.MAX_LOG_TAIL_LINES)
    try:
        log_lines = await run_in_threadpool(tail_log, service, lines)
    except KeyError:
        return render_error(request, f"Unknown service: {service}", status_code=404)
    return templates.TemplateResponse(
        request, "_log_tail.html", {"lines": log_lines, "selected": service, "services": SERVICES}
    )


@app.get("/logs/search", response_class=HTMLResponse)
async def logs_search(
    request: Request,
    service: str = "invokeai",
    q: str = "",
    regex: bool = False,
    case_sensitive: bool = False,
    context: int = 0,
):
    if not q:
        return templates.TemplateResponse(request, "_log_search_results.html", {"result": None, "query": q})
    try:
        result = await run_in_threadpool(
            search_log, service, q, regex=regex, case_sensitive=case_sensitive, context=max(0, min(context, 10))
        )
    except KeyError:
        return render_error(request, f"Unknown service: {service}", status_code=404)
    except ValueError as exc:
        return render_error(request, str(exc), status_code=400)
    return templates.TemplateResponse(request, "_log_search_results.html", {"result": result, "query": q})


@app.get("/logs/download/{service_key}")
async def logs_download(request: Request, service_key: str):
    try:
        path = log_file_path(service_key)
    except KeyError:
        return render_error(request, f"Unknown service: {service_key}", status_code=404)
    if not path.exists():
        return render_error(request, f"No log file yet for service: {service_key}", status_code=404)
    return FileResponse(path, filename=f"{service_key}.log", media_type="text/plain")


@app.get("/environment", response_class=HTMLResponse)
async def environment_page(request: Request):
    return templates.TemplateResponse(request, "environment.html", {"active_nav": "environment"})


@app.get("/environment/list", response_class=HTMLResponse)
async def environment_list(request: Request):
    groups = [
        (category, [_environment_row_context(spec) for spec in specs]) for category, specs in env_vars.categories()
    ]
    return templates.TemplateResponse(request, "_environment_list.html", {"groups": groups})


@app.get("/environment/{key}/view", response_class=HTMLResponse)
async def environment_view(request: Request, key: str):
    try:
        spec = env_vars.get_spec(key)
    except KeyError:
        return render_error(request, f"Unknown environment variable: {key}", status_code=404)
    return templates.TemplateResponse(request, "_environment_row.html", {"row": _environment_row_context(spec)})


@app.get("/environment/{key}/reveal", response_class=HTMLResponse)
async def environment_reveal(request: Request, key: str):
    try:
        spec = env_vars.get_spec(key)
    except KeyError:
        return render_error(request, f"Unknown environment variable: {key}", status_code=404)
    return templates.TemplateResponse(
        request, "_environment_row.html", {"row": _environment_row_context(spec, revealed=True)}
    )


@app.get("/environment/{key}/edit", response_class=HTMLResponse)
async def environment_edit(request: Request, key: str):
    try:
        spec = env_vars.get_spec(key)
    except KeyError:
        return render_error(request, f"Unknown environment variable: {key}", status_code=404)
    return templates.TemplateResponse(
        request, "_environment_row.html", {"row": _environment_row_context(spec, editing=True)}
    )


@app.post("/environment/{key}", response_class=HTMLResponse)
async def environment_save(request: Request, key: str, value: str = Form("")):
    try:
        spec = env_vars.get_spec(key)
    except KeyError:
        return render_error(request, f"Unknown environment variable: {key}", status_code=404)
    # A blank secret would switch a protection off; "Clear override" removes one.
    if not (spec.sensitive and not value.strip()):
        try:
            await run_in_threadpool(env_vars.set_value, key, value)
        except ValueError as exc:
            message = f"{key} was not saved: {exc}"
            if is_htmx(request):
                return HTMLResponse(f'<tr><td colspan="5"><p class="error-banner">{html.escape(message)}</p></td></tr>')
            return render_error(request, message, status_code=400)
        except OSError as exc:
            message = f"Applied in memory, but failed to save to disk: {exc}"
            if is_htmx(request):
                return HTMLResponse(
                    f'<tr><td colspan="5"><p class="error-banner">{html.escape(message)}</p></td></tr>',
                    status_code=500,
                )
            return render_error(request, message, status_code=500)
    return templates.TemplateResponse(request, "_environment_row.html", {"row": _environment_row_context(spec)})


@app.post("/environment/{key}/clear", response_class=HTMLResponse)
async def environment_clear(request: Request, key: str):
    try:
        spec = env_vars.get_spec(key)
    except KeyError:
        return render_error(request, f"Unknown environment variable: {key}", status_code=404)
    try:
        await run_in_threadpool(env_vars.clear_value, key)
    except OSError as exc:
        message = f"Applied in memory, but failed to save to disk: {exc}"
        if is_htmx(request):
            return HTMLResponse(
                f'<tr><td colspan="5"><p class="error-banner">{html.escape(message)}</p></td></tr>',
                status_code=500,
            )
        return render_error(request, message, status_code=500)
    return templates.TemplateResponse(request, "_environment_row.html", {"row": _environment_row_context(spec)})
