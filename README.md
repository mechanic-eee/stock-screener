# stock-screener — 폭락주 스크리너 + 보유·매도 관리

5년 고가 대비 폭락한 종목(KR+US) 중 **회복 가능성 높은 쪽을 점수로 줄 세워** 발굴→결정→사이징→추적→감시까지 잇는 투자 보조 서비스. 점수는 **백테스트로 검증됐다**(2026-06).

> **▶ 먼저 읽기: [`docs/서비스-개요.md`](docs/서비스-개요.md)** — 검증된 진실·사용법·도구지도 한눈에.
> 점수를 *어떻게 믿고 쓰나*: [`docs/점수-활용-가이드.md`](docs/점수-활용-가이드.md) · 일일 운영: [`../stock-investing/워크플로.md`](../stock-investing/워크플로.md)

## 한 줄 요약 (검증으로 확인)
- 폭락주를 *그냥* 사면 동전던지기(승률~40%). **점수는 그 안에서 회복주 vs falling knife를 줄 세우는 랭킹 필터.**
- 엣지 = **저변동성(ATR) + 부도회피(Altman) + 퀄리티(GP·Piotroski·재무)**. 두 시장 高검정력으로 확증(per-date IC t4~7). 가중치는 IC로 보정됨.
- **랭킹엔 펀더 필수**(가격만은 최상위 역전) · 배치는 시장 200일선 위에서(위험 규칙으로 유지 — 수익이나 낙폭에 도움이 되는지는 2027-01 검증에서 가리지 못함) · **바운스 기다리지 마라**. 상세: `docs/score-validation-2026-06-27.md`.

> **운영자는 `docs/사용-매뉴얼.md` 하나로 시작** — 요일별 사용법·알림 대응표·치트시트·고장 대응.
> 화면을 보면서 따라 하려면 [`docs/화면-매뉴얼.md`](docs/화면-매뉴얼.md), 7개월의 개발 과정과 지금의 구성은 [`docs/개발-연혁과-아키텍처.md`](docs/개발-연혁과-아키텍처.md).

## 보유·매도 화면과 자동 매도 (2026-12, 이 PC 전용)
- `run_app.bat`으로 열면 스크리너 옆에 **보유·출구 / 주문 / 성과 / 엔진·연결** 화면이 생긴다. 차트에서 손절선·익절선을 끌어 정한다.
- **성과** 화면(2026-12-29): 매일 쌓는 자산 곡선과 지수 비교([`docs/자산-곡선.md`](docs/자산-곡선.md)), 결제일 환율·수수료를 반영한 세금 원장([`docs/세금-원장.md`](docs/세금-원장.md)), 손절·익절 규칙 백테스트 결과([`docs/출구-규칙-백테스트-2026-12-29.md`](docs/출구-규칙-백테스트-2026-12-29.md)).
- 기본은 🧪 페이퍼(가상 체결)다. 실전은 토스증권 Open API로 연결한다: [`docs/토스증권-연결-가이드.md`](docs/토스증권-연결-가이드.md).
- 장중 도달 규칙은 토스 서버의 조건주문으로 걸려 PC가 꺼져 있어도 동작하고, 종가 기준 규칙은 매일 21시 점검이 집행한다.
- 자동 엔진은 **매도만** 한다. 설계와 안전장치: [`docs/trading-architecture.md`](docs/trading-architecture.md).
- 호스팅된 앱(Streamlit Cloud)에는 이 화면이 등록되지 않는다. 휴대폰에서는 VPN과 비밀번호로 이 PC에 접속한다: [`docs/휴대폰에서-보기.md`](docs/휴대폰에서-보기.md).

## 닫힌 루프
```
발굴(앱·알림) → recommend.py(주간 깔때기) → 워치리스트 → decide.py(결정+사이징) → track.py(추적) → monitor.py(감시/청산)
```
주간 추천은 `recommend.py`가 랭킹 상위를 하드 게이트(펀더 결측·ATR·부도 이중확인·유동성·위험공시 재점검)로
걸러 사람 체크리스트 후보를 뽑는다 — 설계·검증: `docs/recommendation-design-2026-07-17.md`.

## 스택
- Python 3.x / 순수 pandas 지표(외부 TA 의존성 없음). 시세: 네이버 일봉 페이지(KR 주식. 지수는 FinanceDataReader, 못 받으면 같은 페이지)·yfinance(US). 펀더: DART(KR)·yfinance/SEC EDGAR(US). 영속화: SQLite. UI: Streamlit. 알림: 텔레그램.
- **클라우드 배포:** GitHub Actions 일일 스캔(평일) → data 브랜치 스냅샷 → Streamlit Cloud 호스팅(라이브 fetch 0). 알림에 점수 상위 + 건강라인(데이터신선도) + 시장레짐(200일선) + 🆕신규.

## 구조
```
app.py                 라우터 (비밀번호 게이트, TRADING_UI=1일 때만 매매 화면 등록)
screener_page.py       스크리너 화면 (지표 토글·행클릭 점수분해·레짐 배지·모바일 대응)
scan.py                CLI 스캔
scripts/
  daily_scan.py        일일 스캔·알림 (GitHub Actions)
  recommend.py         주간 추천 깔때기 (레짐→하드게이트→체크리스트 후보, exports/)
  to_watchlist.py      후보 → 워치리스트 시드 (ATR 손절 자동초안)
  decide.py            워치리스트행 → 사이징 → DECISIONS (매수/관망/청산, --paper 지원)
  position_size.py     ATR 손절 기반 리스크 사이징
  track.py             시드/포지션 사후 추적 (점수 실효성)
  monitor.py           보유종목 손절이탈·DART위험공시 감시
  review.py            개인 보유 규율 대시보드 (holdings.json → 규칙 판정, 서비스정의서: docs/규율-대시보드-서비스정의서.md)
  daily.ps1            일일 리뷰 원클릭 (track+monitor+review, 평일 21:00 예약)
  paper_arms.py        페이퍼 병행 기록 (밤마다 운영 순위·한국 가치 포함 순위를 날짜 파일로, 기록만 — docs/페이퍼-병행-기록.md)
  trader.py            자동 매도 CLI (status·daily·watch·arm·protect·broker-check·kill)
  selftest.py          검증된 가중치·파이프라인 회귀가드
backtest/
  composite_decile_backtest.py  점수 검증 (production 필터를 PIT 슬라이스에 호출)
  edgar_pit.py / dart_pit.py    point-in-time 펀더 (SEC EDGAR / DART)
  weight_experiment.py / fund_weight_experiment.py  가중치 실험
  strategy_backtest.py / regime_analysis.py         기대수익 · 타이밍(200일선)
  fundamental_decompose.py / timing_signals_explore.py  신호 분해 · 타이밍 탐색
  deepen_us_prices.py           US 가격사 딥페치 (검정력 보강)
src/screener/
  models.py indicators.py scoring.py engine.py
  filters/   base(레지스트리) + 지표 필터 1파일씩 (score+weight, IC로 보정됨)
  data/ news/ notify/
  trading/  rules(발동 의미)·protection·engine·guards·journal·store·service(화면·CLI가 부르는 창구)
  broker/   base(증권사 접점)·paper(가상 체결)·toss(토스증권)
  ui/       bracket_chart(드래그 차트)·desk(매매 화면)
docs/                  서비스개요·점수활용가이드·검증리포트·전략·레짐·타이밍 …
```

## 점수 모델 (IC로 보정된 가중치)
- 기본 게이트: 5년 고가 대비 −50%↓ + 유동성 하한. 합성점수 = Σ(가중치×신호점수)/Σ가중치.
- 🟢 강: atr_risk(0.20)·fundamental(0.25)·altman_z(0.18)·piotroski(0.20)·gross_profit(0.10)
- 🟡 약: relative_strength·weekly_macd(0.05)·rsi·bollinger·moving_average(0.05)
- 🔎 옵션(레지스트리 가중 0, 화면에서 켜면 0.10): ROIC·이자보상배율·PSR·이익수익률·12개월 모멘텀 등 19개. 지표마다 한국·미국 시험 결과를 표시하고, 투자 스타일 7개로 한 번에 켤 수 있다(`docs/월가-지표-옵션-2026-12-23.md`). 일일 알림과 추천은 옵션을 쓰지 않는다.
- ⚪ 제외(가중0): obv·volume_surge·accruals (예측력 0/음수로 검증됨)
- 검증·근거: `docs/score-validation-2026-06-27.md` (적대적 검증 포함). 2026-12 재최적화 결과는 **현행 유지**: `docs/weight-optimization-2026-12-22.md`, 신규 신호 51개: `docs/signal-candidates-2026-12-22.md`.

## 실행
```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # DART_API_KEY / NewsAPI / 텔레그램 (선택)

python -m streamlit run app.py            # 대시보드
python scripts/selftest.py                # 검증된 설정·파이프라인 점검 (~1s)
pwsh scripts/daily.ps1                    # 일일 리뷰 (track + monitor)
pwsh scripts/register-daily-task.ps1      # 평일 21:00 자동 리뷰 등록 (감시 자동화)

# 점수 검증 재현 (시세·EDGAR/DART 캐시 필요)
python backtest/composite_decile_backtest.py --market KR --fundamentals dart
python backtest/strategy_backtest.py --topn 10
```

## 알려진 한계 / 다음
- **US 생존편향:** 무료 상폐시세 부재 → US 절대수익·레짐·debt신호가 부풀려짐(생존편향 아티팩트 3종). 순위 검증은 두 시장 신뢰, *절대수익·타이밍은 KR(상폐보정) 기준*.
- KR `four_quarters_all_loss`는 US-only(의도) — KR distress는 altman/capital_impairment/DART로 커버(`docs/gap-audit`).
- 감성 사전은 placeholder(KR-FinBERT 교체 여지). 다음 레버: 보유종목 자동감시 스케줄·forward 추적 누적.
