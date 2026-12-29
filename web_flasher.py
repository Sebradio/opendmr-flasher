#!/usr/bin/env python3
"""Serveur web local pour opendmr-flasher (Baofeng DM-32 / DM-32UV)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import serial.tools.list_ports
except ImportError:
    serial = None  # type: ignore[assignment]

GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/va3bpf/OpenDMR/releases/latest"
APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"
DEFAULT_RELEASE_DIR = APP_DIR / "release"
DEFAULT_BACKUP_DIR = APP_DIR / "backup"


def is_valid_release_dir(path: Path) -> bool:
    return (
        (path / "opendmr.bin").is_file()
        and (path / "opendmr_data.bin").is_file()
        and (path / "tools" / "backup" / "dm32_dump.py").is_file()
    )


def find_release_dir() -> Path | None:
    candidates = [APP_DIR, DEFAULT_RELEASE_DIR]
    if DEFAULT_RELEASE_DIR.is_dir():
        for p in sorted(DEFAULT_RELEASE_DIR.iterdir(), reverse=True):
            if p.is_dir():
                candidates.append(p)
                for sub in p.iterdir():
                    if sub.is_dir():
                        candidates.append(sub)
    for p in APP_DIR.iterdir():
        if p.is_dir():
            candidates.append(p)
    for c in candidates:
        if is_valid_release_dir(c):
            return c
    return None


def read_local_version(release_dir: Path | None) -> str | None:
    if not release_dir:
        return None
    vfile = release_dir / "VERSION.txt"
    if vfile.is_file():
        first_line = vfile.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
        if first_line:
            return first_line
    m = re.search(r"OpenDMR-([0-9]+\.[0-9]+\.[0-9]+[^\s/\\]*)", str(release_dir))
    return f"v{m.group(1)}" if m else release_dir.name


def files_identical(a: Path, b: Path) -> bool:
    if not a.is_file() or not b.is_file() or a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as fa, b.open("rb") as fb:
        while True:
            ca = fa.read(65536)
            cb = fb.read(65536)
            if ca != cb:
                return False
            if not ca:
                return True


def backup_status() -> dict:
    p1 = DEFAULT_BACKUP_DIR / "program-1.bin"
    p2 = DEFAULT_BACKUP_DIR / "program-2.bin"
    d1 = DEFAULT_BACKUP_DIR / "data-1.bin"
    d2 = DEFAULT_BACKUP_DIR / "data-2.bin"
    prog_ok = files_identical(p1, p2)
    data_ok = files_identical(d1, d2)
    return {
        "ok": prog_ok and data_ok,
        "program_ok": prog_ok,
        "data_ok": data_ok,
        "program_1": p1.is_file(),
        "program_2": p2.is_file(),
        "data_1": d1.is_file(),
        "data_2": d2.is_file(),
        "backup_dir": str(DEFAULT_BACKUP_DIR),
    }


def detect_com_ports() -> list[dict]:
    if serial is None:
        return []
    ports = []
    keywords = ("ch340", "ftdi", "cp210", "usb-serial", "usb serial", "uart")
    for p in serial.tools.list_ports.comports():
        desc = p.description or ""
        blocked_pl2303 = "not prolific" in desc.lower()
        likely = (not blocked_pl2303) and any(k in desc.lower() for k in keywords)
        ports.append({
            "device": p.device,
            "description": desc,
            "likely": likely,
            "blocked_pl2303": blocked_pl2303,
        })
    ports.sort(key=lambda x: (not x["likely"], x["blocked_pl2303"], x["device"]))
    return ports


class TaskManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.running = False
        self.label = ""
        self.returncode: int | None = None
        self.logs: list[str] = []
        self._proc: subprocess.Popen | None = None

    def append(self, line: str) -> None:
        with self._lock:
            self.logs.append(line)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]

    def snapshot(self, since: int = 0) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "label": self.label,
                "returncode": self.returncode,
                "total_logs": len(self.logs),
                "logs": self.logs[since:],
            }

    def start_subprocess(self, label: str, cwd: Path, args: list[str]) -> tuple[bool, str]:
        with self._lock:
            if self.running:
                return False, "Une tâche est déjà en cours."
            self.running = True
            self.label = label
            self.returncode = None
            self.logs = [f"=== {label} ===", f"> python -u {' '.join(args)}"]

        def worker() -> None:
            cmd = [sys.executable, "-u", *args]
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(cwd),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                )
                with self._lock:
                    self._proc = proc
                assert proc.stdout is not None
                buf = bytearray()
                while True:
                    ch = proc.stdout.read(1)
                    if not ch:
                        if buf:
                            self.append(buf.decode("utf-8", errors="replace").rstrip())
                        break
                    if ch in (b"\n", b"\r"):
                        text = buf.decode("utf-8", errors="replace").rstrip()
                        buf.clear()
                        if text:
                            self.append(text)
                    else:
                        buf.extend(ch)
                rc = proc.wait()
                with self._lock:
                    self.returncode = rc
                    self.running = False
                    self._proc = None
                self.append(f"=== Terminé (code {rc}) ===")
            except Exception as exc:
                with self._lock:
                    self.returncode = 1
                    self.running = False
                    self._proc = None
                self.append(f"Erreur d'exécution : {exc}")

        threading.Thread(target=worker, daemon=True).start()
        return True, "Démarré"

    def start_download(self) -> tuple[bool, str]:
        with self._lock:
            if self.running:
                return False, "Une tâche est déjà en cours."
            self.running = True
            self.label = "Téléchargement de la dernière release OpenDMR"
            self.returncode = None
            self.logs = ["=== Connexion à github.com/va3bpf/OpenDMR ==="]

        def worker() -> None:
            rc = 1
            try:
                req = urllib.request.Request(
                    GITHUB_LATEST_RELEASE_API,
                    headers={"User-Agent": "OpenDMR-Flasher-Web/1.0"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                tag = data.get("tag_name", "inconnue")
                assets = data.get("assets", [])
                zip_asset = None
                sums_asset = None
                for a in assets:
                    name = a.get("name", "")
                    if re.fullmatch(r"OpenDMR-[0-9].*\.zip", name) and "timezone" not in name.lower():
                        zip_asset = a
                    elif name == "SHA256SUMS.txt":
                        sums_asset = a
                if not zip_asset:
                    raise RuntimeError(f"Archive OpenDMR-*.zip introuvable dans {tag}.")

                DEFAULT_RELEASE_DIR.mkdir(parents=True, exist_ok=True)
                zip_path = DEFAULT_RELEASE_DIR / zip_asset["name"]
                self.append(f"Release détectée : {tag} ({zip_asset['name']})")

                req_z = urllib.request.Request(
                    zip_asset["browser_download_url"],
                    headers={"User-Agent": "OpenDMR-Flasher-Web/1.0"},
                )
                with urllib.request.urlopen(req_z, timeout=60) as resp, zip_path.open("wb") as f:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    last_pct = -10
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total > 0:
                            pct = done * 100 // total
                            if pct >= last_pct + 10:
                                last_pct = pct
                                self.append(f"Téléchargement : {pct}% ({done // 1024} / {total // 1024} Ko)")

                if sums_asset:
                    req_s = urllib.request.Request(
                        sums_asset["browser_download_url"],
                        headers={"User-Agent": "OpenDMR-Flasher-Web/1.0"},
                    )
                    with urllib.request.urlopen(req_s, timeout=20) as resp_s:
                        sums_text = resp_s.read().decode("utf-8", errors="replace")
                    expected = None
                    for line in sums_text.splitlines():
                        parts = line.strip().split()
                        if len(parts) >= 2 and parts[-1].lstrip("*") == zip_path.name:
                            expected = parts[0].lower()
                            break
                    if expected:
                        h = hashlib.sha256()
                        with zip_path.open("rb") as f:
                            for chunk in iter(lambda: f.read(65536), b""):
                                h.update(chunk)
                        if h.hexdigest().lower() != expected:
                            raise RuntimeError("Vérification SHA256 échouée !")
                        self.append("SHA256 vérifié avec succès.")

                extract_dir = DEFAULT_RELEASE_DIR / zip_path.stem
                if extract_dir.exists():
                    shutil.rmtree(extract_dir)
                self.append(f"Extraction dans {extract_dir} ...")
                with zipfile.ZipFile(zip_path, "r") as zf:
                    zf.extractall(extract_dir)
                self.append("Extraction terminée avec succès !")
                rc = 0
            except Exception as exc:
                self.append(f"Erreur : {exc}")
                rc = 1
            finally:
                with self._lock:
                    self.returncode = rc
                    self.running = False
                self.append(f"=== Terminé (code {rc}) ===")

        threading.Thread(target=worker, daemon=True).start()
        return True, "Téléchargement démarré"

    def stop(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
                self.logs.append("=== Interrompu par l'utilisateur ===")


TASKS = TaskManager()
_UPSTREAM_CACHE: dict = {"ts": 0.0, "data": None}


def fetch_upstream(force: bool = False) -> dict:
    now = time.time()
    if not force and _UPSTREAM_CACHE["data"] and (now - _UPSTREAM_CACHE["ts"] < 300):
        return _UPSTREAM_CACHE["data"]
    try:
        req = urllib.request.Request(
            GITHUB_LATEST_RELEASE_API,
            headers={"User-Agent": "OpenDMR-Flasher-Web/1.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        res = {
            "ok": True,
            "tag": d.get("tag_name"),
            "name": d.get("name"),
            "published_at": d.get("published_at"),
            "html_url": d.get("html_url"),
        }
        _UPSTREAM_CACHE["ts"] = now
        _UPSTREAM_CACHE["data"] = res
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html_file = WEB_DIR / "index.html"
            if not html_file.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "web/index.html introuvable")
                return
            body = html_file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/status":
            qs = parse_qs(parsed.query)
            since = int(qs.get("since", ["0"])[0])
            rel = find_release_dir()
            try:
                import PIL  # noqa: F401
                has_pillow = True
            except ImportError:
                has_pillow = False
            self._send_json({
                "ports": detect_com_ports(),
                "release_dir": str(rel) if rel else None,
                "local_version": read_local_version(rel),
                "backup": backup_status(),
                "task": TASKS.snapshot(since),
                "dependencies": {"pyserial": serial is not None, "pillow": has_pillow},
            })
            return

        if parsed.path == "/api/upstream":
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] == "1"
            self._send_json(fetch_upstream(force=force))
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if self.path == "/api/download":
            ok, msg = TASKS.start_download()
            self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        if self.path == "/api/stop":
            TASKS.stop()
            self._send_json({"ok": True})
            return

        if self.path == "/api/action":
            action = body.get("action", "")
            port = str(body.get("port", "")).strip()
            safe_baud = bool(body.get("safe_baud", False))
            rel = find_release_dir()
            if not rel:
                self._send_json({"ok": False, "message": "Aucune release OpenDMR locale. Téléchargez-la d'abord."}, 400)
                return
            if not port:
                self._send_json({"ok": False, "message": "Sélectionnez un port COM valide."}, 400)
                return

            baud_args = ["--baud", "115200"] if safe_baud else []
            DEFAULT_BACKUP_DIR.mkdir(parents=True, exist_ok=True)

            mapping: dict[str, tuple[str, list[str]]] = {
                "backup_program_1": ("Backup PROGRAM 1/2", ["tools/backup/dm32_dump.py", port, "program", str(DEFAULT_BACKUP_DIR / "program-1.bin"), *baud_args]),
                "backup_program_2": ("Backup PROGRAM 2/2", ["tools/backup/dm32_dump.py", port, "program", str(DEFAULT_BACKUP_DIR / "program-2.bin"), *baud_args]),
                "backup_data_1": ("Backup DATA 1/2", ["tools/backup/dm32_dump.py", port, "data", str(DEFAULT_BACKUP_DIR / "data-1.bin"), *baud_args]),
                "backup_data_2": ("Backup DATA 2/2", ["tools/backup/dm32_dump.py", port, "data", str(DEFAULT_BACKUP_DIR / "data-2.bin"), *baud_args]),
                "flash_program": ("Flash Firmware (opendmr.bin à 0xC000)", ["tools/backup/dm32_dump.py", port, "program", "opendmr.bin", "--write", "--start", "0xC000", *baud_args]),
                "flash_data": ("Flash Data (opendmr_data.bin à 0x200000)", ["tools/backup/dm32_dump.py", port, "data", "opendmr_data.bin", "--write", "--start", "0x200000", *baud_args]),
                "fw_update": ("Mise à jour rapide (fw_update.py)", ["tools/debug/fw_update.py", "opendmr.bin", "--port", port, *baud_args]),
                "speedtest": ("Test vitesse câble (--speedtest)", ["tools/backup/dm32_dump.py", port, "program", "--speedtest"]),
                "restore_program": ("Restauration PROGRAM d'usine", ["tools/backup/dm32_dump.py", port, "program", str(DEFAULT_BACKUP_DIR / "program-1.bin"), "--write", *baud_args]),
                "restore_data": ("Restauration DATA d'usine", ["tools/backup/dm32_dump.py", port, "data", str(DEFAULT_BACKUP_DIR / "data-1.bin"), "--write", *baud_args]),
            }
            if action not in mapping:
                self._send_json({"ok": False, "message": f"Action inconnue : {action}"}, 400)
                return

            label, args = mapping[action]
            ok, msg = TASKS.start_subprocess(label, rel, args)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> int:
    port = 8765
    server = None
    for candidate in range(8765, 8780):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        print("Impossible de démarrer le serveur web local.")
        return 1

    url = f"http://127.0.0.1:{port}"
    print(f"OpenDMR Flasher Web démarré sur {url}")
    print("Appuyez sur Ctrl+C pour arrêter le serveur.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt du serveur.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
