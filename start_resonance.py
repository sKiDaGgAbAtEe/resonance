"""
Resonance launcher.

Runs a full self-check before starting the server. If anything is wrong,
it says what and pauses so you can read it.

Double-click this file, or run:
    python start_resonance.py
"""
import os
import sys
import traceback


def pause_and_exit(code=1):
    """Wait for input before closing so the window doesn't vanish."""
    print()
    print("=" * 60)
    input("Press Enter to close this window.")
    sys.exit(code)


def say(label, status, detail=""):
    """One-line status."""
    icon = {"ok": "  OK ", "no": " FAIL", "wait": "  ..  "}[status]
    print(f"[{icon}] {label:<40} {detail}")


print()
print("=" * 60)
print("  RESONANCE — startup check")
print("=" * 60)
print()

# ─────────────────────────────────────────────────────────────────────────
# 1. Python version
# ─────────────────────────────────────────────────────────────────────────
if sys.version_info < (3, 9):
    say(f"Python version", "no",
        f"got {sys.version_info.major}.{sys.version_info.minor}, need 3.9+")
    print("\n  Install Python 3.9 or newer from https://python.org")
    pause_and_exit()
else:
    say(f"Python {sys.version_info.major}.{sys.version_info.minor}", "ok")


# ─────────────────────────────────────────────────────────────────────────
# 2. Working directory
# ─────────────────────────────────────────────────────────────────────────
here = os.path.dirname(os.path.abspath(__file__))
os.chdir(here)
say(f"Working dir", "ok", here)


# ─────────────────────────────────────────────────────────────────────────
# 3. Required files
# ─────────────────────────────────────────────────────────────────────────
REQUIRED = [
    "resonance_server.py",
    "index.html",
    "screening.html",
    "knowledge/acoustic.json",
    "knowledge/shapes.json",
    "knowledge/trajectories.json",
    "solver/__init__.py",
    "solver/core.py",
    "renderer/__init__.py",
    "renderer/core.py",
    "guard/__init__.py",
    "guard/core.py",
    "vector/__init__.py",
    "vector/core.py",
    "surface/__init__.py",
    "surface/core.py",
    "hypothesis/__init__.py",
    "hypothesis/core.py",
]

missing = [p for p in REQUIRED if not os.path.exists(p)]
if missing:
    say("Required files", "no", f"{len(missing)} missing")
    print()
    for p in missing:
        print(f"       missing: {p}")
    print()
    print("  Check that every file listed is inside this folder,")
    print("  including empty __init__.py files inside the sub-folders.")
    pause_and_exit()
else:
    say("Required files", "ok", f"{len(REQUIRED)} present")


# ─────────────────────────────────────────────────────────────────────────
# 4. Required Python packages
# ─────────────────────────────────────────────────────────────────────────
missing_pkgs = []
for pkg_name, install_name in [
    ("numpy", "numpy"),
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("pydantic", "pydantic"),
]:
    try:
        __import__(pkg_name)
        say(f"Package: {pkg_name}", "ok")
    except ImportError:
        say(f"Package: {pkg_name}", "no", "not installed")
        missing_pkgs.append(install_name)

try:
    import httpx
    say("Package: httpx", "ok")
except ImportError:
    say("Package: httpx", "no", "not installed")
    missing_pkgs.append("httpx")

if missing_pkgs:
    print()
    print("  Install the missing packages by running this command:")
    print(f"       pip install {' '.join(missing_pkgs)}")
    print()
    print("  If pip isn't recognized, try:")
    print(f"       python -m pip install {' '.join(missing_pkgs)}")
    pause_and_exit()


# ─────────────────────────────────────────────────────────────────────────
# 5. Local imports
# ─────────────────────────────────────────────────────────────────────────
sys.path.insert(0, here)

try:
    from solver.core import KnowledgeModule, FieldSolver
    say("Import: solver.core", "ok")
except Exception as e:
    say("Import: solver.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()

try:
    from renderer.core import RenderRecipe, render
    say("Import: renderer.core", "ok")
except Exception as e:
    say("Import: renderer.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()

try:
    from guard.core import guard, Decision
    say("Import: guard.core", "ok")
except Exception as e:
    say("Import: guard.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()

try:
    from vector.core import compute_vector
    say("Import: vector.core", "ok")
except Exception as e:
    say("Import: vector.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()

try:
    from surface.core import ResponseSurface
    say("Import: surface.core", "ok")
except Exception as e:
    say("Import: surface.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()

try:
    from hypothesis.core import HypothesisGenerator
    say("Import: hypothesis.core", "ok")
except Exception as e:
    say("Import: hypothesis.core", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()


# ─────────────────────────────────────────────────────────────────────────
# 6. Knowledge module loads
# ─────────────────────────────────────────────────────────────────────────
try:
    import json
    km = KnowledgeModule("knowledge/acoustic.json")
    with open("knowledge/trajectories.json") as f:
        trajs = json.load(f)
    say("Knowledge module", "ok",
        f"{len(km.families)} families, {len(trajs)} trajectories")
except Exception as e:
    say("Knowledge module", "no", str(e))
    print()
    traceback.print_exc()
    pause_and_exit()


# ─────────────────────────────────────────────────────────────────────────
# 7. Data directory
# ─────────────────────────────────────────────────────────────────────────
data_dir = os.path.join(here, "data")
try:
    os.makedirs(os.path.join(data_dir, "renders"), exist_ok=True)
    # test write
    test_file = os.path.join(data_dir, ".write_test")
    with open(test_file, "w") as f:
        f.write("ok")
    os.remove(test_file)
    say("Data directory", "ok", data_dir)
except Exception as e:
    say("Data directory", "no", str(e))
    print(f"\n  Could not write to {data_dir}")
    print("  Check folder permissions.")
    pause_and_exit()


# ─────────────────────────────────────────────────────────────────────────
# 8. Port availability
# ─────────────────────────────────────────────────────────────────────────
import socket
PORT = 8004
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", PORT))
    s.close()
    say(f"Port {PORT}", "ok", "available")
except OSError as e:
    say(f"Port {PORT}", "no", "already in use")
    print()
    print(f"  Something else is already using port {PORT}.")
    print("  Most likely: Resonance is already running in another window.")
    print("  Close it, or check for another program using this port.")
    pause_and_exit()


# ─────────────────────────────────────────────────────────────────────────
# All checks passed — start the server
# ─────────────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("  All checks passed. Starting server on http://127.0.0.1:8004")
print("=" * 60)
print()
print("  Open your browser to:  http://127.0.0.1:8004")
print("  Screening page:        http://127.0.0.1:8004/screening")
print()
print("  Press Ctrl+C in this window to stop the server.")
print()

try:
    import uvicorn
    from resonance_server import app
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
except KeyboardInterrupt:
    print("\n\n  Server stopped.")
except Exception as e:
    print()
    print("=" * 60)
    print("  Server crashed:")
    print("=" * 60)
    traceback.print_exc()
    pause_and_exit()
