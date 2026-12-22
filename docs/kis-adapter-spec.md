# KIS(한국투자증권) Open API 어댑터 구현 명세

> 작성 2026-12-22 · 대상 코드: `src/screener/broker/base.py` 의 `Broker` 를 구현하는 KIS 어댑터 (`mode="mock"` 모의투자 / `mode="live"` 실전)
> 방식: 순수 REST + WebSocket (Python 3.14, COM/OCX 없음) · 짝 문서: `docs/broker-api-research-2026-12-22.md` (증권사 비교·제약 분석)
> 이 문서는 **어떤 KIS API도 실제 호출하지 않고** 공개 문서·공개 소스만 읽어 만들었다. 실계정으로만 확인되는 항목은 §9에 모았다.

## 확인 수준 표기

| 태그 | 뜻 |
|---|---|
| **[포털]** | 공식문서. `apiportal.koreainvestment.com` 의 API 문서·공지·FAQ를 2026-12-22에 브라우저로 직접 읽음 |
| **[샘플]** | 공식 샘플코드. `github.com/koreainvestment/open-trading-api` (commit `f098dc7`, 2026-11-30). docstring은 포털 문구를 옮긴 것 |
| **[3rd]** | 서드파티 라이브러리 소스. `Soju06/python-kis`(2025-10-13), `sharebook-kr/mojito`(2024-02), `pjueon/pykis`(2022-09) |
| **[기억]** | 미확인·기억. 웹에서 확인하지 못함 — 구현 전에 의심할 것 |
| **[실계정]** | 문서로는 알 수 없고 모의/실계정 호출로만 확정되는 것 |

---

## 0. 먼저 알아야 할 10가지 (2026년에 바뀐 것 위주)

1. **호출 제한이 줄었다** — 실전 **초당 18건**, 모의 **초당 1건**, 신규 실전 앱키는 **3일간 초당 3건** (2026.04.20 기준 공지) **[포털]**. 서드파티 라이브러리의 20/2는 낡은 값.
2. **Hashkey API를 호출하지 말 것** — 2026-11-24 공지: "주문 장애 유발 요소가 될 수 있으니 호출하지 말아 달라" **[포털]**. mojito·pykis는 주문마다 hashkey를 부른다 → 그대로 베끼면 안 된다.
3. **국내 잔고조회 `INQR_DVSN="02"`(종목별)는 막혔다** — 2026-02-10부터 `ERROR : INPUT INVALID_CHECK_INQR_DVSN`. **"01"만** 쓴다 **[포털]**.
4. **국내 주문 TR ID가 바뀌었다** — 매도 `TTTC0011U` / 매수 `TTTC0012U` / 정정취소 `TTTC0013U` **[포털]**. 서드파티의 `TTTC0801U/0802U/0803U` 는 구 ID.
5. **미국 모의 매도 TR ID는 `VTTT1001U`** (실전 `TTTT1006U` 의 첫 글자만 V로 바꾸면 틀린다) **[포털]**.
6. **미국주식에는 시장가·스톱 주문 유형이 없다.** 주문구분은 `00 지정가 / 31 MOO / 32 LOO / 33 MOC / 34 LOC / 35 TWAP / 36 VWAP` 뿐 **[포털]**. 즉시 시장가가 필요하면 "유리한 지정가"로 흉내 내야 하고, 가격은 **매도 = 현재가 −20% ~ +200%, 매수 = −97% ~ +30%** 범위 안이어야 한다 **[포털]**. 범위를 벗어난 비정상 단가는 "예고 없이 차단" 대상 (2026-12-02 공지) **[포털]**.
7. **미국 예약주문(다음 정규장 전송)은 API로 된다** — 접수 **10:00~23:20 KST**(서머타임 ~22:20, 16:30~16:45 제외), 지정가만. **예외로 예약 "매도"는 MOO(장개시시장가) 가능** **[포털]**. 유효기간은 당일(기간예약 없음). 접수 시 **증거금·잔고를 검사하지 않는다** → 전송 시점에 거부될 수 있다.
8. **국내주식에는 스톱지정가(22)가 있다** — `ORD_DVSN="22"` + `CNDT_PRIC`(조건가격). 당일 유효 **[포털]**.
9. **KRX 애프터마켓(16:00~20:00) 신설, 시간외단일가 폐지** (2026-09-14) — 주문구분 41~47 추가, 07 삭제 **[포털]**.
10. **모의투자에서 안 되는 것**: **국내 예약주문(접수·조회·취소)**, 국내 미체결(정정취소가능주문) 조회, 국내 휴장일 조회, 해외주식 미체결내역, 해외 예약주문조회, 미국 주간주문, 미국 MOO/LOO/MOC/LOC(지정가만), NXT/SOR, 그리고 "일부 종목만 매매 가능" **[포털]**. → "다음 장 예약" 경로는 모의로 끝까지 검증할 수 없다.

---

## 1. 공통 규약

### 1.1 도메인

| 용도 | 실전(live) | 모의(mock) | 근거 |
|---|---|---|---|
| REST | `https://openapi.koreainvestment.com:9443` | `https://openapivts.koreainvestment.com:29443` | [포털][샘플] |
| WebSocket | `ws://ops.koreainvestment.com:21000` | `ws://ops.koreainvestment.com:31000` | [샘플][3rd] |
| WebSocket 경로 | `/tryitout` (예: `ws://ops.koreainvestment.com:21000/tryitout`) | 동일 | [샘플] `KISWebSocket(api_url="/tryitout")` |

- WebSocket은 `ws://`(평문)이다. `wss://` 엔드포인트 존재 여부는 **[미확인]**.
- REST는 TLS 1.2 이상만 (TLS 1.0/1.1 지원 중단 공지 2025-11-25 — 제목만 확인) **[포털]**.
- 실전 키는 실전 도메인에서만, 모의 키는 모의 도메인에서만 동작한다. 앱키는 실전/모의 각각 발급 **[샘플]**.

### 1.2 REST 요청 헤더

| 헤더 | 필수 | 값 | 근거 |
|---|---|---|---|
| `content-type` | Y | `application/json; charset=utf-8` | [포털] |
| `authorization` | Y | `Bearer {access_token}` | [포털] |
| `appkey` | Y | 앱키(36자) | [포털] |
| `appsecret` | Y | 앱시크릿(180자) | [포털] |
| `tr_id` | Y | API별 거래 ID (실전/모의가 다르다 — 각 표 참조) | [포털] |
| `custtype` | Y(개인) | `P` (개인). 법인/제휴는 `B` | [샘플] |
| `tr_cont` | N | 첫 조회 `""`, 다음 페이지 `N` | [샘플] |
| `hashkey` | **보내지 말 것** | — | [포털] 공지 2026-11-24 |
| `gt_uid`, `personalseckey`, `seq_no`, `mac_address`, `phone_number`, `ip_addr` | N | 법인 전용 — 개인은 생략 (`gt_uid`만 포털에서 "법인 전용" 확인, 나머지는 [기억]) | [포털]/[기억] |

- 공식 샘플은 추가로 `Accept: text/plain`, `charset: UTF-8`, `User-Agent: <브라우저 UA>` 를 보낸다 **[샘플]**. 필수 여부는 **[실계정]** — 어댑터는 샘플과 같은 헤더를 보내는 쪽이 안전하다.
- GET은 쿼리스트링, POST는 JSON 본문. **POST 본문의 키는 전부 대문자** (`"CANO"`, `"ACNT_PRDT_CD"` …) **[포털]**.
- **수량·가격은 숫자가 아니라 문자열**로 보낸다 (`"ORD_QTY": "1"`, `"ORD_UNPR": "70000"`) **[포털]**.

### 1.3 응답 공통

```json
{ "rt_cd": "0", "msg_cd": "APBK0013", "msg1": "주문 전송 완료 되었습니다.", "output": { ... } }
```

| 필드 | 의미 |
|---|---|
| `rt_cd` | `"0"` 성공, 그 외 실패 **[포털]** |
| `msg_cd` | 응답코드(8자) **[포털]** |
| `msg1` | 응답메시지 **[포털]** |
| `output` / `output1` / `output2` / `output3` | API별. 단건은 object, 목록은 array |
| (응답 헤더) `tr_cont` | 연속조회 상태 (§1.4) |

- **성공 판정은 HTTP 200 그리고 `rt_cd == "0"`** 둘 다 본다 **[샘플]** `APIResp.isOK()`.
- 유량 초과·토큰 만료는 **HTTP 200이 아닌 상태 + JSON 본문**(`msg_cd`)으로 온다 **[3rd]** python-kis `request()` (`resp.ok` 가 False일 때 `msg_cd` 를 읽음). 정확한 상태코드는 **[실계정]** (500으로 알려져 있음 **[기억]**).
- 위 예시의 `APBK0013` 문구는 **[기억]** — 성공 여부는 `msg_cd` 가 아니라 `rt_cd` 로만 판정할 것.

### 1.4 연속조회(페이지네이션)

1. 첫 요청: 헤더 `tr_cont=""`, 쿼리 `CTX_AREA_FK*=""`, `CTX_AREA_NK*=""`.
2. 응답 **헤더** `tr_cont` 가 `M` 또는 `F` 면 다음 페이지가 있다. (`D`/`E` 는 마지막 **[기억]**)
3. 다음 요청: 헤더 `tr_cont="N"`, 쿼리에 직전 응답 **본문**의 `ctx_area_fk*` / `ctx_area_nk*` 값을 그대로 넣는다.
4. 페이지 사이에 유량 간격을 둔다(실전 ≥ 60ms, 모의 ≥ 1.1s). 재귀 한도를 둔다(샘플은 10페이지).

근거 **[샘플]** (`tr_cont in ["M","F"]`, `"N"`). 키 길이는 API마다 다르다: 국내 `CTX_AREA_FK100/NK100`, 국내 예약·해외 `CTX_AREA_FK200/NK200`, 휴장일 `CTX_AREA_FK/NK`.

### 1.5 호출 제한 **[포털]** 공지 "API 호출 유량 안내 (2026.04.20 기준)"

| 구분 | 한도 |
|---|---|
| REST 실전 | **1초당 18건** (계좌=앱키 단위) |
| REST 모의 | **1초당 1건** |
| 신규 실전 앱키 | 신청 후 **3일간 1초당 3건** (2026-04-03 시행; 유량 안내 공지는 "3영업일"로 표기). 해지 후 재등록도 신규로 간주. 모의는 해당 없음 |
| 접근토큰 발급 `/oauth2/tokenP` | 1초당 1건(공지) / "1분당 1회"(공식 README) — **보수적으로 분당 1회 미만** |
| 웹소켓 접속키 발급 | 초당 1건 |
| WebSocket | 앱키당 **1세션**, 실시간 등록 **합산 41건** (국내+해외+파생, 체결가+호가+체결통보 전부 합산) |
| 국내 잔고조회 | 시스템 전체 총량 초당 120건(전 고객 합산) — 간헐 실패 가능 |
| 국내 휴장일조회 | "가급적 **1일 1회**" **[샘플]** |
| 해외 상품기본정보 | **08:59~09:31 KST 호출 불가** (`EGW00317`) |

- 공지 권고: "동시 호출은 100~150ms 간격", "서버 분산 정책으로 일부 유량이 통과되지 않으면 즉시 재호출".
- 어댑터 권장값: **실전 min-interval 0.11s(≈9건/초), 신규 3일은 0.4s, 모의 1.1s.** 조회는 `EGW00201` 시 0.2s 후 최대 3회 재시도. **주문 POST는 절대 자동 재시도하지 않는다**(`base.py` 규칙).

### 1.6 대표 오류코드

| msg_cd | 의미 | 어댑터 처리 | 근거 |
|---|---|---|---|
| `EGW00201` | 초당 거래건수 초과 | 조회: 대기 후 재시도. 주문: `OrderAck(UNKNOWN)` 아님 — 접수 전 거절이므로 `REJECTED(retryable)` 로 봐도 되나, 본문 파싱 실패 시엔 UNKNOWN | [샘플] README, [3rd] |
| `EGW00123` | 기간이 만료된 token | 토큰 캐시 폐기 → 재발급 1회 → 조회만 재시도 | [3rd] |
| `EGW00121` | 유효하지 않은 token | 위와 같음 | [기억] |
| `EGW00133` | 접근토큰 발급 잠시 후 재시도(1분당 1회) | 60초 대기. 루프 금지 | [기억] |
| `EGW00317` | 09:00~09:30 조회 불가(해외 상품기본정보) | 시간대 회피, 마스터 파일 사용 | [포털] |
| `APBK0919` | 국내 장운영시간 아님 | `BrokerError(code, retryable=False)` | [3rd] |
| `APBK1664` | 해외 장운영시간 아님 | 위와 같음 | [3rd] |
| `APBK0656` | 종목 없음 | `BrokerError` | [3rd] |
| `90070000` | 모의투자 처리계좌의 ID와 사용자정보 상이 (HTS ID 변경, 실전/모의 계좌 혼동) | 설정 오류로 표시 | [포털] |
| `40910000` | 모의투자 주문 불가 계좌(모의계좌 기간 만료) | 모의계좌 재발급 안내 | [포털] |
| "처리계좌의 ID와 사용자정보가 상이하여 주문처리 불가능" | HTS ID 변경 후 옛 앱키 사용 (2026-08-17~, 해외 잔고·미체결) | 재신청 안내 | [포털] |
| `ERROR : INPUT INVALID_CHECK_INQR_DVSN` | 국내 잔고 `INQR_DVSN=02` | 01로 고정 | [포털] |

전체 오류코드 표는 포털 `FAQ > 오류코드` (`/faq-error-code`)에 있다 — 본 문서 작성 시 읽지 않음 **[미확인]**.

---

## 2. 인증

### 2.1 접근토큰 발급 **[포털]** 접근토큰발급(P)[인증-001]

| 항목 | 값 |
|---|---|
| Method / URL | `POST /oauth2/tokenP` (실전·모의 각 도메인) |
| TR ID | 없음 |
| 헤더 | `content-type: application/json` (authorization 불필요) |
| 요청 본문 | `grant_type`="client_credentials" (Y,18) · `appkey` (Y,36) · `appsecret` (Y,180) — **소문자 키** |
| 응답 | `access_token`(≤350) · `token_type`="Bearer" · `expires_in`(초, Number) · `access_token_token_expired`("YYYY-MM-DD HH:MM:SS", KST) |

- **유효기간 24시간, "1일 1회 발급 원칙", 갱신 주기 6시간** — 발급 후 6시간 이내 재호출은 **같은 토큰**을 돌려준다 **[포털]**.
- 발급할 때마다 **알림톡이 간다** **[샘플]** 주석("발급시 알림톡 무조건 발송").
- 제휴법인은 3개월/Refresh 1년 — 개인과 무관 **[포털]**.

**캐시 전략(필수)**

1. 토큰과 만료시각을 파일에 저장한다. 실전/모의를 **다른 파일**로 분리 (샘플도 `KIS{YYYYMMDD}_{prod|vps}`). 저장 위치는 저장소 밖(`%LOCALAPPDATA%` 등), 사용자 전용 권한. **절대 커밋 금지.**
2. 프로세스 시작 시 캐시의 `access_token_token_expired - 30분 > now` 면 재사용, 아니면 발급.
3. 21:00 일일 점검과 UI 프로세스가 **동시에 발급하지 않도록** 파일 락(또는 "발급은 한 프로세스만") 을 둔다 — 6시간 이내면 같은 토큰이 오므로 치명적이진 않지만 알림톡과 분당 1회 제한에 걸린다.
4. `EGW00123/EGW00121` 을 받으면 캐시를 지우고 **1회만** 재발급. 실패하면 중단하고 사용자에게 알림.
5. 예외·로그에 토큰/앱키/시크릿/계좌번호가 나오지 않게 가린다(`base.py` 규칙). `requests` 예외 문자열에 URL·헤더가 섞여 나올 수 있다.

### 2.2 접근토큰 폐기 **[포털]** 접근토큰폐기(P)[인증-002]

| 항목 | 값 |
|---|---|
| Method / URL | `POST /oauth2/revokeP` |
| 요청 본문 | `appkey`, `appsecret`, `token` **[샘플]** (공식 Postman 컬렉션 `J_토큰폐기`; 포털에서는 상단 표만 확인) |
| 응답 | `code`, `message` **[기억]** |

일상 운용에서는 **호출하지 않는다**(폐기 후 재발급은 발급 횟수만 늘린다). 키 유출 의심 시에만.

### 2.3 해시키 — 사용 금지

`POST /uapi/hashkey` 는 2026-11-24 공지로 호출 중단 요청됨 **[포털]**. 공식 샘플도 호출부가 주석 처리돼 있다 **[샘플]** (`# if (hashFlag): set_order_hash_key(...)`).

### 2.4 WebSocket 접속키 **[포털]** 실시간 (웹소켓) 접속키 발급[실시간-000]

| 항목 | 값 |
|---|---|
| Method / URL | `POST /oauth2/Approval` (REST 도메인) |
| 요청 본문 | `grant_type`="client_credentials" · `appkey` · **`secretkey`** (← `appsecret` 이 아니다) |
| 응답 | `approval_key` |

- 접속키 유효 24시간이지만 **세션 연결 시 1회만 쓰인다** — 연결이 유지되는 한 재발급 불필요 **[포털]**. 재연결할 때 새로 받는 것이 안전하다.
- 발급 초당 1건 제한 **[포털]**.

---

## 3. 국내주식

계좌 파라미터는 모든 주문/계좌 API 공통: `CANO`(계좌 앞 8자리), `ACNT_PRDT_CD`(뒤 2자리, 종합계좌 `01`).

### 3.1 엔드포인트 요약

| 기능 | Method · URL (`/uapi/domestic-stock/v1` 생략) | TR ID 실전 | TR ID 모의 | 근거 |
|---|---|---|---|---|
| 현재가 | GET `/quotations/inquire-price` | `FHKST01010100` | 같음 | [샘플] |
| 호가 | GET `/quotations/inquire-asking-price-exp-ccn` | `FHKST01010200` | 같음 | [샘플] |
| 일봉(기간별) | GET `/quotations/inquire-daily-itemchartprice` | `FHKST03010100` | 같음 | [샘플] |
| 잔고 | GET `/trading/inquire-balance` | `TTTC8434R` | `VTTC8434R` | [샘플][3rd] |
| 매수가능 | GET `/trading/inquire-psbl-order` | `TTTC8908R` | `VTTC8908R` | [샘플][3rd] |
| 매도가능수량 | GET `/trading/inquire-psbl-sell` | `TTTC8408R` | 미지원으로 판단 (샘플에 모의 분기 없음) | [샘플] |
| 현금 주문 | POST `/trading/order-cash` | 매도 `TTTC0011U` · 매수 `TTTC0012U` | 매도 `VTTC0011U` · 매수 `VTTC0012U` | **[포털]** |
| 정정/취소 | POST `/trading/order-rvsecncl` | `TTTC0013U` | `VTTC0013U` | **[포털]** |
| 미체결(정정취소가능주문) | GET `/trading/inquire-psbl-rvsecncl` | `TTTC0084R` | **모의투자 미지원** | [포털]† |
| 일별 주문체결 | GET `/trading/inquire-daily-ccld` | 3개월 이내 `TTTC0081R` · 이전 `CTSC9215R` | `VTTC0081R` · `VTSC9215R` | [샘플] |
| 예약주문 접수 | POST `/trading/order-resv` | `CTSC0008U` | **모의투자 미지원** | **[포털]** |
| 예약주문 조회 | GET `/trading/order-resv-ccnl` | `CTSC0004R` | **모의투자 미지원** | [포털]† |
| 예약주문 정정/취소 | POST `/trading/order-resv-rvsecncl` | 정정 `CTSC0013U` · 취소 `CTSC0009U` | **모의투자 미지원** | [포털]† |
| 휴장일 | GET `/quotations/chk-holiday` | `CTCA0903R` | **모의투자 미지원** | [포털]† |
| 종목 기본정보 | GET `/quotations/search-stock-info` | `CTPF1002R` | [미확인] | [샘플] |

† 포털 상단 표의 "모의 Domain" 칸이 URL이 아니라 "모의…"로 시작하는 것까지 확인했다(전체 문구 "모의투자 미지원"은 예약주문 접수 문서에서 확인). 공식 샘플도 이 함수들에는 모의 분기(`env_dv`)가 없고, 구 모의계좌 Postman 컬렉션(v1.6)의 국내주식 주문/계좌 항목은 **현금주문·정정취소·일별주문체결·잔고·매수가능 5개뿐**이다 **[샘플]**.

**→ 모의투자(mock)의 국내주식은 "당일 일반 주문"만 된다. 예약주문(다음 영업일 전송)은 실전에서만 가능.**

구 TR ID(서드파티에 남아 있음): 주문 `TTTC0802U/0801U`, 정정취소 `TTTC0803U`, 미체결 `TTTC8036R`, 일별체결 `TTTC8001R/CTSC9115R` **[3rd]**. 포털·공식 샘플(2026-11)은 전부 신 ID이므로 **신 ID를 쓴다.** 구 ID가 아직 받아들여지는지는 **[실계정]**.

### 3.2 현재가 — `inquire-price`

| 요청(쿼리) | 값 |
|---|---|
| `FID_COND_MRKT_DIV_CODE` | `J` KRX · `NX` NXT · `UN` 통합 **[샘플]** |
| `FID_INPUT_ISCD` | 종목코드 6자리 (ETN은 `Q`+6자리) **[샘플]** |

| 응답 `output` 핵심 필드 | 의미 |
|---|---|
| `stck_prpr` | 현재가 |
| `stck_sdpr` | 기준가(통상 전일 종가. 권리락일엔 조정됨) |
| `prdy_vrss`, `prdy_vrss_sign`, `prdy_ctrt` | 전일 대비 · 부호 · 등락률 |
| `stck_oprc`, `stck_hgpr`, `stck_lwpr` | 시·고·저 |
| `stck_mxpr`, `stck_llam` | 상한가 · 하한가 |
| `acml_vol`, `acml_tr_pbmn` | 누적 거래량 · 거래대금 |
| **`aspr_unit`** | **호가단위** — 지정가 가격 검증에 사용 |
| `iscd_stat_cls_code`, `temp_stop_yn`, `vi_cls_code`, `mrkt_warn_cls_code`, `sltr_yn`, `mang_issu_cls_code` | 종목 상태 · 임시정지 · VI · 시장경고 · 정리매매 · 관리종목 |

모든 값은 **문자열**이다. 응답에 시각 필드가 없으므로 `Quote.ts` 는 수신 시각으로 채운다. 실시간이 필요하면 WebSocket(§5).

### 3.3 일봉 — `inquire-daily-itemchartprice` (선택)

쿼리: `FID_COND_MRKT_DIV_CODE`(J/NX/UN) · `FID_INPUT_ISCD` · `FID_INPUT_DATE_1`(시작 YYYYMMDD) · `FID_INPUT_DATE_2`(종료) · `FID_PERIOD_DIV_CODE`(`D` 일 / `W` 주 / `M` 월 / `Y` 년) · `FID_ORG_ADJ_PRC`(`0` 수정주가 / `1` 원주가). 1회 최대 100건 **[샘플]**.
응답 `output2[]`: `stck_bsop_date`(영업일) · `stck_clpr`(종가) · `stck_oprc` · `stck_hgpr` · `stck_lwpr` · `acml_vol` · `flng_cls_code`(락 구분).

### 3.4 잔고 — `inquire-balance`

| 요청(쿼리) | 값 | 비고 |
|---|---|---|
| `CANO`, `ACNT_PRDT_CD` | 계좌 | |
| `AFHR_FLPR_YN` | **`N` KRX 정규장 종가 · `X` NXT · `Y` KRX+NXT 통합시세** | 2026-09-14 의미 변경 **[포털]** (샘플 docstring의 "Y: 시간외단일가"는 낡음) |
| `OFL_YN` | `""` | [샘플] |
| `INQR_DVSN` | **`01` 고정** | `02` 는 오류 **[포털]** 2026-02-10 |
| `UNPR_DVSN` | `01` | [샘플] |
| `FUND_STTL_ICLD_YN` | `N` | [샘플] |
| `FNCG_AMT_AUTO_RDPT_YN` | `N` | [샘플] |
| `PRCS_DVSN` | `00` 전일매매 포함 · `01` 미포함 | [샘플] |
| `CTX_AREA_FK100`, `CTX_AREA_NK100` | 연속조회 키 | 실전 50건/회, 모의 20건/회 [샘플] |

| 응답 | 필드 | 의미 |
|---|---|---|
| `output1[]` (종목별) | `pdno` · `prdt_name` | 종목코드 · 이름 |
| | `hldg_qty` | 보유수량 |
| | **`ord_psbl_qty`** | **주문가능수량(= 매도 가능 수량)** → `BrokerPosition.sellable_qty` |
| | `pchs_avg_pric` · `pchs_amt` | 매입평균가 · 매입금액 |
| | `prpr` · `evlu_amt` · `evlu_pfls_amt` · `evlu_pfls_rt` | 현재가 · 평가금액 · 평가손익 · 손익률 |
| | `thdt_buyqty` · `thdt_sll_qty` | 금일 매수/매도 수량 |
| `output2[]` (계좌 합계) | `dnca_tot_amt` | 예수금 총액 |
| | `nxdy_excc_amt` · `prvs_rcdl_excc_amt` | 익일(D+1) 정산금액 · 가수도(D+2) 정산금액 |
| | `tot_evlu_amt` · `nass_amt` · `pchs_amt_smtl_amt` · `evlu_amt_smtl_amt` · `evlu_pfls_smtl_amt` | 총평가 · 순자산 · 매입합계 · 평가합계 · 손익합계 |

- 당일 전량 매도한 종목이 `hldg_qty=0` 행으로 남는다(D-2까지) **[샘플]** → `hldg_qty > 0` 만 포지션으로.
- `INQR_DVSN=01`(대출일별)에서 현금 보유분이 종목당 1행으로 오는지는 **[실계정]**. 같은 `pdno` 가 여러 행이면 합산한다.

### 3.5 매수가능 / 매도가능

**`inquire-psbl-order`** 쿼리: `PDNO` · `ORD_UNPR` · `ORD_DVSN` · `CMA_EVLU_AMT_ICLD_YN`(`N`) · `OVRS_ICLD_YN`(`N`).
응답 `output`: `ord_psbl_cash`(주문가능현금) · **`nrcvb_buy_amt`(미수 없는 매수금액)** · `nrcvb_buy_qty` · `max_buy_amt` · `max_buy_qty` · `psbl_qty_calc_unpr`.
- 수량을 볼 때는 **`ORD_DVSN="01"`(시장가)** 로 조회해야 종목 증거금률이 반영된다 **[샘플]**.
- 현금만 알고 싶을 때 `PDNO`/`ORD_UNPR` 을 비워도 되는지는 **[기억]** → 안전하게 보유 종목 코드 또는 `005930` + `ORD_UNPR="0"` + `ORD_DVSN="01"` 로 호출하고 `nrcvb_buy_amt` 를 쓴다.

**`inquire-psbl-sell`** 쿼리: `PDNO`. 응답: `ord_psbl_qty` · `cblc_qty` · `pchs_avg_pric` · `now_pric` **[샘플]**. (잔고조회의 `ord_psbl_qty` 로 충분하므로 선택.)

### 3.6 현금 주문 — `order-cash` **[포털]** 주식주문(현금)[v1_국내주식-001]

| 본문 필드 | 필수 | 길이 | 값 |
|---|---|---|---|
| `CANO` | Y | 8 | 종합계좌번호 |
| `ACNT_PRDT_CD` | Y | 2 | 상품유형코드 |
| `PDNO` | Y | 12 | 종목코드 6자리 (ETN 7자리) |
| `SLL_TYPE` | N | 2 | `01` 일반매도 · `02` 임의매매 · `05` 대차매도. 미입력 시 01 |
| `ORD_DVSN` | Y | 2 | 아래 코드표 |
| `ORD_QTY` | Y | 10 | 주문수량 (문자열) |
| `ORD_UNPR` | Y | 19 | 주문단가. **시장가 등은 `"0"`** |
| `CNDT_PRIC` | N | 19 | 조건가격 — **스톱지정가(`22`)일 때만 필수** |
| `EXCG_ID_DVSN_CD` | N | 3 | `KRX` · `NXT` · `SOR`. 미입력 시 KRX. **모의투자는 KRX만** |

응답 `output`: `KRX_FWDG_ORD_ORGNO`(주문조직번호 — 정정/취소에 필요) · `ODNO`(주문번호) · `ORD_TMD`(주문시각 HHMMSS).

**`ORD_DVSN` 코드표 (2026-12-22 포털 기준, 전체)**

| 코드 | KRX | NXT | SOR | 의미 |
|---|---|---|---|---|
| `00` | ● | ● | ● | 지정가 |
| `01` | ● | — | ● | 시장가 |
| `02` | ● | — | — | 조건부지정가 |
| `03` | ● | ● | ● | 최유리지정가 |
| `04` | ● | ● | ● | 최우선지정가 |
| `05` | ● | — | — | 장전 시간외 |
| `06` | ● | — | — | 장후 시간외 |
| `11` / `12` | ● | ● | ● | IOC지정가 / FOK지정가 |
| `13` / `14` | ● | ● | ● | IOC시장가 / FOK시장가 |
| `15` / `16` | ● | ● | ● | IOC최유리 / FOK최유리 |
| `21` | ● | ● | — | 중간가 |
| **`22`** | ● | ● | — | **스톱지정가** (`CNDT_PRIC` 필수) |
| `23` / `24` | ● | ● | — | 중간가IOC / 중간가FOK |
| `27` / `28` / `29` | — | ● | — | NXT GTP(Good Till Pre-Market) 지정가 / 최유리 / 최우선 — 미체결은 프리마켓 종료(08:50)에 일괄 취소 |
| `41` / `42` / `43` | ● | — | — | KRX애프터마켓 지정가 / 지정가IOC / 지정가FOK |
| `44` / `45` / `46` | ● | — | — | KRX애프터마켓 최유리지정가 / IOC / FOK |
| `47` | ● | — | — | KRX애프터마켓 최우선지정가 |

- `07`(시간외 단일가)은 **없어졌다** — KRX 시간외단일가 폐지, 애프터마켓(16:00~20:00) 신설 (2026-09-14). 애프터마켓은 정규장과 분리된 시장이라 **전용 코드(41~47)를 써야 하고, ETP는 거래 불가** **[포털]**.
- `ORD_UNPR` 이 없는 주문은 상한가로 주문금액을 잡았다가 체결가로 정산한다 **[포털]** → 시장가 매수는 예수금이 상한가 기준으로 묶인다.
- 스톱지정가의 발동 방향·가격 조건(매도 시 `CNDT_PRIC ≥ ORD_UNPR` 여야 하는지 등)과 접수 가능 시간대는 **[미확인]**.

### 3.7 정정/취소 — `order-rvsecncl` **[샘플]**

| 본문 필드 | 값 |
|---|---|
| `KRX_FWDG_ORD_ORGNO` | 주문 응답의 조직번호 |
| `ORGN_ODNO` | 원주문번호 |
| `ORD_DVSN` | 주문구분 (취소 예시는 `00` — 구 Postman **[샘플]**, python-kis **[3rd]**) |
| `RVSE_CNCL_DVSN_CD` | `01` 정정 · `02` 취소 |
| `ORD_QTY` | 정정/취소 수량. 전량 취소 예: python-kis는 `"0"` + `QTY_ALL_ORD_YN="Y"` **[3rd]**, 구 Postman은 원주문 수량 + `"Y"` **[샘플]** → **잔량(`psbl_qty`)을 넣고 `QTY_ALL_ORD_YN="Y"`** 로 통일 권장 |
| `ORD_UNPR` | 정정 단가. 취소는 `"0"` **[3rd]** (구 Postman 예시는 원 단가) |
| `QTY_ALL_ORD_YN` | `Y` 잔량 전부 · `N` 일부 |
| `EXCG_ID_DVSN_CD` | `KRX`/`NXT`/`SOR` — 원주문과 같게 |
| `CNDT_PRIC` | (선택) 스톱지정가 조건가격 |

응답 `output`: `krx_fwdg_ord_orgno` · `odno`(정정/취소 주문의 **새 주문번호**) · `ord_tmd`.
공식 안내: 정정취소 전에 **반드시 `inquire-psbl-rvsecncl` 로 `psbl_qty` 를 확인**하라 **[샘플]**.

### 3.8 미체결 — `inquire-psbl-rvsecncl` **[샘플]**

쿼리: `INQR_DVSN_1`(`0` 주문순 / `1` 종목순) · `INQR_DVSN_2`(`0` 전체 / `1` 매도 / `2` 매수) · `CTX_AREA_FK100/NK100`. 50건/회.
응답 `output[]`: `ord_gno_brno`(주문채번지점번호 = 조직번호) · `odno` · `orgn_odno` · `pdno` · `prdt_name` · `sll_buy_dvsn_cd`(`01` 매도 / `02` 매수) · `ord_dvsn_cd` · `ord_qty` · `ord_unpr` · `ord_tmd` · `tot_ccld_qty` · `tot_ccld_amt` · **`psbl_qty`(정정취소 가능 수량 = 미체결 잔량)** · `excg_id_dvsn_cd` · `stpm_cndt_pric`(스톱 조건가격) · `stpm_efct_occr_yn`(스톱 발동 여부).
- **모의투자 미지원** [포털]† → 모의에서는 `inquire-daily-ccld` 의 `CCLD_DVSN="02"`(미체결)로 대체한다.
- 구 Postman 예시 쿼리: `INQR_DVSN_1=1`, `INQR_DVSN_2=0` **[샘플]**.

### 3.9 일별 주문체결 — `inquire-daily-ccld` **[샘플]**

| 쿼리 | 값 |
|---|---|
| `INQR_STRT_DT`, `INQR_END_DT` | YYYYMMDD |
| `SLL_BUY_DVSN_CD` | `00` 전체 · `01` 매도 · `02` 매수 |
| `PDNO` | 종목코드(공란 = 전체) |
| `CCLD_DVSN` | `00` 전체 · `01` 체결 · `02` 미체결 |
| `INQR_DVSN` | `00` 역순 · `01` 정순 |
| `INQR_DVSN_3` | `00` 전체 (`01` 현금 …) |
| `ORD_GNO_BRNO`, `ODNO` | 특정 주문만 볼 때. 아니면 `""` |
| `INQR_DVSN_1` | `""` 전체 |
| `EXCG_ID_DVSN_CD` | (선택) `KRX`/`NXT`/`SOR`/`ALL` |
| `CTX_AREA_FK100/NK100` | 연속조회. 실전 100건/회, 모의 15건/회 |

응답 `output1[]`: `ord_dt` · `ord_gno_brno` · `odno` · `orgn_odno` · `sll_buy_dvsn_cd` · `pdno` · `prdt_name` · `ord_dvsn_cd` · `ord_qty` · `ord_unpr` · `ord_tmd` · **`tot_ccld_qty`(총체결수량)** · **`avg_prvs`(평균 체결가)** · `tot_ccld_amt` · **`rmn_qty`(잔여수량)** · **`rjct_qty`(거부수량)** · **`cncl_yn`(취소여부)** · `cnc_cfrm_qty`(취소확인수량) · `excg_id_dvsn_cd` · `stpm_cndt_pric`.
`output2`: `tot_ord_qty` · `tot_ccld_qty` · `tot_ccld_amt` · `prsm_tlex_smtl`(추정 제비용) · `pchs_avg_pric`.
- 3개월 이전 조회(`CTSC9215R`)는 장중 지연 가능 — 15:30 이후, 짧은 기간으로 **[샘플]**.
- 체결 건별이 아니라 **주문별 집계**다. 건별 체결가는 WebSocket 체결통보(§5.4)로만 얻는다.

### 3.10 예약주문 — **실전 전용(모의투자 미지원)** **[포털]** (세부 문구는 **[샘플]** docstring = 포털 개요)

**접수 `order-resv` (`CTSC0008U`)**

| 본문 필드 | 값 |
|---|---|
| `PDNO` | 종목코드 6자리 |
| `ORD_QTY` | 수량 |
| `ORD_UNPR` | 단가. **시장가/장전 시간외는 `"0"`** |
| `SLL_BUY_DVSN_CD` | `01` 매도 · `02` 매수 |
| `ORD_DVSN_CD` | **`00` 지정가 · `01` 시장가 · `02` 조건부지정가 · `05` 장전 시간외** (이 4개뿐 — 스톱지정가 예약 불가) |
| `ORD_OBJT_CBLC_DVSN_CD` | `10` 현금 (12~28은 대출/상환) |
| `RSVN_ORD_END_DT` | (선택) 기간예약 종료일 YYYYMMDD — 익영업일부터 **달력일 최대 30일** |
| `LOAN_DT`, `LDNG_DT` | (선택) 신용/대여용 |

응답 `output`: `RSVN_ORD_SEQ`(예약주문 순번). 다른 필드(조직번호 등)가 오는지는 **[실계정]**.

- **접수 가능 시간: 15:40 ~ 다음 영업일 07:30** (서버 초기화 **23:40~00:10 제외**).
- 종료일 미입력 = 일반예약(최초 도래 영업일에 1회 전송). 종료일 입력 = **기간예약**: 미체결 수량을 종료일까지 **매 영업일 재주문**. 계좌당 최대 1,000건.
- 기간예약 자동배치(약 15:35~15:55) 중에는 조회가 제한될 수 있다.
- **처리 결과는 통보되지 않는다** — 주문처리일 장 시작 전에 조회로 확인해야 한다. 거부 사유: 매수가능금액 부족, 매도가능수량 부족, 호가단위 오류, 상·하한가 변경 등.
- 기간예약을 장 시작 후 취소하면 **이후 회차만** 취소된다(이미 전환된 당일 주문은 그대로).

**조회 `order-resv-ccnl` (`CTSC0004R`)** 쿼리: `RSVN_ORD_ORD_DT`(시작일) · `RSVN_ORD_END_DT`(종료일) · `RSVN_ORD_SEQ`(선택) · `TMNL_MDIA_KIND_CD`=`00` · `PRCS_DVSN_CD`(`0` 전체) · `CNCL_YN`(`Y`) · `PDNO` · `SLL_BUY_DVSN_CD` · `CTX_AREA_FK200/NK200`. 20건/회.
응답 `output[]`: `rsvn_ord_seq` · `rsvn_ord_ord_dt` · `rsvn_ord_rcit_dt` · `pdno` · `sll_buy_dvsn_cd` · `ord_dvsn_cd` · `ord_rsvn_qty` · `ord_rsvn_unpr` · `tot_ccld_qty` · `tot_ccld_amt` · **`odno`(전환된 실제 주문번호)** · **`prcs_rslt`(처리결과)** · **`rjct_rson2`(거부사유)** · `cncl_ord_dt` · `rsvn_end_dt`.
`PRCS_DVSN_CD`/`CNCL_YN` 의 전체 허용값과 `prcs_rslt` 문자열 목록은 **[미확인]**.

**정정/취소 `order-resv-rvsecncl`** (취소 `CTSC0009U`, 정정 `CTSC0013U`) **[포털]** 요청 본문 표

| 필드 | 필수 | 길이 | 쓰임 |
|---|---|---|---|
| **`RSVN_ORD_SEQ`** | **Y** | 10 | 정정/취소 — 예약주문 순번(접수 응답값) |
| `RSVN_ORD_ORGNO` | N | 5 | 정정/취소 — 예약주문조직번호(생략 가능) |
| `RSVN_ORD_ORD_DT` | N | 8 | 정정/취소 — 예약주문 주문일자(생략 가능) |
| `PDNO`, `ORD_QTY`, `ORD_UNPR`, `SLL_BUY_DVSN_CD`, `ORD_DVSN_CD`, `ORD_OBJT_CBLC_DVSN_CD` | Y | | **정정에서만** (표기는 Y이나 설명이 "[정정]") |
| `LOAN_DT`, `RSVN_ORD_END_DT`, `CTAL_TLNO` | N | | 정정에서만 |

- **취소는 `CANO` + `ACNT_PRDT_CD` + `RSVN_ORD_SEQ` 만으로 된다** — 구 Postman 취소 예시도 이 3개만 보낸다 **[샘플]**. (현행 파이썬 샘플이 `rsvn_ord_orgno`·`rsvn_ord_ord_dt` 를 필수 인자로 받는 것은 과잉.)
- 응답 `output.nrml_prcs_yn`(정상처리여부) **[샘플]**.

### 3.11 휴장일 — `chk-holiday` (`CTCA0903R`) **[샘플]**

쿼리: `BASS_DT`(YYYYMMDD) · `CTX_AREA_FK=""` · `CTX_AREA_NK=""`. 응답 `output[]`(기준일부터 여러 날): `bass_dt` · `wday_dvsn_cd` · `bzdy_yn`(영업일) · `tr_day_yn`(거래일) · **`opnd_yn`(개장일 — 주문 가능 여부는 이것)** · `sttl_day_yn`(결제일).
**하루 1회만** 부르고 결과를 캐시한다. **모의투자 미지원** [포털]† → 모의 모드에서는 자체 달력(`exchange_calendars` 등)으로 대체.

### 3.12 호가단위

`inquire-price` 응답의 **`aspr_unit`** 을 쓴다 **[샘플]**. 참고용 KRX 규칙(2023-01 개편, **[기억]**): 2,000원 미만 1원 / ~5,000원 5원 / ~20,000원 10원 / ~50,000원 50원 / ~200,000원 100원 / ~500,000원 500원 / 그 이상 1,000원. ETF·ETN은 2,000원 미만 1원, 이상 5원.

### 3.13 종목 마스터(선택) **[샘플]** `stocks_info/kis_kospi_code_mst.py`

`https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip` (KOSDAQ `kosdaq_code.mst.zip`). cp949 고정폭: 각 행의 **뒤 228바이트**(KOSDAQ은 222 **[기억]**)가 속성부, 앞부분이 단축코드(9)·표준코드(12)·한글명. (본 조사에서 실제 다운로드는 하지 않음.)

---

## 4. 해외주식 (미국)

### 4.1 거래소 코드 — 시세용과 주문용이 다르다

| 거래소 | 시세 `EXCD` | 주문·잔고 `OVRS_EXCG_CD` | 주간거래 시세 `EXCD` | 상품기본정보 `PRDT_TYPE_CD` | 마스터 파일 | 근거 |
|---|---|---|---|---|---|---|
| 나스닥 | `NAS` | `NASD` | `BAQ` | `512` | `nasmst.cod` | [샘플][3rd] |
| 뉴욕 | `NYS` | `NYSE` | `BAY` | `513` | `nysmst.cod` | [샘플][3rd] |
| 아멕스 | `AMS` | `AMEX` | `BAA` | `529` | `amsmst.cod` | [샘플][3rd] |

- 잔고·미체결·체결내역 조회에서 `OVRS_EXCG_CD="NASD"` 는 **실전에서 "미국 전체"** 를 뜻한다. 잔고조회는 실전에 한해 `NAS`(나스닥만)도 받는다. **모의투자는 거래소별로 따로**(`NASD`/`NYSE`/`AMEX`) 조회한다 **[샘플]**.
- NYSE Arca 상장 ETF(SPY 등)가 `AMS/AMEX` 로 분류된다는 점은 **[기억]** — 마스터 파일로 확인할 것.

**티커 → 거래소 코드 알아내기 (우선순위)**

1. **보유 종목**: 해외 잔고(§4.4) `output1[].ovrs_excg_cd` 에 주문용 코드가 들어 있다 → 보유 5종목은 추가 조회가 필요 없다 **[샘플]**.
2. **종목 마스터 파일** **[샘플]** `stocks_info/overseas_stock_code.py`: `https://new.real.download.dws.co.kr/common/master/{nas|nys|ams}mst.cod.zip` → 압축 안의 `{val}mst.cod`, **탭 구분, cp949, 헤더 행 없음**, 24열:
   `National code, Exchange id, Exchange code, Exchange name, Symbol, realtime symbol, Korea name, English name, Security type(1:Index,2:Stock,3:ETP(ETF),4:Warrant), currency, float position, data type, base price, Bid order size, Ask order size, market start time(HHMM), market end time(HHMM), DR 여부, DR 국가코드, 업종분류코드, 지수구성종목 존재 여부, Tick size Type, 구분코드(001:ETF…), Tick size type 상세`.
   - `Exchange code` = 시세용 3자리(NAS/NYS/AMS), `Symbol` = 티커, `realtime symbol` = WebSocket용 키.
   - **주의**: 공식 샘플은 `pd.read_table(..., sep='\t')` 를 `header=None` 없이 읽어 **첫 종목 한 줄을 헤더로 날린다.** 구현에서는 `header=None, names=[...], dtype=str` 로 읽을 것.
   - 샘플은 `ssl._create_unverified_context` 로 인증서 검증을 끈다 — 따라 하지 말고 기본 검증으로 받는다. (본 조사에서 실제 다운로드는 하지 않음 → 열 수·URL 생존은 첫 실행 때 확인.)
3. **상품기본정보 API**(§4.11)를 512→513→529 순으로 시도. 단 **08:59~09:31 KST 불가**.

티커 표기(예: `BRK.B` ↔ `BRK/B`)는 마스터 파일의 `Symbol` 을 따른다 **[미확인]**.

### 4.2 엔드포인트 요약

| 기능 | Method · URL | TR ID 실전 | TR ID 모의 | 근거 |
|---|---|---|---|---|
| 현재체결가 | GET `/uapi/overseas-price/v1/quotations/price` | `HHDFS00000300` | 같음 | [샘플] |
| 현재가 상세 | GET `/uapi/overseas-price/v1/quotations/price-detail` | `HHDFS76200200` | [미확인] | [샘플] |
| 현재가 1호가 | GET `/uapi/overseas-price/v1/quotations/inquire-asking-price` | `HHDFS76200100` | [미확인] | [샘플] |
| 기간별시세(일봉) | GET `/uapi/overseas-price/v1/quotations/dailyprice` | `HHDFS76240000` | 같음 | [샘플] |
| 잔고 | GET `/uapi/overseas-stock/v1/trading/inquire-balance` | `TTTS3012R` | `VTTS3012R` | [샘플][3rd] |
| 체결기준 현재잔고 | GET `/uapi/overseas-stock/v1/trading/inquire-present-balance` | `CTRP6504R` | `VTRP6504R` | [샘플][3rd] |
| 매수가능금액 | GET `/uapi/overseas-stock/v1/trading/inquire-psamount` | `TTTS3007R` | `VTTS3007R` | [샘플][3rd] |
| **주문** | POST `/uapi/overseas-stock/v1/trading/order` | 매수 `TTTT1002U` · 매도 `TTTT1006U` | 매수 `VTTT1002U` · **매도 `VTTT1001U`** | **[포털]** |
| 정정/취소 | POST `/uapi/overseas-stock/v1/trading/order-rvsecncl` | `TTTT1004U` | `VTTT1004U` | [샘플][3rd] |
| 미체결내역 | GET `/uapi/overseas-stock/v1/trading/inquire-nccs` | `TTTS3018R` | **모의투자 미지원** | **[포털]** |
| 주문체결내역 | GET `/uapi/overseas-stock/v1/trading/inquire-ccnl` | `TTTS3035R` | `VTTS3035R` | [샘플][3rd] |
| **예약주문 접수** | POST `/uapi/overseas-stock/v1/trading/order-resv` | 매수 `TTTT3014U` · 매도 `TTTT3016U` | 매수 `VTTT3014U` · 매도 `VTTT3016U` | **[포털]** |
| 예약주문 조회 | GET `/uapi/overseas-stock/v1/trading/order-resv-list` | `TTTT3039R` | **모의투자 미지원** | **[포털]** |
| 예약주문 취소 | POST `/uapi/overseas-stock/v1/trading/order-resv-ccnl` | `TTTT3017U` | `VTTT3017U` | **[포털]** |
| 미국 주간주문 | POST `/uapi/overseas-stock/v1/trading/daytime-order` | 매수 `TTTS6036U` · 매도 `TTTS6037U` | **모의투자 미지원** | **[포털]** |
| 미국 주간 정정취소 | POST `/uapi/overseas-stock/v1/trading/daytime-order-rvsecncl` | `TTTS6038U` | 미지원 | [샘플] |
| 결제일(휴장) 조회 | GET `/uapi/overseas-stock/v1/quotations/countries-holiday` | `CTOS5011R` | [미확인] | [샘플] |
| 상품기본정보 | GET `/uapi/overseas-price/v1/quotations/search-info` | `CTPF1702R` | [미확인] | [샘플] |

> **함정**: 공식 샘플 `order()` 는 모의일 때 `"V" + tr_id[1:]` 로 바꾸므로 미국 매도가 `VTTT1006U` 가 된다. 포털 문서와 python-kis는 **`VTTT1001U`**. 포털을 따른다. `VTTT1006U` 가 받아들여지는지는 **[실계정]**.

### 4.3 시세

**현재체결가 `price`** 쿼리: `AUTH=""` · `EXCD`(`NAS`/`NYS`/`AMS`) · `SYMB`(티커).
응답 `output`: `rsym`(실시간 조회 종목코드, 예 `DNASAAPL`) · `zdiv`(소수점 자릿수) · **`last`(현재가)** · **`base`(전일 종가)** · `sign` · `diff` · `rate` · `tvol`(거래량) · `tamt` · `pvol`(전일 거래량) · `ordy`(매수가능 여부).
- 시각 필드가 없다 → `Quote.ts` 는 수신 시각.
- 거래소 코드가 틀리면 오류 대신 **빈 문자열 필드**가 올 수 있다 **[기억]** → `last == ""` 는 실패로 처리.

**현재가 상세 `price-detail`** 응답 `output`: `open` · `high` · `low` · `last` · `base` · `tvol` · `curr`(통화) · `zdiv` · `vnit`(매매단위) · **`e_ordyn`(거래가능 여부)** · **`e_hogau`(호가단위)** · `h52p`/`l52p` · `perx`/`pbrx`/`epsx` · `t_rate`(당일 환율) · `t_xprc`(원환산 가격) · `etyp_nm`(ETP 분류).

**1호가 `inquire-asking-price`** 응답 `output1`(`last`, `dymd` 호가일자, `dhms` 호가시간 …) · `output2`(**`pbid1` 매수호가, `pask1` 매도호가**, `vbid1`, `vask1`) **[샘플]**. → `Quote.bid/ask`.

**기간별시세 `dailyprice`** 쿼리: `AUTH=""` · `EXCD` · `SYMB` · `GUBN`(`0` 일 / `1` 주 / `2` 월) · `BYMD`(기준일 YYYYMMDD, 공란=최근) · `MODP`(`0` 미반영 / `1` 수정주가 반영).
응답 `output1`(`rsym`,`zdiv`,`nrec`) · `output2[]`: **`xymd`(일자)** · **`clos`(종가)** · `open` · `high` · `low` · `tvol` · `tamt` · `sign` · `diff` · `rate`. 1회 100건 **[기억]**.

**시세의 성격** — 포털 공지(2026-12-02)는 미국 시세를 **"나스닥 무료시세"** 로 부른다. WebSocket 문서는 "미국 — 실시간 무료(0분 지연), 장중 당일 시가는 상이할 수 있으며 익일 정정" 이라 적는다 **[샘플]**. 즉 지연은 없지만 **통합 시세(SIP)가 아닐 수 있다** → 종가 기준 손절 판정에 쓰는 "전일 종가"는 스크리너의 기존 데이터 소스와 대조하는 것이 안전하다. REST `price` 가 0분 지연인지 15분 지연인지는 문서에 명시가 없다 **[실계정]**.

### 4.4 잔고 — `inquire-balance` **[샘플]**

쿼리: `CANO` · `ACNT_PRDT_CD` · `OVRS_EXCG_CD`(실전 `NASD`=미국 전체 / 모의는 `NASD`,`NYSE`,`AMEX` 각각) · `TR_CRCY_CD`=`USD` · `CTX_AREA_FK200` · `CTX_AREA_NK200`.

| 응답 | 필드 | 의미 |
|---|---|---|
| `output1[]` | `ovrs_pdno` | 티커 |
| | `ovrs_item_name` | 종목명 **[기억]** (샘플 컬럼 매핑에는 없음) |
| | **`ovrs_cblc_qty`** | 잔고수량 |
| | **`ord_psbl_qty`** | **주문가능수량(매도 가능)** |
| | `pchs_avg_pric` | 매입평균가 (USD) |
| | `now_pric2` | 현재가 |
| | `frcr_pchs_amt1` · `ovrs_stck_evlu_amt` · `frcr_evlu_pfls_amt` · `evlu_pfls_rt` | 매입금액 · 평가금액 · 평가손익 · 손익률 |
| | **`ovrs_excg_cd`** | **주문용 거래소 코드** (`NASD`/`NYSE`/`AMEX`) |
| | `tr_crcy_cd` | 통화 |
| `output2` | `frcr_pchs_amt1` · `ovrs_rlzt_pfls_amt` · `ovrs_tot_pfls` · `tot_evlu_pfls_amt` · `tot_pftrt` | 합계 |

- 2026-08-17부터 HTS ID를 바꾼 뒤 옛 앱키로 이 API를 부르면 거절된다 **[포털]**.
- 2026-10-29 공지로 파생 API 응답에서 계좌번호 필드가 삭제됐다. 해외주식 잔고의 `cano`/`acnt_prdt_cd` 도 사라질 수 있으니 **의존하지 말 것**.
- 소수점 주식(미니스탁)은 별도 상품이다 — 이 API의 수량에 섞이는지 **[미확인]**.

### 4.5 체결기준 현재잔고 — `inquire-present-balance` **[샘플]**

쿼리: `WCRC_FRCR_DVSN_CD`(`01` 원화 / `02` 외화) · `NATN_CD`(`000` 전체 / `840` 미국) · `TR_MKET_CD`(`00` 전체; 840일 때 `01` 나스닥 `02` 뉴욕 `05` 아멕스) · `INQR_DVSN_CD`(`00` 전체 / `01` 일반 해외주식 / `02` 미니스탁).

| 응답 | 핵심 필드 |
|---|---|
| `output1[]` 종목별 | `pdno` · `prdt_name` · `cblc_qty13`(잔고) · `ord_psbl_qty1`(주문가능) · `avg_unpr3`(평균단가) · `ovrs_now_pric1` · `frcr_pchs_amt` · `frcr_evlu_amt2` · `evlu_pfls_amt2` · `evlu_pfls_rt1` · `bass_exrt`(기준환율) · `buy_crcy_cd` · `ovrs_excg_cd` · `thdt_buy_ccld_qty1` · `thdt_sll_ccld_qty1` |
| `output2[]` 통화별 | `crcy_cd` · **`frcr_dncl_amt_2`(외화 예수금)** · `frcr_drwg_psbl_amt_1`(외화 출금가능) · `nxdy_frcr_drwg_psbl_amt` · `frst_bltn_exrt`(최초 고시환율) · `frcr_buy_mgn_amt` |
| `output3` 합계 | `tot_asst_amt` · `tot_dncl_amt` · `dncl_amt`(원화 예수금) · `frcr_evlu_tota` · `evlu_amt_smtl` · `pchs_amt_smtl` · `evlu_pfls_amt_smtl` · `frcr_use_psbl_amt`(외화 사용가능) · `wdrw_psbl_tot_amt` · `ustl_sll_amt_smtl` / `ustl_buy_amt_smtl`(미결제 매도/매수) |

체결 직후(결제 전) 반영된 잔고를 볼 때 쓴다. 2026-06-15에 "체결기준 잔고 내 매입단가 상이" 장애 공지가 있었다(정상화) **[포털]** — 평균단가는 어댑터가 자체 장부와 대조할 것.

### 4.6 매수가능금액 — `inquire-psamount` **[샘플]**

쿼리: `OVRS_EXCG_CD` · `OVRS_ORD_UNPR`(주문단가) · `ITEM_CD`(티커).
응답 `output`: `tr_crcy_cd` · **`ord_psbl_frcr_amt`(주문가능 외화금액)** · `ovrs_ord_psbl_amt`(해외 주문가능금액) · `max_ord_psbl_qty` · `echm_af_ord_psbl_amt` / `echm_af_ord_psbl_qty`(환전 이후 주문가능 금액/수량 — 통합증거금) · `sll_ruse_psbl_amt`(매도 재사용 가능) · `exrt`(환율) · `frcr_ord_psbl_amt1` · `ovrs_max_ord_psbl_qty`.
- 종목·단가가 필수라 "현금만" 조회하려면 임의 보유 종목 + 현재가를 넣는다.

### 4.7 주문 — `order` **[포털]** 해외주식 주문[v1_해외주식-001]

| 본문 필드 | 필수 | 길이 | 값 |
|---|---|---|---|
| `CANO` · `ACNT_PRDT_CD` | Y | 8 · 2 | 계좌 |
| `OVRS_EXCG_CD` | Y | 4 | `NASD` · `NYSE` · `AMEX` (그 외 SEHK/SHAA/SZAA/TKSE/HASE/VNSE) |
| `PDNO` | Y | 12 | 티커 |
| `ORD_QTY` | Y | 10 | 수량(문자열, 정수 주) |
| `OVRS_ORD_UNPR` | Y | 31 | 1주당 가격. **시장가성 주문(MOO/MOC)은 공란이 아니라 `"0"`** |
| `CTAC_TLNO` | N | 20 | `""` |
| `MGCO_APTM_ODNO` | N | 12 | `""` |
| `SLL_TYPE` | N | 2 | **매도 `"00"`**, 매수는 `""`(제거) |
| `ORD_SVR_DVSN_CD` | Y | 1 | `"0"` |
| `ORD_DVSN` | Y | 2 | 아래 표 |
| `START_TIME` · `END_TIME` | N | 6 | TWAP/VWAP 전용 |
| `ALGO_ORD_TMD_DVSN_CD` | N | 2 | TWAP/VWAP 전용 (`00` 시간 직접입력 / `02` 정규장 종료까지) |

응답 `output`: `KRX_FWDG_ORD_ORGNO` · **`ODNO`(주문번호)** · `ORD_TMD`(주문시각, KST HHMMSS).

**미국 `ORD_DVSN` (전체)**

| 코드 | 의미 | 매수 `TTTT1002U` | 매도 `TTTT1006U` | 모의 |
|---|---|---|---|---|
| `00` | 지정가 | ● | ● | ● (모의는 **00만**) |
| `31` | MOO 장개시 시장가 | — | ● | — |
| `32` | LOO 장개시 지정가 | ● | ● | — |
| `33` | MOC 장마감 시장가 | — | ● | — |
| `34` | LOC 장마감 지정가 | ● | ● | — |
| `35` | TWAP 시간가중평균 | ● | ● | — |
| `36` | VWAP 거래량가중평균 | ● | ● | — |

- **일반 시장가도, 스톱·스톱리밋도 없다.** TWAP/VWAP는 분할시간 입력 필수, 정정 불가.
- **시장가 매수(MOO/MOC 매수)도 없다** — 매수는 `32 LOO`/`34 LOC` 까지.

**주문 가능 시간 (KST) [포털]** 주문 API 개요 + 공지 2026-12-02

| 세션 | 표준시(11월 첫 일요일~3월 둘째 일요일) | 서머타임 | 어느 API |
|---|---|---|---|
| 주간거래 | 10:00~18:00 | 10:00~17:00 | `daytime-order` (지정가만, 일부 종목만) |
| 프리마켓 | 18:00~23:30 | 17:00~22:30 | `order` |
| 정규장 | 23:30~06:00 | 22:30~05:00 | `order` |
| 애프터마켓 | 06:00~07:00 | 05:00~07:00 | `order` |
| 애프터마켓 연장 | 07:00~09:00 | 같음 | "연장참여" 신청자 — API 신청 방법 **[미확인]** |

- 운영시간 밖에서 `order` 를 부르면 **오류**가 난다(예약주문 API를 써야 한다).
- 프리마켓에 낸 지정가 주문이 정규장·애프터마켓까지 이어지는지: 공지가 "주간거래 미체결 주문은 프리마켓·정규장·애프터마켓으로 **연결되지 않고** 프리마켓 시작 전 자동 취소" 라고 대비해 적은 점에서 프리→정규→애프터는 이어지는 것으로 읽히나, **명시 문구는 없다 [실계정]**.
- 주문은 **당일 유효**. GTC/기간 지정 필드가 없다.
- 세션 경계는 하드코딩하지 말고 `zoneinfo("America/New_York")` 기준(프리 04:00, 정규 09:30~16:00, 애프터 ~17:00/20:00 ET)에서 환산한다.
- 2026-12-07 미국 야간 세션 확대 후에도 "Open API 이용은 그대로". 2027년 미국 24시간 거래 시행 시 재공지 예정 → **세션 표는 설정값으로 빼 둘 것**.
- 나스닥 시세는 17:55~18:00 KST 약 5분간 호가 제공 중단(체결가는 제공).

**주문유형별 마감 시각 [포털]** 공지 2025-07-18 + FAQ 2025-08-19 (지키지 않으면 2025-09-23부터 오류)

| 유형 | 나스닥 주문 | 나스닥 정정·취소 | 뉴욕 | 아멕스(주문·정정·취소) |
|---|---|---|---|---|
| 지정가 | (제한 없음) | 개장 2분 전부터 개장 직전까지 불가 (23:28~23:29:59 / 서머 22:28~22:29:59) | — | — |
| MOO | **개장 2분 전까지** (23:28 이후 불가) | 개장 5분 전까지 | 개장 직전까지 | 개장 1분 전까지 |
| LOO | 개장 30초 전까지 | 개장 5분 전까지 | 개장 직전까지 | 개장 1분 전까지 |
| MOC / LOC | 마감 5분 전까지 (05:55 이후 불가) | 마감 10분 전까지 | 마감 10분 전까지 | 마감 10분 전까지 |

**가격 범위 [포털]** 공지 2025-07-18

| 방향 | 허용 범위(현재가 기준) | 예: 현재가 $100 |
|---|---|---|
| 매수 | −97% ~ **+30%** | $3 ~ $130 |
| 매도 | **−20%** ~ +200% | $80 ~ $200 |

"현지 브로커사 정책에 따라 실제 범위는 다를 수 있음". 2026-12-02 공지: "호가 범위를 넘어서는 비정상적인 주문 단가 … **예고 없이 차단**".

**가격 단위**: `price-detail.e_hogau`(호가단위) · `zdiv`(소수점 자릿수)를 따른다. 통상 $1 이상 소수 2자리, $1 미만 4자리 **[기억]**.

**기타**: 2025-08-14부터 상장주식수 1% 초과 주문도 API는 **확인 팝업 없이 바로 접수**된다 **[포털]** → 수량 상한 검증은 엔진 책임. 모의투자는 "일부 종목만 매매 가능" **[포털]**.

### 4.8 정정/취소 — `order-rvsecncl` **[샘플]**

본문: `CANO` · `ACNT_PRDT_CD` · `OVRS_EXCG_CD` · `PDNO` · **`ORGN_ODNO`(원주문번호)** · `RVSE_CNCL_DVSN_CD`(`01` 정정 / `02` 취소) · `ORD_QTY` · `OVRS_ORD_UNPR`(**취소는 `"0"`**) · `MGCO_APTM_ODNO`=`""` · `ORD_SVR_DVSN_CD`=`"0"`.
응답 `output`: `KRX_FWDG_ORD_ORGNO` · `ODNO`(새 주문번호) · `ORD_TMD`.
- 취소 시 `ORD_QTY`: python-kis는 `"0"` 을 보내고 **[3rd]**, 구 Postman 취소 예시는 원주문 수량과 원 단가를 그대로 보낸다 **[샘플]**. 어느 쪽이 필수인지는 **[실계정]** — 미체결내역의 `nccs_qty`(잔량) + `OVRS_ORD_UNPR="0"` 을 기본으로 하고, 거절되면 `"0"` 으로 바꿔 본다(모의에서 먼저 확인).
- 나스닥 지정가는 개장 2분 전~개장 사이 정정·취소 불가(위 표).

### 4.9 미체결 / 주문체결내역

**미체결 `inquire-nccs` (실전 전용) [포털]** 쿼리: `OVRS_EXCG_CD`(`NASD`=미국 전체; **공백 금지** — 연속조회 불가) · `SORT_SQN`(`DS` 정순 / 그 외 역순) · `CTX_AREA_FK200/NK200`. 40건/회.
응답 `output[]`: `ord_dt` · `ord_gno_brno` · **`odno`** · `orgn_odno` · `pdno` · `prdt_name` · `sll_buy_dvsn_cd`(`01` 매도 / `02` 매수) · `rvse_cncl_dvsn_cd` · `ord_tmd` · **`ft_ord_qty`(주문수량)** · **`ft_ccld_qty`(체결수량)** · **`nccs_qty`(미체결수량)** · `ft_ord_unpr3`(주문단가) · `ft_ccld_unpr3` · `ft_ccld_amt3` · `ovrs_excg_cd` · `rjct_rson` · `usa_amk_exts_rqst_yn`(애프터마켓 연장 신청 여부).

**주문체결내역 `inquire-ccnl` [샘플]**

| 쿼리 | 실전 | 모의 |
|---|---|---|
| `PDNO` | 티커 또는 `%`(전 종목) | `""` 만 |
| `ORD_STRT_DT`, `ORD_END_DT` | YYYYMMDD **(현지 시각 기준)** | 같음 |
| `SLL_BUY_DVSN` | `00` 전체 / `01` 매도 / `02` 매수 | `00` 만 |
| `CCLD_NCCS_DVSN` | `00` 전체 / `01` 체결 / `02` 미체결 | `00` 만 |
| `OVRS_EXCG_CD` | `%` 전체 / `NASD` 미국 전체 / `NYSE` / `AMEX` | `""` 만 |
| `SORT_SQN` | `DS` 정순 / `AS` 역순 | 사용 불가 |
| `ORD_DT`, `ORD_GNO_BRNO`, `ODNO` | **`""` 고정 — 주문번호 검색 불가** | 같음 |
| `CTX_AREA_NK200`, `CTX_AREA_FK200` | 연속조회 | 같음 |

응답 `output[]`: `ord_dt`(현지 주문일) · `dmst_ord_dt`(국내 주문일) · `ord_tmd` · `thco_ord_tmd`(당사 주문시각) · **`odno`** · `orgn_odno` · `sll_buy_dvsn_cd` · `rvse_cncl_dvsn`(정정취소 구분) · `pdno` · `prdt_name` · **`ft_ord_qty`** · `ft_ord_unpr3` · **`ft_ccld_qty`** · **`ft_ccld_unpr3`(체결단가)** · `ft_ccld_amt3` · **`nccs_qty`** · **`prcs_stat_name`(처리상태명)** · **`rjct_rson`** / `rjct_rson_name` · `ovrs_excg_cd` · `tr_crcy_cd` · `mdia_dvsn_name`(매체) · `usa_amk_exts_rqst_yn`.
- **모의투자의 미체결 확인은 이 API의 `nccs_qty` 로** 한다 **[포털]**.
- 주문번호로 조회할 수 없으므로 `get_order` 는 날짜 범위를 받아 **클라이언트에서 `odno` 로 필터**한다.
- `prcs_stat_name` 의 값 목록("완료", "거부" 등)은 **[실계정]**.

### 4.10 예약주문 **[포털]**

**접수 `order-resv`** — 해외주식 예약주문접수[v1_해외주식-002]

| 본문 필드 | 필수 | 길이 | 미국 주문에서의 값 |
|---|---|---|---|
| `CANO` · `ACNT_PRDT_CD` | Y | 8 · 2 | 계좌 |
| `PDNO` | Y | 12 | 티커 |
| `OVRS_EXCG_CD` | Y | 4 | `NASD` / `NYSE` / `AMEX` |
| `FT_ORD_QTY` | Y | 10 | 수량 |
| `FT_ORD_UNPR3` | Y | 27 | 단가 (MOO는 `"0"` — 포털에 명시 없음 **[실계정]**) |
| `ORD_SVR_DVSN_CD` | N | 1 | `"0"` |
| **`ORD_DVSN`** | N | 20 | **매수 `TTTT3014U`: `00` 지정가 · `35` TWAP · `36` VWAP** / **매도 `TTTT3016U`: `00` 지정가 · `31` MOO · `35` · `36`** |
| `ALGO_ORD_TMD_DVSN_CD` | N | 2 | TWAP/VWAP만 (`02` 고정) |
| `SLL_BUY_DVSN_CD`, `RVSE_CNCL_DVSN_CD`, `PRDT_TYPE_CD`, `RSVN_ORD_RCIT_DT`, `OVRS_RSVN_ODNO` | — | | **아시아(`TTTS3013U`) 전용** — 포털 표에 `RVSE_CNCL_DVSN_CD`·`PRDT_TYPE_CD` 가 Required=Y로 적혀 있으나 설명은 "TTTS3013U인 경우만 사용". 공식 샘플은 미국 주문에서 **보내지 않는다** → 미국은 생략 |

응답 `output`: **`ODNO`** (미국 예약주문에서만 출력 — 이것이 **예약주문번호**로 취소에 쓰인다) · `RSVN_ORD_RCIT_DT`, `OVRS_RSVN_ODNO`(아시아만).

**규칙**

| 항목 | 내용 |
|---|---|
| 접수 가능 시간 | **10:00 ~ 23:20 KST** (서머타임 10:00 ~ 22:20) |
| 접수 제한 | **16:30 ~ 16:45경** (시스템 정산) |
| 전송 시각 | **23:30 정규장으로 전송** (서머타임 22:30) |
| 유효기간 | **당일** — 미국장 마감 후 미체결 자동취소. 미국 휴장이면 **익영업일로 이전**(취소 가능) |
| 증거금·잔고 | **접수 시 체크 안 함** |
| 전송 불가 사유 | 매수증거금 부족(수수료 포함), 매도가능수량 부족, 권리 발생(주권 변경) 등 |
| 주문 유형 | **지정가만.** 단 **미국 예약매도는 MOO 가능** |
| 기간예약 | 없음 (국내와 다름) |

- MOO 예약이 "23:30 전송"으로 개장 단일가에 참여하는지(나스닥 MOO 마감은 개장 2분 전) — 문서는 MOO 예약매도를 명시적으로 허용하지만 전송 시각 세부는 없다 **[실계정]**.
- 예약 지정가가 정규장 뒤 애프터마켓까지 살아 있는지 **[실계정]**.

**조회 `order-resv-list` (실전 전용)** 쿼리: `INQR_STRT_DT` · `INQR_END_DT` · `INQR_DVSN_CD`(`00` 전체 / `01` 일반 / `02` 미니스탁) · `OVRS_EXCG_CD` · `PRDT_TYPE_CD`=`""` · `CTX_AREA_FK200/NK200`. TR: 미국 `TTTT3039R`.
응답 `output[]`: **`ovrs_rsvn_odno`(예약주문번호)** · `rsvn_ord_rcit_dt`(접수일) · **`odno`(전송 후 실제 주문번호)** · `ord_dt` · **`cncl_yn`** · **`ovrs_rsvn_ord_stat_cd` / `_name`(예약주문 상태)** · **`nprc_rson_text`(미처리 사유)** · `pdno` · `prdt_name` · `sll_buy_dvsn_cd` · `ft_ord_qty` · `ft_ord_unpr3` · `ft_ccld_qty` · `ord_rcit_tmd` · `ord_fwdg_tmd`(전송 시각) · `ovrs_excg_cd`.
상태 코드 값 목록은 **[실계정]**.

**취소 `order-resv-ccnl`** (미국만, 아시아 미제공) 본문: `CANO` · `ACNT_PRDT_CD` · **`RSVN_ORD_RCIT_DT`(접수일 YYYYMMDD)** · **`OVRS_RSVN_ODNO`(= 접수 응답의 `ODNO`)**. 응답 `output.OVRS_RSVN_ODNO`.
- `RSVN_ORD_RCIT_DT` 는 접수한 날의 KST 일자로 보이나(샘플 예 `20220810`) **[실계정]** → 접수 시 어댑터가 KST 날짜를 `order_id` 에 같이 저장한다.

### 4.11 주간거래 · 결제일 · 상품기본정보

**주간주문 `daytime-order` [포털]** 본문은 `order` 와 같되 `SLL_TYPE` 없음, `ORD_DVSN="00"`(지정가)만. 10:00~18:00 KST(서머타임 동일 표기, 공지는 서머 10:00~17:00). 일부 종목만, 모의 미지원. **미체결은 프리마켓 전에 자동 취소** → 익절 대기 주문으로 쓸 수 없다. 체결처는 브로커 SOR이 정하고 시세(대체거래소/나스닥)와 체결이 다를 수 있다 **[포털]**. 초기 구현에서는 **지원하지 않는 것을 권장**.

**결제일 `countries-holiday` (`CTOS5011R`) [샘플]** 쿼리: `TRAD_DT`(YYYYMMDD) · `CTX_AREA_NK=""` · `CTX_AREA_FK=""`. 응답 `output[]`: `tr_natn_cd`(거래국가) · `natn_eng_abrv_cd` · `tr_mket_cd` · `tr_mket_name` · **`acpl_sttl_dt`(현지 결제일)** · **`dmst_sttl_dt`(국내 결제일)**. 해당 일자 매매의 결제일을 주는 API다 — "휴장 여부"를 직접 주지는 않는다. 미국 휴장 판정은 자체 달력(NYSE 캘린더)과 병행.

**상품기본정보 `search-info` (`CTPF1702R`) [샘플]** 쿼리: `PRDT_TYPE_CD`(512/513/529) · `PDNO`. 응답 `output`: `ovrs_excg_cd` · `tr_mket_name` · `tr_crcy_cd` · `prdt_eng_name` · `buy_unit_qty` / `sll_unit_qty` · `lstg_yn` · `ovrs_stck_tr_stop_dvsn_cd`(거래정지) · `lstg_abol_item_yn` · **`dtm_tr_psbl_yn`(주간거래 가능)** · `ptp_item_yn`(PTP 종목) · `ovrs_now_pric1`. **08:59~09:31 KST 호출 불가** **[포털]**.

---

## 5. WebSocket 실시간

### 5.1 접속·구독

1. `POST /oauth2/Approval` 로 `approval_key` 발급(§2.4).
2. `ws://ops.koreainvestment.com:21000/tryitout` (모의 `:31000`) 접속.
3. 구독 메시지(JSON 텍스트) 전송 — 종목마다 1건씩:

```json
{
  "header": { "approval_key": "<키>", "custtype": "P", "tr_type": "1", "content-type": "utf-8" },
  "body":   { "input": { "tr_id": "H0STCNT0", "tr_key": "005930" } }
}
```

`tr_type`: `"1"` 등록 · `"2"` 해제 **[샘플]** `data_fetch()`. 메시지 사이에 간격(샘플 실전 0.05s, 모의 0.5s).

### 5.2 TR

| 용도 | tr_id | tr_key | 암호화 | 근거 |
|---|---|---|---|---|
| 국내 체결가 (KRX) | `H0STCNT0` (실전·모의 동일) | 종목코드 6자리 | 평문 | [샘플] |
| 국내 체결가 (통합 / NXT) | `H0UNCNT0` / `H0NXCNT0` | 종목코드 | 평문 | [샘플] |
| 국내 호가 (KRX) | `H0STASP0` | 종목코드 | 평문 | [샘플] |
| **해외 체결가** | **`HDFSCNT0`** | `D`+시세거래소3자리+티커 (예 **`DNASAAPL`**, `DNYSKO`, `DAMSSPY`) · 주간거래는 `R`+`BAQ/BAY/BAA`+티커 (예 `RBAQAAPL`) | 평문 | [샘플] |
| 해외 호가 (미국 1호가 무료) | `HDFSASP0` | 위와 같음 | 평문 | [샘플] |
| 국내 체결통보 | 실전 `H0STCNI0` · 모의 `H0STCNI9` | **HTS ID** | **AES-256-CBC** | [샘플] |
| 해외 체결통보 | 실전 `H0GSCNI0` · 모의 `H0GSCNI9` | **HTS ID** | **AES-256-CBC** | [샘플] |

- 미국 체결가는 **실시간 무료(0분 지연)**; 아시아는 15분 지연 **[샘플]**. 2025-05-12 "미국주식 유료 실시간 시세 Open API 서비스 중단", 2025-12-05 "미국주식 무료 실시간 시세 10호가 지원" 공지가 있다(제목만 확인) **[포털]**.
- 마스터 파일의 `realtime symbol` 열과 REST `price` 응답의 `rsym` 이 이 `tr_key` 와 같은 형식이다.

### 5.3 수신 프레임

**(1) 실시간 데이터 — 텍스트, 첫 글자가 `0` 또는 `1`**

```
0|H0STCNT0|001|005930^093015^71000^2^500^0.71^...
```

`|` 로 4토막: `[0]` 암호화 여부(`0` 평문 / `1` 암호화) · `[1]` tr_id · `[2]` 데이터 건수(3자리) · `[3]` 본문(`^` 구분). 건수가 2 이상이면 본문에 `필드수 × 건수` 만큼 이어진다 **[샘플]** (구 WebSocket 샘플: `data_cnt = int(recvstr[2])` 만큼 필드를 이어 읽음). 필드가 뒤에 추가될 수 있으니 건당 길이는 `len(values) // data_cnt` 로 구한다.

**국내 체결가 `H0STCNT0` 필드 순서 (0부터) [샘플]**
`0 MKSC_SHRN_ISCD(종목코드)`, `1 STCK_CNTG_HOUR(체결시각 HHMMSS)`, **`2 STCK_PRPR(현재가)`**, `3 PRDY_VRSS_SIGN`, `4 PRDY_VRSS`, `5 PRDY_CTRT`, `6 WGHN_AVRG_STCK_PRC`, `7 STCK_OPRC`, `8 STCK_HGPR`, `9 STCK_LWPR`, **`10 ASKP1`**, **`11 BIDP1`**, `12 CNTG_VOL(체결량)`, `13 ACML_VOL`, `14 ACML_TR_PBMN`, `15 SELN_CNTG_CSNU`, `16 SHNU_CNTG_CSNU`, `17 NTBY_CNTG_CSNU`, `18 CTTR`, `19 SELN_CNTG_SMTN`, `20 SHNU_CNTG_SMTN`, `21 CCLD_DVSN`, `22 SHNU_RATE`, `23 PRDY_VOL_VRSS_ACML_VOL_RATE`, `24 OPRC_HOUR`, `25 OPRC_VRSS_PRPR_SIGN`, `26 OPRC_VRSS_PRPR`, `27 HGPR_HOUR`, `28 HGPR_VRSS_PRPR_SIGN`, `29 HGPR_VRSS_PRPR`, `30 LWPR_HOUR`, `31 LWPR_VRSS_PRPR_SIGN`, `32 LWPR_VRSS_PRPR`, `33 BSOP_DATE(영업일)`, `34 NEW_MKOP_CLS_CODE`, `35 TRHT_YN(거래정지)`, `36 ASKP_RSQN1`, `37 BIDP_RSQN1`, `38 TOTAL_ASKP_RSQN`, `39 TOTAL_BIDP_RSQN`, `40 VOL_TNRT`, `41 PRDY_SMNS_HOUR_ACML_VOL`, `42 PRDY_SMNS_HOUR_ACML_VOL_RATE`, `43 HOUR_CLS_CODE`, `44 MRKT_TRTM_CLS_CODE`, `45 VI_STND_PRC`, `46 MARKET_CLS_CODE(1 프리 · 2 정규 · 3 애프터 · 5 종가 — 2026-09-14 추가 [포털])`.
→ 필드가 뒤에 **추가될 수 있으므로** 개수 일치 검사 대신 "최소 N개 이상"으로 파싱한다.

**해외 체결가 `HDFSCNT0` 필드 순서 [샘플]**
`0 RSYM(실시간 종목코드)`, `1 SYMB(티커)`, `2 ZDIV(소수점 자릿수)`, `3 TYMD(현지 영업일)`, `4 XYMD(현지 일자)`, `5 XHMS(현지 시각)`, `6 KYMD(한국 일자)`, `7 KHMS(한국 시각)`, `8 OPEN`, `9 HIGH`, `10 LOW`, **`11 LAST(현재가)`**, `12 SIGN`, `13 DIFF`, `14 RATE`, **`15 PBID(매수호가)`**, **`16 PASK(매도호가)`**, `17 VBID`, `18 VASK`, `19 EVOL(체결량)`, `20 TVOL`, `21 TAMT`, `22 BIVL`, `23 ASVL`, `24 STRN(체결강도)`, `25 MTYP(시장구분)`.

**(2) 시스템 메시지 — JSON**

구독 응답: `{"header":{"tr_id":"…","tr_key":"…","encrypt":"N|Y"},"body":{"rt_cd":"0","msg_cd":"…","msg1":"SUBSCRIBE SUCCESS","output":{"iv":"…","key":"…"}}}` **[샘플]** `system_resp()`.
- `body.rt_cd=="0"` 이면 성공. `msg1` 이 `UNSUB` 로 시작하면 해제 응답.
- 체결통보처럼 암호화되는 TR은 `body.output.key` / `iv` 가 복호화 키다 — **구독 응답에서 받아 tr_id별로 저장**.
- 응답 코드(`OPSP0000` 성공, `OPSP0002` 이미 구독 중, `OPSP0008` 등록 한도 초과 등)는 **[기억]**.

**(3) PINGPONG**: `{"header":{"tr_id":"PINGPONG","datetime":"…"}}` 가 주기적으로 온다. 공식 샘플은 받은 원문을 `await ws.pong(raw)` 로 돌려준다 **[샘플]**. python-kis는 받은 JSON을 그대로 텍스트로 `send` 한다 **[3rd]**. 둘 중 무엇이 필수인지는 **[실계정]** — 공식 샘플 방식을 기본으로.

### 5.4 체결통보 (선택 기능)

복호화: `AES-256-CBC`, key/iv는 UTF-8 문자열 그대로, 본문은 base64 → 복호화 후 PKCS7 unpad → `^` 구분 **[샘플]** `aes_cbc_base64_dec()`. (의존성: `pycryptodome` 또는 `cryptography`.)

**국내 `H0STCNI0` 필드 순서 [샘플][포털]**: `0 CUST_ID`, `1 ACNT_NO`, **`2 ODER_NO(주문번호)`**, `3 OODER_NO(원주문번호)`, `4 SELN_BYOV_CLS(매도매수)`, `5 RCTF_CLS(정정구분)`, `6 ODER_KIND`, `7 ODER_COND`, **`8 STCK_SHRN_ISCD(종목)`**, **`9 CNTG_QTY(체결수량)`**, **`10 CNTG_UNPR(체결단가)`**, `11 STCK_CNTG_HOUR`, **`12 RFUS_YN(거부)`**, **`13 CNTG_YN(1 접수통보 / 2 체결통보)`**, `14 ACPT_YN`, `15 BRNC_NO`, `16 ODER_QTY`, `17 ACNT_NAME`, `18 ORD_COND_PRC(스톱 조건가)`, `19 ORD_EXG_GB(1 KRX · 2 NXT · 3 SOR-KRX · 4 SOR-NXT)`, `20 POPUP_YN`, `21 FILLER`, `22 CRDT_CLS`, `23 CRDT_LOAN_DATE`, `24 CNTG_ISNM40`, `25 ODER_PRC`.

**해외 `H0GSCNI0` 필드 순서 [샘플]**: `0 CUST_ID`, `1 ACNT_NO`, `2 ODER_NO`, `3 OODER_NO`, `4 SELN_BYOV_CLS`, `5 RCTF_CLS`, `6 ODER_KIND2`, `7 STCK_SHRN_ISCD(티커)`, `8 CNTG_QTY`, `9 CNTG_UNPR`, `10 STCK_CNTG_HOUR`, `11 RFUS_YN`, `12 CNTG_YN`, `13 ACPT_YN`, `14 BRNC_NO`, `15 ODER_QTY`, `16 ACNT_NAME`, `17 CNTG_ISNM`, `18 ODER_COND`, `19 DEBT_GB`, `20 DEBT_DATE`, `21 START_TM`, `22 END_TM`, `23 TM_DIV_TP`, `24 CNTG_UNPR12`.

체결통보는 HTS ID 단위로 등록되어 **그 ID에 연결된 모든 계좌**의 통보가 온다 **[포털]** → `ACNT_NO` 로 걸러낸다. HTS ID가 틀리면 `No close frame received` 로 끊긴다 **[샘플]** README.

### 5.5 한도·재접속 규칙

- 앱키당 **1세션**, 등록 **합산 41건** **[포털]**. 보유 6종목 + 체결통보 2건이면 충분.
- **무한 재접속은 IP·앱키 일시 차단 사유** (2026-02-24 공지: "연결 후 종료를 바로 반복", "수신 검증 없이 무한 등록/해제 반복") **[포털]** → 재접속은 지수 백오프(1s → 2s → 4s … 최대 60s), 5회 연속 실패 시 중단하고 REST 폴링으로 내려간다.
- 실시간 감시는 **보조 수단**으로만: PC가 꺼지면 사라진다. 손절·익절의 기준선은 §8의 서버 측 주문(예약주문/당일 지정가)이다.

---

## 6. 환경변수

| 변수 | 필수 | 내용 |
|---|---|---|
| `KIS_ENV` | Y | `mock` 또는 `live` (기본 `mock`) |
| `KIS_APP_KEY` / `KIS_APP_SECRET` | live | 실전 앱키(36자) / 시크릿(180자) |
| `KIS_ACCOUNT_NO` | live | 실전 계좌 **앞 8자리** |
| `KIS_ACCOUNT_PRODUCT` | Y | 계좌 **뒤 2자리**. 종합계좌 `01` (기본값) |
| `KIS_MOCK_APP_KEY` / `KIS_MOCK_APP_SECRET` | mock | 모의투자 앱키 / 시크릿 (실전 키와 **별개 발급**) |
| `KIS_MOCK_ACCOUNT_NO` | mock | 모의 계좌 앞 8자리 (**주식 모의계좌는 5로 시작**, 6은 선물옵션 **[포털]**) |
| `KIS_HTS_ID` | 선택 | 체결통보 WebSocket(`H0STCNI0`/`H0GSCNI0`)에만 필요. REST에는 불필요 |
| `KIS_TOKEN_CACHE_DIR` | 선택 | 토큰 캐시 폴더(저장소 밖) |
| `KIS_USER_AGENT` | 선택 | 샘플과 같은 브라우저 UA 문자열(기본값 제공) |

**계좌번호 표기 규칙**: 통장/앱에 보이는 `12345678-01` → `CANO="12345678"`, `ACNT_PRDT_CD="01"`. 하이픈 유무와 관계없이 숫자 10자리로 정규화해 8+2로 자른다. 상품코드: `01` 종합(위탁)·ISA·RIA, `22` 연금저축, `29` IRP(조회만 가능), `03` 국내선물옵션, `08` 해외선물옵션. DC가입자(55)는 불가 **[포털]** FAQ 2026-03-26. 국내·해외주식 모두 **같은 `-01` 계좌**로 거래한다(해외주식 거래 신청 필요).

`.env` 는 커밋 금지, `.env.example` 에는 이름만. 로그·예외에는 앱키 앞 4자·계좌 뒤 2자 정도만 남기고 가린다.

---

## 7. 구현 함정 목록

**인증·유량**
1. 토큰은 하루 1회 원칙. 프로세스마다 발급하면 알림톡이 쏟아지고 분당 제한에 걸린다 → 파일 캐시 + 락.
2. 모의는 **초당 1건**. 보유 6종목 시세 + 잔고 2회만 해도 8초 이상 걸린다. 테스트 타임아웃을 넉넉히.
3. 신규 실전 앱키는 3일간 초당 3건. 서비스 해지 후 재신청도 신규.
4. `EGW00201` 은 조회만 재시도. **주문 POST는 어떤 경우에도 자동 재시도 금지** — 타임아웃·연결 끊김·JSON 파싱 실패는 `OrderAck(ST_UNKNOWN)` 으로 올리고, 엔진이 체결내역으로 대사한 뒤 판단한다.
5. Hashkey를 부르지 않는다.

**주문**
6. 수량·가격은 문자열. 국내 가격은 정수 문자열(`"70000"`), 미국은 소수 문자열(`"145.00"`). 파이썬 float를 그대로 `str()` 하면 `145.10000000000002` 가 나올 수 있다 → `Decimal` 로 자릿수 고정.
7. 시장가성 주문의 가격은 `"0"` (공란 금지).
8. 미국 매도는 `SLL_TYPE="00"`, 매수는 `""`.
9. **미국엔 일반 시장가가 없다.** "지금 당장 팔기"는 매도호가(`pbid`)보다 조금 낮은 지정가로 낸다. 가격은 현재가의 −20% 안쪽, 그리고 실제 호가에서 과도하게 벗어나면 차단될 수 있으니 **1~3% 이내** 권장. python-kis처럼 "현재가×0.5" 로 내면 거부된다.
10. 미국 모의 매도 TR은 `VTTT1001U`.
11. 모의 미국 주문은 지정가(`00`)만, 일부 종목만.
12. 나스닥 MOO는 개장 2분 전(23:28 / 서머 22:28)까지, 정정·취소는 5분 전까지. 지정가는 개장 2분 전~개장 사이 정정·취소 불가.
13. 운영시간 밖 `order` 호출은 오류 → 예약주문 API로 분기.
14. **예약주문은 접수 시 잔고를 보지 않는다.** 같은 주식에 미체결 매도(익절 지정가)가 걸려 있으면 예약 MOO는 전송 시점에 "매도가능수량 부족"으로 죽는다 — **한 종목에 매도 주문은 하나만** 유지하고, 접수 전에 `ord_psbl_qty` 를 확인한다. 익절 지정가와 손절 MOO를 동시에 걸 수 없다(OCO 없음).
15. 예약주문 처리 결과는 통보되지 않는다. 다음 실행 때 반드시 조회로 대사.
16. 미국 주문은 전부 당일 유효. 익절 지정가는 **매일 다시** 넣어야 한다.
17. 국내 잔고 `INQR_DVSN="01"`. `AFHR_FLPR_YN` 의미 변경.
18. 국내 예약주문 접수는 15:40~익영업일 07:30(23:40~00:10 제외). 장중에는 접수 불가.
19. 국내 애프터마켓(16:00~20:00)은 전용 코드 41~47, ETP 불가. 시간외단일가(07) 폐지.

**조회·대사**
20. 해외 주문체결내역은 주문번호로 검색 불가, 일자는 **현지 기준**. 한국 시간 새벽 주문은 현지 전일이다.
21. 해외 미체결내역·예약주문조회는 모의 미지원 → 모의에서는 주문체결내역의 `nccs_qty` 로.
22. 모의 해외 잔고는 거래소별로 따로 조회.
23. 체결내역은 주문별 집계(평균가). 건별 체결은 WebSocket 체결통보뿐.
24. 모든 숫자가 문자열로 온다. 빈 문자열 `""` 을 0으로 처리하되, **가격이 빈 문자열이면 실패**로.
25. 응답 필드가 예고 없이 추가·삭제된다(2026년에만 여러 번). 필수 필드만 꺼내 쓰고 나머지는 무시.
26. 해외 상품기본정보는 08:59~09:31 불가. 국내 휴장일 조회는 하루 1회.
27. HTS ID를 바꾸면 앱키를 다시 받아야 한다. 모의계좌는 기간 만료가 있다(`40910000`).

**시간**
28. 서머타임: 2027년은 3월 14일 시작, 11월 7일 종료 **[기억]** — 날짜를 적지 말고 `zoneinfo` 로 계산.
29. KIS 시각 필드는 KST(`ORD_TMD`, `thco_ord_tmd`)와 현지(`ord_dt`, `xymd/xhms`)가 섞여 있다.
30. 2026-12-20/21 방화벽 작업처럼 주말·월요일 아침 점검이 잦다. 21:00 작업은 실패 시 22:00에 한 번 더 시도하도록.

**보안·약관**
31. 시세 데이터는 "본인 자산운용 목적"으로만 — 제3자 제공, 불특정 다수용 웹/앱 배포 금지. AI 연동 시 입력 데이터가 모델 학습에 쓰이지 않게 **[포털]** FAQ 2026-10-06. → Streamlit Cloud 등 공개 배포 화면에 KIS 시세를 내보내지 말 것.
32. 앱키·시크릿·토큰을 외부에 공유·게시하지 말 것 **[포털]** 공지 2026-02-25.

---

## 8. `Broker` 인터페이스 ↔ KIS API 매핑

대상: `src/screener/broker/base.py`. 어댑터 속성 `name="kis"`, `mode="mock"|"live"`.

### 8.1 `capabilities()` 제안값

| 항목 | live | mock | 이유 |
|---|---|---|---|
| `markets` | `("KR","US")` | `("KR","US")` | |
| `market_order` | `{"KR": True, "US": False}` | `{"KR": True, "US": False}` | 국내 `ORD_DVSN=01`. **미국은 시장가 유형이 없다** — "유리한 지정가"는 근사이므로 `base.py` 규칙상 어댑터가 흉내 내지 않고 `NotSupported`. 엔진이 호가를 보고 `TYPE_LIMIT` 로 낸다 |
| `next_open_market` | `{"KR": True, "US": True}` + 주석 | `{"KR": False, "US": False}` | 국내: 예약주문 시장가(`01`). 미국: **예약 매도 MOO(`31`)만** — **매수는 MOO가 없어 `NotSupported`**. 모의: **국내 예약주문 자체가 미지원** **[포털]**, 미국은 지정가만 **[포털]** (모의에서 예약 MOO 가능 여부는 **[실계정]** — 확인 전 False) |
| `next_open_limit` | `{"KR": True, "US": True}` | `{"KR": False, "US": True}` | 국내 예약 지정가(`00`) — 모의 미지원 **[포털]**. 미국 예약 지정가(`00`, `VTTT3014U/3016U` 모의 지원 **[포털]**). 단 모의는 예약주문조회가 안 돼 상태 추적이 제한된다 |
| `realtime_quote` | `{"KR": True, "US": True}` | `{"KR": True, "US": True}` | 미국 "실시간 무료(0분 지연)" **[샘플]**. REST `price` 의 지연 여부는 **[실계정]** — 확인 전에는 `US: False` 로 두고 엔진의 완충을 넓히는 쪽이 보수적 |
| `sellable_qty` | `True` | `True` | 국내 `ord_psbl_qty`, 해외 `ord_psbl_qty` |
| `notes` | 아래 | 아래 | |

`notes` 권장 문구: `"US next_open market = SELL only (MOO)"`, `"US orders are DAY only; re-place take-profit limits daily"`, `"US reservation window 10:00-23:20 KST (DST 22:20), closed 16:30-16:45"`, `"KR reservation window 15:40-07:30 KST, closed 23:40-00:10"`, `"reservations are not balance-checked at acceptance"`, `"mock: US limit only, no open-order/reservation inquiry"`.

`capabilities` 가 시장 단위라 "미국 next_open 시장가는 매도만"을 표현할 수 없다. 엔진의 용도(종가 기준 손절 = 매도)에 맞춰 `True` 로 두고 매수는 `NotSupported` 로 올리는 안을 제안한다. 더 엄격히 하려면 `Capabilities` 에 `next_open_market_sides` 같은 필드를 추가.

**다른 증권사 어댑터를 대비한 인터페이스 메모** — KIS에는 없지만 다른 API에는 있는 기능이 있다(상세: 조사 문서 1.3, 1.4).

| 기능 | KIS | 토스증권 Open API **[공식문서]** | 키움 REST **[공식 샘플코드]** |
|---|---|---|---|
| 미국 즉시 시장가 | 없음 | `MARKET` | `03` 시장가 |
| 미국 장개시 시장가 예약(MOO) | **있음(매도)** | 없음(`OPG` 는 국내 전용) | 스펙에 없음 |
| 서버 측 가격 감시 매도 | 없음 | 조건주문 `SINGLE`/`OCO`/`OTO`, 만료 최대 1년 | 미국 매도 `35 STOP` · `34 STOP LIMIT` |
| 주문 멱등키 | 없음 | `clientOrderId`(10분) | 미확인 |
| 모의투자 | 있음(제한적) | 없음 | 있음(범위 미확인) |
| IP 등록 | 문서에 없음 | 허용 IP 필수 | 미확인 |

→ `Capabilities` 에 `server_stop`(가격 도달 시 서버가 매도) · `oco`(익절+손절 동시 등록) 같은 항목을 **지금 비워 둔 채로라도 정의**해 두면, 토스 어댑터를 붙일 때 엔진을 고치지 않아도 된다. KIS 어댑터에서는 둘 다 `False`. `OrderRequest.client_key` 는 KIS에 보낼 곳이 없으므로(멱등키 미지원) 저널 조인 키로만 쓰고, 중복 방지는 엔진의 대사 로직에 의존한다.

### 8.2 메서드별 매핑

| `Broker` 메서드 | 국내 (KR) | 미국 (US) |
|---|---|---|
| `ping()` | 토큰 확보(캐시) → `inquire-price`(J, `005930`) 1회. `rt_cd=="0"` 이면 `(True, "KIS mock/live OK")`. 계좌까지 검증하려면 `inquire-psbl-order` 1회 추가 | 같음(시장 구분 없음). 해외 권한까지 보려면 `inquire-psamount` 1회 — 해외주식 미신청이면 여기서 오류 |
| `get_quote(market, ticker)` | `inquire-price` → `price=stck_prpr`, `prev_close=stck_sdpr`(또는 `stck_prpr − prdy_vrss`), `bid/ask` 는 `inquire-asking-price-exp-ccn`(선택), `delayed=False`, `ts=수신 시각(UTC)`, `source="kis:inquire-price"` | 거래소 코드 결정(§4.1) → `price` → `price=last`, `prev_close=base`. `bid/ask` 는 `inquire-asking-price.output2.pbid1/pask1`(선택). `last==""` 면 `BrokerError`. `source="kis:overseas-price"` |
| `get_positions()` | `inquire-balance`(연속조회) `output1[]` 중 `hldg_qty>0` → `qty=hldg_qty`, `avg_price=pchs_avg_pric`, `sellable_qty=ord_psbl_qty`, `name=prdt_name` | `inquire-balance`(`OVRS_EXCG_CD=NASD`, `TR_CRCY_CD=USD`; 모의는 NASD·NYSE·AMEX 3회) → `qty=ovrs_cblc_qty`, `avg_price=pchs_avg_pric`, `sellable_qty=ord_psbl_qty`. **`ovrs_excg_cd` 를 티커→거래소 캐시에 저장** |
| `get_cash()` | `"KRW"`: `inquire-psbl-order` 의 `nrcvb_buy_amt`(미수 없는 매수금액; 없으면 `ord_psbl_cash`) | `"USD"`: `inquire-present-balance.output2[crcy_cd=="USD"].frcr_dncl_amt_2`(외화 예수금) 또는 `inquire-psamount.ord_psbl_frcr_amt`(주문가능 외화). 통합증거금으로 원화까지 쓰는 금액(`echm_af_ord_psbl_amt`)은 **넣지 않는다**(`base.py`: 통화별, FX 없음) |
| `place_order` — `now` + `limit` | `order-cash`, `ORD_DVSN=00`, `ORD_UNPR=가격`, `EXCG_ID_DVSN_CD=KRX` | `order`, `ORD_DVSN=00`, `OVRS_ORD_UNPR=가격`. **정규장일 때만**(`WHEN_NOW` 정의). 프리/애프터에도 API는 받지만 엔진 의미와 달라지므로 기본은 정규장으로 제한, 옵션으로 확장 |
| `place_order` — `now` + `market` | `order-cash`, `ORD_DVSN=01`, `ORD_UNPR="0"` | **`NotSupported`** (시장가 유형 없음) |
| `place_order` — `next_open` + `market` | `order-resv`, `ORD_DVSN_CD=01`, `ORD_UNPR="0"`, `SLL_BUY_DVSN_CD=01/02`, `ORD_OBJT_CBLC_DVSN_CD=10`. 접수창 밖이면 `BrokerError(code="RESV_WINDOW")` | **매도**: `order-resv`(`TTTT3016U`), `ORD_DVSN=31`(MOO), `FT_ORD_UNPR3="0"`. **매수**: `NotSupported`. 접수창(10:00~23:20, 16:30~16:45 제외) 밖이면 `BrokerError(code="RESV_WINDOW")` |
| `place_order` — `next_open` + `limit` | `order-resv`, `ORD_DVSN_CD=00`, `ORD_UNPR=가격` (종료일 미입력 = 다음 영업일 1회) | `order-resv`(`TTTT3014U`/`TTTT3016U`), `ORD_DVSN=00`, `FT_ORD_UNPR3=가격` → 23:30 정규장 전송, 그 세션 동안 유효 |
| `cancel_order(order_id)` | 일반: `order-rvsecncl`(`RVSE_CNCL_DVSN_CD=02`, `QTY_ALL_ORD_YN=Y`, `ORD_UNPR="0"`). 예약: `order-resv-rvsecncl`(`CTSC0009U`) | 일반: `order-rvsecncl`(`02`, `OVRS_ORD_UNPR="0"`, `ORD_QTY=잔량`). 예약: `order-resv-ccnl`(`TTTT3017U`, `RSVN_ORD_RCIT_DT`, `OVRS_RSVN_ODNO`). 예약이 이미 전송된 뒤면 일반 취소로 넘어간다 |
| `get_order(order_id)` | 일반: `inquire-daily-ccld`(그날, `ORD_GNO_BRNO`+`ODNO` 지정). 예약: `order-resv-ccnl`(`RSVN_ORD_SEQ`) → `odno` 가 생겼으면 일반 조회로 이어감 | 일반: `inquire-ccnl`(현지 일자 범위) → `odno` 로 클라이언트 필터. 예약: live는 `order-resv-list` → `odno` 가 생겼으면 `inquire-ccnl`. **mock은 예약 조회 불가** → 접수일 이후 `inquire-ccnl` 에서 티커·방향·수량이 같은 주문을 찾아 연결(모호하면 `ST_UNKNOWN` 유지) |
| `list_open_orders()` | live: `inquire-psbl-rvsecncl`(`psbl_qty>0`) + 아직 전송 안 된 예약주문(`order-resv-ccnl`). mock: `inquire-daily-ccld`(`CCLD_DVSN=02`) | live: `inquire-nccs`(`NASD`) + 미전송 예약(`order-resv-list`). mock: `inquire-ccnl` 에서 `nccs_qty>0` |
| `list_fills(since)` | `inquire-daily-ccld`(`INQR_STRT_DT=since`, `CCLD_DVSN=01`) → 주문별 1건: `qty=tot_ccld_qty`, `price=avg_prvs`, `trade_date=ord_dt`, `ts=ord_dt+ord_tmd`(KST, 주문 시각) | `inquire-ccnl`(`ORD_STRT_DT=since`, `CCLD_NCCS_DVSN=01`; mock은 `00` 후 `ft_ccld_qty>0` 필터) → `qty=ft_ccld_qty`, `price=ft_ccld_unpr3`, `trade_date=ord_dt`(현지) |

**mock 모드 차이 요약**: KR `next_open`(시장가·지정가 모두) → `NotSupported`(국내 예약주문 모의 미지원). US `next_open` 지정가는 접수·취소만 되고 조회가 안 된다. US `now` 는 지정가만·일부 종목만. KR 미체결 조회·휴장일 조회, US 미체결 조회·예약 조회는 모의에 없으므로 위 표의 대체 경로를 쓴다. 엔진의 "다음 장 예약" 로직을 끝까지 시험하려면 **자체 paper 시뮬레이터**(`mode="paper"`)가 필요하다.

`Fill` 은 KIS 구조상 **주문별 집계 1건**이다(부분 체결 여러 번이어도 한 줄, 가격은 평균). `ts` 는 체결 시각이 아니라 주문 시각이다. 건별 체결 시각이 필요하면 WebSocket 체결통보를 저널에 쌓는다.

### 8.3 `order_id` 형식 제안

어댑터가 다시 풀어 쓸 수 있어야 한다(`OrderAck.order_id` 는 불투명 문자열).

| 종류 | 형식 | 구성 요소 출처 |
|---|---|---|
| 국내 일반 | `KR:O:{ord_dt}:{orgno}:{odno}` | KST 주문일 · 응답 `KRX_FWDG_ORD_ORGNO` · `ODNO` |
| 국내 예약 | `KR:R:{rcit_dt}:{seq}` | 접수한 KST 일자 · 응답 `RSVN_ORD_SEQ` (취소는 순번만 필수 **[포털]**) |
| 미국 일반 | `US:O:{kst_dt}:{excg}:{ticker}:{odno}` | KST 주문일 · `NASD/NYSE/AMEX` · 티커 · 응답 `ODNO` |
| 미국 예약 | `US:R:{rcit_dt}:{excg}:{ticker}:{odno}` | 접수한 KST 일자 · 거래소 · 티커 · 응답 `ODNO`(예약주문번호) |

구분자는 `:` (티커·주문번호에 나오지 않는 문자). 티커에 `/`·`.` 이 들어갈 수 있으므로(예 `BRK/B`) 그 둘은 구분자로 쓰지 않는다.

주문번호는 앞자리 0이 붙은 문자열이다(`"0030008244"`). 비교는 정수로 변환해서 한다 **[3rd]** python-kis.

### 8.4 상태 매핑 제안 (필드 의미는 **[실계정]** 검증 필요)

| `base.py` 상태 | 국내 `inquire-daily-ccld` 행 | 미국 `inquire-ccnl` 행 |
|---|---|---|
| `ST_REJECTED` | `rjct_qty > 0` | `rjct_rson` 또는 `rjct_rson_name` 비어 있지 않음 / `prcs_stat_name` 에 "거부" |
| `ST_CANCELLED` | `cncl_yn == "Y"` 또는 `cnc_cfrm_qty > 0` 이고 `rmn_qty == 0` | 같은 `orgn_odno` 를 가리키는 취소 주문(`rvse_cncl_dvsn` = 취소)이 접수됨 그리고 `nccs_qty == 0` |
| `ST_FILLED` | `tot_ccld_qty == ord_qty` | `ft_ccld_qty == ft_ord_qty` |
| `ST_PARTIAL` | `0 < tot_ccld_qty < ord_qty` 이고 `rmn_qty > 0` | `0 < ft_ccld_qty < ft_ord_qty` 이고 `nccs_qty > 0` |
| `ST_NEW` | `tot_ccld_qty == 0`, `rmn_qty == ord_qty`, 주문일 == 오늘(장 중) | `ft_ccld_qty == 0`, `nccs_qty == ft_ord_qty`, 해당 세션 진행 중 |
| `ST_EXPIRED` | 주문일의 장이 끝났는데 잔량이 남음 | 해당 세션(애프터마켓 포함)이 끝났는데 `nccs_qty > 0` |
| `ST_UNKNOWN` | 제출 타임아웃 후 아직 내역에서 못 찾음 | 같음 |

예약주문: 접수 직후 `ST_NEW` → 조회에서 취소 표시면 `ST_CANCELLED`, 미처리 사유(`nprc_rson_text` / `rjct_rson2`)가 있으면 `ST_REJECTED`, 실제 주문번호(`odno`)가 생기면 그 주문의 상태를 따른다.

`place_order` 의 `OrderAck`: HTTP 200 + `rt_cd=="0"` → `ST_NEW`; HTTP 200 + `rt_cd!="0"` → `ST_REJECTED`(`code=msg_cd`, `message=msg1`); 타임아웃·연결 오류·본문 파싱 실패 → **`ST_UNKNOWN`** (재시도 금지). `raw` 에는 계좌번호를 지운 응답을 넣는다.

### 8.5 요구사항별 권장 흐름 (21:00 KST 일일 점검)

보유 종목마다 **매도 주문은 하나만** 건다(OCO가 없으므로).

1. 대사: 전날 걸어 둔 주문·예약의 결과를 `get_order` / `list_fills` 로 확인. `ST_UNKNOWN` 이 남아 있으면 새 주문을 내지 않는다.
2. 미국 종목 — 전일(오늘 새벽 마감) 종가 확인:
   - **종가 < 손절선** → (걸려 있는 익절 주문이 있으면 먼저 취소 확인) → `place_order(when=next_open, market, sell)` = 예약 매도 MOO → 오늘 밤 개장 단일가에 시장가로 참여.
   - 그 외 → `place_order(when=next_open, limit, sell, 익절가)` = 예약 지정가 → 오늘 밤 정규장 동안 유효, 미체결이면 자동 취소 → 내일 21:00에 다시.
3. 국내 종목 — 당일 종가 확인(15:30 이후 확정):
   - **종가 < 손절선** → `place_order(when=next_open, market, sell)` = 예약 시장가.
   - 그 외 → `place_order(when=next_open, limit, sell, 익절가)` = 예약 지정가. (기간예약 `RSVN_ORD_END_DT` 를 쓰면 최대 30일 자동 반복되지만, 매일 손절 판정과 충돌하므로 **1일 예약을 매일 다시 거는 쪽을 권장**.)
4. 접수 직후 예약 조회(live)로 접수 사실을 확인하고 저널에 남긴다.
5. 다음 실행(또는 PC가 켜진 아침)에 예약의 전송/거부/체결을 대사한다 — **예약은 접수 시 잔고를 검사하지 않고, 결과를 통보하지도 않는다.**

대안(설정으로 선택 가능하게): 21:00은 미국 프리마켓 시간이므로 예약 대신 **일반 주문**으로 `31 MOO`(나스닥은 23:28까지) 또는 `00 지정가` 를 바로 낼 수 있다. 장점: 잔고·가격 검증을 **즉시** 받는다(거부가 바로 보인다). 단점: 지정가는 프리마켓에서도 체결될 수 있어 `WHEN_NEXT_OPEN`("다음 정규장")의 의미와 다르고, 모의투자에서는 MOO가 안 된다.

---

## 9. 미확인 항목 (구현·검증 단계에서 닫을 것)

**문서로 확인 가능하나 이번에 읽지 못한 것**
- 포털 오류코드 전체 표(`/faq-error-code`), `EGW00133`·`EGW00121`·`APBK*` 문구.
- 국내 매도가능수량·종목 기본정보, 해외 현재가 상세·1호가·결제일·상품기본정보의 모의투자 지원 여부.
- 접근토큰 폐기 응답 필드, 구독 응답 코드(`OPSP*`).
- 국내 스톱지정가(22)의 접수 가능 시간·조건가격 규칙.
- 국내 예약주문 조회의 `PRCS_DVSN_CD`·`CNCL_YN` 허용값.
- 미국 애프터마켓 연장참여(07:00~09:00)를 API로 신청하는 방법.
- 개인 고객 IP 제한·해외 IP 접속 가능 여부(포털 문서에 IP 등록 절차는 보이지 않음).

> 포털 열람 메모: API 문서·공지·FAQ 본문은 자바스크립트로 불러오므로 일반 HTTP 요청으로는 읽히지 않는다. 이번 조사는 브라우저로 화면을 직접 읽었고, 조사 막바지에 FAQ 검색창을 누르자 사이트가 **"개발자 도구 사용을 차단하였습니다"** 경고창을 띄워 그 시점에서 자동 열람을 중단했다. 남은 항목은 사람이 브라우저에서 직접 확인하거나, 로그인 후 포털의 "OpenAPI AI 에이전트"(2026-10-23 신설)에게 묻는 방법이 있다.

**실계정/모의계정으로만 확인되는 것**
- 유량 초과·토큰 만료 시 HTTP 상태코드. 샘플의 추가 헤더(`User-Agent` 등) 필수 여부.
- 구 TR ID(`TTTC0802U` 등), 모의 `VTTT1006U` 의 수용 여부.
- 프리마켓에 낸 지정가의 정규장·애프터마켓 이월, 예약 지정가의 애프터마켓 유효 여부.
- 예약 MOO의 실제 전송 시각과 개장 단일가 참여 여부, `FT_ORD_UNPR3="0"` 수용 여부, 모의에서 예약 MOO 가능 여부.
- 예약주문 상태 코드·`prcs_stat_name`·`prcs_rslt` 의 값 목록, 취소·거부가 내역에 표시되는 방식(§8.4 매핑 검증).
- 해외 취소 시 `ORD_QTY` 의미, `RSVN_ORD_RCIT_DT` 의 기준 일자.
- REST 해외 현재가의 지연 여부, 거래소 코드가 틀렸을 때의 응답 형태.
- PINGPONG 응답 방식(pong 프레임 vs 텍스트 에코), 다건 프레임의 실제 형태.
- 종목 마스터 파일의 현재 열 수·URL(이번 조사에서 다운로드하지 않음).
- 국내 잔고 `INQR_DVSN=01` 에서 종목당 행 수, 소수점 주식(미니스탁) 표시 방식.

**검증 순서 제안**: ① 모의 키로 토큰·시세·잔고 → ② 모의 국내 지정가 주문/취소/체결내역 → ③ 모의 미국 지정가 주문/취소, 예약 지정가 접수/취소 → ④ 실전 키로 **조회만**(잔고·미체결·예약조회) → ⑤ 실전 1주 지정가(체결 안 될 가격) 접수·취소 → ⑥ 실전 예약 지정가 1주 접수·조회·취소 → ⑦ 예약 MOO는 실제로 팔 종목이 생겼을 때 1주로.

---

## 부록 A. 출처

- 포털 API 문서: `https://apiportal.koreainvestment.com/apiservice-apiservice?{경로}` — `/oauth2/tokenP`, `/oauth2/revokeP`, `/oauth2/Approval`, `/uapi/domestic-stock/v1/trading/order-cash`, `/uapi/overseas-stock/v1/trading/order`, `…/order-resv`, `…/order-resv-list`, `…/order-resv-ccnl`, `…/inquire-nccs`, `…/daytime-order`
- 포털 공지(`/community-notice`): API 호출 유량 안내(2026.04.20 기준) · 신규 고객 초당 호출 제한(2026-03-20) · Hashkey API 사용 중단 요청(2026-11-24) · 12.07 미국주식 세션 확대(2026-12-02) · KRX 애프터마켓 도입 및 NXT 제도 변경(2026-09-09) · 모의투자 API 사용 안내(2026-08-25) · HTS ID 변경 시 API Key 이용제한(2026-08-03) · 해외주식 상품기본정보 API 거래제어(2026-07-24) · 실시간 웹소켓 무한 연결시도 차단(2026-02-24) · 국내주식 잔고조회 필드값 입력 제한(2026-02-10) · Open API 보안 관리 유의사항(2026-02-25) · API 결과값 제공사항 변경(2026-10-29) · 미국주식 주문가능시간 및 입력 가격범위(2025-07-18) · ATS 도입에 따른 API 변경 [정정](2025-03-04)
- 포털 FAQ(`/faq-faq`): 미국주식 거래소별·주문유형별·주문구분별 주문가능시간(2025-08-19) · Open API 서비스 이용 가능한 상품계좌종류(2026-03-26) · Open API 데이터 이용 범위 및 사용 정책(2026-10-06)
- 공식 샘플: `examples_user/kis_auth.py`, `examples_user/overseas_stock/overseas_stock_functions.py`·`_ws.py`, `examples_user/domestic_stock/domestic_stock_functions.py`·`_ws.py`, `stocks_info/overseas_stock_code.py`, `stocks_info/해외종목코드정보(…).h`, `MCP/KIS Code Assistant MCP/data.csv`, `kis_devlp.yaml`, `README.md`
- 서드파티: `Soju06/python-kis` (`pykis/__env__.py`, `pykis/kis.py`, `pykis/api/account/order.py`, `order_modify.py`, `pending_order.py`, `daily_order.py`, `balance.py`, `api/stock/market.py`)
