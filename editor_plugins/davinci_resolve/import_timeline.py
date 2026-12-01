"""AICUT2: choose an exported CSV and create a new timeline inside Resolve."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.resolve_import import import_csv


def run(resolve, fusion):
    selected = fusion.RequestFile()
    if not selected:
        return {"status": "CANCELLED"}
    if Path(selected).suffix.lower() != ".csv":
        raise ValueError("AICUT이 내보낸 aicut-timeline.csv 파일을 선택하세요.")
    return import_csv(resolve, selected)


if "resolve" in globals():
    try:
        print("AICUT2:", run(resolve, fusion))
    except Exception as exc:
        print("AICUT2 가져오기 실패:", exc)
