from __future__ import annotations

import json
import sys
from pathlib import Path


_PARENTS = Path(__file__).resolve().parents
ROOT = _PARENTS[3] if len(_PARENTS) > 3 else _PARENTS[-1]
_CHECKER_PATH = ROOT / "install" / "check_environment.py"
SRC = ROOT / "src"


def _emit_detached_skill_error() -> None:
    payload = {
        "schema_version": 1,
        "status": "needs_setup",
        "error": {
            "code": "dependency_missing",
            "message": (
                "Could not locate the shared Game Visual Forge runtime (src/game_visual_forge). "
                "Copying a single skill folder by itself is not supported. "
                "Clone the full repository (https://github.com/QJX-XXXX/game-visual-forge.git) "
                "and link skills/<name> via a symlink or Windows Junction per install/README.md."
            ),
            "recoverable": True,
            "context": {
                "resolved_root": str(ROOT),
                "expected_src": str(SRC / "game_visual_forge"),
                "install_guide": "https://github.com/QJX-XXXX/game-visual-forge/blob/main/install/README.md",
            },
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), file=sys.stderr)


if sys.version_info < (3, 11):
    if _CHECKER_PATH.is_file():
        import runpy
        checker = runpy.run_path(str(_CHECKER_PATH))
        print(json.dumps(checker["inspect_environment"](ROOT, "core"), ensure_ascii=False), file=sys.stderr)
    else:
        _emit_detached_skill_error()
    raise SystemExit(1)

if (SRC / "game_visual_forge").is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    from game_visual_forge.cli.main import main
except ModuleNotFoundError as exc:
    if exc.name == "game_visual_forge" or (exc.name or "").startswith("game_visual_forge."):
        _emit_detached_skill_error()
        raise SystemExit(1)
    raise


if __name__ == "__main__":
    raise SystemExit(main())
