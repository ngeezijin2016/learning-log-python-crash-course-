import os
import subprocess
import sys
from pathlib import Path

# Get the exact directory where this setup script lives
BASE_DIR = Path(__file__).resolve().parent
VENV_DIR = BASE_DIR / "ll_env"
REQUIREMENTS_FILE = BASE_DIR / "requirements.txt"

def in_venv():
    return sys.prefix != sys.base_prefix

def install_modules(python_exe):
    if REQUIREMENTS_FILE.is_file():
        subprocess.run([str(python_exe), "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)], check=True)
    else:
        print(f"Error: Could not find {REQUIREMENTS_FILE}")

def main():
    print("This setup script only supports Windows 7, 10, 11.")
    print("If you are using other OSs, use advanced setup by running python advanced_setup.py")
    input("Press enter to continue... ")

    if in_venv():
        print("Virtual Environment Detected. Activation skipped. Installing modules...")
        install_modules(sys.executable)
    else:
        if VENV_DIR.is_dir():
            print("Found 'll_env' folder. Installing modules directly into it...")
            # On Windows, virtual environments use 'Scripts', not 'bin'
            venv_python = VENV_DIR / "Scripts" / "python.exe"
            install_modules(venv_python)
        else:
            print("'ll_env' folder not found. Creating virtual environment...")
            subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)
            venv_python = VENV_DIR / "Scripts" / "python.exe"
            install_modules(venv_python)

if __name__ == "__main__":
    main()