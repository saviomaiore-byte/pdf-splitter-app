const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { sha256 } = require('../app/static/email-core.js');

(async () => {
  const original = globalThis.crypto;
  globalThis.crypto = undefined; // Exercise the HTTP-over-LAN fallback.
  try {
    for (const size of [0, 1, 3, 55, 56, 63, 64, 65, 1000, 74587]) {
      const bytes = Uint8Array.from({ length: size }, (_, i) => i % 251);
      const expected = createHash('sha256').update(bytes).digest('hex');
      assert.equal(await sha256(bytes), expected, `length ${size}`);
    }
  } finally {
    globalThis.crypto = original;
  }
  console.log('Email PDF hashing on LAN: PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
