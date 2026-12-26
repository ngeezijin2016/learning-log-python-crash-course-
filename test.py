from dataclasses import dataclass, field
from pathlib import Path
import subprocess
import sys


@dataclass
class TriageReport:
    whats_wrong: str
    what_have_you_done: str
    tried_solving: bool
    checks: dict[str, tuple[bool, str]] = field(default_factory=dict)


def gather_manual_data() -> TriageReport:
    whats_wrong = input("What's going wrong? ").strip()
    what_have_you_done = input("What have you done? ").strip()
    tried = input("Tried to solve it? (y/n): ").strip().lower() in {"y", "yes"}
    return TriageReport(whats_wrong, what_have_you_done, tried)


def run_auto_checks(target: Path, timeout_s: int = 10) -> dict[str, tuple[bool, str]]:
    results: dict[str, tuple[bool, str]] = {}

    # 1. Syntax / bytecode compilation check
    compile_cmd = [sys.executable, "-m", "py_compile", str(target)]
    proc = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=timeout_s)
    results["py_compile"] = (proc.returncode == 0, (proc.stderr or proc.stdout).strip())

    # 2. Execution smoke test (catches runtime crashes / hangs)
    run_cmd = [sys.executable, str(target)]
    try:
        proc = subprocess.run(run_cmd, capture_output=True, text=True, timeout=timeout_s)
        output = (proc.stdout + proc.stderr).strip()
        results["smoke_run"] = (proc.returncode == 0, output[-500:])
    except subprocess.TimeoutExpired:
        results["smoke_run"] = (False, f"Timed out after {timeout_s}s")

    return results


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python tester.py <path_to_target.py>")
        sys.exit(2)

    target = Path(sys.argv[1])
    if not target.exists():
        print(f"Target not found: {target}")
        sys.exit(2)

    report = gather_manual_data()
    report.checks = run_auto_checks(target)

    print("\n--- Triage Summary ---")
    print(f"Issue: {report.whats_wrong}")
    print(f"Attempted: {report.what_have_you_done} | Tried fix: {report.tried_solving}")
    for name, (ok, detail) in report.checks.items():
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}: {detail or 'ok'}")


if __name__ == "__main__":
    main()