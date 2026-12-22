#!/usr/bin/env python3
"""Pre-apply checks for every Terraform root: fmt, validate, test (mock provider) and tflint.
Each root in deployments/ must also call the scale-alerts module (Slack messages at scale up and down).
A root with Python code also runs its unit tests (tests/test_*.py of the root itself, for example a module, and
image/tests/test_*.py, services/<name>/tests/test_*.py, local-mac/tests/test_*.py) with python3 -m unittest, from the
folder that holds tests/.

Run from anywhere:  ./scripts/check.py [path ...]   (default: infra/core, infra/modules/*, deployments/*)
It also runs the unit tests of the shared packages (shared/<name>/tests/), of the scripts (scripts/tests/test_*.py)
and of the local Mac CLI (local-mac/tests/).
No GCP credentials needed. Exits 1 when a check fails. It cannot find real-world errors (quota, stock, timing).
tflint is optional: the check is skipped with a note when it is not installed (see .tflint.hcl).
"""
import importlib.util, pathlib, shutil, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def tf(d, *args):
    r = subprocess.run(["terraform", *args], cwd=d, text=True, capture_output=True)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def name(d):
    return str(d.relative_to(ROOT)) if d.is_relative_to(ROOT) else str(d)


def has_scale_alerts(d):
    """True when a .tf file of the root calls infra/modules/scale-alerts."""
    return any("infra/modules/scale-alerts" in f.read_text() for f in d.glob("*.tf"))


def py_tests(d):
    """(folder, test modules) of a root. A test that needs FastAPI is skipped when it is not installed."""
    for folder in [d, d / "image", *sorted(d.glob("services/*")), d / "local-mac"]:
        mods = [f"tests.{p.stem}" for p in sorted(folder.glob("tests/test_*.py"))]
        if "tests.test_main" in mods and not (importlib.util.find_spec("fastapi") and importlib.util.find_spec("python_multipart")):
            print(f"  note {name(folder)}/tests/test_main.py skipped: fastapi or python-multipart is not installed"
                  " (run it with: uv run --with fastapi --with httpx --with numpy --with python-multipart"
                  " python -m unittest tests.test_main)")
            mods = [m for m in mods if m != "tests.test_main"]
        for np_mod in ("tests.test_speakers", "tests.test_live", "tests.test_speakers_live", "tests.test_live_names"):
            if np_mod in mods and not importlib.util.find_spec("numpy"):
                print(f"  note {name(folder)}/{np_mod.replace('.', '/')}.py skipped: numpy is not installed"
                      f" (run it with: uv run --with numpy python -m unittest {np_mod})")
                mods = [m for m in mods if m != np_mod]
        if mods:
            yield folder, mods


def check(d):
    """Return a list of failure texts for one root."""
    fails = []

    def step(what, ok, out):
        print(f"  {'ok  ' if ok else 'FAIL'} {what}")
        if not ok:
            fails.append(f"{name(d)}: {what}\n{out}")

    step("fmt", *tf(d, "fmt", "-check", "-diff"))
    if d.parent == ROOT / "deployments":
        step("scale alerts", has_scale_alerts(d),
             "Every deployment needs alerts.tf with module scale-alerts. See infra/README.md, \"Add scale alerts to a new deployment\".")
    for folder, mods in py_tests(d):
        r = subprocess.run([sys.executable, "-m", "unittest", *mods], cwd=folder, text=True, capture_output=True)
        step(f"python tests ({folder.relative_to(d)})", r.returncode == 0, (r.stdout + r.stderr).strip())
    # Do not touch a root that is already initialised (remote backend). Only add providers when they are missing.
    if not (d / ".terraform" / "providers").exists():
        step("init", *tf(d, "init", "-backend=false", "-input=false"))
    step("validate", *tf(d, "validate"))
    if (d / "tests").is_dir():
        step("test", *tf(d, "test"))
    if shutil.which("tflint"):
        r = subprocess.run(["tflint", "-c", str(ROOT / ".tflint.hcl")], cwd=d, text=True, capture_output=True)
        step("tflint", r.returncode == 0, (r.stdout + r.stderr).strip())
    return fails


def roots(args):
    if args:
        return [(pathlib.Path.cwd() / a).resolve() for a in args]
    found = [ROOT / "infra" / "core", *sorted((ROOT / "infra" / "modules").iterdir()), *sorted((ROOT / "deployments").iterdir())]
    return [d for d in found if d.is_dir() and list(d.glob("*.tf"))]


if __name__ == "__main__":
    if not shutil.which("tflint"):
        print("note: tflint is not installed, lint skipped (see .tflint.hcl)")
    failures = []
    for d in roots(sys.argv[1:]):
        print(name(d))
        failures += check(d)
    # Packages that several models use (shared/<name>/tests/), for example speech_engine of STT-A and STT-B.
    for pkg in sorted(d for d in (ROOT / "shared").iterdir() if d.is_dir()):
        print(name(pkg))
        for folder, mods in py_tests(pkg):
            r = subprocess.run([sys.executable, "-m", "unittest", *mods], cwd=folder, text=True, capture_output=True)
            print(f"  {'ok  ' if r.returncode == 0 else 'FAIL'} python tests ({name(folder)})")
            if r.returncode:
                failures.append(f"{name(folder)}: python tests\n{(r.stdout + r.stderr).strip()}")
    for folder in ("scripts", "local-mac"):
        if (ROOT / folder / "tests").is_dir():
            r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT / folder,
                               text=True, capture_output=True)
            print(f"{folder}\n  {'ok  ' if r.returncode == 0 else 'FAIL'} python tests ({folder})")
            if r.returncode:
                failures.append(f"{folder}: python tests\n{(r.stdout + r.stderr).strip()}")
    if failures:
        sys.exit("\n\n".join(["", *failures, f"{len(failures)} check(s) failed."]))
    print("All checks passed.")
