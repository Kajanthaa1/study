from __future__ import annotations
import asyncio, base64, json, os, re, tempfile
from pathlib import Path
from typing import Any

try:
    import edge_tts
except ImportError:
    class _MissingEdgeTTS:
        class Communicate:
            def __init__(self, *args, **kwargs): raise RuntimeError("Install edge-tts to enable server TTS")
    edge_tts = _MissingEdgeTTS()
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.solver import LessonPosition, run_sandboxed_python, solve_equation, verify_symbolic, verified_lesson, graph_intersection
import sympy as sp

load_dotenv()
app = FastAPI(title="Real-time AI Tutor", version="1.0.0")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
SESSIONS: dict[str, LessonPosition] = {}
LESSONS: dict[str, dict] = {}

class LessonRequest(BaseModel):
    question: str = Field(min_length=3, max_length=5000)
    language: str = "en"
    subject: str | None = None


def require_client():
    if not OPENROUTER_API_KEY:
        raise HTTPException(status_code=503, detail="OPENROUTER_API_KEY is missing. Add it to .env and restart the server.")
    return OPENROUTER_API_KEY


def parse_json_content(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start: raise ValueError("No JSON object in model response")
        parsed = json.loads(raw[start:end+1])
    if not isinstance(parsed, dict) or not isinstance(parsed.get("steps"), list) or not parsed["steps"]:
        raise ValueError("Model JSON is missing a non-empty steps array")
    return parsed


def normalize_lesson(data: dict, language: str) -> dict:
    normalized=[]
    for i, step in enumerate(data.get("steps", [])[:12]):
        rawbeats=step.get("beats") or [{"spoken_text":step.get("explanation", ""), "caption_text":step.get("explanation", ""), "board_action":{"type":"text","text":step.get("explanation", "")}}]
        beats=[]
        for j, beat in enumerate(rawbeats):
            spoken=str(beat.get("spoken_text") or beat.get("caption_text") or "")
            beats.append({"beat_id":str(beat.get("beat_id") or f"s{i}b{j}"),"spoken_text":spoken,
                "caption_text":str(beat.get("caption_text") or spoken),"board_action":beat.get("board_action") or {"type":"text","text":spoken}})
        normalized.append({**step,"step_id":i,"heading":step.get("heading",f"Step {i+1}"),"beats":beats,
            "check_question":step.get("check_question") or step.get("checkpoint", "Does this step make sense?")})
    data["steps"]=normalized
    data.setdefault("title","Your lesson"); data.setdefault("subject","Auto-detected"); data.setdefault("summary","")
    data.setdefault("final_answer",""); data.setdefault("quiz",[])
    return data


def _python_verification_snippet(question: str) -> str | None:
    """Build a tiny deterministic verification program only when inputs are explicit."""
    nums=re.findall(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?", question)
    low=question.lower()
    if len(nums)>=2 and any(w in low for w in ("mean","average","median","standard deviation","statistics","variance")):
        values=", ".join(nums[:30])
        if "median" in low:
            return f"import statistics\nvalues=[{values}]\nresult=statistics.median(values)"
        if "standard deviation" in low or "standard deviation" in low:
            return f"import statistics\nvalues=[{values}]\nresult=statistics.pstdev(values)"
        if "variance" in low:
            return f"import statistics\nvalues=[{values}]\nresult=statistics.pvariance(values)"
        return f"import statistics\nvalues=[{values}]\nresult=statistics.mean(values)"
    if len(nums)>=2 and ("speed" in low and ("distance" in low or "time" in low)):
        a,b=map(float,nums[:2]); return f"result={a!r}/{b!r}"
    if len(nums)>=2 and ("force" in low or "newton" in low) and ("mass" in low or "acceleration" in low):
        a,b=map(float,nums[:2]); return f"result={a!r}*{b!r}"
    # If the student explicitly supplied a Python code fence, execute only that snippet.
    match=re.search(r"```(?:python)?\s*(.*?)```",question,re.I|re.S)
    if match: return match.group(1).strip()
    return None


async def ask_openrouter(question: str, image_data_url: str | None = None, language: str = "en",
                         step_context: str = "", verification: dict | None = None,
                         graph: dict | None = None, output_mode: str = "lesson") -> dict | str:
    key=require_client()
    if output_mode == "answer":
        prompt=(f"You are a patient tutor. Answer the student's follow-up briefly in {'Tamil' if language == 'ta' else 'English'}. "
                f"Current lesson context: {step_context or 'No additional context'}. Do not restart the lesson. "
                f"Student question: {question}")
    else:
        prompt=("Teach the student's question in clear beginner-friendly language. Auto-detect its subject. "
            f"Respond in {'Tamil' if language == 'ta' else 'English'}. Current lesson context: {step_context or 'New lesson'}. "
            "Return ONLY JSON: {title,subject,summary,steps:[{heading,explanation,beats:[{beat_id,spoken_text,caption_text,board_action:{type,text,latex,graph,mermaid}},...],check_question}],final_answer,quiz,verification_code}. "
            "For a numerical/statistics/physics/programming task, optionally provide a short verification_code Python snippet that stores its computed answer in a variable named result. "
            "Use only math, statistics, numpy, scipy, pandas or sympy; do not use files, processes or networking. The server will run it in a restricted subprocess. "
            "Each step needs 1-3 short beats. Include spoken words, not symbols alone. Avoid claiming verification unless a tool verified it. "
            f"Question: {question}")
    if verification:
        prompt += "\nDeterministic SymPy verification (must preserve exact final_answer): " + json.dumps(verification,ensure_ascii=False)
    if graph:
        prompt += "\nVerified graph data (preserve expressions, labels, lines and intersection): " + json.dumps(graph,ensure_ascii=False)
    content: Any = prompt
    if image_data_url: content=[{"type":"text","text":prompt},{"type":"image_url","image_url":{"url":image_data_url}}]
    async with httpx.AsyncClient(timeout=httpx.Timeout(35.0,connect=10.0)) as client:
        last_error=None
        for attempt in range(2):
            try:
                response=await client.post("https://openrouter.ai/api/v1/chat/completions",
                    headers={"Authorization":f"Bearer {key}","Content-Type":"application/json","HTTP-Referer":"http://localhost:8000","X-Title":"Free AI Tutor"},
                    json={"model":OPENROUTER_MODEL,"messages":[{"role":"user","content":content}],**({"response_format":{"type":"json_object"}} if attempt==0 else {})})
                response.raise_for_status()
                raw=response.json()["choices"][0]["message"]["content"]
                return str(raw).strip() if output_mode == "answer" else parse_json_content(raw)
            except Exception as exc:
                last_error=exc
                if attempt==0: await asyncio.sleep(.4)
    raise RuntimeError(f"OpenRouter response unavailable: {last_error}")


def create_fallback(question: str, language: str) -> dict:
    lesson=verified_lesson(question, language)
    if lesson: return lesson
    return {"title":"Let's work through your question","subject":"Auto-detected","summary":"A guided explanation of your question.",
        "verified_by":None,"steps":[{"heading":"Understand the question","explanation":"Let's identify what is given and what we need to find.",
        "beats":[{"beat_id":"intro","spoken_text":"First, let's understand what the question is asking.","caption_text":"Identify the given information and the goal.","board_action":{"type":"text","text":"Given information → Goal"}}],
        "check_question":"What are we trying to find?"}],"final_answer":"Let's solve it step by step.","quiz":[]}


async def create_lesson(question: str, language: str="en", image_data_url: str | None=None) -> dict:
    verified=create_fallback(question,language)
    sympy_result=verify_symbolic(question)
    sympy_graph=graph_intersection(question,sympy_result) if sympy_result and "lhs" in sympy_result else None
    python_result=None
    snippet=_python_verification_snippet(question)
    if snippet:
        try:
            candidate=run_sandboxed_python(snippet)
            if candidate.get("ok") and str(candidate.get("result", "")).strip():
                python_result=candidate
        except Exception:
            python_result=None
    try:
        context=""
        generated=await ask_openrouter(question,image_data_url,language,context,sympy_result,sympy_graph)
        if not python_result and isinstance(generated.get("verification_code"),str) and generated["verification_code"].strip():
            try:
                candidate=run_sandboxed_python(generated["verification_code"])
                if candidate.get("ok") and str(candidate.get("result", "")).strip(): python_result=candidate
            except Exception: python_result=None
        lesson=normalize_lesson(generated,language)
        lesson.pop("verification_code",None)
        if sympy_result:
            lesson["verified_by"]="SymPy"
            lesson["verification"]=sympy_result
            lesson["final_answer"]=verified.get("final_answer",lesson.get("final_answer",""))
            if sympy_graph:
                lesson["graph"]=sympy_graph
                # Preserve graph data in an explicit graph board beat if the model omitted it.
                graph_steps=[st for st in lesson["steps"] if st.get("board_type")=="graph" or any(b.get("board_action",{}).get("type")=="graph" for b in st["beats"])]
                if graph_steps:
                    for st in graph_steps:
                        st["graph"]=sympy_graph
                        for beat in st["beats"]:
                            if beat.get("board_action",{}).get("type")=="graph": beat["board_action"]={"type":"graph",**sympy_graph}
                else:
                    points=sympy_graph.get("intersections",[])
                    point_text="; ".join("("+", ".join(point)+")" for point in points) if points else "no real intersection"
                    graph_beat={"beat_id":"verified-graph","spoken_text":"The verified graph shows "+point_text,
                        "caption_text":"Intersections: "+point_text,"board_action":{"type":"graph",**sympy_graph}}
                    lesson["steps"].append({"step_id":len(lesson["steps"]),"heading":"Verified graph intersection","explanation":graph_beat["spoken_text"],"beats":[graph_beat],"check_question":"What is the intersection point?"})
        elif python_result:
            lesson["verified_by"]="Python"
            lesson["python_verification"]=python_result
            result_text=str(python_result.get("result", "")).strip()
            if result_text:
                lesson["final_answer"]=result_text
                spoken=f"I checked this result using Python. The computed result is {result_text}."
                lesson["steps"].append({"step_id":len(lesson["steps"]),"heading":"Verify the result with Python",
                    "explanation":spoken,"beats":[{"beat_id":"python-verified","spoken_text":spoken,"caption_text":f"Python result: {result_text}","board_action":{"type":"text","text":f"Verified result: {result_text}"}}],
                    "check_question":"Would you like to try a similar calculation?"})
        return lesson
    except Exception:
        fallback=normalize_lesson(verified,language)
        if python_result and not sympy_result:
            fallback["verified_by"]="Python"; fallback["python_verification"]=python_result
            result_text=str(python_result.get("result", "")).strip()
            if result_text:
                fallback["final_answer"]=result_text
                spoken=f"I checked this result using Python. The computed result is {result_text}."
                fallback["steps"].append({"step_id":len(fallback["steps"]),"heading":"Verify the result with Python","explanation":spoken,
                    "beats":[{"beat_id":"python-verified","spoken_text":spoken,"caption_text":f"Python result: {result_text}","board_action":{"type":"text","text":f"Verified result: {result_text}"}}],
                    "check_question":"Would you like to try a similar calculation?"})
        return fallback


@app.get("/api/health")
def health():
    return {"ok":True,"api_key_configured":bool(OPENROUTER_API_KEY),"model":OPENROUTER_MODEL}

@app.post("/api/lesson")
async def lesson(request: LessonRequest):
    return await create_lesson(request.question, request.language)

@app.post("/api/ocr")
async def recognize_image(file: UploadFile=File(...)):
    if file.content_type not in {"image/png","image/jpeg","image/webp"}: raise HTTPException(415,"Upload PNG, JPEG, or WEBP.")
    payload=await file.read()
    if len(payload)>MAX_UPLOAD_MB*1024*1024: raise HTTPException(413,f"Image exceeds {MAX_UPLOAD_MB} MB.")
    try:
        key=require_client(); data_url=f"data:{file.content_type};base64,"+base64.b64encode(payload).decode("ascii")
        async with httpx.AsyncClient(timeout=35) as client:
            response=await client.post("https://openrouter.ai/api/v1/chat/completions",headers={"Authorization":f"Bearer {key}"},
                json={"model":OPENROUTER_MODEL,"messages":[{"role":"user","content":[{"type":"text","text":"Transcribe the question in this image exactly. Return only the recognized question text, no explanation."},{"type":"image_url","image_url":{"url":data_url}}]}]})
            response.raise_for_status(); text=response.json()["choices"][0]["message"]["content"]
            return {"question":str(text).strip()}
    except Exception as exc: raise HTTPException(502,f"Photo OCR failed: {exc}") from exc

@app.post("/api/lesson/image")
async def lesson_from_image(file: UploadFile=File(...), language: str=Form("en")):
    if file.content_type not in {"image/png","image/jpeg","image/webp"}: raise HTTPException(415,"Upload PNG, JPEG, or WEBP.")
    payload=await file.read()
    if len(payload)>MAX_UPLOAD_MB*1024*1024: raise HTTPException(413,f"Image exceeds {MAX_UPLOAD_MB} MB.")
    data_url=f"data:{file.content_type};base64,"+base64.b64encode(payload).decode("ascii")
    return await create_lesson("Read the uploaded question and solve it.",language,data_url)

@app.post("/api/verify/python")
def verify_python(payload: dict):
    try: return run_sandboxed_python(str(payload.get("code", "")))
    except Exception as exc: raise HTTPException(400,str(exc))

def _active_step(lesson_data: dict | None, state: LessonPosition) -> dict:
    if not lesson_data or not lesson_data.get("steps"): return {}
    return lesson_data["steps"][min(state.step_idx,len(lesson_data["steps"])-1)]


def _dynamic_helper(lesson_data: dict | None, state: LessonPosition, similar: bool=False) -> dict | None:
    step=_active_step(lesson_data,state)
    if not step: return None
    if similar:
        verification=(lesson_data or {}).get("verification",{})
        if "lhs" in verification and "rhs" in verification:
            try:
                symbol=sp.Symbol("x")
                lhs=sp.sympify(verification["lhs"]); rhs=sp.sympify(verification["rhs"])
                poly=sp.Poly(sp.expand(lhs-rhs),symbol)
                if poly.degree()==1:
                    a=poly.coeff_monomial(symbol); b=sp.simplify(poly.eval(0))
                    if a != 0:
                        target=sp.simplify(-b/a+1); new_lhs=sp.expand(a*symbol+b); new_rhs=sp.simplify(b+a*target)
                        return {"type":"equation","latex":sp.latex(new_lhs)+" = "+sp.latex(new_rhs),"text":f"{sp.sstr(new_lhs)} = {sp.sstr(new_rhs)}"}
                elif poly.degree()==2:
                    a,b,c=poly.all_coeffs(); similar=sp.expand(a*symbol**2+b*symbol+c+1)
                    return {"type":"equation","latex":sp.latex(similar)+" = 0","text":f"{sp.sstr(similar)} = 0"}
            except Exception: pass
    beats=step.get("beats") or []
    if beats:
        action=beats[-1].get("board_action")
        if action: return action
    if step.get("equation"):
        return {"type":"equation","latex":step["equation"]}
    return {"type":"text","text":step.get("explanation",step.get("heading","Review this step"))}


async def answer_student_question(question: str, lesson_data: dict | None, state: LessonPosition,
                                  step_context: str = "") -> str:
    step=_active_step(lesson_data,state)
    context=step_context or (step.get("explanation") or step.get("heading") or "")
    code_match=re.search(r"```(?:python)?\s*(.*?)```",question,re.I|re.S)
    if code_match:
        try:
            checked=run_sandboxed_python(code_match.group(1).strip())
            if checked.get("ok") and str(checked.get("result", "")).strip():
                return (f"Python சரிபார்ப்பு முடிவு: {checked['result']}" if state.language=="ta" else f"I ran the code in the restricted Python verifier. The result is {checked['result']}.")
        except Exception as exc:
            return (f"Python சரிபார்ப்பில் பிழை: {exc}" if state.language=="ta" else f"The restricted Python check found an issue: {exc}")
    math_check=verify_symbolic(question)
    if math_check and math_check.get("solutions"):
        return (f"SymPy சரிபார்த்த தீர்வு: {', '.join(math_check['solutions'])}" if state.language=="ta" else f"SymPy verifies the solution as {', '.join(math_check['solutions'])}.")
    if re.search(r"why.*subtract|subtract.*why",question,re.I) and state.language=="en":
        return "We subtract the same amount from both sides to keep the equation balanced. It removes the constant term from the side containing x, so we can isolate the variable."
    if re.search(r"why.*subtract|subtract.*why",question,re.I) and state.language=="ta":
        return "சமன்பாட்டின் சமநிலையைப் பாதுகாக்க இரு பக்கங்களிலும் ஒரே எண்ணைக் கழிக்கிறோம். இதனால் மாறிலி உறுப்பை நீக்கி x-ஐ தனியாக்க முடியும்."
    if OPENROUTER_API_KEY:
        try:
            answer=await ask_openrouter(question,language=state.language,step_context=f"{(lesson_data or {}).get('title','lesson')}; step {state.step_idx+1}: {context}",output_mode="answer")
            return str(answer).strip()
        except Exception: pass
    return ("இந்த படியை சிறிய பகுதிகளாகப் பார்ப்போம். எந்த பகுதி புரியவில்லை?" if state.language=="ta" else "Let's break this step into smaller parts. Which part would you like me to explain first?")


def _check_answer_is_understood(answer: str, step: dict, lesson_data: dict | None) -> bool:
    low=answer.lower().strip()
    if not low or any(w in low for w in ("don't know","dont know","not sure","confused","i'm lost","புரியவில்லை","தெரியாது")):
        return False
    q=(step.get("check_question") or "").lower()
    if "unknown variable" in q or "unknown" in q:
        return "x" in low or "எக்ஸ்" in low
    if "highest power" in q:
        return "2" in low or "squared" in low or "இரண்டு" in low
    if "how many solutions" in q:
        expected=len((lesson_data or {}).get("verification",{}).get("solutions",[]))
        return str(expected) in low or (expected==2 and "two" in low) or (expected==1 and "one" in low)
    if "subtract" in q or "balance" in q:
        return any(w in low for w in ("both sides","balance","equal","same amount","six","6","இரு பக்க","சமநிலை"))
    if "operation" in q or "isolate" in q:
        return any(w in low for w in ("divide","division","வகு"))
    verification=(lesson_data or {}).get("verification",{})
    if "value of x" in q and verification.get("solutions"):
        return any(v in re.sub(r"\s+","",low) for v in verification["solutions"])
    return len(low.split())>=2


@app.websocket("/ws/lesson/{session_id}")
async def lesson_socket(ws: WebSocket, session_id: str):
    await ws.accept()
    state=SESSIONS.setdefault(session_id,LessonPosition())
    lesson_data=LESSONS.get(session_id)
    async def send_beat():
        if not lesson_data: await ws.send_json({"type":"error","message":"Prepare a lesson first."}); return
        steps=lesson_data["steps"]
        if state.step_idx>=len(steps): await ws.send_json({"type":"complete"}); return
        beats=steps[state.step_idx]["beats"]
        if state.beat_idx>=len(beats): state.step_idx+=1; state.beat_idx=0; return await send_beat()
        beat=beats[state.beat_idx]
        state.mode="speaking"
        await ws.send_json({"type":"beat","step_idx":state.step_idx,"beat_idx":state.beat_idx,"beat":beat,"state":state.snapshot()})
        # Audio sent as separate binary websocket frame, preserving beat ordering.
        try:
            voice="ta-IN-PallaviNeural" if state.language=="ta" else "en-US-AriaNeural"
            communicator=edge_tts.Communicate(beat["spoken_text"],voice,rate=f"{int((state.speed-1)*100):+d}%")
            sent=False
            async for chunk in communicator.stream():
                if chunk["type"]=="audio":
                    await ws.send_bytes(chunk["data"]); sent=True
            if sent: await ws.send_json({"type":"tts_end","step_idx":state.step_idx,"beat_idx":state.beat_idx})
        except Exception:
            await ws.send_json({"type":"tts_fallback","text":beat["spoken_text"],"step_idx":state.step_idx,"beat_idx":state.beat_idx})
    try:
        await ws.send_json({"type":"state","state":state.snapshot()})
        while True:
            msg=await ws.receive_json(); action=msg.get("action")
            if action=="load":
                LESSONS[session_id]=normalize_lesson(msg["lesson"],msg.get("language","en")); lesson_data=LESSONS[session_id]
                state.language=msg.get("language","en"); state.step_idx=0;state.beat_idx=0;state.mode="reading"
                await ws.send_json({"type":"loaded","steps":len(lesson_data["steps"]),"state":state.snapshot()})
            elif action in {"play","continue"}:
                if msg.get("language"): state.language=msg["language"]
                if msg.get("speed"): state.speed=max(.75,min(1.5,float(msg["speed"])))
                state.mode="reading";state.interrupted=False;await send_beat()
            elif action=="set_speed":
                state.speed=max(.75,min(1.5,float(msg.get("speed",state.speed))))
                await ws.send_json({"type":"speed","speed":state.speed})
            elif action=="beat_done":
                state.beat_idx+=1
                if lesson_data and state.step_idx<len(lesson_data["steps"]):
                    if state.beat_idx>=len(lesson_data["steps"][state.step_idx]["beats"]):
                        await ws.send_json({"type":"check","question":lesson_data["steps"][state.step_idx].get("check_question","Does this make sense?"),"step_idx":state.step_idx})
                    else: await send_beat()
            elif action=="next_step": state.step_idx+=1;state.beat_idx=0;await send_beat()
            elif action in {"interrupt","speech","hold_to_talk"}:
                state.interrupt(); await ws.send_json({"type":"paused","state":state.snapshot()})
                question=str(msg.get("text", ""))
                if question:
                    state.chat_history.append({"role":"student","text":question})
                    if re.search(r"\bcontinue\b",question,re.I):
                        await ws.send_json({"type":"resume_ready","state":state.snapshot()}); continue
                    if re.search(r"similar example",question,re.I):
                        helper=_dynamic_helper(lesson_data,state,similar=True)
                        example=(helper or {}).get("text", "")
                        spoken_example=example.replace("*", " times ").replace("=", " equals ").replace(" + ", " plus ").replace(" - ", " minus ")
                        answer=(f"இதே போன்ற எடுத்துக்காட்டு: {spoken_example}. இதே முறையைப் பயன்படுத்திப் பாருங்கள்." if state.language=="ta" else f"Here is a similar example: {spoken_example}. Try the same solving steps.")
                    else:
                        step=_active_step(lesson_data,state)
                        answer=await answer_student_question(question,lesson_data,state,step.get("explanation", ""))
                        helper=_dynamic_helper(lesson_data,state) if re.search(r"lost|confus|don't understand|not understand|wrong",question,re.I) else None
                    await ws.send_json({"type":"answer","text":answer,"spoken_text":answer,"is_helper":bool(helper),"helper_visual":helper,"follow_up":"Does that make sense?","state":state.snapshot()})
                    state.chat_history.append({"role":"teacher","text":answer})
                    if re.search(r"lost|confus|don't understand|not understand|wrong",question,re.I):
                        step=_active_step(lesson_data,state); helper_action=_dynamic_helper(lesson_data,state)
                        simpler=(step.get("explanation") or step.get("heading") or "Let's review this step.")
                        await ws.send_json({"type":"reexplain","step_idx":state.step_idx,"beats":[{"beat_id":"simpler-"+str(state.step_idx),"spoken_text":simpler,"caption_text":step.get("heading",simpler),"board_action":helper_action or {"type":"text","text":simpler}}]})
            elif action=="set_position":
                state.step_idx=max(0,int(msg.get("step_idx",state.step_idx)));state.beat_idx=max(0,int(msg.get("beat_idx",state.beat_idx)))
                await ws.send_json({"type":"position","state":state.snapshot()})
            elif action in {"check_answer","check_response"}:
                step=_active_step(lesson_data,state)
                correct=bool(msg.get("correct")) if action=="check_answer" else _check_answer_is_understood(str(msg.get("text","")),step,lesson_data)
                await ws.send_json({"type":"check_feedback","correct":correct,"text":"Great, let's continue." if correct else "No problem. Let's explain it more simply."})
                if correct:
                    state.step_idx += 1; state.beat_idx = 0
                    await send_beat()
                else:
                    helper_action=_dynamic_helper(lesson_data,state)
                    explanation=step.get("explanation") or step.get("heading") or "Let's review this step."
                    await ws.send_json({"type":"reexplain","step_idx":state.step_idx,"beats":[{"beat_id":"check-help-"+str(state.step_idx),"spoken_text":explanation,"caption_text":step.get("heading",explanation),"board_action":helper_action or {"type":"text","text":explanation}}]})
    except WebSocketDisconnect:
        pass

@app.websocket("/ws/tts")
async def tts_socket(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            msg=await ws.receive_json(); text=str(msg.get("text", ""))[:3000]
            voice="ta-IN-PallaviNeural" if msg.get("language")=="ta" else "en-US-AriaNeural"
            try:
                comm=edge_tts.Communicate(text,voice,rate=f"{int((float(msg.get('speed',1))-1)*100):+d}%")
                async for chunk in comm.stream():
                    if chunk["type"]=="audio": await ws.send_bytes(chunk["data"])
                await ws.send_json({"type":"done"})
            except Exception as exc: await ws.send_json({"type":"fallback","text":text,"reason":str(exc)})
    except WebSocketDisconnect: pass

app.mount("/static",StaticFiles(directory=FRONTEND),name="static")
@app.get("/")
def home(): return FileResponse(FRONTEND/"index.html")
