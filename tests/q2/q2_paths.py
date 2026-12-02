from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "q2"
SEED = Path(__file__).resolve().parents[2] / "src" / "q2" / "seed"


def meeting(name):
    return (FIXTURES / "meetings" / f"{name}.txt").read_text(encoding="utf-8")
