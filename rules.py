"""일정 검증 규칙.

모델이 "괜찮다"고 말하는 것과 규칙이 통과시켜 주는 것을 분리하기 위해,
점검은 모델이 아니라 이 코드가 계산해서 판정한다.
아래 기준값은 시작값이며 테스트하면서 조정한다.
"""

MAX_DAY_TRAVEL_MIN = 120   # 하루 이동 시간 합계 상한(분)
MAX_HOP_MIN = 40           # 장소 간 1회 이동 상한(분)
MIN_STOPS = 3              # 하루 최소 방문 수
MAX_STOPS = 5              # 하루 최대 방문 수
MIN_PREF_RATIO = 0.5       # 선호 분류가 전체 방문에서 차지해야 하는 최소 비율


def to_min(hhmm):
    """'09:30' 형태의 문자열을 분 단위 정수로 바꾼다."""
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def to_hhmm(minutes):
    """분 단위 정수를 '09:30' 형태의 문자열로 바꾼다."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def check_plan(plan, constraints, places, travel_fn):
    """일정안을 규칙에 따라 점검하고 위반 항목을 돌려준다.

    plan        : {"days": [{"day": 1, "stops": [{"place_id": "p001", "start": "09:30"}, ...]}, ...]}
    constraints : {"budget_total": 300000, "nights": 2, "transport": "대중교통", "preferences": ["맛집"]}
    places      : 장소 id -> 장소 정보 딕셔너리
    travel_fn   : (출발 id, 도착 id, 이동 수단) -> {"minutes", "km", "cost"}
    """
    violations = []
    legs = []

    def add(rule, day, detail, **extra):
        item = {"rule": rule, "day": day, "detail": detail}
        item.update(extra)
        violations.append(item)

    transport = constraints.get("transport") or "대중교통"
    budget_total = constraints.get("budget_total")
    nights = constraints.get("nights")
    prefs = constraints.get("preferences") or []
    days = plan.get("days") or []

    if nights is not None and len(days) != int(nights) + 1:
        add("일수", None, f"{int(nights)}박이면 {int(nights) + 1}일치 일정이 필요한데 {len(days)}일치가 들어 있다.")

    total_cost = 0
    seen = set()
    total_stops = 0
    pref_stops = 0
    day_travel = {}

    for day in days:
        d = day.get("day")
        if isinstance(d, float) and d.is_integer():      # 모델이 1 대신 1.0을 보낼 때를 대비
            d = int(d)
        stops = day.get("stops") or []
        if not (MIN_STOPS <= len(stops) <= MAX_STOPS):
            add("방문 수", d, f"{d}일차 방문이 {len(stops)}곳이다. 하루 {MIN_STOPS}~{MAX_STOPS}곳이어야 한다.",
                count=len(stops))

        prev = None           # (장소, 종료 시각(분))
        travel_sum = 0
        for stop in stops:
            pid = stop.get("place_id")
            place = places.get(pid)
            if place is None:
                add("장소 확인", d, f"'{pid}'는 샘플 데이터에 없는 장소다. 검색 결과의 id만 사용해야 한다.", place_id=pid)
                prev = None
                continue
            if pid in seen:
                add("중복 방문", d, f"{place['name']}을(를) 두 번 이상 방문하도록 넣었다.", place_id=pid)
            seen.add(pid)

            total_stops += 1
            if place["category"] in prefs:
                pref_stops += 1

            try:
                start = to_min(stop.get("start"))
            except (ValueError, AttributeError):
                add("시간 형식", d, f"{place['name']}의 시작 시각 '{stop.get('start')}'을 읽을 수 없다. HH:MM 형식이어야 한다.",
                    place_id=pid)
                prev = None
                continue

            end = start + int(place["stay"])
            open_m, close_m = to_min(place["open"]), to_min(place["close"])
            if start < open_m:
                add("영업시간", d, f"{place['name']}은(는) {place['open']}에 문을 연다. 시작 {to_hhmm(start)}은 이르다.",
                    place_id=pid, kind="early", open=place["open"])
            if end > close_m:
                add("영업시간", d, f"{place['name']}은(는) {place['close']}에 닫는다. 체류가 {to_hhmm(end)}까지 이어진다.",
                    place_id=pid, kind="late", close=place["close"])

            total_cost += int(place["price"])

            if prev is not None:
                prev_place, prev_end = prev
                t = travel_fn(prev_place["id"], pid, transport)
                legs.append({"day": d, "from": prev_place["id"], "to": pid,
                             "minutes": t["minutes"], "cost": t["cost"]})
                travel_sum += t["minutes"]
                total_cost += t["cost"]
                if t["minutes"] > MAX_HOP_MIN:
                    add("장소 간 이동", d,
                        f"{prev_place['name']}에서 {place['name']}까지 {transport} 기준 약 {t['minutes']}분이 걸려 "
                        f"{MAX_HOP_MIN}분을 넘는다.", place_id=pid, from_id=prev_place["id"], minutes=t["minutes"])
                earliest = prev_end + t["minutes"]
                if start < earliest:
                    add("시간 겹침", d,
                        f"{prev_place['name']} 일정이 {to_hhmm(prev_end)}에 끝나고 이동에 {t['minutes']}분이 걸려, "
                        f"{place['name']}은(는) {to_hhmm(earliest)} 이후에 시작할 수 있다.",
                        place_id=pid, earliest_start=to_hhmm(earliest))
            prev = (place, end)

        day_travel[f"day{d}"] = travel_sum
        if travel_sum > MAX_DAY_TRAVEL_MIN:
            add("하루 이동 시간", d, f"{d}일차 이동 시간 합계가 {travel_sum}분으로 {MAX_DAY_TRAVEL_MIN}분을 넘는다.",
                minutes=travel_sum)

    if budget_total is not None and total_cost > int(budget_total):
        over = total_cost - int(budget_total)
        add("예산", None, f"비용 합계 {total_cost:,}원이 예산 {int(budget_total):,}원을 {over:,}원 넘는다.", over=over)

    ratio = None
    if prefs and total_stops:
        ratio = pref_stops / total_stops
        if ratio < MIN_PREF_RATIO:
            add("취향 반영", None, f"선호 분류({', '.join(prefs)}) 비중이 {ratio:.0%}로 {MIN_PREF_RATIO:.0%}에 못 미친다.",
                ratio=round(ratio, 2))

    return {
        "ok": not violations,
        "violation_count": len(violations),
        "violations": violations,
        "summary": {
            "total_cost": total_cost,
            "budget_total": budget_total,
            "day_travel_minutes": day_travel,
            "preference_ratio": None if ratio is None else round(ratio, 2),
            "cost_note": "비용 = 장소별 1인 비용 + 장소 간 교통비(추정). 숙박과 출발지~목적지 왕복은 포함하지 않는다.",
        },
        "legs": legs,
    }
