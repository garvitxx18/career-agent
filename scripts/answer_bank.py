"""Owner's answer bank: create from the template, then validate it.

  uv run python scripts/answer_bank.py init     # copies the template to config/private/answer_bank.yaml
  uv run python scripts/answer_bank.py check    # validates and lists what is still unanswered

Prints key names and counts only, never your answers.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from pydantic import ValidationError

from career_agent.domain.answers import load_answer_bank

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "config" / "answer_bank.template.yaml"
PRIVATE = ROOT / "config" / "private" / "answer_bank.yaml"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["init", "check"])
    args = ap.parse_args()
    if args.command == "init":
        if PRIVATE.exists():
            print(f"{PRIVATE.relative_to(ROOT)} already exists; not overwriting.")
            return 1
        PRIVATE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATE, PRIVATE)
        PRIVATE.chmod(0o600)
        print(f"Created {PRIVATE.relative_to(ROOT)} (git-ignored, readable only by you). Fill it in, then run 'check'.")
        return 0
    if not PRIVATE.exists():
        print("No answer bank yet. Run: uv run python scripts/answer_bank.py init", file=sys.stderr)
        return 1
    try:
        bank = load_answer_bank(PRIVATE)
    except ValidationError as exc:
        print("The answer bank has problems (key names or values):", file=sys.stderr)
        for err in exc.errors():
            print(f"  {'.'.join(str(x) for x in err['loc'])}: {err['msg']}", file=sys.stderr)
        return 1
    filled, total, missing = bank.coverage()
    auth = {k: v for k, v in bank.work_authorization.items() if v}
    print(
        f"OK. {filled}/{total} answers filled; work authorization set for {len(auth)} entries "
        f"({', '.join(sorted(auth)) or 'none'})."
    )
    if missing:
        print("Not answered or ASK_EACH_TIME (these questions will come to you):")
        for k in missing:
            print(f"  - {k}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
