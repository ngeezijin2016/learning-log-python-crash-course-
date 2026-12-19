import os
import re
import subprocess
import sys
from pathlib import Path
import requests

API_URL = "https://openrouter.ai/api/v1/chat/completions"
FREE_MODEL = "openrouter/free"  # verify current free routing in OpenRouter docs
ALLOWED_PREFIXES = ("pip install ", "python -m pip install ")

def install_fallback_deps(venv_python: Path) -> bool:
    fallback_pkgs = ["requests", "SpeechRecognition", "pyttsx3"]
    res = subprocess.run([str(venv_python), "-m", "pip", "install", *fallback_pkgs])
    return res.returncode == 0

def ask_openrouter_for_pip_cmd(error_text: str) -> str | None:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        print("⚠️ No OPENROUTER_API_KEY found; skipping AI command fallback.")
        print("[Tip] Add an Powershell terminal variable OPENROUTER_API_KEY and rerun setup utility")
        return None

    payload = {
        "model": FREE_MODEL,
        "messages": [
            {"role": "system", "content": "Reply with ONE safe pip install command only."},
            {"role": "user", "content": f"Missing requirements.txt error:\n{error_text}"},
        ],
    }
    r = requests.post(
        API_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=20,
    )
    r.raise_for_status()
    cmd = r.json()["choices"][0]["message"]["content"].strip().strip("`")
    return cmd if cmd.startswith(ALLOWED_PREFIXES) else None

def try_and_solve(req_file: Path, venv_python: Path) -> None:
    print(f"🔎 Checking {req_file}...")
    if install_fallback_deps(venv_python):
        print("✅ Fallback packages installed.")
        return

    cmd = ask_openrouter_for_pip_cmd(f"{req_file} missing and fallback failed")
    if cmd and re.fullmatch(r"[A-Za-z0-9_.\- =]+", cmd.split("install ", 1)[-1]):
        print(f"🤖 Suggested command: {cmd}")
        if input("Run this command? (y/n): ").strip().lower() == "y":
            subprocess.run(cmd.split(), check=False) 