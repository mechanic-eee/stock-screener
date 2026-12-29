"""시험용 실행 스크립트: 세금 원장 탭(perf_tax.render)만 그린다.

성과 페이지에 붙기 전에도 탭을 시험할 수 있게 페이지 첫머리(C.begin)만 흉내 낸다.
AppTest가 같은 프로세스에서 ``_desk_world.install()``로 무대를 깐 뒤 이 파일을 실행한다(tests/test_perf_tax.py).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from screener.ui.desk import common as C  # noqa: E402
from screener.ui.desk import perf_tax  # noqa: E402

C.begin("성과", "perf")
perf_tax.render()
