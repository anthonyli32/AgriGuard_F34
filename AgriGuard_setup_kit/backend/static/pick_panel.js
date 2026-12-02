/* Pick-sequence panel. Self-injects into the Operator Console; relies on the
   globals S, api, toast, esc defined by index.html. Dry run by default.
   The pick target is the operator-selected plant box (S.opPlant), never a
   transient click on the setup canvas. */
(function () {
  const STAGES = ['CENTER_X', 'LIFT', 'APPROACH', 'TOF_VERIFY', 'CREEP'];
  const card = document.createElement('section');
  card.className = 'card'; card.id = 'pick-card';
  card.innerHTML =
    '<h2>Pick sequence <span class="pill" id="pk-mode">dry run</span></h2>' +
    '<div class="muted small" style="margin-bottom:10px">Uses the selected mapped plant box as the strawberry. Pick one under Autonomous Navigation first. Dry run sends nothing to the robot.</div>' +
    '<div class="stat" style="margin-bottom:10px"><span class="muted">Target</span><b id="pk-target">&mdash;</b></div>' +
    '<div class="stat" style="margin-bottom:10px"><span class="muted">ToF</span><b id="pk-tof">&mdash;</b>' +
    '<span class="muted">Front ToF</span><b id="pk-toff">&mdash;</b>' +
    '<span class="muted">Firmware features</span><b id="pk-caps">&mdash;</b></div>' +
    '<div class="row" style="margin-bottom:10px"><select id="pk-stage">' +
    STAGES.map(s => '<option>' + s + '</option>').join('') +
    '</select><button class="btn" id="pk-eval">Evaluate stage</button></div>' +
    '<div class="row" style="margin-bottom:10px">' +
    '<button class="btn sm" data-teach="lift_y">Teach lift height</button>' +
    '<button class="btn sm" data-teach="approach_h">Teach approach size</button>' +
    '<button class="btn sm" data-teach="grasp_tof">Teach grasp ToF</button></div>' +
    '<div class="hint" id="pk-out"></div><div class="hint" id="pk-cal"></div>' +
    '<div class="row" id="pk-strafe" style="display:none;margin-top:10px"><span class="muted small">Strafe test (wheels raised):</span>' +
    '<button class="btn sm" data-strafe="MOVE,L,150">&#9664; Left</button><button class="btn sm" data-strafe="MOVE,R,150">Right &#9654;</button></div>' +
    '<div class="row" id="pk-exec" style="display:none;margin-top:10px">' +
    '<button class="btn sm primary" id="pk-start">Start</button><button class="btn sm" id="pk-next">Next step</button>' +
    '<button class="btn sm danger" id="pk-abort">Abort</button><span class="muted small" id="pk-stg"></span></div>';
  const mount = document.getElementById('pick-mount');
  // Operator-only UI: never mount into the Demo View (?operator=1 is required).
  if (!mount || !document.body.classList.contains('operator-mode')) return;
  mount.appendChild(card);
  const $$ = id => document.getElementById(id);

  function targetBox() {
    const p = S.opPlant;
    return p && p.box ? p.box : null;
  }
  function renderTarget() {
    const p = S.opPlant;
    $$('pk-target').textContent = p ? (p.name + ' \u00b7 ' + p.id) : 'no plant selected';
  }

  function showDecision(d) {
    if (!d || !d.decision) { $$('pk-out').textContent = d && d.note ? d.note : 'No decision'; return; }
    const i = d.decision.intent;
    let txt = i.kind;
    if (i.kind === 'PULSE') txt += ' ' + i.cmd;
    if (i.kind === 'ARM_JOINTS') txt += ' ' + JSON.stringify(i.targets);
    if (i.kind === 'ABORT') txt += ' ' + i.reason;
    $$('pk-out').textContent = d.decision.stage + ' \u2192 ' + txt + ' \u2014 ' + d.decision.note + (d.note ? ' (' + d.note + ')' : '');
  }
  async function loadCal() {
    const r = await api('/api/pick/calibration');
    if (!r.ok) { $$('pk-cal').textContent = r.data.error || 'Calibration unavailable'; return; }
    const c = r.data.calibration;
    $$('pk-cal').textContent = 'Taught: lift y=' + c.target_y + ', approach h=' + c.approach_box_h + ', grasp ToF=' + c.tof_stop_mm +
      ' mm. Missing for execution: ' + (r.data.missing.length ? r.data.missing.join(', ') : 'none');
  }
  $$('pk-eval').onclick = async () => {
    const r = await api('/api/pick/evaluate', { method: 'POST', json: { stage: $$('pk-stage').value, box: targetBox() } });
    if (r.ok) showDecision(r.data); else toast(r.data.error || 'Failed', 'bad');
  };
  card.addEventListener('click', async ev => {
    const t = ev.target.closest('button[data-teach]');
    if (t) {
      const r = await api('/api/pick/teach', { method: 'POST', json: { what: t.dataset.teach, box: targetBox() } });
      toast(r.ok ? 'Taught ' + t.dataset.teach : (r.data.error || 'Failed'), r.ok ? 'ok' : 'bad'); loadCal(); return;
    }
    const s = ev.target.closest('button[data-strafe]');
    if (s) {
      const r = await api('/api/command', { method: 'POST', json: { command: s.dataset.strafe } });
      toast(r.ok ? 'Sent ' + s.dataset.strafe : (r.data.error || 'Refused'), r.ok ? '' : 'bad');
    }
  });
  async function pickPost(url, body) {
    const r = await api(url, { method: 'POST', json: body || {} });
    if (!r.ok) toast(r.data.error || 'Failed', 'bad');
    else if (r.data.decision) showDecision({ decision: r.data.decision, note: (r.data.sent || []).length ? 'sent ' + r.data.sent.join(' ') : '' });
    refreshState();
  }
  $$('pk-start').onclick = () => pickPost('/api/pick/start', { box: targetBox() });
  $$('pk-next').onclick = () => pickPost('/api/pick/step', { box: targetBox() });
  $$('pk-abort').onclick = () => pickPost('/api/pick/abort');
  async function refreshState() {
    const r = await api('/api/pick/state');
    if (!r.ok) return;
    const on = r.data.exec_enabled;
    $$('pk-mode').textContent = on ? 'step mode' : 'dry run'; $$('pk-mode').className = 'pill ' + (on ? 'amber' : '');
    $$('pk-exec').style.display = on ? 'flex' : 'none';
    $$('pk-stg').textContent = r.data.stage + (r.data.abort_reason ? ' (' + r.data.abort_reason + ')' : '');
  }
  function tick() {
    renderTarget();
    const st = S.st; if (!st) return;
    const t = st.tof;
    $$('pk-tof').textContent = t ? (t.mm + ' mm \u00b7 ' + (t.status === 0 ? 'valid' : 'status ' + t.status) + (t.fresh ? '' : ' \u00b7 stale')) : 'no data';
    const f = st.tof_front;                      // report-only; never used for motion
    $$('pk-toff').textContent = f ? (f.mm + ' mm' + (f.fresh ? '' : ' \u00b7 stale')) : 'not fitted';
    const c = st.caps;
    $$('pk-caps').textContent = c ? ('strafe ' + (c.STRAFE ? 'on' : 'off') + ', ToF ' + (c.TOF ? 'on' : 'off') + ', front ToF ' + (c.FTOF ? 'on' : 'off') + ', arm ' + (c.GRIP ? 'on' : 'off')) : 'unknown';
    const ok = c && c.STRAFE && st.armed && !st.latched && !st.moving;
    $$('pk-strafe').style.display = c && c.STRAFE ? 'flex' : 'none';
    card.querySelectorAll('[data-strafe]').forEach(b => { b.disabled = !ok; });
    const hasTarget = !!targetBox();
    $$('pk-eval').disabled = !hasTarget;
    $$('pk-start').disabled = !hasTarget;
    $$('pk-next').disabled = !hasTarget;
  }
  loadCal(); refreshState(); setInterval(tick, 1000); setInterval(refreshState, 2500);
})();
