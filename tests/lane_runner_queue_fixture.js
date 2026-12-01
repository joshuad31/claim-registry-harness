// Exercise the production claim logic against cached browser jobs, with storage/DOM boundaries stubbed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const values = new Map();
const localStorage = {
  getItem: k => values.get(k) || null, setItem: (k, v) => values.set(k, v),
  removeItem: k => values.delete(k), get length() { return values.size; },
  key: i => [...values.keys()][i],
};
const sandbox = {
  localStorage, location: { pathname: '/notebook/11111111-1111-1111-1111-111111111111' },
  document: { hidden: true, querySelector: () => null, body: {} },
  setInterval: () => 0, clearInterval: () => {},
  MutationObserver: class { observe() {} disconnect() {} },
  BroadcastChannel: class { postMessage() {} close() {} },
  addEventListener: () => {},
};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const jobs = ['Q0001', 'Q0002', 'Q0003'].map(qid => ({ qid, attempt: 'A01', text: 'question' }));
const claims = {};
sandbox.CRL_tx = async fn => fn(jobs, claims);
sandbox.CRL.pullFolder = async () => 0;
localStorage.setItem('crl_wrote:Q0001-A01.json', 'saved');
localStorage.setItem('crl_pend:Q0002-A01.json', 'pending full capture');
(async () => {
  assert.equal(await sandbox.CRL_unclaimed(), 1);
  assert.equal((await sandbox.CRL.claim()).qid, 'Q0003');
  assert.equal(await sandbox.CRL_unclaimed(), 0);
  assert.equal(await sandbox.CRL.claim(), null);
  assert.deepEqual(Object.keys(claims), ['Q0003-A01']);
})().catch(e => { console.error(e); process.exitCode = 1; });
