// Chrome baseline for tools/ux_flows.sh. Time real input from pointer down, history from the CDP
// command. The done column is completion of that action, not the Farview client's usable time.
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { withChrome } from "./chrome.mjs";

const [W, H] = [1264, 752];
const flows = process.argv.slice(2).length ? process.argv.slice(2) : ["wikipedia", "mdn", "hn", "github", "github_search"];
const pick = `(needles) => { for (const n of needles.split("|")) { for (const a of document.querySelectorAll("a[href]")) {
  if (!a.href.includes(n) || !/^https?:/.test(a.href) || a.href.split("#")[0] === location.href.split("#")[0]) continue;
  const r = a.getClientRects()[0]; if (!r || r.width < 4 || r.height < 4) continue;
  const x = r.left + Math.min(r.width / 2, 24), y = r.top + Math.min(r.height / 2, 9);
  if (x < 0 || y < 8 || r.right > innerWidth || r.bottom > innerHeight - 8) continue;
  const top = document.elementFromPoint(x, y); if (!top || !(top === a || a.contains(top) || top.closest("a") === a)) continue;
  return { x, y, href: a.href }; } } return null; }`;

// Sample animation frames independently of CDP round trips. Match UxRun::scroll_by's notch,
// cadence, settle window, percentile index and strict frame thresholds.
async function scroll(px, frameId, call, ev, wheel) {
  const { executionContextId } = await call("Page.createIsolatedWorld", { frameId });
  const from = await ev(`(() => {
    const samples = globalThis.samples = [];
    const tick = t => { samples.push(t); globalThis.tickId = requestAnimationFrame(tick); };
    globalThis.tickId = requestAnimationFrame(tick);
    return scrollY;
  })()`, executionContextId);
  let notches = 0;
  const start = performance.now();
  while (notches < 400 && await ev("scrollY") < from + px) {
    await Promise.all([wheel(40), sleep(16)]);
    notches++;
  }
  await sleep(400);
  const [to, times] = await ev("cancelAnimationFrame(tickId); [scrollY, samples]", executionContextId);
  const ms = Math.round(performance.now() - start);
  if (times.length < 2) throw new Error("No animation frames while scrolling");
  const gaps = times.slice(1).map((t, i) => t - times[i]).sort((a, b) => a - b);
  const frames = gaps.length;
  return { from: Math.round(from), to: Math.round(to), ms, notches, frames,
    mean_ms: Math.round((times[frames] - times[0]) / frames), p95_ms: Math.round(gaps[Math.floor(frames * 0.95)]),
    worst_ms: Math.round(gaps[frames - 1]), over_33: gaps.filter(t => t > 33).length, over_50: gaps.filter(t => t > 50).length };
}

async function runFlow(flow, send, listeners) {
  const lines = readFileSync(`tests/ux_flows/${flow}.txt`, "utf8").split("\n");
  const start = lines.find(l => l.startsWith("# start: ")).slice(9).trim();
  const say = obj => console.log("UX " + JSON.stringify({ flow, variant: "chrome", ...obj }));
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const call = (method, params) => send(method, params, sessionId);
  const ev = async (expression, contextId) => {
    const { result, exceptionDetails } = await call("Runtime.evaluate", { expression, contextId, returnByValue: true, awaitPromise: true });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  const mouse = params => call("Input.dispatchMouseEvent", params);
  const wheel = deltaY => mouse({ type: "mouseWheel", x: W / 2, y: H / 2, deltaX: 0, deltaY });
  await call("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 2, mobile: false });
  await call("Page.enable");
  await call("Page.setLifecycleEventsEnabled", { enabled: true });
  const events = [];
  let wake;
  function listen({ method, params, sessionId: source }) {
    // Modifier and middle clicks can create background tabs without an opener.
    // events is reset immediately before each action in this fresh browser.
    const ti = params.targetInfo;
    const tab = method === "Target.targetCreated" && ti.type === "page" && (!ti.openerId || ti.openerId === targetId);
    if (!tab && (source !== sessionId || !method.startsWith("Page."))) return;
    events.push({ method, params, time: performance.now() });
    wake?.();
  }
  // Register before the action; a fast local navigation can commit before its command replies.
  listeners.add(listen);
  const find = (name, matches = () => true) => events.find(e => e.method === name && matches(e.params));
  let t0 = performance.now();
  const ms = e => e ? Math.round(e.time - t0) : -1;
  async function until(read, limit = 15000) {
    let result;
    while (!(result = read()) && performance.now() < t0 + limit) {
      await new Promise(resolve => {
        const timer = setTimeout(resolve, t0 + limit - performance.now());
        wake = () => { clearTimeout(timer); resolve(); };
      });
      wake = null;
    }
    return result;
  }
  const { frameId, loaderId, errorText } = await call("Page.navigate", { url: start });
  const main = p => p.frameId === frameId;
  const commit = () => find("Page.frameNavigated", p => p.frame.id === frameId)
    || find("Page.navigatedWithinDocument", main);
  const ready = () => find("Page.lifecycleEvent", p => main(p) && p.loaderId === loaderId && p.name === "load");
  if (errorText || !await until(ready)) throw new Error(`${flow}: ${errorText || "start page timed out"}`);
  say({ ev: "ready", t: Math.round(performance.now() - t0), url: await ev("location.href") });
  await sleep(1500);
  let blocked;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const [verb, arg = "", a, b] = line.split(/\s+/);
    const nav = verb === "back" || verb === "forward";
    const label = nav ? (arg || verb) : (b || a || verb + " " + arg);
    if (verb === "wait") { if (!blocked) await sleep(Number(arg)); continue; }
    if (["shot", "frames", "noframes"].includes(verb)) {
      say({ ev: "skipped", label, why: "Farview capture directive" });
      continue;
    }
    if (blocked) { say({ ev: "unsupported", label, why: blocked }); continue; }
    if (verb === "scroll") {
      say({ ev: "scroll", label, ...await scroll(Number(arg), frameId, call, ev, wheel) });
      continue;
    }
    if (!nav && !["open", "click", "cmdclick", "middleclick", "longclick", "clickscroll"].includes(verb)) {
      say({ ev: "unsupported", label, why: "Chrome does not implement " + verb });
      if (verb !== "hover_sweep") blocked = "depends on unsupported step " + label;
      continue;
    }
    let target, entry;
    if (nav) {
      const h = await call("Page.getNavigationHistory");
      entry = h.entries[h.currentIndex + (verb === "back" ? -1 : 1)];
      if (!entry) { say({ ev: "error", label, why: "no history there" }); continue; }
    } else if (verb !== "open") {
      const match = () => ev(`(${pick})(${JSON.stringify(arg)})`);
      target = await match();
      for (let k = 0; !target && k < 40; k++) { await wheel(300); await sleep(30); target = await match(); }
      if (!target) { say({ ev: "error", label, why: "no link " + arg }); continue; }
      await mouse({ type: "mouseMoved", x: target.x, y: target.y });
      await sleep(150);
    }
    const from = await ev("location.href");
    events.length = 0;
    t0 = performance.now();
    if (target) {
      const button = verb === "middleclick" ? "middle" : "left";
      const modifiers = verb === "cmdclick" ? (process.platform === "darwin" ? 4 : 2) : 0;
      const point = { x: target.x, y: target.y, button, clickCount: 1, modifiers };
      await mouse({ type: "mousePressed", ...point });
      await sleep(verb === "longclick" ? 650 : 80);
      await mouse({ type: "mouseReleased", ...point });
      if (verb === "clickscroll") for (let k = 0; k < 5; k++) { await sleep(50); await wheel(40); }
    } else if (entry) await call("Page.navigateToHistoryEntry", { entryId: entry.id });
    else await call("Page.navigate", { url: arg });

    const step = { ev: "timeline", label, kind: verb, from, href: target?.href };
    const tab = () => find("Target.targetCreated");
    if (verb === "cmdclick" || verb === "middleclick") {
      const new_tab = ms(await until(tab, 6000));
      say({ ...step, new_tab, done: new_tab, to: await ev("location.href") });
      continue;
    }
    const navigation = await until(() => commit() || tab());
    if (!navigation) { say({ ev: "error", label, why: "no main frame navigation" }); continue; }
    if (navigation.method === "Target.targetCreated") {
      say({ ev: "unsupported", label, why: "link opened in another tab" });
      blocked = "cannot measure the new foreground tab from " + label;
      continue;
    }
    const bfcache = navigation.params.type === "BackForwardCacheRestore";
    const same = navigation.method === "Page.navigatedWithinDocument";
    const timing = { url: ms(navigation), loading: ms(find("Page.frameStartedLoading", main)), bfcache };
    if (bfcache || same) {
      // The document is already loaded at commit. No new load or FCP fires. The second callback
      // observes a paint opportunity after the restored document's first frame, not its old FCP.
      await ev("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))");
      timing.loaded = timing.url;
      timing.loaded_by = bfcache ? "restore" : "same_document";
      timing.paint = Math.round(performance.now() - t0);
      timing.paint_by = "double_raf";
    } else {
      const lifecycle = name => find("Page.lifecycleEvent", p => main(p) && p.loaderId === navigation.params.frame.loaderId && p.name === name);
      await until(() => lifecycle("load") && lifecycle("firstContentfulPaint"));
      timing.dcl = ms(lifecycle("DOMContentLoaded"));
      timing.loaded = ms(lifecycle("load"));
      timing.paint = ms(lifecycle("firstContentfulPaint"));
      timing.paint_by = "fcp";
    }
    const done = timing.loaded < 0 || timing.paint < 0 ? -1 : Math.max(timing.loaded, timing.paint);
    say({ ...step, ...timing, done, to: await ev("location.href") });
    await sleep(500);
  }
  listeners.delete(listen);
  await send("Target.closeTarget", { targetId });
}

await withChrome(W, H, async (send, listeners) => {
  await send("Target.setDiscoverTargets", { discover: true });
  for (const flow of flows) await runFlow(flow, send, listeners);
}, ["--hide-scrollbars"]);
