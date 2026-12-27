"""
ApexWealth Launcher - start and stop the whole project from one window.

How to use it (Windows)
    Double-click "ApexWealth Launcher.bat" in the project folder, then press
    the big green Start button. The launcher:

      1. checks that MySQL is running (and offers to start the Windows
         service if it isn't),
      2. prepares backend/venv the first time (repairs a venv copied from
         another PC, or creates one and installs requirements.txt),
      3. starts the FastAPI backend and waits until /health answers,
      4. serves the frontend folder and opens it in your browser.

    Press Stop (or close the window) and both servers shut down again.

    While it runs, the "Demo actions" card does what market_shock.bat and
    rebalance_all.bat do (POST /admin/market-shock, /admin/rebalance-all),
    using ADMIN_SECRET_KEY from backend/.env - no terminal needed.

No terminal windows are opened. Everything the servers print goes to the
"Show details" panel and to launcher/launcher.log.

Runs on the Python standard library only (tkinter included), Python 3.7+.
It also works on macOS/Linux:  python3 launcher/apexwealth_launcher.pyw
"""
from __future__ import annotations

import atexit
import collections
import http.server
import json
import os
import queue
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

IS_WINDOWS = os.name == "nt"

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
ENV_FILE = BACKEND_DIR / ".env"
ENV_EXAMPLE = BACKEND_DIR / ".env.example"
REQUIREMENTS = BACKEND_DIR / "requirements.txt"
SETUP_DB_SCRIPT = HERE / "setup_database.py"
LOG_FILE = HERE / "launcher.log"

FRONTEND_PORTS = range(5500, 5510)   # 5500 first; VS Code Live Server often holds it, so fall back
INSTANCE_PORT = 47613                # loopback-only "is a launcher already open?" guard
BACKEND_START_TIMEOUT = 60           # seconds to wait for GET /health
REQUIRED_IMPORTS = "import fastapi, uvicorn, pymysql, jwt, bcrypt, dotenv, cryptography, pydantic"
PLACEHOLDER_PASSWORD = "your-mysql-root-password"   # from .env.example
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "")
SCHEMA_FILE = ROOT / "database" / "apexwealth_schema.sql"
DEMO_SECTORS = ("Tech", "Banking", "Energy")         # fallback if the schema file can't be read
DEFAULT_ADMIN_KEY = "dev-only-admin-key-change-me"    # backend's fallback (app/config.py)

def schema_sectors() -> tuple[str, ...]:
    """Sector names seeded by the schema file, so the Market shock list follows its edits."""
    try:
        sql = SCHEMA_FILE.read_text(encoding="utf-8")
    except OSError:
        return DEMO_SECTORS
    m = re.search(r"INSERT\s+INTO\s+Sectors\s*\(\s*sector_name\s*\)\s*VALUES\s*(.*?);", sql, re.I | re.S)
    names = tuple(re.findall(r"'((?:[^']|'')*)'", m.group(1))) if m else ()
    return tuple(n.replace("''", "'") for n in names) or DEMO_SECTORS


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows: never flash a console window

# Direct connections only: a campus/office proxy must not intercept localhost checks.
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------
# Small helpers (no UI, no state)
# --------------------------------------------------------------------------

def rel(path: Path) -> str:
    """Path relative to the project folder, with this OS's separators."""
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def read_env(path: Path) -> dict:
    """Minimal .env reader with the same rules as python-dotenv for simple files."""
    values = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key.strip()] = value
    return values


def backend_port() -> int:
    """frontend/config.js decides where the browser looks for the API, so the
    backend has to listen exactly there (8000 unless someone edited it)."""
    try:
        text = (FRONTEND_DIR / "config.js").read_text(encoding="utf-8")
        m = re.search(r"API_BASE\s*=\s*[\"']https?://(?:localhost|127\.0\.0\.1):(\d+)", text)
        if m:
            return int(m.group(1))
    except (OSError, ValueError):
        pass
    return 8000


def child_env() -> dict:
    env = dict(os.environ)
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
               PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1")
    # Don't leak this interpreter's settings into the backend's venv.
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"):
        env.pop(key, None)
    return env


def run_quiet(cmd, timeout=30.0, cwd=None):
    """Run a short helper command without a console window.
    Returns (returncode, output); returncode is None if it couldn't run or timed out."""
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=child_env(),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout:.0f}s"
    except OSError as e:
        return None, str(e)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def tcp_open(host: str, port: int, timeout=0.6) -> bool:
    try:
        with socket.create_connection((host or "127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def port_in_use(port: int) -> bool:
    return tcp_open("127.0.0.1", port)


def http_ok(url: str, timeout=2.0) -> bool:
    try:
        with _HTTP.open(url, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def parse_netstat_listeners(text: str, port: int) -> list:
    """PIDs listening on a TCP port, from `netstat -ano` output (any Windows language:
    a listening socket is the one whose foreign address is 0.0.0.0:0 / [::]:0)."""
    pids = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, foreign, state, pid = parts[1], parts[2], parts[3], parts[-1]
        listening = state.upper() == "LISTENING" or foreign in ("0.0.0.0:0", "[::]:0", "*:*")
        if listening and local.rsplit(":", 1)[-1] == str(port) and pid.isdigit():
            if int(pid) not in pids:
                pids.append(int(pid))
    return pids


def find_listener(port: int):
    """(pid, process name) of whatever listens on 127.0.0.1:<port>, or None."""
    if IS_WINDOWS:
        code, out = run_quiet(["netstat", "-ano"], timeout=20)
        pids = parse_netstat_listeners(out, port) if code == 0 else []
        if not pids:
            return None
        pid = pids[0]
        name = "unknown program"
        code, out = run_quiet(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=10)
        m = re.match(r'\s*"([^"]+)","(\d+)"', out or "")
        if code == 0 and m:
            name = m.group(1)
        return pid, name
    if shutil.which("lsof"):
        code, out = run_quiet(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"], timeout=10)
        pid = name = None
        for line in (out or "").splitlines():
            if line.startswith("p") and pid is None:
                pid = int(line[1:])
            elif line.startswith("c") and name is None:
                name = line[1:]
        if pid:
            return pid, name or "unknown program"
    return None


def kill_pid_tree(pid: int) -> None:
    if IS_WINDOWS:
        run_quiet(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=20)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def stop_process(proc: subprocess.Popen) -> None:
    """Stop a child we started, including anything it spawned (on Windows the
    venv's python.exe is a small stub that starts the real interpreter)."""
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        run_quiet(["taskkill", "/PID", str(proc.pid), "/T", "/F"], timeout=20)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
    try:
        proc.wait(timeout=8)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if IS_WINDOWS:
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def pyvenv_version(venv_dir: Path):
    """'3.12' from a venv's pyvenv.cfg, or None."""
    try:
        text = (venv_dir / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"^\s*version(?:_info)?\s*=\s*(\d+)\.(\d+)", text, re.M)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def console_python(exe: str) -> str:
    """On Windows prefer python.exe over pythonw.exe so helper output can be captured."""
    p = Path(exe)
    if IS_WINDOWS and p.name.lower() == "pythonw.exe" and p.with_name("python.exe").exists():
        return str(p.with_name("python.exe"))
    return str(p)


def find_python(version: str):
    """Path of an installed Python X.Y, or None."""
    if "%d.%d" % sys.version_info[:2] == version:
        return console_python(sys.executable)
    if IS_WINDOWS:
        if shutil.which("py"):
            code, out = run_quiet(["py", f"-{version}", "-c", "import sys; print(sys.executable)"], timeout=60)
            lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
            if code == 0 and lines and Path(lines[-1]).exists():
                return console_python(lines[-1])
        return None
    return shutil.which(f"python{version}")


def choose_base_python():
    """Interpreter for building a fresh venv. The pinned requirements have wheels for
    3.10-3.13 (pydantic-core 2.23 has none for 3.14+), and the project was built on 3.12."""
    for version in ("3.12", "3.13", "3.11", "3.10"):
        exe = find_python(version)
        if exe:
            return exe
    if sys.version_info >= (3, 10):
        return console_python(sys.executable)
    return None


def find_mysql_services() -> list:
    """Names of installed Windows services that look like MySQL / MariaDB."""
    code, out = run_quiet(["sc", "query", "type=", "service", "state=", "all"], timeout=20)
    names = re.findall(r"^\s*SERVICE_NAME:\s*(.+?)\s*$", out or "", re.M)
    return [n for n in names if "mysql" in n.lower() or "mariadb" in n.lower()]


def start_windows_service(name: str):
    """Start a service elevated - Windows shows its usual 'allow changes?' prompt."""
    quoted = name.replace("'", "''")
    script = (f"Start-Process -FilePath sc.exe -ArgumentList 'start','{quoted}' "
              f"-Verb RunAs -WindowStyle Hidden -Wait")
    return run_quiet(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=180)


def explain_backend_failure(tail: str, env: dict, port: int):
    """Turn the backend's last output into (kind, plain-English message)."""
    db = env.get("MYSQL_DATABASE") or "apexwealth"
    user = env.get("MYSQL_USER") or "root"
    env_path = rel(ENV_FILE)
    low = tail.lower()
    if "unknown database" in low or "(1049," in tail:
        return "missing_db", f"MySQL is running, but the database '{db}' doesn't exist yet."
    if "access denied for user" in low or "(1045," in tail:
        return "auth", (f"MySQL refused the login for user '{user}'.\n\n"
                        f"Check MYSQL_USER and MYSQL_PASSWORD in {env_path}, save the file, "
                        f"and press Start again.")
    if "can't connect to mysql" in low or "(2003," in tail:
        return "mysql", (f"The backend couldn't reach MySQL. Make sure MySQL is running and that "
                         f"MYSQL_HOST / MYSQL_PORT in {env_path} are right.")
    if ("address already in use" in low or "10048" in tail
            or "only one usage of each socket address" in low):
        return "port", f"Port {port} is already in use by another program."
    m = re.search(r"No module named '([^']+)'", tail)
    if m or "package is required" in low:
        what = m.group(1) if m else "a required package"
        return "module", (f"A Python package is missing ({what}). Delete the folder "
                          f"{rel(BACKEND_DIR / 'venv')} and press Start again to reinstall everything.")
    last = [l for l in tail.splitlines() if l.strip()][-8:]
    return "other", ("The backend stopped during startup. Its last messages were:\n\n"
                     + "\n".join(last) if last else "The backend stopped without printing anything.")


def open_env_file() -> None:
    """Open backend/.env in a text editor (creating it from .env.example if needed)."""
    if not ENV_FILE.exists() and ENV_EXAMPLE.exists():
        shutil.copyfile(ENV_EXAMPLE, ENV_FILE)
    if IS_WINDOWS:
        subprocess.Popen(["notepad.exe", str(ENV_FILE)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-t", str(ENV_FILE)])
    else:
        subprocess.Popen(["xdg-open", str(ENV_FILE)])


class KillOnCloseJob:
    """Windows only. Every child we start goes into a job object that Windows tears
    down when the launcher exits - even if it crashes or is ended from Task Manager -
    so the backend can never be left running in the background by accident."""

    def __init__(self):
        self.handle = None
        if not IS_WINDOWS:
            return
        try:
            import ctypes
            from ctypes import wintypes

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

            class BASIC_LIMITS(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                            ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD),
                            ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t),
                            ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t),
                            ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class EXTENDED_LIMITS(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", BASIC_LIMITS),
                            ("IoInfo", IO_COUNTERS),
                            ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                    ctypes.c_void_p, wintypes.DWORD]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = EXTENDED_LIMITS()
            info.BasicLimitInformation.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return                                       # 9 = JobObjectExtendedLimitInformation
            self._k32, self._wintypes, self.handle = k32, wintypes, job
        except Exception:
            self.handle = None

    def assign(self, proc: subprocess.Popen) -> None:
        if not self.handle:
            return
        try:
            self._k32.AssignProcessToJobObject(self.handle, self._wintypes.HANDLE(int(proc._handle)))
        except Exception:
            pass


class FrontendServer(http.server.ThreadingHTTPServer):
    """Serves the frontend folder - the same thing `python -m http.server 5500` does."""
    daemon_threads = True
    # On Windows SO_REUSEADDR would let two servers share one port silently.
    allow_reuse_address = not IS_WINDOWS

    def __init__(self, address, directory: Path, log):
        self.directory = str(directory)
        self.log = log
        super().__init__(address, FrontendHandler)

    def server_bind(self):
        # Skip HTTPServer.server_bind: its reverse-DNS lookup can stall for seconds on Windows.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        self.log(f"error while serving {client_address[0]}: {sys.exc_info()[1]!r}", "frontend")


class FrontendHandler(http.server.SimpleHTTPRequestHandler):
    # Windows' registry sometimes maps .js to text/plain; pin the types we serve.
    extensions_map = dict(http.server.SimpleHTTPRequestHandler.extensions_map, **{
        ".html": "text/html", ".js": "text/javascript", ".css": "text/css",
        ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
        ".ico": "image/x-icon",
    })

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=args[2].directory, **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")   # always serve the latest files
        super().end_headers()

    def log_message(self, fmt, *args):
        self.server.log(fmt % args, "frontend")


class LaunchError(Exception):
    def __init__(self, title: str, detail: str, offer_settings: bool = False):
        super().__init__(f"{title}: {detail}")
        self.title, self.detail, self.offer_settings = title, detail, offer_settings


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Controller: starts / stops everything on worker threads, reports through post()
# --------------------------------------------------------------------------

class Controller:
    """All the real work. Never touches tkinter: it reports through post(event),
    where event is one of
        ("state", name)                 stopped | starting | running | stopping
        ("row", key, status, text)      key: mysql | backend | frontend
                                        status: off | busy | ok | error
        ("log", source, line)
        ("ask", title, message, holder) UI fills holder["answer"], sets holder["event"]
        ("error", title, message, offer_settings)
        ("call", fn)                    run fn on the UI thread
    """

    def __init__(self, post):
        self._post = post
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._busy = False
        self._running = False
        self._after_stop = None
        self.state = "stopped"
        self.api_port = backend_port()
        self.backend = None                 # uvicorn process
        self._backend_tail = collections.deque(maxlen=150)
        self._backend_pump = None
        self._current = None                # short-lived helper (venv / pip / db setup)
        self.frontend = None                # FrontendServer
        self._frontend_thread = None
        self.frontend_url = None
        self._rows = {"mysql": "off", "backend": "off", "frontend": "off"}
        self._job = KillOnCloseJob()
        self._log_lock = threading.Lock()
        try:
            self._logf = open(LOG_FILE, "w", encoding="utf-8")
        except OSError:
            self._logf = None
        atexit.register(self.shutdown_now)

    # ---- reporting -------------------------------------------------------

    def log(self, text, source="launcher"):
        stamp = time.strftime("%H:%M:%S")
        for line in (str(text).splitlines() or [""]):
            with self._log_lock:
                if self._logf:
                    try:
                        self._logf.write(f"{stamp}  {source:<9}{line}\n")
                        self._logf.flush()
                    except (OSError, ValueError):
                        pass
            self._post(("log", source, f"{stamp}  {line}"))

    def row(self, key, status, text):
        self._rows[key] = status
        self._post(("row", key, status, text))

    def _set_state(self, name):
        self.state = name
        self._post(("state", name))

    def ask(self, title, message) -> bool:
        holder = {"event": threading.Event(), "answer": False}
        self._post(("ask", title, message, holder))
        holder["event"].wait()
        return bool(holder["answer"])

    def _check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    def _wait_for(self, predicate, timeout, interval=0.5) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            self._check_cancel()
            if predicate():
                return True
            if time.monotonic() > deadline:
                return False
            time.sleep(interval)

    # ---- processes -------------------------------------------------------

    def _spawn(self, cmd, cwd=None) -> subprocess.Popen:
        kwargs = dict(cwd=str(cwd) if cwd else None, env=child_env(), stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if IS_WINDOWS:
            kwargs["creationflags"] = NO_WINDOW
        else:
            kwargs["start_new_session"] = True        # own process group, so Stop gets all of it
        proc = subprocess.Popen([str(c) for c in cmd], **kwargs)
        self._job.assign(proc)
        return proc

    def _run_streamed(self, cmd, source, cwd=None) -> int:
        """Run a helper to completion, streaming its output into the log. Cancellable."""
        proc = self._spawn(cmd, cwd)
        self._current = proc
        try:
            for raw in iter(proc.stdout.readline, b""):
                self.log(raw.decode("utf-8", "replace").rstrip("\r\n"), source)
            code = proc.wait()
        finally:
            self._current = None
            proc.stdout.close()
        self._check_cancel()
        return code

    # ---- public API (called from the UI thread) --------------------------

    def start(self, open_browser=True):
        with self._lock:
            if self._busy:
                return
            self._busy = True
        self._cancel.clear()
        self._set_state("starting")
        threading.Thread(target=self._start_worker, args=(open_browser,), daemon=True).start()

    def stop(self, then=None):
        """Stop everything; during startup this cancels it. `then` runs on the UI thread afterwards."""
        if self.state == "starting":
            self._after_stop = then
            self._cancel.set()
            self._set_state("stopping")
            threading.Thread(target=self._kill_helpers, daemon=True).start()
            return
        with self._lock:
            if self._busy:
                return
            self._busy = True
        self._after_stop = then
        self._set_state("stopping")
        threading.Thread(target=self._stop_worker, daemon=True).start()

    def open_app(self):
        if self.frontend_url:
            webbrowser.open(self.frontend_url)

    def open_docs(self):
        webbrowser.open(f"http://localhost:{self.api_port}/docs")

    # ---- demo actions: the same calls market_shock.bat / rebalance_all.bat make ----

    def run_demo(self, action, *args):
        """action: "shock" (sector, percent) or "rebalance". Reports ("demo", ok, text)."""
        threading.Thread(target=self._demo_worker, args=(action, args), daemon=True).start()

    def _demo_worker(self, action, args):
        try:
            text = self._market_shock(*args) if action == "shock" else self._rebalance_all()
            self._post(("demo", True, text))
        except LaunchError as e:
            self.log(f"Problem: {e.title}. {e.detail}")
            self._post(("demo", False, e.detail))
        except Exception as e:
            self.log(traceback.format_exc())
            self._post(("demo", False, f"{type(e).__name__}: {e}"))

    def _admin_post(self, path, body=None):
        key = read_env(ENV_FILE).get("ADMIN_SECRET_KEY") or DEFAULT_ADMIN_KEY
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        req = urllib.request.Request(f"http://127.0.0.1:{self.api_port}{path}", data=data, method="POST",
                                     headers={"X-Admin-Key": key, "Content-Type": "application/json"})
        try:
            with _HTTP.open(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise LaunchError("Admin key rejected",
                                  f"The backend didn't accept ADMIN_SECRET_KEY from {rel(ENV_FILE)}. "
                                  f"If you changed it, press Stop and then Start so the backend reloads it.")
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail")
            except Exception:
                detail = None
            if isinstance(detail, list):                       # FastAPI validation errors
                detail = "; ".join(str(d.get("msg", d)) for d in detail)
            raise LaunchError("Demo action failed", f"The backend answered {e.code}: {detail or e.reason}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise LaunchError("Backend not reachable", f"Couldn't reach the backend ({e}).")

    def _market_shock(self, sector, percent):
        self.log(f"Market shock: {sector} {float(percent):+g}%")
        r = self._admin_post("/admin/market-shock", {"sector_name": sector, "percent": percent})
        stocks = r.get("stocks", [])
        for s in stocks:
            self.log(f"  {s['ticker']}  now ${float(s['current_price']):,.2f}")
        fired = int(r.get("alerts_logged", 0))
        self.log(f"Rebalancing alerts logged: {fired}")
        moves = ", ".join(f"{s['ticker']} ${float(s['current_price']):,.2f}" for s in stocks)
        if fired:
            outcome = (f"{fired} rebalancing alert{'s' if fired != 1 else ''} fired - logged-in "
                       f"users see the pop-up within a few seconds.")
        else:
            outcome = "No portfolio went out of its tolerance this time."
        return f"{sector} {float(percent):+g}%: {moves}. {outcome}"

    def _rebalance_all(self):
        self.log("Rebalancing every portfolio…")
        users = self._admin_post("/admin/rebalance-all")
        if not users:
            self.log("No users with targets to rebalance.")
            return "Nobody has target allocations yet - set some under Target Allocations first."
        orders = [o for u in users for o in u.get("orders", [])]
        executed = sum(1 for o in orders if o.get("status") == "EXECUTED")
        for u in users:
            self.log(u.get("username", "?"))
            if not u.get("orders"):
                self.log("  already balanced - no trades needed")
            for o in u.get("orders", []):
                self.log(f"  {o['order_type']} {o['quantity']} {o.get('ticker') or ''} "
                         f"@ ${float(o['price_at_trade']):,.2f}  {o['status']}")
            parts = ", ".join(f"{s['sector_name']} {float(s['current_percent']):.1f}% "
                              f"(target {float(s['target_percent']):g})" for s in u.get("sectors", []))
            if parts:
                self.log(f"  now: {parts}")
        who = f"{len(users)} user{'s' if len(users) != 1 else ''}"
        if not orders:
            return f"All {who} were already on target - no trades needed."
        rejected = len(orders) - executed
        extra = f", {rejected} rejected" if rejected else ""
        return (f"Rebalanced {who}: {len(orders)} order{'s' if len(orders) != 1 else ''} placed "
                f"({executed} executed{extra}). They show up in each user's order history.")

    def shutdown_now(self):
        """Last-chance cleanup when the launcher process exits."""
        self._running = False
        for proc in (self._current, self.backend):
            if proc is not None and proc.poll() is None:
                stop_process(proc)

    # ---- workers ---------------------------------------------------------

    def _kill_helpers(self):
        for proc in (self._current, self.backend):
            if proc is not None and proc.poll() is None:
                stop_process(proc)

    def _finish(self):
        self._busy = False
        then, self._after_stop = self._after_stop, None
        if then:
            self._post(("call", then))

    def _stopped_rows(self, text="Stopped"):
        for key in ("backend", "frontend"):
            if self._rows[key] != "error":
                self.row(key, "off", text)

    def _start_worker(self, open_browser):
        try:
            self.log(f"Project folder: {ROOT}")
            env = self._check_settings()
            self._check_mysql(env)
            py = self._prepare_python()
            self._free_backend_port()
            self._start_backend(py, env)
            self._start_frontend()
            self._running = True
            self._set_state("running")
            self.log("ApexWealth is running.")
            if self.backend is None or self.backend.poll() is not None:
                self._running = False                  # died right after its health check
                raise LaunchError("The backend stopped", "The backend exited right after starting. "
                                                         "Open \"Show details\" to see why.")
            if open_browser:
                self.open_app()
        except Cancelled:
            self.log("Start cancelled.")
            self._shutdown()
            self._stopped_rows("Not started")
            self._set_state("stopped")
        except LaunchError as e:
            self.log(f"Problem: {e.title}. {e.detail}")
            self._shutdown()
            self._stopped_rows()
            self._set_state("stopped")
            self._post(("error", e.title, e.detail, e.offer_settings))
        except Exception as e:
            self.log(traceback.format_exc())
            self._shutdown()
            self._stopped_rows()
            self._set_state("stopped")
            self._post(("error", "Something went wrong", f"{type(e).__name__}: {e}", False))
        finally:
            if self._cancel.is_set() and self.state == "running":
                # Stop was pressed during the very last step: finish the stop now.
                self.log("Stopping (Stop was pressed while starting).")
                self._shutdown()
                self._stopped_rows()
                self._set_state("stopped")
            self._finish()

    def _stop_worker(self):
        try:
            self._shutdown()
            self._stopped_rows()
            self.log("Everything is stopped.")
        except Exception:
            self.log(traceback.format_exc())
        finally:
            self._set_state("stopped")
            self._finish()

    def _shutdown(self):
        """Frontend first, then backend (the reverse of starting)."""
        self._running = False
        srv, self.frontend = self.frontend, None
        thread, self._frontend_thread = self._frontend_thread, None
        self.frontend_url = None
        if srv is not None:
            self.log("Stopping the frontend…")
            if thread is not None and thread.is_alive():
                srv.shutdown()
                thread.join(5)
            srv.server_close()
        proc, self.backend = self.backend, None
        if proc is not None and proc.poll() is None:
            self.log("Stopping the backend…")
            stop_process(proc)
        helper = self._current
        if helper is not None and helper.poll() is None:
            stop_process(helper)

    # ---- start steps -----------------------------------------------------

    def _check_settings(self) -> dict:
        self.row("mysql", "busy", f"Reading {rel(ENV_FILE)}…")
        if not ENV_FILE.exists():
            if ENV_EXAMPLE.exists():
                shutil.copyfile(ENV_EXAMPLE, ENV_FILE)
                self.log(f"Created {rel(ENV_FILE)} from {ENV_EXAMPLE.name}.")
            self.row("mysql", "error", "Settings need your MySQL password")
            raise LaunchError("Settings needed",
                              f"{rel(ENV_FILE)} was missing, so it was created from the example. "
                              f"Put your MySQL password after MYSQL_PASSWORD=, save the file, "
                              f"and press Start again.", offer_settings=True)
        env = read_env(ENV_FILE)
        if env.get("MYSQL_PASSWORD") == PLACEHOLDER_PASSWORD:
            self.row("mysql", "error", "Settings need your MySQL password")
            raise LaunchError("Settings needed",
                              f"MYSQL_PASSWORD in {rel(ENV_FILE)} is still the example value. "
                              f"Put your MySQL password there, save the file, and press Start again.",
                              offer_settings=True)
        return env

    def _check_mysql(self, env):
        host = env.get("MYSQL_HOST") or "localhost"
        try:
            port = int(env.get("MYSQL_PORT") or 3306)
        except ValueError:
            port = 3306
        where = f"{host}:{port}"
        self.row("mysql", "busy", f"Checking {where}…")
        if tcp_open(host, port, timeout=3):
            self.row("mysql", "ok", f"Running at {where}")
            return
        self.log(f"MySQL is not answering at {where}.")
        if IS_WINDOWS and host.lower() in LOCAL_HOSTS:
            services = find_mysql_services()
            if services:
                name = services[0]
                if self.ask("Start MySQL?",
                            f"MySQL isn't running.\n\nStart the Windows service \"{name}\" now?\n"
                            f"Windows will ask for permission - click Yes."):
                    self.row("mysql", "busy", f"Starting the {name} service…")
                    code, out = start_windows_service(name)
                    if out.strip():
                        self.log(out.strip(), "mysql")
                    if code != 0:
                        self.log(f"Couldn't start the {name} service (permission declined?).")
                    elif self._wait_for(lambda: tcp_open(host, port, 1), 45, 1):
                        self.row("mysql", "ok", f"Running at {where}")
                        self.log(f"Started the {name} service.")
                        return
        self.row("mysql", "error", f"Not running at {where}")
        if IS_WINDOWS:
            how = ("Start MySQL first: press Win+R, type services.msc, find the MySQL service "
                   "(for example \"MySQL80\") and click Start. If you use XAMPP, press Start next "
                   "to MySQL in the XAMPP Control Panel.")
        else:
            how = "Start the MySQL server first."
        raise LaunchError("MySQL isn't running",
                          f"Nothing is answering at {where}.\n\n{how}\n\nThen press Start again.")

    def _python_version(self, py: Path):
        """(major, minor) if this interpreter runs, else None."""
        code, out = run_quiet([py, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], timeout=90)
        self._check_cancel()
        if code is None and "timed out" in out:
            raise LaunchError("Python is not responding",
                              f"{rel(py)} didn't answer within 90 seconds. Antivirus scanning can do "
                              f"this the first time - press Start again.")
        m = re.search(r"(\d+)\.(\d+)\s*$", out or "")
        if code == 0 and m:
            return int(m.group(1)), int(m.group(2))
        if out.strip():
            self.log(f"{rel(py)}: {out.strip()[:300]}")
        return None

    def _has_packages(self, py) -> bool:
        code, out = run_quiet([py, "-c", REQUIRED_IMPORTS], timeout=180, cwd=BACKEND_DIR)
        self._check_cancel()
        return code == 0

    def _prepare_python(self) -> str:
        self.row("backend", "busy", "Checking the Python environment…")
        py = None
        for name in ("venv", ".venv"):
            candidate = venv_python(BACKEND_DIR / name)
            if candidate.exists():
                version = self._python_version(candidate)
                if version and version >= (3, 10):
                    py = candidate
                    break
                self.log(f"{rel(BACKEND_DIR / name)} can't run on this computer "
                         f"(it was probably made on another PC).")
        if py is None:
            py = self._repair_or_create_venv(BACKEND_DIR / "venv")
        self.log(f"Using {rel(py)}")

        if not self._has_packages(py):
            self.row("backend", "busy", "Installing packages (first run - needs internet)…")
            self.log("Installing backend packages from requirements.txt. This needs internet and "
                     "takes a minute or two, only the first time.")
            if run_quiet([py, "-m", "pip", "--version"], timeout=120)[0] != 0:
                self.log("pip is missing from the environment - adding it first.")
                self._run_streamed([py, "-m", "ensurepip", "--upgrade", "--default-pip"], "venv")
            code = self._run_streamed([py, "-m", "pip", "install", "-r", REQUIREMENTS], "pip", BACKEND_DIR)
            if code != 0 or not self._has_packages(py):
                version = self._python_version(py) or (0, 0)
                hint = ("Check your internet connection and press Start again.")
                if version >= (3, 14):
                    hint = (f"This environment uses Python {version[0]}.{version[1]}, which is newer "
                            f"than the pinned packages support. Install Python 3.12 from python.org, "
                            f"delete the {rel(BACKEND_DIR / 'venv')} folder, and press Start again.")
                self.row("backend", "error", "Package install failed")
                raise LaunchError("Couldn't install the backend packages", hint)
        return str(py)

    def _repair_or_create_venv(self, venv_dir: Path) -> Path:
        py = venv_python(venv_dir)
        version = pyvenv_version(venv_dir)
        if version:
            # A venv copied from another PC still has all its packages - it only points
            # at a Python that doesn't exist here. Re-link it instead of re-downloading.
            base = find_python(version)
            if base:
                self.row("backend", "busy", f"Repairing {rel(venv_dir)} for this PC…")
                self.log(f"Re-linking {rel(venv_dir)} to Python {version} on this computer ({base}).")
                code = self._run_streamed([base, "-m", "venv", "--upgrade", "--without-pip", venv_dir], "venv")
                if code == 0 and py.exists() and self._python_version(py):
                    return py
                self.log("Repair didn't work - building a fresh environment instead.")
            else:
                self.log(f"Python {version} (which {rel(venv_dir)} was made with) isn't installed here.")

        base = choose_base_python()
        if not base:
            self.row("backend", "error", "Python 3.10+ not found")
            raise LaunchError("Python 3.10 or newer is needed",
                              "Install Python 3.12 from python.org, then press Start again.")
        self.row("backend", "busy", "Creating the Python environment (first run)…")
        self.log(f"Creating a fresh {rel(venv_dir)} with {base}")
        code = self._run_streamed([base, "-m", "venv", "--clear", venv_dir], "venv")
        if code != 0 or not py.exists():
            self.row("backend", "error", "Couldn't create the Python environment")
            raise LaunchError("Couldn't create the Python environment",
                              f"\"{base} -m venv\" failed. Open \"Show details\" for the error.")
        return py

    def _free_backend_port(self):
        port = self.api_port
        if not port_in_use(port):
            return
        owner = find_listener(port)
        desc = f"{owner[1]} (process {owner[0]})" if owner else "another program"
        self.log(f"Port {port} is already in use by {desc}.")
        if owner and owner[0] not in (0, 4, os.getpid()):
            if self.ask("Port already in use",
                        f"Port {port} is already being used by {desc}.\n\n"
                        f"That's usually the ApexWealth backend left running from an earlier "
                        f"session. Stop it and continue?"):
                kill_pid_tree(owner[0])
                if self._wait_for(lambda: not port_in_use(port), 10):
                    self.log(f"Stopped {desc}; port {port} is free.")
                    return
        self.row("backend", "error", f"Port {port} is busy")
        raise LaunchError(f"Port {port} is busy",
                          f"{desc} is using port {port}, and the frontend expects the backend there "
                          f"(see frontend/config.js). Close that program and press Start again.")

    def _start_backend(self, py, env, allow_db_setup=True):
        port = self.api_port
        self.row("backend", "busy", f"Starting on port {port}…")
        cmd = [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)]
        self.log("Starting the backend: uvicorn app.main:app --port %d" % port)
        self._backend_tail.clear()
        proc = self._spawn(cmd, BACKEND_DIR)
        self.backend = proc
        self._backend_pump = threading.Thread(target=self._pump_backend, args=(proc,), daemon=True)
        self._backend_pump.start()

        health = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + BACKEND_START_TIMEOUT
        while True:
            self._check_cancel()
            if proc.poll() is not None:
                self._backend_pump.join(3)
                self.backend = None
                kind, message = explain_backend_failure("\n".join(self._backend_tail), env, port)
                if kind == "missing_db" and allow_db_setup and self._offer_db_setup(py, env):
                    return self._start_backend(py, env, allow_db_setup=False)
                if kind == "mysql":
                    self.row("mysql", "error", "Backend couldn't connect")
                if kind == "auth":
                    self.row("mysql", "error", "Login refused - check settings")
                self.row("backend", "error", "Didn't start")
                raise LaunchError("The backend didn't start", message, offer_settings=(kind == "auth"))
            if http_ok(health):
                break
            if time.monotonic() > deadline:
                self.row("backend", "error", "Not responding")
                raise LaunchError("The backend is taking too long",
                                  f"It didn't answer {health} within {BACKEND_START_TIMEOUT} seconds. "
                                  f"Open \"Show details\" to see what it printed.")
            time.sleep(0.4)
        self.row("backend", "ok", f"Running · localhost:{port}")
        self.log(f"Backend is up - API docs at http://localhost:{port}/docs")

    def _offer_db_setup(self, py, env) -> bool:
        db = env.get("MYSQL_DATABASE") or "apexwealth"
        if not self.ask("Create the database?",
                        f"MySQL is running, but the '{db}' database doesn't exist yet.\n\n"
                        f"Create it now and load the demo data (sectors and stocks) from "
                        f"database/apexwealth_schema.sql?"):
            return False
        self.row("mysql", "busy", f"Creating the '{db}' database…")
        code = self._run_streamed([py, SETUP_DB_SCRIPT], "database", ROOT)
        if code != 0:
            self.row("mysql", "error", "Database setup failed")
            raise LaunchError("Couldn't create the database",
                              "MySQL reported an error. Open \"Show details\" to see it.")
        self.row("mysql", "ok", f"Running · database '{db}' created")
        return True

    def _pump_backend(self, proc):
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            self._backend_tail.append(line)
            self.log(line, "backend")
        proc.wait()
        if self._running and self.backend is proc:
            self._on_backend_died(proc)

    def _on_backend_died(self, proc):
        with self._lock:
            if self._busy:
                return            # a stop is already in progress
            self._busy = True
        try:
            self._running = False
            self.backend = None
            self.log(f"The backend stopped unexpectedly (exit code {proc.returncode}).")
            _, message = explain_backend_failure("\n".join(self._backend_tail), {}, self.api_port)
            self._shutdown()
            self.row("backend", "error", "Stopped unexpectedly")
            self._stopped_rows()
            self._set_state("stopped")
            self._post(("error", "The backend stopped", message, False))
        finally:
            self._finish()

    def _start_frontend(self):
        self.row("frontend", "busy", "Starting…")
        srv = None
        for port in FRONTEND_PORTS:
            if port_in_use(port):
                self.log(f"Port {port} is taken by another program - trying the next one.")
                continue
            try:
                srv = FrontendServer(("127.0.0.1", port), FRONTEND_DIR, self.log)
                break
            except OSError as e:
                self.log(f"Port {port}: {e}")
        if srv is None:
            self.row("frontend", "error", "No free port")
            raise LaunchError("Couldn't start the frontend",
                              f"Ports {FRONTEND_PORTS[0]}-{FRONTEND_PORTS[-1]} are all in use.")
        port = srv.server_address[1]
        self.frontend = srv
        self._frontend_thread = threading.Thread(target=srv.serve_forever,
                                                 kwargs={"poll_interval": 0.3}, daemon=True)
        self._frontend_thread.start()
        if not self._wait_for(lambda: http_ok(f"http://127.0.0.1:{port}/index.html"), 10, 0.3):
            self.row("frontend", "error", "Not responding")
            raise LaunchError("Couldn't start the frontend",
                              f"The frontend server on port {port} didn't answer.")
        self.frontend_url = f"http://localhost:{port}/"
        self.row("frontend", "ok", f"Running · localhost:{port}")
        self.log(f"Frontend is up - {self.frontend_url}")


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------

C = {
    "bg": "#f8fafc", "card": "#ffffff", "border": "#e2e8f0", "text": "#0f172a",
    "muted": "#64748b", "blue": "#1d4ed8", "blue_dark": "#1e3a8a", "blue_soft": "#dbeafe",
    "green": "#15803d", "green_hover": "#166534", "red": "#b91c1c", "red_hover": "#991b1b",
    "amber": "#b45309", "amber_hover": "#92400e", "grey": "#94a3b8", "grey_dark": "#64748b",
    "console_bg": "#0f172a", "console_fg": "#cbd5e1",
}
DOT_COLORS = {"off": C["grey"], "busy": C["amber"], "ok": C["green"], "error": C["red"]}
LOG_COLORS = {"launcher": "#e2e8f0", "backend": "#93c5fd", "frontend": "#86efac",
              "pip": "#fcd34d", "venv": "#fcd34d", "database": "#f0abfc", "mysql": "#f0abfc"}

TOGGLE_STYLES = {
    #  state      text                                 bg              hover              enabled
    "stopped":  ("▶   Start ApexWealth",           C["green"],     C["green_hover"],  True),
    "starting": ("Starting…   (click to cancel)",       C["amber"],     C["amber_hover"],  True),
    "running":  ("■   Stop ApexWealth",            C["red"],       C["red_hover"],    True),
    "stopping": ("Stopping…",                           C["grey"],      C["grey"],         False),
}
HINTS = {
    "stopped":  "Press Start to run the backend and then the frontend. Your browser opens when it's ready.",
    "starting": "Getting everything ready…",
    "running":  "ApexWealth is running. Press Stop (or close this window) to shut it down.",
    "stopping": "Shutting everything down…",
}


def _make_icon(tk, root):
    """A 32x32 window/taskbar icon drawn in code: blue tile with a rising chart line."""
    size, pts = 32, [(6, 23), (12, 16), (17, 20), (26, 9)]

    def seg_dist(px, py, a, b):
        (ax, ay), (bx, by) = a, b
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / float(dx * dx + dy * dy)))
        return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5

    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            cx, cy = x + 0.5, y + 0.5
            d = min(seg_dist(cx, cy, pts[i], pts[i + 1]) for i in range(len(pts) - 1))
            d = min(d, ((cx - 26) ** 2 + (cy - 9) ** 2) ** 0.5 - 1.2)
            row.append("#ffffff" if d <= 1.6 else "#93c5fd" if d <= 2.3 else C["blue"])
        rows.append("{" + " ".join(row) + "}")
    img = tk.PhotoImage(master=root, width=size, height=size)
    img.put(" ".join(rows))
    return img


class FlatButton:
    """A colored button that looks the same on every OS (tk.Button ignores colors on macOS)."""

    def __init__(self, tk, parent, font, command, pady=12, padx=0):
        self.command = command
        self.enabled = True
        self.bg = self.hover = C["green"]
        self.label = tk.Label(parent, font=font, fg="#ffffff", bg=self.bg, pady=pady, padx=padx,
                              cursor="hand2", takefocus=1)
        self.label.bind("<Enter>", lambda e: self._paint(True))
        self.label.bind("<Leave>", lambda e: self._paint(False))
        self.label.bind("<ButtonRelease-1>", self._click)
        self.label.bind("<Return>", self._click)
        self.label.bind("<space>", self._click)

    def set(self, text, bg, hover, enabled):
        self.bg, self.hover, self.enabled = bg, hover, enabled
        self.label.configure(text=text, cursor="hand2" if enabled else "arrow")
        self._paint(False)

    def _paint(self, hovering):
        self.label.configure(bg=self.hover if (hovering and self.enabled) else self.bg)

    def _click(self, event=None):
        if self.enabled:
            self.command()


class LinkButton:
    def __init__(self, tk, parent, text, font, command):
        self.command = command
        self.enabled = True
        self.label = tk.Label(parent, text=text, font=font, fg=C["blue"], bg=C["bg"], cursor="hand2")
        self.label.bind("<ButtonRelease-1>", lambda e: self.enabled and self.command())

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.label.configure(fg=C["blue"] if enabled else C["grey"],
                             cursor="hand2" if enabled else "arrow")


class LauncherWindow:
    def __init__(self, tk, root, events: queue.Queue):
        from tkinter import font as tkfont, messagebox, ttk
        self.tk, self.root, self.events = tk, root, events
        self.messagebox = messagebox
        self.state = "stopped"
        self.quit_when_stopped = False
        self.closed = False
        self.details_shown = False
        self.ctrl = Controller(events.put)

        family = "Segoe UI" if IS_WINDOWS else tkfont.nametofont("TkDefaultFont").actual()["family"]
        mono = "Consolas" if IS_WINDOWS else ("Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono")
        big = 0 if IS_WINDOWS else 3          # macOS/Linux points render smaller
        self.f_title = tkfont.Font(family=family, size=17 + big, weight="bold")
        self.f_sub = tkfont.Font(family=family, size=9 + big)
        self.f_button = tkfont.Font(family=family, size=13 + big, weight="bold")
        self.f_text = tkfont.Font(family=family, size=10 + big)
        self.f_bold = tkfont.Font(family=family, size=10 + big, weight="bold")
        self.f_small = tkfont.Font(family=family, size=9 + big)
        self.f_dot = tkfont.Font(family=family, size=12 + big)
        self.f_mono = tkfont.Font(family=mono, size=9 + (1 if big else 0))

        root.title("ApexWealth Launcher")
        root.configure(bg=C["bg"])
        try:
            self._icon = _make_icon(tk, root)
            root.iconphoto(True, self._icon)
        except Exception:
            pass
        scale = root.winfo_fpixels("1i") / 96.0
        width = int(480 * max(scale, 1.0))
        wrap = width - int(48 * max(scale, 1.0))

        header = tk.Frame(root, bg=C["blue"], padx=24, pady=16)
        header.pack(fill="x")
        tk.Label(header, text="ApexWealth", font=self.f_title, bg=C["blue"], fg="#ffffff").pack(anchor="w")
        tk.Label(header, text="Portfolio tracking & rebalancing alerts  ·  demo launcher",
                 font=self.f_sub, bg=C["blue"], fg=C["blue_soft"]).pack(anchor="w")

        body = tk.Frame(root, bg=C["bg"], padx=24, pady=18)
        body.pack(fill="x")

        self.toggle = FlatButton(tk, body, self.f_button, self.on_toggle)
        self.toggle.label.pack(fill="x")
        self.hint = tk.Label(body, font=self.f_small, bg=C["bg"], fg=C["muted"], anchor="w",
                             justify="left", wraplength=wrap)
        self.hint.pack(fill="x", pady=(8, 14))

        card = tk.Frame(body, bg=C["card"], highlightbackground=C["border"],
                        highlightcolor=C["border"], highlightthickness=1, padx=16, pady=10)
        card.pack(fill="x")
        card.columnconfigure(2, weight=1)
        self.rows = {}
        for i, (key, title) in enumerate((("mysql", "MySQL database"),
                                          ("backend", "Backend API"),
                                          ("frontend", "Frontend"))):
            dot = tk.Label(card, text="●", font=self.f_dot, bg=C["card"], fg=C["grey"])
            name = tk.Label(card, text=title, font=self.f_bold, bg=C["card"], fg=C["text"], anchor="w")
            detail = tk.Label(card, text="Not started", font=self.f_small, bg=C["card"],
                              fg=C["muted"], anchor="w")
            dot.grid(row=i, column=0, padx=(0, 10), pady=3, sticky="w")
            name.grid(row=i, column=1, sticky="w")
            detail.grid(row=i, column=2, sticky="w", padx=(18, 0))
            self.rows[key] = (dot, detail)

        # Demo actions: the same thing market_shock.bat / rebalance_all.bat do, without a terminal.
        tk.Label(body, text="Demo actions", font=self.f_bold, bg=C["bg"], fg=C["text"],
                 anchor="w").pack(fill="x", pady=(16, 6))
        demo = tk.Frame(body, bg=C["card"], highlightbackground=C["border"],
                        highlightcolor=C["border"], highlightthickness=1, padx=16, pady=12)
        demo.pack(fill="x")
        demo.columnconfigure(0, weight=1)
        inner_wrap = wrap - 34

        title1 = tk.Frame(demo, bg=C["card"])
        title1.grid(row=0, column=0, sticky="w")
        tk.Label(title1, text="Market shock", font=self.f_bold, bg=C["card"], fg=C["text"]).pack(side="left")
        tk.Label(title1, text="  moves a whole sector at once", font=self.f_small, bg=C["card"],
                 fg=C["muted"]).pack(side="left")
        controls = tk.Frame(demo, bg=C["card"])
        controls.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.shock_sector = tk.StringVar(value="Energy")
        self.shock_percent = tk.StringVar(value="60")
        self.sector_box = ttk.Combobox(controls, textvariable=self.shock_sector, values=schema_sectors(),
                                       state="readonly", width=9, font=self.f_text)
        self.sector_box.pack(side="left")
        self.percent_box = tk.Spinbox(controls, textvariable=self.shock_percent, from_=-90, to=500,
                                      increment=10, width=5, font=self.f_text, justify="right")
        self.percent_box.pack(side="left", padx=(8, 3))
        tk.Label(controls, text="%", font=self.f_text, bg=C["card"], fg=C["text"]).pack(side="left")
        self.btn_shock = FlatButton(tk, demo, self.f_bold, self.on_shock, pady=6, padx=14)
        self.btn_shock.label.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        tk.Frame(demo, bg=C["border"], height=1).grid(row=2, column=0, columnspan=2, sticky="ew", pady=12)

        tk.Label(demo, text="Rebalance everyone", font=self.f_bold, bg=C["card"], fg=C["text"],
                 anchor="w").grid(row=3, column=0, sticky="w")
        tk.Label(demo, text="Places the suggested BUY/SELL orders so every portfolio is back on target.",
                 font=self.f_small, bg=C["card"], fg=C["muted"], anchor="w", justify="left",
                 wraplength=inner_wrap - 150).grid(row=4, column=0, sticky="w", pady=(2, 0))
        self.btn_rebalance = FlatButton(tk, demo, self.f_bold, self.on_rebalance, pady=6, padx=14)
        self.btn_rebalance.label.grid(row=3, column=1, rowspan=2, sticky="e", padx=(12, 0))

        self.demo_result = tk.Label(demo, font=self.f_small, bg=C["card"], fg=C["muted"], anchor="w",
                                    justify="left", wraplength=inner_wrap)
        self.demo_result.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.demo_busy = None          # "shock" / "rebalance" while a request is in flight
        self.demo_has_result = False

        links = tk.Frame(body, bg=C["bg"])
        links.pack(fill="x", pady=(14, 0))
        self.link_open = LinkButton(tk, links, "Open app", self.f_text, self.ctrl.open_app)
        self.link_docs = LinkButton(tk, links, "API docs", self.f_text, self.ctrl.open_docs)
        self.link_env = LinkButton(tk, links, "Edit settings", self.f_text, self._open_settings)
        self.link_details = LinkButton(tk, links, "Show details ▾", self.f_text, self.toggle_details)
        for link in (self.link_open, self.link_docs, self.link_env):
            link.label.pack(side="left", padx=(0, 18))
        self.link_details.label.pack(side="right")

        self.open_browser = tk.BooleanVar(value=True)
        tk.Checkbutton(body, text="Open the app in my browser when it's ready", variable=self.open_browser,
                       font=self.f_small, bg=C["bg"], fg=C["text"], activebackground=C["bg"],
                       highlightthickness=0, bd=0, anchor="w").pack(fill="x", pady=(10, 0))

        self.details = tk.Frame(root, bg=C["bg"], padx=24)
        self.log_text = tk.Text(self.details, width=1, height=14, wrap="word", font=self.f_mono,
                                bg=C["console_bg"], fg=C["console_fg"], relief="flat", bd=0,
                                padx=10, pady=8, highlightthickness=0, state="disabled")
        scroll = ttk.Scrollbar(self.details, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        for source, color in LOG_COLORS.items():
            self.log_text.tag_configure(source, foreground=color)
        self.log_text.tag_configure("problem", foreground="#fca5a5")

        root.minsize(width, 0)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self._report_exception
        self._apply_state("stopped")
        root.after(60, self._drain)

    # ---- event pump ------------------------------------------------------

    def _drain(self):
        try:
            for _ in range(400):
                if self.closed:
                    return
                self._handle(self.events.get_nowait())
        except queue.Empty:
            pass
        if not self.closed:
            self.root.after(60, self._drain)

    def close_window(self):
        self.closed = True
        self.root.destroy()

    def _handle(self, ev):
        kind = ev[0]
        if kind == "log":
            self._append_log(ev[1], ev[2])
        elif kind == "row":
            _, key, status, text = ev
            dot, detail = self.rows[key]
            dot.configure(fg=DOT_COLORS[status])
            detail.configure(text=text, fg=C["red"] if status == "error" else C["muted"])
            if self.state == "starting" and status == "busy":
                self.hint.configure(text=text)
        elif kind == "state":
            self._apply_state(ev[1])
        elif kind == "ask":
            _, title, message, holder = ev
            self.bring_to_front()
            holder["answer"] = self.messagebox.askyesno(title, message, parent=self.root)
            holder["event"].set()
        elif kind == "error":
            _, title, message, offer_settings = ev
            self.show_details(True)
            self.bring_to_front()
            if offer_settings:
                if self.messagebox.askyesno(title, message + f"\n\nOpen {rel(ENV_FILE)} now?",
                                            icon="warning", parent=self.root):
                    self._open_settings()
            else:
                self.messagebox.showerror(title, message, parent=self.root)
        elif kind == "demo":
            _, ok, text = ev
            self.demo_busy = None
            if self.state == "running":
                self.demo_has_result = True
                self.demo_result.configure(text=text, fg=C["green"] if ok else C["red"])
            self._refresh_demo()
        elif kind == "call":
            ev[1]()
        elif kind == "show":
            self.bring_to_front()

    def _apply_state(self, state):
        self.state = state
        self.toggle.set(*TOGGLE_STYLES[state])
        self.hint.configure(text=HINTS[state])
        running = state == "running"
        self.link_open.set_enabled(running)
        self.link_docs.set_enabled(running)
        if not running:
            self.demo_has_result = False
        self._refresh_demo()
        if state == "stopped" and self.quit_when_stopped:
            self.close_window()

    def _refresh_demo(self):
        on = self.state == "running" and self.demo_busy is None
        bg, hover = (C["blue"], C["blue_dark"]) if on else (C["grey"], C["grey"])
        self.btn_shock.set("Working…" if self.demo_busy == "shock" else "Apply shock", bg, hover, on)
        self.btn_rebalance.set("Working…" if self.demo_busy == "rebalance" else "Rebalance all",
                               bg, hover, on)
        sectors = schema_sectors()
        self.sector_box.configure(state="readonly" if on else "disabled", values=sectors)
        if self.shock_sector.get() not in sectors:
            self.shock_sector.set(sectors[0])  # e.g. Energy was removed from the schema
        self.percent_box.configure(state="normal" if on else "disabled")
        if self.state != "running":
            self.demo_result.configure(text="Available while ApexWealth is running.", fg=C["muted"])
        elif not self.demo_has_result:
            self.demo_result.configure(
                text="Tip: log in on the frontend first, so the audience sees the alert pop-up appear.",
                fg=C["muted"])

    def on_shock(self):
        text = self.shock_percent.get().strip().replace("%", "").replace("+", "")
        try:
            value = float(text)
        except ValueError:
            value = None
        if value is None or not (-95 < value <= 1000):
            self.demo_has_result = True
            self.demo_result.configure(text="Enter a percent between -90 and 1000, for example 60 or -40.",
                                       fg=C["red"])
            return
        self.demo_busy = "shock"
        self._refresh_demo()
        self.ctrl.run_demo("shock", self.shock_sector.get(), "%g" % value)

    def on_rebalance(self):
        if not self.messagebox.askyesno(
                "Rebalance every portfolio?",
                "This places the suggested BUY/SELL orders for every user who has target "
                "allocations, so each portfolio goes back to its targets.\n\n"
                "The orders are real and show up in each user's order history.",
                parent=self.root):
            return
        self.demo_busy = "rebalance"
        self._refresh_demo()
        self.ctrl.run_demo("rebalance")

    def _append_log(self, source, line):
        txt = self.log_text
        at_bottom = txt.yview()[1] >= 0.999
        tag = "problem" if re.search(r"\b(error|traceback|problem|failed|exception)\b", line, re.I) else source
        txt.configure(state="normal")
        txt.insert("end", line + "\n", (tag if tag in LOG_COLORS or tag == "problem" else "launcher",))
        lines = int(txt.index("end-1c").split(".")[0])
        if lines > 4000:
            txt.delete("1.0", f"{lines - 3000}.0")
        txt.configure(state="disabled")
        if at_bottom:
            txt.see("end")

    # ---- actions ---------------------------------------------------------

    def on_toggle(self):
        if self.state == "stopped":
            self.ctrl.start(open_browser=self.open_browser.get())
        elif self.state in ("starting", "running"):
            self.ctrl.stop()

    def on_close(self):
        if self.state == "stopped":
            self.close_window()
            return
        if self.state != "stopping" and not self.messagebox.askyesno(
                "Close the launcher?",
                "ApexWealth is running. Closing the launcher stops the backend and the frontend.\n\n"
                "Stop everything and close?", parent=self.root):
            return
        self.quit_when_stopped = True
        if self.state != "stopping":
            self.ctrl.stop()

    def toggle_details(self):
        self.show_details(not self.details_shown)

    def show_details(self, show):
        if show == self.details_shown:
            return
        self.details_shown = show
        if show:
            self.details.pack(fill="both", expand=True, pady=(0, 20))
            self.log_text.see("end")
        else:
            self.details.pack_forget()
        self.link_details.label.configure(text="Hide details ▴" if show else "Show details ▾")
        self.root.geometry("")            # let the window grow / shrink to fit

    def _open_settings(self):
        try:
            open_env_file()
        except Exception as e:
            self.messagebox.showerror("Couldn't open the settings", str(e), parent=self.root)

    def bring_to_front(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(300, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except Exception:
            pass

    def _report_exception(self, exc, val, tb):
        text = "".join(traceback.format_exception(exc, val, tb))
        self.ctrl.log(text)
        self.messagebox.showerror("Launcher error", f"{exc.__name__}: {val}", parent=self.root)


# --------------------------------------------------------------------------
# Startup
# --------------------------------------------------------------------------

class SingleInstance:
    """Double-clicking the launcher again just brings the open window to the front."""

    def __init__(self, on_show):
        self.on_show = on_show
        self.sock = None

    def acquire(self) -> bool:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", INSTANCE_PORT))
            s.listen(5)
        except OSError:
            s.close()
            return not self._poke_other()     # someone else has the port; is it really us?
        self.sock = s
        threading.Thread(target=self._serve, daemon=True).start()
        return True

    def _poke_other(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=1.5) as c:
                c.settimeout(1.5)
                c.sendall(b"apexwealth-show\n")
                return c.recv(16).startswith(b"ok")
        except OSError:
            return False

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(1.5)
                if conn.recv(64).startswith(b"apexwealth-show"):
                    conn.sendall(b"ok")
                    self.on_show()
            except OSError:
                pass
            finally:
                conn.close()


class _NullStream:
    """pythonw.exe has no stdout/stderr; give libraries something harmless to write to."""
    def write(self, s):
        return len(s)

    def flush(self):
        pass


def _fatal(message):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except OSError:
        pass
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "ApexWealth Launcher", 0x10)
            return
        except Exception:
            pass
    sys.stderr.write(message + "\n")


def main():
    if sys.stdout is None:
        sys.stdout = _NullStream()
    if sys.stderr is None:
        sys.stderr = _NullStream()
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ApexWealth.Launcher")
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)     # crisp text on scaled displays
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        import tkinter as tk
    except ImportError:
        _fatal("This Python doesn't include tkinter, which the launcher's window needs.\n\n"
               "Reinstall Python from python.org and keep \"tcl/tk and IDLE\" ticked.")
        return 1

    events = queue.Queue()
    guard = SingleInstance(lambda: events.put(("show",)))
    if not guard.acquire():
        return 0                                   # the open launcher was brought to the front

    root = tk.Tk()
    root.withdraw()
    app = LauncherWindow(tk, root, events)
    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
    y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 3)
    root.geometry(f"+{x}+{y}")
    root.deiconify()
    app.bring_to_front()
    root.mainloop()
    app.ctrl.shutdown_now()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        _fatal("The ApexWealth launcher crashed:\n\n" + traceback.format_exc())
        sys.exit(1)
