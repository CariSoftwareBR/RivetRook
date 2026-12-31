#!/usr/bin/env python3
"""RivetRook — AI toolchain manager / Gerenciador de ferramentas de IA.

Install, update, uninstall and configure popular AI coding tools (Claude,
Codex, Gemini, OpenCode, Cline, …) from a single interactive CLI menu.

Instala, atualiza, desinstala e configura ferramentas populares de IA
(Claude, Codex, Gemini, OpenCode, Cline, …) a partir de um menu interativo.

Platforms / Plataformas: Windows, macOS, Linux
Requires / Requer: Python 3.8+, Node.js 24+ (auto-installed)
Config: src/config.json (tools, i18n strings, prerequisite)
Author: Paulo Carinhena (https://github.com/paulocarinhena)
"""

__version__ = "1.2.7"

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import textwrap
import time
import unicodedata
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import shutil
from typing import Callable, Dict, List, Optional, Tuple

# Windows: when stdout/stderr is redirected (pipe/file), Python falls back to
# the legacy ANSI code page (e.g. cp1252), which cannot encode the box-drawing
# and symbol characters used in the UI — printing them crashes the script.
# Force UTF-8; on an interactive console this is a no-op (already UTF-8).
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# Set by bin/rivetrook.cmd only to find Python safely: tools started from here
# must not inherit it.
if os.environ.pop("RIVETROOK_CWD_GUARD", None):
    os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)


# ─── Executable lookup ────────────────────────────────────────────────────────


def which(cmd: str) -> Optional[str]:
    """``shutil.which`` that never resolves to the current directory on Windows.

    Windows looks in the current folder before PATH, so a ``git.exe`` dropped in
    a downloaded project would run just by opening RivetRook there. Only
    absolute PATH entries are searched.
    """
    if sys.platform != "win32" or os.path.dirname(cmd):
        return shutil.which(cmd)
    exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    if any(cmd.lower().endswith(e.lower()) for e in exts):
        names = [cmd]
    else:
        names = [cmd + e for e in exts]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip().strip('"')
        if not os.path.isabs(folder):
            continue
        for name in names:
            path = os.path.join(folder, name)
            if os.path.exists(path) and not os.path.isdir(path):
                return path
    return None


# ─── Terminal / ANSI ──────────────────────────────────────────────────────────


def _enable_win_ansi() -> bool:
    try:
        import ctypes

        k = ctypes.windll.kernel32
        k.SetConsoleMode(k.GetStdHandle(-11), 7)
        return True
    except Exception:
        return False


# Set to True when an install places a binary outside the parent shell's PATH.
# Checked at exit to guarantee the shell is reloaded before leaving the installer.
_pending_reload: bool = False

# Windows: suppress the console window flash when spawning PowerShell for
# captured/background commands (e.g. parallel version probes). Live/interactive
# commands must NOT use this — they need a visible attached console.
_WIN_NO_WINDOW: int = (
    subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
)

# Windows: prefer PowerShell 7+ (pwsh) over the legacy Windows PowerShell 5.1.
# Some install scripts (e.g. claude) use cmdlets like Get-FileHash that may be
# unavailable on older Windows PowerShell versions.
# Absolute path: a bare name would let Windows pick one from the current folder.
_PS_EXE: str = (
    which("pwsh")
    or which("powershell")
    or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe",
    )
)

_USE_COLOR: bool = (
    os.environ.get("NO_COLOR", "") == ""
    and os.environ.get("TERM", "x") != "dumb"
    and hasattr(sys.stdout, "isatty")
    and sys.stdout.isatty()
    and (sys.platform != "win32" or _enable_win_ansi())
)


class _A:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"
    BRED = "\033[91m"
    BGREEN = "\033[92m"
    BYELLOW = "\033[93m"
    BBLUE = "\033[94m"
    BMAGENTA = "\033[95m"
    BCYAN = "\033[96m"
    BWHITE = "\033[97m"
    GRAY = "\033[90m"
    BORDER = "\033[90m"
    ACCENT = "\033[96m"


# ─── Theme ────────────────────────────────────────────────────────────────────


def _detect_color_depth() -> int:
    """Return 24 (truecolor), 8 (256 colors), 4 (basic ANSI) or 0 (no color)."""
    if not _USE_COLOR:
        return 0
    env = os.environ
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return 24
    # Windows 10+ consoles with VT processing enabled support 24-bit color.
    if sys.platform == "win32" or "WT_SESSION" in env or "KITTY_WINDOW_ID" in env:
        return 24
    if env.get("TERM_PROGRAM", "") in (
        "iTerm.app", "WezTerm", "vscode", "ghostty", "Hyper", "Tabby",
    ):
        return 24
    if "256" in env.get("TERM", ""):
        return 8
    return 4


_COLOR_DEPTH: int = _detect_color_depth()

RGB = Tuple[int, int, int]

# Brand gradient (violet → blue → cyan → mint) used for the banner, titles,
# progress bars and accents. Mid-luminance so it reads on dark and light themes.
_GRAD: List[RGB] = [(167, 139, 250), (96, 165, 250), (34, 211, 238), (52, 211, 153)]
_RGB_BORDER: RGB = (100, 116, 139)
_RGB_TRACK: RGB = (71, 85, 105)
_RGB_KEY_FG: RGB = (15, 23, 42)


def _rgb_to_256(r: int, g: int, b: int) -> int:
    """Approximate an RGB color in the xterm-256 palette."""
    if abs(r - g) < 10 and abs(g - b) < 10:
        return 232 + max(0, min(23, round((r - 8) / 10)))
    return 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)


def _fg(rgb: RGB, fallback: str = "") -> str:
    if _COLOR_DEPTH == 24:
        return "\033[38;2;{};{};{}m".format(*rgb)
    if _COLOR_DEPTH == 8:
        return "\033[38;5;{}m".format(_rgb_to_256(*rgb))
    return fallback if _USE_COLOR else ""


def _bg(rgb: RGB, fallback: str = "\033[7m") -> str:
    if _COLOR_DEPTH == 24:
        return "\033[48;2;{};{};{}m".format(*rgb)
    if _COLOR_DEPTH == 8:
        return "\033[48;5;{}m".format(_rgb_to_256(*rgb))
    return fallback if _USE_COLOR else ""


# Re-theme the semantic colors with a softer palette when the terminal allows it.
if _COLOR_DEPTH >= 8:
    for _name, _rgb in {
        "BGREEN": (74, 222, 128),
        "BRED": (248, 113, 113),
        "BYELLOW": (251, 191, 36),
        "BBLUE": (96, 165, 250),
        "BMAGENTA": (192, 132, 252),
        "BCYAN": (34, 211, 238),
        "CYAN": (125, 211, 252),
        "GRAY": (148, 163, 184),
        "BORDER": _RGB_BORDER,
        "ACCENT": (167, 139, 250),
    }.items():
        setattr(_A, _name, _fg(_rgb))


def _lerp_color(stops: List[RGB], t: float) -> RGB:
    """Interpolate a color along a multi-stop gradient (t in [0, 1])."""
    t = max(0.0, min(1.0, t))
    seg = t * (len(stops) - 1)
    i = min(int(seg), len(stops) - 2)
    f = seg - i
    a, b = stops[i], stops[i + 1]
    return (
        int(a[0] + (b[0] - a[0]) * f),
        int(a[1] + (b[1] - a[1]) * f),
        int(a[2] + (b[2] - a[2]) * f),
    )


def _gradient(text: str, bold: bool = False, stops: Optional[List[RGB]] = None) -> str:
    """Color plain *text* with a horizontal gradient (falls back to the accent color)."""
    if not _USE_COLOR:
        return text
    prefix = _A.BOLD if bold else ""
    if _COLOR_DEPTH < 8:
        return prefix + _A.BCYAN + text + _A.RESET
    stops = stops or _GRAD
    span = max(1, len(text) - 1)
    out = [prefix]
    for i, ch in enumerate(text):
        out.append(ch if ch == " " else _fg(_lerp_color(stops, i / span)) + ch)
    out.append(_A.RESET)
    return "".join(out)


def _c(code: str, text: str) -> str:
    return "{}{}{}".format(code, text, _A.RESET) if _USE_COLOR else text


def _ok(t: str) -> str:
    return _c(_A.BGREEN, t)


def _err(t: str) -> str:
    return _c(_A.BRED, t)


def _warn(t: str) -> str:
    return _c(_A.BYELLOW, t)


def _info(t: str) -> str:
    return _c(_A.BCYAN, t)


def _dim(t: str) -> str:
    return _c(_A.DIM, t)


def _bold(t: str) -> str:
    return _c(_A.BOLD, t)


def _blue(t: str) -> str:
    return _c(_A.BBLUE, t)


_ANSI_RE = re.compile(r"\033\[[^m]*m")


def _strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s)


def _press_any_key() -> None:
    """Print the 'done, press any key' prompt and wait for a single keystroke."""
    print("\n  {} {}".format(_ok("✔"), _t("press_key")))
    if sys.platform == "win32":
        try:
            import msvcrt
            msvcrt.getch()
            return
        except Exception:
            pass
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def _vlen(s: str) -> int:
    """Visible terminal width (ignores ANSI and handles wide Unicode chars)."""
    plain = _strip_ansi(s)
    w = 0
    for ch in plain:
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _ljust(s: str, width: int, fill: str = " ") -> str:
    return s + fill * max(0, width - _vlen(s))


def _rjust(s: str, width: int, fill: str = " ") -> str:
    return fill * max(0, width - _vlen(s)) + s


def _border(t: str) -> str:
    return _c(_A.BORDER, t)


def _accent(t: str) -> str:
    return _c(_A.ACCENT + _A.BOLD, t)


def _muted(t: str) -> str:
    return _c(_A.GRAY, t)


def _term_width() -> int:
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 100


def _key(label: str) -> str:
    """Render a keyboard-key style badge, e.g. ` 1 ` on an accent background."""
    if _COLOR_DEPTH >= 8:
        return "{}{}{} {} {}".format(
            _bg(_GRAD[0]), _fg(_RGB_KEY_FG), _A.BOLD, label, _A.RESET
        )
    return _bold("[" + label + "]")


def _pill(text: str, rgb: RGB) -> str:
    """Render *text* as a solid colored badge."""
    if _COLOR_DEPTH >= 8:
        return "{}{}{} {} {}".format(_bg(rgb), _fg(_RGB_KEY_FG), _A.BOLD, text, _A.RESET)
    return _bold("[ " + text + " ]")


def _rule(width: int = 56) -> str:
    return "  " + _border("─" * width)


_ANSI_TOKEN_RE = re.compile(r"(\033\[[^m]*m)")


def _truncate(s: str, width: int) -> str:
    """Cut *s* to *width* visible columns (ANSI-aware), ending with "…"."""
    if _vlen(s) <= width:
        return s
    out: List[str] = []
    used = 0
    for token in _ANSI_TOKEN_RE.split(s):
        if _ANSI_TOKEN_RE.fullmatch(token):
            out.append(token)
            continue
        for ch in token:
            w = _vlen(ch)
            if used + w > width - 1:
                out.append("…" + (_A.RESET if _USE_COLOR else ""))
                return "".join(out)
            out.append(ch)
            used += w
    return "".join(out)


def _panel(
    lines: List[Optional[str]], title: str = "", min_width: int = 44
) -> None:
    """Print a rounded panel. A ``None`` entry in *lines* draws a divider.

    The panel never exceeds the terminal width; longer lines are truncated.
    """
    content_w = max([_vlen(ln) for ln in lines if ln is not None] + [_vlen(title) + 4])
    inner = max(min_width, content_w + 4)
    inner = max(20, min(inner, _term_width() - 6))
    title = _truncate(title, inner - 4)
    lines = [None if ln is None else _truncate(ln, inner - 3) for ln in lines]
    if title:
        head = "─ " + title + " "
        top = _border("╭") + _border("─ ") + title + " " + _border(
            "─" * max(0, inner - _vlen(head)) + "╮"
        )
    else:
        top = _border("╭" + "─" * inner + "╮")
    print("  " + top)
    for ln in lines:
        if ln is None:
            print("  " + _border("├" + "─" * inner + "┤"))
        else:
            print("  " + _border("│") + _ljust("  " + ln, inner) + _border("│"))
    print("  " + _border("╰" + "─" * inner + "╯"))


def _spin_frame(i: int) -> str:
    """Spinner frame *i*, colored with a ping-pong sweep along the brand gradient."""
    f = _SPINNER[i % len(_SPINNER)]
    if _COLOR_DEPTH < 8:
        return _c(_A.BCYAN, f)
    steps = 16
    pos = i % (2 * steps)
    t = (pos if pos < steps else 2 * steps - pos) / steps
    return _fg(_lerp_color(_GRAD, t)) + f + _A.RESET


# ─── Spinner (thread) ─────────────────────────────────────────────────────────

_SPINNER = (
    ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    if _USE_COLOR
    else ["|", "/", "-", "\\"]
)


def _run_spinner(label: str, stop: threading.Event) -> None:
    i = 0
    while not stop.is_set():
        f = _SPINNER[i % len(_SPINNER)]
        if _USE_COLOR:
            print(
                "\r  {} {}".format(_spin_frame(i), _muted(label + "…")),
                end="",
                flush=True,
            )
        else:
            print("\r  [{}] {}...".format(f, label), end="", flush=True)
        i += 1
        time.sleep(0.09)
    print("\r" + " " * (_vlen(label) + 12) + "\r", end="", flush=True)


# ─── Config ───────────────────────────────────────────────────────────────────


def load_config(path: str) -> Dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ─── i18n ─────────────────────────────────────────────────────────────────────

_STRINGS: Dict = {}
_CURRENT_LANG: str = "pt-br"


def _t(key: str, *args) -> str:
    """Return the translated string for key, formatting with args if provided."""
    s = _STRINGS.get(key, key)
    if args:
        return s.format(*args)
    return s


def _desc(block: Dict) -> str:
    """Return the tool description in the current language."""
    if _CURRENT_LANG == "en":
        return block.get("description_en", block.get("description", ""))
    return block.get("description", "")


def _prompt_text(cfg: Dict) -> str:
    """Return the configure prompt in the current language."""
    if _CURRENT_LANG == "en":
        return cfg.get("prompt_en", cfg.get("prompt", _t("paste_api_key")))
    return cfg.get("prompt", _t("paste_api_key"))


_LANGUAGES = ("pt-br", "en")


def _prefs_path() -> Path:
    """Per-user preferences file, outside the install so self-update never touches it."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "RivetRook" / "settings.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "rivetrook" / "settings.json"


def _load_prefs() -> Dict:
    try:
        data = json.loads(_prefs_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_pref(key: str, value) -> bool:
    """Store one preference; failures are silent (the user is simply asked again)."""
    path = _prefs_path()
    prefs = _load_prefs()
    prefs[key] = value
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(prefs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(path))
        return True
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        return False


def set_language(config: Dict, lang: str) -> None:
    """Activate *lang* ('pt-br' or 'en') for every _t() lookup."""
    global _STRINGS, _CURRENT_LANG
    _CURRENT_LANG = lang
    _STRINGS = config.get("i18n", {}).get(lang, {})


def ask_language(config: Dict, current: Optional[str] = None) -> str:
    """Ask the user to choose the language and activate it. Returns 'pt-br' or 'en'.

    An empty answer keeps *current* (Portuguese when there is none).
    """
    i18n = config.get("i18n", {})
    pt = i18n.get("pt-br", {})

    _panel(
        [
            "",
            "{}  {}".format(_key("1"), pt.get("lang_option_pt", "Português (Brasil)")),
            "{}  {}".format(_key("2"), pt.get("lang_option_en", "English")),
            "",
        ],
        title=_gradient(pt.get("lang_prompt", "Escolha o idioma / Choose language:"), bold=True),
    )

    choices = {"1": "pt-br", "2": "en", "": current or "pt-br"}
    while True:
        raw = input("\n  {} {} ".format(_accent("❯"), _muted("(1/2):"))).strip()
        lang = choices.get(raw)
        if lang:
            set_language(config, lang)
            return lang
        print("  {} Invalid / Inválido.".format(_warn("⚠")))


# ─── OS Detection ─────────────────────────────────────────────────────────────


def detect_os() -> str:
    """Return a normalised OS identifier: ``"windows"``, ``"macos"``, or ``"linux"``.

    Raises RuntimeError for unsupported platforms.
    """
    p = sys.platform
    if p.startswith("win"):
        return "windows"
    if p == "darwin":
        return "macos"
    if p.startswith("linux"):
        return "linux"
    raise RuntimeError(_t("os_not_supported", p))


def detect_linux_family() -> str:
    """Return the Linux distribution family: ``"debian"``, ``"fedora"``, ``"arch"``, or ``"unknown"``.

    Parses ``/etc/os-release`` first, then falls back to probing
    which package manager is available.
    """
    os_release = Path("/etc/os-release")
    if os_release.exists():
        data: Dict[str, str] = {}
        for line in os_release.read_text(
            encoding="utf-8", errors="ignore"
        ).splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip().lower()] = v.strip().strip('"').lower()

        text = "{} {}".format(data.get("id", ""), data.get("id_like", ""))
        if any(x in text for x in ["debian", "ubuntu", "mint", "pop"]):
            return "debian"
        if any(x in text for x in ["fedora", "rhel", "centos", "rocky", "almalinux"]):
            return "fedora"
        if "arch" in text:
            return "arch"

    if which("apt-get"):
        return "debian"
    if which("dnf") or which("yum"):
        return "fedora"
    if which("pacman"):
        return "arch"
    return "unknown"


# ─── Command Execution ────────────────────────────────────────────────────────


def _kill_process_tree(process: subprocess.Popen) -> None:
    """Stop *process* and, on Windows, every child it started."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                [
                    os.path.join(
                        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"
                    ),
                    "/T", "/F", "/PID", str(process.pid),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=_WIN_NO_WINDOW,
            )
        except Exception:
            pass
    try:
        process.kill()
    except Exception:
        pass
    try:
        process.wait(timeout=5)
    except Exception:
        pass


def _run_captured(args, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    """Run *args* (argv list, or a string for /bin/sh) hidden, capturing text output.

    Like ``subprocess.run``, but on Windows a timeout ends the whole process
    tree. Killing only the shell leaves its children holding the output pipes,
    and ``subprocess.run`` then waits for them, well past the timeout.
    """
    process = subprocess.Popen(
        args,
        shell=isinstance(args, str),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_WIN_NO_WINDOW,
    )
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException:
        _kill_process_tree(process)
        raise
    return subprocess.CompletedProcess(args, process.returncode, out, err)


def run_command(
    command: str,
    os_name: str,
    live: bool = False,
    show_command: bool = True,
    timeout: Optional[float] = None,
) -> subprocess.CompletedProcess:
    """Run *command* via the platform shell and return a CompletedProcess.

    On Windows the command is passed to PowerShell (pwsh or powershell).
    On Linux/macOS it is executed through ``/bin/sh`` (``shell=True``).

    Args:
        command:      Shell command string to run.
        os_name:      Platform identifier: "windows", "macos", or "linux".
        live:         When True, inherit stdin/stdout/stderr (no capture).
                      Use for interactive commands; stdout/stderr are None.
        show_command: Print the command to stdout before running it.
        timeout:      Optional timeout in seconds passed to subprocess.

    Returns:
        ``subprocess.CompletedProcess`` with returncode and, when not live,
        stdout/stderr captured as text.
    """
    if show_command:
        print("\n  {} {}".format(_dim("$"), _dim(command)), flush=True)

    if os_name == "windows":
        cmd = [
            _PS_EXE,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
        if live:
            return subprocess.run(cmd, check=False, timeout=timeout)
        return _run_captured(cmd, timeout)

    if live:
        return subprocess.run(command, shell=True, check=False, timeout=timeout)
    return _run_captured(command, timeout)


def run_install_command(
    command: str, os_name: str, label: str
) -> subprocess.CompletedProcess:
    """Choose live vs progress mode automatically based on the command type."""
    if _is_live_cmd(command) or _sudo_will_prompt(command, os_name):
        return run_command_live(command, os_name, label)
    return run_command_progress(command, os_name, label)


def _sudo_will_prompt(command: str, os_name: str) -> bool:
    """True when *command* uses sudo and sudo needs to ask for a password.

    The animated status line redraws over the password prompt, which then looks
    like a hang: such commands must run attached to the terminal.
    """
    if os_name not in ("linux", "macos") or not re.search(r"\bsudo\b", command):
        return False
    if (hasattr(os, "geteuid") and os.geteuid() == 0) or not which("sudo"):
        return False
    try:
        return (
            subprocess.run(
                ["sudo", "-n", "true"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            ).returncode
            != 0
        )
    except Exception:
        return True


def command_ok(command: str, os_name: str) -> bool:
    """Return True if *command* exits with code 0.

    A command still running after 8 seconds counts as present when its binary
    is on PATH: a slow shell start-up does not mean the program is missing.
    """
    try:
        argv = _direct_argv(command, os_name)
        if argv:
            return _run_captured(argv, timeout=8).returncode == 0
        return (
            run_command(command, os_name, show_command=False, timeout=8).returncode == 0
        )
    except subprocess.TimeoutExpired:
        token = first_command_token(command)
        return bool(token and which(token))
    except Exception:
        return False


# ─── Progress Bar ─────────────────────────────────────────────────────────────

_BAR_W = 30
_BAR_FILL = "█"
_BAR_EMPTY = "░"


def _bar_width(label: str) -> int:
    """Bar width that keeps the whole progress line inside the terminal.

    The line is redrawn in place with a carriage return, so it must never wrap.
    """
    # indent + spinner + separators + brackets + " 100%" + one spare column
    return max(8, min(_BAR_W, _term_width() - _vlen(label) - 16))


def _render_bar(label: str, percent: int, spinner: Optional[str] = None) -> str:
    p = max(0, min(100, percent))
    bar_w = _bar_width(label)
    if _COLOR_DEPTH >= 8:
        # Gradient "━" bar with half-cell precision on a muted track.
        cells = p / 100.0 * bar_w
        full = int(cells)
        half = cells - full >= 0.5 and full < bar_w
        last = max(1, bar_w - 1)
        parts = [_fg(_lerp_color(_GRAD, i / last)) + "━" for i in range(full)]
        if half:
            parts.append(_fg(_lerp_color(_GRAD, full / last)) + "╸")
        rest = bar_w - full - (1 if half else 0)
        parts.append(_fg(_RGB_TRACK) + "━" * rest + _A.RESET)
        bar = "".join(parts)
        pct = _accent("{:3d}%".format(p))
        lead = (spinner + " ") if spinner else ""
        return "\r  {}{} {} {}".format(lead, label, bar, pct)
    filled = int((p / 100.0) * bar_w)
    if _USE_COLOR:
        bar = _c(_A.BGREEN, _BAR_FILL * filled) + _c(
            _A.DIM, _BAR_EMPTY * (bar_w - filled)
        )
        pct = _bold("{:3d}%".format(p))
    else:
        bar = "#" * filled + "-" * (bar_w - filled)
        pct = "{:3d}%".format(p)
    if spinner:
        return "\r  {} {} [{}] {}".format(spinner, label, bar, pct)
    return "\r  {} [{}] {}".format(label, bar, pct)


def _is_live_cmd(command: str) -> bool:
    """
    Return True for commands that need a real TTY (curl-to-bash installers,
    interactive shell scripts). Capturing their output via PIPE causes them
    to hang or buffer silently. They must run in pass-through (live) mode.
    """
    lower = command.lower()
    # curl … | bash  /  curl … | sh
    if re.search(r"curl\b.*\|\s*(bash|sh)\b", lower):
        return True
    # bash -c "$(curl ...)"  or  bash -c '$(curl ...)'
    if re.search(r"bash\s+-c\s+.+curl", lower):
        return True
    # S="$(curl ...)" && bash -c "$S"
    if re.search(r"curl\b.*\bbash\s+-c\b", lower):
        return True
    # PowerShell iex / irm (Windows)
    if re.search(r"\birm\b.*\|\s*iex\b", lower):
        return True
    return False


# Exit codes meaning "ended by Ctrl+C": shell convention, POSIX signal death as
# reported by subprocess, and Windows STATUS_CONTROL_C_EXIT.
_INTERRUPTED_CODES = (130, -2, 0xC000013A)


def run_command_live(
    command: str, os_name: str, label: str
) -> subprocess.CompletedProcess:
    """
    Run command with stdin/stdout/stderr passed directly to the terminal.
    Used for interactive shell scripts that break when captured via PIPE.

    Some installers (e.g. qwen) launch the tool interactively at the end of
    their setup. Leaving it with Ctrl+C is treated as success because the binary
    is already installed — the user just exited that interactive session.
    """
    # In "curl … | bash" the exit code is bash's: a failed download feeds it an
    # empty script and looks like success. pipefail reports curl's error.
    pipefail = (
        os_name != "windows"
        and re.search(r"curl\b.*\|\s*(bash|sh)\b", command) is not None
        and which("bash") is not None
    )

    # Show spinner immediately while the process is being created
    stop_ev = threading.Event()
    spin_thread = threading.Thread(
        target=_run_spinner, args=(label, stop_ev), daemon=True,
    )
    spin_thread.start()

    if os_name == "windows":
        cmd = [
            _PS_EXE,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
        process = subprocess.Popen(cmd)
    elif pipefail:
        process = subprocess.Popen(["bash", "-o", "pipefail", "-c", command])
    else:
        process = subprocess.Popen(command, shell=True)

    # Stop the spinner now that the process is running and about to produce output
    stop_ev.set()
    spin_thread.join()

    print("  {} {} {}".format(_accent("▶"), _bold(label), _muted(_t("live_output"))))
    print(
        "  {} {}".format(
            _dim("ℹ"),
            _dim(_t("live_hint")),
        )
    )
    print(_rule())

    # Ctrl+C reaches this process too: let the child handle it and keep waiting,
    # so RivetRook itself survives.
    while True:
        try:
            rc = process.wait()
            break
        except KeyboardInterrupt:
            continue

    print(_rule())
    # curl's "write error": the script ended (successfully) before reading it all.
    if pipefail and rc == 23:
        rc = 0

    sym = _ok("✔") if rc == 0 else _err("✘")
    status = _ok(_t("done")) if rc == 0 else _err(_t("failed"))
    print("  {} {} {}".format(sym, label, status), flush=True)

    return subprocess.CompletedProcess(
        args=command, returncode=rc, stdout=None, stderr=None
    )


# Any terminal control sequence a child process may print (colors, cursor
# moves, OSC titles): stripped before showing its output as a status hint.
_CHILD_CTRL_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")


def _fmt_elapsed(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return "{}s".format(seconds)
    return "{}m {:02d}s".format(seconds // 60, seconds % 60)


def run_command_progress(
    command: str, os_name: str, label: str
) -> subprocess.CompletedProcess:
    """Run *command* with an animated status line that never freezes.

    A reader thread drains the child's stdout+stderr in raw chunks (so
    ``\r``-only progress updates count, not just full lines), while the main
    thread redraws the status line ~11 times a second regardless of output:
    spinner, label, elapsed time and the latest output line, or a progress bar
    when the output reports percentages. Silent phases (downloads, builds) no
    longer look like a hang. The last lines of output are printed on failure.

    Returns a ``CompletedProcess`` with returncode; stdout/stderr are None
    (consumed internally to drive the progress display).
    """
    if os_name == "windows":
        cmd = [
            _PS_EXE,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_WIN_NO_WINDOW,
        )
    else:
        process = subprocess.Popen(
            command,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    percent_re = re.compile(r"(\d{1,3})%")
    last_lines: deque = deque(maxlen=20)
    state = {"percent": None, "line": ""}

    def _handle(raw: bytes) -> None:
        text = _CHILD_CTRL_RE.sub("", raw.decode("utf-8", errors="replace")).strip()
        if not text:
            return
        last_lines.append(text)
        state["line"] = text
        matches = percent_re.findall(text)
        if matches:
            current = int(matches[-1])
            if 0 <= current <= 100:
                state["percent"] = max(state["percent"] or 0, min(current, 99))

    def _reader() -> None:
        stream = process.stdout
        if stream is None:
            return
        fd = stream.fileno()
        pending = b""
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            pending += chunk
            pieces = re.split(rb"[\r\n]", pending)
            pending = pieces.pop()
            for piece in pieces:
                _handle(piece)
        if pending:
            _handle(pending)

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    started = time.time()
    width = max(20, _term_width() - 1)

    def _draw(frame_idx: int) -> None:
        elapsed = _dim(_fmt_elapsed(time.time() - started))
        frame = _spin_frame(frame_idx) if _USE_COLOR else "[{}]".format(
            _SPINNER[frame_idx % len(_SPINNER)]
        )
        if state["percent"] is not None:
            line = _render_bar(label, state["percent"], spinner=frame).lstrip("\r")
            line = "{}  {}".format(line, elapsed)
        else:
            line = "  {} {}  {}".format(frame, _muted(label + "…"), elapsed)
            if state["line"]:
                line += "  {} {}".format(_border("·"), _dim(state["line"]))
        line = _truncate(line, width)
        if _USE_COLOR:
            print("\r" + line + "\033[K", end="", flush=True)
        else:
            print("\r" + _ljust(line, width), end="", flush=True)

    def _clear_line() -> None:
        if _USE_COLOR:
            print("\r\033[K", end="", flush=True)
        else:
            print("\r" + " " * width + "\r", end="", flush=True)

    i = 0
    exited_at: Optional[float] = None
    try:
        while reader.is_alive():
            _draw(i)
            i += 1
            reader.join(0.09)
            # A background process the command spawned may keep the pipe open
            # after the command itself exits: do not wait for it forever.
            if process.poll() is not None:
                exited_at = exited_at or time.time()
                if time.time() - exited_at > 2.0:
                    break
        rc = process.wait()
    except KeyboardInterrupt:
        _clear_line()
        _kill_process_tree(process)
        raise

    _clear_line()
    elapsed = _dim("({})".format(_fmt_elapsed(time.time() - started)))
    if state["percent"] is not None and rc == 0:
        print("{}  {}".format(_render_bar(label, 100).lstrip("\r"), elapsed), flush=True)
    else:
        sym = _ok("✔") if rc == 0 else _err("✘")
        status = _ok(_t("done")) if rc == 0 else _err(_t("failed"))
        print("  {} {} {}  {}".format(sym, label, status, elapsed), flush=True)

    if rc != 0 and last_lines:
        print("\n  {}".format(_warn(_t("last_output_lines"))))
        for ln in list(last_lines)[-8:]:
            print("    {}".format(_dim(ln)))

    return subprocess.CompletedProcess(
        args=command, returncode=rc, stdout=None, stderr=None
    )


# ─── Path / Shell Helpers ─────────────────────────────────────────────────────


def first_command_token(command: str) -> Optional[str]:
    """Return the first whitespace-delimited token of *command* (the binary name)."""
    try:
        parts = shlex.split(command)
    except Exception:
        return None
    return parts[0].strip() if parts else None


def command_needs_linux_root(command: str) -> bool:
    """Match by first token only — avoids false positives from path substrings."""
    ROOT_CMDS = {"apt-get", "apt", "dnf", "yum", "pacman", "zypper"}
    token = first_command_token(command)
    return token is not None and token.lower() in ROOT_CMDS


def with_linux_elevation(
    command: str, os_name: str, force: bool = False
) -> Optional[str]:
    if os_name != "linux":
        return command
    if not force and not command_needs_linux_root(command):
        return command
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return command
    if command.lstrip().startswith("sudo "):
        return command
    if not which("sudo"):
        return None
    return "sudo sh -c {}".format(shlex.quote(command))


_PROFILE_SOURCE = (
    "source ~/.profile >/dev/null 2>&1; "
    "source ~/.bashrc >/dev/null 2>&1; "
    "source ~/.zshrc >/dev/null 2>&1; "
)


def command_in_profile_shell(command: str, os_name: str) -> str:
    """Wrap *command* so it runs inside a login bash shell on Linux/macOS.

    Sources ~/.profile, ~/.bashrc and ~/.zshrc before running the command,
    making binaries installed to profile-sourced directories (e.g. ~/.local/bin)
    visible even when they are not in the current process PATH.
    On Windows (or when bash is unavailable) returns *command* unchanged.
    """
    if os_name not in ("linux", "macos") or not which("bash"):
        return command
    return "bash -lc {}".format(shlex.quote(_PROFILE_SOURCE + command))


# A login shell that sources the RC files costs 100 ms to several seconds
# (nvm, conda, oh-my-zsh…). Results are cached and probed in one batch: the
# first lookup checks every registered binary with a single shell, so a full
# scan or table render pays for one shell instead of one per missing tool.
_PROFILE_BIN_CACHE: Dict[str, bool] = {}
_PROFILE_BIN_KNOWN: set = set()
_PROFILE_BIN_LOCK = threading.Lock()


def register_profile_binaries(binaries) -> None:
    """Declare binaries to include in the next batched login-shell lookup."""
    with _PROFILE_BIN_LOCK:
        _PROFILE_BIN_KNOWN.update(b for b in binaries if b)


def invalidate_profile_cache() -> None:
    """Forget cached login-shell lookups (call after anything that may change PATH)."""
    with _PROFILE_BIN_LOCK:
        _PROFILE_BIN_CACHE.clear()


def _probe_profile_binaries(binaries: List[str], os_name: str) -> set:
    """Return the subset of *binaries* reachable in one login bash shell."""
    loop = 'for b in {}; do command -v "$b" >/dev/null 2>&1 && printf "%s\\n" "$b"; done'.format(
        " ".join(shlex.quote(b) for b in binaries)
    )
    check_cmd = "bash -lc {}".format(shlex.quote(_PROFILE_SOURCE + loop))
    try:
        result = run_command(check_cmd, os_name, show_command=False, timeout=15)
    except Exception:
        return set()
    # RC files may print noise (login banners, ~/.bash_profile output): only
    # lines that exactly match a requested name count.
    wanted = set(binaries)
    return {ln.strip() for ln in (result.stdout or "").splitlines() if ln.strip() in wanted}


def binary_available_in_profile_shell(binary: str, os_name: str) -> bool:
    """Return True if *binary* is reachable inside a login bash shell.

    Used on Linux/macOS to detect tools installed to profile-sourced paths
    (e.g. ~/.local/bin) that are not visible in the current process PATH.
    Always returns False on Windows.
    """
    if not binary or os_name not in ("linux", "macos") or not which("bash"):
        return False
    with _PROFILE_BIN_LOCK:
        if binary in _PROFILE_BIN_CACHE:
            return _PROFILE_BIN_CACHE[binary]
        batch = sorted(({binary} | _PROFILE_BIN_KNOWN) - set(_PROFILE_BIN_CACHE))
    # Probe outside the lock: a login shell can take seconds, and the version
    # scan runs many tools in parallel.
    found = _probe_profile_binaries(batch, os_name)
    with _PROFILE_BIN_LOCK:
        for b in batch:
            if b not in _PROFILE_BIN_CACHE:
                _PROFILE_BIN_CACHE[b] = b in found
        if binary not in _PROFILE_BIN_CACHE:
            _PROFILE_BIN_CACHE[binary] = binary in found
        return _PROFILE_BIN_CACHE[binary]


def bootstrap_user_bin_path(os_name: str) -> List[str]:
    """Prepend user-local bin directories to PATH for the current process.

    Adds ``~/.local/bin`` and ``~/.npm-global/bin`` to PATH when they exist
    but are missing from the environment (common on fresh Linux/macOS setups).
    Returns the list of directories that were actually added.
    No-op on Windows.
    """
    if os_name not in ("linux", "macos"):
        return []
    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    existing = set(path_parts)
    candidates = [Path.home() / ".local" / "bin", Path.home() / ".npm-global" / "bin"]
    added: List[str] = []
    for candidate in candidates:
        c_str = str(candidate)
        if candidate.is_dir() and c_str not in existing:
            path_parts.insert(0, c_str)
            existing.add(c_str)
            added.append(c_str)
    if added:
        os.environ["PATH"] = os.pathsep.join(path_parts)
    return added


def _ensure_path_line(file_path: Path, export_line: str) -> bool:
    """Append *export_line* to *file_path* if it is not already present.

    Returns True when the line was added, False when it was already there.
    Creates the file if it does not exist.
    """
    # Bytes and append only: the user's file may not be valid UTF-8.
    line = export_line.encode("utf-8")
    existing = file_path.read_bytes() if file_path.exists() else b""
    if line in existing:
        return False
    lead = b"\n" if existing and not existing.endswith(b"\n") else b""
    with open(str(file_path), "ab") as fh:
        fh.write(lead + line + b"\n")
    return True


def refresh_windows_path_from_registry() -> bool:
    """
    Re-read PATH from the Windows registry (HKCU\\Environment and
    HKLM\\...\\Session Manager\\Environment) and update os.environ["PATH"].
    After winget/installer runs, the registry reflects the new bin directories
    but the running Python process still holds the PATH snapshot from startup —
    so shutil.which() and any subprocess it spawns can't see the new binaries
    until the user reopens the shell. This fixes that for the current process.
    """
    if sys.platform != "win32":
        return False
    try:
        import winreg
    except ImportError:
        return False

    def _read(root, subkey: str) -> str:
        try:
            with winreg.OpenKey(root, subkey) as k:
                val, _ = winreg.QueryValueEx(k, "Path")
                return val or ""
        except OSError:
            return ""

    machine = _read(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
    )
    user = _read(winreg.HKEY_CURRENT_USER, r"Environment")

    parts = [p for p in (machine, user) if p]
    if not parts:
        return False
    merged = os.path.expandvars(";".join(parts))

    # Merge instead of replace: session-only entries (e.g. Git injected by
    # _add_git_to_path, dirs inherited from the parent shell) are not in the
    # registry and would be silently lost. Keep them prepended so they retain
    # the precedence they were given when added.
    def _norm(p: str) -> str:
        return p.lower().rstrip("\\")

    merged_set = {_norm(p) for p in merged.split(os.pathsep) if p}
    current = os.environ.get("PATH", "")
    session_only = [
        p for p in current.split(os.pathsep) if p and _norm(p) not in merged_set
    ]
    new_path = os.pathsep.join(session_only + [merged]) if session_only else merged

    if new_path == current:
        return False
    os.environ["PATH"] = new_path
    return True


def persist_user_bin_path(os_name: str) -> List[str]:
    """Write PATH export lines for user-local bin directories to shell RC files.

    Ensures ``~/.local/bin`` and ``~/.npm-global/bin`` are exported in
    ``~/.profile``, ``~/.bashrc`` and ``~/.zshrc`` so they survive new
    terminal sessions.  Returns the list of paths that were newly persisted.
    No-op on Windows.
    """
    if os_name not in ("linux", "macos"):
        return []
    persisted: List[str] = []
    entries = [
        ("$HOME/.local/bin", Path.home() / ".local" / "bin"),
        ("$HOME/.npm-global/bin", Path.home() / ".npm-global" / "bin"),
    ]
    rc_files = [
        Path.home() / ".profile",
        Path.home() / ".bashrc",
        Path.home() / ".zshrc",
    ]
    for shell_path, real_path in entries:
        if not real_path.exists():
            continue
        export_line = 'export PATH="{}:$PATH"'.format(shell_path)
        changed_any = False
        for rc in rc_files:
            try:
                changed_any = _ensure_path_line(rc, export_line) or changed_any
            except Exception:
                continue
        if changed_any:
            persisted.append(shell_path)
    return persisted


# ─── Config Resolver ──────────────────────────────────────────────────────────


def resolve_command(block, os_name: str, linux_family: Optional[str]) -> Optional[str]:
    """Resolve an install/upgrade/uninstall command for the current platform.

    *block* may be:
    - A plain string → returned as-is.
    - A dict with keys ``"all"``, ``"windows"``, ``"macos"``, ``"linux"`` →
      the value matching *os_name* is returned, falling back to ``"all"``.
    - A dict whose ``"linux"`` value is itself a dict keyed by distro family
      (``"debian"``, ``"fedora"``, ``"arch"``, ``"default"``, etc.) →
      the entry for *linux_family* is returned, falling back to ``"default"``.

    Returns ``None`` when no matching command is found.
    """
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return None

    if os_name == "linux" and "linux" in block:
        linux_block = block["linux"]
        if isinstance(linux_block, str):
            return linux_block
        if isinstance(linux_block, dict):
            alias_map = {
                "debian": ["debian", "apt"],
                "fedora": ["fedora", "rpm", "dnf", "yum"],
                "arch": ["arch", "pacman"],
            }
            keys = alias_map.get(
                linux_family or "", [linux_family] if linux_family else []
            )
            for key in keys:
                cmd = linux_block.get(key)
                if cmd:
                    return cmd
            return linux_block.get("default") or None

    return block.get(os_name) or block.get("all") or None


# ─── Version Detection ────────────────────────────────────────────────────────


# Anything a shell would interpret: such commands always go through the shell.
_SHELL_META_RE = re.compile(r"""[|&;<>()$`\\"'*?\[\]{}~%!^#\n]""")


def _direct_argv(command: str, os_name: str) -> Optional[List[str]]:
    """Return an argv to run *command* without a shell, or None if it needs one.

    Only plain ``binary arg…`` commands whose binary resolves to a native
    executable qualify. On Windows that means ``.exe``/``.com``; npm shims
    (``.cmd``/``.ps1``) and everything else keep running through PowerShell.
    Skipping the shell saves a PowerShell start-up (~300–500 ms) per probe.
    """
    if _SHELL_META_RE.search(command):
        return None
    parts = command.split()
    if not parts:
        return None
    path = which(parts[0])
    if not path:
        return None
    if os_name == "windows" and Path(path).suffix.lower() not in (".exe", ".com"):
        target = _npm_shim_argv(path)
        return target + parts[1:] if target else None
    return [path] + parts[1:]


# What npm's generated .cmd shims run, and the CLI script inside npm.cmd itself.
_NPM_SHIM_RE = re.compile(r'"%dp0%\\([^"%]+)"\s+%\*')
_NPM_CLI_RE = re.compile(r'"NPM_CLI_JS=%~dp0\\([^"%]+)"')


def _npm_shim_argv(path: str) -> Optional[List[str]]:
    """Return the argv behind an npm ``.cmd`` shim, or None when it is not one."""
    if Path(path).suffix.lower() != ".cmd":
        return None
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = _NPM_SHIM_RE.search(text) or _NPM_CLI_RE.search(text)
    if not m:
        return None
    folder = Path(path).parent
    target = folder / m.group(1)
    if not target.is_file():
        return None
    if target.suffix.lower() == ".exe":
        return [str(target)]
    if target.suffix.lower() not in (".js", ".mjs", ".cjs"):
        return None
    local_node = folder / "node.exe"
    node = str(local_node) if local_node.is_file() else which("node")
    if not node or Path(node).suffix.lower() != ".exe":
        return None
    return [node, str(target)]


def _probe_version(
    probe: str, os_name: str, use_profile: bool = False, timeout: float = 4
) -> Optional[str]:
    """Run *probe* and return the first line of its output, or None on failure.

    When *use_profile* is True the command is wrapped in a login shell so
    profile-sourced directories are on PATH.
    """
    argv = None if use_profile else _direct_argv(probe, os_name)
    try:
        if argv:
            result = _run_captured(argv, timeout)
        else:
            cmd = command_in_profile_shell(probe, os_name) if use_profile else probe
            result = run_command(cmd, os_name, show_command=False, timeout=timeout)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    text = out if out else err
    return text.splitlines()[0].strip() if text else _t("installed")


def _detected_by_path(tool_block: Dict, os_name: str) -> bool:
    """True when one of the block's ``detect_paths`` for this OS exists.

    For apps that put no binary on PATH (macOS bundles, Windows GUI installs).
    """
    paths = (tool_block.get("detect_paths") or {}).get(os_name) or []
    return any(os.path.exists(os.path.expandvars(os.path.expanduser(p))) for p in paths)


def detect_tool_version(
    tool_name: str, tool_block: Dict, os_name: str
) -> Optional[str]:
    """Return a version string for *tool_name*, or None if not installed."""
    version = _detect_version_by_command(tool_block, os_name)
    if version is None and _detected_by_path(tool_block, os_name):
        return _t("installed")
    return version


def _version_command(tool_block: Dict, os_name: str) -> Optional[str]:
    """The ``version_cmd`` for this OS (a string or a dict with OS keys)."""
    raw = tool_block.get("version_cmd")
    if isinstance(raw, dict):
        return raw.get(os_name) or raw.get("all")
    return raw or None


# A PowerShell start-up alone may take several seconds on a busy machine, so
# the probes of one tool share this budget instead of getting 4 s each.
_PROBE_BUDGET = 12.0


def _detect_version_by_command(tool_block: Dict, os_name: str) -> Optional[str]:
    """Detect a tool through its commands (see detect_tool_version).

    Detection strategy (in order):
    1. If ``version_cmd`` is set: run it, optionally filter with
       ``version_regex``, and return the result.  Falls back to PATH check.
    2. If ``skip_version_probe`` is set: only check PATH/profile presence
       (avoids accidentally launching GUI apps).
    3. Otherwise: try ``--version``, ``-v``, and ``version`` sub-commands.
       - First checks PATH (fast).
       - Then checks a login-shell profile on Linux/macOS (slower, only when
         the binary is confirmed reachable there).
    """
    run_cmd = tool_block.get("run")
    if not run_cmd:
        return None

    # If a safe alternative command is provided, use it to get the version
    # without risking launching a GUI app (e.g. a specific CLI binary on Windows).
    # version_cmd can be a string or a dict with OS-specific keys (windows/macos/linux/all).
    version_cmd_raw = tool_block.get("version_cmd")
    version_regex = tool_block.get("version_regex")
    if version_cmd_raw:
        version_cmd = _version_command(tool_block, os_name)
        version_token = first_command_token(version_cmd or "")
        token = first_command_token(run_cmd)
        if token and version_token != token and which(token) and not which(version_token or ""):
            # Renamed app, older install: only the previous command exists.
            version_cmd, version_token = "{} --version".format(run_cmd), token
        # No shell (and its start-up cost) for a binary that is not on PATH.
        if version_cmd and which(version_token or ""):
            raw = _probe_version(version_cmd, os_name, timeout=_PROBE_BUDGET)
            if raw and version_regex:
                m = re.search(version_regex, raw)
                if m:
                    return m.group(1)
            if raw:
                return raw
        # Fallback: check PATH presence only
        if version_token and which(version_token):
            return _t("installed")
        if token and (which(token) or binary_available_in_profile_shell(token, os_name)):
            return _t("installed")
        return None

    # Some GUI apps don't provide a safe CLI version command and may launch
    # the desktop window when probed. For these tools, only check PATH presence.
    if tool_block.get("skip_version_probe"):
        token = first_command_token(run_cmd)
        if token and (
            which(token) or binary_available_in_profile_shell(token, os_name)
        ):
            return _t("installed")
        return None

    probes = [
        "{} --version".format(run_cmd),
        "{} -v".format(run_cmd),
        "{} version".format(run_cmd),
    ]

    # Fast rejection: a shutil.which() call is microseconds; a probe via
    # PowerShell on Windows is ~300–500 ms. Skip all probes when the binary
    # is not even on PATH — saves ~3 doomed subprocesses per missing tool.
    token = first_command_token(run_cmd)
    in_path = bool(token and which(token))

    if in_path:
        deadline = time.time() + _PROBE_BUDGET
        for probe in probes:
            left = deadline - time.time()
            if left <= 0:
                break
            direct = _direct_argv(probe, os_name) is not None
            v = _probe_version(probe, os_name, timeout=min(left, 8 if direct else 10))
            if v:
                return v

    # Linux/macOS: tool may be installed via a profile RC (e.g. ~/.local/bin
    # sourced from .profile) and not visible in the current PATH. Only pay
    # the cost of a login-shell probe when a profile check confirms the
    # binary is reachable there.
    if (
        os_name in ("linux", "macos")
        and token
        and which("bash")
        and binary_available_in_profile_shell(token, os_name)
    ):
        for probe in probes:
            v = _probe_version(probe, os_name, use_profile=True)
            if v:
                return v
        return _t("installed")

    # GUI apps that are on PATH but don't respond to --version/-v/version.
    if in_path:
        return _t("installed")

    return None


def tool_access_state(tool_block: Dict, os_name: str) -> str:
    """Return how the tool binary is currently accessible.

    Returns:
        ``"current"``  — binary is on the current process PATH.
        ``"profile"``  — binary is only reachable inside a login shell.
        ``"missing"``  — binary not found anywhere.
        ``"unknown"``  — tool block has no ``"run"`` field.
    """
    run_cmd = tool_block.get("run")
    if not run_cmd:
        return "unknown"
    token = first_command_token(run_cmd)
    if not token:
        return "unknown"
    version_token = first_command_token(_version_command(tool_block, os_name) or "")
    if which(token) or (version_token and which(version_token)):
        return "current"
    if _detected_by_path(tool_block, os_name):
        return "current"
    if binary_available_in_profile_shell(token, os_name):
        return "profile"
    return "missing"


# ─── Node.js Version Check ────────────────────────────────────────────────────

# Minimum Node.js major version required by modern CLI tools. Several declare
# engines >=22 (claude, qwen, pi); 24 is the oldest LTS line in active use and
# every configured Node installer (winget LTS, n lts, n-install 24) meets it.
_NODE_MIN_MAJOR = 24


def _node_major_version(os_name: str) -> Optional[int]:
    """Return the current Node.js major version, or None if undetectable."""
    try:
        r = run_command("node --version", os_name, show_command=False, timeout=8)
        if r.returncode != 0:
            return None
        m = re.search(r"v?(\d+)", (r.stdout or "").strip())
        return int(m.group(1)) if m else None
    except Exception:
        return None


# Full path to n: sudo's secure_path does not include the user's npm prefix.
_N_LTS = 'npm install -g n && sudo "$(npm prefix -g)/bin/n" lts'


def _node_upgrade_cmd(os_name: str, linux_family: Optional[str]) -> Optional[str]:
    """Return the command to upgrade Node.js to LTS for the current platform."""
    if os_name == "linux":
        family = linux_family or ""
        if family in ("debian",):
            # apt path: install via n (cross-distro, works on any Debian/Ubuntu)
            return _N_LTS
        if family in ("fedora",):
            return _N_LTS
        if family in ("arch",):
            return "sudo pacman -Sy --noconfirm nodejs npm"
        # Unknown distro: fallback to n
        return _N_LTS
    if os_name == "macos":
        return _N_LTS
    if os_name == "windows":
        return "winget install -e --id OpenJS.NodeJS.LTS"
    return None


def check_node_version_for_npm(os_name: str, linux_family: Optional[str]) -> bool:
    """
    Check Node.js version. If too old, offer to upgrade automatically.
    Returns True when the version is acceptable (or was successfully upgraded).
    """
    major = _node_major_version(os_name)
    if major is None:
        # A failed probe is not proof that Node is new enough.
        major = _node_major_version(os_name)
    if major is None:
        print("  {} {}".format(_warn("⚠"), _t("node_version_unknown")))
        return ask_yes_no(_t("continue_anyway"), default_yes=False)
    if major >= _NODE_MIN_MAJOR:
        return True

    print(
        "  {} {}".format(
            _warn("⚠"), _t("node_old_version", _warn("v" + str(major)), _NODE_MIN_MAJOR)
        )
    )
    print(
        "  {}   {}".format(
            _dim(" "), _t("node_old_hint")
        )
    )

    upgrade_cmd = _node_upgrade_cmd(os_name, linux_family)

    if upgrade_cmd and ask_yes_no(
        _t("upgrade_node_now"), default_yes=True
    ):
        print()
        # "npm install -g n" needs a writable prefix (no-op on Windows).
        ensure_npm_user_prefix(os_name)
        result = run_install_command(upgrade_cmd, os_name, _t("updating_node"))
        if result.returncode != 0:
            print("  {} {}".format(_err("✘"), _t("node_upgrade_failed")))
            print("  {} {}".format(_dim("↳"), _t("try_manually_cmd", _info(upgrade_cmd))))
            return False

        # Re-check version with fresh lookup (n installs to /usr/local/bin)
        new_major = _node_major_version(os_name)
        if new_major and new_major >= _NODE_MIN_MAJOR:
            print("  {} {}".format(_ok("✔"), _t("node_updated", new_major)))
            return True

        # n may have updated the binary but the current PATH still points to the
        # old one; try a login-shell probe before giving up.
        try:
            r = run_command(
                command_in_profile_shell("node --version", os_name),
                os_name,
                show_command=False,
                timeout=10,
            )
            m = re.search(r"v?(\d+)", (r.stdout or "").strip())
            if m and int(m.group(1)) >= _NODE_MIN_MAJOR:
                print(
                    "  {} {}".format(
                        _ok("✔"), _t("node_updated_reload", _info("exec $SHELL -l"))
                    )
                )
                return True
        except Exception:
            pass

        print(
            "  {} {}".format(
                _warn("⚠"), _t("node_updated_not_detected")
            )
        )
        print(
            "  {} {}".format(_dim("↳"), _t("run_cmd_and_retry", _info("exec $SHELL -l")))
        )
        return False

    # User declined upgrade — ask whether to proceed anyway
    return ask_yes_no(_t("continue_anyway"), default_yes=False)


# ─── Git Dependency (Windows) ─────────────────────────────────────────────────


def _git_available() -> bool:
    """Return True if git is accessible in the current PATH."""
    return bool(which("git"))


def _add_git_to_path() -> bool:
    """Try to find Git in standard Windows install paths and add to PATH."""
    candidates = [
        Path(r"C:\Program Files\Git\bin"),
        Path(r"C:\Program Files (x86)\Git\bin"),
    ]
    for candidate in candidates:
        if (candidate / "git.exe").exists():
            os.environ["PATH"] = str(candidate) + os.pathsep + os.environ.get("PATH", "")
            return True
    return False


def _set_git_bash_env() -> None:
    """Set CLAUDE_CODE_GIT_BASH_PATH if not already defined."""
    if os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"):
        return
    bash = which("bash")
    if bash:
        os.environ["CLAUDE_CODE_GIT_BASH_PATH"] = bash
        return
    fallback = Path(r"C:\Program Files\Git\bin\bash.exe")
    if fallback.exists():
        os.environ["CLAUDE_CODE_GIT_BASH_PATH"] = str(fallback)


def ensure_git_for_tool(tool_name: str, os_name: str) -> bool:
    """
    Ensure Git is available on Windows for tools that require it (needs_git).
    Attempts to locate Git in standard paths, then offers to install via winget.
    Returns True when Git is ready, False if installation failed / was declined.
    """
    if os_name != "windows":
        return True

    # Already in PATH?
    if _git_available():
        _set_git_bash_env()
        return True

    # Try standard install paths
    if _add_git_to_path():
        _set_git_bash_env()
        return True

    # Git not found anywhere — inform user
    print(
        "\n  {} {}".format(
            _warn("⚠"), _t("git_not_found", _bold(tool_name))
        )
    )

    if not ask_yes_no(_t("git_install_prompt"), default_yes=True):
        print("  {} {}".format(_err("✘"), _t("git_required_skip", _bold(tool_name))))
        return False

    # Check winget
    if not which("winget"):
        print("  {} {}".format(_err("✘"), _t("git_winget_missing")))
        return False

    # Install via winget
    result = run_install_command(
        "winget install -e --id Git.Git", os_name, _t("git_installing")
    )
    if result.returncode != 0:
        print("  {} {}".format(_err("✘"), _t("git_install_failed")))
        print("  {} {}".format(_dim("↳"), _t("git_install_manual")))
        return False

    # Refresh PATH from registry so we can see git immediately
    refresh_windows_path_from_registry()

    # Also try standard paths in case registry refresh didn't cover it
    if not _git_available():
        _add_git_to_path()

    if _git_available():
        _set_git_bash_env()
        print("  {} {}".format(_ok("✔"), _t("git_installed_ok")))
        return True

    print("  {} {}".format(_err("✘"), _t("git_install_failed")))
    print("  {} {}".format(_dim("↳"), _t("git_install_manual")))
    return False


# ─── Windows PATH Entry Helper ────────────────────────────────────────────────


def _ensure_path_entry(directory: str, os_name: str) -> bool:
    """
    Ensure *directory* is in the Windows user PATH — fully automatic, no
    prompts.  Adds to HKCU registry, broadcasts WM_SETTINGCHANGE, and
    updates the current session PATH.

    Returns True when the directory is (or was already) in the PATH.
    """
    if os_name != "windows":
        return True

    expanded = os.path.expandvars(os.path.expanduser(directory))
    expanded_lower = expanded.lower().rstrip("\\")

    # Already in the current session?
    current_parts = [p.lower().rstrip("\\") for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if expanded_lower in current_parts:
        return True

    # Read the user PATH from the registry
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Environment", 0,
            winreg.KEY_READ | winreg.KEY_WRITE,
        ) as key:
            try:
                reg_value, reg_type = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                reg_value, reg_type = "", winreg.REG_EXPAND_SZ

            reg_parts = [
                os.path.expandvars(p).lower().rstrip("\\")
                for p in reg_value.split(";")
                if p.strip()
            ]

            if expanded_lower not in reg_parts:
                # Append to the registry value
                new_value = (reg_value.rstrip(";") + ";" + expanded) if reg_value.strip() else expanded
                winreg.SetValueEx(key, "Path", 0, reg_type, new_value)

        # Broadcast WM_SETTINGCHANGE so Explorer / new terminals see it
        try:
            import ctypes
            HWND_BROADCAST = 0xFFFF
            WM_SETTINGCHANGE = 0x001A
            SMTO_ABORTIFHUNG = 0x0002
            ctypes.windll.user32.SendMessageTimeoutW(
                HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                "Environment", SMTO_ABORTIFHUNG, 5000, ctypes.byref(ctypes.c_ulong(0)),
            )
        except Exception:
            pass  # Non-critical — user can restart terminal manually

        # Update the current session
        os.environ["PATH"] = expanded + os.pathsep + os.environ.get("PATH", "")
        print("  {} {}".format(_ok("✔"), _t("path_added_ok", _bold(expanded))))
        return True

    except Exception:
        print("  {} {}".format(_err("✘"), _t("path_add_failed")))
        print("  {} {}".format(_dim("↳"), _t("path_manual_hint")))
        return False


# ─── npm Prefix Helper ────────────────────────────────────────────────────────


def _is_npm_global_cmd(command: str) -> bool:
    """Return True if the command is an npm/npx global install."""
    parts = command.lower().split()
    if not parts or parts[0] not in ("npm", "npx"):
        return False
    return "-g" in parts or "--global" in parts


def ensure_npm_user_prefix(os_name: str) -> bool:
    """
    Guarantee that npm's global prefix is a directory writable by the current
    user.  If the current prefix is root-owned, we redirect it to
    ~/.npm-global and update PATH immediately.

    Returns True when the environment is ready for npm global installs.
    """
    if os_name == "windows" or not which("npm"):
        return True

    try:
        r = run_command("npm config get prefix", os_name, show_command=False, timeout=8)
        if r.returncode != 0:
            return True  # Can't tell — let npm fail naturally
        prefix = (r.stdout or "").strip()
        if not prefix:
            return True

        prefix_path = Path(prefix)
        if prefix_path.exists() and os.access(str(prefix_path), os.W_OK):
            return True  # Already writable — nothing to do

        # Prefix is not user-writable: redirect to ~/.npm-global
        npm_global = Path.home() / ".npm-global"
        npm_global.mkdir(parents=True, exist_ok=True)

        r2 = run_command(
            "npm config set prefix {}".format(shlex.quote(str(npm_global))),
            os_name,
            show_command=False,
            timeout=8,
        )
        if r2.returncode != 0:
            return False

        # Inject bin dir into current session PATH
        bin_dir = str(npm_global / "bin")
        current = os.environ.get("PATH", "")
        parts = [p for p in current.split(os.pathsep) if p]
        if bin_dir not in parts:
            os.environ["PATH"] = bin_dir + os.pathsep + current

        print(
            "  {} {}".format(
                _info("ℹ"),
                _t("npm_prefix_redirect", _dim(str(npm_global))),
            )
        )
        return True
    except Exception:
        return False


def _repair_missing_binary_path(
    action_cmd: str,
    run_bin: str,
    os_name: str,
) -> bool:
    """Try to repair PATH when an install succeeded but binary is missing.

    Currently targets npm global installs by deriving the global prefix and
    ensuring the matching bin directory is available in the current process
    PATH. On Windows it also persists the entry to the user PATH.
    """
    if not _is_npm_global_cmd(action_cmd):
        return False

    npm = which("npm")
    if not npm:
        return False

    try:
        probe = run_command("npm config get prefix", os_name, show_command=False, timeout=8)
    except Exception:
        return False
    if probe.returncode != 0:
        return False

    prefix = (probe.stdout or "").strip()
    if not prefix:
        return False

    if os_name == "windows":
        bin_dir = str(Path(prefix))
        if not Path(bin_dir).exists():
            return False
        if not _ensure_path_entry(bin_dir, os_name):
            return False
        refresh_windows_path_from_registry()
    else:
        bin_dir = str(Path(prefix) / "bin")
        if not Path(bin_dir).exists():
            return False
        path_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        if bin_dir not in path_parts:
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
        persist_user_bin_path(os_name)

    return which(run_bin) is not None


# ─── Parallel Version Scan ────────────────────────────────────────────────────

VersionMap = Dict[str, Optional[str]]


def scan_all_versions(
    tools: Dict,
    os_name: str,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> VersionMap:
    """Detect all tool versions concurrently.

    If ``on_progress`` is provided, it is called from the main thread as each
    future completes with ``(done, total)`` so the caller can render a
    progress bar.
    """

    def _detect(name: str, block: Dict) -> Tuple[str, Optional[str]]:
        return name, detect_tool_version(name, block, os_name)

    # A scan must reflect the current machine state, not earlier lookups.
    invalidate_profile_cache()
    results: VersionMap = {}
    total = len(tools)
    workers = min(16, max(1, total))
    if on_progress:
        on_progress(0, total)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_detect, n, b): n for n, b in tools.items()}
        done = 0
        for fut in as_completed(futures):
            name, ver = fut.result()
            results[name] = ver
            done += 1
            if on_progress:
                on_progress(done, total)
    return results


# ─── Latest Version Lookup ────────────────────────────────────────────────────

LatestMap = Dict[str, Optional[str]]

_LATEST_HTTP_TIMEOUT = 6
# Two worker waves (23 tools, pool of 16) plus a little slack.
_LATEST_JOIN_TIMEOUT = _LATEST_HTTP_TIMEOUT * 3 + 4
_VERSION_NUM_RE = re.compile(r"\d+(?:\.\d+)+")


def _strip_pkg_version(spec: str) -> str:
    """Strip a version/tag suffix from an npm/bun package spec."""
    spec = spec.strip()
    if not spec:
        return spec
    # Scoped package: @scope/name@version -> @scope/name
    if spec.startswith("@"):
        at = spec.rfind("@")
        if at > 0:
            return spec[:at]
        return spec
    # Unscoped package: name@version -> name
    return spec.split("@", 1)[0]


_HTTP_MAX_BYTES = 2 * 1024 * 1024


def _http_get(url: str, max_bytes: Optional[int] = None) -> str:
    """GET *url* as text; with *max_bytes*, fetch only the start of the body."""
    headers = {"User-Agent": "RivetRook", "Accept": "application/json"}
    limit = max_bytes if max_bytes else _HTTP_MAX_BYTES
    if max_bytes:
        headers["Range"] = "bytes=0-{}".format(max_bytes - 1)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=_LATEST_HTTP_TIMEOUT) as resp:
        # Servers that ignore Range send the whole body: cap the read anyway.
        data = resp.read(limit + 1)
    if len(data) > limit:
        data = data[:limit]
        if not max_bytes:
            raise ValueError("response too large")
    return data.decode("utf-8", errors="replace")


def latest_version_source(
    tool_block: Dict, os_name: str, linux_family: Optional[str]
) -> Optional[Dict]:
    """Return the registry used to look up the newest release of a tool.

    An explicit ``latest`` block in config wins (``npm``, ``pypi``,
    ``brew_cask``, ``brew_formula``, ``github`` or ``url`` + ``regex``).
    Otherwise the source is inferred from the platform install command for
    npm, bun and Homebrew installs.
    """
    explicit = tool_block.get("latest")
    if isinstance(explicit, dict) and explicit:
        return explicit

    install = resolve_command(tool_block.get("install"), os_name, linux_family)
    if not install:
        return None
    m = re.search(
        r"\b(?:npm\s+(?:install|i)|bun\s+add)\s+(?:-g|--global)\s+([^\s;&|]+)", install
    )
    if m:
        return {"npm": _strip_pkg_version(m.group(1))}
    m = re.search(r"\bbrew\s+install\s+--cask\s+([^\s;&|]+)", install)
    if m:
        return {"brew_cask": m.group(1)}
    m = re.search(r"\bbrew\s+install\s+([^\s;&|-][^\s;&|]*)", install)
    if m:
        return {"brew_formula": m.group(1)}
    return None


def fetch_latest_version(source: Dict) -> Optional[str]:
    """Query the registry described by *source*; None on any failure."""
    try:
        if source.get("npm"):
            data = json.loads(
                _http_get("https://registry.npmjs.org/{}/latest".format(source["npm"]))
            )
            raw = data.get("version")
        elif source.get("pypi"):
            # info.version sits at the start of the PyPI document; the full
            # release history is unused and can be hundreds of kilobytes.
            raw_text = _http_get(
                "https://pypi.org/pypi/{}/json".format(source["pypi"]),
                max_bytes=65536,
            )
            m = re.search(
                r'"info"\s*:\s*\{.*?"version"\s*:\s*"([^"]+)"', raw_text, re.S
            )
            raw = m.group(1) if m else None
            if raw is None:
                data = json.loads(
                    _http_get("https://pypi.org/pypi/{}/json".format(source["pypi"]))
                )
                raw = data.get("info", {}).get("version")
        elif source.get("brew_cask"):
            data = json.loads(
                _http_get(
                    "https://formulae.brew.sh/api/cask/{}.json".format(source["brew_cask"])
                )
            )
            # Cask versions may carry a build suffix: "1.3.3,5524738307653632"
            raw = str(data.get("version", "")).split(",", 1)[0]
        elif source.get("brew_formula"):
            data = json.loads(
                _http_get(
                    "https://formulae.brew.sh/api/formula/{}.json".format(
                        source["brew_formula"]
                    )
                )
            )
            raw = data.get("versions", {}).get("stable")
        elif source.get("github"):
            data = json.loads(
                _http_get(
                    "https://api.github.com/repos/{}/releases/latest".format(
                        source["github"]
                    )
                )
            )
            raw = data.get("tag_name")
        elif source.get("url") and source.get("regex"):
            m = re.search(source["regex"], _http_get(source["url"]))
            raw = m.group(1) if m else None
        else:
            return None
    except Exception:
        return None
    if not raw:
        return None
    m = _VERSION_NUM_RE.search(str(raw))
    return m.group(0) if m else None


def _version_tuple(text: Optional[str]) -> Optional[Tuple[int, ...]]:
    m = _VERSION_NUM_RE.search(text or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group(0).split("."))


def is_update_available(installed: Optional[str], latest: Optional[str]) -> bool:
    """True when *latest* is strictly newer than the *installed* version string."""
    cur = _version_tuple(installed)
    new = _version_tuple(latest)
    if not cur or not new:
        return False
    width = max(len(cur), len(new))
    cur += (0,) * (width - len(cur))
    new += (0,) * (width - len(new))
    return new > cur


def installed_version_number(installed: Optional[str]) -> Optional[str]:
    """Extract the bare version number from a raw ``--version`` output."""
    m = _VERSION_NUM_RE.search(installed or "")
    return m.group(0) if m else None


def scan_latest_versions(
    tools: Dict, os_name: str, linux_family: Optional[str]
) -> LatestMap:
    """Look up the newest published version of every tool concurrently."""
    sources = {
        name: latest_version_source(block, os_name, linux_family)
        for name, block in tools.items()
    }
    pending = {name: src for name, src in sources.items() if src}
    results: LatestMap = {name: None for name in tools}
    if not pending:
        return results
    with ThreadPoolExecutor(max_workers=min(16, len(pending))) as pool:
        futures = {pool.submit(fetch_latest_version, src): n for n, src in pending.items()}
        for fut in as_completed(futures):
            results[futures[fut]] = fut.result()
    return results


# ─── Self-update ──────────────────────────────────────────────────────────────

_REPO_RAW_URL = "https://raw.githubusercontent.com/CariSoftwareBR/RivetRook/main/src/"
_VERSION_ASSIGN_RE = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.M)
# The repo moved from paulocarinhena to CariSoftwareBR; clones made before the
# move still have the old origin (GitHub redirects it) and keep updating.
_REPO_ORIGINS = (
    "github.com/carisoftwarebr/rivetrook",
    "github.com/paulocarinhena/rivetrook",
)


def _normalize_git_remote(url: str) -> str:
    """Return ``host/owner/repo`` for a git remote URL, lowercased."""
    text = (url or "").strip().lower().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    ssh = re.match(r"git@([^:]+):(.+)$", text)
    if ssh:
        text = ssh.group(1) + "/" + ssh.group(2)
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text)
    text = re.sub(r"^[^@/]+@", "", text)
    return text.rstrip("/")


def _origin_is_rivetrook(url: str) -> bool:
    """True when *url* is exactly the RivetRook GitHub remote (current or pre-move)."""
    return _normalize_git_remote(url) in _REPO_ORIGINS


def _rivetrook_git_root(script_path: Path) -> Optional[Path]:
    """Return the repo root when the script lives in a RivetRook git clone.

    Only the expected layout (``<root>/src/RivetRook.py``) whose ``origin``
    points at the RivetRook repository qualifies, so an unrelated parent
    repository (e.g. a dotfiles repo in $HOME) is never pulled.
    """
    root = script_path.parent.parent
    git = which("git")
    if not (root / ".git").exists() or not git:
        return None
    try:
        proc = subprocess.run(
            [git, "-C", str(root), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_WIN_NO_WINDOW,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not _origin_is_rivetrook(proc.stdout):
        return None
    return root


def _local_script_version(script_path: Path) -> Optional[str]:
    try:
        m = _VERSION_ASSIGN_RE.search(script_path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(1) if m else None


# ``__version__`` sits near the top of the script: the startup check only
# downloads this many bytes instead of the whole file.
_SELF_UPDATE_HEAD_BYTES = 4096


def check_self_update() -> Optional[str]:
    """Return the published RivetRook version when it is newer than this one.

    Only the head of the published script is fetched; the full file is
    downloaded later, if the user accepts the update.
    Never raises: any network or parse failure simply means "no update".
    """
    if os.environ.get("RIVETROOK_NO_UPDATE"):
        return None
    try:
        head = _http_get(_REPO_RAW_URL + "RivetRook.py", max_bytes=_SELF_UPDATE_HEAD_BYTES)
    except Exception:
        return None
    m = _VERSION_ASSIGN_RE.search(head)
    if not m or not is_update_available(__version__, m.group(1)):
        return None
    return m.group(1)


def _write_files_atomically(files: Dict[Path, str]) -> None:
    """Write every file to a temp sibling first, then swap them all in.

    Swapping only after all temp files exist keeps script and config in sync;
    file permissions (e.g. the executable bit) are preserved.
    """
    staged: List[Tuple[Path, Path]] = []
    try:
        for target, text in files.items():
            tmp = target.with_name(target.name + ".tmp")
            with open(str(tmp), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            if target.exists():
                shutil.copymode(str(target), str(tmp))
            staged.append((tmp, target))
        for tmp, target in staged:
            os.replace(str(tmp), str(target))
    finally:
        for tmp, _ in staged:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


def apply_self_update(remote_version: str, update_config: bool) -> List[str]:
    """Update RivetRook in place: ``git pull`` in a clone, file download otherwise.

    Returns an empty list on success, or error detail lines on failure.
    """
    script_path = Path(__file__).resolve()
    repo_root = _rivetrook_git_root(script_path)
    if repo_root:
        try:
            git = which("git")
            if not git:
                return ["git"]
            proc = subprocess.run(
                [git, "-C", str(repo_root), "pull", "--ff-only"],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=_WIN_NO_WINDOW,
            )
        except Exception as exc:
            return [str(exc)]
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            return ["git pull --ff-only"] + detail[-4:]
        # A pull on a branch other than main can succeed without bringing the
        # new version; report it instead of restarting into the same prompt.
        local = _local_script_version(script_path)
        if is_update_available(local, remote_version):
            return [_t("self_update_git_stale", remote_version)]
        return []

    # Plain copy: download and validate everything before touching any file.
    try:
        source = _http_get(_REPO_RAW_URL + "RivetRook.py")
        m = _VERSION_ASSIGN_RE.search(source)
        if not m or not is_update_available(__version__, m.group(1)):
            return [_t("self_update_download_stale", remote_version)]
        compile(source, str(script_path), "exec")
        files: Dict[Path, str] = {script_path: source}
        if update_config:
            cfg_text = _http_get(_REPO_RAW_URL + "config.json")
            json.loads(cfg_text)
            files[script_path.parent / "config.json"] = cfg_text
        _write_files_atomically(files)
    except Exception as exc:
        return [str(exc)]
    return []


_ALIAS_NAME = "rivet"


def ensure_short_alias(os_name: str) -> Optional[str]:
    """Create the short ``rivet`` command next to ``rivetrook``; return its name when created.

    Self-update only replaces the script (or runs ``git pull``), so existing
    installs get the alias from here rather than from the installers. Only
    acts on the installed layout (``<root>/bin`` launchers), never overwrites
    an existing file and skips when another ``rivet`` program is on PATH.
    Never raises.
    """
    try:
        bin_dir = Path(__file__).resolve().parent.parent / "bin"
        if os_name == "windows":
            # RivetRook\bin is on PATH: a sibling .cmd is enough.
            launcher = bin_dir / "rivetrook.cmd"
            alias = bin_dir / (_ALIAS_NAME + ".cmd")
            if not launcher.is_file() or alias.exists() or which(_ALIAS_NAME):
                return None
            alias.write_bytes(
                b'@echo off\r\nrem Short alias for rivetrook.cmd.\r\n'
                b'call "%~dp0rivetrook.cmd" %*\r\nexit /b %ERRORLEVEL%\r\n'
            )
            return _ALIAS_NAME

        launcher = bin_dir / "rivetrook"
        if not launcher.is_file():
            return None
        target = launcher.resolve()
        other = which(_ALIAS_NAME)
        created = None
        for d in (Path.home() / ".local" / "bin", Path("/usr/local/bin")):
            link = d / "rivetrook"
            alias = d / _ALIAS_NAME
            # Only where the installer linked rivetrook to this very install.
            if not link.is_symlink() or link.resolve() != target:
                continue
            if alias.exists() or alias.is_symlink():
                continue
            if other and Path(other).resolve() != target:
                continue
            try:
                alias.symlink_to(target)
                created = _ALIAS_NAME
            except OSError:
                pass  # e.g. /usr/local/bin not writable without sudo
        return created
    except Exception:
        return None


def restart_self() -> None:
    """Relaunch the (updated) script with the same arguments and exit."""
    args = [sys.executable, str(Path(__file__).resolve())] + sys.argv[1:]
    sys.stdout.flush()
    if sys.platform == "win32":
        # os.execv on Windows detaches from the console; run as a child instead.
        sys.exit(subprocess.call(args))
    os.execv(sys.executable, args)


def offer_self_update(update_thread: threading.Thread, result: List, custom_config: bool) -> None:
    """Prompt the user when the background check found a newer RivetRook."""
    if update_thread.is_alive():
        stop = threading.Event()
        spin = threading.Thread(
            target=_run_spinner, args=(_t("self_update_checking"), stop), daemon=True
        )
        spin.start()
        update_thread.join(timeout=_LATEST_HTTP_TIMEOUT + 4)
        stop.set()
        spin.join()
    if not result or result[0] is None:
        return
    remote_version = result[0]
    versions = "{}  {}  {}".format(
        _pill("v" + __version__, _RGB_BORDER), _accent("→"), _pill("v" + remote_version, _GRAD[3])
    )
    wrap_w = max(30, min(64, _term_width() - 12))
    message = [_muted(ln) for ln in textwrap.wrap(_t("self_update_available"), wrap_w)]
    print()
    _panel(
        ["", versions, ""] + message + [""],
        title=_gradient("✦ " + _t("self_update_title"), bold=True),
    )
    if not ask_yes_no(_t("self_update_ask"), default_yes=True):
        return

    stop = threading.Event()
    spin = threading.Thread(
        target=_run_spinner, args=(_t("self_update_downloading"), stop), daemon=True
    )
    spin.start()
    try:
        errors = apply_self_update(remote_version, update_config=not custom_config)
    finally:
        stop.set()
        spin.join()
    if errors:
        print("  {} {}".format(_err("✘"), _t("self_update_failed", errors[0])))
        for ln in errors[1:]:
            print("    {}".format(_dim(ln)))
        return
    print("  {} {}".format(_ok("✔"), _t("self_update_done", remote_version)))
    restart_self()


# ─── UI Primitives ────────────────────────────────────────────────────────────


# "ANSI Shadow" block font, only the glyphs needed for the logo.
_LOGO_FONT: Dict[str, List[str]] = {
    "R": ["██████╗ ", "██╔══██╗", "██████╔╝", "██╔══██╗", "██║  ██║", "╚═╝  ╚═╝"],
    "I": ["██╗", "██║", "██║", "██║", "██║", "╚═╝"],
    "V": ["██╗   ██╗", "██║   ██║", "██║   ██║", "╚██╗ ██╔╝", " ╚████╔╝ ", "  ╚═══╝  "],
    "E": ["███████╗", "██╔════╝", "█████╗  ", "██╔══╝  ", "███████╗", "╚══════╝"],
    "T": ["████████╗", "╚══██╔══╝", "   ██║   ", "   ██║   ", "   ██║   ", "   ╚═╝   "],
    "O": [" ██████╗ ", "██╔═══██╗", "██║   ██║", "██║   ██║", "╚██████╔╝", " ╚═════╝ "],
    "K": ["██╗  ██╗", "██║ ██╔╝", "█████╔╝ ", "██╔═██╗ ", "██║  ██╗", "╚═╝  ╚═╝"],
}


def _logo_rows(word: str) -> List[str]:
    rows = [""] * 6
    for ch in word:
        glyph = _LOGO_FONT[ch]
        w = max(len(r) for r in glyph)
        for i in range(6):
            rows[i] += glyph[i].ljust(w)
    return rows


def _paint_logo_row(row: str, row_idx: int, span: int) -> str:
    """Diagonal gradient: solid blocks are bright, the shadow strokes darker."""
    if _COLOR_DEPTH < 8:
        return _c(_A.BCYAN + _A.BOLD, row)
    out = []
    for col, ch in enumerate(row):
        if ch == " ":
            out.append(ch)
            continue
        r, g, b = _lerp_color(_GRAD, (col + row_idx * 3) / (span + 15))
        if ch != "█":
            r, g, b = int(r * 0.5), int(g * 0.5), int(b * 0.5)
        out.append(_fg((r, g, b)) + ch)
    out.append(_A.RESET)
    return "".join(out)


def print_banner(subtitle: str = "") -> None:
    """Print the logo; *subtitle* is the localized tagline (omitted before i18n loads)."""
    print()
    title = "✦ RivetRook"
    version = "v" + __version__
    rows = _logo_rows("RIVETROOK")
    span = len(rows[0])

    if _term_width() >= span + 6:
        for i, row in enumerate(rows):
            print("  " + _paint_logo_row(row, i, span))
        parts = [p for p in (subtitle, version, "Windows · macOS · Linux") if p]
        tagline = "✦ " + "  ·  ".join(parts)
        pad = max(0, (span - _vlen(tagline)) // 2)
        print()
        print("  " + " " * pad + _gradient(tagline))
    else:
        sub = "{} · {}".format(subtitle, version) if subtitle else version
        width = max(_vlen(title), _vlen(sub)) + 4
        print("  " + _border("╭" + "─" * width + "╮"))
        print("  " + _border("│ ") + _gradient(_ljust(title, width - 2), bold=True) + _border(" │"))
        print("  " + _border("│ ") + _muted(_ljust(sub, width - 2)) + _border(" │"))
        print("  " + _border("╰" + "─" * width + "╯"))
    print()


def print_section(title: str) -> None:
    line = "─" * max(18, len(title) + 6)
    print("\n  {} {} {}".format(_accent("◆"), _gradient(title, bold=True), _border(line)))


def _exec_shell_reload(os_name: str) -> None:
    """Replace the current process with a fresh login shell (updates PATH instantly)."""
    if os_name not in ("linux", "macos"):
        print(
            "  {} {}".format(
                _info("ℹ"), _t("open_new_terminal")
            )
        )
        return
    shell = os.environ.get("SHELL", "/bin/bash")
    print("\n  {} {}\n".format(_info("→"), _t("reloading_shell", _dim(shell))))
    sys.stdout.flush()
    os.execlp(shell, shell, "-l")  # replaces this process — never returns


def ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    y_short = _t("yes_short")
    n_short = _t("no_short")
    yes = _ok(y_short) if _USE_COLOR else y_short
    no = _err(n_short) if _USE_COLOR else n_short
    if default_yes:
        suffix = "[{}/{}]".format(yes, _dim(n_short) if _USE_COLOR else n_short)
    else:
        suffix = "[{}/{}]".format(_dim(y_short.lower()) if _USE_COLOR else y_short.lower(), no)
    ans = (
        input("\n  {} {} {} ".format(_accent("?"), prompt, _dim(suffix))).strip().lower()
    )
    if ans == "":
        return default_yes
    yes_words = _STRINGS.get("yes_words", ["s", "sim", "y", "yes"])
    return ans in yes_words


# ─── API Key Configuration ────────────────────────────────────────────────────


def _api_key_configured(cfg: Dict) -> bool:
    """Return True if the tool's API key is already set (env var or settings file)."""
    env_var = cfg.get("env_var", "")
    if env_var and os.environ.get(env_var):
        return True
    sf = Path(cfg.get("settings_file", "~/.nonexistent")).expanduser()
    sk = cfg.get("settings_key", "")
    if sf.exists() and sk:
        try:
            return bool(json.loads(sf.read_text(encoding="utf-8")).get(sk))
        except Exception:
            pass
    return False


def _write_private_text(path: Path, text: str) -> None:
    """Write a file holding a secret: readable by its owner only."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        if os.name == "posix":
            os.fchmod(fh.fileno(), 0o600)  # the file may already exist, more open
        fh.truncate(0)
        fh.write(text)


def configure_api_key(tool_name: str, cfg: Dict, os_name: str) -> None:
    """Prompt for an API key, save it to the settings file, and persist to shell profiles."""
    env_var = cfg.get("env_var", "")
    settings_file = Path(cfg.get("settings_file", "")).expanduser()
    settings_key = cfg.get("settings_key", "")
    prompt_text = _prompt_text(cfg)

    if _api_key_configured(cfg):
        print("  {} [{}] {}".format(_info("ℹ"), _bold(tool_name), _t("api_key_already_set")))
        if not ask_yes_no(_t("replace_key"), default_yes=False):
            return

    print()
    api_key = input("  {} {} ".format(_bold("›"), prompt_text)).strip()
    if not api_key:
        print("  {} {}".format(_warn("⚠"), _t("no_key_provided")))
        return

    # ── Save to settings file (JSON) ────────────────────────────────────────
    if settings_file and settings_key:
        try:
            settings_file.parent.mkdir(parents=True, exist_ok=True)
            existing: Dict = {}
            if settings_file.exists():
                # An unreadable file is reported, never replaced: it holds
                # the user's other settings.
                text = settings_file.read_text(encoding="utf-8-sig")
                existing = json.loads(text) if text.strip() else {}
                if not isinstance(existing, dict):
                    raise ValueError("not a JSON object")
            existing[settings_key] = api_key
            _write_private_text(
                settings_file, json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
            )
            print("  {} {}".format(_ok("✔"), _t("saved_at", _dim(str(settings_file)))))
        except Exception as exc:
            print("  {} {}".format(_err("✘"), _t("error_saving", settings_file, exc)))

    # ── Persist export in shell RC files ────────────────────────────────────
    if env_var and os_name in ("linux", "macos"):
        # Quoted: the key is data and must never be expanded by the shell.
        export_line = "export {}={}".format(env_var, shlex.quote(api_key)).encode("utf-8")
        previous_re = re.compile(
            r"^\s*export\s+{}=".format(re.escape(env_var)).encode("utf-8")
        )
        rc_files = [Path.home() / f for f in (".bashrc", ".zshrc", ".profile")]
        changed = False
        for rc in rc_files:
            if not rc.exists():
                continue
            tmp = None
            try:
                # Follow a symlink so a stow/dotbot ~/.bashrc stays a symlink.
                target = rc.resolve()
                # Bytes: the user's file may not be valid UTF-8.
                lines = target.read_bytes().split(b"\n")
                # Remove any previous value for this var
                lines = [ln for ln in lines if not previous_re.match(ln)]
                while lines and not lines[-1].strip():
                    lines.pop()
                payload = b"\n".join(lines + [export_line]) + b"\n"
                tmp = target.with_name(target.name + ".rivetrook.tmp")
                tmp.write_bytes(payload)
                os.replace(str(tmp), str(target))
                tmp = None
                if os.name == "posix":
                    mode = target.stat().st_mode
                    if mode & 0o077:
                        os.chmod(str(target), 0o600)
                changed = True
            except Exception:
                if tmp is not None:
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                continue
        if changed:
            print(
                "  {} {}".format(
                    _ok("✔"), _t("key_persisted", _dim(env_var))
                )
            )

    # ── Activate in the current session ─────────────────────────────────────
    if env_var:
        os.environ[env_var] = api_key
        print("  {} {}".format(_ok("✔"), _t("key_active", _dim(env_var))))


# ─── Tools Table ──────────────────────────────────────────────────────────────


# ─── Tools Table ──────────────────────────────────────────────────────────────
#
# Each section is a rounded card: a single outer border, no inner vertical
# rules, a muted header with a thin divider and naturally sized columns shared
# by both sections so the cards line up. Installed tools stand out (bold name,
# green dot, cyan version); missing ones fade to gray.

_TABLE_GAP = "   "   # space between columns
_TABLE_PAD = 2       # space between the card border and the content
_RGB_FADED: RGB = (128, 141, 160)  # names of tools that are not installed


def _status_cell(
    version: Optional[str], access: str, compact: bool = False
) -> Tuple[str, int]:
    """Return the styled status cell and its visible width."""
    if version:
        if access == "profile":
            icon, label, paint = "◐", _t("shell_profile"), _warn
        else:
            icon, label, paint = "●", _t("status_installed"), _ok
        text = icon if compact else "{} {}".format(icon, label)
        return paint(text), _vlen(text)
    return _border("○"), 1


def _version_text(version: Optional[str], latest: Optional[str]) -> Tuple[str, str]:
    """Return (plain text, kind) for the version cell.

    *kind* is "outdated", "ok" or "none". Raw ``--version`` output may carry
    extra text ("2.1.327 (Claude Code)", "Zed 1.21.0 <hash> – <path>"), so
    only the bare number is shown; a tool without a parsable version shows "—".
    """
    if is_update_available(version, latest):
        return "↑ {} → {}".format(installed_version_number(version), latest), "outdated"
    number = installed_version_number(version)
    if number:
        return number, "ok"
    return "—", "none"


def _style_version(text: str, kind: str) -> str:
    if kind == "outdated":
        arrow, rest = text.split(" ", 1)
        current, _, newest = rest.partition(" → ")
        return "{} {} {} {}".format(
            _warn(arrow), _c(_A.BYELLOW, current), _border("→"), _c(_A.BYELLOW + _A.BOLD, newest)
        )
    if kind == "ok":
        return _c(_A.CYAN, text)
    return _border(text)


def _card_line(cells: List[str], widths: List[int], aligns: str) -> str:
    """One row of a card: cells padded to *widths*, joined by the column gap."""
    parts = []
    for cell, w, align in zip(cells, widths, aligns):
        cell = _truncate(cell, w)
        parts.append(_rjust(cell, w) if align == "r" else _ljust(cell, w))
    pad = " " * _TABLE_PAD
    v = _border("│")
    return "  {}{}{}{}{}".format(v, pad, _TABLE_GAP.join(parts), pad, v)


def print_tools_table(
    tools: Dict,
    ides: Dict,
    version_map: VersionMap,
    os_name: str,
    latest_map: Optional[LatestMap] = None,
) -> None:
    """Render the tools as two rounded cards (CLI tools and IDEs) plus a legend."""
    latest_map = latest_map or {}
    all_tools = {**tools, **ides}
    numbered = list(enumerate(all_tools.items(), start=1))
    access = {name: tool_access_state(block, os_name) for name, block in all_tools.items()}
    versions = {
        name: _version_text(version_map.get(name), latest_map.get(name)) for name in all_tools
    }

    def _key_badge(name: str, block: Dict) -> str:
        cfg = block.get("configure")
        if version_map.get(name) and cfg:
            return " " + (_ok("⚷") if _api_key_configured(cfg) else _warn("⚷"))
        return ""

    headers = [_t("col_num"), _t("col_tool"), _t("col_author"), _t("col_status"), _t("col_version")]
    headers = [h.upper() for h in headers]

    def _widths(show_author: bool, compact: bool) -> List[int]:
        num_w = max(len(str(len(numbered))), _vlen(headers[0]))
        name_w = max([_vlen(n) for n in all_tools] + [_vlen(headers[1])])
        author_w = max([_vlen(b.get("author", "")) for b in all_tools.values()] + [_vlen(headers[2])])
        stat_w = max(
            [
                _status_cell(version_map.get(n), access[n], compact)[1] + _vlen(_key_badge(n, b))
                for n, b in all_tools.items()
            ]
            + [_vlen(headers[3])]
        )
        ver_w = max([_vlen(t) for t, _ in versions.values()] + [_vlen(headers[4])])
        return [num_w, name_w, author_w if show_author else 0, stat_w, ver_w]

    def _card_width(widths: List[int]) -> int:
        cols = [w for w in widths if w]
        return sum(cols) + len(_TABLE_GAP) * (len(cols) - 1) + 2 * _TABLE_PAD + 2

    # Fit the card to the terminal (keeping the last column free to avoid
    # auto-wrap): drop the author column first, then shorten the status to its
    # icon, then let the version column truncate.
    budget = _term_width() - 3
    show_author, compact = True, False
    widths = _widths(show_author, compact)
    if _card_width(widths) > budget:
        show_author = False
        widths = _widths(show_author, compact)
    if _card_width(widths) > budget:
        compact = True
        widths = _widths(show_author, compact)
    if _card_width(widths) > budget:
        widths[4] = max(_vlen(headers[4]), widths[4] - (_card_width(widths) - budget))

    cols = [i for i, w in enumerate(widths) if w]
    col_w = [widths[i] for i in cols]
    aligns = "".join("r" if i == 0 else "l" for i in cols)
    inner = _card_width(widths) - 2

    def _summary(names: List[str]) -> str:
        installed = sum(1 for n in names if version_map.get(n))
        parts = [_muted(_t("summary_installed", installed, len(names)))]
        updates = sum(1 for n in names if versions[n][1] == "outdated")
        if updates:
            parts.append(_warn(_t("summary_updates", updates)))
        return _border(" · ").join(parts)

    def _render(label: str, rows: List[Tuple[int, Tuple[str, Dict]]]) -> None:
        names = [name for _, (name, _) in rows]
        title = "{} {}".format(_accent("◆"), _gradient(label, bold=True))
        summary = _summary(names)
        gap = max(2, inner + 2 - _vlen(title) - _vlen(summary))
        print()
        print("  {}{}{}".format(title, " " * gap, summary))
        blank = "  {}{}{}".format(_border("│"), " " * inner, _border("│"))
        print("  " + _border("╭" + "─" * inner + "╮"))
        print(blank)
        header_cells = [_c(_A.BOLD + _A.GRAY, headers[i]) for i in cols]
        print(_card_line(header_cells, col_w, aligns))
        rule = " " * _TABLE_PAD + _c(_fg(_RGB_TRACK, _A.GRAY), "─" * (inner - 2 * _TABLE_PAD)) + " " * _TABLE_PAD
        print("  {}{}{}".format(_border("│"), rule, _border("│")))
        for idx, (name, block) in rows:
            version = version_map.get(name)
            status, _ = _status_cell(version, access[name], compact)
            text, kind = versions[name]
            if version:
                num = _c(_A.ACCENT, str(idx))
                name_txt = _c(_A.BOLD + _A.BWHITE, name)
                author = _muted(block.get("author", ""))
            else:
                num = _border(str(idx))
                name_txt = _c(_fg(_RGB_FADED, _A.GRAY), name)
                author = _border(block.get("author", ""))
            cells_all = [num, name_txt, author, status + _key_badge(name, block), _style_version(text, kind)]
            print(_card_line([cells_all[i] for i in cols], col_w, aligns))
        print(blank)
        print("  " + _border("╰" + "─" * inner + "╯"))

    cli_rows = numbered[: len(tools)]
    _render(_t("section_cli"), cli_rows)
    if ides:
        _render(_t("section_ides"), numbered[len(tools):])

    # Legend, flowed over several lines when the terminal is narrow.
    print()
    legend_parts = [
        "{} {}".format(_ok("●"), _muted(_t("legend_installed"))),
        "{} {}".format(_warn("◐"), _muted(_t("legend_profile"))),
        "{} {}".format(_border("○"), _muted(_t("legend_not_installed"))),
        "{} {}".format(_warn("↑"), _muted(_t("legend_update_available"))),
        "{} {}".format(_ok("⚷"), _muted(_t("legend_api_key"))),
    ]
    sep = "   "
    max_w = max(20, _term_width() - 4)
    legend_lines: List[str] = []
    for part in legend_parts:
        if legend_lines and _vlen(legend_lines[-1]) + len(sep) + _vlen(part) <= max_w:
            legend_lines[-1] += sep + part
        else:
            legend_lines.append(part)
    for ln in legend_lines:
        print("  " + ln)
    print()


# ─── Prerequisite ─────────────────────────────────────────────────────────────


def ensure_prerequisite(
    config: Dict, os_name: str, linux_family: Optional[str]
) -> None:
    """Verify the required prerequisite (Node.js) is installed, installing it if needed.

    Reads the ``"prerequisite"`` block from *config*, runs the specified check
    commands, and installs via the platform-specific command when missing.
    Calls ``sys.exit(1)`` if installation fails or is declined by the user.
    """
    pre = config.get("prerequisite", {})
    pre_name = pre.get("name", "Prerequisito")
    checks = pre.get("check", [])

    # Checked in parallel: npm alone takes a second or more to start.
    with ThreadPoolExecutor(max_workers=max(1, len(checks))) as pool:
        all_ok = all(list(pool.map(lambda ch: command_ok(ch, os_name), checks)))

    if all_ok:
        return

    print_section(_t("prerequisite_section"))
    print("  {} {}".format(_warn("⚠"), _t("not_found", _bold(pre_name))))
    if not ask_yes_no(
        _t("install_now", _bold(pre_name)), default_yes=True
    ):
        print("  {} {}".format(_err("✘"), _t("prerequisite_missing")))
        sys.exit(1)

    install_cmd = resolve_command(pre.get("install", {}), os_name, linux_family)
    if not install_cmd:
        print("  {} {}".format(_err("✘"), _t("no_install_cmd")))
        sys.exit(1)

    elevated = with_linux_elevation(install_cmd, os_name)
    if elevated is None:
        print(
            "  {} {}".format(
                _err("✘"), _t("sudo_not_found")
            )
        )
        sys.exit(1)
    if elevated != install_cmd:
        print("  {} {}".format(_warn("⚠"), _t("elevating_sudo")))

    result = run_install_command(elevated, os_name, _t("installing", pre_name))
    invalidate_profile_cache()

    if os_name == "windows":
        refresh_windows_path_from_registry()

    if any(not command_ok(ch, os_name) for ch in checks):
        print(
            "  {} {}".format(
                _err("✘"), _t("prereq_install_failed")
            )
        )
        sys.exit(1)

    # If Node/npm was just installed, configure a user-writable prefix right away
    ensure_npm_user_prefix(os_name)

    persisted = persist_user_bin_path(os_name)
    if persisted:
        print("  {} {}".format(_info("ℹ"), _t("path_persisted", ", ".join(persisted))))
    print("  {} {}".format(_ok("✔"), _t("installed_successfully", _bold(pre_name))))


# ─── Tool Management ──────────────────────────────────────────────────────────


# Typed at the tool prompt to upgrade every outdated tool ("atualizar" / "all").
UPDATE_ALL_KEY = "a"
# Typed at the tool prompt to choose the interface language again.
LANGUAGE_KEY = "l"


def tool_prompt() -> str:
    """The main "choose a tool" prompt (also rendered by assets/make_demo.py)."""
    # The key badge goes where "{}" is; an older config without it just omits it.
    before, sep, after = _t("enter_to_exit").partition("{}")
    keys = _muted(before) + (_key(LANGUAGE_KEY.upper()) + _muted(after) if sep else "")
    return "  {} {} {} ".format(_accent("❯"), _bold(_t("choose_tool")), keys)


def update_all_hint(count: int) -> str:
    """Hint shown under the table when *count* tools have updates."""
    return "  {} {}  {}".format(
        _warn("↑"),
        _warn(_t("summary_updates", count)),
        _muted(_t("update_all_hint", _key(UPDATE_ALL_KEY))),
    )


def choose_tool(names: List[str]) -> Optional[List[str]]:
    """
    Prompt the user to pick one or more tools by number or name.
    Accepts a single value ("1", "claude") or a comma/space-separated list ("1,3,5" or "1 3 5").
    Returns a list of tool names, ``[UPDATE_ALL_KEY]`` for "update everything",
    ``[LANGUAGE_KEY]`` for "change the language", or None to quit.
    Re-prompts on invalid input.
    """
    while True:
        raw = input(tool_prompt()).strip()

        if not raw:
            return None
        if raw.lower() in (UPDATE_ALL_KEY, LANGUAGE_KEY):
            return [raw.lower()]

        # Split on commas and/or spaces to support "1,3,5" or "1 3 5" or "1, 3, 5"
        tokens = [t.strip() for t in re.split(r"[,\s]+", raw) if t.strip()]

        resolved: List[str] = []
        error = False
        for token in tokens:
            token_lower = token.lower()
            if token.isdecimal():
                pos = int(token) - 1
                if 0 <= pos < len(names):
                    tool = names[pos]
                    if tool not in resolved:
                        resolved.append(tool)
                else:
                    print("  {} {}".format(_warn("⚠"), _t("number_out_of_range", len(names))))
                    error = True
                    break
            else:
                match = next((n for n in names if token_lower == n.lower()), None)
                if match:
                    if match not in resolved:
                        resolved.append(match)
                else:
                    print("  {} {}".format(_warn("⚠"), _t("invalid_option_tool")))
                    error = True
                    break

        if error:
            continue

        if resolved:
            return resolved


def manage_tools(config: Dict, os_name: str, linux_family: Optional[str]) -> None:
    """Main interactive loop: scan tool versions, show the menu, execute actions.

    Repeatedly:
    1. Scans all tool versions in parallel.
    2. Renders the tools table.
    3. Prompts the user to choose a tool (or multiple) and an action.
    4. Executes install / upgrade / uninstall / configure.
    5. On success, pauses for a keypress then clears the screen before re-scanning.

    Returns when the user presses Enter at the tool-selection prompt (exit).
    """
    tools = config.get("tools", {})
    ides = config.get("ides", {})
    # Unified ordered map: CLI tools first, then IDEs (indices follow in sequence)
    all_tools: Dict = {**tools, **ides}
    names = list(all_tools.keys())
    # Probe every tool binary in one login shell instead of one shell each.
    register_profile_binaries(
        first_command_token(b["run"]) for b in all_tools.values() if b.get("run")
    )

    def _infer_uninstall_cmd_from_install(install_cmd: Optional[str]) -> Optional[str]:
        if not install_cmd:
            return None

        cmd = install_cmd.strip()

        # winget install -e --id Vendor.Package
        m = re.search(
            r"winget\s+install(?:\s+-e)?\s+--id\s+([^\s]+)", cmd, re.IGNORECASE
        )
        if m:
            return "winget uninstall -e --id {}".format(m.group(1))

        # brew install --cask name
        m = re.search(r"brew\s+install\s+--cask\s+([^\s]+)", cmd, re.IGNORECASE)
        if m:
            return "brew uninstall --cask {}".format(m.group(1))

        # brew install name
        m = re.search(r"brew\s+install\s+([^\s]+)", cmd, re.IGNORECASE)
        if m:
            return "brew uninstall {}".format(m.group(1))

        # npm i -g package
        m = re.search(r"npm\s+(?:install|i)\s+-g\s+([^\s]+)", cmd, re.IGNORECASE)
        if m:
            pkg = _strip_pkg_version(m.group(1))
            return "npm uninstall -g {}".format(pkg)

        # bun add -g package
        m = re.search(r"bun\s+add\s+-g\s+([^\s]+)", cmd, re.IGNORECASE)
        if m:
            pkg = _strip_pkg_version(m.group(1))
            return "bun remove -g {}".format(pkg)

        # apt-get install -y pkgs
        m = re.search(r"apt-get\s+install\s+-y\s+(.+)", cmd, re.IGNORECASE)
        if m:
            pkgs = m.group(1).split("&&", 1)[0].strip()
            if pkgs:
                return "apt-get remove -y {}".format(pkgs)

        # dnf/yum install -y pkgs
        m = re.search(r"(?:dnf|yum)\s+install\s+-y\s+(.+)", cmd, re.IGNORECASE)
        if m:
            pkgs = m.group(1).split("&&", 1)[0].strip()
            if pkgs:
                mgr = "dnf" if "dnf" in cmd.lower() else "yum"
                return "{} remove -y {}".format(mgr, pkgs)

        # pacman -Sy --noconfirm pkgs
        m = re.search(r"pacman\s+-S[^\s]*\s+--noconfirm\s+(.+)", cmd, re.IGNORECASE)
        if m:
            pkgs = m.group(1).split("&&", 1)[0].strip()
            if pkgs:
                return "pacman -R --noconfirm {}".format(pkgs)

        return None

    def _resolve_action_command(action_key: str, tool_block: Dict) -> Optional[str]:
        if action_key in ("install", "upgrade"):
            return resolve_command(
                tool_block.get(action_key, {}), os_name, linux_family
            )

        if action_key == "uninstall":
            explicit = resolve_command(
                tool_block.get("uninstall", {}), os_name, linux_family
            )
            if explicit:
                return explicit
            install_cmd = resolve_command(
                tool_block.get("install", {}), os_name, linux_family
            )
            return _infer_uninstall_cmd_from_install(install_cmd)

        return None

    def _action_lines(upgrade_hint: str = "") -> List[str]:
        return [
            "{}  {}  {}".format(_key("1"), _ok("↓"), _t("action_install")),
            "{}  {}  {}{}".format(_key("2"), _blue("↑"), _t("action_upgrade"), upgrade_hint),
            "{}  {}  {}".format(_key("3"), _err("✕"), _t("action_uninstall")),
        ]

    def _ask_action(valid: Dict[str, str], hint: str) -> Optional[str]:
        while True:
            raw = input(
                "\n  {} {} {} ".format(_accent("❯"), _bold(_t("action_label")), _muted(hint))
            ).strip()
            if not raw:
                return None
            if raw in valid:
                return valid[raw]
            print("  {} {}".format(_warn("⚠"), _t("invalid_option")))

    def _choose_action(
        selected: str, current_version: Optional[str], cfg_block: Optional[Dict]
    ) -> Optional[str]:
        tool_block = all_tools[selected]
        author = tool_block.get("author", "")
        description = _desc(tool_block)
        latest = latest_map.get(selected)
        upgrade_hint = ""
        if is_update_available(current_version, latest):
            upgrade_hint = "  " + _pill("→ " + latest, (251, 191, 36))

        if current_version:
            status = "{} {}".format(_ok("●"), _c(_A.CYAN, current_version))
        else:
            status = "{} {}".format(_muted("○"), _muted(_t("not_installed_label")))
        meta = [status]
        if author:
            meta.append(_muted(author))
        lines: List[Optional[str]] = ["", _border(" · ").join(meta)]
        if description:
            wrap_w = max(30, min(64, _term_width() - 12))
            for chunk in textwrap.wrap(description, wrap_w):
                lines.append(_dim(chunk))
        lines += ["", None, ""]
        lines += _action_lines(upgrade_hint)

        if cfg_block:
            key_ok = _api_key_configured(cfg_block)
            key_label = _t("key_configured") if key_ok else _t("key_not_configured")
            key_icon = _ok("⚷") if key_ok else _warn("⚷")
            lines.append(
                "{}  {}  {} {}".format(
                    _key("4"), key_icon, _t("configure_api_key"), _muted("(" + key_label + ")")
                )
            )
            valid = {"1": "install", "2": "upgrade", "3": "uninstall", "4": "configure"}
            hint = _t("action_hint_4")
        else:
            valid = {"1": "install", "2": "upgrade", "3": "uninstall"}
            hint = _t("action_hint_3")
        lines.append("")

        print()
        _panel(lines, title=_gradient(selected, bold=True), min_width=48)
        return _ask_action(valid, hint)

    def _choose_action_multi(selections: List[str]) -> Optional[str]:
        """Ask a single action to apply to multiple tools (configure excluded)."""
        # Flow the selected-tool chips over as many lines as the terminal needs.
        max_w = max(20, min(64, _term_width() - 12))
        chip_lines: List[str] = []
        for chip in (_pill(s, _GRAD[2]) for s in selections):
            if chip_lines and _vlen(chip_lines[-1]) + 2 + _vlen(chip) <= max_w:
                chip_lines[-1] += "  " + chip
            else:
                chip_lines.append(chip)
        lines: List[Optional[str]] = [""] + chip_lines + ["", None, ""]
        lines += _action_lines()
        lines.append("")
        print()
        _panel(
            lines,
            title=_gradient(_t("multi_choose_action", len(selections)), bold=True),
            min_width=48,
        )
        return _ask_action(
            {"1": "install", "2": "upgrade", "3": "uninstall"}, _t("multi_action_hint_3")
        )

    def _execute_action(selected: str, action_key: str, batch: bool = False) -> bool:
        """Execute action_key for a single tool. Mutates _pending_reload as needed.

        In *batch* mode (several tools in a row) the shell reload is not
        offered per tool: it would replace this process and abort the rest of
        the batch. It is flagged instead and happens when RivetRook exits.
        """
        global _pending_reload

        tool_block = all_tools[selected]
        cfg_block = tool_block.get("configure")

        action_name_map = {
            "install": _t("action_name_install"),
            "upgrade": _t("action_name_upgrade"),
            "uninstall": _t("action_name_uninstall"),
        }
        action_label_map = {
            "install": _t("action_label_install"),
            "upgrade": _t("action_label_upgrade"),
            "uninstall": _t("action_label_uninstall"),
        }
        action_name = action_name_map[action_key]

        action_cmd = _resolve_action_command(action_key, tool_block)
        if not action_cmd:
            print(
                "\n  {} [{}] {}".format(
                    _err("✘"), _bold(selected), _t("no_action_cmd", action_name)
                )
            )
            return False

        # For tools that require Git on Windows (e.g. Claude Code needs git-bash)
        if (
            action_key in ("install", "upgrade")
            and tool_block.get("needs_git")
            and os_name == "windows"
        ):
            if not ensure_git_for_tool(selected, os_name):
                return

        # For npm global installs/upgrades: check Node version and configure user prefix
        if action_key in ("install", "upgrade") and _is_npm_global_cmd(action_cmd):
            if not check_node_version_for_npm(os_name, linux_family):
                return

            if not ensure_npm_user_prefix(os_name):
                print("  {} {}".format(_warn("⚠"), _t("npm_prefix_failed")))
                print("  {} {}".format(_dim("↳"), _t("try_manually", _info(action_cmd))))
                return

        # Wrap in profile shell if binary is only available there
        token = first_command_token(action_cmd)
        if token and os_name in ("linux", "macos"):
            if not which(token) and binary_available_in_profile_shell(token, os_name):
                action_cmd = command_in_profile_shell(action_cmd, os_name)

        elevated = with_linux_elevation(action_cmd, os_name)
        if elevated is None:
            print(
                "\n  {} [{}] {}".format(
                    _err("✘"), _bold(selected), _t("sudo_not_found")
                )
            )
            return
        if elevated != action_cmd:
            print("  {} [{}] {}".format(_warn("⚠"), selected, _t("using_sudo")))
        action_cmd = elevated

        is_live = _is_live_cmd(action_cmd)
        label = "{} {}".format(action_label_map[action_key], selected)
        result = run_install_command(action_cmd, os_name, label)
        invalidate_profile_cache()

        # Ctrl+C during a live installer is success only when the tool is
        # actually present: interrupting mid-download must not look installed.
        if (
            result.returncode in _INTERRUPTED_CODES
            and is_live
            and action_key != "uninstall"
        ):
            if os_name == "windows":
                refresh_windows_path_from_registry()
            if detect_tool_version(selected, tool_block, os_name):
                result = subprocess.CompletedProcess(
                    args=action_cmd, returncode=0, stdout=None, stderr=None
                )

        if result.returncode == 0:
            # On Windows, uninstallers/installers often update PATH in the
            # registry only. Refresh current process PATH before post-action
            # detection so the tool table reflects the new state immediately.
            if os_name == "windows":
                refresh_windows_path_from_registry()

            if action_key == "uninstall":
                post_state = tool_access_state(tool_block, os_name)
                run_bin = tool_block.get("run", selected)
                bin_path = which(run_bin)
                # Some uninstallers finish background cleanup a few seconds
                # after returning. Retry briefly before reporting stale status.
                if post_state != "missing" and os_name == "windows":
                    deadline = time.time() + 8.0
                    while time.time() < deadline and post_state != "missing":
                        time.sleep(0.8)
                        refresh_windows_path_from_registry()
                        post_state = tool_access_state(tool_block, os_name)
                        bin_path = which(run_bin)
                if post_state == "missing":
                    print(
                        "  {} [{}] {}".format(
                            _ok("✔"), _bold(selected), _t("uninstalled_success")
                        )
                    )
                else:
                    print(
                        "  {} [{}] {}".format(
                            _warn("⚠"), _bold(selected), _t("uninstall_but_binary")
                        )
                    )
                    if bin_path:
                        print(
                            "  {}   {}".format(
                                _dim(" "), _t("remaining_binary", _dim(bin_path))
                            )
                        )
            else:
                persisted = persist_user_bin_path(os_name)
                if persisted:
                    print(
                        "  {} {}".format(
                            _info("ℹ"), _t("path_persisted", ", ".join(persisted))
                        )
                    )

                # Windows: add tool-specific directories to user PATH if needed
                path_entry_block = tool_block.get("path_entry")
                if path_entry_block and os_name in path_entry_block:
                    _ensure_path_entry(path_entry_block[os_name], os_name)

                new_version = detect_tool_version(selected, tool_block, os_name)

                needs_reload = (
                    is_live
                    or bool(persisted)
                    or tool_access_state(tool_block, os_name) == "profile"
                )

                run_bin = tool_block.get("run", selected)
                bin_path = which(run_bin)

                if new_version:
                    if needs_reload:
                        print(
                            "  {} [{}] {} {}".format(
                                _ok("✔"), _bold(selected), _t("installed_excl"), _dim("(" + new_version + ")")
                            )
                        )
                    else:
                        print(
                            "  {} [{}] {} {}".format(
                                _ok("✔"), _bold(selected), _t("ready_excl"), _dim("(" + new_version + ")")
                            )
                        )
                else:
                    if not bin_path:
                        repaired = _repair_missing_binary_path(action_cmd, run_bin, os_name)
                        if repaired:
                            bin_path = which(run_bin)
                            needs_reload = needs_reload or tool_access_state(tool_block, os_name) == "profile"
                    if bin_path or tool_access_state(tool_block, os_name) == "profile":
                        print("  {} [{}] {}".format(_ok("✔"), _bold(selected), _t("installed_excl")))
                    else:
                        print(
                            "  {} [{}] {}".format(
                                _warn("⚠"), _bold(selected), _t("installed_but_no_path")
                            )
                        )

                # ── Offer API key setup right after a fresh install ──────────────
                # Before the reload below, which replaces this process.
                if (
                    action_key == "install"
                    and not batch
                    and cfg_block
                    and not _api_key_configured(cfg_block)
                ):
                    if ask_yes_no(
                        _t("configure_key_now", _bold(selected)),
                        default_yes=True,
                    ):
                        configure_api_key(selected, cfg_block, os_name)

                if needs_reload or (not new_version and bin_path):
                    if bin_path:
                        print("  {}   {}".format(_dim(" "), _t("binary_label", _dim(bin_path))))
                    _pending_reload = True
                    if not batch and ask_yes_no(
                        _t("reload_shell", _bold(run_bin)),
                        default_yes=True,
                    ):
                        _exec_shell_reload(os_name)
            return True
        else:
            print(
                "  {} [{}] {}".format(
                    _err("✘"), _bold(selected), _t("failed_code", result.returncode)
                )
            )
        return False

    def _scan_versions_with_progress() -> VersionMap:
        """Scan all tools once with a progress bar."""
        scan_label = _t("checking_tools")
        scan_percent = [0]
        scan_stop = threading.Event()

        def _on_scan_progress(done: int, total: int) -> None:
            scan_percent[0] = int(done * 100 / total) if total else 100

        def _scan_ticker() -> None:
            i = 0
            while not scan_stop.is_set():
                frame = _spin_frame(i)
                print(
                    _render_bar(scan_label, scan_percent[0], spinner=frame),
                    end="",
                    flush=True,
                )
                i += 1
                time.sleep(0.09)

        ticker = threading.Thread(target=_scan_ticker, daemon=True)
        ticker.start()
        versions = scan_all_versions(
            all_tools, os_name, on_progress=_on_scan_progress
        )
        scan_stop.set()
        ticker.join()
        # Final frame at 100% then clear the line before the table.
        print(
            _render_bar(scan_label, 100, spinner=_spin_frame(0)),
            end="",
            flush=True,
        )
        print(
            "\r" + " " * (_term_width() - 1) + "\r",
            end="",
            flush=True,
        )
        return versions

    def _refresh_selected_versions(selected_names: List[str], action_key: str) -> None:
        """Refresh only the selected tools using the same scan path as full scan."""
        if not selected_names:
            return
        subset = {n: all_tools[n] for n in selected_names}
        previous = {n: version_map.get(n) for n in selected_names}

        attempts = 4 if os_name == "windows" else 2
        for i in range(attempts):
            if os_name == "windows":
                refresh_windows_path_from_registry()
            refreshed = scan_all_versions(subset, os_name)
            for name, ver in refreshed.items():
                version_map[name] = ver

            if action_key == "install":
                if all(version_map.get(n) is not None for n in selected_names):
                    return
            elif action_key == "uninstall":
                if all(version_map.get(n) is None for n in selected_names):
                    return
            else:
                if any(version_map.get(n) != previous.get(n) for n in selected_names):
                    return
                # Already at the newest version: nothing will change by waiting.
                if all(
                    latest_map.get(n)
                    and installed_version_number(version_map.get(n))
                    and not is_update_available(version_map.get(n), latest_map.get(n))
                    for n in selected_names
                ):
                    return

            if i < attempts - 1:
                time.sleep(0.8)

    def _run_batch(selections: List[str], action_key: str) -> bool:
        """Run *action_key* on each tool in turn and print a summary at the end."""
        print(
            "\n  {} {}".format(
                _info("→"),
                _t("multi_starting", len(selections), ", ".join(_bold(s) for s in selections)),
            )
        )
        ok: List[str] = []
        failed: List[str] = []
        for i, selected in enumerate(selections, 1):
            print("\n  {}".format(_dim(_t("multi_progress", i, len(selections), selected))))
            if _execute_action(selected, action_key, batch=True):
                ok.append(selected)
                _refresh_selected_versions([selected], action_key)
            else:
                failed.append(selected)
        summary = [_ok("✔ " + _t("batch_ok", len(ok)))]
        if failed:
            summary.append(_err("✘ " + _t("batch_failed", len(failed), ", ".join(failed))))
        print("\n  {} {}".format(_bold(_t("batch_summary")), _border(" · ").join(summary)))
        return bool(ok or failed)

    def _outdated() -> List[str]:
        return [n for n in names if is_update_available(version_map.get(n), latest_map.get(n))]

    def _update_all() -> bool:
        pending = _outdated()
        if not pending:
            print("  {} {}".format(_ok("✔"), _t("update_all_none")))
            return False
        name_w = max(_vlen(n) for n in pending)
        lines: List[Optional[str]] = [""]
        for n in pending:
            lines.append(
                "{}  {}  {} {}".format(
                    _ljust(_bold(n), name_w),
                    _c(_A.BYELLOW, installed_version_number(version_map.get(n)) or "?"),
                    _border("→"),
                    _c(_A.BYELLOW + _A.BOLD, latest_map.get(n) or "?"),
                )
            )
        lines.append("")
        print()
        _panel(lines, title=_gradient(_t("update_all_title", len(pending)), bold=True), min_width=48)
        if not ask_yes_no(_t("update_all_confirm", len(pending)), default_yes=True):
            return False
        return _run_batch(pending, "upgrade")

    _clear_before_scan = False
    # Registry lookups run in the background while local versions are probed;
    # they are fetched once per session.
    latest_map: LatestMap = {}

    def _fetch_latest() -> None:
        latest_map.update(scan_latest_versions(all_tools, os_name, linux_family))

    latest_thread = threading.Thread(target=_fetch_latest, daemon=True)
    latest_thread.start()
    version_map = _scan_versions_with_progress()
    latest_thread.join(timeout=_LATEST_JOIN_TIMEOUT)
    latest_drawn = not latest_thread.is_alive()

    while True:
        if latest_thread.is_alive():
            latest_thread.join(timeout=_LATEST_HTTP_TIMEOUT + 2)
        if not latest_thread.is_alive() and not latest_drawn:
            latest_drawn = True
            _clear_before_scan = True
        if _clear_before_scan:
            os.system("cls" if sys.platform == "win32" else "clear")
        _clear_before_scan = False

        print_tools_table(tools, ides, version_map, os_name, latest_map)

        outdated = _outdated()
        if outdated:
            # The table already ends with a blank line.
            print(update_all_hint(len(outdated)) + "\n")

        while True:
            selections = choose_tool(names)
            if selections == [UPDATE_ALL_KEY] and not outdated:
                # Nothing to update: say so and ask again, without redrawing.
                print("  {} {}\n".format(_ok("✔"), _t("update_all_none")))
                continue
            break
        if selections is None:
            print("\n  {} {}".format(_dim("→"), _t("exiting")))
            return

        if selections == [LANGUAGE_KEY]:
            print()
            _save_pref("language", ask_language(config, _CURRENT_LANG))
            _clear_before_scan = True
            continue

        if selections == [UPDATE_ALL_KEY]:
            if _update_all():
                _press_any_key()
                _clear_before_scan = True
            continue

        if len(selections) == 1:
            selected = selections[0]
            tool_block = all_tools[selected]
            current_version = version_map.get(selected)
            cfg_block = tool_block.get("configure")

            action_key = _choose_action(selected, current_version, cfg_block)
            if action_key is None:
                continue

            if action_key == "configure":
                configure_api_key(selected, cfg_block, os_name)
                continue

            if _execute_action(selected, action_key):
                _refresh_selected_versions([selected], action_key)
                _press_any_key()
                _clear_before_scan = True

        else:
            # ── Multiple tools: ask action once, run each in sequence ──
            action_key = _choose_action_multi(selections)
            if action_key is None:
                continue

            if _run_batch(selections, action_key):
                _press_any_key()
                _clear_before_scan = True


# ─── Entry Point ──────────────────────────────────────────────────────────────


def _os_icon(os_name: str) -> str:
    """Return a friendly icon for the detected OS."""
    icons = {
        "windows": "🪟",
        "linux": "🐧",
        "macos": "",
    }
    return icons.get(os_name, "❓")


def main() -> None:
    """Entry point: bootstrap the environment, then run the interactive tool manager."""
    # Non-interactive probe used by installers and AI agents to verify the setup.
    if len(sys.argv) > 1 and sys.argv[1] in ("--version", "-V"):
        print("RivetRook {}".format(__version__))
        return
    os.system("cls" if sys.platform == "win32" else "clear")
    script_dir = Path(__file__).resolve().parent
    config_path = Path(sys.argv[1]) if len(sys.argv) > 1 else script_dir / "config.json"
    try:
        config = load_config(str(config_path))
    except (OSError, ValueError) as exc:
        # No strings are loaded yet: say it in both languages.
        print(
            "\n  {} Configuração inválida / Invalid config: {}\n    {}\n".format(
                _err("✘"), config_path, exc
            )
        )
        sys.exit(1)

    # Check GitHub for a newer RivetRook in the background (while the user picks
    # the language on the first run).
    update_result: List = []
    update_thread = threading.Thread(
        target=lambda: update_result.append(check_self_update()), daemon=True
    )
    update_thread.start()

    # The language is asked only on the first run; the menu's language key changes it.
    saved_lang = _load_prefs().get("language")
    if saved_lang in _LANGUAGES:
        set_language(config, saved_lang)
    else:
        print_banner()
        _save_pref("language", ask_language(config))
        # Redraw the header with the tagline in the chosen language.
        os.system("cls" if sys.platform == "win32" else "clear")
    print_banner(_t("tagline"))
    offer_self_update(update_thread, update_result, custom_config=len(sys.argv) > 1)
    os_name = detect_os()
    linux_family = detect_linux_family() if os_name == "linux" else None

    added_paths = bootstrap_user_bin_path(os_name)
    persisted_paths = persist_user_bin_path(os_name)

    sys_label = "{} ({})".format(os_name, linux_family) if linux_family else os_name
    py_ver = "Python {}.{}".format(*sys.version_info[:2])
    os_badge = "{} {} {}".format(
        _os_icon(os_name), _pill(sys_label, _GRAD[1]), _pill(py_ver, _GRAD[3])
    )
    print()
    print("  {}".format(_t("system_label", os_badge)))

    if added_paths:
        print(
            "  {} {}".format(
                _info("ℹ"), _t("path_adjusted", ", ".join(added_paths))
            )
        )
    if persisted_paths:
        print(
            "  {} {}".format(
                _info("ℹ"), _t("path_persisted_next", ", ".join(persisted_paths))
            )
        )
    alias = ensure_short_alias(os_name)
    if alias:
        print("  {} {}".format(_info("ℹ"), _t("alias_created", _bold(alias))))

    ensure_prerequisite(config, os_name, linux_family)

    manage_tools(config, os_name, linux_family)

    print("\n  {}\n".format(_gradient("✦ " + _t("completed"), bold=True)))

    # Always reload the shell at exit when an install touched the PATH —
    # guarantees binaries are immediately usable without manual action.
    if _pending_reload:
        _exec_shell_reload(os_name)


def _abort(code: int) -> None:
    """Exit cleanly when stdin closes (no TTY, piped input) or on Ctrl+C."""
    # Before the language is chosen no strings are loaded: say it in both.
    msg = _t("exiting") if _STRINGS else "Encerrando. / Exiting."
    print("\n\n  {}\n".format(_muted(msg)), flush=True)
    sys.exit(code)


if __name__ == "__main__":
    try:
        main()
    except EOFError:
        _abort(1)
    except KeyboardInterrupt:
        _abort(130)
