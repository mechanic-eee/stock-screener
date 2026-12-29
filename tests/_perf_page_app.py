"""시험용 틀: 성과 페이지(performance.page)를 그대로 그린다. 무대는 시험이 같은 프로세스에서 먼저 깐다(tests/test_perf_page.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from screener.ui.desk import performance  # noqa: E402

performance.page()
