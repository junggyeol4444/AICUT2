"""Validate the user's output choice for API and embedded production paths."""
from pathlib import Path
import tempfile


def output_directory(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('완성 영상을 저장할 폴더를 선택하거나 입력하세요.')
    folder = Path(value).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError('존재하는 절대 경로의 저장 폴더를 선택하세요.')
    try:
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as error:
        raise ValueError('선택한 저장 폴더에 쓸 수 없습니다. 접근 권한과 디스크 여유 공간을 확인하세요.') from error
    return folder.resolve()
