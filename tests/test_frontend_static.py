from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "frontend" / "app.js"
CSS = Path(__file__).resolve().parents[1] / "frontend" / "styles.css"


def test_jsxgraph_point_options_are_not_nested_in_coordinates():
    source = APP.read_text()
    assert "board.create('point',[Number(pt[0]),Number(pt[1])],{name:" in source


def test_whiteboard_appends_persistent_blocks_and_marks_active_beat():
    source = APP.read_text()
    assert "board.append(block)" in source
    assert "active-beat" in source and "past-beat" in source
    assert "board.innerHTML=" not in source


def test_graphs_use_safe_expression_parser_and_auto_scaling():
    source = APP.read_text()
    assert "function compileMathExpression" in source
    assert "expressions.map(compileMathExpression)" in source
    assert "functiongraph" in source
    assert "eval(" not in source and "Function(" not in source


def test_canvas_is_resized_after_lesson_is_shown_and_transform_is_reset():
    source = APP.read_text()
    assert "requestAnimationFrame(sizeCanvas)" in source
    assert "ctx.setTransform(dpr,0,0,dpr,0,0)" in source
    assert "ctx.scale(" not in source


def test_hold_to_talk_interrupts_immediately_and_photo_uses_ask_box():
    source = APP.read_text()
    assert "onpointerdown=async e=>{e.preventDefault();interrupt();" in source
    assert "if(forLesson&&!$('lesson').hidden){$('askText').value=d.question" in source


def test_audio_chunks_speed_and_check_tts_are_wired():
    source = APP.read_text()
    assert "if(m.type==='beat'){\n  audioChunks=[]" in source
    assert "if(m.type==='paused'){audioChunks=[]" in source
    assert "function interrupt(text=''){audioChunks=[]" in source
    assert "audio.playbackRate=Number($('speed').value)" in source
    assert "speakServerTTS(m.question)" in source
    assert "action:'check_response'" in source


def test_canvas_overlay_has_visible_pointer_layer():
    css = CSS.read_text()
    assert "#drawLayer{z-index:3;}" in css
    assert "#drawLayer.active{pointer-events:auto" in css


def test_graph_is_initialized_after_its_container_is_attached():
    source = APP.read_text()
    assert source.index("board.append(block);if(graphToDraw)drawGraph") < source.index("function drawGraph")
