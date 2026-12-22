#!/usr/bin/env python3
"""Footswitch capture for the scan station (ADR-0007).

Switch 1 = new comic: creates {SCAN_DIR}/erfassung/<uuid>/.   Switch 2 = photo into the open folder.
A folder is closed by the next press of switch 1 or after IDLE_CLOSE_S without a photo: the first and the last
photo become neu/<uuid>.pdf (two pages), which comics-scan-sync uploads under the same uuid. The folder keeps its
name until comics-folder-rename knows the comic and renames it to the shop handle. Needs python3-evdev, fswebcam
or gphoto2, and img2pdf. Runs as the scan user (systemd unit comics-pedal).

  comics_pedal.py                run the service
"""

from __future__ import annotations

import glob
import json
import logging
import os
import queue
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("comics_pedal")

SCAN_DIR = Path(os.environ.get("COMICS_SCAN_DIR", "/srv/scans"))
IDLE_CLOSE_S = float(os.environ.get("COMICS_PEDAL_IDLE_CLOSE_S", "300"))
DEBOUNCE_S = 0.25        # one press may arrive on the keyboard and the mouse node; a quick second tap still counts
EV_KEY = 1               # evdev.ecodes.EV_KEY
# The pedals are told apart by the key they send: left = 1, right = 2, main keyboard or keypad.
KEY_ACTIONS = {2: "neu", 79: "neu", 3: "foto", 80: "foto"}   # KEY_1, KEY_KP1 / KEY_2, KEY_KP2
# Pedals that send the same factory key (both "B") are told apart by their USB port instead, "1.4=neu,1.2=foto":
# the port path after the bus, as in /sys ("1.4" = root port 1, hub port 4). A key from KEY_ACTIONS still wins.
PORT_ACTIONS = dict(item.split("=", 1) for item in os.environ.get("COMICS_PEDAL_PORT_ACTIONS", "").split(",")
                    if "=" in item)
KEYBOARD_KEYS = 256      # evdev codes below this are keyboard keys; mouse buttons start at 272
STATUS_PORT = int(os.environ.get("COMICS_PEDAL_PORT", "8099"))
CANON_FORMAT = "Medium Fine JPEG"   # 3088x2056, about the size the shop and the recognition need: no conversion
CANON_ROTATE = os.environ.get("COMICS_CANON_ROTATE", "90")   # clockwise; the Canon lies landscape over the comic
MAX_HEFTE = 200                     # comics kept in the station view since the service started
WEBCAM = os.environ.get("COMICS_WEBCAM", "/dev/video0")
VENDOR, PRODUCT = 0x3553, 0xB001          # PCsensor FootSwitch
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SOUNDS = {  # freedesktop sound theme, installed with the desktop
    "neu": "message", "foto": "camera-shutter", "zu": "complete", "fehler": "dialog-warning",
}


class CameraHint(Exception):
    """The camera works but is set up wrong; the message tells the person at the station what to change."""


class CanonSession:
    """Keeps the Canon open between photos (python-gphoto2). Every `gphoto2` call on the command line opens a new
    USB session and sets the camera up again, that is most of the seconds per photo. Here the session stays open
    while photos are taken and is released after `idle_s` without one, so the command line (and a camera that went to
    sleep) keep working. Without python3-gphoto2 `available()` is False and shoot() uses the command line."""

    def __init__(self, idle_s: float = 120.0, clock=time.monotonic):
        self.idle_s, self.clock = idle_s, clock
        self.gp = None
        self.tried = False
        self.cam = self.ctx = None
        self.last = 0.0
        self.use_card = False        # RAM target failed once: stay on the SD card until the session is released

    def available(self) -> bool:
        if not self.tried:
            self.tried = True
            try:
                import gphoto2
                self.gp = gphoto2
            except ImportError:
                self.gp = None
        return self.gp is not None

    def _set(self, cfg, name: str, pick) -> None:
        gp = self.gp
        w = gp.check_result(gp.gp_widget_get_child_by_name(cfg, name))
        choices = [gp.check_result(gp.gp_widget_get_choice(w, i)) for i in range(gp.check_result(gp.gp_widget_count_choices(w)))]
        gp.check_result(gp.gp_widget_set_value(w, choices[pick(choices)]))

    def _open(self) -> None:
        gp = self.gp
        self.ctx = gp.gp_context_new()
        cam = gp.check_result(gp.gp_camera_new())
        gp.check_result(gp.gp_camera_init(cam, self.ctx))
        cfg = gp.check_result(gp.gp_camera_get_config(cam, self.ctx))
        # The camera's internal RAM is the fast target (about 1.1 s per photo instead of 2.7 s: no SD write first).
        # If it fails once, the SD card is used until the session is released.
        ram = lambda cs: next((i for i, c in enumerate(cs) if "RAM" in c.upper() or "INTERN" in c.upper()), 0)
        card = lambda cs: next((i for i, c in enumerate(cs) if "CARD" in c.upper() or "KARTE" in c.upper()), 1)
        self._set(cfg, "capturetarget", card if self.use_card else ram)
        self._set(cfg, "imageformat", lambda cs: cs.index(CANON_FORMAT))           # the size we need, no conversion
        gp.check_result(gp.gp_camera_set_config(cam, cfg, self.ctx))
        self.cam = cam

    def close(self) -> None:
        if self.cam is not None:
            try:
                self.gp.check_result(self.gp.gp_camera_exit(self.cam, self.ctx))
            except Exception:                                                      # the camera may be gone already
                pass
        self.cam = None

    def tick(self) -> None:
        if self.cam is not None and self.clock() - self.last > self.idle_s:
            self.close()
            self.use_card = False

    def capture(self, target_dir: str) -> str:
        """Take a photo and download it as <target_dir>/raw.<ext>; returns the file. One retry with a fresh session
        (the camera may have gone to sleep). Raises gphoto2.GPhoto2Error-like errors as OSError."""
        gp = self.gp
        last_error = None
        for attempt in (1, 2):
            try:
                if self.cam is None:
                    self._open()
                path = gp.check_result(gp.gp_camera_capture(self.cam, gp.GP_CAPTURE_IMAGE, self.ctx))
                # (with the RAM target the photo is already transferred; file_get below then costs nothing)
                ext = os.path.splitext(path.name)[1].lower() or ".jpg"
                f = gp.check_result(gp.gp_camera_file_get(self.cam, path.folder, path.name, gp.GP_FILE_TYPE_NORMAL, self.ctx))
                out = os.path.join(target_dir, "raw" + ext)
                gp.check_result(gp.gp_file_save(f, out))
                try:
                    gp.check_result(gp.gp_camera_file_delete(self.cam, path.folder, path.name, self.ctx))
                except Exception as e:                                             # a full card is worse than this
                    log.warning("could not delete %s on the camera: %s", path.name, e)
                self.last = self.clock()
                return out
            except Exception as e:
                last_error = e
                log.warning("camera session failed (try %d): %s", attempt, e)
                self.close()
                if not self.use_card:
                    log.warning("switching to the SD card as capture target")
                self.use_card = True
        raise OSError(f"Canon: {last_error}")


CANON = CanonSession()


# --- capture ------------------------------------------------------------------------------------------------
def shoot(path: str, run=subprocess.run, canon_session: CanonSession | None = None) -> str | None:
    """One photo to `path`: the Canon if gphoto2 sees one, otherwise the webcam.

    Returns "Canon" or "Webcam" for the camera that took it, None if it failed. A Canon that fails is a failure,
    never a silent webcam photo. Raises CameraHint for a fixable setting."""
    try:
        det = run(["gphoto2", "--auto-detect"], capture_output=True, text=True, timeout=15)
        canon = any(line.strip() for line in det.stdout.splitlines()[2:])
    except (OSError, subprocess.TimeoutExpired):
        canon = False
    try:
        if not canon:
            run(["fswebcam", "-d", WEBCAM, "-r", "1280x720", "--no-banner", "--skip", "8", "--jpeg", "92", path],
                capture_output=True, text=True, timeout=30, check=True)
        else:
            tmp = tempfile.mkdtemp(prefix="comics-pedal-")
            session = canon_session if canon_session is not None else CANON
            try:
                if session.available():
                    session.capture(tmp)                         # open session: no setup, no detect per photo
                else:
                    # command line fallback. Save to the SD card (the 450D's RAM target fails now and then) and in
                    # the size we need, so no conversion is needed. gphoto2 downloads into a temp file in the
                    # working directory: the service's cwd (/) is read-only.
                    run(["gphoto2", "--quiet", "--set-config", "capturetarget=1", "--set-config",
                         f"imageformat={CANON_FORMAT}"], capture_output=True, text=True, timeout=30, cwd=tmp)
                    run(["gphoto2", "--quiet", "--capture-image-and-download", "--filename", f"{tmp}/raw.%C",
                         "--force-overwrite"], capture_output=True, text=True, timeout=60, check=True, cwd=tmp)
                found = sorted(glob.glob(f"{tmp}/raw.*"))
                if not found:                                    # gphoto2 exits 0 even when the download fails
                    raise CameraHint("Kamera hat ausgelöst, aber das Bild kam nicht an (USB-Kabel prüfen)")
                raw = found[0]
                if not raw.lower().endswith((".jpg", ".jpeg")):
                    raise CameraHint("Kamera auf JPEG stellen (Menü: Qualität → JPEG, kein RAW)")
                if CANON_ROTATE in ("90", "180", "270"):
                    # lossless (no re-encoding) and fast; -trim drops the few edge pixels that are not a full block
                    run(["jpegtran", "-rotate", CANON_ROTATE, "-trim", "-copy", "all", "-outfile", path, raw],
                        capture_output=True, timeout=30, check=True)
                else:
                    shutil.move(raw, path)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        return ("Canon" if canon else "Webcam") if os.path.getsize(path) > 0 else None
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("photo failed: %s", e)
        return None


def build_pdf(first: str, last: str, out: str, run=subprocess.run) -> None:
    """Two-page PDF: cover = first photo, back = last photo."""
    run(["img2pdf", first, last, "-o", out], check=True, capture_output=True, timeout=120)


# --- session (pure logic, no hardware) ----------------------------------------------------------------------
class Session:
    """Readers (status, photo) never take `lock`: a photo holds it for seconds. Writers replace lists instead of
    changing them in place, so a reader always sees a consistent snapshot."""

    def __init__(self, base: Path, shoot=shoot, make_pdf=build_pdf, notify=lambda event: None, clock=time.monotonic,
                 idle_close_s: float = IDLE_CLOSE_S, wall=time.time, on_idle=lambda: None):
        self.base, self.shoot, self.make_pdf, self.notify, self.clock = Path(base), shoot, make_pdf, notify, clock
        self.wall, self.on_idle = wall, on_idle
        self.jobs: queue.Queue = queue.Queue()                  # switch presses, worked off in order by one thread
        self.queued = 0                                         # presses not finished yet (waiting + running)
        self.qlock = threading.Lock()
        self.idle = idle_close_s
        self.folder: Path | None = None
        self.photos: list[Path] = []
        self.touched = 0.0
        self.hefte: list[dict] = []                             # closed comics since start, newest first
        self.files: dict[str, list[str]] = {}                   # comic -> photo file names, for the station view
        self.hint: str | None = None
        self.camera: str | None = None                          # camera of the last good photo
        self.busy = False                                       # a photo is being taken right now
        self.switches = "fehlen"                                # fehlen | bereit (set by run())
        self.lock = threading.RLock()

    def _dir(self, name: str) -> Path:
        d = self.base / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    # --- switch presses never wait for the camera: they are queued and worked off in order ----------------------
    def start_worker(self) -> None:
        threading.Thread(target=self._work, daemon=True, name="comics-pedal-worker").start()

    def enqueue(self, kind: str) -> None:
        """kind: "neu" or "foto". Returns at once; a quick second tap is a second photo right behind the first."""
        with self.qlock:
            self.queued += 1
        self.jobs.put(kind)

    def _work(self) -> None:
        while True:
            kind = self.jobs.get()
            try:
                {"neu": self.press_new, "foto": self.press_photo}[kind]()
            except Exception:                                   # one bad press must not stop the worker
                log.exception("press %s failed", kind)
                self.notify("fehler")
            finally:
                with self.qlock:
                    self.queued -= 1

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Waits until all queued presses are done (tests, shutdown)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.queued == 0:
                return True
            time.sleep(0.01)
        return False

    def press_new(self) -> None:
        with self.lock:
            if self.folder is not None and not self.photos:     # nobody shot anything yet: keep this one
                self.touched = self.clock()
                self.notify("neu")
                return
            self.close()
            folder = self._dir("erfassung") / str(uuid.uuid4())
            folder.mkdir()
            self.photos, self.touched, self.folder = [], self.clock(), folder
            self.notify("neu")

    def press_photo(self) -> None:
        with self.lock:
            if self.folder is None:
                self.notify("fehler")                           # first switch 1, else two comics get mixed up
                return
            target = self.folder / f"foto-{len(self.photos) + 1:03d}.jpg"
            self.busy = True
            try:
                ok = self.shoot(str(target))
                self.hint = None
            except CameraHint as e:
                ok, self.hint = False, str(e)
                log.warning("camera: %s", e)
            finally:
                self.busy = False
            if ok:
                if isinstance(ok, str):
                    self.camera = ok
                self.photos = self.photos + [target]
                self.files[self.folder.name] = [p.name for p in self.photos]
                self.touched = self.clock()
                self.notify("foto")
            else:
                target.unlink(missing_ok=True)
                self.notify("fehler")

    def tick(self) -> None:
        if not self.lock.acquire(blocking=False):               # a photo is being taken: nothing to close now
            return
        try:
            if self.folder is not None and self.clock() - self.touched >= self.idle:
                self.close()
            self.on_idle()
        finally:
            self.lock.release()

    def close(self) -> None:
        """Finish the open folder: PDF into neu/, or fehler/ if fewer than two photos."""
        if self.folder is None:
            return
        folder, photos = self.folder, self.photos
        self.folder, self.photos = None, []
        if not photos:
            shutil.rmtree(folder, ignore_errors=True)
            return
        if len(photos) < 2:
            shutil.move(str(folder), str(self._dir("fehler") / folder.name))
            self._remember(folder.name, len(photos), "zu_wenig")
            self.notify("fehler")
            return
        out = self._dir("neu") / f"{folder.name}.pdf"
        part = out.with_name(out.name + ".part")                # the sync only globs *.pdf
        try:
            self.make_pdf(str(photos[0]), str(photos[-1]), str(part))
            os.replace(part, out)
        except (OSError, subprocess.SubprocessError) as e:
            log.error("pdf for %s failed: %s", folder.name, e)
            part.unlink(missing_ok=True)
            shutil.move(str(folder), str(self._dir("fehler") / folder.name))
            self._remember(folder.name, len(photos), "pdf_fehler")
            self.notify("fehler")
            return
        self._remember(folder.name, len(photos), None)
        self.notify("zu")

    def _remember(self, name: str, photos: int, fehler: str | None) -> None:
        self.hefte = ([{"name": name, "fotos": photos, "zu": int(self.wall()), "fehler": fehler}]
                      + self.hefte)[:MAX_HEFTE]
        self.files = {h["name"]: self.files.get(h["name"], []) for h in self.hefte}

    def status(self) -> dict:
        folder, photos = self.folder, self.photos                # one snapshot, see the class docstring
        if folder is None:
            nxt = "Schalter 1: neues Heft"
        elif not photos:
            nxt = "Schalter 2: Cover fotografieren"
        else:
            nxt = "Schalter 2: Rückseite (oder weiteres Foto), Schalter 1: nächstes Heft"
        return {"heft": folder.name if folder else None, "fotos": len(photos), "naechstes": nxt,
                "hefte": list(self.hefte), "hinweis": self.hint, "kamera": self.camera, "aufnahme": self.busy,
                "wartend": self.queued,
                "schalter": self.switches}

    def photo(self, n: int, name: str | None = None) -> Path | None:
        """n-th photo (1-based, -1 = last) of comic `name` (default: the open one), also after it was moved."""
        folder = self.folder
        name = name or (folder.name if folder else None)
        files = [p.name for p in self.photos] if folder is not None and name == folder.name else self.files.get(name)
        if not files:
            return None
        try:
            fname = files[n - 1] if n > 0 else files[n]
        except IndexError:
            return None
        for d in (self.base / "erfassung" / name, self.base / "fehler" / name, self.base / ".umbenannt" / name):
            if (d / fname).is_file():                           # .umbenannt/<id> links to hochgeladen/<handle>
                return d / fname
        return None


# --- switches -----------------------------------------------------------------------------------------------
class Debounce:
    """Per switch; `now` is the event's own timestamp, so presses queued during a photo keep their real spacing."""

    def __init__(self, seconds: float = DEBOUNCE_S, clock=time.monotonic):
        self.seconds, self.clock, self.last = seconds, clock, {}

    def ok(self, key: str, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        if key in self.last and now - self.last[key] < self.seconds:
            return False
        self.last[key] = now
        return True


def hub_port(phys: str) -> str | None:
    """'usb-0000:00:14.0-1.4/input0' -> '1.4'."""
    m = re.search(r"-(\d+(?:\.\d+)*)/input", phys or "")
    return m.group(1) if m else None


def extract_presses(events, port_action: str | None = None) -> list[tuple[str, float]]:
    """Events -> every press (value 1, no release/auto-repeat) as (action, time), oldest first. Key 1 or 2 give their
    action; any other keyboard key counts as `port_action` when the device sits on a port that is mapped."""
    presses = []
    for ev in events:
        if ev.type != EV_KEY or ev.value != 1:
            continue
        action = KEY_ACTIONS.get(ev.code) or (port_action if port_action and ev.code < KEYBOARD_KEYS else None)
        if action:
            presses.append((action, ev.timestamp()))
    return sorted(presses, key=lambda p: p[1])


def local_origin(origin: str | None) -> bool:
    """Origin of a page on this machine or in the private LAN (the review UI), not some website on the internet."""
    import ipaddress
    from urllib.parse import urlparse
    if not origin:
        return False
    host = urlparse(origin).hostname or ""
    if host in ("localhost", os.uname().nodename) or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


# --- status server (127.0.0.1 only, read by the upload page on this machine) --------------------------------
def start_status_server(session: Session, port: int = STATUS_PORT) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _headers(self, code: int, length: int = 0, cache: bool = False) -> None:
            self.send_response(code)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "X-Comics-Pedal")
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")   # photos never change
            self.send_header("Content-Length", str(length))

        def do_OPTIONS(self):  # noqa: N802 - http.server API
            self._headers(204)
            self.end_headers()

        def _send(self, code: int, body: bytes = b"", ctype: str = "application/json; charset=utf-8",
                  cache: bool = False) -> None:
            self._headers(code, len(body), cache)
            if body:
                self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/status.json":
                return self._send(200, json.dumps(session.status(), ensure_ascii=False).encode())
            m = re.fullmatch(r"(?:/heft/([0-9a-f-]{36}))?/foto/(-?\d+)\.jpg", path)
            p = session.photo(int(m.group(2)), m.group(1)) if m else None
            if p is None:
                return self._send(404)
            self._send(200, p.read_bytes(), "image/jpeg", cache=int(m.group(2)) > 0)

        def do_POST(self):  # noqa: N802
            # on-screen switches; the custom header forces a CORS preflight, so only pages on this LAN may press
            if self.headers.get("X-Comics-Pedal") != "1" or not local_origin(self.headers.get("Origin")):
                return self._send(403)
            kind = {"/neu": "neu", "/foto": "foto"}.get(self.path.split("?")[0])
            if kind is None:
                return self._send(404)
            session.enqueue(kind)                               # the page does not wait for the camera
            self._send(202, json.dumps(session.status(), ensure_ascii=False).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --- hardware loop (not unit-tested, needs the pedals) ------------------------------------------------------
def play(event: str) -> None:
    sound = SOUNDS.get(event)
    path = f"/usr/share/sounds/freedesktop/stereo/{sound}.oga" if sound else ""
    if not path or not os.path.exists(path):
        return
    env = dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}")
    try:
        subprocess.Popen(["paplay", path], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def find_switches() -> list:
    """All PCsensor FootSwitch interfaces (one device with two pedals, or two devices with one pedal each)."""
    from evdev import InputDevice, list_devices
    found = []
    for p in list_devices():
        try:
            d = InputDevice(p)
        except OSError:
            continue
        if (d.info.vendor, d.info.product) == (VENDOR, PRODUCT):
            found.append(d)
        else:
            d.close()
    return found


def pressed(devs: list, timeout: float = 1.0) -> list[tuple[str, float]]:
    """Waits up to `timeout` for input, returns all presses since the last call (see extract_presses)."""
    by_fd = {d.fd: d for d in devs}
    ready, _, _ = select.select(list(by_fd), [], [], timeout)
    presses = []
    for fd in ready:
        try:
            events = list(by_fd[fd].read())
        except BlockingIOError:
            continue
        presses.extend(extract_presses(events, PORT_ACTIONS.get(hub_port(by_fd[fd].phys))))
    return sorted(presses, key=lambda p: p[1])


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    session = Session(SCAN_DIR, notify=play, on_idle=CANON.tick)
    session.start_worker()
    start_status_server(session)
    debounce = Debounce()
    while True:
        devs = find_switches()
        if not devs:
            session.switches = "fehlen"
            session.tick()
            log.info("waiting for the footswitch")
            time.sleep(5)
            continue
        for d in devs:
            try:
                d.grab()                                        # nothing may be typed into the desktop
            except OSError as e:
                log.warning("grab failed: %s", e)
        try:
            session.switches = "bereit"
            log.info("running: key 1 = new comic, key 2 = photo, ports %s (%d device(s), at %s)", PORT_ACTIONS or "-",
                     len(devs), sorted({hub_port(d.phys) or "?" for d in devs}))
            while True:
                for action, t in pressed(devs):                 # every tap counts, also those queued during a photo
                    if debounce.ok(action, t):
                        session.enqueue(action)
                session.tick()
        except OSError as e:                                    # unplugged: look again
            log.warning("switch lost: %s", e)
            session.switches = "fehlen"
            session.tick()
        finally:
            for d in devs:
                try:
                    d.close()
                except OSError:
                    pass
            time.sleep(2)


if __name__ == "__main__":
    run()
