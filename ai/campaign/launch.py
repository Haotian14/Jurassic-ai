"""Start a new JWE1 career via a single-use ACSE menu handshake."""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from ai.bridge.watcher import DEFAULT_JWE_LOG, LogStateWatcher

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "runtime"
SAVES = Path.home() / "Saved Games" / "Frontier Developments" / "Jurassic World Evolution"


def backup_saves(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)
    for f in src.rglob("*"):
        if f.is_file():
            saved = dst / f.relative_to(src)
            if hashlib.sha256(saved.read_bytes()).digest() != hashlib.sha256(f.read_bytes()).digest():
                raise RuntimeError(f"Backup mismatch for {f.name}")


def launch(exe: Path, directory: Path, timeout: float = 180, *, unattended: bool = False) -> None:
    if os.name != "nt" or not exe.is_file():
        raise RuntimeError("Installed JWE1 on Windows required")
    processes = subprocess.check_output(["tasklist.exe","/FI","IMAGENAME eq JWE.exe","/FO","CSV","/NH"])
    if b'jwe.exe' in processes.lower():
        raise RuntimeError("JWE is already running")
    request = RUNTIME / "new_campaign.request"
    if request.exists() or (RUNTIME / "command.json").exists():
        raise RuntimeError("Mailbox not empty. No game launched.")
    directory.mkdir(parents=True, exist_ok=False)
    backup_saves(SAVES, directory / "before")
    log = exe.parent / DEFAULT_JWE_LOG.name
    old = log.stat().st_mtime_ns if log.exists() else None
    if old is not None:
        shutil.copy2(log, directory / "previous.log")
    print("Verified backup", directory / "before", flush=True)
    process = subprocess.Popen([str(exe)], cwd=exe.parent)
    print("Launched JWE", process.pid, flush=True)
    end = time.monotonic() + timeout
    token = None
    payload = None
    try:
        while time.monotonic() < end:
            time.sleep(0.5)
            if not log.exists() or log.stat().st_mtime_ns == old:
                continue
            text = log.read_text(encoding="utf8", errors="replace")
            match = re.search(r"\[JAI_MENU\] (NEW-\d+-\w+)", text)
            if not match:
                continue
            session = text[match.end():]
            if "[JAI_NEW_ERROR]" in session or "Assert:" in session:
                raise RuntimeError(session[-600:])
            if token is None:
                if "startscreen->" in session or "[JAI_FAST]" in session:
                    raise RuntimeError("Unexpected existing world")
                token = match[1]
                payload = token + ("-unattended" if unattended else "")
                with request.open("x",encoding="ascii") as out:
                    out.write(payload)
                print("One-time campaign request sent", flush=True)
            if match[1] != token:
                raise RuntimeError("Game session changed")
            if "[JAI_NEW] StartNewGame Campaign" in session and "Matanceros(new career)" in session:
                frames = LogStateWatcher(log).poll_frames()
                if frames.fast_frames and "OnAutosaveComplete" in session:
                    f = frames.fast_frames[0]
                    if f.island_id != "Matanceros":
                        raise RuntimeError("Unexpected first island")
                    (directory/"first-frame.json").write_text(f.model_dump_json(indent=2),encoding="utf8")
                    shutil.copy2(log,directory/"start.log")
                    print("New career verified", f.island_id, f.park.cash, directory, flush=True)
                    return
        raise TimeoutError("No confirmed new career and autosave")
    finally:
        if payload and request.is_file() and request.read_text(encoding="ascii") == payload:
            request.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--new-campaign",action="store_true",required=True,help="Replace the story autosave after backup")
    parser.add_argument("--exe",type=Path,default=DEFAULT_JWE_LOG.with_name("JWE.exe"))
    parser.add_argument("--campaign-dir",type=Path,default=RUNTIME / datetime.now().strftime("career-%Y%m%d-%H%M%S"))
    parser.add_argument("--unattended", action="store_true", help="Show contract offers without pausing this automated career")
    args = parser.parse_args()
    launch(args.exe, args.campaign_dir, unattended=args.unattended)
