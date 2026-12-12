"""도구 함수 4개: 장소 검색, 이동 시간, 예산 계산, 일정 점검.

에이전트(모델)가 호출하는 실제 코드 부분이다.
데이터는 직접 만든 가상 샘플(data/places.json)이며, 이동 시간은 직선거리 기반 추정값이다.
실제 지도·장소 API로 바꿀 때는 search_places와 travel_estimate 내부만 교체하면 된다.
"""
import json
from math import radians, sin, cos, asin, sqrt
from pathlib import Path

import rules

DATA_PATH = Path(__file__).parent / "data" / "places.json"
SPEED_KMH = {"도보": 4, "대중교통": 20, "택시": 30}   # 이동 수단별 평균 속도(시작값)
DETOUR = 1.3                                          # 직선거리 -> 도로 거리 보정 계수(시작값)
DEFAULT_LIMIT = 15


def load_places():
    with open(DATA_PATH, encoding="utf-8") as f:
        return {p["id"]: p for p in json.load(f)}


PLACES = load_places()
AREAS = sorted({p["area"] for p in PLACES.values()})
CATEGORIES = sorted({p["category"] for p in PLACES.values()})


def distance_km(lat1, lng1, lat2, lng2):
    """두 좌표 사이의 직선거리(km). 하버사인 공식."""
    r = 6371
    dlat, dlng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


def _transport_cost(km, mode):
    """거리 구간별 고정 추정 요금(가상). 실제 요금과 다르다."""
    if mode == "도보":
        return 0
    if mode == "대중교통":
        return 1500 if km <= 10 else 2200
    return int(round((4800 + max(0.0, km - 2) * 1100) / 100.0)) * 100   # 택시


def travel_estimate(origin_id, dest_id, mode="대중교통"):
    """두 장소 사이의 이동 시간(분), 거리(km), 교통비(원)를 추정한다."""
    if mode not in SPEED_KMH:
        raise ValueError(f"이동 수단은 {', '.join(SPEED_KMH)} 중 하나여야 한다: {mode}")
    a, b = PLACES[origin_id], PLACES[dest_id]
    km = distance_km(a["lat"], a["lng"], b["lat"], b["lng"]) * DETOUR
    return {"minutes": round(km / SPEED_KMH[mode] * 60), "km": round(km, 1), "cost": _transport_cost(km, mode)}


# ---------------------------------------------------------------- 도구 1
def search_places(area=None, category=None, max_price=None):
    """샘플 데이터에서 조건에 맞는 장소를 찾는다."""
    if area is not None and area not in AREAS:
        return {"error": f"지역은 {', '.join(AREAS)} 중 하나여야 한다: {area}"}
    if category is not None and category not in CATEGORIES:
        return {"error": f"분류는 {', '.join(CATEGORIES)} 중 하나여야 한다: {category}"}
    found = [p for p in PLACES.values()
             if (area is None or p["area"] == area)
             and (category is None or p["category"] == category)
             and (max_price is None or p["price"] <= int(max_price))]
    found.sort(key=lambda p: (p["category"], p["area"], p["price"]))
    found = found[:DEFAULT_LIMIT]
    return {"count": len(found), "places": found}


# ---------------------------------------------------------------- 도구 2
def get_travel_time(origin_id, destination_id, mode="대중교통"):
    """두 장소 사이의 이동 시간과 교통비(추정)를 돌려준다."""
    for pid in (origin_id, destination_id):
        if pid not in PLACES:
            return {"error": f"'{pid}'는 샘플 데이터에 없는 장소 id다."}
    result = travel_estimate(origin_id, destination_id, mode)
    result.update({"origin": origin_id, "destination": destination_id, "mode": mode,
                   "note": "좌표 사이 직선거리로 계산한 추정값이다."})
    return result


# ---------------------------------------------------------------- 도구 3
def calculate_budget(items, budget_total=None):
    """비용 항목을 합산하고 예산과 비교한다. items: [{"name": "...", "amount": 9000}, ...]"""
    total = 0
    by_item = []
    for item in items:
        amount = int(item["amount"])
        total += amount
        by_item.append({"name": item.get("name", ""), "amount": amount})
    result = {"total": total, "by_item": by_item}
    if budget_total is not None:
        result["budget_total"] = int(budget_total)
        result["remaining"] = int(budget_total) - total
        result["within_budget"] = total <= int(budget_total)
    return result


# ---------------------------------------------------------------- 도구 4
def check_plan(plan, constraints):
    """일정안을 검증 규칙(rules.py)으로 점검한다."""
    return rules.check_plan(plan, constraints, PLACES, travel_estimate)


TOOL_FUNCTIONS = {
    "search_places": search_places,
    "get_travel_time": get_travel_time,
    "calculate_budget": calculate_budget,
    "check_plan": check_plan,
}


def run_tool(name, args):
    """도구 이름과 인자로 함수를 실행한다. 오류는 예외 대신 결과로 돌려줘 모델이 스스로 고치게 한다."""
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        return {"error": f"알 수 없는 도구: {name}"}
    try:
        return func(**(args or {}))
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        return {"error": f"{name} 실행 중 오류: {type(e).__name__}: {e}"}
