"""시험·화면 캡처용 틀: 가짜 무대 위에 성과 › 자산 곡선 탭만 그린다(성과 페이지에 붙기 전에도 혼자 돈다).

    AppTest.from_file("tests/_perf_app_equity.py")          # 시험: 같은 프로세스에서 무대(_desk_world.install)를 먼저 깐다
    DESK_TEST_DIR=<임시 폴더> streamlit run tests/_perf_app_equity.py --server.port 8613

서버로 띄우면 그 폴더에 지어낸 장부·기록·지수를 깐다(tests/_perf_samples_equity.py, PERF_SAMPLE=0이면 빈 기록).
실제 장부·증권사·시세 서버에는 닿지 않는다.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import streamlit as st  # noqa: E402

from screener.ui.desk import common as C  # noqa: E402
from screener.ui.desk import perf_equity  # noqa: E402

if "DESK_TEST_DIR" in os.environ:
    import _desk_world
    import _perf_samples_equity as samples

    if getattr(_desk_world.install_from_env, "done", None) is None:      # rerun마다 다시 깔지 않는다
        folder, mode = Path(os.environ["DESK_TEST_DIR"]), os.environ.get("DESK_TEST_MODE", "paper")
        _desk_world.write_data(folder, mode)
        if os.environ.get("PERF_SAMPLE", "1") == "1":
            samples.write_sample(folder, mode)
        perf_equity.set_index_source(samples.index_source())
    _desk_world.install_from_env()

from screener.trading import service as _service  # noqa: E402
from screener.trading.config import load_config as _real_config  # noqa: E402

if _service.deps.config is _real_config:        # 무대가 깔리지 않았다: 이 틀은 실제 설정(.env)으로는 돌지 않는다
    st.error("시험용 틀입니다. DESK_TEST_DIR=<임시 폴더>를 주고 띄우세요(실제 계좌에는 닿지 않습니다).")
    st.stop()

C.begin("성과", "perf")
tab, = st.tabs(["자산 곡선"])
with tab:
    perf_equity.render()
C.show_dialog({})
