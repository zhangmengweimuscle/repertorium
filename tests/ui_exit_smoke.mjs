// Verify the visible "退出服务" control stops the Repertorium backend.
// The app and a CDP-enabled Chrome page must be open for the test data dir.
import fs from "node:fs";
import path from "node:path";

const CDP = process.env.CDP_URL || "http://127.0.0.1:9333";
const DATA_DIR = path.resolve(process.cwd(), process.env.REPERTORIUM_UI_DATA || ".repertorium-flat-ui-data");
const runtime = JSON.parse(fs.readFileSync(path.join(DATA_DIR, "runtime.json"), "utf8"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const targets = await (await fetch(CDP + "/json/list")).json();
  const page = targets.find((t) => t.type === "page" && t.url.includes("127.0.0.1:" + runtime.port));
  if (!page) throw new Error("no page target");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.addEventListener("open", resolve, { once: true }); ws.addEventListener("error", reject, { once: true }); });
  let seq = 0;
  const pending = new Map();
  let acceptDialogs = true;
  function send(method, params = {}) {
    return new Promise((resolve) => { const id = ++seq; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
  }
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); return; }
    if (msg.method === "Page.javascriptDialogOpening" && acceptDialogs) {
      acceptDialogs = false;
      send("Page.handleJavaScriptDialog", { accept: true });
    }
  });
  async function evaluate(expression) {
    const res = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (res.result?.exceptionDetails) throw new Error(res.result.exceptionDetails.exception?.description || res.result.exceptionDetails.text);
    return res.result?.result?.value;
  }
  await send("Page.enable");
  await send("Runtime.enable");
  await evaluate("document.querySelector('#shutdown-screen').classList.add('hidden'); document.querySelector('#service-exit-btn').disabled=false;");
  await evaluate("document.querySelector('#service-exit-btn').click()");
  let visible = false;
  for (let i = 0; i < 40; i++) {
    await sleep(100);
    try { visible = await evaluate("!document.querySelector('#shutdown-screen').classList.contains('hidden')"); } catch (e) { break; }
    if (visible) break;
  }
  console.log("shutdown_overlay_visible", visible);
  await sleep(900);
  let healthy = false;
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 800);
    const r = await fetch("http://127.0.0.1:" + runtime.port + "/api/v1/health", { signal: ctrl.signal });
    healthy = r.ok;
    clearTimeout(timer);
  } catch (e) { healthy = false; }
  console.log("backend_still_healthy", healthy);
  ws.close();
  if (!visible || healthy) process.exit(1);
}

main().catch((e) => { console.error(e.stack || e); process.exit(1); });
