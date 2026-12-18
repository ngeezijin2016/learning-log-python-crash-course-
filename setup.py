import os
import platform
import subprocess
import sys
from pathlib import Path

system = platform.system()
root = Path(
    input(f"{system} detected. Enter path to your learning-log-source-code folder: ").strip()
)
req_file = root / "requirements.txt"
venv_dir = root / "ll_env"

if system == "Windows":
    venv_python = venv_dir / "Scripts" / "python.exe"
    activate_hint = rf"{venv_dir}\Scripts\Activate.ps1"
else:
    venv_python = venv_dir / "bin" / "python"
    activate_hint = f"source {venv_dir}/bin/activate"

if not venv_python.exists():
    subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

if req_file.exists():
    subprocess.run([str(venv_python), "-m", "pip", "install", "-r", str(req_file)], check=True)
else:
    print(f"Warning: {req_file} not found; skipped pip install.")

print(f"Done. Activate your environment with: {activate_hint}")