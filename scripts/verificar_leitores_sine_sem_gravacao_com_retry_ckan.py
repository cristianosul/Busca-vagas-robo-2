"""Entrada do workflow SINE sem gravação, com DNS retry e CKAN same-host."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for candidate in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

ORIGINAL_SCRIPT = SCRIPTS_DIR / "verificar_leitores_sine_sem_gravacao.py"
spec = importlib.util.spec_from_file_location("verificar_leitores_sine_sem_gravacao_base", ORIGINAL_SCRIPT)
if spec is None or spec.loader is None:
    raise RuntimeError("Não foi possível carregar o verificador SINE original.")
base = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = base
spec.loader.exec_module(base)

from sine_verification_overrides import install_overrides  # noqa: E402

install_overrides(base)

if __name__ == "__main__":
    raise SystemExit(base.main())
