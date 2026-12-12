"""여행 계획 에이전트 실행 파일.

사용법
  python agent.py --mock                              # API 키 없이 모의 실행
  python agent.py "부산에서 2박 3일, 예산 30만 원, 맛집 위주"   # 실제 Gemini 실행
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

try:                       # .env 파일의 키를 읽는다 (없으면 환경 변수만 사용)
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import tools
import prompts

if hasattr(sys.stdout, "reconfigure"):      # Windows 콘솔에서 한글이 깨지지 않도록
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).parent
LOG_DIR = BASE / "logs"
DEFAULT_GOAL = "부산에서 2박 3일, 예산 30만 원, 맛집 위주"
MAX_TURNS = 12            # 모델 호출(턴) 상한
SLEEP_SEC = 4             # 무료 키의 분당 호출 한도를 완화하기 위한 대기
RETRY_WAIT_SEC = 20
CONSOLE_LIMIT = 400       # 화면에는 결과를 이 글자 수까지만 보여 준다 (로그 파일에는 전부 기록)


class Logger:
    """화면에 출력하면서 같은 내용을 logs 폴더에 파일로 남긴다."""

    def __init__(self, mode):
        LOG_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = LOG_DIR / f"run_{mode}_{stamp}.txt"
        self.file = open(self.path, "w", encoding="utf-8")

    def line(self, text="", full=None, truncate=True):
        # 도구 결과처럼 긴 출력은 화면에서 줄여 보이고, 최종 답변은 truncate=False로 끝까지 보여 준다.
        print(text if (not truncate or len(text) <= CONSOLE_LIMIT) else text[:CONSOLE_LIMIT] + " ...")
        self.file.write((full if full is not None else text) + "\n")
        self.file.flush()

    def close(self):
        self.file.close()


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False)


# ----------------------------------------------------------------------------- 모의 실행
def run_mock(logger, budget, max_turns):
    import mock_model

    logger.line("[모드] 모의 실행(--mock): 실제 모델이 아니라 미리 정한 규칙이 도구를 호출한다.")
    logger.line(f"[목표] 부산 2박 3일, 예산 {budget:,}원, 맛집 위주, 대중교통 (시험용 시나리오)")
    planner = mock_model.planner(budget=budget)
    action = next(planner)
    for turn in range(1, max_turns + 1):
        name, args = action
        if name == "final":
            logger.line(f"\n--- 턴 {turn}: 최종 답변 ---")
            logger.line(args, truncate=False)
            return
        logger.line(f"\n--- 턴 {turn}: 도구 호출 {name} ---")
        logger.line("인자: " + dumps(args), full="인자: " + dumps(args))
        output = tools.run_tool(name, args)
        logger.line("결과: " + dumps(output), full="결과: " + dumps(output))
        action = planner.send(output)
    logger.line("\n[알림] 반복 한도에 도달해 모의 실행을 멈췄다.")


# ----------------------------------------------------------------------------- Gemini 실행
TOOL_DECLARATIONS = [
    {
        "name": "search_places",
        "description": "샘플 데이터에서 조건에 맞는 장소(맛집, 명소, 카페)를 검색한다.",
        "parameters": {
            "type": "object",
            "properties": {
                "area": {"type": "string", "description": "지역명: 해운대, 광안리, 남포동, 서면, 송정, 영도, 기장, 송도 중 하나"},
                "category": {"type": "string", "description": "분류: 맛집, 명소, 카페 중 하나"},
                "max_price": {"type": "integer", "description": "1인 최대 비용(원)"},
            },
        },
    },
    {
        "name": "get_travel_time",
        "description": "두 장소 사이의 이동 시간(분)과 교통비를 추정한다.",
        "parameters": {
            "type": "object",
            "properties": {
                "origin_id": {"type": "string", "description": "출발 장소 id"},
                "destination_id": {"type": "string", "description": "도착 장소 id"},
                "mode": {"type": "string", "description": "도보, 대중교통, 택시 중 하나"},
            },
            "required": ["origin_id", "destination_id"],
        },
    },
    {
        "name": "calculate_budget",
        "description": "비용 항목을 합산하고 예산과 비교한다.",
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "amount": {"type": "integer"}},
                        "required": ["name", "amount"],
                    },
                },
                "budget_total": {"type": "integer", "description": "총예산(원)"},
            },
            "required": ["items"],
        },
    },
    {
        "name": "check_plan",
        "description": "일정안을 규칙(예산, 이동 시간, 영업시간, 방문 수, 취향 반영)으로 점검해 위반 항목을 돌려준다.",
        "parameters": {
            "type": "object",
            "properties": {
                "plan": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "day": {"type": "integer"},
                                    "stops": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {
                                                "place_id": {"type": "string"},
                                                "start": {"type": "string", "description": "시작 시각 HH:MM"},
                                            },
                                            "required": ["place_id", "start"],
                                        },
                                    },
                                },
                                "required": ["day", "stops"],
                            },
                        }
                    },
                    "required": ["days"],
                },
                "constraints": {
                    "type": "object",
                    "properties": {
                        "budget_total": {"type": "integer"},
                        "nights": {"type": "integer"},
                        "transport": {"type": "string"},
                        "preferences": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["budget_total", "nights", "transport"],
                },
            },
            "required": ["plan", "constraints"],
        },
    },
]


def to_plain(obj):
    """도구 결과를 모델에 돌려주기 좋은 순수 JSON 형태로 바꾼다."""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


def run_gemini(logger, goal, model_name, max_turns, client=None, sleep_sec=SLEEP_SEC):
    from google import genai
    from google.genai import types

    if client is None:
        client = genai.Client()     # 환경 변수(또는 .env)의 GEMINI_API_KEY를 읽는다

    tool = types.Tool(function_declarations=TOOL_DECLARATIONS)
    config = types.GenerateContentConfig(system_instruction=prompts.SYSTEM_PROMPT, tools=[tool])
    plain_config = types.GenerateContentConfig(system_instruction=prompts.SYSTEM_PROMPT)

    def call_model(contents, cfg):
        for attempt in range(3):               # 호출 한도 초과 등에 대비한 재시도
            try:
                return client.models.generate_content(model=model_name, contents=contents, config=cfg)
            except Exception as e:             # noqa: BLE001 - 어떤 오류든 알리고 재시도한다
                logger.line(f"[경고] 모델 호출 실패({type(e).__name__}): {e}")
                code = getattr(e, "code", None)
                if code in (400, 401, 403, 404):   # 키·모델 이름·요청 형식 문제는 기다려도 낫지 않으므로 바로 멈춘다
                    raise RuntimeError("키 또는 모델 이름 문제로 보인다. .env의 GEMINI_API_KEY와 GEMINI_MODEL을 확인하자.") from e
                if attempt < 2:
                    logger.line(f"[알림] {RETRY_WAIT_SEC}초 뒤 다시 시도한다.")
                    time.sleep(RETRY_WAIT_SEC)
        raise RuntimeError("모델 호출이 계속 실패했다. 키, 모델 이름, 무료 호출 한도를 확인하자.")

    logger.line(f"[모드] Gemini 실행 (모델: {model_name})")
    logger.line(f"[목표] {goal}")
    contents = [types.Content(role="user", parts=[types.Part(text=goal)])]

    for turn in range(1, max_turns + 1):
        response = call_model(contents, config)
        if not response.candidates or response.candidates[0].content is None:
            logger.line(f"\n--- 턴 {turn}: 모델이 빈 응답을 돌려줬다. 실행을 멈춘다. ---")
            return
        contents.append(response.candidates[0].content)      # 모델 응답을 그대로 이어 붙인다

        calls = response.function_calls or []
        text = "".join(p.text for p in response.candidates[0].content.parts or [] if getattr(p, "text", None))
        if not calls:
            logger.line(f"\n--- 턴 {turn}: 최종 답변 ---")
            logger.line(text or "(응답 텍스트 없음)", truncate=False)
            return

        if text:
            logger.line(f"\n--- 턴 {turn}: 모델 메모 ---")
            logger.line(text, truncate=False)
        result_parts = []
        for call in calls:
            args = dict(call.args) if call.args else {}
            logger.line(f"\n--- 턴 {turn}: 도구 호출 {call.name} ---")
            logger.line("인자: " + dumps(args), full="인자: " + dumps(args))
            output = to_plain(tools.run_tool(call.name, args))
            logger.line("결과: " + dumps(output), full="결과: " + dumps(output))
            result_parts.append(types.Part.from_function_response(name=call.name, response={"result": output}))
        contents.append(types.Content(role="user", parts=result_parts))
        time.sleep(sleep_sec)

    # 반복 한도에 닿으면 도구 없이 현재까지의 최선안과 미해결 조건을 보고하게 한다.
    logger.line("\n[알림] 도구 호출 한도에 도달했다. 현재 최선안과 미해결 조건을 보고하게 한다.")
    contents.append(types.Content(role="user", parts=[types.Part(
        text="도구 호출 한도에 도달했다. 도구를 더 쓰지 말고, 지금까지의 최선안과 해결하지 못한 조건을 보고하라.")]))
    response = call_model(contents, plain_config)
    logger.line("\n--- 최종 보고 ---")
    logger.line(response.text or "(응답 텍스트 없음)", truncate=False)


# ----------------------------------------------------------------------------- 진입점
def main():
    parser = argparse.ArgumentParser(description="여행 계획 에이전트 (Gemini 함수 호출 + 가상 샘플 데이터)")
    parser.add_argument("goal", nargs="?", default=DEFAULT_GOAL, help="여행 목표 문장")
    parser.add_argument("--mock", action="store_true", help="API 키 없이 모의 모델로 실행")
    parser.add_argument("--budget", type=int, default=220000, help="모의 실행에서 쓸 예산(원), 기본 220000")
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL"), help="Gemini 모델 이름 (또는 .env의 GEMINI_MODEL)")
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS, help="모델 호출 상한")
    args = parser.parse_args()

    if not args.mock:
        if not os.environ.get("GEMINI_API_KEY"):
            print("GEMINI_API_KEY가 없다. .env 파일에 키를 적거나, 키 없이 시험하려면 --mock을 붙여 실행하자.")
            sys.exit(1)
        if not args.model:
            print("모델 이름이 없다. .env의 GEMINI_MODEL에 Google AI Studio에서 확인한 모델 이름을 적거나 --model로 지정하자.")
            sys.exit(1)

    logger = Logger("mock" if args.mock else "gemini")
    try:
        if args.mock:
            run_mock(logger, args.budget, args.max_turns)
        else:
            run_gemini(logger, args.goal, args.model, args.max_turns)
    finally:
        logger.line(f"\n[로그 저장] {logger.path}")
        logger.close()


if __name__ == "__main__":
    main()
