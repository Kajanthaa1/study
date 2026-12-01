"""Deterministic lesson verification and tightly restricted Python execution."""
from __future__ import annotations
import ast
import json
import math
import os
import re
import subprocess
import sys
import tempfile
try:
    import resource
except ImportError:
    resource = None
from dataclasses import dataclass
from typing import Any

import sympy as sp

x, y = sp.symbols("x y")
_ALLOWED_CHARS = re.compile(r"^[0-9a-zA-Z_+\-*/().=^ ,\t]+$")


def _equation_from_question(question: str) -> tuple[sp.Expr, sp.Expr] | None:
    # Select an equation-like span, allowing natural-language text around it.
    text = question.replace("²", "^2").replace("−", "-").replace("×", "*")
    candidates = re.findall(r"[0-9xX+\-*/().=^ ]{3,}", text)
    for raw in sorted(candidates, key=len, reverse=True):
        raw = raw.strip().strip(".,;:")
        if "=" not in raw or not _ALLOWED_CHARS.fullmatch(raw):
            continue
        left, right = raw.split("=", 1)
        if not left.strip() or not right.strip():
            continue
        try:
            local = {"x": x, "y": y}
            # Explicit multiplication makes common student notation parse.
            left = re.sub(r"(?<=\d)(?=[xy])", "*", left, flags=re.I)
            left = re.sub(r"(?<=[xy])(?=\d)", "*", left, flags=re.I)
            right = re.sub(r"(?<=\d)(?=[xy])", "*", right, flags=re.I)
            right = re.sub(r"(?<=[xy])(?=\d)", "*", right, flags=re.I)
            left = re.sub(r"(?<=[0-9xy)])(?=\()", "*", left, flags=re.I)
            left = re.sub(r"(?<=\))(?=[0-9xy])", "*", left, flags=re.I)
            right = re.sub(r"(?<=[0-9xy)])(?=\()", "*", right, flags=re.I)
            right = re.sub(r"(?<=\))(?=[0-9xy])", "*", right, flags=re.I)
            lhs, rhs = sp.sympify(left.lower().replace("^", "**"), locals=local), sp.sympify(right.lower().replace("^", "**"), locals=local)
            if (lhs.free_symbols | rhs.free_symbols) <= {x}:
                return lhs, rhs
        except Exception:
            continue
    return None


def solve_equation(question: str) -> dict[str, Any] | None:
    pair = _equation_from_question(question)
    if not pair:
        return None
    lhs, rhs = pair
    expr = sp.expand(lhs-rhs)
    try:
        roots = sp.solve(sp.Eq(lhs, rhs), x)
        return {"verified_by": "SymPy", "equation": f"{sp.sstr(lhs)} = {sp.sstr(rhs)}",
                "expression": sp.sstr(expr), "solutions": [sp.sstr(v) for v in roots],
                "exact": [sp.sstr(v) for v in roots], "lhs": sp.sstr(lhs), "rhs": sp.sstr(rhs)}
    except Exception:
        return None


def try_solve_equation(question: str) -> str | None:
    result = solve_equation(question)
    if not result:
        return None
    return f"SymPy verified: {result['equation']}; solutions: {', '.join(result['solutions'])}"


def verify_symbolic(question: str) -> dict[str, Any] | None:
    """Verify an equation, derivative, or indefinite integral with exact SymPy output."""
    equation = solve_equation(question)
    if equation:
        return equation
    text = question.replace("²", "^2").replace("−", "-").replace("×", "*")
    derivative = bool(re.search(r"differentiat|derivative|differentiate", text, re.I))
    integral = bool(re.search(r"integrat|integral", text, re.I))
    if not (derivative or integral):
        return None
    match = re.search(r"(?:of|differentiate|integrate|find|calculate)\s+([0-9xX+\-*/().^ ]+)", text, re.I)
    if not match:
        match = re.search(r"([0-9xX+\-*/().^ ]{3,})", text)
    if not match:
        return None
    source = match.group(1).strip().strip(".,;:")
    if not _ALLOWED_CHARS.fullmatch(source):
        return None
    source = re.sub(r"(?<=\d)(?=[xX])", "*", source)
    try:
        expression = sp.sympify(source.replace("^", "**"), locals={"x":x})
        if expression.free_symbols - {x}:
            return None
        operation = "derivative" if derivative else "integral"
        exact = sp.diff(expression,x) if derivative else sp.integrate(expression,x)
        return {"verified_by":"SymPy","operation":operation,"input":sp.sstr(expression),"result":sp.sstr(exact)}
    except Exception:
        return None


def graph_intersection(question: str, solved: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not re.search(r"graph|plot|intersection|intersect", question, re.I):
        return None
    solved = solved or solve_equation(question)
    if not solved or "lhs" not in solved or "rhs" not in solved:
        return None
    lhs, rhs = sp.sympify(solved["lhs"]), sp.sympify(solved["rhs"])
    roots = sp.solve(sp.Eq(lhs, rhs), x)
    real_roots=[root for root in roots if root.is_real is True]
    intersections=[[sp.sstr(root),sp.sstr(sp.simplify(lhs.subs(x,root)))] for root in real_roots]
    lines=[]
    for expression in (lhs, rhs):
        try:
            poly=sp.Poly(expression,x)
            lines.append({"coefficients":[float(c) for c in poly.all_coeffs()]})
        except Exception:
            lines.append({"coefficients":[0.0,float(expression.subs(x,0))]})
    return {"expressions": [f"{sp.sstr(lhs)}", f"{sp.sstr(rhs)}"], "lines":lines,
            "labels": [f"y = {sp.sstr(lhs)}", f"y = {sp.sstr(rhs)}"],
            "intersections":intersections,"intersection":intersections[0] if intersections else None}


class SafePythonValidator(ast.NodeVisitor):
    """Conservative syntax allowlist; no filesystem, process, or network access."""
    ALLOWED_NODES = (ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.Name, ast.Load, ast.Store,
        ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.BinOp, ast.UnaryOp, ast.BoolOp,
        ast.Compare, ast.IfExp, ast.Call, ast.keyword, ast.Subscript, ast.Slice, ast.For,
        ast.comprehension, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp,
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd,
        ast.Not, ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
        ast.In, ast.NotIn, ast.Import, ast.alias, ast.Return, ast.FunctionDef, ast.arguments,
        ast.arg, ast.If, ast.While, ast.Pass, ast.Break, ast.Continue, ast.Attribute, ast.ImportFrom)
    MODULES = {"math", "statistics", "numpy", "scipy", "pandas", "sympy"}
    def generic_visit(self, node):
        if not isinstance(node, self.ALLOWED_NODES):
            raise ValueError(f"Python syntax is not allowed: {type(node).__name__}")
        super().generic_visit(node)
    def visit_Import(self, node):
        for alias in node.names:
            if alias.name.split('.')[0] not in self.MODULES:
                raise ValueError(f"Import is not allowed: {alias.name}")
    def visit_ImportFrom(self, node):
        if not node.module or node.module.split('.')[0] not in self.MODULES or node.level:
            raise ValueError("Import is not allowed")
    def visit_Name(self, node):
        if node.id.startswith("__") or node.id in {"open", "eval", "exec", "compile", "globals", "locals", "getattr", "setattr", "delattr", "input", "breakpoint"}:
            raise ValueError(f"Name is not allowed: {node.id}")
    def visit_Attribute(self, node):
        blocked={"open","load","save","savez","savez_compressed","savetxt","fromfile","tofile","memmap",
            "loadtxt","genfromtxt","read","write","read_csv","read_json","read_pickle","read_html","read_xml",
            "read_parquet","read_feather","read_excel","read_sql","read_hdf","read_table","read_fwf",
            "to_csv","to_pickle","to_excel","to_hdf","to_sql","to_parquet","to_json","to_feather",
            "loadmat","savemat","mmread","mmwrite","open_memmap","urlopen","urlretrieve","download",
            "upload","request","get","post","connect","socket","DataSource","get_handle"}
        blocked_prefixes=("read_","to_","open_","load_","save_","url","download","upload","get_","post_")
        if node.attr.startswith("_") or node.attr in blocked or node.attr.startswith(blocked_prefixes):
            raise ValueError("File/network-related attributes are not allowed")
        self.generic_visit(node)


def run_sandboxed_python(source: str, timeout: float = 3.0) -> dict[str, Any]:
    if len(source) > 12000:
        raise ValueError("Code is too long")
    tree = ast.parse(source, mode="exec")
    SafePythonValidator().visit(tree)
    wrapper = r'''import json, sys, importlib

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name.split(".")[0] not in {"math", "statistics", "numpy", "scipy", "pandas", "sympy"}:
        raise ImportError("Import blocked")
    return importlib.import_module(name)

safe_builtins = {"__import__": safe_import, "abs":abs, "all":all, "any":any,
    "bool":bool, "dict":dict, "enumerate":enumerate, "float":float, "int":int,
    "len":len, "list":list, "max":max, "min":min, "print":print, "range":range,
    "round":round, "set":set, "sorted":sorted, "str":str, "sum":sum, "tuple":tuple, "zip":zip}
ns = {"__builtins__": safe_builtins}
try:
    exec(compile(sys.stdin.read(), "<student>", "exec"), ns, ns)
    print(json.dumps({"ok":True,"result":str(ns.get("result", ""))}))
except Exception as e:
    print(json.dumps({"ok":False,"error":str(e)}))
'''
    # -I ignores user site and PYTHONPATH; execution is bounded by timeout.
    def limits():
        if resource is None: return
        resource.setrlimit(resource.RLIMIT_CPU, (max(2, int(timeout)+2), max(3, int(timeout)+3)))
        resource.setrlimit(resource.RLIMIT_AS, (768*1024*1024, 768*1024*1024))
        resource.setrlimit(resource.RLIMIT_FSIZE, (8*1024*1024, 8*1024*1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    try:
        proc = subprocess.run([sys.executable, "-I", "-c", wrapper], input=source, text=True,
            capture_output=True, timeout=timeout, env={"PATH": os.environ.get("PATH", "")},
            preexec_fn=limits if os.name == "posix" else None)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Student code exceeded the 3-second limit") from exc
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"ok": False, "error": proc.stderr[-1000:] or "Sandbox execution failed"}
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _beat(text: str, caption: str | None = None, action: dict | None = None) -> dict:
    return {"beat_id": "b" + str(abs(hash(text)) % 10**9), "spoken_text": text,
            "caption_text": caption or text, "board_action": action or {"type": "text", "text": caption or text}}


_TA_NUM_WORDS = {0:"பூஜ்ஜியம்",1:"ஒன்று",2:"இரண்டு",3:"மூன்று",4:"நான்கு",5:"ஐந்து",6:"ஆறு",7:"ஏழு",8:"எட்டு",9:"ஒன்பது",10:"பத்து",11:"பதினொன்று",12:"பன்னிரண்டு",13:"பதின்மூன்று",14:"பதினான்கு",15:"பதினைந்து",16:"பதினாறு",17:"பதினேழு",18:"பதினெட்டு",19:"பத்தொன்பது",20:"இருபது",-1:"கழித்தல் ஒன்று",-2:"கழித்தல் இரண்டு",-3:"கழித்தல் மூன்று",-4:"கழித்தல் நான்கு",-5:"கழித்தல் ஐந்து",-6:"கழித்தல் ஆறு",-7:"கழித்தல் ஏழு",-8:"கழித்தல் எட்டு",-9:"கழித்தல் ஒன்பது",-10:"கழித்தல் பத்து"}
_NUM_WORDS = {0:"zero",1:"one",2:"two",3:"three",4:"four",5:"five",6:"six",7:"seven",8:"eight",9:"nine",
              10:"ten",11:"eleven",12:"twelve",13:"thirteen",14:"fourteen",15:"fifteen",16:"sixteen",
              17:"seventeen",18:"eighteen",19:"nineteen",20:"twenty",-1:"negative one",-2:"negative two",
              -3:"negative three",-4:"negative four",-5:"negative five",-6:"negative six",-7:"negative seven",
              -8:"negative eight",-9:"negative nine",-10:"negative ten"}


def _spoken_expr(expr: sp.Expr, language: str = "en") -> str:
    expr=sp.sympify(expr)
    if expr == x: return "எக்ஸ்" if language == "ta" else "x"
    if expr.is_Integer:
        n=int(expr)
        if language == "ta": return _TA_NUM_WORDS.get(n,str(n))
        if n in _NUM_WORDS: return _NUM_WORDS[n]
        if 21 <= n < 100:
            tens,ones=divmod(n,10); names={2:"twenty",3:"thirty",4:"forty",5:"fifty",6:"sixty",7:"seventy",8:"eighty",9:"ninety"}
            return names[tens]+(" "+_NUM_WORDS[ones] if ones else "")
        if -99 < n < -20: return "negative "+_spoken_expr(-n,language)
        return str(n)
    if expr.is_Rational and not expr.is_Integer:
        if language == "ta": return f"{_spoken_expr(sp.numer(expr),language)} வகுத்தல் {_spoken_expr(sp.denom(expr),language)}"
        return f"{_spoken_expr(sp.numer(expr),language)} over {_spoken_expr(sp.denom(expr),language)}"
    if expr.is_Symbol: return str(expr)
    if expr.is_Add:
        if language == "ta":
            out=[]
            for i,t in enumerate(expr.as_ordered_terms()):
                neg=t.could_extract_minus_sign(); spoken=_spoken_expr(-t if neg else t,language)
                out.append(("கழித்தல் " if neg else "")+spoken if i==0 else (" கழித்தல் " if neg else " கூட்டல் ")+spoken)
            return "".join(out)
        out=[]
        for i,t in enumerate(expr.as_ordered_terms()):
            neg=t.could_extract_minus_sign(); v=_spoken_expr(-t if neg else t,language)
            out.append(("minus " if neg else "")+v if i==0 else (" minus " if neg else " plus ")+v)
        return "".join(out)
    if expr.is_Mul:
        if language == "ta": return " மடங்கு ".join(_spoken_expr(f,language) for f in expr.as_ordered_factors())
        coeff,rest=expr.as_coeff_Mul()
        if coeff == -1: return "negative "+_spoken_expr(rest,language)
        return " times ".join(_spoken_expr(f,language) for f in expr.as_ordered_factors())
    if expr.is_Pow:
        base,power=expr.as_base_exp()
        if power==sp.Rational(1,2): return ("வர்க்கமூலம் " if language=="ta" else "square root of ")+_spoken_expr(base,language)
        if power==sp.Rational(1,3): return ("கனமூலம் " if language=="ta" else "cube root of ")+_spoken_expr(base,language)
        if power==2: return _spoken_expr(base,language)+(" வர்க்கம்" if language=="ta" else " squared")
        if power==3: return _spoken_expr(base,language)+(" கனசதுரம்" if language=="ta" else " cubed")
        return _spoken_expr(base,language)+" to the power of "+_spoken_expr(power,language)
    return sp.sstr(expr).replace("**"," to the power of ")


def _eq_beat(lhs: sp.Expr, rhs: sp.Expr, language: str, intro: str = "") -> dict:
    if language == "ta":
        has_tamil=any("\u0b80" <= ch <= "\u0bff" for ch in intro)
        intro_text=intro if has_tamil else ("கொடுக்கப்பட்ட சமன்பாட்டை எளிமைப்படுத்துவோம்." if intro else "")
        spoken=(intro_text+" " if intro_text else "")+_spoken_expr(lhs,language)+" சமம் "+_spoken_expr(rhs,language)+"."
    else:
        spoken=(intro+" " if intro else "")+_spoken_expr(lhs,language)+" equals "+_spoken_expr(rhs,language)+"."
    return _beat(spoken,f"{sp.sstr(lhs)} = {sp.sstr(rhs)}",{"type":"equation","latex":sp.latex(lhs)+" = "+sp.latex(rhs)})


def _linear_steps(lhs: sp.Expr, rhs: sp.Expr, language: str) -> tuple[list[dict],str]:
    lhs_poly=sp.Poly(sp.expand(lhs),x); rhs_poly=sp.Poly(sp.expand(rhs),x)
    a_left=sp.simplify(lhs_poly.coeff_monomial(x)); a_right=sp.simplify(rhs_poly.coeff_monomial(x))
    c_left=sp.simplify(lhs_poly.eval(0)); c_right=sp.simplify(rhs_poly.eval(0))
    a=sp.simplify(a_left-a_right); target=sp.simplify(c_right-c_left)
    if a==0: return [],"No unique linear solution"
    root=sp.simplify(target/a); steps=[]
    steps.append({"heading":"Start with the equation","beats":[_eq_beat(lhs,rhs,language,"Start with the given equation.")],"check_question":"What is the unknown variable?"})
    working_lhs=sp.expand(a_left*x+c_left); working_rhs=sp.expand(a_right*x+c_right)
    if a_right != 0:
        reduced_lhs=sp.expand((a_left-a_right)*x+c_left)
        action=_eq_beat(reduced_lhs,c_right,language,f"Subtract {_spoken_expr(a_right*x,language)} from both sides.")
        working_lhs=reduced_lhs
        steps.append({"heading":"Collect the variable terms","beats":[action],"check_question":"What variable term remains on the left?"})
    if c_left != 0:
        new_lhs=sp.expand(a*x); new_rhs=sp.expand(c_right-c_left)
        verb="Subtract" if c_left>0 else "Add"
        amount=abs(c_left)
        intro=(f"இரு பக்கங்களிலிருந்தும் {_spoken_expr(amount,language)} கழிக்கவும்." if c_left>0 else f"இரு பக்கங்களிலும் {_spoken_expr(amount,language)} கூட்டவும்.") if language=="ta" else (f"Subtract {_spoken_expr(amount,language)} from both sides." if c_left>0 else f"Add {_spoken_expr(amount,language)} to both sides.")
        action=_eq_beat(new_lhs,new_rhs,language,intro)
        steps.append({"heading":"Move the constant term","beats":[action],"check_question":"What is the value on the right side now?"})
    elif a_right == 0:
        action=_eq_beat(a*x,target,language,"மாறி உறுப்புகளை ஒரே பக்கத்தில் சேர்ப்போம்." if language=="ta" else "Collect the terms on each side.")
        steps.append({"heading":"Isolate the variable term","beats":[action],"check_question":"What operation will isolate x?"})
    divide_intro=(f"இரு பக்கங்களையும் {_spoken_expr(a,language)} என்ற எண்ணால் வகுக்கவும்." if language=="ta" else f"Divide both sides by {_spoken_expr(a,language)}.")
    steps.append({"heading":"Solve for x","beats":[_eq_beat(x,root,language,divide_intro)],"check_question":"What value of x satisfies the equation?"})
    return steps,f"x = {sp.sstr(root)}"

def _quadratic_steps(lhs: sp.Expr, rhs: sp.Expr, language: str) -> tuple[list[dict],str]:
    poly=sp.Poly(sp.expand(lhs-rhs),x); a,b,c=poly.all_coeffs()
    if a==0: return _linear_steps(lhs,rhs,language)
    standard=sp.expand(lhs-rhs); roots=sp.solve(sp.Eq(lhs,rhs),x); steps=[]
    steps.append({"heading":"Start with the equation","beats":[_eq_beat(lhs,rhs,language,"Start with the given equation.")],"check_question":"What is the highest power of x?"})
    steps.append({"heading":"Write in standard form","beats":[_eq_beat(standard,sp.Integer(0),language,"Move all terms to one side so the other side is zero.")],"check_question":"What are the coefficients of x squared, x and the constant?"})
    factored=sp.factor(standard)
    if factored!=standard and len(roots)==2:
        beats=[_beat("இருபடிச் சமன்பாட்டை காரணிகளாகப் பிரிப்போம்." if language=="ta" else "Factor the quadratic expression.",f"{sp.sstr(factored)} = 0",{"type":"equation","latex":sp.latex(factored)+"=0"})]
        for r in roots: beats.append(_eq_beat(x,r,language,"Set a factor equal to zero."))
        heading="Factor and solve"
    else:
        disc=sp.simplify(b**2-4*a*c)
        beats=[_beat("இருபடிச் சமன்பாட்டிற்கான quadratic formula-ஐப் பயன்படுத்துவோம்." if language=="ta" else "Use the quadratic formula.","x = (-b ± √(b² − 4ac)) / 2a",{"type":"equation","latex":r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}"}),
               _beat((f"பிரித்தறி மதிப்பு {_spoken_expr(disc,language)}." if language=="ta" else f"The discriminant is {_spoken_expr(disc,language)}."),f"Discriminant = {sp.sstr(disc)}",{"type":"equation","latex":r"b^2-4ac="+sp.latex(disc)}),
               _beat("குணகங்களைப் பதிலிட்டு எளிமைப்படுத்துவோம்." if language=="ta" else "Substitute the coefficients and simplify.","x = "+", ".join(sp.sstr(r) for r in roots),{"type":"equation","latex":r"x="+r",\quad".join(sp.latex(r) for r in roots)})]
        heading="Apply the quadratic formula"
    steps.append({"heading":heading,"beats":beats,"check_question":"How many solutions does this quadratic have?"})
    final=", ".join(f"x = {sp.sstr(r)}" for r in roots) if roots else "No real roots"
    solution_spoken=("தீர்வு மதிப்புகள் "+" மற்றும் ".join(_spoken_expr(r,language) for r in roots)+"." if language=="ta" else "The solution values are "+" and ".join(_spoken_expr(r,language) for r in roots)+".")
    steps.append({"heading":"State the solutions","beats":[_beat(solution_spoken,final,{"type":"equation","latex":r"x="+r",\quad".join(sp.latex(r) for r in roots) if roots else r"\text{No real roots}"})],"check_question":"Can you substitute one solution back into the original equation?"})
    return steps,final


def verified_lesson(question: str, language: str = "en") -> dict[str, Any] | None:
    result=verify_symbolic(question)
    if not result: return None
    if result.get("operation") in {"derivative","integral"}:
        op=result["operation"]; verb=("வகையிட" if op=="derivative" else "தொகையிட") if language=="ta" else ("differentiate" if op=="derivative" else "integrate")
        inp=sp.sympify(result["input"]); out=sp.sympify(result["result"])
        first=(f"x-ஐப் பொறுத்து {_spoken_expr(inp,language)} என்ற கோவையை {verb} வேண்டும்." if language=="ta" else f"We need to {verb} {_spoken_expr(inp,language)} with respect to x.")
        second=(f"சரியான {op} விடை {_spoken_expr(out,language)}." if language=="ta" else f"The exact {op} is {_spoken_expr(out,language)}.")
        raw=[{"heading":"Identify the expression","beats":[_beat(first,sp.sstr(inp),{"type":"equation","latex":sp.latex(inp)})],"check_question":"Which operation are we applying?"},
             {"heading":"Write the exact result","beats":[_beat(second,sp.sstr(out),{"type":"equation","latex":sp.latex(out)})],"check_question":"Would you like to try another one?"}]
        steps=[{**v,"step_id":i,"explanation":" ".join(b["spoken_text"] for b in v["beats"]),"board_type":"equation","equation":v["beats"][-1]["caption_text"],"checkpoint":v["check_question"]} for i,v in enumerate(raw)]
        return {"title":"Symbolic calculus","subject":"Mathematics","summary":"An exact calculus result verified by SymPy.","verified_by":"SymPy","verification":result,"steps":steps,"final_answer":sp.sstr(out),"quiz":[]}
    pair=_equation_from_question(question)
    if not pair: return None
    lhs,rhs=pair; degree=sp.Poly(sp.expand(lhs-rhs),x).degree()
    if degree==1: raw,final=_linear_steps(lhs,rhs,language)
    elif degree==2: raw,final=_quadratic_steps(lhs,rhs,language)
    else: return None
    steps=[{**v,"step_id":i,"explanation":" ".join(b["spoken_text"] for b in v["beats"]),"board_type":"equation","equation":v["beats"][-1]["caption_text"],"checkpoint":v["check_question"]} for i,v in enumerate(raw)]
    graph=graph_intersection(question,result)
    if graph:
        points=graph.get("intersections",[])
        if points:
            spoken_points=[f"x equals {_spoken_expr(sp.sympify(px),language)} and y equals {_spoken_expr(sp.sympify(py),language)}" for px,py in points]
            spoken="The graphs intersect at "+"; and ".join(spoken_points)+"."
            caption="Intersections: "+"; ".join(f"({px}, {py})" for px,py in points)
        else:
            spoken="The graphs do not have a real intersection."
            caption="No real intersection"
        gb=_beat(spoken,caption,{"type":"graph",**graph})
        steps.append({"step_id":len(steps),"heading":"Verify on the graph","explanation":spoken,"equation":gb["caption_text"],"board_type":"graph","graph":graph,"beats":[gb],"check_question":"What are the coordinates of the intersection?","checkpoint":"What are the coordinates of the intersection?"})
    return {"title":"Solve the equation","subject":"Mathematics","summary":"A step-by-step solution generated and verified with SymPy.","verified_by":"SymPy","verification":result,"graph":graph,"steps":steps,"final_answer":final,"quiz":[{"question":"How can you check that the solution is correct?","answer":"Substitute each solution into the original equation."}]}


@dataclass
class LessonPosition:
    mode: str = "reading"
    step_idx: int = 0
    beat_idx: int = 0
    language: str = "en"
    speed: float = 1.0
    chat_history: list = None
    interrupted: bool = False
    def __post_init__(self):
        if self.chat_history is None: self.chat_history=[]
    def interrupt(self):
        self.interrupted=True; self.mode="paused"
        return self.snapshot()
    def resume(self):
        self.interrupted=False; self.mode="reading"
        return self.snapshot()
    def snapshot(self):
        return {"mode":self.mode,"step_idx":self.step_idx,"beat_idx":self.beat_idx,
                "language":self.language,"speed":self.speed,"chat_history":self.chat_history,
                "interrupted":self.interrupted}
