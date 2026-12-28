"""Drives the real Windows app against a synthetic chat page on this machine.

Usage: python tests/e2e/windows_app.py <chatplus-desktop.exe>

Build the app with a separate identifier so no real profile is touched:
  TAURI_CONFIG={"identifier":"io.github.turbogizzmo.chatplus-desktop-windows.e2e"}
Clicks are real mouse input: the external-link handler ignores scripted ones.
Do not use the mouse while it runs. Standard library only.
"""

import ctypes
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import traceback
import winreg
from ctypes import wintypes
from urllib.parse import parse_qs, urlsplit

IDENTIFIER = "io.github.turbogizzmo.chatplus-desktop-windows.e2e"
PREFIX = "chatplus-e2e-"
OUTPUT = pathlib.Path("e2e-output")
BODY = b"PK\x05\x06" + bytes(18) + b"x" * 50_000
BLOB = b"synthetic blob"

PAGE = """<!doctype html><meta charset="utf-8"><title>Synthetic chat</title>
<style>body{margin:0;font:24px sans-serif}
a{position:fixed;inset:0;display:grid;place-items:center;background:#dfe9ff}</style>
<body>Waiting<script>
let shown = 0;
async function poll() {
  try {
    const query = `shown=${shown}&width=${innerWidth}&height=${innerHeight}`;
    const step = await (await fetch(`/step?${query}`, { cache: "no-store" })).json();
    if (step.id !== shown) {
      document.body.replaceChildren();
      if (step.link) {
        const link = Object.assign(document.createElement("a"), step.link);
        if (step.blob)
          link.href = URL.createObjectURL(new Blob([step.blob], { type: "application/zip" }));
        link.textContent = `Step ${step.id}`;
        document.body.append(link);
      }
      shown = step.id;
    }
  } catch {}
  setTimeout(poll, 200);
}
poll();
</script>""".encode()


class Site:
    """The chat server: one page that shows the link for the current step."""

    def __init__(self):
        self.requests, self.step = [], {"id": 0}
        self.seen = {"at": 0.0, "shown": -1, "width": 0, "height": 0}
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, kind, body, **headers):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/step":
                    query = parse_qs(url.query)
                    site.seen = {
                        "at": time.monotonic(),
                        **{k: int(query[k][0]) for k in ("shown", "width", "height")},
                    }
                    self.reply("application/json", json.dumps(site.step).encode())
                    return
                signed_in = "session=synthetic" in (self.headers.get("Cookie") or "")
                site.requests.append((url.path, signed_in))
                if url.path.startswith("/files/"):
                    name = url.path.rsplit("/", 1)[1]
                    kind = "application/pdf" if name.endswith(".pdf") else "application/zip"
                    self.reply(
                        kind, BODY, Content_Disposition=f'attachment; filename="{name}"'
                    )
                elif url.path.startswith("/chat"):
                    self.reply(
                        "text/html", PAGE, Set_Cookie="session=synthetic; Path=/; HttpOnly"
                    )
                else:
                    self.send_error(404)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}/chat/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def show(self, link=None, blob=None):
        self.step = {"id": self.step["id"] + 1, "link": link, "blob": blob}
        wait(
            lambda: self.seen["shown"] == self.step["id"],
            20,
            "the chat page stopped responding (was it replaced?)",
        )

    def alive(self):
        since = time.monotonic()
        wait(lambda: self.seen["at"] > since, 20, "the chat page is no longer loaded")


def wait(ready, seconds, message):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = ready()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(message)


user32 = ctypes.WinDLL("user32", use_last_error=True)
HWND, UINT, INT, BOOL = wintypes.HWND, wintypes.UINT, ctypes.c_int, wintypes.BOOL
EnumProc = ctypes.WINFUNCTYPE(BOOL, HWND, wintypes.LPARAM)
for name, result, arguments in (
    ("EnumWindows", BOOL, (EnumProc, wintypes.LPARAM)),
    ("GetWindowThreadProcessId", wintypes.DWORD, (HWND, ctypes.POINTER(wintypes.DWORD))),
    ("IsWindowVisible", BOOL, (HWND,)),
    ("IsIconic", BOOL, (HWND,)),
    ("GetClassNameW", INT, (HWND, wintypes.LPWSTR, INT)),
    ("GetWindowTextW", INT, (HWND, wintypes.LPWSTR, INT)),
    ("GetWindowRect", BOOL, (HWND, ctypes.POINTER(wintypes.RECT))),
    ("GetDlgItem", HWND, (HWND, INT)),
    ("PostMessageW", BOOL, (HWND, UINT, wintypes.WPARAM, wintypes.LPARAM)),
    ("SetWindowPos", BOOL, (HWND, HWND, INT, INT, INT, INT, UINT)),
    ("ShowWindow", BOOL, (HWND, INT)),
    ("SetCursorPos", BOOL, (INT, INT)),
    ("mouse_event", None, (wintypes.DWORD,) * 4 + (ctypes.c_size_t,)),
    ("SetProcessDpiAwarenessContext", BOOL, (HWND,)),
):
    function = getattr(user32, name)
    function.restype, function.argtypes = result, arguments

BM_CLICK, WM_CLOSE, SW_MINIMIZE = 0x00F5, 0x0010, 6
IDOK, IDCANCEL = 1, 2
HWND_TOPMOST, SWP_NOMOVE, SWP_NOSIZE = HWND(-1), 0x0002, 0x0001


def text(call, window):
    buffer = ctypes.create_unicode_buffer(256)
    call(window, buffer, 256)
    return buffer.value


class App:
    def __init__(self, executable, site):
        self.executable, self.site = executable, site
        self.log = open(OUTPUT / "app.log", "wb")
        self.process = subprocess.Popen(
            [executable], stdout=self.log, stderr=subprocess.STDOUT
        )
        try:
            self.main = wait(
                lambda: next((w for w in self.windows() if self.size(w)[0] > 400), None),
                60,
                "the main window did not open",
            )
        except BaseException:
            screenshot("00-start")
            self.stop()
            raise

    def stop(self):
        self.process.kill()
        self.process.wait(10)
        self.log.close()

    def windows(self, visible=True):
        found = []

        def each(window, _):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if owner.value == self.process.pid:
                if not visible or user32.IsWindowVisible(window):
                    found.append(window)
            return True

        user32.EnumWindows(EnumProc(each), 0)
        return found

    def extra(self):
        """Visible app windows other than the main one, ignoring helper windows."""
        return [
            w for w in self.windows() if w != self.main and min(self.size(w)) > 60
        ]

    def describe(self, windows):
        return [(text(user32.GetClassNameW, w), text(user32.GetWindowTextW, w)) for w in windows]

    def rect(self, window):
        rect = wintypes.RECT()
        user32.GetWindowRect(window, ctypes.byref(rect))
        return rect.left, rect.top, rect.right, rect.bottom

    def size(self, window):
        left, top, right, bottom = self.rect(window)
        return right - left, bottom - top

    def click(self):
        # Keep the app above anything else on the desktop; its dialogs stay above it.
        user32.SetWindowPos(self.main, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)
        left, top, right, bottom = self.rect(self.main)
        user32.SetCursorPos((left + right) // 2, (top + bottom) // 2)
        time.sleep(0.3)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.05)
        user32.mouse_event(0x0004, 0, 0, 0, 0)

    def dialog(self):
        return next(
            (
                w
                for w in self.windows()
                if w != self.main
                and text(user32.GetClassNameW, w) == "#32770"
                and user32.GetDlgItem(w, IDOK)
            ),
            None,
        )

    def answer(self, button):
        dialog = wait(self.dialog, 20, "no Save As dialog appeared")
        time.sleep(1)  # The shell fills in the name and folder after showing it.
        user32.PostMessageW(user32.GetDlgItem(dialog, button), BM_CLICK, 0, 0)
        wait(lambda: self.dialog() is None, 20, "the Save As dialog did not close")

    def clean(self):
        for window in self.extra():
            user32.PostMessageW(window, WM_CLOSE, 0, 0)
        time.sleep(0.5)


def downloads():
    # The shell's Downloads folder, which WebView2 suggests by default.
    return pathlib.Path(os.environ["USERPROFILE"]) / "Downloads"


def download(app, site, name, link, blob=None, expected=BODY):
    target = downloads() / name
    target.unlink(missing_ok=True)
    before = len(site.requests)
    site.show({**link, **({} if blob else {"href": f"/files/{name}"})}, blob)
    app.click()
    app.answer(IDOK)
    wait(
        lambda: target.exists() and target.read_bytes() == expected,
        20,
        f"{name} was not saved with the expected content",
    )
    if not blob:
        assert (f"/files/{name}", True) in site.requests[before:], (
            "the file was not requested with the signed-in session"
        )
    site.alive()
    wait(
        lambda: not app.extra(),
        8,
        f"a window was left open: {app.describe(app.extra())}",
    )


def cancelled(app, site):
    name = PREFIX + "cancelled.zip"
    target = downloads() / name
    target.unlink(missing_ok=True)
    site.show({"href": f"/files/{name}"})
    app.click()
    app.answer(IDCANCEL)
    time.sleep(2)
    assert not target.exists(), "a cancelled download was saved"
    site.alive()


def external(app, site):
    before = len(site.requests)
    # Another origin on this machine, so nothing leaves it even on failure.
    site.show({"href": f"http://localhost:{site.port}/external", "target": "_blank"})
    app.click()
    wait(app.extra, 15, "no prompt appeared for a link to another site")
    time.sleep(2)
    assert not [r for r in site.requests[before:] if r[0] == "/external"], (
        "a link to another site opened without approval"
    )
    app.clean()
    site.alive()


def lifecycle(app, site):
    site.show()
    wide = site.seen["width"]
    for width, height in ((900, 650), (1000, 720)):
        user32.SetWindowPos(app.main, HWND_TOPMOST, 20, 20, width, height, 0)
        wait(
            lambda: width - 350 < site.seen["width"] <= width
            and height - 200 < site.seen["height"] <= height,
            15,
            f"the chat page did not follow a resize to {width}x{height}: {site.seen}",
        )
    assert wide, "the chat page reported no size"
    user32.ShowWindow(app.main, SW_MINIMIZE)
    wait(
        lambda: user32.IsIconic(app.main) or not user32.IsWindowVisible(app.main),
        15,
        "the window did not minimize",
    )
    # Starting the app again must hand over to the running one and restore it.
    second = subprocess.run([app.executable], timeout=30, check=False)
    assert second.returncode == 0, f"a second start exited with {second.returncode}"
    wait(
        lambda: user32.IsWindowVisible(app.main) and not user32.IsIconic(app.main),
        15,
        "the window was not restored",
    )
    assert app.process.poll() is None, "the running app exited"
    site.alive()


def forget_login_items():
    """A new Windows account has no Run key; the app must still start."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("SKIP  start without a Run key (would remove this account's login items)")
        return
    try:
        winreg.DeleteKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"
        )
    except FileNotFoundError:
        pass


def screenshot(name):
    script = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
        "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
        "[System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,"
        "[System.Drawing.Point]::Empty,$b.Size);"
        f"$i.Save('{(OUTPUT / (name + '.png')).resolve()}')"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], timeout=60, check=False)


def main():
    executable = str(pathlib.Path(sys.argv[1]).resolve(strict=True))
    OUTPUT.mkdir(exist_ok=True)
    user32.SetProcessDpiAwarenessContext(HWND(-4))
    site = Site()
    for base in ("APPDATA", "LOCALAPPDATA"):
        shutil.rmtree(pathlib.Path(os.environ[base]) / IDENTIFIER, ignore_errors=True)
    profile = pathlib.Path(os.environ["APPDATA"]) / IDENTIFIER
    profile.mkdir(parents=True)
    service = {
        "id": "synthetic",
        "provider": "synology-chatplus",
        "name": "Synthetic",
        "url": site.url,
        "enabled": True,
    }
    settings = {
        "onboardingCompleted": True,
        "serviceSchema": 1,
        "serverUrl": site.url,
        "activeService": "synthetic",
        "automaticUpdates": False,
        "services": [service],
    }
    (profile / "settings.json").write_text(json.dumps({"settings": settings}))

    new_tab = {"target": "_blank"}
    cases = [
        ("plain link", lambda a: download(a, site, PREFIX + "plain.zip", {})),
        (
            "download attribute",
            lambda a: download(
                a, site, PREFIX + "attribute.zip", {"download": PREFIX + "attribute.zip"}
            ),
        ),
        ("new-tab link", lambda a: download(a, site, PREFIX + "tab.zip", new_tab)),
        ("new-tab PDF", lambda a: download(a, site, PREFIX + "tab.pdf", new_tab)),
        (
            "new-tab link with download attribute",
            lambda a: download(
                a, site, PREFIX + "both.zip", {**new_tab, "download": PREFIX + "both.zip"}
            ),
        ),
        (
            "blob",
            lambda a: download(
                a,
                site,
                PREFIX + "blob.zip",
                {"download": PREFIX + "blob.zip"},
                BLOB.decode(),
                BLOB,
            ),
        ),
        ("cancelled Save As", lambda a: cancelled(a, site)),
        ("link to another site", lambda a: external(a, site)),
        ("resize, minimize and restore", lambda a: lifecycle(a, site)),
    ]
    failed = []
    app = None
    forget_login_items()
    try:
        app = App(executable, site)
        wait(lambda: site.seen["at"], 60, "the chat page did not load")
        print("PASS  start and load the service", flush=True)
        for number, (name, case) in enumerate(cases, 1):
            try:
                case(app)
                print(f"PASS  {name}", flush=True)
            except Exception as error:
                failed.append(name)
                print(f"FAIL  {name}: {error}", flush=True)
                if not isinstance(error, AssertionError):
                    traceback.print_exc()
                print(f"      windows: {app.describe(app.windows())}", flush=True)
                screenshot(f"{number:02}-failed")
                app.clean()
    except Exception as error:
        failed.append("start")
        print(f"FAIL  start: {error}", flush=True)
        if app:
            screenshot("00-start")
    finally:
        if app:
            app.stop()
        for file in downloads().glob(PREFIX + "*"):
            file.unlink(missing_ok=True)
    if failed:
        print(f"{len(failed)} failed: {', '.join(failed)}")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
