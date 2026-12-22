// The peers and the signalling of tools/webrtc_interop.sh: node tools/webrtc_interop.mjs <pion-agent> <agent port>
import { spawn, execFile } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import assert from "node:assert/strict";

const [agent, port] = process.argv.slice(2);
const chrome = process.env.CHROME || (process.platform === "darwin"
  ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : "google-chrome");
const dir = mkdtempSync(join(tmpdir(), "fv-webrtc-"));
const proc = spawn(chrome, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`, "--no-first-run",
  "--allow-loopback-in-peer-connection", "--disable-features=WebRtcHideLocalIpsWithMdns", "about:blank"],
  { stdio: ["ignore", "ignore", "pipe"] });
const wsUrl = await new Promise((ok, no) => {
  let b = "";
  proc.stderr.on("data", d => { b += d; const m = b.match(/ws:\/\/\S+/); if (m) ok(m[0]); });
  proc.on("error", no);
  setTimeout(() => no(new Error("Chrome did not start: " + b)), 20000).unref();
});
const ws = new WebSocket(wsUrl);
await new Promise(r => { ws.onopen = r; });
let seq = 0;
const waiting = new Map();
ws.onmessage = e => {
  const m = JSON.parse(e.data), w = waiting.get(m.id);
  if (!w) return;
  waiting.delete(m.id);
  if (m.error) w.no(new Error(JSON.stringify(m.error))); else w.ok(m.result);
};
const send = (method, params, sessionId) => new Promise((ok, no) => {
  waiting.set(++seq, { ok, no });
  ws.send(JSON.stringify({ id: seq, method, params, sessionId }));
});
const { targetId } = await send("Target.createTarget", { url: "about:blank" });
const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });

// Each takes an expression for a JSON string or a promise of one
const inChrome = async expression => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }, sessionId);
  if (r.exceptionDetails) throw new Error("Chrome: " + JSON.stringify(r.exceptionDetails.exception));
  return JSON.parse(r.result.value);
};
const inFarview = expression => new Promise((ok, no) => {
  execFile(agent, ["127.0.0.1", port, "eval:" + expression], { maxBuffer: 1 << 26 }, (err, out) => {
    try { ok(JSON.parse(JSON.parse(out.trim().split("\n").pop()))); } catch (_) { no(new Error("Farview: " + (err || "") + out)); }
  });
});

// Runs in both pages
function peer(me) {
  const pc = new RTCPeerConnection();
  const t = globalThis.t = { pc, me, log: [], want: {}, got: {}, echoed: {}, chans: {}, remote: {}, state: () => pc.connectionState };
  globalThis.onerror = (m, file, line, col, e) => { t.log.push("error: " + m + " " + (e && e.stack || "")); };
  const sum = d => {
    if (typeof d === "string") return "s" + d.length + ":" + d.slice(0, 12) + ":" + [...d].reduce((a, c) => (a * 31 + c.codePointAt(0)) >>> 0, 7);
    const u = new Uint8Array(d);
    return "b" + u.length + ":" + u.reduce((a, c) => (a * 31 + c) >>> 0, 7);
  };
  const bytes = (n, salt) => Uint8Array.from({ length: n }, (_, i) => (i * 31 + (i >> 8) + salt) & 255);
  // Different on every channel, so that data on the wrong one shows
  const messages = label => {
    const salt = [...label].reduce((a, c) => (a * 31 + c.codePointAt(0)) & 255, 7);
    return ["hello " + label, "h\u00e9llo \u4e16\u754c \ud83d\ude80", "", bytes(300, salt), new Uint8Array(0), bytes(262144, salt), label.repeat(20000), "end " + label];
  };
  const wire = (dc, echo) => {
    dc.binaryType = "arraybuffer";
    dc.onclose = () => t.log.push("closed " + dc.label);
    dc.onmessage = e => {
      if (echo) { (t.echoed[dc.label] ||= []).push(sum(e.data)); dc.send(e.data); }
      else (t.got[dc.label] ||= []).push(sum(e.data));
    };
  };
  pc.ondatachannel = e => { t.remote[e.channel.label] = e.channel; wire(e.channel, e.channel.label !== "bulk-" + (me === "chrome" ? "farview" : "chrome")); if (e.channel.label.startsWith("bulk-")) t.bulkIn(e.channel); };
  t.open = (label, init) => {
    const dc = t.chans[label] = pc.createDataChannel(label, init);
    const list = messages(label);
    t.want[label] = list.map(m => sum(typeof m === "string" ? m : m.buffer));
    wire(dc, false);
    dc.onopen = () => { for (const m of list) dc.send(m); };
    return dc;
  };
  t.open(me + "-0");
  t.open(me + "-1", { ordered: false, protocol: "proto-" + me });
  t.agreed = pc.createDataChannel("agreed", { negotiated: true, id: 100 });
  t.agreed.onmessage = e => { t.agreedGot = e.data; };
  t.agreed.onopen = () => t.agreed.send("agreed from " + me);
  // 8 MiB in 16 KiB messages, paced by bufferedAmount
  t.bulk = () => {
    const dc = pc.createDataChannel("bulk-" + me), part = bytes(16384, 0), start = performance.now();
    let left = 512;
    dc.bufferedAmountLowThreshold = 262144;
    const more = () => { while (left > 0 && dc.bufferedAmount < 1048576) { dc.send(part); left--; } };
    dc.onopen = more;
    dc.onbufferedamountlow = more;
    dc.onmessage = e => { t.bulkDone = { ok: e.data === "512 " + sum(part.buffer), left, ms: Math.round(performance.now() - start), said: e.data }; dc.close(); };
    return "true";
  };
  t.bulkIn = dc => {
    let n = 0, all = "";
    dc.onmessage = e => { const s = sum(e.data); if (n++ === 0) all = s; else if (s !== all) all = "damaged"; if (n === 512) dc.send(n + " " + all); };
  };
  t.snapshot = () => JSON.stringify({
    log: t.log, state: pc.connectionState, want: t.want, got: t.got, echoed: t.echoed, agreed: t.agreedGot, bulk: t.bulkDone,
    chans: Object.fromEntries(Object.entries(t.chans).map(([k, d]) => [k, [d.id, d.readyState, d.ordered, d.protocol]])),
    remote: Object.fromEntries(Object.entries(t.remote).map(([k, d]) => [k, [d.id, d.readyState, d.ordered, d.protocol]])),
  });
  return "true";
}
const gathered = `new Promise(r => { const pc = t.pc, f = () => { if (pc.iceGatheringState === "complete") r(JSON.stringify({ type: pc.localDescription.type, sdp: pc.localDescription.sdp })); }; pc.addEventListener("icegatheringstatechange", f); f(); })`;
const until = async (what, both, ok) => {
  let last;
  for (let i = 0; i < 300; i++) {
    last = await both("t.snapshot()");
    if (last.every(ok)) return last;
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(what + " timed out: " + JSON.stringify(last));
};

let code = 0;
try {
  for (const farviewOffers of [true, false]) {
    const name = farviewOffers ? "Farview offers" : "Chrome offers";
    const both = e => Promise.all([inFarview(e), inChrome(e)]);
    await inFarview(`(${peer})("farview")`);
    await inChrome(`(${peer})("chrome")`);
    const [offerer, answerer] = farviewOffers ? [inFarview, inChrome] : [inChrome, inFarview];
    const step = (make, on) => on(`t.pc.${make}().then(d => t.pc.setLocalDescription(d)).then(() => ${gathered})`);
    const take = (d, on) => on(`t.pc.setRemoteDescription(${JSON.stringify(d)}).then(() => "true")`);
    const offer = await step("createOffer", offerer);
    await take(offer, answerer);
    await take(await step("createAnswer", answerer), offerer);

    const done = labels => s => s.state === "connected" && s.agreed && labels.every(l => !(l in s.chans) ||
      (s.got[l] || []).length >= s.want[l].length);
    await until("early channels", both, done(["farview-0", "farview-1", "chrome-0", "chrome-1"]));
    // at the same moment on both sides, now that the association is up
    await both(`(t.open(t.me + "-late"), "true")`);
    const [f, c] = await until("late channels", both, done(["farview-late", "chrome-late"]));
    for (const [us, them, own] of [[f, c, "farview"], [c, f, "chrome"]]) {
      for (const suffix of ["-0", "-1", "-late"]) {
        const label = own + suffix, sorted = list => suffix === "-1" ? [...list].sort() : list;
        assert.deepEqual(sorted(them.echoed[label]), sorted(us.want[label]), name + ": messages on " + label);
        assert.deepEqual(sorted(us.got[label]), sorted(us.want[label]), name + ": echo on " + label);
        assert.deepEqual(us.chans[label], them.remote[label], name + ": both ends of " + label);
      }
    }
    assert.equal(f.agreed, "agreed from chrome");
    assert.equal(c.agreed, "agreed from farview");
    // the offerer sent a=setup:actpass, so the answerer is the DTLS client
    const parity = s => new Set(Object.values(s.chans).map(d => d[0] % 2));
    assert.deepEqual([...parity(f)], [farviewOffers ? 1 : 0], name + ": streams of Farview");
    assert.deepEqual([...parity(c)], [farviewOffers ? 0 : 1], name + ": streams of Chrome");

    // (polled: an awaited promise gets a number of ticks from the agent, not a time)
    await both("t.bulk()");
    const bulk = (await until("bulk", both, s => s.bulk)).map(s => s.bulk);
    assert.ok(bulk.every(b => b.ok && b.left === 0), name + ": bulk " + JSON.stringify(bulk));
    await inFarview(`(t.chans["farview-0"].close(), "true")`);
    await inChrome(`(t.chans["chrome-0"].close(), "true")`);
    await until("close", both, s => s.log.includes("closed farview-0") && s.log.includes("closed chrome-0"));
    await inFarview(`(t.pc.close(), "true")`);
    await until("end of the peer", e => Promise.all([inChrome(e)]), s => s.log.includes("closed chrome-late") && s.log.includes("closed farview-late"));
    await inChrome(`(t.pc.close(), "true")`);
    console.log(`webrtc_interop: ${name}: ok (8 MiB to Chrome in ${bulk[0].ms} ms, to Farview in ${bulk[1].ms} ms)`);
  }
  console.log("webrtc_interop: all ok, " + (await send("Browser.getVersion", {})).product);
} catch (e) {
  console.error("webrtc_interop: " + (e.stack || e));
  code = 1;
}
ws.close();
proc.kill();
await new Promise(r => { proc.on("exit", r); setTimeout(r, 3000); });
rmSync(dir, { recursive: true, force: true, maxRetries: 5 });
process.exit(code);
