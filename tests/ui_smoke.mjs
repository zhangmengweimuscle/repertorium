// Headless Chrome regression for the run-focused Repertorium console.
// The app and a CDP-enabled Chrome must already be running.
import fs from "node:fs";
import path from "node:path";

const CDP = process.env.CDP_URL || "http://127.0.0.1:9333";
const ROOT = process.cwd();
const DATA_DIR = path.resolve(ROOT, process.env.REPERTORIUM_UI_DATA || ".repertorium-test-ui");
const runtime = JSON.parse(fs.readFileSync(path.join(DATA_DIR, "runtime.json"), "utf8"));
const OUT = path.resolve(ROOT, process.env.REPERTORIUM_UI_OUT || "tests/out-repertorium");
const SAMPLES = path.join(ROOT, "tests", "fixtures");
fs.mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function findPage() {
  for (let i = 0; i < 40; i++) {
    try {
      const targets = await (await fetch(CDP + "/json/list")).json();
      const page = targets.find((t) => t.type === "page" && t.url.includes("127.0.0.1:" + runtime.port))
        || targets.find((t) => t.type === "page" && (t.url === "about:blank" || t.url.startsWith("chrome://")));
      if (page) return page;
    } catch (e) {}
    await sleep(250);
  }
  throw new Error("no matching page target");
}

async function main() {
  const page = await findPage();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  let seq = 0;
  const pending = new Map();
  const errors = [];
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      pending.get(msg.id)(msg);
      pending.delete(msg.id);
    } else if (msg.method === "Runtime.exceptionThrown") {
      errors.push("exception: " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
    } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
      errors.push("console.error: " + msg.params.args.map((a) => a.value || a.description || "").join(" "));
    } else if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error") {
      errors.push("log: " + msg.params.entry.text + (msg.params.entry.url ? " @ " + msg.params.entry.url : ""));
    }
  });
  function send(method, params = {}) {
    return new Promise((resolve) => {
      const id = ++seq;
      pending.set(id, resolve);
      ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async function evaluate(expression) {
    const res = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (res.result && res.result.exceptionDetails) {
      throw new Error(res.result.exceptionDetails.exception?.description || res.result.exceptionDetails.text || "evaluate failed");
    }
    return res.result && res.result.result ? res.result.result.value : undefined;
  }
  async function waitFor(expression, timeout = 20000, label = expression) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      if (await evaluate(expression)) return true;
      await sleep(250);
    }
    throw new Error("timeout waiting for " + label);
  }
  async function shot(name) {
    const res = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    const file = path.join(OUT, name);
    fs.writeFileSync(file, Buffer.from(res.result.data, "base64"));
    return file;
  }
  await send("Runtime.enable");
  await send("Log.enable");
  await send("Page.enable");
  await send("DOM.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  const url = `http://127.0.0.1:${runtime.port}/?ui_smoke=${Date.now()}#t=${encodeURIComponent(runtime.token)}`;
  await send("Page.navigate", { url });
  await waitFor("!!document.querySelector('#service-dot.ok')", 20000, "overview boot");
  await sleep(500);
  const overview = await evaluate(`(() => ({
    title: document.title,
    brand: document.querySelector('.brand-name').textContent,
    iconLoaded: document.querySelector('.brand img').complete && document.querySelector('.brand img').naturalWidth > 0,
    service: document.querySelector('#service-label').textContent,
    version: document.querySelector('#version-tag').textContent,
    nav: Array.from(document.querySelectorAll('.nav-btn')).map(b => b.textContent),
    noSearchReaderUi: !document.querySelector('#search-btn') && !document.querySelector('#preview-modal'),
    flatStructure: !!document.querySelector('.ledger') && !!document.querySelector('.term') && !!document.querySelector('.dropzone'),
    mhtmlAccepted: ['#file-picker', '#replace-picker'].every(s => {
      const accept = document.querySelector(s).accept;
      return accept.includes('.mht') && accept.includes('.mhtml');
    }),
    overflow: document.body.scrollWidth - window.innerWidth
  }))()`);
  console.log("overview", JSON.stringify(overview));
  if (overview.brand !== "Repertorium" || overview.nav.length !== 4 || !overview.noSearchReaderUi || !overview.flatStructure || !overview.mhtmlAccepted || overview.overflow > 0) {
    throw new Error("run-focused UI structure is not as expected");
  }
  await shot("ui-overview.png");

  const rootNode = (await send("DOM.getDocument", { depth: 1 })).result.root.nodeId;
  const inputNode = (await send("DOM.querySelector", { nodeId: rootNode, selector: "#file-picker" })).result.nodeId;
  const files = ["ui_guide.docx", "ui_data.xlsx", "ui_page.html", "chrome-saved.mhtml"].map((n) => path.join(SAMPLES, n));
  const setRes = await send("DOM.setFileInputFiles", { nodeId: inputNode, files });
  if (setRes.error) throw new Error("setFileInputFiles: " + JSON.stringify(setRes.error));
  await waitFor("Array.from(document.querySelectorAll('#jobs-body .job-line')).some(tr => tr.textContent.includes('ui_guide.docx'))", 30000, "upload jobs appear");
  await waitFor("Number(document.querySelector('#m-docs').textContent) >= 4", 90000, "four docs including MHTML processed");
  await sleep(600);
  const afterUpload = await evaluate(`(() => ({
    docs: document.querySelector('#m-docs').textContent,
    partial: document.querySelector('#m-partial').textContent,
    jobs: Array.from(document.querySelectorAll('#jobs-body .job-line')).slice(0, 3).map(tr => tr.innerText.replace(/\\s+/g,' ').trim()),
    uploads: Array.from(document.querySelectorAll('.upload-row')).map(x => x.innerText.replace(/\\s+/g,' ').trim())
  }))()`);
  console.log("afterUpload", JSON.stringify(afterUpload));
  await shot("ui-overview-loaded.png");

  await evaluate("document.querySelector('.nav-btn[data-page=\"library\"]').click()");
  await waitFor("document.querySelectorAll('#library-body tr').length >= 4", 12000, "library rows");
  await sleep(300);
  const library = await evaluate(`(() => ({
    rows: document.querySelectorAll('#library-body tr').length,
    actions: Array.from(document.querySelectorAll('#library-body [data-doc-act]')).map(b => b.textContent),
    noPreviewButtons: !document.querySelector('#library-body [data-doc-act="preview"]') && !document.querySelector('#jobs-body [data-job-act="preview"]'),
    first: document.querySelector('#library-body tr').innerText.replace(/\\s+/g,' ').trim().slice(0, 200)
  }))()`);
  console.log("library", JSON.stringify(library));
  if (!library.noPreviewButtons || !library.actions.some(a => a.includes("重建")) || !library.actions.some(a => a.includes("移除"))) {
    throw new Error("document management actions missing");
  }
  await shot("ui-library.png");

  // Self-test remains available from the run console and must report green on the delivered PC.
  await evaluate("document.querySelector('.nav-btn[data-page=\"selftest\"]').click()");
  await waitFor("!!document.querySelector('#run-selftest-btn')", 5000, "selftest page");
  await evaluate("document.querySelector('#run-selftest-btn').click()");
  await waitFor("document.querySelector('#run-selftest-btn').disabled || !!document.querySelector('#selftest-summary .result-strip.running')", 10000, "selftest starts");
  await waitFor("!document.querySelector('#run-selftest-btn').disabled && !!document.querySelector('#selftest-summary .result-strip:not(.running)')", 180000, "selftest finishes");
  await sleep(500);
  const selftest = await evaluate(`(() => ({
    label: document.querySelector('#selftest-summary .result-label')?.textContent || '',
    cls: document.querySelector('#selftest-summary .result-strip')?.className || '',
    checks: Array.from(document.querySelectorAll('#selftest-checks details.check-row')).map(x => x.querySelector('summary').innerText.replace(/\\s+/g,' ').trim().slice(0, 120)),
    text: document.querySelector('#selftest-summary').innerText.replace(/\\s+/g,' ').trim().slice(0, 500)
  }))()`);
  console.log("selftest", JSON.stringify(selftest));
  await evaluate("window.scrollTo(0,0)");
  await shot("ui-selftest.png");

  await evaluate("document.querySelector('.nav-btn[data-page=\"api\"]').click()");
  await sleep(250);
  const api = await evaluate(`(() => ({
    base: document.querySelector('#api-base').textContent,
    reading: document.querySelector('#reading-ver').textContent,
    groupedEndpointShown: document.querySelector('.endpoint-list').textContent.includes('group_by=document'),
    endpoints: document.querySelectorAll('.endpoint-list code').length
  }))()`);
  console.log("api", JSON.stringify(api));
  if (!api.groupedEndpointShown) throw new Error("grouped search endpoint not documented in API tab");
  await shot("ui-api.png");

  console.log("errors", JSON.stringify(errors));
  ws.close();
  if (errors.length) process.exitCode = 1;
}

main().catch((e) => { console.error(e.stack || e); process.exit(1); });
