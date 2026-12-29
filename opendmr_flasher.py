#!/usr/bin/env python3
"""Assistant interactif pour sauvegarder et flasher un Baofeng DM-32 / DM-32UV avec OpenDMR."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

try:
    import serial.tools.list_ports
except ImportError:
    serial = None  # type: ignore[assignment]

GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/va3bpf/OpenDMR/releases/latest"
APP_DIR = Path(__file__).resolve().parent
DEFAULT_RELEASE_DIR = APP_DIR / "release"
DEFAULT_BACKUP_DIR = APP_DIR / "backup"

# Active les couleurs ANSI dans le terminal Windows
if os.name == "nt":
    os.system("")


class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"


def banner() -> None:
    print(f"\n{C.CYAN}{C.BOLD}=== OpenDMR Flasher Helper (Baofeng DM-32 / DM-32UV) ==={C.RESET}")
    print(f"{C.DIM}Basé sur https://github.com/va3bpf/OpenDMR/blob/develop/docs/installation.en.md{C.RESET}\n")


def is_valid_release_dir(path: Path) -> bool:
    return (
        (path / "opendmr.bin").is_file()
        and (path / "opendmr_data.bin").is_file()
        and (path / "tools" / "backup" / "dm32_dump.py").is_file()
    )


def find_release_dir() -> Path | None:
    candidates = [
        APP_DIR,
        DEFAULT_RELEASE_DIR,
    ]
    if DEFAULT_RELEASE_DIR.is_dir():
        candidates.extend(p for p in DEFAULT_RELEASE_DIR.iterdir() if p.is_dir())
    for p in APP_DIR.iterdir():
        if p.is_dir():
            candidates.append(p)
    for c in candidates:
        if is_valid_release_dir(c):
            return c
    return None


def download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "OpenDMR-Flasher-Helper/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)
            downloaded += len(chunk)
            if total > 0:
                pct = downloaded * 100 // total
                print(f"\r  Téléchargement : {pct:3d}% ({downloaded // 1024} / {total // 1024} Ko)", end="", flush=True)
    print()


def verify_sha256(zip_path: Path, sums_text: str) -> bool:
    expected = None
    for line in sums_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == zip_path.name:
            expected = parts[0].lower()
            break
    if not expected:
        return True  # Pas d'entrée trouvée, on ne bloque pas
    h = hashlib.sha256()
    with zip_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != expected:
        print(f"{C.RED}Erreur SHA256 ! Attendu: {expected}, obtenu: {actual}{C.RESET}")
        return False
    print(f"{C.GREEN}SHA256 vérifié avec succès.{C.RESET}")
    return True


def download_latest_release() -> Path | None:
    print(f"{C.CYAN}Récupération de la dernière release OpenDMR sur GitHub...{C.RESET}")
    req = urllib.request.Request(GITHUB_LATEST_RELEASE_API, headers={"User-Agent": "OpenDMR-Flasher-Helper/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"{C.RED}Impossible de contacter GitHub : {exc}{C.RESET}")
        return None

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
        print(f"{C.RED}Archive OpenDMR-*.zip introuvable dans la release {tag}.{C.RESET}")
        return None

    DEFAULT_RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DEFAULT_RELEASE_DIR / zip_asset["name"]
    print(f"Release détectée : {C.BOLD}{tag}{C.RESET} ({zip_asset['name']})")
    download_file(zip_asset["browser_download_url"], zip_path)

    if sums_asset:
        try:
            req_s = urllib.request.Request(sums_asset["browser_download_url"], headers={"User-Agent": "OpenDMR-Flasher-Helper/1.0"})
            with urllib.request.urlopen(req_s, timeout=20) as resp_s:
                sums_text = resp_s.read().decode("utf-8", errors="replace")
            if not verify_sha256(zip_path, sums_text):
                return None
        except Exception as exc:
            print(f"{C.YELLOW}Avertissement : vérification SHA256 ignorée ({exc}).{C.RESET}")

    extract_dir = DEFAULT_RELEASE_DIR / zip_path.stem
    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    print(f"Extraction dans {extract_dir} ...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    if is_valid_release_dir(extract_dir):
        return extract_dir
    for sub in extract_dir.iterdir():
        if sub.is_dir() and is_valid_release_dir(sub):
            return sub

    print(f"{C.RED}L'archive extraite ne contient pas les fichiers attendus.{C.RESET}")
    return None


def ensure_release_dir() -> Path | None:
    rel = find_release_dir()
    if rel:
        print(f"{C.GREEN}Dossier OpenDMR trouvé :{C.RESET} {rel}")
        return rel

    print(f"{C.YELLOW}Aucun dossier OpenDMR dézippé trouvé localement.{C.RESET}")
    print("  1) Télécharger automatiquement la dernière release depuis GitHub")
    print("  2) Indiquer le chemin d'un dossier OpenDMR déjà dézippé")
    choice = input("Choix [1/2] : ").strip() or "1"
    if choice == "1":
        return download_latest_release()
    custom = input("Chemin du dossier OpenDMR : ").strip().strip('"')
    p = Path(custom)
    if is_valid_release_dir(p):
        return p
    print(f"{C.RED}Dossier invalide (opendmr.bin, opendmr_data.bin ou tools/backup/dm32_dump.py manquant).{C.RESET}")
    return None


def detect_com_ports() -> list[tuple[str, str, bool, bool]]:
    if serial is None:
        return []
    ports = []
    keywords = ("ch340", "ftdi", "cp210", "usb-serial", "usb serial", "uart")
    for p in serial.tools.list_ports.comports():
        desc = p.description or ""
        blocked_pl2303 = "not prolific" in desc.lower()
        likely = (not blocked_pl2303) and any(k in desc.lower() for k in keywords)
        ports.append((p.device, desc, likely, blocked_pl2303))
    ports.sort(key=lambda x: (not x[2], x[3], x[0]))
    return ports


def select_com_port(current: str | None = None) -> str:
    ports = detect_com_ports()
    if ports:
        print(f"\n{C.CYAN}Ports COM détectés :{C.RESET}")
        likely_ports = [p for p in ports if p[2]]
        for idx, (dev, desc, likely, blocked_pl2303) in enumerate(ports, 1):
            if blocked_pl2303:
                tag = f" {C.RED}[PL2303 clone bloqué par pilote Windows !]{C.RESET}"
            elif likely:
                tag = f" {C.GREEN}[Câble radio probable]{C.RESET}"
            else:
                tag = ""
            print(f"  {idx}) {C.BOLD}{dev}{C.RESET} - {desc}{tag}")
        default_dev = current or (likely_ports[0][0] if len(likely_ports) == 1 else ports[0][0])
        raw = input(f"Choisissez un numéro ou saisissez le port [{default_dev}] : ").strip()
        if not raw:
            return default_dev
        if raw.isdigit() and 1 <= int(raw) <= len(ports):
            return ports[int(raw) - 1][0]
        return raw.upper()

    default_dev = current or "COM6"
    raw = input(f"Saisissez le port COM (ex: COM6) [{default_dev}] : ").strip()
    return (raw or default_dev).upper()


def check_dependencies() -> bool:
    if serial is None:
        print(f"{C.RED}Erreur : le module 'pyserial' n'est pas installé.{C.RESET}")
        print(f"Installez-le avec : {C.BOLD}python -m pip install pyserial pillow{C.RESET}")
        return False
    try:
        import PIL  # noqa: F401
    except ImportError:
        print(f"{C.YELLOW}Note : 'pillow' n'est pas installé (optionnel, affiche du texte sur l'écran de la radio).{C.RESET}")
    return True


def run_tool(release_dir: Path, args: list[str]) -> int:
    cmd = [sys.executable, "-u", *args]
    print(f"\n{C.DIM}> {' '.join(cmd)}{C.RESET}\n")
    proc = subprocess.run(cmd, cwd=str(release_dir))
    return proc.returncode


def wait_radio_off_prompt(step_title: str) -> None:
    print(f"\n{C.YELLOW}{C.BOLD}>>> {step_title}{C.RESET}")
    print("  1. Vérifiez que la radio est ÉTEINTE et le câble bien enfoncé.")
    print("  2. Appuyez sur Entrée pour lancer la commande.")
    print("  3. Dès que 'switch the radio on now (within 30 s)' apparaît,")
    print("     ALLUMEZ la radio dans les 30 s SANS appuyer sur aucune touche.")
    input(f"{C.CYAN}Appuyez sur Entrée quand vous êtes prêt...{C.RESET}")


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


def do_backup(release_dir: Path, port: str, safe_baud: bool) -> None:
    DEFAULT_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    baud_args = ["--baud", "115200"] if safe_baud else []

    steps = [
        ("program", DEFAULT_BACKUP_DIR / "program-1.bin", "Lecture 1/2 de la flash PROGRAM (~1 min)"),
        ("program", DEFAULT_BACKUP_DIR / "program-2.bin", "Lecture 2/2 de la flash PROGRAM (~1 min)"),
        ("data", DEFAULT_BACKUP_DIR / "data-1.bin", "Lecture 1/2 de la flash DATA (~13 min)"),
        ("data", DEFAULT_BACKUP_DIR / "data-2.bin", "Lecture 2/2 de la flash DATA (~13 min)"),
    ]

    for chip, out_file, title in steps:
        wait_radio_off_prompt(title)
        rc = run_tool(release_dir, ["tools/backup/dm32_dump.py", port, chip, str(out_file), *baud_args])
        if rc != 0:
            print(f"{C.RED}Échec lors de '{title}' (code {rc}). Éteignez la radio et réessayez.{C.RESET}")
            return
        print(f"{C.GREEN}Terminé. Éteignez la radio maintenant.{C.RESET}")

    ok_prog = files_identical(DEFAULT_BACKUP_DIR / "program-1.bin", DEFAULT_BACKUP_DIR / "program-2.bin")
    ok_data = files_identical(DEFAULT_BACKUP_DIR / "data-1.bin", DEFAULT_BACKUP_DIR / "data-2.bin")

    print("\n--- Vérification des sauvegardes ---")
    print(f"  program : {C.GREEN + 'IDENTIQUES (OK)' if ok_prog else C.RED + 'DIFFÉRENTS (REFAIRE !)'}{C.RESET}")
    print(f"  data    : {C.GREEN + 'IDENTIQUES (OK)' if ok_data else C.RED + 'DIFFÉRENTS (REFAIRE !)'}{C.RESET}")
    if ok_prog and ok_data:
        print(f"\n{C.GREEN}{C.BOLD}Backup complet validé dans : {DEFAULT_BACKUP_DIR}{C.RESET}")
        print("Copiez ce dossier en lieu sûr (avec le numéro de série de la radio).")


def has_valid_backup() -> bool:
    return (
        files_identical(DEFAULT_BACKUP_DIR / "program-1.bin", DEFAULT_BACKUP_DIR / "program-2.bin")
        and files_identical(DEFAULT_BACKUP_DIR / "data-1.bin", DEFAULT_BACKUP_DIR / "data-2.bin")
    )


def do_initial_flash(release_dir: Path, port: str, safe_baud: bool, skip_backup: bool = False) -> None:
    if not skip_backup and not has_valid_backup():
        print(f"\n{C.RED}{C.BOLD}ATTENTION : Aucun backup validé trouvé dans {DEFAULT_BACKUP_DIR} !{C.RESET}")
        print("La flash DATA contient la calibration TX/RX unique de votre radio.")
        confirm = input("Tapez 'OUI' pour continuer quand même sans backup local : ").strip()
        if confirm != "OUI":
            print("Flash annulé. Lancez d'abord l'option 1 (Backup complet).")
            return

    baud_args = ["--baud", "115200"] if safe_baud else []

    wait_radio_off_prompt("Étape 1/2 : Écriture du firmware (opendmr.bin à 0xC000)")
    rc = run_tool(
        release_dir,
        ["tools/backup/dm32_dump.py", port, "program", "opendmr.bin", "--write", "--start", "0xC000", *baud_args],
    )
    if rc != 0:
        print(f"{C.RED}Échec écriture firmware (code {rc}). Vous pouvez relancer sans risque.{C.RESET}")
        return
    print(f"{C.GREEN}Firmware écrit ! Éteignez la radio avant l'étape suivante.{C.RESET}")

    wait_radio_off_prompt("Étape 2/2 : Écriture des données firmware (opendmr_data.bin à 0x200000)")
    rc = run_tool(
        release_dir,
        ["tools/backup/dm32_dump.py", port, "data", "opendmr_data.bin", "--write", "--start", "0x200000", *baud_args],
    )
    if rc != 0:
        print(f"{C.RED}Échec écriture données (code {rc}). Relancez cette étape.{C.RESET}")
        return
    print(f"\n{C.GREEN}{C.BOLD}Flash initial OpenDMR terminé avec succès !{C.RESET}")
    print("Vous pouvez allumer la radio et passer à la configuration / au manuel.")


def do_update(release_dir: Path, port: str, safe_baud: bool) -> None:
    print(f"\n{C.CYAN}Mise à jour rapide (radio ALLUMÉE sous OpenDMR, câble branché){C.RESET}")
    input("Appuyez sur Entrée pour lancer fw_update.py...")
    args = ["tools/debug/fw_update.py", "opendmr.bin", "--port", port]
    if safe_baud:
        args.extend(["--baud", "115200"])
    rc = run_tool(release_dir, args)
    if rc == 0:
        print(f"{C.GREEN}Mise à jour terminée ! La radio va redémarrer.{C.RESET}")
    else:
        print(f"{C.RED}Échec mise à jour (code {rc}). En cas de blocage, utilisez le flash initial (option 2).{C.RESET}")


def do_speedtest(release_dir: Path, port: str) -> None:
    wait_radio_off_prompt("Test de vitesse du câble (--speedtest)")
    run_tool(release_dir, ["tools/backup/dm32_dump.py", port, "program", "--speedtest"])


def do_restore(release_dir: Path, port: str, safe_baud: bool) -> None:
    prog = DEFAULT_BACKUP_DIR / "program-1.bin"
    data = DEFAULT_BACKUP_DIR / "data-1.bin"
    if not prog.is_file() or not data.is_file():
        print(f"{C.RED}Backup introuvable dans {DEFAULT_BACKUP_DIR}.{C.RESET}")
        return
    baud_args = ["--baud", "115200"] if safe_baud else []

    wait_radio_off_prompt("Restauration 1/2 : flash PROGRAM d'origine")
    rc = run_tool(release_dir, ["tools/backup/dm32_dump.py", port, "program", str(prog), "--write", *baud_args])
    if rc != 0:
        print(f"{C.RED}Échec restauration program (code {rc}).{C.RESET}")
        return

    wait_radio_off_prompt("Restauration 2/2 : flash DATA d'origine")
    rc = run_tool(release_dir, ["tools/backup/dm32_dump.py", port, "data", str(data), "--write", *baud_args])
    if rc == 0:
        print(f"{C.GREEN}{C.BOLD}Restauration d'usine terminée.{C.RESET}")


def main() -> int:
    banner()
    if not check_dependencies():
        return 1

    release_dir = ensure_release_dir()
    if not release_dir:
        return 1

    port = select_com_port()
    safe_baud = False
    skip_backup = "--skip-backup" in sys.argv

    while True:
        baud_label = f"{C.YELLOW}115200 (sûr){C.RESET}" if safe_baud else f"{C.GREEN}Auto{C.RESET}"
        if has_valid_backup():
            backup_label = f"{C.GREEN}Validé{C.RESET}"
        elif skip_backup:
            backup_label = f"{C.YELLOW}Contourné{C.RESET}"
        else:
            backup_label = f"{C.RED}Absent{C.RESET}"
        print(f"\n{C.BOLD}--- Menu Principal ---{C.RESET}")
        print(f"  Port COM : {C.BOLD}{port}{C.RESET} | Vitesse : {baud_label} | Backup : {backup_label}")
        print("  1) Backup complet (OBLIGATOIRE avant 1er flash)")
        print("  2) Flash initial OpenDMR (opendmr.bin + opendmr_data.bin)")
        print("  3) Mise à jour rapide (radio déjà sous OpenDMR)")
        print("  4) Test de vitesse du câble (--speedtest)")
        print("  5) Restaurer le backup d'usine")
        print("  6) Changer de port COM")
        print("  7) Activer/désactiver le mode vitesse sûre (--baud 115200)")
        print("  8) Activer/désactiver le contournement du backup d'usine")
        print("  0) Quitter")

        choice = input("\nVotre choix : ").strip()
        if choice == "1":
            do_backup(release_dir, port, safe_baud)
        elif choice == "2":
            do_initial_flash(release_dir, port, safe_baud, skip_backup=skip_backup)
        elif choice == "3":
            do_update(release_dir, port, safe_baud)
        elif choice == "4":
            do_speedtest(release_dir, port)
        elif choice == "5":
            do_restore(release_dir, port, safe_baud)
        elif choice == "6":
            port = select_com_port(port)
        elif choice == "7":
            safe_baud = not safe_baud
        elif choice == "8":
            skip_backup = not skip_backup
        elif choice == "0":
            print("Au revoir !")
            return 0
        else:
            print(f"{C.YELLOW}Choix invalide.{C.RESET}")


if __name__ == "__main__":
    raise SystemExit(main())
