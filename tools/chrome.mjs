// A fresh headless Chrome and DevTools connection per benchmark. Node 24, no browser driver.
import { spawn } from "node:child_process";
import { accessSync, constants, mkdtempSync, readdirSync, rmSync, statSync } from "node:fs";
import { join } from "node:path";
import { homedir, tmpdir } from "node:os";

function chromePath() {
  const cache = process.env.PLAYWRIGHT_BROWSERS_PATH || join(homedir(), "Library/Caches/ms-playwright");
  const app = "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing";
  let builds = [];
  try {
    builds = readdirSync(cache).filter(n => /^chromium-\d+$/.test(n))
      .sort((a, b) => Number(b.slice(9)) - Number(a.slice(9)));
  } catch { /* Playwright is optional. */ }
  for (const path of [process.env.CHROME, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ...builds.map(n => join(cache, n, app)), "/usr/bin/google-chrome", "/usr/bin/chromium"]) {
    if (!path) continue;
    try {
      accessSync(path, constants.X_OK);
      if (statSync(path).isFile()) return path;
    } catch { /* Try the next installation. */ }
  }
  throw new Error("No executable Chrome found. Set CHROME to the path of Google Chrome or Chromium.");
}

export async function withChrome(width, height, run, flags = []) {
  const chrome = chromePath();
  const dir = mkdtempSync(join(tmpdir(), "fv-chrome-"));
  const child = spawn(chrome, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`,
    "--no-first-run", ...flags, `--window-size=${width},${height}`, "about:blank"],
    { stdio: ["ignore", "ignore", "pipe"] });
  const exited = new Promise(resolve => { child.once("exit", resolve); child.once("error", resolve); });
  let ws, id = 0;
  try {
    const url = await new Promise((resolve, reject) => {
      let log = "";
      const timer = setTimeout(() => reject(new Error("Chrome startup timed out: " + log)), 20000);
      exited.then(() => { clearTimeout(timer); reject(new Error("Chrome exited before DevTools was ready: " + log)); });
      function read(data) {
        log += data;
        const match = log.match(/DevTools listening on (ws:\/\/\S+)/);
        if (match) {
          clearTimeout(timer);
          child.stderr.off("data", read);
          child.stderr.resume();
          resolve(match[1]);
        }
      }
      child.stderr.on("data", read);
    });
    ws = new WebSocket(url);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Chrome DevTools connection timed out")), 20000);
      ws.onopen = () => { clearTimeout(timer); resolve(); };
      ws.onerror = () => { clearTimeout(timer); reject(new Error("Cannot reach Chrome DevTools at " + url)); };
    });
    const pending = new Map(), listeners = new Set();
    ws.onclose = () => {
      for (const finish of pending.values()) finish({ error: "DevTools disconnected" });
    };
    ws.onmessage = event => {
      const msg = JSON.parse(event.data);
      if (msg.id) pending.get(msg.id)?.(msg);
      else for (const listener of listeners) listener(msg);
    };
    function send(method, params = {}, sessionId) {
      return new Promise((resolve, reject) => {
        if (ws.readyState !== WebSocket.OPEN) return reject(new Error(method + ": DevTools disconnected"));
        const key = ++id;
        const timer = setTimeout(() => finish({ error: "timed out" }), 20000);
        function finish({ error, result }) {
          clearTimeout(timer);
          pending.delete(key);
          if (error) reject(new Error(method + ": " + JSON.stringify(error)));
          else resolve(result);
        }
        pending.set(key, finish);
        ws.send(JSON.stringify({ id: key, method, params, sessionId }));
      });
    }
    await run(send, listeners);
  } finally {
    // Browser.close may close the socket before replying. Wait for our process, not a CDP reply
    // or EOF on a pipe inherited by Chrome helpers. Never leave a headless browser on a failed step.
    const kill = setTimeout(() => child.kill("SIGKILL"), 2500);
    try {
      if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ id: ++id, method: "Browser.close" }));
      else child.kill("SIGTERM");
    } finally {
      child.stderr.destroy();
      ws?.close();
      await exited;
      clearTimeout(kill);
      rmSync(dir, { recursive: true, force: true, maxRetries: 3 });
    }
  }
}
