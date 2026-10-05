"""Ground display (challenge step 7): the received image with its ADCS values, plus live telemetry plots.

Standard library only (http.server); the page is self-contained (inline CSS/JS, no network loads), works in
light and dark themes, and polls ``/api/state`` twice a second.

    GET  /                  the page
    GET  /api/state         telemetry window, acks, events, image list, link state, TM gap stats
    GET  /api/image/<tid>   image bytes
    POST /api/tc            {"op": "CAPTURE", "rel_s": 15} etc. -> sent to the OBC
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from ..common import logs

log = logs.get("ground.web")


def state_of(rt: Any) -> dict[str, Any]:
    core = rt.core
    with rt.lock:
        tm = list(core.tm)[-240:]
        gaps = core.tm_gaps(core.tm_rx[-60][0] if len(core.tm_rx) > 60 else None)
        imgs = [{k: v for k, v in im.items() if k != "data"} for im in core.images[-20:]]
        rx = [{"tid": t, "state": r.state, "progress": round(r.progress(), 3), "nak_rounds": r.rounds}
              for t, r in list(core.receivers.items())[-5:]]
        return {
            "tm": [{"n": h.get("n"), "t": h.get("t"), "t_rx": h.get("t_rx"), "channel": h.get("channel"),
                    "tm_paused": h.get("tm_paused"), "adcs": h.get("adcs")} for h in tm],
            "acks": list(core.acks)[-30:], "events": list(core.events)[-30:], "images": imgs,
            "failed": core.failed[-10:], "receivers": rx,
            "link": {"tmtc": rt.tmtc.connected, "obc_offset_s": core.obc_offset_s},
            "tm_gap_max_s": max(gaps) if gaps else None, "now": rt.clock.now(),
            "labels": "LOCALHOST / SIMULATED unless the source tag says TWIN or REAL",
        }


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Payload Chain Ground</title>
<style>
:root{--bg:#f6f7f9;--panel:#fff;--text:#1b1f24;--muted:#5b6570;--line:#d8dde3;--accent:#1f6feb;--ok:#1a7f37;
--warn:#9a6700;--err:#cf222e;--p1:#1f6feb;--p2:#bf3989;--p3:#1a7f37;--p4:#9a6700}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#0d1117;--panel:#161b22;--text:#e6edf3;
--muted:#8b949e;--line:#30363d;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;--err:#f85149;--p1:#58a6ff;--p2:#f778ba;
--p3:#3fb950;--p4:#d29922}}
:root[data-theme="dark"]{--bg:#0d1117;--panel:#161b22;--text:#e6edf3;--muted:#8b949e;--line:#30363d;--accent:#58a6ff;
--ok:#3fb950;--warn:#d29922;--err:#f85149;--p1:#58a6ff;--p2:#f778ba;--p3:#3fb950;--p4:#d29922}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.4 system-ui,Segoe UI,sans-serif}
header{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:10px 16px;border-bottom:1px solid var(--line)}
h1{font-size:16px;margin:0} .pill{border:1px solid var(--line);border-radius:12px;padding:2px 10px;color:var(--muted)}
.ok{color:var(--ok)} .warn{color:var(--warn)} .err{color:var(--err)}
main{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:12px;padding:12px 16px}
@media (max-width:820px){main{grid-template-columns:1fr}}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px;min-width:0}
h2{font-size:13px;margin:0 0 8px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
img{max-width:100%;border-radius:4px;display:block} table{border-collapse:collapse;width:100%}
td{padding:2px 6px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}
canvas{width:100%;height:160px;display:block} .empty{color:var(--muted);padding:24px;text-align:center}
button{background:var(--accent);color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer}
ul{margin:0;padding-left:18px;max-height:180px;overflow:auto} small{color:var(--muted)}
li.empty{list-style:none;padding:8px 0;text-align:left} .lg{font-size:12px;color:var(--muted);margin:2px 0 6px}
.lg b{font-weight:600;margin-right:10px} .c1{color:var(--p1)} .c2{color:var(--p2)} .c3{color:var(--p3)} .c4{color:var(--p4)}
</style></head><body>
<header><h1>Payload chain - ground segment</h1>
<span class="pill" id="link">TMTC: ?</span><span class="pill" id="chan">channel: ?</span>
<span class="pill" id="gap">TM gap: ?</span><span class="pill">numbers: LOCALHOST/SIMULATED unless tagged TWIN/REAL</span>
<button id="cap" title="Time-tagged capture: the OBC releases it 15 s from now (OBC clock)">Image in 15 s</button>
</header><main>
<section><h2>Latest image</h2><div id="img"><div class="empty">No image received yet. Press "Image in 15 s".</div></div>
<table id="adcs"></table></section>
<section><h2>Live telemetry: body rates (deg/s)</h2><div class="lg"><b class="c1">x</b><b class="c2">y</b><b class="c3">z</b></div><canvas id="rates"></canvas>
<h2>Attitude quaternion</h2><div class="lg"><b class="c1">w</b><b class="c2">x</b><b class="c3">y</b><b class="c4">z</b></div><canvas id="quat"></canvas><small id="tmsrc"></small></section>
<section><h2>Command acknowledgements</h2><ul id="acks"><li class="empty">None yet.</li></ul></section>
<section><h2>Events</h2><ul id="events"><li class="empty">None yet.</li></ul></section>
</main><script>
const $=id=>document.getElementById(id);let lastImg=null;
{const th=new URLSearchParams(location.search).get('theme');if(th==='dark'||th==='light')document.documentElement.setAttribute('data-theme',th);}
function css(v){return getComputedStyle(document.documentElement).getPropertyValue(v).trim()}
function plot(cv,series,colors,lo,hi){const r=window.devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;
cv.width=w*r;cv.height=h*r;const g=cv.getContext('2d');g.scale(r,r);g.clearRect(0,0,w,h);
g.strokeStyle=css('--line');g.beginPath();g.moveTo(0,h/2);g.lineTo(w,h/2);g.stroke();
if(!series[0].length){g.fillStyle=css('--muted');g.fillText('waiting for telemetry',10,20);return}
let mn=lo,mx=hi;if(mn===undefined){mn=Infinity;mx=-Infinity;series.forEach(s=>s.forEach(v=>{mn=Math.min(mn,v);mx=Math.max(mx,v)}));}
if(mx-mn<1e-6){mx+=1;mn-=1}if(lo===undefined){const pad=0.08*(mx-mn);mx+=pad;mn-=pad}series.forEach((s,i)=>{g.strokeStyle=css(colors[i]);g.beginPath();
s.forEach((v,j)=>{const x=j*w/Math.max(1,s.length-1),y=h-(v-mn)/(mx-mn)*h;j?g.lineTo(x,y):g.moveTo(x,y)});g.stroke()});
g.fillStyle=css('--muted');g.fillText(mx.toFixed(2),4,12);g.fillText(mn.toFixed(2),4,h-4)}
function li(items,fmt){return items.length?items.slice().reverse().map(fmt).join(''):'<li class="empty">None yet.</li>'}
function esc(s){return String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
async function tick(){let s;try{s=await (await fetch('/api/state')).json()}catch(e){$('link').textContent='ground process: not answering';return}
$('link').innerHTML='TMTC: '+(s.link.tmtc?'<b class="ok">connected</b>':'<b class="err">down</b>');
const last=s.tm[s.tm.length-1];$('chan').textContent='channel: '+(last?last.channel+(last.tm_paused?' (TM paused)':''):'?');
$('gap').textContent='max TM gap (last 60): '+(s.tm_gap_max_s==null?'-':s.tm_gap_max_s.toFixed(3)+' s');
const W=s.tm.map(h=>h.adcs.w_dps),Q=s.tm.map(h=>h.adcs.q);
plot($('rates'),[0,1,2].map(i=>W.map(w=>w[i])),['--p1','--p2','--p3']);
plot($('quat'),[0,1,2,3].map(i=>Q.map(q=>q[i])),['--p1','--p2','--p3','--p4'],-1,1);
$('tmsrc').textContent=last?('ADCS source: '+last.adcs.source+' | mode '+last.adcs.mode):'';
$('acks').innerHTML=li(s.acks,a=>`<li class="${a.ok?'':'warn'}">${esc(a.op)} ${esc(a.stage)} ${a.cmd_number!=null?'#'+a.cmd_number:''} ${a.err_s!=null?'release error '+(a.err_s*1000).toFixed(1)+' ms':''} ${a.note?esc(a.note):''}</li>`);
$('events').innerHTML=li(s.events,e=>`<li class="${e.level==='error'?'err':e.level==='warn'?'warn':''}">${esc(e.src||'')}: ${esc(e.text)}</li>`);
const im=s.images[s.images.length-1];if(im&&im.tid!==lastImg){lastImg=im.tid;
$('img').innerHTML=`<img alt="image ${im.tid}" src="/api/image/${im.tid}?v=${encodeURIComponent(im.sha256)}">`;
const a=im.adcs||{},q=a.q||[],w=a.w_dps||[];const rows=[['image',`#${im.tid} ${esc(im.name)} (${im.size} B, ${esc(im.image_source)})`],
['sha256',im.sha256.slice(0,16)+'... '+(im.sha256===im.sha256_sent?'<b class="ok">matches sender</b>':'<b class="err">MISMATCH</b>')],
['exposure t',im.t_exposure!=null?im.t_exposure.toFixed(3):'-'],['ADCS t',a.t!=null?a.t.toFixed(3)+' (dt '+((im.adcs_dt_s||0)*1000).toFixed(1)+' ms)':'-'],
['q (w,x,y,z)',q.map(v=>v.toFixed(4)).join(', ')],['rates deg/s',w.map(v=>v.toFixed(3)).join(', ')],
['ADCS mode / source',esc(a.mode)+' / '+esc(a.source)],['downlink',im.duration_s.toFixed(2)+' s, NAK rounds '+im.nak_rounds]];
$('adcs').innerHTML=rows.map(r=>`<tr><td>${r[0]}</td><td>${r[1]}</td></tr>`).join('')}}
$('cap').onclick=async()=>{await fetch('/api/tc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'CAPTURE',rel_s:15})})};
setInterval(tick,500);tick();
</script></body></html>"""


def make_handler(rt: Any) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/" or path.startswith("/index"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(200, json.dumps(state_of(rt), default=str).encode(), "application/json")
            elif path.startswith("/api/image/"):
                try:
                    tid = int(path.split("/")[3])
                except (IndexError, ValueError):
                    self._send(400, b"bad image id", "text/plain")
                    return
                with rt.lock:
                    im = next((i for i in reversed(rt.core.images) if i["tid"] == tid), None)
                if im is None or im.get("data") is None:
                    self._send(404, b"no such image", "text/plain")
                    return
                ctype = "image/png" if str(im.get("name", "")).endswith(".png") else "image/jpeg"
                self._send(200, im["data"], ctype)
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            if urlsplit(self.path).path != "/api/tc":
                self._send(404, b"not found", "text/plain")
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n) or b"{}")
                op = str(body.pop("op"))
                f = rt.send_tc(op, **body)
                self._send(200, json.dumps({"ok": True, "tc_seq": f.seq}).encode(), "application/json")
            except (ValueError, KeyError, ConnectionError) as e:
                self._send(400, json.dumps({"ok": False, "error": str(e)}).encode(), "application/json")

    return H


class WebView:
    def __init__(self, rt: Any, host: str, port: int) -> None:
        self.httpd = ThreadingHTTPServer((host, port), make_handler(rt))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True,
                                  name="ground-web")

    def start(self) -> WebView:
        self.t.start()
        log.info("ground display on http://%s:%d", self.httpd.server_address[0], self.port)
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
