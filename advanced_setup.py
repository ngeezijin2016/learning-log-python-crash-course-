import os
import re
import subprocess
import sys
from pathlib import Path
import requests

API_URL = "https://openrouter.ai/api/v1/chat/completions"
FREE_MODEL = "openrouter/free"
ALLOWED_PREFIXES = ("pip install ", "python -m pip install ")
BASE_DIR = Path(__file__).resolve().parent


def install_requirements(req_file: Path, venv_python: Path) -> bool:
    if not req_file.exists():
        return False
    res = subprocess.run([str(venv_python), "-m", "pip", "install", "-r", str(req_file)])
    return res.returncode == 0


def install_fallback_deps(venv_python: Path) -> bool:
    fallback_pkgs = ["requests", "SpeechRecognition", "pyttsx3"]
    res = subprocess.run([str(venv_python), "-m", "pip", "install", *fallback_pkgs])
    return res.returncode == 0


def ask_openrouter_for_pip_cmd(error_text: str) -> str | None:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        print("⚠️ No OPENROUTER_API_KEY found; skipping AI command fallback.")
        print("[Tip] Set $env:OPENROUTER_API_KEY in PowerShell and rerun setup.py")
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
    if install_requirements(req_file, venv_python):
        print("✅ Requirements installed.")
        return

    print("⚠️ requirements.txt missing or install failed; trying fallback packages...")
    if install_fallback_deps(venv_python):
        print("✅ Fallback packages installed.")
        return

    cmd = ask_openrouter_for_pip_cmd(f"{req_file} missing and fallback failed")
    if cmd and re.fullmatch(r"[A-Za-z0-9_.\- =]+", cmd.split("install ", 1)[-1]):
        print(f"🤖 Suggested command: {cmd}")
        if input("Run this command? (y/n): ").strip().lower() == "y":
            subprocess.run([str(venv_python), "-m", *cmd.split(" -m ", 1)[-1].split()], check=False)


def set_django_secret_key(venv_python: Path) -> str:
    key = subprocess.check_output(
        [
            str(venv_python),
            "-c",
            "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())",
        ],
        text=True,
    ).strip()
    print(f"Generated DJANGO_SECRET_KEY: {key}")
    env_path = BASE_DIR / ".env"
    if input("Save to .env in project root? (y/n): ").strip().lower() == "y":
        env_path.write_text(f"DJANGO_SECRET_KEY={key}\n", encoding="utf-8")
        print(f"✅ Wrote {env_path}")
    return key


def main() -> None:
    venv_python = Path(sys.executable)
    req_file = BASE_DIR / "requirements.txt"
    try_and_solve(req_file, venv_python)

    env = os.environ.copy()
    if not env.get("DJANGO_SECRET_KEY"):
        env["DJANGO_SECRET_KEY"] = set_django_secret_key(venv_python)

    subprocess.run([str(venv_python), str(BASE_DIR / "manage.py"), "check"], env=env, check=False)


if __name__ == "__main__":
    main()