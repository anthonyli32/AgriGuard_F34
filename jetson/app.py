import os, time, threading
from collections import deque
from urllib.parse import urlsplit
import serial
from flask import Flask, request, jsonify, send_file, abort

app = Flask(__name__)
lock = threading.RLock()
port = None
last_rx = 0
worker_ticks = 0
last_open_error = ''
stop_event = threading.Event()
serial_write_lock = threading.Lock()
log = deque(maxlen=200)

# --- Sensor readings (populated from Arduino SENSORS lines) ---
sensors = {
    "mq2": None, "flame": None, "temperature": None, "humidity": None,
    "ts": None, "stale": True
}

# --- Pump command state: SENT -> ACKED -> DONE (per pump) ---
pump_state = {
    "water": {"status": "IDLE", "last_command_ts": None,
              "last_ack_ts": None, "last_done_ts": None},
    "treat": {"status": "IDLE", "last_command_ts": None,
              "last_ack_ts": None, "last_done_ts": None},
}

# --- Robot status ---
robot_status = "IDLE"
armed = False

# --- Camera capture directory ---
CAPTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures")
os.makedirs(CAPTURE_DIR, exist_ok=True)
def add_event(message):
    with lock:
        log.append({"time": time.time(), "message": message})


def parse_sensors(line):
    # Expected: SENSORS,<mq2>,<flame>,<temp>,<humidity>
    parts = line.split(",")
    if len(parts) == 5 and parts[0] == "SENSORS":
        try:
            with lock:
                sensors["mq2"] = int(parts[1])
                sensors["flame"] = int(parts[2])
                sensors["temperature"] = float(parts[3])
                sensors["humidity"] = float(parts[4])
                sensors["ts"] = time.time()
                sensors["stale"] = False
        except ValueError:
            pass


def set_robot_status(new_status):
    global robot_status
    robot_status = new_status


def worker():
    global port, last_rx, robot_status, worker_ticks, last_open_error, armed
    port_name = os.getenv('AGRIGUARD_PORT', '/dev/ttyUSB0')
    while not stop_event.is_set():
        con = None
        try:
            # exclusive=True prevents a second process from stealing serial bytes.
            try:
                con = serial.Serial(port_name, 115200, timeout=0.2,
                                    write_timeout=0.5, exclusive=True)
            except TypeError:
                con = serial.Serial(port_name, 115200, timeout=0.2,
                                    write_timeout=0.5)
            with lock:
                port = con
                last_rx = time.time()
                armed = False
            print('worker: opened', port_name, flush=True)
            # Let the Mega finish its reset/bootloader window before sending
            # anything, and drain the boot banner (READY,...). Sending PING
            # during the bootloader window can leave the sketch silent.
            settle_until = time.monotonic() + 2.0
            while time.monotonic() < settle_until and not stop_event.is_set():
                b = con.readline()
                if b:
                    bt = b.decode('ascii', errors='replace').strip()
                    if bt:
                        print('worker RX:', bt, flush=True)
                        with lock:
                            last_rx = time.time()
                            if bt != 'ACK,PING':
                                add_event(bt)
            last_ping = 0
            while not stop_event.is_set():
                with lock:
                    worker_ticks += 1
                now = time.monotonic()
                if now - last_ping > 0.4:
                    with serial_write_lock:
                        if port is not None:
                            port.write(b'PING\n')
                    last_ping = now
                line = con.readline().decode('ascii', errors='replace').strip()
                if line:
                    print('worker RX:', line, flush=True)
                    with lock:
                        last_rx = time.time()
                        if line != 'ACK,PING':
                            add_event(line)
                            parse_sensors(line)
                            if line == 'ACK,WATER':
                                pump_state["water"]["status"] = "ACKED"
                                pump_state["water"]["last_ack_ts"] = time.time()
                                set_robot_status("WATERING")
                            elif line == 'DONE,WATER':
                                pump_state["water"]["status"] = "DONE"
                                pump_state["water"]["last_done_ts"] = time.time()
                                set_robot_status("IDLE")
                            elif line == 'ACK,TREAT':
                                pump_state["treat"]["status"] = "ACKED"
                                pump_state["treat"]["last_ack_ts"] = time.time()
                                set_robot_status("TREATING")
                            elif line == 'DONE,TREAT':
                                pump_state["treat"]["status"] = "DONE"
                                pump_state["treat"]["last_done_ts"] = time.time()
                                set_robot_status("IDLE")
                            elif line.startswith('STOPPED'):
                                pump_state["water"]["status"] = "IDLE"
                                pump_state["treat"]["status"] = "IDLE"
                                armed = False
                                set_robot_status("SAFE STOP")
                            elif line == 'ACK,RESET':
                                armed = False
                                set_robot_status("IDLE")
                            elif line == 'ACK,ARM':
                                armed = True
                            elif line == 'ERR,ARM_DENIED':
                                armed = False
        except (serial.SerialException, OSError) as e:
            print('worker: serial error:', e, flush=True)
            with lock:
                port = None
                last_rx = 0
                last_open_error = str(e)
                sensors["stale"] = True
                pump_state["water"]["status"] = "IDLE"
                pump_state["treat"]["status"] = "IDLE"
                armed = False
                set_robot_status("ERROR")
                add_event(str(e))
            stop_event.wait(2)
        except Exception as e:
            print('worker CRASH:', repr(e), flush=True)
            import traceback
            traceback.print_exc()
            with lock:
                port = None
                armed = False
            stop_event.wait(2)
        finally:
            with lock:
                if port is con:
                    port = None
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
@app.get('/')
def index():
 return '''<!doctype html><html><head><title>AgriGuard Dashboard</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: #f4f6f8; color: #1a1a1a; padding: 16px; line-height: 1.5; }
.banner { padding: 10px 14px; border-radius: 6px; font-weight: 600; margin-bottom: 16px; text-align: center; }
.banner.connected { background: #d4edda; color: #155724; border: 1px solid #c3e6cb; }
.banner.disconnected { background: #f8d7da; color: #721c24; border: 1px solid #f5c6cb; }
h1 { font-size: 20px; margin-bottom: 8px; font-weight: 700; }
.card { background: #ffffff; border: 1px solid #dde2e6; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.04); }
.card h2 { font-size: 15px; margin-bottom: 12px; color: #4a5568; border-bottom: 1px solid #e9ecef; padding-bottom: 6px; }
.grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; }
.status-badge { display: inline-block; padding: 4px 10px; border-radius: 12px; font-size: 13px; font-weight: 700; }
.status-idle { background: #e2e8f0; color: #4a5568; }
.status-safe-stop { background: #feb2b2; color: #742a2a; }
.status-watering { background: #bee3f8; color: #2c5282; }
.status-treating { background: #fde68a; color: #713f12; }
.status-error { background: #fed7d7; color: #742a2a; }
.btn { display: inline-block; padding: 8px 16px; border: 1px solid #cbd5e0; border-radius: 6px; background: #ffffff; color: #2d3748; cursor: pointer; font-size: 14px; margin-right: 8px; margin-bottom: 8px; transition: all 0.15s; }
.btn:active { transform: translateY(1px); }
.btn:disabled { opacity: 0.55; cursor: not-allowed; background: #f1f5f9; color: #a0aec0; border-color: #e2e8f0; }
.btn.primary { background: #3182ce; color: #fff; border-color: #2b6cb0; }
.btn.primary:hover:not(:disabled) { background: #2b6cb0; }
.btn.danger { background: #e53e3e; color: #fff; border-color: #c53030; }
.btn.danger:hover:not(:disabled) { background: #c53030; }
.btn-group { margin-bottom: 12px; display: flex; flex-wrap: wrap; gap: 8px; }
.camera-box { border: 1px solid #dde2e6; border-radius: 8px; background: #000; min-height: 240px; display: flex; align-items: center; justify-content: center; color: #718096; font-size: 14px; overflow: hidden; }
.camera-box img { max-width: 100%; max-height: 320px; display: none; }
.camera-box img.ready { display: block; }
.plant-card { border: 1px solid #dde2e6; border-radius: 8px; padding: 12px; background: #fff; }
.plant-card h3 { font-size: 14px; color: #4a5568; margin-bottom: 8px; }
.plant-field { font-size: 13px; margin-bottom: 4px; }
.plant-field .label { color: #718096; }
.plant-field .value { font-weight: 600; color: #2d3748; }
.plant-field .value.unknown { color: #a0aec0; }
.sensor-row { display: flex; justify-content: space-between; padding: 6px 0; border-bottom: 1px solid #f1f5f9; }
.sensor-row:last-child { border-bottom: none; }
.sensor-name { color: #718096; font-size: 13px; }
.sensor-value { font-weight: 600; color: #2d3748; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
.sensor-stale { color: #a0aec0; font-size: 12px; margin-top: 4px; }
.alert { padding: 10px 14px; border-radius: 6px; margin-bottom: 12px; font-size: 13px; font-weight: 600; display: none; }
.alert.smoke { background: #fff5f5; border: 1px solid #feb2b2; color: #742a2a; }
.alert.flame { background: #fff5f5; border: 1px solid #feb2b2; color: #742a2a; }
.alert.temp { background: #fffaf0; border: 1px solid #f6e05e; color: #744210; }
.alert.visible { display: block; }
.event-log { border: 1px solid #dde2e6; border-radius: 8px; background: #fff; max-height: 300px; overflow-y: auto; font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
.event-entry { padding: 6px 10px; border-bottom: 1px solid #f1f5f9; }
.event-entry:last-child { border-bottom: none; }
.event-time { color: #718096; margin-right: 8px; }
.warning-note { background: #fffaf0; border: 1px solid #f6e05e; border-radius: 6px; padding: 10px 14px; font-size: 13px; color: #744210; margin-top: 8px; }
.muted { color: #718096; font-size: 13px; }
.command-result { margin-top: 8px; padding: 8px 12px; border-radius: 6px; font-size: 13px; font-weight: 600; display: none; }
.command-result.sent { background: #bee3f8; color: #2c5282; border: 1px solid #63b3ed; }
.command-result.acked { background: #c6f6d5; color: #22543d; border: 1px solid #68d391; }
.command-result.done { background: #c6f6d5; color: #22543d; border: 1px solid #68d391; }
.command-result.error { background: #fed7d7; color: #742a2a; border: 1px solid #fc8181; }
.command-result.notimpl { background: #e2e8f0; color: #718096; border: 1px solid #cbd5e0; }
.command-result.visible { display: block; }
</style>
</head><body><h1>AgriGuard Bench Dashboard</h1>
<div id="conn-banner" class="banner disconnected">Arduino disconnected</div>

<div class="card">
  <h2>Robot Status</h2>
  <div id="robot-status" class="status-badge status-idle">IDLE</div>
</div>

<div class="card">
  <h2>Controls</h2>
  <div class="btn-group">
    <button id="btn-patrol" class="btn" disabled title="Not implemented yet">Start Patrol - Not implemented yet</button>
    <button id="btn-arm" class="btn primary" title="Arm the controller (required before pump test)">Arm</button>
    <button id="btn-reset" class="btn" title="Clear the STOP latch">Reset Latch</button>
    <button id="btn-stop" class="btn primary">Stop</button>
    <button id="btn-estop" class="btn danger">Emergency Stop</button>
    <button id="btn-water" class="btn" title="Water pump test - 200ms pulse (requires Arm)">Water Test (200ms)</button>
    <button id="btn-treat" class="btn" title="Treatment pump test - 200ms pulse (requires Arm)">Treat Test (200ms)</button>
  </div>
  <div class="warning-note">Emergency Stop is a network/software STOP - not a guaranteed hardware emergency stop. Use the physical pump-power disconnect for real emergencies.</div>
  <div id="cmd-result" class="command-result"></div>
</div>

<div class="card">
  <h2>Camera</h2>
  <div class="camera-box" id="camera-box">
    <span class="camera-placeholder">No image yet</span>
    <img id="camera-img" />
  </div>
  <div class="muted">Camera image refreshes every 2 seconds. Placeholder shown until the first image is available.</div>
</div><div class="card">
  <h2>Plant Cards (Not Implemented)</h2>
  <div class="grid-3" id="plants-container">
    <div class="plant-card">
      <h3>Plant 1</h3>
      <div class="plant-field"><span class="label">Photo:</span> <span class="value unknown">No image</span></div>
      <div class="plant-field"><span class="label">Health:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Soil moisture:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Last inspection:</span> <span class="value unknown">-</span></div>
      <div class="plant-field"><span class="label">Last action:</span> <span class="value unknown">NOT IMPLEMENTED</span></div>
      <div class="plant-field"><span class="label">Ripe tomato:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Alerts:</span> <span class="value unknown">-</span></div>
    </div>
    <div class="plant-card">
      <h3>Plant 2</h3>
      <div class="plant-field"><span class="label">Photo:</span> <span class="value unknown">No image</span></div>
      <div class="plant-field"><span class="label">Health:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Soil moisture:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Last inspection:</span> <span class="value unknown">-</span></div>
      <div class="plant-field"><span class="label">Last action:</span> <span class="value unknown">NOT IMPLEMENTED</span></div>
      <div class="plant-field"><span class="label">Ripe tomato:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Alerts:</span> <span class="value unknown">-</span></div>
    </div>
    <div class="plant-card">
      <h3>Plant 3</h3>
      <div class="plant-field"><span class="label">Photo:</span> <span class="value unknown">No image</span></div>
      <div class="plant-field"><span class="label">Health:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Soil moisture:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Last inspection:</span> <span class="value unknown">-</span></div>
      <div class="plant-field"><span class="label">Last action:</span> <span class="value unknown">NOT IMPLEMENTED</span></div>
      <div class="plant-field"><span class="label">Ripe tomato:</span> <span class="value unknown">UNKNOWN</span></div>
      <div class="plant-field"><span class="label">Alerts:</span> <span class="value unknown">-</span></div>
    </div>
  </div>
</div>

<div class="card">
  <h2>Sensor Readings</h2>
  <div class="grid-2" id="sensors-container">
    <div class="sensor-row"><span class="sensor-name">MQ-2 (smoke proxy)</span><span class="sensor-value" id="s-mq2">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Flame</span><span class="sensor-value" id="s-flame">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Temperature (DHT22)</span><span class="sensor-value" id="s-temp">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Humidity (DHT22)</span><span class="sensor-value" id="s-hum">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Soil moisture</span><span class="sensor-value unknown">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Water level</span><span class="sensor-value unknown">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">Battery / power</span><span class="sensor-value unknown">UNKNOWN</span></div>
    <div class="sensor-row"><span class="sensor-name">ToF distances</span><span class="sensor-value unknown">UNKNOWN</span></div>
  </div>
  <span id="sensors-stale" class="sensor-stale"></span>
</div>

<div id="alerts-container" class="card">
  <h2>Safety Alerts</h2>
  <div id="alert-smoke" class="alert smoke">SMOKE DETECTED - MQ-2 reading above threshold</div>
  <div id="alert-flame" class="alert flame">FLAME DETECTED - Flame reading above threshold</div>
  <div id="alert-temp" class="alert temp">HIGH TEMPERATURE - DHT22 reading above threshold</div>
  <div id="alert-water" class="alert">LOW WATER - Water level sensor not implemented</div>
  <div id="alert-pump" class="alert">PUMP RUNTIME LIMIT - Not implemented</div>
  <div id="alert-obstacle" class="alert">OBSTACLE STOP - Not implemented</div>
</div>

<div class="card">
  <h2>Event Log</h2>
  <div class="event-log" id="event-log"></div>
</div>

<div class="card">
  <h2>Mission Summary</h2>
  <div class="grid-2" id="mission-container">
    <div class="sensor-row"><span class="sensor-name">Plants inspected</span><span class="sensor-value unknown">0 - NOT IMPLEMENTED</span></div>
    <div class="sensor-row"><span class="sensor-name">Plants watered</span><span class="sensor-value unknown">0 - NOT IMPLEMENTED</span></div>
    <div class="sensor-row"><span class="sensor-name">Plants sprayed</span><span class="sensor-value unknown">0 - NOT IMPLEMENTED</span></div>
    <div class="sensor-row"><span class="sensor-name">Tomatoes picked</span><span class="sensor-value unknown">0 - NOT IMPLEMENTED</span></div>
    <div class="sensor-row"><span class="sensor-name">Mission status</span><span class="sensor-value unknown">NOT STARTED</span></div>
  </div>
</div><script>
function fmtTs(ts){ if(!ts) return '-'; let d=new Date(ts*1000); return d.toLocaleTimeString(); }
function esc(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function addLogEntry(msg){ let el=document.getElementById('event-log'); let div=document.createElement('div'); div.className='event-entry'; div.innerHTML='<span class="event-time">'+fmtTs(Date.now()/1000)+'</span>'+esc(msg); el.insertBefore(div, el.firstChild); while(el.children.length>200) el.removeChild(el.lastChild); }
function showResult(kind,msg){ let r=document.getElementById('cmd-result'); r.className='command-result '+kind+' visible'; r.textContent=msg; setTimeout(function(){r.className='command-result';}, 4000); }
function updateUI(st){ let banner=document.getElementById('conn-banner'); let rb=document.getElementById('robot-status'); let btnStop=document.getElementById('btn-stop'); let btnEstop=document.getElementById('btn-estop'); let btnWater=document.getElementById('btn-water'); let btnTreat=document.getElementById('btn-treat'); let btnArm=document.getElementById('btn-arm'); let btnReset=document.getElementById('btn-reset'); let btnPatrol=document.getElementById('btn-patrol'); if(st.connected){ banner.className='banner connected'; banner.textContent='Arduino connected'+(st.armed?' - ARMED':' - disarmed'); rb.className='status-badge status-'+(st.robot_status||'IDLE').toLowerCase().replace(/ /g,'-'); rb.textContent=st.robot_status||'IDLE'; btnStop.disabled=false; btnEstop.disabled=false; btnArm.disabled=false; btnReset.disabled=false; btnWater.disabled=!st.armed; btnTreat.disabled=!st.armed; btnPatrol.disabled=true; } else { banner.className='banner disconnected'; banner.textContent='Arduino disconnected - '+(st.port_path||'')+(st.last_open_error?(' ('+st.last_open_error+')'):''); rb.className='status-badge status-error'; rb.textContent='ERROR'; btnStop.disabled=true; btnEstop.disabled=true; btnArm.disabled=true; btnReset.disabled=true; btnWater.disabled=true; btnTreat.disabled=true; btnPatrol.disabled=true; } let s=st.sensors||{}; document.getElementById('s-mq2').textContent=s.mq2!==null?String(s.mq2):'UNKNOWN'; document.getElementById('s-flame').textContent=s.flame!==null?String(s.flame):'UNKNOWN'; document.getElementById('s-temp').textContent=s.temperature!==null?String(s.temperature)+'  degC':'UNKNOWN'; document.getElementById('s-hum').textContent=s.humidity!==null?String(s.humidity)+' %':'UNKNOWN'; let staleEl=document.getElementById('sensors-stale'); if(st.stale){ staleEl.textContent='STALE - readings from last successful serial read'; } else { staleEl.textContent=''; } if(s.mq2!==null && s.mq2>700){ document.getElementById('alert-smoke').classList.add('visible'); } else { document.getElementById('alert-smoke').classList.remove('visible'); } if(s.flame!==null && s.flame>700){ document.getElementById('alert-flame').classList.add('visible'); } else { document.getElementById('alert-flame').classList.remove('visible'); } if(s.temperature!==null && s.temperature>35){ document.getElementById('alert-temp').classList.add('visible'); } else { document.getElementById('alert-temp').classList.remove('visible'); } }
async function refresh(){ try{ let r=await fetch('/api/status'); let st=await r.json(); updateUI(st); }catch(e){} }
async function sendCmd(cmd){ let resultEl=document.getElementById('cmd-result'); resultEl.className='command-result'; resultEl.textContent=''; try{ let r=await fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd})}); let j=await r.json(); if(j.status==='SENT'){ showResult('sent','Command sent: '+esc(j.command)); addLogEntry('Sent: '+esc(j.command)); } else if(j.status==='ACKED'){ showResult('acked','Command acknowledged by Arduino: '+esc(j.command)); addLogEntry('ACK: '+esc(j.command)); } else if(j.status==='NOT IMPLEMENTED'){ showResult('notimpl','Action not implemented'); addLogEntry('Not implemented: '+esc(j.command)); } else { showResult('error','Error: '+esc(j.error||'Unknown error')); addLogEntry('Error: '+esc(j.error||'Unknown error')); } }catch(e){ showResult('error','Request failed: '+esc(String(e))); addLogEntry('Request failed: '+esc(String(e))); } refresh(); }
document.getElementById('btn-arm').onclick=function(){ sendCmd('ARM'); };
document.getElementById('btn-reset').onclick=function(){ sendCmd('RESET'); };
document.getElementById('btn-stop').onclick=function(){ sendCmd('STOP'); };
document.getElementById('btn-estop').onclick=function(){ sendCmd('STOP'); };
document.getElementById('btn-water').onclick=function(){ sendCmd('WATER,200'); };
document.getElementById('btn-treat').onclick=function(){ sendCmd('TREAT,200'); };
setInterval(refresh,1000); refresh();
function refreshCamera(){ fetch('/api/camera/latest',{method:'HEAD'}).then(function(r){ if(r.ok){ let img=document.getElementById('camera-img'); img.src='/api/camera/latest?t='+Date.now(); img.className='ready'; let placeholder=document.querySelector('#camera-box .camera-placeholder'); placeholder.style.display='none'; } else { let placeholder=document.querySelector('#camera-box .camera-placeholder'); placeholder.style.display='block'; let img=document.getElementById('camera-img'); img.className=''; } }).catch(function(){ let placeholder=document.querySelector('#camera-box .camera-placeholder'); placeholder.style.display='block'; let img=document.getElementById('camera-img'); img.className=''; }); }
setInterval(refreshCamera,2000); refreshCamera();
</script>'''
@app.get('/api/status')
def status():
    with lock:
        connected = port is not None
        stale = (time.time() - last_rx > 3) if last_rx else True
        events = list(log)
        s = dict(sensors)
        rs = robot_status
        ps = {k: dict(v) for k, v in pump_state.items()}
        age = (time.time() - last_rx) if last_rx else None
        ticks = worker_ticks
        oerr = last_open_error
        port_path = os.getenv('AGRIGUARD_PORT', '/dev/ttyUSB0')
        ar = armed
    return jsonify(connected=connected, stale=stale, robot_status=rs,
                   pump_state=ps, sensors=s, events=events,
                   last_rx_age=age, worker_ticks=ticks,
                   last_open_error=oerr, port_path=port_path, armed=ar,
                   camera_available=bool(os.path.exists(CAPTURE_DIR) and os.listdir(CAPTURE_DIR)))


@app.get('/api/sensors')
def sensors_api():
    with lock:
        s = dict(sensors)
    return jsonify(s)


@app.get('/api/plants')
def plants():
    out = []
    for i in range(1, 4):
        out.append({"id": i, "name": "Plant %d" % i, "photo": None,
                    "health": "UNKNOWN", "soil_moisture": "UNKNOWN",
                    "last_inspection": None, "last_action": "NOT IMPLEMENTED",
                    "ripe_tomato": "UNKNOWN", "alerts": []})
    return jsonify(out)


@app.get('/api/mission')
def mission():
    return jsonify({"plants_inspected": 0, "plants_watered": 0,
                    "plants_sprayed": 0, "tomatoes_picked": 0,
                    "status": "NOT STARTED"})


@app.get('/api/camera/latest')
def camera_latest():
    if not os.path.exists(CAPTURE_DIR) or not os.listdir(CAPTURE_DIR):
        abort(404)
    files = sorted(os.listdir(CAPTURE_DIR),
                   key=lambda f: os.path.getmtime(os.path.join(CAPTURE_DIR, f)),
                   reverse=True)
    latest = os.path.join(CAPTURE_DIR, files[0])
    return send_file(latest, mimetype='image/jpeg')
@app.post('/api/command')
def command():
    origin = request.headers.get('Origin')
    if not origin or urlsplit(origin).netloc != request.host:
        return jsonify(error='Same origin required'), 403
    cmd = (request.get_json(silent=True) or {}).get('command')
    if cmd not in {'ARM', 'STOP', 'RESET', 'WATER,200', 'TREAT,200'}:
        return jsonify(error='Unsupported command'), 400
    with lock:
        if port is None:
            return jsonify(error='Serial port not open: ' + (last_open_error or ('cannot open ' + os.getenv('AGRIGUARD_PORT', '/dev/ttyUSB0')))), 503
        if last_rx and time.time() - last_rx > 3:
            return jsonify(error='Serial stale: no Arduino reply for %.1fs' % (time.time() - last_rx)), 503
        p = port
    try:
        with serial_write_lock:
            p.write((cmd + '\n').encode('ascii'))
        pump_key = None
        if cmd == 'WATER,200':
            pump_key = 'water'
        elif cmd == 'TREAT,200':
            pump_key = 'treat'
        if pump_key:
            with lock:
                pump_state[pump_key]["status"] = "SENT"
                pump_state[pump_key]["last_command_ts"] = time.time()
        return jsonify(status='SENT', command=cmd), 202
    except (serial.SerialException, OSError):
        return jsonify(error='Write failed'), 503
if __name__=='__main__':
    worker_thread = threading.Thread(target=worker, daemon=True)
    worker_thread.start()
    try:
        app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
    except KeyboardInterrupt:
        pass
    finally:
        print('shutting down: closing serial port...', flush=True)
        stop_event.set()
        worker_thread.join(timeout=5)
        with lock:
            if port is not None:
                try:
                    port.close()
                except Exception:
                    pass
                port = None
        print('shutdown complete', flush=True)
