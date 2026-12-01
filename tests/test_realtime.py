from fastapi.testclient import TestClient
import pytest

import backend.main as main
from backend.solver import verified_lesson


class FakeCommunicate:
    def __init__(self, text, voice, rate=None):
        self.text, self.voice, self.rate = text, voice, rate
    async def stream(self):
        yield {"type": "audio", "data": b"fake-mp3"}


def test_edge_tts_stream_adapter(monkeypatch):
    monkeypatch.setattr(main.edge_tts, "Communicate", FakeCommunicate)
    import asyncio
    async def collect():
        chunks=[]
        async for item in FakeCommunicate("Hello", "en-US-AriaNeural").stream():
            chunks.append(item["data"])
        return b"".join(chunks)
    assert asyncio.run(collect()) == b"fake-mp3"
    assert main.edge_tts is not None


def test_websocket_interrupt_and_exact_resume(monkeypatch):
    monkeypatch.setattr(main.edge_tts, "Communicate", FakeCommunicate)
    client=TestClient(main.app)
    lesson=verified_lesson("Solve 2x + 6 = 14 and show it on a graph")
    with client.websocket_connect("/ws/lesson/test-resume") as ws:
        ws.receive_json()  # initial state
        ws.send_json({"action":"load","lesson":lesson,"language":"en"})
        assert ws.receive_json()["type"] == "loaded"
        ws.send_json({"action":"play"})
        opening=ws.receive_json()
        assert opening["type"] == "beat" and opening["step_idx"] == 0
        assert ws.receive_bytes() == b"fake-mp3"
        assert ws.receive_json()["type"] == "tts_end"
        ws.send_json({"action":"beat_done"})
        check=ws.receive_json()
        assert check["type"] == "check"
        ws.send_json({"action":"check_response","text":"x"})
        feedback=ws.receive_json()
        assert feedback["type"] == "check_feedback" and feedback["correct"]
        beat=ws.receive_json()
        assert beat["type"] == "beat" and beat["step_idx"] == 1 and beat["beat_idx"] == 0
        assert "Subtract six from both sides" in beat["beat"]["spoken_text"]
        first_position=(beat["step_idx"],beat["beat_idx"])
        assert ws.receive_bytes() == b"fake-mp3"
        assert ws.receive_json()["type"] == "tts_end"
        ws.send_json({"action":"interrupt","text":"why subtract 6?"})
        paused=ws.receive_json()
        assert paused["type"] == "paused"
        assert (paused["state"]["step_idx"],paused["state"]["beat_idx"]) == first_position
        answer=ws.receive_json()
        assert answer["type"] == "answer" and "balanced" in answer["text"]
        assert answer["follow_up"] == "Does that make sense?"
        ws.send_json({"action":"continue"})
        resumed=ws.receive_json()
        assert resumed["type"] == "beat"
        assert (resumed["step_idx"],resumed["beat_idx"]) == first_position
        assert ws.receive_bytes() == b"fake-mp3"
        assert ws.receive_json()["type"] == "tts_end"


def test_tamil_edge_tts_voice_selection(monkeypatch):
    calls=[]
    class RecordingCommunicate(FakeCommunicate):
        def __init__(self, text, voice, rate=None):
            calls.append(voice)
            super().__init__(text, voice, rate)
    monkeypatch.setattr(main.edge_tts, "Communicate", RecordingCommunicate)
    client=TestClient(main.app)
    with client.websocket_connect("/ws/tts") as ws:
        ws.send_json({"text":"வணக்கம்", "language":"ta"})
        assert ws.receive_bytes() == b"fake-mp3"
        assert ws.receive_json()["type"] == "done"
    assert calls == ["ta-IN-PallaviNeural"]


def test_statistics_verification_snippet_runs_in_sandbox():
    from backend.main import _python_verification_snippet
    from backend.solver import run_sandboxed_python
    snippet = _python_verification_snippet("Calculate the mean of 2, 4, 6")
    assert snippet
    result = run_sandboxed_python(snippet)
    assert result["ok"] and result["result"] == "4"


def test_dynamic_helper_uses_active_equation():
    from backend.main import _dynamic_helper
    state = main.LessonPosition(step_idx=0, beat_idx=0)
    lesson = verified_lesson("Solve 5x - 10 = 20")
    helper = _dynamic_helper(lesson, state, similar=True)
    assert helper and "5" in helper.get("text", "") and "=" in helper.get("text", "")


def test_create_lesson_attaches_python_result(monkeypatch):
    import asyncio
    monkeypatch.setattr(main, "OPENROUTER_API_KEY", "")
    lesson = asyncio.run(main.create_lesson("Calculate the mean of 2, 4, 6", "en"))
    assert lesson["verified_by"] == "Python"
    assert lesson["python_verification"]["result"] == "4"
    assert lesson["final_answer"] == "4"


def test_websocket_understanding_check_advances_to_next_step(monkeypatch):
    monkeypatch.setattr(main.edge_tts, "Communicate", FakeCommunicate)
    client=TestClient(main.app)
    lesson=verified_lesson("Solve 5x - 10 = 20")
    with client.websocket_connect("/ws/lesson/check-advance") as ws:
        ws.receive_json()
        ws.send_json({"action":"load","lesson":lesson,"language":"en"})
        assert ws.receive_json()["type"] == "loaded"
        ws.send_json({"action":"play"})
        assert ws.receive_json()["type"] == "beat"
        assert ws.receive_bytes() == b"fake-mp3"
        assert ws.receive_json()["type"] == "tts_end"
        ws.send_json({"action":"beat_done"})
        check=ws.receive_json()
        assert check["type"] == "check"
        ws.send_json({"action":"check_response","text":"The unknown variable is x"})
        feedback=ws.receive_json()
        assert feedback["type"] == "check_feedback" and feedback["correct"]
        next_beat=ws.receive_json()
        assert next_beat["type"] == "beat"
        assert next_beat["step_idx"] == 1 and next_beat["beat_idx"] == 0


def test_openrouter_receives_sympy_graph_and_language_and_keeps_verified_answer(monkeypatch):
    import asyncio
    captured = {}
    async def fake_openrouter(question, image_data_url=None, language="en", step_context="", verification=None, graph=None, output_mode="lesson"):
        captured.update(language=language, step_context=step_context, verification=verification, graph=graph, output_mode=output_mode)
        return {"title":"Model lesson","steps":[{"heading":"Model step","explanation":"Explain","beats":[{"spoken_text":"Explain it","caption_text":"Explain it","board_action":{"type":"text","text":"Explain it"}}],"check_question":"Does this make sense?"}],"final_answer":"model guess"}
    monkeypatch.setattr(main,"OPENROUTER_API_KEY","test-key")
    monkeypatch.setattr(main,"ask_openrouter",fake_openrouter)
    lesson=asyncio.run(main.create_lesson("Solve 2x + 6 = 14 and show it on a graph","ta"))
    assert captured["language"]=="ta" and captured["output_mode"]=="lesson"
    assert captured["verification"]["solutions"]==["4"]
    assert captured["graph"]["intersection"]==["4","14"]
    assert lesson["final_answer"]=="x = 4"
    assert lesson["graph"]["intersection"]==["4","14"]


def test_mid_lesson_qa_passes_language_and_step_context_to_openrouter(monkeypatch):
    import asyncio
    captured={}
    async def fake_openrouter(question, image_data_url=None, language="en", step_context="", verification=None, graph=None, output_mode="lesson"):
        captured.update(language=language,step_context=step_context,output_mode=output_mode)
        return "தமிழில் விளக்கம்"
    monkeypatch.setattr(main,"OPENROUTER_API_KEY","test-key")
    monkeypatch.setattr(main,"ask_openrouter",fake_openrouter)
    state=main.LessonPosition(step_idx=1,language="ta")
    lesson={"title":"Lesson","steps":[{"heading":"Step 1"},{"heading":"Step 2","explanation":"Current step details"}]}
    answer=asyncio.run(main.answer_student_question("இந்த படி ஏன் தேவை?",lesson,state))
    assert answer=="தமிழில் விளக்கம்"
    assert captured["language"]=="ta" and "Current step details" in captured["step_context"]
    assert captured["output_mode"]=="answer"


def test_tamil_dynamic_fallback_uses_tamil_spoken_text():
    lesson=verified_lesson("Solve 5x - 10 = 20","ta")
    assert lesson and lesson["final_answer"]=="x = 6"
    spoken=" ".join(b["spoken_text"] for s in lesson["steps"] for b in s["beats"])
    assert "இரு பக்கங்களிலும்" in spoken and "எக்ஸ்" in spoken


def test_quadratic_similar_example_is_generated_from_active_equation():
    from backend.main import _dynamic_helper
    state=main.LessonPosition(step_idx=0,beat_idx=0)
    lesson=verified_lesson("Solve x^2 + 4x + 3 = 0")
    helper=_dynamic_helper(lesson,state,similar=True)
    assert helper and helper["type"]=="equation" and helper["text"].endswith("= 0")
    assert "x**2" in helper["text"]


def test_llm_generated_programming_verification_code_runs_in_sandbox(monkeypatch):
    import asyncio
    async def fake_openrouter(*args, **kwargs):
        return {"title":"Factorial","steps":[{"heading":"Calculate","explanation":"Calculate factorial","beats":[{"spoken_text":"Calculate factorial","caption_text":"Factorial","board_action":{"type":"text","text":"Factorial"}}],"check_question":"What is factorial?"}],"final_answer":"unknown","verification_code":"import math\nresult=math.factorial(5)"}
    monkeypatch.setattr(main,"OPENROUTER_API_KEY","test-key")
    monkeypatch.setattr(main,"ask_openrouter",fake_openrouter)
    lesson=asyncio.run(main.create_lesson("Write Python code to calculate factorial of 5","en"))
    assert lesson["verified_by"]=="Python"
    assert lesson["final_answer"]=="120"


def test_qa_runs_explicit_python_code_block_in_sandbox():
    import asyncio
    state=main.LessonPosition(language="en")
    answer=asyncio.run(main.answer_student_question("Please check this code: ```python\nresult = 7 * 8\n```",{},state))
    assert "56" in answer and "Python" in answer
