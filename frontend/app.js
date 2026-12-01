const $ = id => document.getElementById(id);
let language='en', lesson=null, sessionId=crypto.randomUUID(), ws=null;
let current={step_idx:0,beat_idx:0}, audio=null, audioUrl=null, recognition=null, micStream=null;
let audioCtx=null, analyser=null, raf=0, listening=false, drawTool='pen', pointer=null, pendingBeat=null, audioChunks=[];
let awaitingCheck=false, activeCheck='', speechSession=0;
const stateNames={reading:'Reading',thinking:'Thinking',drawing:'Drawing',speaking:'Speaking',listening:'Listening',paused:'Paused'};
function status(s){$('startStatus').textContent=s}
function setState(s){$('state').textContent=stateNames[s]||s;$('teacherState').textContent=stateNames[s]||s;$('avatar').classList.toggle('talking',s==='speaking')}
function escapeHtml(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function addChat(role,text){const el=document.createElement('div');el.className='bubble '+role;el.textContent=text;$('chat').append(el);$('chat').scrollTop=$('chat').scrollHeight}
function stopCurrentAudio(){speechSession++;if(audio){audio.pause();audio.currentTime=0;audio=null}if(audioUrl){URL.revokeObjectURL(audioUrl);audioUrl=null}if(window.speechSynthesis)speechSynthesis.cancel()}
function pauseAudio(){stopCurrentAudio();audioChunks=[];setState('paused')}
function speakFallback(text,onend){stopCurrentAudio();const token=speechSession;const u=new SpeechSynthesisUtterance(text);u.lang=language==='ta'?'ta-IN':'en-US';u.rate=Number($('speed').value);u.onstart=()=>setState('speaking');u.onend=()=>{if(token!==speechSession)return;setState('reading');if(onend)onend()};speechSynthesis.speak(u)}
function updateActiveBoard(){document.querySelectorAll('.board-block').forEach(el=>{const si=Number(el.dataset.step),bi=Number(el.dataset.beat);el.classList.toggle('active-beat',!el.classList.contains('helper-block')&&si===current.step_idx&&bi===current.beat_idx);el.classList.toggle('past-beat',!el.classList.contains('helper-block')&&(si<current.step_idx||(si===current.step_idx&&bi<current.beat_idx)))})}
function renderAction(action,caption,meta={}){
 const board=$('whiteboard');const si=meta.step_idx??current.step_idx,bi=meta.beat_idx??current.beat_idx,helper=!!meta.is_helper;
 let graphToDraw=null, mermaidToRender=null;
 let block=!helper?board.querySelector(`.board-block[data-step="${si}"][data-beat="${bi}"]`):null;
 if(block){updateActiveBoard();return block}
 block=document.createElement('article');block.className='board-block'+(helper?' helper-block':'');block.dataset.step=si;block.dataset.beat=bi;
 if(helper){const label=document.createElement('div');label.className='helper-label';label.textContent='HELPER VISUAL';block.append(label)}
 if(caption){const cap=document.createElement('div');cap.className='beat-caption';cap.textContent=caption;block.append(cap)}
 const type=action?.type||'text';
 if(type==='equation'){
  const math=document.createElement('div');math.className='mathline';math.textContent=action.latex||action.text||caption||'';block.append(math);
  if(window.katex&&action.latex){try{katex.render(action.latex,math,{throwOnError:false,displayMode:true})}catch(e){console.warn('KaTeX render:',e)}}
 }else if(type==='graph'){
  const graph=document.createElement('div');graph.id='graphBoard-'+si+'-'+bi+'-'+Math.random().toString(36).slice(2,7);graph.className='graphbox jxgbox';block.append(graph);graphToDraw={action,id:graph.id};
 }else if(type==='mermaid'){
  const diagram=document.createElement('div');diagram.className='mermaid';diagram.textContent=action.mermaid||action.text||'graph TD; A[Start] --> B[Next]';block.append(diagram);mermaidToRender=diagram;
 }else if(type==='table'&&Array.isArray(action.rows)){
  const table=document.createElement('table');table.className='semantic-table';action.rows.forEach((row,i)=>{const tr=document.createElement('tr');row.forEach(cell=>{const td=document.createElement(i===0?'th':'td');td.textContent=cell;tr.append(td)});table.append(tr)});block.append(table);
 }else if(type==='code'){
  const pre=document.createElement('pre'),code=document.createElement('code');code.textContent=action.code||action.text||'';pre.append(code);block.append(pre);
 }else if(action?.text&&!caption){const text=document.createElement('p');text.textContent=action.text;block.append(text)}
 board.append(block);if(graphToDraw)drawGraph(graphToDraw.action,graphToDraw.id);if(mermaidToRender&&window.mermaid){mermaid.initialize({startOnLoad:false,securityLevel:'strict'});mermaid.run({nodes:[mermaidToRender]}).catch(e=>console.warn('Mermaid render:',e))}updateActiveBoard();return block;
}
// Restricted arithmetic parser with a small mathematical function allowlist.
function compileMathExpression(source){
 const tokens=[];const re=/\s*(?:(\d+(?:\.\d*)?|\.\d+)|([xy])|(sqrt|sin|cos|tan|abs|log|exp)|(\*\*|[+\-*/^()]))/gy;let pos=0,m;
 while(pos<source.length){re.lastIndex=pos;m=re.exec(source);if(!m)throw Error('Unsupported graph expression');tokens.push(m[1]!==undefined?{t:'n',v:Number(m[1])}:m[2]?{t:'v',v:m[2]}:m[3]?{t:'f',v:m[3]}:{t:m[4],v:m[4]});pos=re.lastIndex}
 let i=0;const peek=()=>tokens[i]?.t;const take=()=>tokens[i++];
 function primary(){const t=take();if(!t)throw Error('Unexpected end');if(t.t==='n')return ()=>t.v;if(t.t==='v')return vars=>vars[t.v];if(t.t==='('){const f=add();if(take()?.t!==')')throw Error('Missing )');return f}if(t.t==='f'){if(take()?.t!=='(')throw Error('Function call expected');const f=add();if(take()?.t!==')')throw Error('Missing )');const fn={sqrt:Math.sqrt,sin:Math.sin,cos:Math.cos,tan:Math.tan,abs:Math.abs,log:Math.log,exp:Math.exp}[t.v];return vars=>fn(f(vars))}throw Error('Unexpected token')}
 function unary(){if(peek()==='+'){take();return unary()}if(peek()==='-'){take();const f=unary();return v=>-f(v)}return primary()}
 function power(){let a=unary();if(peek()==='^'||peek()==='**'){take();const b=power(),old=a;a=v=>Math.pow(old(v),b(v))}return a}
 function mul(){let a=power();while(peek()==='*'||peek()==='/'){const op=take().t,b=power(),old=a;a=v=>op==='*'?old(v)*b(v):old(v)/b(v)}return a}
 function add(){let a=mul();while(peek()==='+'||peek()==='-'){const op=take().t,b=mul(),old=a;a=v=>op==='+'?old(v)+b(v):old(v)-b(v)}return a}
 const fn=add();if(i!==tokens.length)throw Error('Unexpected trailing expression');return value=>fn({x:value,y:value});
}
function drawGraph(g,id){
 if(!window.JXG||!$(id))return;
 try{
  const expressions=(g.expressions&&g.expressions.length)?g.expressions:(g.lines||[]).map(line=>{
   const c=line.coefficients||[];const degree=c.length-1;return c.map((v,i)=>`${v}${degree-i===0?'':'*x'+(degree-i===1?'':'**'+(degree-i))}`).join(' + ').replace(/\+ -/g,'- ')
  });
  const compiled=expressions.map(compileMathExpression);let xmin=-10,xmax=10,values=[];
  if(g.intersection){const ix=Number(g.intersection[0]);if(Number.isFinite(ix)&&Math.abs(ix)>7){xmin=Math.min(xmin,ix-5);xmax=Math.max(xmax,ix+5)}}
  const sampleStep=(xmax-xmin)/250;
  for(let x=xmin;x<=xmax;x+=sampleStep)compiled.forEach(fn=>{const y=fn(x);if(Number.isFinite(y)&&Math.abs(y)<1e5)values.push(y)});
  const points=g.intersections?.length?g.intersections:(g.intersection?[g.intersection]:[]);points.forEach(pt=>{const iy=Number(pt[1]);if(Number.isFinite(iy))values.push(iy)})
  let ymin=values.length?Math.min(...values):-5,ymax=values.length?Math.max(...values):5;
  if(ymax-ymin<4){const mid=(ymax+ymin)/2;ymin=mid-3;ymax=mid+3}const pad=(ymax-ymin)*.12;ymin-=pad;ymax+=pad;
  const board=JXG.JSXGraph.initBoard(id,{boundingbox:[xmin,ymax,xmax,ymin],axis:true,showNavigation:false,showCopyright:false,pan:{enabled:true},zoom:{enabled:true}});
  compiled.forEach((fn,i)=>board.create('functiongraph',[fn,xmin,xmax],{strokeWidth:2,name:g.labels?.[i]||expressions[i],withLabel:true}));
  points.forEach(pt=>board.create('point',[Number(pt[0]),Number(pt[1])],{name:`(${pt.join(', ')})`,size:4,withLabel:true}))
 }catch(e){console.warn('Graph expression could not be plotted:',e)}
}
function renderSteps(){const list=$('stepList');list.innerHTML='';lesson.steps.forEach((s,i)=>{const li=document.createElement('li');li.textContent=`${i+1}. ${s.heading}`;li.className=i===current.step_idx?'current':i<current.step_idx?'done':'future';list.append(li)})}
function connect(){return new Promise((resolve,reject)=>{if(ws?.readyState===1){resolve();return}const proto=location.protocol==='https:'?'wss':'ws';ws=new WebSocket(`${proto}://${location.host}/ws/lesson/${sessionId}`);ws.binaryType='blob';ws.onopen=()=>{ws.send(JSON.stringify({action:'load',lesson,language}));resolve()};ws.onerror=reject;ws.onmessage=onSocketMessage})}
async function onSocketMessage(ev){
 if(typeof ev.data!=='string'){audioChunks.push(ev.data);return}
 let m;try{m=JSON.parse(ev.data)}catch{return}
 if(m.type==='beat'){
  audioChunks=[];awaitingCheck=false;current={step_idx:m.step_idx,beat_idx:m.beat_idx};pendingBeat=m.beat;renderSteps();$('boardHeading').textContent=lesson.steps[current.step_idx].heading;$('captions').textContent=m.beat.caption_text;renderAction(m.beat.board_action,m.beat.caption_text,{step_idx:m.step_idx,beat_idx:m.beat_idx});setState('drawing');
 }
 if(m.type==='tts_fallback'){audioChunks=[];speakFallback(m.text,()=>ws?.send(JSON.stringify({action:'beat_done'})))}
 if(m.type==='tts_end'){
  if(!audioChunks.length){speakFallback(pendingBeat?.spoken_text||'',()=>ws?.send(JSON.stringify({action:'beat_done'})));return}
  const blob=new Blob(audioChunks,{type:'audio/mpeg'});audioChunks=[];stopCurrentAudio();audioUrl=URL.createObjectURL(blob);audio=new Audio(audioUrl);audio.playbackRate=Number($('speed').value);
  audio.onended=()=>{audio=null;if(audioUrl){URL.revokeObjectURL(audioUrl);audioUrl=null}setState('reading');if(ws?.readyState===1)ws.send(JSON.stringify({action:'beat_done'}))};audio.onerror=()=>{const text=pendingBeat?.spoken_text||'';speakFallback(text,()=>ws?.send(JSON.stringify({action:'beat_done'})))};
  try{await audio.play();setState('speaking')}catch{const text=pendingBeat?.spoken_text||'';speakFallback(text,()=>ws?.send(JSON.stringify({action:'beat_done'})))}
 }
 if(m.type==='paused'){audioChunks=[];pauseAudio();current={step_idx:m.state.step_idx,beat_idx:m.state.beat_idx};updateActiveBoard()}
 if(m.type==='answer'){addChat('teacher',m.text);$('captions').textContent=m.follow_up;speakAnswer(m.spoken_text);if(m.helper_visual)renderAction(m.helper_visual,m.helper_visual.latex||m.helper_visual.text||'A helper step',{is_helper:true})}
 if(m.type==='check'){awaitingCheck=true;activeCheck=m.question;$('captions').textContent=m.question;setState('listening');speakServerTTS(m.question)}
 if(m.type==='check_feedback'){addChat('teacher',m.text);awaitingCheck=false;if(m.correct)setState('reading')}
 if(m.type==='reexplain'){const b=m.beats[0];$('captions').textContent=b.caption_text;renderAction(b.board_action,b.caption_text,{is_helper:true});speakAnswer(b.spoken_text)}
 if(m.type==='complete'){setState('reading');$('captions').textContent='Lesson complete. Well done!'}
 if(m.type==='error')$('captions').textContent=m.message;
}
function speakAnswer(text){speakFallback(text)}
function speakServerTTS(text){
 const token=++speechSession;const proto=location.protocol==='https:'?'wss':'ws';const tts=new WebSocket(`${proto}://${location.host}/ws/tts`);tts.binaryType='blob';const chunks=[];
 tts.onopen=()=>tts.send(JSON.stringify({text,language,speed:Number($('speed').value)}));
 tts.onmessage=async ev=>{if(typeof ev.data!=='string'){chunks.push(ev.data);return}let msg;try{msg=JSON.parse(ev.data)}catch{return}if(msg.type==='fallback'){tts.close();if(token===speechSession)speakFallback(text);return}if(msg.type==='done'){tts.close();if(token!==speechSession||!chunks.length)return;const blob=new Blob(chunks,{type:'audio/mpeg'});audioUrl=URL.createObjectURL(blob);audio=new Audio(audioUrl);audio.playbackRate=Number($('speed').value);audio.onended=()=>{audio=null;if(audioUrl){URL.revokeObjectURL(audioUrl);audioUrl=null}setState('listening')};try{await audio.play();setState('speaking')}catch{speakFallback(text)}}};tts.onerror=()=>{tts.close();if(token===speechSession)speakFallback(text)};
}
function play(){if(!lesson)return;awaitingCheck=false;connect().then(()=>{if(ws?.readyState===1)ws.send(JSON.stringify({action:'continue',language,speed:Number($('speed').value)}));setState('reading')}).catch(e=>status('Connection failed: '+e.message))}
function interrupt(text=''){audioChunks=[];pauseAudio();if(ws?.readyState===1)ws.send(JSON.stringify({action:'interrupt',text}))}
async function startLesson(){const q=$('recognized').value.trim()||$('question').value.trim();if(!q){status('Type or speak a question first.');return}status('Preparing your lesson…');$('startLesson').disabled=true;try{const r=await fetch('/api/lesson',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,language})});if(!r.ok)throw Error((await r.json()).detail||'Lesson failed');lesson=await r.json();current={step_idx:0,beat_idx:0};$('lessonQuestion').textContent=q;$('verified').textContent=lesson.verified_by?`Verified with ${lesson.verified_by}`:'Concept lesson';$('start').hidden=true;$('lesson').hidden=false;renderSteps();$('boardHeading').textContent=lesson.steps[0].heading;requestAnimationFrame(sizeCanvas);await connect();status('')}catch(e){status(e.message)}finally{$('startLesson').disabled=false}}
async function photo(file,forLesson=false){if(!file)return;status('Reading your photo…');const fd=new FormData();fd.append('file',file);try{const r=await fetch('/api/ocr',{method:'POST',body:fd});if(!r.ok)throw Error((await r.json()).detail||'Photo OCR failed');const d=await r.json();if(forLesson&&!$('lesson').hidden){$('askText').value=d.question;$('askText').focus();$('captions').textContent='Review the recognized question in the ask box, then send it.';status('Photo question recognized. Edit it in the Ask box and send.')}else{$('recognized').value=d.question;$('reviewWrap').hidden=false;$('question').value=d.question;status('Review the recognized text, edit if needed, then start the lesson.')}}catch(e){status(e.message)}}
function setupRecognition(continuous=false){const SR=window.SpeechRecognition||window.webkitSpeechRecognition;if(!SR){$('micStatus').textContent='Speech recognition unavailable';return null}const rec=new SR();rec.lang=language==='ta'?'ta-IN':'en-US';rec.continuous=continuous;rec.interimResults=true;rec.onresult=e=>{let text='';for(let i=e.resultIndex;i<e.results.length;i++)text+=e.results[i][0].transcript;if(text.trim()){if($('lesson').hidden){$('question').value=text;$('recognized').value=text;$('reviewWrap').hidden=false}else{$('askText').value=text;if(e.results[e.results.length-1].isFinal){if(/\bcontinue\b|தொடரவும்|தொடர்/i.test(text)){play()}else if(awaitingCheck){ws?.send(JSON.stringify({action:'check_response',text}));addChat('student',text);$('askText').value=''}else{interrupt(text);addChat('student',text)}$('askText').value=''}}}};rec.onerror=e=>$('micStatus').textContent=e.error;return rec}
function startVAD(){if(!micStream)return;audioCtx=new AudioContext();const src=audioCtx.createMediaStreamSource(micStream);analyser=audioCtx.createAnalyser();analyser.fftSize=512;src.connect(analyser);const data=new Uint8Array(analyser.fftSize);let above=0;const tick=()=>{if(!analyser)return;analyser.getByteTimeDomainData(data);const rms=Math.sqrt(data.reduce((a,v)=>a+(v-128)**2,0)/data.length);if(rms>13){above++;if(above===3&&(audio||speechSynthesis.speaking)){interrupt();$('micStatus').textContent='Barge-in detected'}}else above=0;raf=requestAnimationFrame(tick)};tick()}
async function enableMic(continuous=true){try{micStream=await navigator.mediaDevices.getUserMedia({audio:true});recognition=setupRecognition(continuous);recognition?.start();startVAD();listening=true;$('micStatus').textContent='Listening';$('liveMic').textContent='■ Stop mic'}catch(e){$('micStatus').textContent='Mic permission needed'}}
function disableMic(){try{recognition?.stop()}catch{}recognition=null;micStream?.getTracks().forEach(t=>t.stop());micStream=null;if(audioCtx)audioCtx.close();audioCtx=null;analyser=null;cancelAnimationFrame(raf);listening=false;$('micStatus').textContent='Mic off';$('liveMic').textContent='● Live Mic'}
function sendQuestion(text){if(!text.trim())return;if(/\bcontinue\b|தொடரவும்|தொடர்/i.test(text)){play();return}if(awaitingCheck){ws?.send(JSON.stringify({action:'check_response',text:text.trim()}));addChat('student',text.trim());$('askText').value='';return}interrupt(text);addChat('student',text);$('askText').value=''}
$('english').onclick=()=>setLanguage('en');$('tamil').onclick=()=>setLanguage('ta');function setLanguage(l){language=l;$('english').classList.toggle('active',l==='en');$('tamil').classList.toggle('active',l==='ta')}
$('startLesson').onclick=startLesson;$('question').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();startLesson()}});
document.querySelectorAll('.chip').forEach(b=>b.onclick=()=>{$('question').value=b.textContent;$('recognized').value=b.textContent;$('reviewWrap').hidden=false});$('photo').onchange=e=>photo(e.target.files[0]);$('lessonPhoto').onchange=e=>photo(e.target.files[0],true);
$('speakQuestion').onclick=async()=>{if(!listening)await enableMic(false)};$('play').onclick=play;$('pause').onclick=()=>interrupt();$('next').onclick=()=>{if(ws?.readyState===1)ws.send(JSON.stringify({action:'next_step'}))};$('back').onclick=()=>{if(current.step_idx>0){current.step_idx--;current.beat_idx=0;ws?.send(JSON.stringify({action:'set_position',...current}));play()}};$('replay').onclick=()=>{ws?.send(JSON.stringify({action:'set_position',step_idx:current.step_idx,beat_idx:0}));play()};$('speed').onchange=()=>{const speed=Number($('speed').value);if(audio)audio.playbackRate=speed;if(ws?.readyState===1)ws.send(JSON.stringify({action:'set_speed',speed}))};$('sendAsk').onclick=()=>sendQuestion($('askText').value);$('askText').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();sendQuestion(e.target.value)}});$('lost').onclick=()=>sendQuestion("I'm lost on this step. Please explain it more simply.");$('similar').onclick=()=>sendQuestion('Show a similar example.');$('liveMic').onclick=()=>listening?disableMic():enableMic(true);
$('holdTalk').onpointerdown=async e=>{e.preventDefault();interrupt();$('holdTalk').setPointerCapture(e.pointerId);try{if(!micStream)micStream=await navigator.mediaDevices.getUserMedia({audio:true});recognition=setupRecognition(false);recognition?.start();$('micStatus').textContent='Hold and speak…'}catch(err){$('micStatus').textContent='Mic permission needed'}};$('holdTalk').onpointerup=$('holdTalk').onpointercancel=()=>{try{recognition?.stop()}catch{}recognition=null;$('micStatus').textContent='Mic ready'};
$('overlayToggle').onclick=()=>{$('drawTools').hidden=!$('drawTools').hidden;$('drawLayer').classList.toggle('active',!$('drawTools').hidden);requestAnimationFrame(sizeCanvas)};document.querySelectorAll('[data-tool]').forEach(b=>b.onclick=()=>{drawTool=b.dataset.tool;document.querySelectorAll('[data-tool]').forEach(x=>x.classList.toggle('active',x===b))});$('clearDraw').onclick=()=>{const r=canvas.getBoundingClientRect();ctx.clearRect(0,0,r.width,r.height)};
const canvas=$('drawLayer'),ctx=canvas.getContext('2d');function sizeCanvas(){const r=canvas.getBoundingClientRect();if(!r.width||!r.height)return;const old=document.createElement('canvas');old.width=canvas.width;old.height=canvas.height;if(old.width&&old.height)old.getContext('2d').drawImage(canvas,0,0);const dpr=window.devicePixelRatio||1;canvas.width=Math.round(r.width*dpr);canvas.height=Math.round(r.height*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);if(old.width&&old.height)ctx.drawImage(old,0,0,old.width,old.height,0,0,r.width,r.height)}window.addEventListener('resize',sizeCanvas);canvas.onpointerdown=e=>{if(!canvas.classList.contains('active'))return;pointer=[e.offsetX,e.offsetY];canvas.setPointerCapture(e.pointerId)};canvas.onpointermove=e=>{if(!pointer)return;ctx.beginPath();ctx.moveTo(...pointer);ctx.lineTo(e.offsetX,e.offsetY);ctx.lineWidth=drawTool==='eraser'?18:2.5;ctx.lineCap='round';ctx.strokeStyle=drawTool==='eraser'?'#ffffff':'#243b78';ctx.stroke();pointer=[e.offsetX,e.offsetY]};canvas.onpointerup=canvas.onpointercancel=()=>pointer=null;
$('backStart').onclick=()=>{disableMic();stopCurrentAudio();ws?.close();$('lesson').hidden=true;$('start').hidden=false;lesson=null;sessionId=crypto.randomUUID();$('whiteboard').innerHTML='';requestAnimationFrame(sizeCanvas)};window.addEventListener('beforeunload',()=>{disableMic();stopCurrentAudio()});
