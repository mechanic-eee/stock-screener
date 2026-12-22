"""시험용 실행 스크립트: 합성 시세를 깔고 저장소의 app.py를 그대로 실행한다.

    DESK_TEST_DIR=<임시 폴더> TRADING_UI=1 streamlit run tests/_desk_app.py --server.port 8612
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world  # noqa: E402

_desk_world.install_from_env()
if "DESK_TEST_REFRESH" in os.environ:         # 띠를 다시 읽는 주기를 시험에서만 줄인다
    from screener.ui.desk import common

    common.BAND_REFRESH_SEC = float(os.environ["DESK_TEST_REFRESH"])
_app = Path(__file__).resolve().parent.parent / "app.py"
exec(compile(_app.read_text(encoding="utf-8"), str(_app), "exec"), {"__name__": "__main__", "__file__": str(_app)})
