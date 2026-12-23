"""OfferBomber v1.0 command line interface (strictly 7 command groups)."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import inspect, select

from .app import AppContext
from .applications.email_presets import PRESETS, preset_for_address
from .applications.email_service import EmailService
from .applications.pipeline import ApplicationPipeline
from .config import load_settings, write_default_config
from .core.jobs_service import JobsService
from .profile.service import ProfileService
from .storage.base import run_migrations
from .storage.models import Application, AppSetting

app = typer.Typer(
    name="offerbomber",
    help="OfferBomber v1.0 — local-first domestic job screening, batch application & status management",
    no_args_is_help=True,
    add_completion=False,
)

resume_app = typer.Typer(help="Manage 1-N PDF resumes and profile card", no_args_is_help=True)
jobs_app = typer.Typer(help="Import, filter, score, and track job stages", no_args_is_help=True)
apply_app = typer.Typer(help="Create drafts, send approved emails, and mark portal applications", no_args_is_help=True)
email_app = typer.Typer(help="Configure mailbox presets, run diagnostics, and sync replies", no_args_is_help=True)
mcp_app = typer.Typer(help="Run the 14-tool stdio MCP server for AI hosts", no_args_is_help=True)

app.add_typer(resume_app, name="resume")
app.add_typer(jobs_app, name="jobs")
app.add_typer(apply_app, name="apply")
app.add_typer(email_app, name="email")
app.add_typer(mcp_app, name="mcp")

ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", help="Path to config.yaml (default: ./config.yaml)"),
]
JsonOption = Annotated[
    bool,
    typer.Option("--json", help="Output valid UTF-8 JSON"),
]


def _default_config_path() -> Path:
    return Path.cwd() / "config.yaml"


def _echo_json(payload: Any) -> None:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure) and (getattr(sys.stdout, "encoding", "") or "").lower() not in {"utf-8", "utf8"}:
        with contextlib.suppress(OSError, ValueError):
            reconfigure(encoding="utf-8")
    typer.echo(json.dumps(payload, ensure_ascii=False))


def _emit_error(
    code: str,
    message: str,
    *,
    as_json: bool,
    exit_code: int = 1,
    **extra: Any,
) -> None:
    if as_json:
        _echo_json({"ok": False, "error": code, "message": message, **extra})
    else:
        typer.echo(f"error [{code}]: {message}", err=True)
    raise typer.Exit(code=exit_code)


def _require_config(path: Path | None, *, as_json: bool = False) -> AppContext:
    config_path = path or _default_config_path()
    if not config_path.is_file():
        _emit_error(
            "config_not_found",
            f"config not found at {config_path}. Run 'offerbomber init' first.",
            as_json=as_json,
            exit_code=1,
        )
    return AppContext.from_config(config_path)


def _split_csv(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


# ------------------------------------------------------------------ 1. init


@app.command()
def init(
    config: ConfigOption = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing config file")] = False,
    as_json: JsonOption = False,
) -> None:
    """Initialize config.yaml, resumes directory, SQLite schema, and default settings."""
    target = config or _default_config_path()
    if target.exists() and not force:
        _emit_error(
            "config_exists",
            f"config already exists: {target} (use --force to overwrite)",
            as_json=as_json,
            config_path=str(target),
        )
    if target.exists() and force:
        target.unlink()

    write_default_config(target)
    resolved_target = target.resolve()
    settings = load_settings(resolved_target)
    base_dir = resolved_target.parent

    raw_db = str(settings.storage.db_path)
    if raw_db != ":memory:" and not raw_db.startswith("sqlite://"):
        db_p = Path(raw_db)
        if not db_p.is_absolute():
            settings.storage.db_path = str((base_dir / db_p).resolve())

    resumes_dir = Path(settings.storage.resumes_dir)
    if not resumes_dir.is_absolute():
        resumes_dir = (base_dir / resumes_dir).resolve()
        settings.storage.resumes_dir = str(resumes_dir)
    resumes_dir.mkdir(parents=True, exist_ok=True)

    run_migrations(settings.storage.db_path)

    ctx = AppContext(settings, config_path=resolved_target)
    try:
        with ctx.session() as session:
            defaults = {
                "daily_send_limit": str(settings.applications.daily_send_limit),
                "send_interval_seconds": str(settings.applications.send_interval_seconds),
            }
            for key, val in defaults.items():
                if session.get(AppSetting, key) is None:
                    session.add(AppSetting(key=key, value=val))
            session.commit()

        ProfileService(ctx.sessions, resumes_dir=resumes_dir).get_profile()
        tables = sorted(inspect(ctx.engine).get_table_names())
        resolved_db = str(ctx.db_path) if ctx.db_path is not None else str(settings.storage.db_path)
    finally:
        ctx.close()

    payload = {
        "ok": True,
        "config_path": str(resolved_target),
        "db_path": resolved_db,
        "resumes_dir": str(resumes_dir),
        "tables": tables,
    }
    if as_json:
        _echo_json(payload)
    else:
        typer.echo(f"Initialized config: {payload['config_path']}")
        typer.echo(f"Database ready ({len(tables)} tables): {payload['db_path']}")
        typer.echo(f"Resumes directory: {payload['resumes_dir']}")


# ------------------------------------------------------------------ 2. ui


def _pick_available_port(host: str, preferred_port: int) -> int:
    """Return preferred_port if bindable on host, otherwise fall back to an ephemeral port."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, preferred_port))
            return preferred_port
        except OSError:
            pass
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _ui_state_path(ctx: AppContext) -> Path:
    return Path(ctx.settings.storage.db_path).parent / "ui_server.json"


def _ui_log_path(ctx: AppContext) -> Path:
    return Path(ctx.settings.storage.db_path).parent / "ui_server.log"


def _probe_ui_health(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/health", timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return bool(isinstance(data, dict) and data.get("ok") is True)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_info = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_info, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate_pid(pid: int) -> bool:
    if not _pid_alive(pid):
        return False
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(int(pid), signal.SIGTERM)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    if os.name != "nt" and _pid_alive(pid):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(int(pid), signal.SIGKILL)
        deadline_kill = time.monotonic() + 1.0
        while time.monotonic() < deadline_kill and _pid_alive(pid):
            time.sleep(0.05)
    return not _pid_alive(pid)


def _read_ui_state(state_path: Path) -> dict[str, Any] | None:
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_ui_state(state_path: Path, data: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@app.command()
def ui(
    config: ConfigOption = None,
    host: Annotated[str | None, typer.Option("--host", help="Bind host (default from config: 127.0.0.1)")] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535, help="Bind port (default from config: 8765)")] = None,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="Do not open browser automatically")] = False,
    background: Annotated[
        bool,
        typer.Option(
            "--background",
            "--daemon",
            help="Start Web UI detached in the background and return once healthy",
        ),
    ] = False,
    stop: Annotated[
        bool,
        typer.Option("--stop", help="Stop the background Web UI server for this workspace"),
    ] = False,
    status: Annotated[
        bool,
        typer.Option("--status", help="Check whether the background Web UI server is running"),
    ] = False,
    as_json: JsonOption = False,
) -> None:
    """Launch the local OfferBomber Web dashboard (default http://127.0.0.1:8765)."""
    if sum([background, stop, status]) > 1:
        _emit_error("invalid_input", "use only one of --background, --stop, or --status", as_json=as_json)

    cfg_path = (config if config is not None else _default_config_path()).resolve()
    ctx = _require_config(config, as_json=as_json)
    try:
        state_path = _ui_state_path(ctx)
        log_path = _ui_log_path(ctx)

        if status:
            state = _read_ui_state(state_path)
            pid = int(state.get("pid", 0)) if state else 0
            url = str(state.get("url", "")) if state else ""
            if state and pid > 0 and url and _pid_alive(pid) and _probe_ui_health(url):
                payload = {
                    "ok": True,
                    "running": True,
                    "url": url,
                    "pid": pid,
                    "log_path": str(state.get("log_path", log_path)),
                }
                if as_json:
                    _echo_json(payload)
                else:
                    typer.echo(f"OfferBomber Web UI is running at {url} (PID {pid})")
                return
            if state_path.exists():
                state_path.unlink(missing_ok=True)
            payload = {"ok": True, "running": False, "url": ""}
            if as_json:
                _echo_json(payload)
            else:
                typer.echo("OfferBomber Web UI is not running.")
            return

        if stop:
            state = _read_ui_state(state_path)
            pid = int(state.get("pid", 0)) if state else 0
            if state and pid > 0 and _pid_alive(pid):
                _terminate_pid(pid)
                state_path.unlink(missing_ok=True)
                payload = {"ok": True, "stopped": True, "pid": pid}
                if as_json:
                    _echo_json(payload)
                else:
                    typer.echo(f"Stopped OfferBomber Web UI (PID {pid}).")
                return
            if state_path.exists():
                state_path.unlink(missing_ok=True)
            payload = {
                "ok": True,
                "stopped": False,
                "message": "OfferBomber Web UI is not running",
            }
            if as_json:
                _echo_json(payload)
            else:
                typer.echo("OfferBomber Web UI is not running.")
            return

        if background:
            existing = _read_ui_state(state_path)
            ex_pid = int(existing.get("pid", 0)) if existing else 0
            ex_url = str(existing.get("url", "")) if existing else ""
            if existing and ex_pid > 0 and ex_url and _pid_alive(ex_pid) and _probe_ui_health(ex_url):
                if not no_browser:
                    webbrowser.open(ex_url)
                payload = {
                    "ok": True,
                    "running": True,
                    "already_running": True,
                    "url": ex_url,
                    "pid": ex_pid,
                    "log_path": str(existing.get("log_path", log_path)),
                }
                if as_json:
                    _echo_json(payload)
                else:
                    typer.echo(f"OfferBomber Web UI is already running at {ex_url} (PID {ex_pid})")
                return

            resolved_host = host if host is not None else ctx.settings.app.ui_host
            resolved_port = (
                port
                if port is not None
                else _pick_available_port(resolved_host, ctx.settings.app.ui_port)
            )
            browse_host = "127.0.0.1" if resolved_host in {"0.0.0.0", "::"} else resolved_host
            url = f"http://{browse_host}:{resolved_port}"
            log_path.parent.mkdir(parents=True, exist_ok=True)

            cmd = [
                sys.executable,
                "-m",
                "offerbomber",
                "ui",
                "--config",
                str(cfg_path),
                "--host",
                resolved_host,
                "--port",
                str(resolved_port),
                "--no-browser",
            ]
            popen_kwargs: dict[str, Any] = {
                "cwd": str(cfg_path.parent),
                "stdin": subprocess.DEVNULL,
                "close_fds": True,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True

            with log_path.open("w", encoding="utf-8") as log_file:
                proc = subprocess.Popen(cmd, stdout=log_file, stderr=log_file, **popen_kwargs)

            deadline = time.monotonic() + 15.0
            healthy = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                if _probe_ui_health(url, timeout=0.6):
                    healthy = True
                    break
                time.sleep(0.2)

            if not healthy:
                if _pid_alive(proc.pid):
                    _terminate_pid(proc.pid)
                tail = ""
                with contextlib.suppress(OSError):
                    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    tail = "\n".join(lines[-15:])
                _emit_error(
                    "ui_start_failed",
                    f"Web UI failed to start at {url}" + (f": {tail}" if tail else ""),
                    as_json=as_json,
                )

            _write_ui_state(
                state_path,
                {
                    "pid": proc.pid,
                    "host": resolved_host,
                    "port": resolved_port,
                    "url": url,
                    "config_path": str(cfg_path),
                    "log_path": str(log_path),
                },
            )
            if not no_browser:
                webbrowser.open(url)
            payload = {
                "ok": True,
                "running": True,
                "already_running": False,
                "url": url,
                "pid": proc.pid,
                "log_path": str(log_path),
            }
            if as_json:
                _echo_json(payload)
            else:
                typer.echo(f"OfferBomber Web UI started in background at {url} (PID {proc.pid})")
            return

        import uvicorn

        from offerbomber.web.server import create_web_app

        resolved_host = host if host is not None else ctx.settings.app.ui_host
        resolved_port = (
            port
            if port is not None
            else _pick_available_port(resolved_host, ctx.settings.app.ui_port)
        )

        web_app = create_web_app(ctx)
        if not no_browser:
            browse_host = "127.0.0.1" if resolved_host in {"0.0.0.0", "::"} else resolved_host
            url = f"http://{browse_host}:{resolved_port}"
            timer = threading.Timer(0.6, webbrowser.open, args=[url])
            timer.daemon = True
            timer.start()
        typer.echo(f"OfferBomber Web UI running at http://{resolved_host}:{resolved_port}")
        uvicorn.run(web_app, host=resolved_host, port=resolved_port)
    finally:
        ctx.close()


# ------------------------------------------------------------------ 3. resume


@resume_app.command("add")
def resume_add(
    file: Annotated[Path, typer.Argument(help="Path to PDF resume file")],
    label: Annotated[str, typer.Option("--label", help="Display label for this resume")] = "",
    tags: Annotated[str, typer.Option("--tags", help="Comma-separated tags")] = "",
    is_default: Annotated[bool, typer.Option("--default", help="Set as default resume")] = False,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Add a PDF resume to the local library and extract text via PyMuPDF."""
    ctx = _require_config(config, as_json=as_json)
    try:
        if not file.is_file():
            _emit_error("file_not_found", f"PDF not found: {file}", as_json=as_json)
        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        try:
            result = svc.add_resume(
                file,
                file_name=file.name,
                label=label,
                tags=_split_csv(tags),
                is_default=is_default,
            )
        except (ValueError, FileNotFoundError) as exc:
            _emit_error("invalid_resume", str(exc), as_json=as_json)
        payload = {"ok": True, **result}
        if as_json:
            _echo_json(payload)
        else:
            r = result["resume"]
            flag = " [duplicate]" if result["duplicate"] else ""
            warn = " (warning: scanned/low-text PDF)" if not result["extractable"] else ""
            typer.echo(
                f"Resume #{r['id']} '{r['label']}' ({r['file_name']}) "
                f"default={r['is_default']}{flag}{warn}"
            )
    finally:
        ctx.close()


@resume_app.command("list")
def resume_list(
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """List all stored resumes."""
    ctx = _require_config(config, as_json=as_json)
    try:
        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        resumes = svc.list_resumes()
        if as_json:
            _echo_json({"ok": True, "count": len(resumes), "resumes": resumes})
        else:
            if not resumes:
                typer.echo("No resumes stored.")
            for item in resumes:
                mark = "*" if item["is_default"] else " "
                tags_str = ",".join(item["tags"]) or "-"
                typer.echo(
                    f"[{item['id']}]{mark} {item['label']} | {item['file_name']} | tags={tags_str}"
                )
    finally:
        ctx.close()


@resume_app.command("show")
def resume_show(
    resume_id: Annotated[int, typer.Argument(help="Resume ID")],
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Show metadata and extracted text for a resume."""
    ctx = _require_config(config, as_json=as_json)
    try:
        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        item = svc.get_resume(resume_id)
        if item is None:
            _emit_error("not_found", f"resume {resume_id} not found", as_json=as_json)
        if as_json:
            _echo_json({"ok": True, "resume": item})
        else:
            typer.echo(f"[{item['id']}] {item['label']} ({item['file_name']})")
            typer.echo(f"  default: {item['is_default']}  extractable: {item['extractable']}")
            typer.echo(f"  path: {item['file_path']}")
            typer.echo(f"  tags: {', '.join(item['tags']) or '-'}")
            typer.echo("--- extracted_text ---")
            typer.echo(item["extracted_text"] or "(empty)")
    finally:
        ctx.close()


@resume_app.command("delete")
def resume_delete(
    resume_id: Annotated[int, typer.Argument(help="Resume ID")],
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Delete a resume from the library."""
    ctx = _require_config(config, as_json=as_json)
    try:
        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        deleted = svc.delete_resume(resume_id)
        if not deleted:
            _emit_error("not_found", f"resume {resume_id} not found", as_json=as_json)
        if as_json:
            _echo_json({"ok": True, "deleted": True, "resume_id": resume_id})
        else:
            typer.echo(f"Deleted resume {resume_id}")
    finally:
        ctx.close()


@resume_app.command("set-default")
def resume_set_default(
    resume_id: Annotated[int, typer.Argument(help="Resume ID")],
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Set the default resume for applications."""
    ctx = _require_config(config, as_json=as_json)
    try:
        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        try:
            item = svc.set_default_resume(resume_id)
        except LookupError as exc:
            _emit_error("not_found", str(exc), as_json=as_json)
        if as_json:
            _echo_json({"ok": True, "resume": item})
        else:
            typer.echo(f"Default resume set to [{item['id']}] {item['label']}")
    finally:
        ctx.close()


@resume_app.command("profile")
def resume_profile(
    file: Annotated[Path | None, typer.Option("--file", help="JSON file with profile fields")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Full name")] = None,
    phone: Annotated[str | None, typer.Option("--phone", help="Phone number")] = None,
    email: Annotated[str | None, typer.Option("--email", help="Contact email")] = None,
    school: Annotated[str | None, typer.Option("--school", help="School / university")] = None,
    major: Annotated[str | None, typer.Option("--major", help="Major / field of study")] = None,
    degree: Annotated[str | None, typer.Option("--degree", help="Degree (e.g. 本科/硕士)")] = None,
    graduation_year: Annotated[str | None, typer.Option("--graduation-year", help="Graduation year")] = None,
    roles: Annotated[str | None, typer.Option("--roles", help="Comma-separated target roles")] = None,
    cities: Annotated[str | None, typer.Option("--cities", help="Comma-separated target cities")] = None,
    self_intro: Annotated[str | None, typer.Option("--self-intro", help="Short self-introduction")] = None,
    links: Annotated[str | None, typer.Option("--links", help="JSON object of links, e.g. '{\"github\": \"...\"}'")] = None,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """View or update the personal job-preference and portal quick-copy profile card."""
    ctx = _require_config(config, as_json=as_json)
    try:
        updates: dict[str, Any] = {}
        if file is not None:
            if not file.is_file():
                _emit_error("file_not_found", f"profile JSON not found: {file}", as_json=as_json)
            try:
                loaded = json.loads(file.read_text(encoding="utf-8"))
            except ValueError as exc:
                _emit_error("invalid_input", f"invalid JSON in {file}: {exc}", as_json=as_json)
            if not isinstance(loaded, dict):
                _emit_error("invalid_input", "profile JSON file must contain an object", as_json=as_json)
            updates.update(loaded)

        flag_fields: dict[str, Any] = {
            "name": name,
            "phone": phone,
            "email": email,
            "school": school,
            "major": major,
            "degree": degree,
            "graduation_year": graduation_year,
            "self_intro": self_intro,
        }
        for key, value in flag_fields.items():
            if value is not None:
                updates[key] = value
        if roles is not None:
            updates["target_roles"] = _split_csv(roles)
        if cities is not None:
            updates["target_cities"] = _split_csv(cities)
        if links is not None:
            updates["links"] = links

        svc = ProfileService(ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir)
        try:
            profile = svc.update_profile(updates) if updates else svc.get_profile()
        except ValueError as exc:
            _emit_error("invalid_input", str(exc), as_json=as_json)

        if as_json:
            _echo_json({"ok": True, "profile": profile})
        else:
            typer.echo(
                f"{profile['name'] or '(未填写姓名)'} | {profile['school']} {profile['major']} "
                f"{profile['degree']} {profile['graduation_year']}".strip()
            )
            typer.echo(
                f"  roles={', '.join(profile['target_roles']) or '-'}  "
                f"cities={', '.join(profile['target_cities']) or '-'}"
            )
    finally:
        ctx.close()


# ------------------------------------------------------------------ 4. jobs


@jobs_app.command("import")
def jobs_import(
    source: Annotated[str, typer.Argument(help="File path (JSON/CSV/TXT), raw text/JSON, or '-' for stdin")],
    fmt: Annotated[str, typer.Option("--format", help="auto | json | csv | text")] = "auto",
    source_type: Annotated[str, typer.Option("--source-type", help="Source label (e.g. manual, host_search, csv)")] = "manual",
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Import jobs from JSON, CSV, or raw JD text with Chinese-safe deduplication."""
    ctx = _require_config(config, as_json=as_json)
    try:
        raw_input: str | Path = sys.stdin.read() if source == "-" else source
        res = JobsService(ctx.sessions).import_jobs(
            raw_input, fmt=fmt, source_type=source_type
        )
        if as_json:
            _echo_json(res)
        else:
            typer.echo(
                f"Imported total={res['total']} created={res['created']} "
                f"merged={res['merged']} skipped={res['skipped']}"
            )
            for err in res["errors"]:
                typer.echo(f"  warning: {err}", err=True)
        if not res["ok"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@jobs_app.command("list")
def jobs_list(
    stage: Annotated[str | None, typer.Option("--stage", help="Filter by stage")] = None,
    channel: Annotated[str | None, typer.Option("--channel", help="Filter by channel: email | portal | both")] = None,
    location: Annotated[str | None, typer.Option("--location", help="Filter by city/location")] = None,
    min_score: Annotated[float | None, typer.Option("--min-score", help="Minimum match_score")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Keyword search across title/company/JD")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 50,
    offset: Annotated[int, typer.Option("--offset", min=0)] = 0,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """List jobs with optional filters."""
    ctx = _require_config(config, as_json=as_json)
    try:
        res = JobsService(ctx.sessions).list_jobs(
            stage=stage,
            channel=channel,
            location=location,
            min_score=min_score,
            query=q,
            limit=limit,
            offset=offset,
        )
        if as_json:
            _echo_json(res)
        else:
            for item in res["jobs"]:
                score = f"{item['match_score']:.1f}" if item["match_score"] is not None else "-"
                typer.echo(
                    f"[{item['id']}] {item['company']} | {item['title']} | "
                    f"{item['location'] or '-'} | {item['channel']} | {item['stage']} | score={score}"
                )
            typer.echo(f"showing {res['count']} of {res['total']}")
    finally:
        ctx.close()


@jobs_app.command("show")
def jobs_show(
    job_id: Annotated[int, typer.Argument(help="Job ID")],
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Show full job details and stage transition timeline."""
    ctx = _require_config(config, as_json=as_json)
    try:
        svc = JobsService(ctx.sessions)
        job = svc.get_job(job_id)
        if job is None:
            _emit_error("not_found", f"job {job_id} not found", as_json=as_json)
        events = svc.get_job_events(job_id)
        if as_json:
            _echo_json({"ok": True, "job": job, "events": events})
        else:
            typer.echo(f"[{job['id']}] {job['company']} - {job['title']} ({job['stage']})")
            typer.echo(f"  channel={job['channel']} location={job['location'] or '-'}")
            if job["apply_email"]:
                typer.echo(f"  apply_email={job['apply_email']}")
            if job["apply_url"]:
                typer.echo(f"  apply_url={job['apply_url']}")
            if job["match_score"] is not None:
                typer.echo(f"  match_score={job['match_score']} reason={job['match_reason']}")
            typer.echo("--- description ---")
            typer.echo(job["description"] or "(empty)")
    finally:
        ctx.close()


@jobs_app.command("score")
def jobs_score(
    file: Annotated[Path | None, typer.Option("--file", help="JSON file with match updates")] = None,
    job_id: Annotated[int | None, typer.Option("--job-id", help="Single job ID to score")] = None,
    score: Annotated[float | None, typer.Option("--score", help="Match score (0-100)")] = None,
    reason: Annotated[str, typer.Option("--reason", help="Match rationale")] = "",
    resume_id: Annotated[int | None, typer.Option("--resume-id", help="Recommended resume ID")] = None,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Write match scores/reasons/recommended resume from a JSON file or flags."""
    ctx = _require_config(config, as_json=as_json)
    try:
        updates: list[dict[str, Any]]
        if file is not None:
            if not file.is_file():
                _emit_error("file_not_found", f"score file not found: {file}", as_json=as_json)
            try:
                parsed = json.loads(file.read_text(encoding="utf-8-sig"))
            except ValueError as exc:
                _emit_error("invalid_json", f"invalid JSON in {file}: {exc}", as_json=as_json)
            if isinstance(parsed, dict) and isinstance(parsed.get("matches"), list):
                updates = parsed["matches"]
            elif isinstance(parsed, list):
                updates = parsed
            elif isinstance(parsed, dict):
                updates = [parsed]
            else:
                _emit_error("invalid_json", "score file must contain a JSON list or object", as_json=as_json)
        elif job_id is not None and score is not None:
            item: dict[str, Any] = {
                "job_id": job_id,
                "match_score": score,
                "match_reason": reason,
            }
            if resume_id is not None:
                item["recommended_resume_id"] = resume_id
            updates = [item]
        else:
            _emit_error(
                "missing_arguments",
                "provide --file PATH or both --job-id ID and --score F",
                as_json=as_json,
            )

        res = JobsService(ctx.sessions).update_job_matches(updates)
        if as_json:
            _echo_json(res)
        else:
            typer.echo(f"Updated {res['updated']} job(s); errors={len(res['errors'])}")
            for err in res["errors"]:
                typer.echo(f"  error: {err}", err=True)
        if res["errors"] and res["updated"] == 0:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@jobs_app.command("stage")
def jobs_stage(
    job_ids: Annotated[list[int], typer.Argument(help="One or more job IDs")],
    to: Annotated[str, typer.Option("--to", help="Target stage (NEW/SHORTLISTED/APPLIED/ASSESSMENT/INTERVIEW/OFFER/REJECTED/ARCHIVED)")],
    note: Annotated[str, typer.Option("--note", help="Transition note")] = "",
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Transition one or more jobs to a new stage and log status_events."""
    ctx = _require_config(config, as_json=as_json)
    try:
        res = JobsService(ctx.sessions).update_job_stage(
            job_ids, to, trigger="user", note=note
        )
        if as_json:
            _echo_json(res)
        else:
            if res["ok"]:
                typer.echo(f"Updated {res['updated']} job(s) to stage {res['stage']}")
            else:
                typer.echo(f"Failed: {res.get('message', res.get('error'))}", err=True)
        if not res["ok"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


# ------------------------------------------------------------------ 5. apply


@apply_app.command("draft")
def apply_draft(
    file: Annotated[Path | None, typer.Option("--file", help="JSON file of draft objects")] = None,
    job_id: Annotated[int | None, typer.Option("--job-id", help="Job ID")] = None,
    to: Annotated[str, typer.Option("--to", help="Recipient email address")] = "",
    evidence: Annotated[str, typer.Option("--evidence", help="Source evidence for recipient_email")] = "",
    subject: Annotated[str, typer.Option("--subject", help="Email subject")] = "",
    body: Annotated[str, typer.Option("--body", help="Email body")] = "",
    resume_id: Annotated[int | None, typer.Option("--resume-id", help="Resume ID to attach")] = None,
    account_id: Annotated[int | None, typer.Option("--account-id", help="Sender EmailAccount ID")] = None,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Create or update email application drafts (never sends email)."""
    ctx = _require_config(config, as_json=as_json)
    try:
        drafts: list[dict[str, Any]]
        if file is not None:
            if not file.is_file():
                _emit_error("file_not_found", f"draft file not found: {file}", as_json=as_json)
            try:
                parsed = json.loads(file.read_text(encoding="utf-8-sig"))
            except ValueError as exc:
                _emit_error("invalid_json", f"invalid JSON in {file}: {exc}", as_json=as_json)
            if isinstance(parsed, dict) and isinstance(parsed.get("drafts"), list):
                drafts = parsed["drafts"]
            elif isinstance(parsed, list):
                drafts = parsed
            elif isinstance(parsed, dict):
                drafts = [parsed]
            else:
                _emit_error("invalid_json", "draft file must contain a JSON list or object", as_json=as_json)
        elif job_id is not None:
            item: dict[str, Any] = {
                "job_id": job_id,
                "recipient_email": to,
                "recipient_evidence": evidence,
                "subject": subject,
                "body": body,
            }
            if resume_id is not None:
                item["resume_id"] = resume_id
            if account_id is not None:
                item["email_account_id"] = account_id
            drafts = [item]
        else:
            _emit_error(
                "missing_arguments",
                "provide --file PATH or --job-id ID --to EMAIL --evidence TEXT --subject TEXT --body TEXT",
                as_json=as_json,
            )

        pipeline = ApplicationPipeline(ctx.sessions, ctx.settings)
        res = pipeline.create_drafts(drafts)
        if as_json:
            _echo_json(res)
        else:
            typer.echo(
                f"Drafts created_or_updated={res['created_or_updated']} "
                f"blocked_duplicates={res['blocked_duplicates']}"
            )
            for err in res["errors"]:
                typer.echo(f"  error: {err}", err=True)
        if res["created_or_updated"] == 0 and res["errors"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@apply_app.command("list")
def apply_list(
    status: Annotated[str, typer.Option("--status", help="Filter by status (DRAFT/APPROVED/SENT/FAILED/UNKNOWN_DELIVERY/APPLIED_MANUAL)")] = "",
    channel: Annotated[str, typer.Option("--channel", help="Filter by channel (email/portal)")] = "",
    job_id: Annotated[int | None, typer.Option("--job-id", help="Filter by job_id")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 50,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """List application drafts, sent records, and manual portal logs."""
    ctx = _require_config(config, as_json=as_json)
    try:
        pipeline = ApplicationPipeline(ctx.sessions, ctx.settings)
        apps = pipeline.list_applications(
            status=status, channel=channel, job_id=job_id, limit=limit
        )
        if as_json:
            _echo_json({"ok": True, "count": len(apps), "applications": apps})
        else:
            for item in apps:
                typer.echo(
                    f"[{item['id']}] job={item['job_id']} ({item['job_company']} - {item['job_title']}) "
                    f"| {item['channel']} | {item['status']} | {item['recipient_email'] or '-'}"
                )
            typer.echo(f"total shown: {len(apps)}")
    finally:
        ctx.close()


@apply_app.command("send")
def apply_send(
    ids: Annotated[str, typer.Option("--ids", help="Comma-separated application IDs to send")] = "",
    approve: Annotated[bool, typer.Option("--approve", help="Also approve DRAFT/FAILED items in --ids before sending")] = False,
    all_drafts: Annotated[bool, typer.Option("--all-drafts", help="Approve all DRAFT email applications and send them")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Confirm batch email sending without interactive prompt")] = False,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Send approved email applications with rate-limiting and explicit confirmation."""
    ctx = _require_config(config, as_json=as_json)
    try:
        if ids and all_drafts:
            _emit_error(
                "ambiguous_options",
                "cannot combine --ids and --all-drafts",
                as_json=as_json,
            )

        target_ids: list[int] | None = None
        if ids:
            try:
                target_ids = [int(part) for part in _split_csv(ids)]
            except ValueError:
                _emit_error(
                    "invalid_ids",
                    f"--ids must be comma-separated integers, got: {ids}",
                    as_json=as_json,
                )
            if not target_ids:
                _emit_error("invalid_ids", "--ids cannot be empty", as_json=as_json)

        # Enforce explicit confirmation BEFORE mutating any DRAFT -> APPROVED state.
        if not yes:
            if as_json:
                _emit_error(
                    "confirmation_required",
                    "Batch email sending requires --yes in non-interactive/--json mode.",
                    as_json=True,
                )
            try:
                confirmed = typer.confirm(
                    "Confirm sending selected email applications?", default=False
                )
            except (typer.Abort, EOFError):
                confirmed = False
            if not confirmed:
                _emit_error(
                    "confirmation_required",
                    "Sending cancelled or non-interactive without --yes.",
                    as_json=False,
                )

        pipeline = ApplicationPipeline(ctx.sessions, ctx.settings)
        approval_blocked: list[dict[str, Any]] = []

        if all_drafts:
            with ctx.session() as session:
                draft_ids = list(
                    session.execute(
                        select(Application.id)
                        .where(
                            Application.channel == "email",
                            Application.status == "DRAFT",
                        )
                        .order_by(Application.id.asc())
                    )
                    .scalars()
                    .all()
                )
            if not draft_ids:
                res: dict[str, Any] = {
                    "ok": True,
                    "sent": 0,
                    "failed": 0,
                    "uncertain": 0,
                    "blocked_duplicate": 0,
                    "skipped_daily_limit": 0,
                    "results": [],
                }
                if as_json:
                    _echo_json(res)
                else:
                    typer.echo("No DRAFT email applications to send.")
                return
            approval = pipeline.approve_applications(draft_ids)
            approval_blocked = approval["blocked"]
            send_ids: list[int] | None = approval["approved_ids"]
        elif target_ids is not None:
            with ctx.session() as session:
                rows = {
                    row.id: row
                    for row in session.execute(
                        select(Application).where(Application.id.in_(target_ids))
                    )
                    .scalars()
                    .all()
                }
            missing = [aid for aid in target_ids if aid not in rows]
            if missing:
                _emit_error(
                    "not_found",
                    f"application(s) not found: {missing}",
                    as_json=as_json,
                )
            non_email = [aid for aid in target_ids if rows[aid].channel != "email"]
            if non_email:
                _emit_error(
                    "not_email_channel",
                    f"application(s) are not email channel: {non_email}",
                    as_json=as_json,
                )
            unapproved = [
                aid for aid in target_ids if rows[aid].status in {"DRAFT", "FAILED"}
            ]
            if unapproved and not approve:
                _emit_error(
                    "unapproved_applications",
                    f"application(s) {unapproved} are not APPROVED (pass --approve to approve and send)",
                    as_json=as_json,
                    unapproved_ids=unapproved,
                )
            if approve:
                approval = pipeline.approve_applications(target_ids)
                approval_blocked = approval["blocked"]
                send_ids = approval["approved_ids"]
            else:
                send_ids = target_ids
        else:
            send_ids = None

        res = pipeline.send_approved(send_ids)
        if approval_blocked:
            res["approval_blocked"] = approval_blocked

        if as_json:
            _echo_json(res)
        else:
            typer.echo(
                f"Batch send complete: sent={res['sent']} failed={res['failed']} "
                f"uncertain={res['uncertain']} blocked_duplicate={res['blocked_duplicate']} "
                f"skipped_daily_limit={res['skipped_daily_limit']}"
            )
    finally:
        ctx.close()


@apply_app.command("mark-portal")
def apply_mark_portal(
    job_id: Annotated[int, typer.Argument(help="Job ID")],
    resume_id: Annotated[int | None, typer.Option("--resume-id", help="Resume ID used on portal")] = None,
    note: Annotated[str, typer.Option("--note", help="Note for status_events")] = "",
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Mark a portal job as manually applied (APPLIED_MANUAL) and transition stage to APPLIED."""
    ctx = _require_config(config, as_json=as_json)
    try:
        pipeline = ApplicationPipeline(ctx.sessions, ctx.settings)
        res = pipeline.mark_portal_applied(job_id, resume_id=resume_id, note=note)
        if as_json:
            _echo_json(res)
        else:
            if res["ok"]:
                typer.echo(f"Marked job {job_id} portal applied (stage={res['job_stage']})")
            else:
                typer.echo(f"Failed: {res.get('message', res.get('error'))}", err=True)
        if not res["ok"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


# ------------------------------------------------------------------ 6. email


@email_app.command("setup")
def email_setup(
    address: Annotated[str, typer.Option("--address", help="Email address")] = "",
    preset: Annotated[str, typer.Option("--preset", help="Preset key: qq|163|126|139|189|outlook|custom")] = "",
    auth_code: Annotated[str, typer.Option("--auth-code", help="SMTP/IMAP authorization code or app password (stored in Keyring or 0600 file, never DB/config)")] = "",
    backend: Annotated[str, typer.Option("--backend", help="Credential backend: auto | keyring | file")] = "auto",
    imap_host: Annotated[str, typer.Option("--imap-host", help="Override IMAP host")] = "",
    imap_port: Annotated[int | None, typer.Option("--imap-port", help="Override IMAP port")] = None,
    imap_security: Annotated[str, typer.Option("--imap-security", help="Override IMAP security (ssl|starttls|none)")] = "",
    smtp_host: Annotated[str, typer.Option("--smtp-host", help="Override SMTP host")] = "",
    smtp_port: Annotated[int | None, typer.Option("--smtp-port", help="Override SMTP port")] = None,
    smtp_security: Annotated[str, typer.Option("--smtp-security", help="Override SMTP security (ssl|starttls|none)")] = "",
    non_interactive: Annotated[bool, typer.Option("--non-interactive", help="Fail instead of prompting for missing inputs")] = False,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Configure mailbox settings and securely store authorization code."""
    ctx = _require_config(config, as_json=as_json)
    try:
        resolved_addr = address.strip()
        if not resolved_addr:
            if non_interactive or as_json:
                _emit_error(
                    "missing_address",
                    "--address is required in non-interactive/--json mode",
                    as_json=as_json,
                )
            resolved_addr = typer.prompt("Email address").strip()

        resolved_preset = preset.strip().lower()
        detected = PRESETS.get(resolved_preset) if resolved_preset else preset_for_address(resolved_addr)
        if not as_json and detected is not None:
            typer.echo(f"Detected preset '{detected.key}' ({detected.label}): {detected.setup_note}")

        resolved_secret = auth_code
        if not resolved_secret:
            if non_interactive or as_json:
                _emit_error(
                    "missing_auth_code",
                    "--auth-code is required in non-interactive/--json mode",
                    as_json=as_json,
                )
            resolved_secret = typer.prompt("Authorization code / app password", hide_input=True)

        incoming: dict[str, Any] = {}
        if imap_host:
            incoming["host"] = imap_host
        if imap_port is not None:
            incoming["port"] = imap_port
        if imap_security:
            incoming["security"] = imap_security

        outgoing: dict[str, Any] = {}
        if smtp_host:
            outgoing["host"] = smtp_host
        if smtp_port is not None:
            outgoing["port"] = smtp_port
        if smtp_security:
            outgoing["security"] = smtp_security

        svc = EmailService(ctx.sessions, ctx.settings)
        res = svc.setup_account(
            resolved_addr,
            preset=resolved_preset,
            incoming=incoming or None,
            outgoing=outgoing or None,
            secret=resolved_secret,
            backend=backend,
        )
        if as_json:
            _echo_json(res)
        else:
            if res["ok"]:
                typer.echo(
                    f"Configured email account [{res['id']}] {res['address']} "
                    f"(preset={res['preset'] or 'custom'}, backend={res['credential_backend']})"
                )
            else:
                typer.echo(f"Setup failed: {res.get('message', res.get('error'))}", err=True)
        if not res["ok"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@email_app.command("list")
def email_list(
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """List configured email accounts (metadata only, never secrets)."""
    ctx = _require_config(config, as_json=as_json)
    try:
        accounts = EmailService(ctx.sessions, ctx.settings).list_accounts()
        if as_json:
            _echo_json({"ok": True, "count": len(accounts), "accounts": accounts})
        else:
            if not accounts:
                typer.echo("No email accounts configured.")
            for acct in accounts:
                mark = "*" if acct["is_default"] else " "
                typer.echo(
                    f"[{acct['id']}]{mark} {acct['address']} | preset={acct['preset'] or 'custom'} | "
                    f"imap={acct['imap_host']}:{acct['imap_port']} smtp={acct['smtp_host']}:{acct['smtp_port']}"
                )
    finally:
        ctx.close()


@email_app.command("doctor")
def email_doctor(
    account_id: Annotated[int | None, typer.Option("--account-id", help="Account ID (default: primary account)")] = None,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Verify real IMAP and SMTP connectivity and authentication."""
    ctx = _require_config(config, as_json=as_json)
    try:
        res = EmailService(ctx.sessions, ctx.settings).doctor(account_id=account_id)
        if as_json:
            _echo_json(res)
        else:
            typer.echo(
                f"doctor ok={res['ok']} imap_ok={res['imap_ok']} "
                f"smtp_ok={res['smtp_ok']} detail={res['detail']}"
            )
        if not res["ok"]:
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@email_app.command("sync")
def email_sync(
    account_id: Annotated[int | None, typer.Option("--account-id", help="Account ID (default: primary account)")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 50,
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Incrementally sync inbox replies using IMAP UID/UIDVALIDITY cursors."""
    ctx = _require_config(config, as_json=as_json)
    try:
        res = EmailService(ctx.sessions, ctx.settings).sync_inbox(
            account_id=account_id, limit=limit
        )
        if as_json:
            _echo_json(res)
        else:
            if res.get("ok"):
                typer.echo(
                    f"Sync complete: received={res['received']} new={res['new']} "
                    f"associated={res['associated']} human_queue={res['human_queue_count']}"
                )
            else:
                typer.echo(f"Sync failed: {res.get('message', res.get('error'))}", err=True)
        if not res.get("ok"):
            raise typer.Exit(code=1)
    finally:
        ctx.close()


@email_app.command("disconnect")
def email_disconnect(
    account_id: Annotated[int, typer.Argument(help="Email account ID to disconnect")],
    as_json: JsonOption = False,
    config: ConfigOption = None,
) -> None:
    """Remove an email account and delete its stored credential."""
    ctx = _require_config(config, as_json=as_json)
    try:
        res = EmailService(ctx.sessions, ctx.settings).disconnect(account_id)
        if as_json:
            _echo_json(res)
        else:
            if res.get("ok"):
                typer.echo(f"Disconnected email account {account_id}")
            else:
                typer.echo(f"Disconnect failed: {res.get('error')}", err=True)
        if not res.get("ok"):
            raise typer.Exit(code=1)
    finally:
        ctx.close()


# ------------------------------------------------------------------ 7. mcp


@mcp_app.command("serve")
def mcp_serve(
    config: ConfigOption = None,
) -> None:
    """Start the 10-tool stdio MCP server (logs to stderr, JSON-RPC on stdout)."""
    from offerbomber.integrations.mcp.server import main as mcp_main

    if config is not None:
        os.environ["OFFERBOMBER_MCP_CONFIG"] = str(config.resolve())
    mcp_main(config_path=config)
