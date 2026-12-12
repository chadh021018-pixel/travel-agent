"""--mock 모드용 모의 모델.

Gemini(API 키)가 없어도 에이전트의 '도구 호출 -> 점검 -> 수정' 흐름을 시연하고 시험하기 위한 것이다.
실제 모델이 아니라 미리 정해 둔 규칙으로 움직이므로, 이 모드의 결과를 모델이 만든 결과로 소개해서는 안 된다.

의도적으로 문제가 있는 초안을 만들고(예산 초과, 먼 이동, 영업시간 어긋남, 취향 부족),
check_plan이 알려 준 위반을 보고 하나씩 고쳐 나간다.
"""
from rules import to_min, to_hhmm
from tools import distance_km

MAX_REVISIONS = 4
DAY_START = "09:30"
BUFFER_MIN = 40          # 고쳐 짠 일정에서 장소 사이에 두는 여유 시간(= 한 번 이동 상한)
NEAR_KM = 8.0

# 의도적으로 허술하게 잡은 초안 (장소 id)
DRAFT = [
    ["p008", "p022", "p004", "p024"],           # 1일차: 해운대~광안리, 비싼 곳 위주
    ["p010", "p019", "p011", "p028"],           # 2일차: 기장에서 영도로 이동(너무 멀다)
    ["p017", "p007", "p016", "p003", "p025"],   # 3일차: 송도~남포동
]


def _naive_plan(days, pool):
    """초안: 시간대를 대략 150분 간격으로만 나눈다(영업시간과 이동 시간을 따지지 않음)."""
    plan = {"days": []}
    for i, ids in enumerate(days, start=1):
        t = to_min(DAY_START)
        stops = []
        for pid in ids:
            stops.append({"place_id": pid, "start": to_hhmm(t)})
            t += 150
        plan["days"].append({"day": i, "stops": stops})
    return plan


def _aware_plan(days, pool):
    """수정안: 영업 시작 시각과 이동 여유를 반영해 시간을 다시 잡는다."""
    plan = {"days": []}
    for i, ids in enumerate(days, start=1):
        t = to_min(DAY_START)
        stops = []
        for pid in ids:
            p = pool[pid]
            start = max(t, to_min(p["open"]))
            stops.append({"place_id": pid, "start": to_hhmm(start)})
            t = start + p["stay"] + BUFFER_MIN
        plan["days"].append({"day": i, "stops": stops})
    return plan


def _dist(pool, a, b):
    return distance_km(pool[a]["lat"], pool[a]["lng"], pool[b]["lat"], pool[b]["lng"])


def _candidate(pool, used, category, near_id, max_price=None, min_close=None, max_km=NEAR_KM, cheapest=False):
    """조건에 맞는 대체 장소를 고른다. 기본은 가까운 순, cheapest면 싼 순."""
    options = []
    for p in pool.values():
        if p["category"] != category or p["id"] in used:
            continue
        if max_price is not None and p["price"] > max_price:
            continue
        if min_close is not None and to_min(p["close"]) < to_min(min_close):
            continue
        km = _dist(pool, near_id, p["id"])
        if max_km is not None and km > max_km:
            continue
        options.append((p["price"], km, p["id"]) if cheapest else (km, p["price"], p["id"]))
    if not options:
        return None
    options.sort()
    return options[0][2]


def _neighbor(ids, index):
    """대체 장소를 고를 때 기준이 되는 이웃 장소(앞 장소, 없으면 뒤 장소)."""
    if index > 0:
        return ids[index - 1]
    if len(ids) > 1:
        return ids[1]
    return None


def planner(budget=220000, nights=2, transport="대중교통", preferences=("맛집",)):
    """모의 모델의 판단 과정. yield로 도구 호출을 내보내고, 도구 결과를 돌려받는다."""
    constraints = {"budget_total": budget, "nights": nights, "transport": transport,
                   "preferences": list(preferences)}
    pool = {}
    history = []

    def absorb(res):
        for p in (res or {}).get("places", []):
            pool[p["id"]] = p

    # 1) 후보 수집
    for cat in ("맛집", "명소", "카페"):
        absorb((yield ("search_places", {"category": cat})))

    days = [list(d) for d in DRAFT]
    plan = _naive_plan(days, pool)

    # 2) 초안의 의심 구간(둘째 날 기장 -> 영도) 이동 시간 확인
    yield ("get_travel_time", {"origin_id": "p019", "destination_id": "p011", "mode": transport})

    # 3) 초안 비용 계산
    items = [{"name": pool[pid]["name"], "amount": pool[pid]["price"]} for ids in days for pid in ids]
    yield ("calculate_budget", {"items": items, "budget_total": budget})

    searched_for_hop = False
    result = None
    for revision in range(MAX_REVISIONS + 1):
        # 4) 점검
        result = yield ("check_plan", {"plan": plan, "constraints": constraints})
        if result.get("ok") or revision == MAX_REVISIONS:
            break

        violations = result["violations"]
        legs = result.get("legs", [])
        used = {pid for ids in days for pid in ids}
        changes = []

        # 5-a) 이동이 너무 먼 구간: 앞 장소 근처의 같은 분류 장소로 교체
        hop_targets = [(v["day"], v["place_id"]) for v in violations if v["rule"] == "장소 간 이동"]
        for v in violations:
            if v["rule"] == "하루 이동 시간":
                day_legs = [l for l in legs if l["day"] == v["day"]]
                if day_legs:
                    worst = max(day_legs, key=lambda l: l["minutes"])
                    hop_targets.append((v["day"], worst["to"]))
        for d, pid in hop_targets:
            ids = days[d - 1]
            if pid not in ids:
                continue
            idx = ids.index(pid)
            near = ids[idx - 1] if idx > 0 else None
            if near is None:
                continue
            cat = pool[pid]["category"]
            if not searched_for_hop:
                searched_for_hop = True
                absorb((yield ("search_places", {"area": pool[near]["area"], "category": cat})))
            new = _candidate(pool, used, cat, near, max_km=None)
            if new:
                ids[idx] = new
                used.discard(pid); used.add(new)
                changes.append(f"{d}일차 {pool[pid]['name']} -> {pool[new]['name']} (이동 시간 초과 해소)")
            else:
                ids.remove(pid)
                used.discard(pid)
                changes.append(f"{d}일차 {pool[pid]['name']} 제외 (이동 시간 초과 해소)")

        # 5-b) 영업시간에 닫는 곳: 늦게까지 여는 같은 분류 장소로 교체 (이른 시작은 시간 재배치로 해결)
        for v in violations:
            if v["rule"] == "영업시간" and v.get("kind") == "late":
                for d, ids in enumerate(days, start=1):
                    if v["place_id"] in ids:
                        idx = ids.index(v["place_id"])
                        near = _neighbor(ids, idx)
                        cat = pool[v["place_id"]]["category"]
                        new = _candidate(pool, used, cat, near, min_close="19:00", max_km=None) if near else None
                        if new:
                            old = ids[idx]
                            ids[idx] = new
                            used.discard(old); used.add(new)
                            changes.append(f"{d}일차 {pool[old]['name']} -> {pool[new]['name']} (영업 종료 시각 충돌 해소)")

        # 5-c) 예산 초과: 비싼 곳부터 같은 분류의 더 싼 가까운 장소로 교체
        over = next((v["over"] for v in violations if v["rule"] == "예산"), 0)
        if over > 0:
            saved = 0
            stops_by_price = sorted(((pool[pid]["price"], d, pid) for d, ids in enumerate(days, 1) for pid in ids),
                                    reverse=True)
            for price, d, pid in stops_by_price:
                if saved >= over or price == 0:
                    break
                ids = days[d - 1]
                idx = ids.index(pid)
                near = _neighbor(ids, idx)
                if near is None:
                    continue
                new = _candidate(pool, used, pool[pid]["category"], near, max_price=price - 1, cheapest=True)
                if new:
                    ids[idx] = new
                    used.discard(pid); used.add(new)
                    saved += price - pool[new]["price"]
                    changes.append(f"{d}일차 {pool[pid]['name']}({price:,}원) -> {pool[new]['name']}"
                                   f"({pool[new]['price']:,}원) (예산 초과 해소)")

        # 5-d) 취향 부족: 선호 분류가 아닌 장소를 선호 분류의 가까운 장소로 교체
        if any(v["rule"] == "취향 반영" for v in violations):
            pref = constraints["preferences"][0]
            total = sum(len(ids) for ids in days)
            have = sum(1 for ids in days for pid in ids if pool[pid]["category"] in constraints["preferences"])
            need = -(-total // 2) - have            # 올림(total/2) - 현재 개수
            others = sorted(((pool[pid]["price"], d, pid) for d, ids in enumerate(days, 1) for pid in ids
                             if pool[pid]["category"] not in constraints["preferences"]), reverse=True)
            for price, d, pid in others:
                if need <= 0:
                    break
                ids = days[d - 1]
                idx = ids.index(pid)
                near = _neighbor(ids, idx)
                if near is None:
                    continue
                new = _candidate(pool, used, pref, near, cheapest=True)
                if new:
                    ids[idx] = new
                    used.discard(pid); used.add(new)
                    need -= 1
                    changes.append(f"{d}일차 {pool[pid]['name']} -> {pool[new]['name']} (취향 비중 확보)")

        # 5-e) 방문 수 부족/초과
        for v in violations:
            if v["rule"] == "방문 수":
                ids = days[v["day"] - 1]
                if len(ids) > 5:
                    removed = ids.pop()
                    changes.append(f"{v['day']}일차 {pool[removed]['name']} 제외 (방문 수 조정)")
                elif len(ids) < 3 and ids:
                    new = _candidate(pool, used, "카페", ids[-1], cheapest=True) or \
                          _candidate(pool, used, "명소", ids[-1], cheapest=True)
                    if new:
                        ids.append(new)
                        used.add(new)
                        changes.append(f"{v['day']}일차 {pool[new]['name']} 추가 (방문 수 조정)")

        if not changes:
            changes.append("시간 재배치 (영업시간·이동 여유 반영)")
        history.append(f"{revision + 1}차 수정: " + "; ".join(changes))
        plan = _aware_plan(days, pool)

    # 6) 최종 보고
    yield ("final", _report(plan, pool, result, history, constraints))


def _report(plan, pool, result, history, constraints):
    legs = {(l["day"], l["from"], l["to"]): l for l in result.get("legs", [])}
    summary = result.get("summary", {})
    lines = ["=== 최종 일정 (모의 실행 결과) ==="]
    for day in plan["days"]:
        d = day["day"]
        lines.append(f"[{d}일차]")
        prev = None
        for stop in day["stops"]:
            p = pool[stop["place_id"]]
            if prev is not None:
                leg = legs.get((d, prev, p["id"]))
                if leg:
                    lines.append(f"      이동 약 {leg['minutes']}분 (교통비 {leg['cost']:,}원, 추정)")
            end = to_hhmm(to_min(stop["start"]) + p["stay"])
            lines.append(f"  {stop['start']}~{end}  {p['name']} ({p['area']}, {p['category']})  {p['price']:,}원")
            prev = p["id"]
    total = summary.get("total_cost")
    budget = summary.get("budget_total")
    if total is not None and budget is not None:
        lines.append(f"비용 합계 {total:,}원 / 예산 {budget:,}원 (남은 금액 {budget - total:,}원, 숙박·왕복 제외)")
    if history:
        lines.append("수정 이력:")
        lines.extend("  - " + h for h in history)
    if result.get("ok"):
        lines.append("점검 결과: 위반 0건")
    else:
        lines.append("점검 결과: 아래 항목을 해결하지 못했다 (반복 한도 도달)")
        lines.extend(f"  - [{v['rule']}] {v['detail']}" for v in result.get("violations", []))
    lines.append("※ 모의 실행(--mock)이 만든 일정이며 모델이 생성한 것이 아니다. 장소와 가격은 가상 샘플 데이터다.")
    return "\n".join(lines)
