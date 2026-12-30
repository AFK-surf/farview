// Speedometer 3 in headless Chrome, for comparing with the host (tools/sp3.sh): the URL given run to its end, then
// the expression given evaluated and printed. node tools/sp3_chrome.mjs <url> <expression>
import { setTimeout as sleep } from "node:timers/promises";
import { withChrome } from "./chrome.mjs";

const [url, expr] = process.argv.slice(2);
await withChrome(800, 900, async send => {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  await send("Page.navigate", { url }, sessionId);
  const ev = async expression => (await send("Runtime.evaluate", { expression, returnByValue: true }, sessionId)).result.value;
  for (let i = 0; i < 900; i++) {
    await sleep(1000);
    const state = await ev("globalThis.benchmarkClient?._state");
    if (["DONE", "ERROR", "finished"].includes(state)) break;
  }
  console.log(await ev(expr));
});
