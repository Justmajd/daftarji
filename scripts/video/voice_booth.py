"""A small local page for recording the reel's voice-over line by line, in a real person's voice.

Usage: python scripts/video/voice_booth.py <take_dir>   then open http://localhost:8020 in Chrome
Each line is cleaned and saved as <take_dir>/voice/NN.wav; phase3_build.py mixes them into the reel.
"""
import json
import subprocess
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

LINES = list(json.loads((Path(__file__).parent / "voice_lines.json").read_text()).values())
OUT = Path(sys.argv[1]).resolve() / "voice"
OUT.mkdir(parents=True, exist_ok=True)
EDGE = "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.08"
# close microphones sound boomy: take the low end down, open the top, and compress only a little
TONE = "highpass=f=100:poles=2,highpass=f=85:poles=2,afftdn=nr=10:nf=-35,equalizer=f=140:t=q:w=0.9:g=-4,equalizer=f=300:t=q:w=0.9:g=-5.5,equalizer=f=480:t=q:w=1.2:g=-2.5,equalizer=f=3000:t=q:w=0.8:g=4,treble=g=3:f=7000,deesser=i=0.25"
CLEAN = f"{TONE},{EDGE},areverse,{EDGE},areverse,acompressor=threshold=-18dB:ratio=1.8:attack=15:release=200,loudnorm=I=-18:TP=-2:LRA=9"
app = FastAPI()


@app.get("/")
def page():
    done = [(OUT / f"{i:02d}.wav").exists() for i in range(len(LINES))]
    return HTMLResponse(PAGE.replace("__LINES__", json.dumps(LINES, ensure_ascii=False)).replace("__DONE__", json.dumps(done)))


@app.get("/line/{i}")
def line(i: int):
    f = OUT / f"{i:02d}.wav"
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


@app.post("/line/{i}")
async def save(i: int, request: Request):
    if not 0 <= i < len(LINES):
        raise HTTPException(404)
    raw, new = OUT / f"{i:02d}.raw", OUT / f"{i:02d}.new.wav"
    raw.write_bytes(await request.body())
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(raw), "-af", CLEAN, "-ac", "1", "-ar", "48000", str(new)])
    secs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(new)],
                          capture_output=True, text=True).stdout.strip()
    try:
        ok = r.returncode == 0 and float(secs) > 0.8
    except ValueError:
        ok = False
    if not ok:  # an empty or silent take never replaces a good one
        new.unlink(missing_ok=True)
        raise HTTPException(422, "silent")
    new.replace(OUT / f"{i:02d}.wav")
    return {"seconds": float(secs)}


PAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>تسجيل صوت الريل</title>
<style>body{margin:0;min-height:100vh;background:#071a2b;color:#fff;font:20px system-ui;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:28px;padding:24px;box-sizing:border-box}
#t{font-size:44px;line-height:1.7;max-width:980px;text-align:center;font-weight:600;min-height:220px;display:flex;align-items:center}
button{font:600 20px system-ui;border:0;border-radius:14px;padding:16px 28px;cursor:pointer;background:#17395a;color:#fff}button:disabled{opacity:.35;cursor:default}
#rec{background:#0f8a75;font-size:26px;padding:20px 48px}#rec.on{background:#d33}.row{display:flex;gap:14px;flex-wrap:wrap;justify-content:center}
#dots{display:flex;gap:7px;flex-wrap:wrap;justify-content:center}#dots i{width:26px;height:26px;border-radius:50%;background:#17395a;font:13px/26px system-ui;text-align:center;cursor:pointer}#dots i.ok{background:#0f8a75}#dots i.now{outline:3px solid #f5b83d}
#m{min-height:28px;color:#f5b83d}small{opacity:.7}</style>
<div id="dots"></div><div id="t"></div><button id="rec"></button><div id="m"></div>
<div class="row"><button id="prev">→ السابقة</button><button id="play">🔊 اسمعها</button><button id="next">التالية ←</button></div>
<small>المسافة (Space) = ابدأ / وقّف · احكيها بطريقتك، مش لازم حرفيًا · مكان هادي والمايك قريب</small>
<script>
const L=__LINES__,done=__DONE__,$=x=>document.getElementById(x);let i=Math.max(0,done.indexOf(false)),rec=null,busy=false,mic=null;const au=new Audio();
function show(){$("t").textContent=L[i];$("rec").textContent=rec?"⏹ وقّف":done[i]?"🎙️ سجّل من جديد":"🎙️ سجّل";$("rec").className=rec?"on":"";$("play").disabled=!done[i]||!!rec;$("prev").disabled=!!rec||i==0;$("next").disabled=!!rec||i==L.length-1;
$("dots").innerHTML="";L.forEach((_,k)=>{const d=document.createElement("i");d.textContent=k+1;d.className=(done[k]?"ok ":"")+(k==i?"now":"");d.onclick=()=>{if(!rec&&!busy){i=k;$("m").textContent="";show()}};$("dots").append(d)})}
async function toggle(){if(busy)return;if(rec){busy=true;$("m").textContent="بحفظ…";setTimeout(()=>rec.stop(),350);return}au.pause();$("m").textContent="لحظة… بفتح المايك";
busy=true;try{if(!mic||!mic.active)mic=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:true,autoGainControl:true}})}catch(e){busy=false;$("m").textContent="المتصفح مش سامح بالمايك. اسمح له من أيقونة القفل جنب العنوان.";return}
const parts=[],k=i;rec=new MediaRecorder(mic);rec.ondataavailable=e=>parts.push(e.data);rec.onstop=async()=>{const type=rec.mimeType;rec=null;busy=true;$("m").textContent="بحفظ…";
try{const r=await fetch("/line/"+k,{method:"POST",body:new Blob(parts,{type})});if(!r.ok)throw 0;done[k]=true;$("m").textContent=done.every(Boolean)?"✅ خلّصت كل الجمل! ارجع احكيلي إنك خلّصت.":"✅ انحفظت. اسمعها، أو انتقل للتالية."}catch(e){$("m").textContent="ما انسمع صوت أو ما انحفظ. جرّب كمان مرة."}busy=false;show()};
rec.start();busy=false;$("m").textContent="● احكي هلأ…";show()}
$("rec").onclick=e=>{e.target.blur();toggle()};$("prev").onclick=()=>{i--;$("m").textContent="";show()};$("next").onclick=()=>{i++;$("m").textContent="";show()};
$("play").onclick=()=>{au.src="/line/"+i+"?"+Date.now();au.play()};addEventListener("keydown",e=>{if(e.code=="Space"){e.preventDefault();if(!e.repeat)toggle()}});show();
</script></html>"""

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]) if len(sys.argv) > 2 else 8020, log_level="warning")
