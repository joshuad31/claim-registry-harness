// Claim Registry - NotebookLM lane runner (v9).
//
// Paste this into each notebook tab (one tab per notebook copy). Every tab becomes a "lane":
// it takes the next question from the shared queue, types it into the chat box, waits for the
// finished answer card, and saves {query, answer, lane, times} as one JSON file per question.
// The six tabs coordinate through IndexedDB, which is shared and transactional across tabs of
// the same site, so no question is ever claimed twice.
//
// Questions come from <answers folder>/queue/Qnnnn.json files ({"qid","attempt","text"}), or
// from CRL_push([...]). Answers go to <answers folder>/Qnnnn-A01.json. If the browser has lost
// permission to the folder, answers wait in localStorage and CRL_dump() returns them, so the
// operator can collect them without asking the person for anything.
//
// Lessons built in (each one cost a live run):
//  * the chat box is textarea[aria-label="Query box"]; the first textarea on the page is the
//    "Discover sources" web-search box, which must never receive a question;
//  * localStorage is not consistent across tabs fast enough for claiming; IndexedDB is;
//  * one localStorage key per pending answer, so two tabs never overwrite each other;
//  * the collapsible "Thoughts" panel is page chrome, not part of the answer;
//  * after a browser restart, CRL_recover() re-reads answers that were already generated;
//  * a lane that cannot find its chat pair must release the claim (twice) and then record a
//    FAILED answer, instead of holding the claim forever and wedging until MAX_GEN_MS;
//  * a page that has lost its chat (wrong notebook, wedged tab) cannot answer anything: fail
//    that question quickly so the driver's backlog is released and the relay can re-ask it;
//  * questions may contain markdown (e.g. backticks around filenames). NotebookLM renders the user
//    message WITHOUT those characters, so pair matching must strip markdown on both sides or every
//    such question fails with 'query not visible 60 s after submit'.
(() => {
if (window.CRL) {
  clearInterval(window.CRL.timer);
  if (window.CRL.observer) window.CRL.observer.disconnect();
}
const LANES = window.CRL_LANES || JSON.parse(localStorage.getItem('crl_lanes') || '{}');
const nbId = (location.pathname.match(/notebook\/([0-9a-f-]+)/) || [])[1];
const lane = LANES[nbId] || ('nb-' + (nbId || 'unknown').slice(0, 8));
const LS = localStorage;
const jget = (k, d) => { try { const v = LS.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } };
const jset = (k, v) => LS.setItem(k, JSON.stringify(v));
const norm = s => (s || '').replace(/\s+/g, ' ').trim();
const clean = s => norm((s || '').replace(/[`*_~]+/g, ''));
const now = () => new Date().toISOString();
const captured = k => LS.getItem('crl_wrote:' + k + '.json') || LS.getItem('crl_pend:' + k + '.json');
const OPT = window.CRL_OPTIONS || {};
const duration = (key, seconds) => Number.isFinite(Number(OPT[key])) && Number(OPT[key]) > 0 ? Number(OPT[key]) * 1000 : seconds * 1000;
const MAX_GEN_MS = duration('max_generation_seconds', 720);
const RECOVERY_MS = duration('recovery_wait_seconds', 60);
const IDLE_MS = duration('busy_chat_timeout_seconds', 720);
const SUBMIT_MS = duration('submit_wait_seconds', 60);
const STABLE_MS = duration('answer_stable_seconds', 3);
const open = () => new Promise((res, rej) => { const r = indexedDB.open('crl', 1); r.onupgradeneeded = () => r.result.createObjectStore('kv'); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
const idbGet = async k => { const db = await open(); return new Promise(res => { const tx = db.transaction('kv'); const t = tx.objectStore('kv').get(k); t.onsuccess = () => res(t.result); t.onerror = () => res(null); tx.oncomplete = tx.onabort = () => db.close(); }); };
window.CRL_tx = async fn => { const db = await open(); return new Promise((res, rej) => { const t = db.transaction('kv', 'readwrite'); const s = t.objectStore('kv'); let out; const g1 = s.get('jobs'), g2 = s.get('claims'); let n = 0; const go = () => { if (++n < 2) return; const jobs = g1.result || [], claims = g2.result || {}; out = fn(jobs, claims); s.put(jobs, 'jobs'); s.put(claims, 'claims'); }; g1.onsuccess = go; g2.onsuccess = go; t.oncomplete = () => { db.close(); res(out); }; t.onerror = t.onabort = () => { db.close(); rej(t.error); }; }); };
window.CRL_push = newJobs => window.CRL_tx((jobs, claims) => { const have = new Set(jobs.map(j => j.qid + '-' + (j.attempt || 'A01'))); let added = 0; for (const j of newJobs) { const k = j.qid + '-' + (j.attempt || 'A01'); if (!have.has(k)) { jobs.push(j); have.add(k); added++; } } return { added, jobs: jobs.length, claimed: Object.keys(claims).length }; });
window.CRL_unclaimed = () => window.CRL_tx((jobs, claims) => jobs.filter(j => {
  const k = j.qid + '-' + (j.attempt || 'A01'); return !claims[k] && !captured(k);
}).length);
async function folder() { const d = await idbGet('inbox'); if (!d) return null; try { return (await d.queryPermission({ mode: 'readwrite' })) === 'granted' ? d : null; } catch (e) { return null; } }

const C = window.CRL = {
  lane, nbId, state: 'FREE', job: null, pairEl: null, lastText: null, stableSince: null,
  busy: false, log: [], recoveryQueue: [], idleSince: null, pendingRecord: null, version: 'v9',
  note(m) { this.log.push(now() + ' ' + m); if (this.log.length > 50) this.log.shift(); },
  pub(extra) { jset('crl_lane:' + lane, Object.assign({ state: this.state, qid: this.job && this.job.qid, ts: now(), url: location.href,
    waiting_seconds: this.idleSince === null ? 0 : Math.round((Date.now() - this.idleSince) / 1000),
    generation_seconds: this.job && this.job.submit_wall ? Math.round((Date.now() - this.job.submit_wall) / 1000) : 0,
    err: this.blockedReason || null },
    this.job ? { submitted_at: this.job.submitted_at } : {}, extra || {})); },
  pairs() { return [...document.querySelectorAll('.chat-message-pair')]; },
  userText(p) { const u = p.querySelector('.from-user-container'); return u ? u.innerText : ''; },
  modelMsg(p) { const ms = p.querySelectorAll('chat-message'); return ms.length > 1 ? ms[ms.length - 1] : null; },
  finished(p) { const m = this.modelMsg(p); return !!(m && m.querySelector('button[aria-label="Copy model response to clipboard"]')); },
  answerText(p) { const m = this.modelMsg(p); if (!m) return ''; const el = m.querySelector('.to-user-message-inner-content .message-text-content') || m.querySelector('.to-user-message-inner-content'); return el ? el.innerText.replace(/^\s*Thoughts\s*\n(?:[\s\S]*?\n)?\s*expand_(more|less)\s*\n/, '') : ''; },
  busyChat() { const ps = this.pairs(); if (!ps.length) return false; const p = ps[ps.length - 1]; return !this.modelMsg(p) || !this.finished(p); },
  matchingPairs(q) { const key = clean(q); return key ? this.pairs().filter(p => clean(this.userText(p)).startsWith(key)) : []; },
  findPair(q) { const ps = this.matchingPairs(q); const baseline = this.job ? (this.job.baseline_matches || 0) : 0; return ps.length > baseline ? ps[ps.length - 1] : null; },
  async updateClaim(job, fields) { const key = job.qid + '-' + (job.attempt || 'A01'); await window.CRL_tx((jobs, claims) => { if (claims[key]) Object.assign(claims[key], fields); }); },
  async pullFolder() {
    const dir = await folder(); if (!dir) return 0;
    let qd; try { qd = await dir.getDirectoryHandle('queue'); } catch (e) { return 0; }
    try { await qd.getFileHandle('STOP'); LS.setItem('crl_stop', 'true'); } catch (e) {}
    const jobs = [];
    for await (const [name, h] of qd.entries()) if (h.kind === 'file' && /^Q\d+(-A\d+)?\.json$/.test(name)) { try { const j = JSON.parse(await (await h.getFile()).text()); if (j.qid && j.text) jobs.push(j); } catch (e) {} }
    jobs.sort((a, b) => (a.qid + (a.attempt || '')) < (b.qid + (b.attempt || '')) ? -1 : 1);
    return jobs.length ? (await window.CRL_push(jobs)).added : 0;
  },
  async claim() {
    try { await this.pullFolder(); } catch (e) { this.note('pull ' + e.message); }
    return window.CRL_tx((jobs, claims) => { for (const j of jobs) { const k = j.qid + '-' + (j.attempt || 'A01'); if (claims[k] || captured(k) || (j.lane && j.lane !== lane)) continue; claims[k] = { lane, at: now() }; return Object.assign({}, j); } return null; });
  },
  async submit(job) {
    const ta = document.querySelector('textarea[aria-label="Query box"]');
    if (!ta) throw new Error('no chat query box');
    ta.focus(); ta.select(); document.execCommand('insertText', false, job.text);
    if (norm(ta.value) !== norm(job.text)) { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(ta, job.text); ta.dispatchEvent(new Event('input', { bubbles: true })); }
    await new Promise(r => setTimeout(r, 500));
    const btn = ta.closest('form') && ta.closest('form').querySelector('button[aria-label="Submit"]');
    if (!btn) throw new Error('no submit button in chat form');
    if (btn.disabled) throw new Error('chat submit disabled');
    job.submitted_at = now(); job.submit_wall = Date.now();
    job.baseline_matches = this.matchingPairs(job.text).length;
    await this.updateClaim(job, { submitted_at: job.submitted_at, submit_wall: job.submit_wall,
      baseline_matches: job.baseline_matches, phase: 'SUBMITTING' });
    btn.click();
  },
  async writeOut(rec) { LS.setItem('crl_pend:' + rec.qid + '-' + rec.attempt + '.json', JSON.stringify(rec, null, 1));
    try { await this.flush(); } catch (e) { this.note('flush ' + e.message); } },
  async capture(rec) {
    this.pendingRecord = rec; this.state = 'CAPTURING'; this.pub();
    // Do not release the job unless its result has reached durable browser storage or disk.
    await this.writeOut(rec);
    this.pendingRecord = null; this.job = null; this.pairEl = null; this.state = 'FREE';
    this.lastText = null; this.stableSince = null; this.pub({ last: rec.qid, outcome: rec.outcome });
  },
  async failJob(job, reason, outcome) {
    // A question the lane cannot even be asked must become a recorded answer, not a held claim:
    // the driver then frees its backlog slot and the relay can re-ask it (A02) on another lane.
      const rec = { run_id: jget('crl_run', 'UNSET'), qid: job.qid, attempt: job.attempt || 'A01', lane,
        notebook_url: location.href.split('?')[0], query: job.text, query_seen_in_user_message: false,
        submitted_at: job.submitted_at || now(), captured_at: now(), outcome: outcome || 'FAILED',
        generation_seconds: job.submit_wall ? Math.round((Date.now() - job.submit_wall) / 1000) : 0,
        capture_method: 'lane-runner v9: the lane could not complete this question',
        answer_chars: 0, answer: '', contains_tool_output: false, requested_sources: [],
        answer_names_requested_source: false, note: reason };
      await this.capture(rec);
      this.note('failed ' + job.qid + ' (' + reason + ')');
    // keep the claim: it stops this tab (and the others) re-claiming a question this page cannot ask
    this.pub({ err: reason, failed: true });
  },
  async retryOrFail(job, reason) {
    const key = job.qid + '-' + (job.attempt || 'A01');
    const n = Number(LS.getItem('crl_fail:' + key) || 0) + 1;
    LS.setItem('crl_fail:' + key, String(n));
    this.note('release ' + key + ' (' + reason + '), try ' + n);
    if (n >= 2) { await this.failJob(job, reason + ' (failed twice)'); return; }
    await window.CRL_tx((jobs, claims) => { delete claims[key]; });
    this.job = null; this.pairEl = null; this.state = 'FREE'; this.pub({ err: reason });
  },
  async flush() {
    const keys = []; for (let i = 0; i < LS.length; i++) { const k = LS.key(i); if (k && k.startsWith('crl_pend:')) keys.push(k); }
    if (!keys.length) return 0; const dir = await folder(); if (!dir) return -1;
    let n = 0;
    for (const k of keys) { const body = LS.getItem(k); if (!body) continue; const name = k.slice(9); const fh = await dir.getFileHandle(name, { create: true }); const w = await fh.createWritable(); await w.write(body); await w.close(); LS.removeItem(k); LS.setItem('crl_wrote:' + name, now()); n++; }
    return n;
  },
  async tick() {
    if (this.busy) return; this.busy = true;
    try {
      if (this.state === 'CAPTURING') { if (this.pendingRecord) await this.capture(this.pendingRecord); return; }
      if (this.state === 'RECOVERY_REQUIRED' || this.state === 'BLOCKED') { this.pub({ note: 'unfinished chat needs driver recovery' }); return; }
      if ((this.state === 'FREE' || this.state === 'WAITING_CHAT') && this.recoveryQueue.length) {
        const item = this.recoveryQueue.shift(); this.job = item; this.recoveryStarted = Date.now();
        this.job.recovery_deadline = Math.max(this.job.submit_wall + MAX_GEN_MS, this.recoveryStarted + RECOVERY_MS);
        this.state = 'RECOVERING';
      }
      if (this.state === 'RECOVERING') {
        const p = this.findPair(this.job.text);
        if (p) { this.pairEl = p; this.state = 'GENERATING'; this.lastText = null; this.stableSince = null; this.pub({ note: 'recapture after restart' }); }
        else if (Date.now() - this.recoveryStarted >= RECOVERY_MS) {
          await this.failJob(this.job, 'RECOVERY_MISSING_TURN: submitted question absent after reload; recorded incomplete without resending this attempt', 'INCOMPLETE');
        } else this.pub({ note: 'waiting for submitted chat turn to reappear after reload' });
        return;
      }
      if (this.state === 'FREE' || this.state === 'WAITING_CHAT') {
        if (jget('crl_stop', false)) { this.pub({ stopped: true }); return; }
        if (this.busyChat()) {
          if (this.idleSince === null) this.idleSince = Date.now();
          this.state = Date.now() - this.idleSince >= IDLE_MS ? 'RECOVERY_REQUIRED' : 'WAITING_CHAT';
          this.pub({ note: 'unfinished previous chat prevents a new question' }); return;
        }
        this.state = 'FREE'; this.idleSince = null;
        const job = await this.claim(); if (!job) { this.pub(); return; }
        this.job = job; this.state = 'RESERVED'; this.pub();
        try { await this.submit(job); } catch (e) {
          this.note('submit error ' + e.message);
          await this.retryOrFail(job, e.message);
          return;
        }
        this.state = 'SUBMITTING'; this.pub(); return;
      }
      if (this.state === 'SUBMITTING') {
        const p = this.findPair(this.job.text);
        if (p) { this.pairEl = p; this.state = 'GENERATING'; this.lastText = null; this.stableSince = null; this.pub(); }
        else if (Date.now() - this.job.submit_wall > SUBMIT_MS) {
          // The click may have reached the server. Record uncertainty rather than duplicate a send.
          await this.failJob(this.job, 'SUBMIT_MISSING_TURN: query not visible after submit; not resent', 'INCOMPLETE');
        }
        return;
      }
      if (this.state === 'GENERATING') {
        const p = this.pairEl && this.pairEl.isConnected ? this.pairEl : this.findPair(this.job.text);
        if (!p) {
          // Keep waiting while the page settles, but never hold a claim past MAX_GEN_MS: the old
          // code returned here forever, so its timeout never fired and the lane wedged.
          if (Date.now() > (this.job.recovery_deadline || this.job.submit_wall + MAX_GEN_MS)) {
            await this.failJob(this.job, 'answer card not found before MAX_GEN_MS', 'INCOMPLETE');
          } else this.pub({ note: 'pair not found' });
          return;
        }
        this.pairEl = p;
        const txt = this.answerText(p), done = this.finished(p);
        if (done && txt === this.lastText) { if (this.stableSince === null) this.stableSince = Date.now(); }
        else this.stableSince = null;
        this.lastText = txt;
        const timedOut = Date.now() > (this.job.recovery_deadline || this.job.submit_wall + MAX_GEN_MS);
        const stable = done && this.stableSince !== null && Date.now() - this.stableSince >= STABLE_MS;
        if (stable || timedOut) {
          const rec = { run_id: jget('crl_run', 'UNSET'), qid: this.job.qid, attempt: this.job.attempt || 'A01', lane, notebook_url: location.href.split('?')[0],
            query: this.job.text, query_seen_in_user_message: clean(this.userText(p)).startsWith(clean(this.job.text)),
            submitted_at: this.job.submitted_at, captured_at: now(), outcome: stable ? (txt.trim() ? 'COMPLETE' : 'FAILED') : 'INCOMPLETE',
            generation_seconds: Math.round((Date.now() - this.job.submit_wall) / 1000),
            capture_method: 'lane-runner v9: stable completed answer card matching this submitted query', answer_chars: txt.length, answer: txt };
          if (timedOut && !stable) rec.note = 'GENERATION_TIMEOUT: completion and stable text were not confirmed before the generation limit';
          if (this.job.note) rec.note = [rec.note, this.job.note].filter(Boolean).join(' ');
          // Gemini Notebook sometimes pastes its own code-execution "Tool response" blocks into the
          // answer card, presented as file text; some of that text does not match the real file.
          rec.contains_tool_output = /Tool response for|exit_code:|Tool call:default_api/.test(txt);
          // A card holding only unexecuted tool-call text has no answer at all.
          if (/^\s*Tool call:/.test(txt) && txt.length < 3000) rec.outcome = 'FAILED';
          // Off-target check: a long chat can make NotebookLM answer an earlier question instead.
          const wanted = (this.job.text.match(/[\w.@()\-]+\.(?:pdf\.)?(?:md|txt)/g) || []);
          rec.requested_sources = wanted;
          rec.answer_names_requested_source = !wanted.length || wanted.some(f => txt.includes(f) || txt.includes(f.replace(/\.pdf\.md$|\.md$/, '').slice(0, 30)));  // NotebookLM truncates long filenames in citations
          await this.capture(rec);
        } else this.pub({ chars: txt.length });
      }
    } catch (e) { this.note('tick ' + e.message); this.pub({ err: e.message }); }
    finally { this.busy = false; if (this.state === 'FREE') { try { await this.flush(); } catch (e) {} } }
  },
};
// After a browser restart: re-read answers this lane had already submitted but not saved.
window.CRL_recover = async () => {
  const { jobs, cl } = await window.CRL_tx((jobs, cl) => ({ jobs, cl }));
  const lost = Object.entries(cl).filter(([k, v]) => v.lane === lane && !LS.getItem('crl_wrote:' + k + '.json') && !LS.getItem('crl_pend:' + k + '.json'));
  if (!lost.length) return lane + ': nothing to recover';
  for (const [k, v] of lost) {
    const job = Object.assign({}, jobs.find(j => (j.qid + '-' + (j.attempt || 'A01')) === k));
    if (!job.text) {
      // A claim without a queued payload cannot be recovered. Release it so a disk queue can restore it.
      await window.CRL_tx((jobs, claims) => { delete claims[k]; }); C.note('released orphan claim without job ' + k); continue;
    }
    job.submitted_at = v.submitted_at || v.at;
    job.submit_wall = Number(v.submit_wall) || Date.parse(job.submitted_at) || Date.now();
    job.baseline_matches = Number(v.baseline_matches) || 0;
    job.note = 'Recapture after browser restart; this attempt was not resubmitted.';
    C.recoveryQueue.push(job);
  }
  await C.tick();
  return lane + ': recapturing ' + C.recoveryQueue.length + ' queued / ' + (C.job ? C.job.qid : 'no active turn');
};
// Zero-click fallback: return pending (unsaved) answers in pieces small enough for any tool output.
window.CRL_dump = (name, from = 0, size = 900) => { const b = LS.getItem('crl_pend:' + name) || ''; return { name, total: b.length, from, part: b.slice(from, from + size) }; };
C.timer = setInterval(() => C.tick(), 4000);
window.addEventListener('storage', e => { if (e.key === 'crl_stop') C.tick(); });
// Hidden tabs throttle timers to about once a minute, which idles a lane for minutes per answer.
// Any visible tab broadcasts a tick every 3 s; message events reach hidden tabs promptly.
if (window.CRL_bc) { try { window.CRL_bc.close(); } catch (e) {} }
const bc = window.CRL_bc = new BroadcastChannel('crl_tick');
bc.onmessage = () => C.tick();
if (window.CRL_driver) clearInterval(window.CRL_driver);
window.CRL_driver = setInterval(() => { if (!document.hidden) { bc.postMessage(Date.now()); C.tick(); } }, 3000);
C.observer = new MutationObserver(() => { if (['GENERATING', 'SUBMITTING', 'RECOVERING'].includes(C.state) && !C.busy) C.tick(); });
C.observer.observe(document.querySelector('.chat-panel-content') || document.body, { childList: true, subtree: true });
C.pub({ started: now() });
return 'lane runner v9 started: ' + lane;
})()
