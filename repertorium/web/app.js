(function () {
  "use strict";
  var TOKEN = "";
  var ACTIVE_STATES = ["queued", "converting", "indexing", "cancelling"];
  var TERMINAL_STATES = ["completed", "partial", "failed", "cancelled"];
  var PAGE_TITLES = { overview: "运行", library: "资料管理", selftest: "自检", api: "接口" };
  var STATE = {
    bootstrap: null, jobs: [], docs: [], docsTotal: 0, page: "overview", selftest: null,
    replaceDocId: null, timers: {}, tick: 0, jobsLoading: false, docsLoading: false,
    selftestLoading: false, jobsFilter: "all", stopped: false
  };

  function $(id) { return document.getElementById(id); }
  function qsa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(v) {
    return String(v === null || v === undefined ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function initToken() {
    var hash = window.location.hash || "";
    if (hash.indexOf("#t=") === 0) {
      try { TOKEN = decodeURIComponent(hash.slice(3)); } catch (e) { TOKEN = hash.slice(3); }
    }
    if (TOKEN) {
      try { sessionStorage.setItem("repertorium_token", TOKEN); } catch (e) {}
    } else {
      try { TOKEN = sessionStorage.getItem("repertorium_token") || ""; } catch (e) { TOKEN = ""; }
    }
  }
  function showFatal(message) {
    var banner = $("fatal-banner");
    banner.textContent = message;
    banner.classList.remove("hidden");
    $("service-dot").className = "dot bad";
    $("service-label").textContent = "未连接";
  }
  function toast(message, isError) {
    var el = $("toast");
    el.textContent = message;
    el.className = "toast" + (isError ? " error" : "");
    window.clearTimeout(STATE.timers.toast);
    STATE.timers.toast = window.setTimeout(function () { el.classList.add("hidden"); }, 3400);
  }
  async function apiFetch(path, options) {
    options = options || {};
    var headers = new Headers(options.headers || {});
    headers.set("X-Token", TOKEN);
    if (options.body && typeof options.body === "string" && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    var response;
    try {
      response = await fetch(path, { method: options.method || "GET", headers: headers, body: options.body, cache: "no-store" });
    } catch (e) {
      throw new Error("无法连接本机服务，请确认 Repertorium 仍在运行。");
    }
    var text = await response.text();
    var obj = null;
    try { obj = text ? JSON.parse(text) : {}; } catch (e) { obj = null; }
    if (!response.ok) {
      var msg = obj && obj.error && obj.error.message ? obj.error.message : ("请求失败（" + response.status + "）");
      if (response.status === 401) msg = "访问令牌无效。请从应用重新打开本页（不要手动刷新已失效的旧地址）。";
      var err = new Error(msg);
      err.status = response.status;
      err.code = obj && obj.error ? obj.error.code : "";
      throw err;
    }
    return obj === null ? {} : obj;
  }
  function apiJson(path, method, body) {
    var opts = { method: method || "GET" };
    if (body !== undefined) opts.body = JSON.stringify(body || {});
    return apiFetch(path, opts);
  }
  function fmtClock(s) {
    if (!s) return "—";
    var m = String(s).match(/T(\d{2}:\d{2}:\d{2})/);
    return m ? m[1] : String(s).slice(0, 19);
  }
  function fmtTime(s) {
    if (!s) return "—";
    var m = String(s).match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
    return m ? (m[1] + " " + m[2]) : String(s);
  }
  function fmtSize(n) {
    var v = Number(n);
    if (!isFinite(v) || v <= 0) return "";
    if (v < 1024) return v + " B";
    if (v < 1024 * 1024) return (v / 1024).toFixed(1) + " KB";
    return (v / 1024 / 1024).toFixed(2) + " MB";
  }

  // ------------------------------------------------------------- navigation
  function switchPage(name) {
    if (STATE.stopped || !$("page-" + name)) return;
    STATE.page = name;
    qsa(".nav-btn").forEach(function (b) { b.classList.toggle("active", b.getAttribute("data-page") === name); });
    qsa(".page").forEach(function (p) { p.classList.toggle("active", p.id === "page-" + name); });
    document.title = "Repertorium · " + (PAGE_TITLES[name] || "");
    if (name === "overview") { loadJobs(); loadBootstrap(); }
    if (name === "library") loadDocs();
    if (name === "selftest") refreshSelftest();
  }

  // ------------------------------------------------------------- overview / bootstrap
  function overviewChip(state) {
    var report = state && state.report;
    if (state && state.running) return { cls: "quiet-link link-btn is-amber", text: "正在自检…" };
    if (!report) return { cls: "quiet-link link-btn", text: "尚未自检 · 去自检 ↗" };
    var count = report.counts || {};
    var total = (count.passed || 0) + (count.failed || 0) + (count.blocked || 0) + (count.skipped || 0);
    var base = "最近自检 " + (count.passed || 0) + "/" + total + " 通过";
    if (report.overall === "green") return { cls: "quiet-link link-btn is-green", text: base + " · 查看 ↗" };
    if (report.overall === "yellow") return { cls: "quiet-link link-btn is-amber", text: "有限可用 · " + base + " ↗" };
    return { cls: "quiet-link link-btn is-red", text: "暂不能投入 · " + base + " ↗" };
  }
  async function loadBootstrap() {
    try {
      var b = await apiJson("/api/admin/bootstrap");
      STATE.bootstrap = b;
      if (b.selftest) STATE.selftest = b.selftest;
      $("fatal-banner").classList.add("hidden");
      $("service-dot").className = "dot ok";
      $("service-label").textContent = (b.origin || "本机服务").replace(/^https?:\/\//, "");
      $("version-tag").textContent = "v" + (b.version || "");
      var c = b.counts || {}, by = c.by_status || {};
      $("m-docs").textContent = c.documents !== undefined ? c.documents : "—";
      $("m-partial").textContent = by.partial || 0;
      $("m-active").textContent = c.jobs_active || 0;
      $("m-failed").textContent = c.jobs_failed || 0;
      $("inbox-path").textContent = b.inbox_dir || "—";
      $("converter-note").textContent = b.converter ? b.converter.message : "";
      $("api-base").textContent = b.api_base || "—";
      $("api-ver").textContent = b.api_version || "—";
      $("content-ver").textContent = b.content_contract || "—";
      $("reading-ver").textContent = b.reading_spec || "—";
      $("runtime-file").textContent = b.runtime_file || "—";
      $("data-dir").textContent = b.data_dir || "—";
      var chip = overviewChip(b.selftest);
      $("overview-check-chip").className = chip.cls;
      $("overview-check-chip").textContent = chip.text;
    } catch (e) {
      if (!STATE.stopped) showFatal(e.message || "无法读取本机状态。");
    }
  }

  // ------------------------------------------------------------- terminal queue
  function isActiveJob(job) { return ACTIVE_STATES.indexOf(job.status) >= 0; }
  function jobStage(job) {
    var map = {
      completed: { tag: "OK", cls: "ok", msgCls: "msg-ok", prefix: "ready", bar: "" },
      partial: { tag: "WARN", cls: "warn", msgCls: "msg-amber", prefix: "partial", bar: "amber" },
      failed: { tag: "FAIL", cls: "fail", msgCls: "msg-fail", prefix: job.error_code || "failed", bar: "red" },
      converting: { tag: "RUN", cls: "run", msgCls: "msg-run", prefix: "parsing", bar: "blue" },
      indexing: { tag: "RUN", cls: "run", msgCls: "msg-run", prefix: "indexing", bar: "blue" },
      queued: { tag: "QUEUE", cls: "queued", msgCls: "msg-dim", prefix: "waiting", bar: "dimbar" },
      cancelling: { tag: "STOP", cls: "warn", msgCls: "msg-amber", prefix: "stopping", bar: "amber" },
      cancelled: { tag: "SKIP", cls: "skip", msgCls: "msg-dim", prefix: "cancelled", bar: "dimbar" }
    };
    return map[job.status] || { tag: String(job.status || "?").toUpperCase(), cls: "", msgCls: "msg-text", prefix: "", bar: "" };
  }
  function progressAscii(job) {
    if (job.status === "queued" || job.status === "cancelled") {
      return { text: "[----------] --", cls: "dimbar" };
    }
    var pct = Math.max(0, Math.min(100, Math.round(Number(job.progress || 0))));
    if (job.status === "completed" || job.status === "partial") pct = 100;
    var filled = Math.max(0, Math.min(10, Math.floor(pct / 10)));
    var info = jobStage(job);
    return { text: "[" + "#".repeat(filled) + "-".repeat(10 - filled) + "] " + String(pct).padStart(3, " ") + "%", cls: info.bar };
  }
  function jobMessageHtml(job) {
    var info = jobStage(job);
    var msg = job.message || "";
    var prefix = info.prefix ? '<span class="' + info.msgCls + '">' + esc(info.prefix) + "</span> · " : "";
    if (job.status === "completed" && job.result && job.result.deduplicated) {
      prefix = '<span class="msg-dim">duplicate</span> · ';
    }
    return prefix + '<span class="msg-text">' + esc(msg || "—") + "</span>";
  }
  function renderJobs() {
    var jobs = STATE.jobs || [];
    var activeCount = jobs.filter(isActiveJob).length;
    var failedCount = jobs.filter(function (j) { return j.status === "failed"; }).length;
    $("jobs-filter-all").textContent = "[ALL]";
    $("jobs-filter-active").textContent = "[ACTIVE " + activeCount + "]";
    $("jobs-filter-failed").textContent = "[FAILED " + failedCount + "]";
    qsa("[data-jobs-filter]").forEach(function (b) {
      b.classList.toggle("on", b.getAttribute("data-jobs-filter") === STATE.jobsFilter);
    });
    var filtered = jobs;
    if (STATE.jobsFilter === "active") filtered = jobs.filter(isActiveJob);
    if (STATE.jobsFilter === "failed") filtered = jobs.filter(function (j) { return j.status === "failed"; });
    var body = $("jobs-body");
    if (!jobs.length) {
      body.innerHTML = '<div class="term-empty">queue is empty · 拖入文件或扫描收件目录</div>';
    } else if (!filtered.length) {
      body.innerHTML = '<div class="term-empty">no ' + esc(STATE.jobsFilter) + ' jobs · 切换 [ALL] 查看全部</div>';
    } else {
      var html = "";
      filtered.slice(0, 40).forEach(function (job) {
        var info = jobStage(job);
        var bar = progressAscii(job);
        var active = isActiveJob(job);
        var actions = "";
        if (job.status === "failed" || job.status === "cancelled") {
          actions += '<button type="button" class="job-act-btn retry" data-job-act="retry" data-job-id="' + esc(job.job_id) + '">[ 重试 ]</button>';
        }
        if (active && job.status !== "cancelling") {
          actions += '<button type="button" class="job-act-btn danger" data-job-act="cancel" data-job-id="' + esc(job.job_id) + '">[ 取消 ]</button>';
        }
        var extra = "";
        if (job.status === "converting" || job.status === "indexing") extra = " is-running";
        if (job.status === "failed") extra = " is-failed";
        var title = (job.filename || "") + (job.error_detail ? " · " + job.error_detail : "");
        html += '<div class="job-line' + extra + '" title="' + esc(title) + '">' +
          '<span class="job-time">' + esc(fmtClock(job.updated_at || job.created_at)) + "</span>" +
          '<span class="job-status ' + info.cls + '">' + esc(info.tag) + "</span>" +
          '<span class="job-file">' + esc(job.filename || "未命名") + "</span>" +
          '<span class="job-bar ' + bar.cls + '">' + esc(bar.text) + "</span>" +
          '<span class="job-msg">' + jobMessageHtml(job) + "</span>" +
          '<span class="job-act">' + actions + "</span></div>";
      });
      body.innerHTML = html;
    }
    $("jobs-summary").textContent = filtered.length + " shown · " + jobs.length + " total · " + activeCount + " active · " + failedCount + " failed";
  }
  async function loadJobs() {
    if (STATE.jobsLoading || STATE.stopped) return;
    STATE.jobsLoading = true;
    try {
      var data = await apiJson("/api/admin/jobs?limit=40");
      STATE.jobs = data.items || [];
      renderJobs();
    } catch (e) {
      // Previous list stays; bootstrap displays connection state.
    } finally { STATE.jobsLoading = false; }
  }

  // ------------------------------------------------------------- uploads / inbox
  function addUploadRow(file) {
    var row = document.createElement("div");
    row.className = "upload-row pending";
    row.innerHTML = '<span class="upload-glyph">…</span><span class="upload-name" title="' + esc(file.name) + '">' + esc(file.name) +
      '</span><span class="upload-size">' + esc(fmtSize(file.size)) + '</span><span class="upload-state">等待</span>';
    $("upload-list").appendChild(row);
    return row;
  }
  function uploadOne(file, row, replaceId) {
    return new Promise(function (resolve) {
      var glyph = row.querySelector(".upload-glyph");
      var stateEl = row.querySelector(".upload-state");
      var xhr = new XMLHttpRequest();
      var query = "name=" + encodeURIComponent(file.name) + (replaceId ? "&replace=" + encodeURIComponent(replaceId) : "");
      xhr.open("POST", "/api/admin/import/upload?" + query, true);
      xhr.setRequestHeader("X-Token", TOKEN);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = function (ev) {
        if (ev.lengthComputable) {
          var pct = Math.round(ev.loaded / ev.total * 100);
          stateEl.textContent = pct >= 100 ? "已传送" : "上传 " + pct + "%";
          stateEl.classList.add("amber");
        }
      };
      xhr.onload = function () {
        var obj = null;
        try { obj = JSON.parse(xhr.responseText); } catch (e) {}
        if (xhr.status === 202) {
          row.classList.remove("pending");
          glyph.textContent = "›";
          stateEl.classList.remove("amber");
          stateEl.textContent = "已入队";
        } else {
          row.classList.remove("pending");
          row.classList.add("failed");
          glyph.textContent = "×";
          glyph.classList.add("red");
          stateEl.classList.remove("amber");
          stateEl.classList.add("red");
          stateEl.textContent = "失败";
          toast((obj && obj.error && obj.error.message) || ("上传失败（" + xhr.status + "）"), true);
        }
        resolve();
      };
      xhr.onerror = function () {
        row.classList.remove("pending");
        row.classList.add("failed");
        glyph.textContent = "×"; glyph.classList.add("red");
        stateEl.classList.add("red"); stateEl.textContent = "失败";
        resolve();
      };
      xhr.send(file);
    });
  }
  async function uploadFiles(files, replaceId) {
    var list = Array.prototype.slice.call(files || []);
    if (!list.length) return;
    if (!replaceId) $("upload-list").innerHTML = "";
    for (var i = 0; i < list.length; i++) {
      var row = addUploadRow(list[i]);
      await uploadOne(list[i], row, replaceId || null);
    }
    toast(replaceId ? "新版本已上传，正在后台处理。" : "文件已入队，正在后台处理。");
    await loadJobs();
    loadBootstrap();
  }
  async function scanInbox() {
    var btn = $("scan-inbox-btn");
    btn.disabled = true;
    $("scan-result").textContent = "正在扫描…";
    try {
      var res = await apiJson("/api/admin/inbox/scan", "POST", {});
      $("scan-result").textContent = "入队 " + res.queued + (res.skipped && res.skipped.length ? " · 跳过 " + res.skipped.length : "");
      toast(res.queued ? "已把收件目录中的文件排入队列。" : "收件目录里没有可处理的新文件。");
      await loadJobs();
      loadBootstrap();
    } catch (e) { toast(e.message, true); $("scan-result").textContent = ""; }
    finally { btn.disabled = false; }
  }

  // ------------------------------------------------------------- library
  function populateFormats() {
    var select = $("library-format");
    if (select.options.length > 1) return;
    ["doc", "docx", "wps", "xls", "xlsx", "et", "csv", "html", "txt", "md"].forEach(function (f) {
      var o = document.createElement("option");
      o.value = f; o.textContent = f.toUpperCase();
      select.appendChild(o);
    });
  }
  function statsText(stats) {
    stats = stats || {};
    var parts = [];
    if (stats.headings) parts.push(stats.headings + " headings");
    if (stats.tables) parts.push(stats.tables + " tables");
    if (stats.table_rows) parts.push(stats.table_rows + " rows");
    if (stats.images) parts.push(stats.images + " images");
    return parts.length ? parts.join(" · ") : "—";
  }
  async function loadDocs() {
    if (STATE.docsLoading || STATE.stopped) return;
    STATE.docsLoading = true;
    try {
      var data = await apiJson("/api/admin/documents?limit=300");
      STATE.docs = data.items || [];
      STATE.docsTotal = data.total || STATE.docs.length;
      renderDocs();
    } catch (e) { if (!STATE.stopped) showFatal(e.message); }
    finally { STATE.docsLoading = false; }
  }
  function renderDocs() {
    populateFormats();
    var fmt = $("library-format").value;
    var docs = STATE.docs.filter(function (d) { return !fmt || d.format === fmt; });
    var total = STATE.docs.length;
    var ready = STATE.docs.filter(function (d) { return d.status === "ready"; }).length;
    var partial = STATE.docs.filter(function (d) { return d.status === "partial"; }).length;
    $("library-summary").textContent = total + " records · " + ready + " ready / " + partial + " partial";
    $("library-foot").textContent = "SHOWING " + String(docs.length).padStart(2, "0") + " OF " + total + (fmt ? " · FORMAT " + fmt.toUpperCase() : "");
    var body = $("library-body");
    if (!docs.length) {
      body.innerHTML = '<tr><td colspan="7" class="empty">' + (STATE.docs.length ? "这个格式下没有资料。" : "资料库还是空的。先到“运行”投入文件。") + "</td></tr>";
      return;
    }
    var html = "";
    docs.forEach(function (d) {
      var archived = !!d.archived;
      var isPartial = d.status === "partial";
      var statusCls = isPartial ? "state partial" : "state";
      var statusText = isPartial ? "部分可用" : "可使用";
      var warning = d.warnings_count ? '<span class="warn-count">' + d.warnings_count + " 条提示</span>" : '<span class="faint">—</span>';
      var title = esc(d.title) + (archived ? '<span class="archived-tag">ARCHIVED</span>' : "");
      var actions =
        '<button type="button" class="row-action" data-doc-act="replace" data-doc-id="' + esc(d.document_id) + '">[新版本]</button>' +
        '<button type="button" class="row-action" data-doc-act="rebuild" data-doc-id="' + esc(d.document_id) + '">[重建]</button>' +
        '<button type="button" class="row-action" data-doc-act="archive" data-doc-id="' + esc(d.document_id) + '" data-archived="' + (archived ? "1" : "0") + '">[' + (archived ? "恢复" : "归档") + "]</button>" +
        '<button type="button" class="row-action danger" data-doc-act="remove" data-doc-id="' + esc(d.document_id) + '">[移除]</button>';
      html += "<tr>" +
        '<td><div class="doc-title">' + title + '</div><div class="doc-file">' + esc(d.source_name || "") + "</div></td>" +
        '<td><span class="format">' + esc(d.format || "") + "</span></td>" +
        '<td><span class="' + statusCls + '">' + statusText + "</span></td>" +
        '<td><span class="stats">' + esc(statsText(d.stats)) + "</span></td>" +
        "<td>" + warning + "</td>" +
        '<td><span class="cell-time">' + esc(fmtClock(d.updated_at)) + "</span></td>" +
        '<td><div class="row-actions">' + actions + "</div></td></tr>";
    });
    body.innerHTML = html;
  }
  async function docAction(act, docId, el) {
    if (act === "replace") {
      STATE.replaceDocId = docId;
      $("replace-picker").value = "";
      $("replace-picker").click();
      return;
    }
    if (act === "rebuild") {
      if (!window.confirm("从保留的原始件重新解析这份资料？已有结果在新结果成功前继续可用。")) return;
      try {
        await apiJson("/api/admin/documents/" + encodeURIComponent(docId) + "/rebuild", "POST", {});
        toast("重建任务已排队。");
        loadJobs(); loadBootstrap();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (act === "archive") {
      var archived = el.getAttribute("data-archived") === "1";
      if (!archived && !window.confirm("归档后，这份资料会从默认目录和查询中隐藏；以后仍可在这里恢复。继续？")) return;
      try {
        await apiJson("/api/admin/documents/" + encodeURIComponent(docId) + "/archive", "POST", { archived: !archived });
        toast(archived ? "已恢复归档资料。" : "已归档，可从默认查询中隐藏。");
        await loadDocs(); loadBootstrap();
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (act === "remove") {
      if (!window.confirm("移除后，目录、搜索和接口都会立即不再返回这份资料，旧地址也会失效。确定移除？")) return;
      try {
        await apiJson("/api/admin/documents/" + encodeURIComponent(docId) + "/remove", "POST", {});
        toast("资料已移除。");
        await loadDocs(); loadJobs(); loadBootstrap();
      } catch (e) { toast(e.message, true); }
    }
  }

  // ------------------------------------------------------------- selftest
  async function refreshSelftest() {
    if (STATE.selftestLoading || STATE.stopped) return;
    STATE.selftestLoading = true;
    try {
      var s = await apiJson("/api/admin/selftest/latest");
      var wasRunning = STATE.selftest && STATE.selftest.running;
      STATE.selftest = s;
      renderSelftest();
      if (wasRunning && !s.running) loadBootstrap();
    } catch (e) { toast(e.message, true); }
    finally { STATE.selftestLoading = false; }
  }
  function emptySelftestHtml() {
    return '<div class="result-strip neutral"><div class="result-key"></div><div class="result-main">' +
      '<div class="result-meta">SELF-CHECK · NOT RUN</div><div class="result-label">尚未运行自检</div>' +
      '<div class="result-desc">点击右上角“运行自检”。应用会在隔离资料库中试跑 DOC、表格、HTML、检索、接口与安全样例。</div>' +
      '<div class="result-next">不需要导出报告，也不需要发送给任何人。</div></div></div>';
  }
  function resultStatsHtml(count) {
    return '<div class="result-stats">' +
      '<div><b>' + (count.passed || 0) + '</b>PASS</div>' +
      '<div><b>' + (count.failed || 0) + '</b>FAIL</div>' +
      '<div><b>' + (count.blocked || 0) + '</b>BLOCKED</div>' +
      '<div><b>' + (count.skipped || 0) + '</b>SKIPPED</div></div>';
  }
  function renderSelftest() {
    var s = STATE.selftest || { running: false, report: null };
    var btn = $("run-selftest-btn");
    var summary = $("selftest-summary");
    var checks = $("selftest-checks");
    if (s.running) {
      btn.disabled = true;
      btn.textContent = "[ 正在自检… ]";
      summary.innerHTML = '<div class="result-strip running"><div class="result-key"></div><div class="result-main">' +
        '<div class="result-meta">SELF-CHECK · RUNNING IN ISOLATED LIBRARY</div>' +
        '<div class="result-label"><span class="result-loading"></span>正在运行隔离样例…</div>' +
        '<div class="result-desc">旧格式会调用本机 WPS/Office，可能需要几十秒。测试在隔离资料库进行，不影响正式资料。</div></div></div>';
      checks.innerHTML = "";
      return;
    }
    btn.disabled = false;
    var r = s.report;
    if (!r) {
      btn.textContent = "[ 运行自检 ]";
      summary.innerHTML = emptySelftestHtml();
      checks.innerHTML = "";
      return;
    }
    btn.textContent = "[ 重新运行自检 ]";
    var overall = r.overall || "neutral";
    var kind = overall === "green" ? "" : (overall === "yellow" ? " warn" : (overall === "red" ? " fail" : " neutral"));
    var pending = (r.pending_external || []).join("；");
    summary.innerHTML = '<div class="result-strip' + kind + '"><div class="result-key"></div><div class="result-main">' +
      '<div class="result-meta">SELF-CHECK · ' + esc(fmtTime(r.finished_at || r.tested_at)) + ' · APP v' + esc(r.app_version || "") + '</div>' +
      '<div class="result-label">' + esc(r.overall_label || "") + "</div>" +
      '<div class="result-desc">' + esc(r.overall_message || "") + "</div>" +
      '<div class="result-next">下一步：' + esc(r.overall_next_action || "") + "</div>" +
      (pending ? '<div class="result-extra">待外部验收：' + esc(pending) + "</div>" : "") +
      "</div>" + resultStatsHtml(r.counts || {}) + "</div>";
    var stateMap = {
      pass: { label: "PASS", cls: "pass" }, fail: { label: "FAIL", cls: "fail" },
      blocked: { label: "BLOCKED", cls: "blocked" }, skipped: { label: "SKIP", cls: "skip" }
    };
    var html = "";
    (r.checks || []).forEach(function (c) {
      var st = stateMap[c.status] || { label: String(c.status || "?").toUpperCase(), cls: "skip" };
      var detailsExtra = (c.details && c.details.length)
        ? '<dt>详情</dt><dd><ul>' + c.details.map(function (d) { return "<li>" + esc(d) + "</li>"; }).join("") + "</ul></dd>"
        : "";
      html += '<details class="check-row"><summary>' +
        '<span class="check-id">' + esc(c.id) + "</span>" +
        '<span class="check-state ' + st.cls + '">' + st.label + "</span>" +
        '<div class="check-text"><strong>' + esc(c.title || "") + "</strong><span>" + esc(c.summary || "") + "</span>" +
        '<div class="check-meta">LOCAL CHECK · click for expected / actual / next</div></div>' +
        '<span class="check-chevron">+</span></summary>' +
        '<div class="check-details"><dl class="check-detail-grid">' +
        "<dt>预期</dt><dd>" + esc(c.expected || "") + "</dd>" +
        "<dt>实际</dt><dd>" + esc(c.actual || "") + "</dd>" +
        "<dt>影响</dt><dd>" + esc(c.impact || "无") + "</dd>" +
        "<dt>下一步</dt><dd>" + esc(c.next_action || "无需操作") + "</dd>" + detailsExtra +
        "</dl></div></details>";
    });
    checks.innerHTML = html;
  }
  async function runSelftest() {
    $("run-selftest-btn").disabled = true;
    try {
      var res = await apiJson("/api/admin/selftest/run", "POST", {});
      STATE.selftest = res.status || { running: true, report: null };
      if (!STATE.selftest.running && res.started) STATE.selftest = { running: true, report: null };
      renderSelftest();
    } catch (e) {
      $("run-selftest-btn").disabled = false;
      toast(e.message, true);
    }
  }

  // ------------------------------------------------------------- exit
  async function exitService() {
    if (!window.confirm("确定停止 Repertorium 后台服务？\n\n停止后 Tabularium 资料库暂时无法读取；下次可由 Tabularium 按需启动，或重新双击 Repertorium。")) return;
    var btn = $("service-exit-btn");
    btn.disabled = true;
    try {
      await apiJson("/api/admin/quit", "POST", {});
      STATE.stopped = true;
      $("shutdown-screen").classList.remove("hidden");
      window.setTimeout(function () { try { window.close(); } catch (e) {} }, 350);
    } catch (e) {
      btn.disabled = false;
      toast(e.message || "退出失败", true);
    }
  }

  // ------------------------------------------------------------- events & boot
  function bindEvents() {
    qsa(".nav-btn").forEach(function (b) {
      b.addEventListener("click", function () { switchPage(b.getAttribute("data-page")); });
    });
    $("overview-check-chip").addEventListener("click", function () { switchPage("selftest"); });
    $("service-exit-btn").addEventListener("click", exitService);
    $("close-window-btn").addEventListener("click", function () {
      window.close();
      window.setTimeout(function () { toast("浏览器不允许脚本关闭此窗口，请手动关闭本窗口。"); }, 220);
    });

    var dz = $("dropzone"), picker = $("file-picker");
    dz.addEventListener("click", function (ev) {
      if (ev.target === picker) return;
      picker.click();
    });
    dz.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); picker.click(); }
    });
    ["dragenter", "dragover"].forEach(function (name) {
      dz.addEventListener(name, function (ev) { ev.preventDefault(); ev.stopPropagation(); dz.classList.add("dragover"); });
    });
    ["dragleave", "drop"].forEach(function (name) {
      dz.addEventListener(name, function (ev) { ev.preventDefault(); ev.stopPropagation(); dz.classList.remove("dragover"); });
    });
    dz.addEventListener("drop", function (ev) {
      var files = ev.dataTransfer && ev.dataTransfer.files;
      if (files && files.length) uploadFiles(files, null);
    });
    picker.addEventListener("change", function () {
      if (picker.files && picker.files.length) uploadFiles(picker.files, null);
      picker.value = "";
    });
    $("replace-picker").addEventListener("change", function () {
      var rp = $("replace-picker");
      if (rp.files && rp.files.length && STATE.replaceDocId) uploadFiles(rp.files, STATE.replaceDocId);
      rp.value = ""; STATE.replaceDocId = null;
    });

    $("scan-inbox-btn").addEventListener("click", scanInbox);
    $("refresh-jobs-btn").addEventListener("click", loadJobs);
    $("refresh-library-btn").addEventListener("click", loadDocs);
    $("library-format").addEventListener("change", renderDocs);
    $("run-selftest-btn").addEventListener("click", runSelftest);

    qsa("[data-jobs-filter]").forEach(function (b) {
      b.addEventListener("click", function () {
        STATE.jobsFilter = b.getAttribute("data-jobs-filter") || "all";
        renderJobs();
      });
    });
    $("jobs-body").addEventListener("click", async function (ev) {
      var btn = ev.target.closest ? ev.target.closest("[data-job-act]") : null;
      if (!btn) return;
      var act = btn.getAttribute("data-job-act");
      var id = btn.getAttribute("data-job-id");
      btn.disabled = true;
      try {
        await apiJson("/api/admin/jobs/" + encodeURIComponent(id) + "/" + act, "POST", {});
        toast(act === "retry" ? "任务已重新排队。" : "已请求取消；当前步骤完成后停止。");
        await loadJobs(); loadBootstrap();
      } catch (e) { toast(e.message, true); btn.disabled = false; }
    });
    $("library-body").addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("[data-doc-act]") : null;
      if (!btn) return;
      docAction(btn.getAttribute("data-doc-act"), btn.getAttribute("data-doc-id"), btn);
    });

    window.setInterval(function () {
      if (document.hidden || STATE.stopped) return;
      STATE.tick++;
      if (STATE.page === "overview") {
        loadJobs();
        if (STATE.tick % 4 === 0) loadBootstrap();
      }
      if (STATE.page === "selftest" && STATE.selftest && STATE.selftest.running) refreshSelftest();
      if (STATE.page === "library" && STATE.tick % 6 === 0) loadDocs();
    }, 1800);
  }

  async function boot() {
    initToken();
    if (!TOKEN) {
      showFatal("这个页面没有访问令牌。请通过 Repertorium 程序或启动方式打开；不要手动输入或分享令牌。");
      return;
    }
    bindEvents();
    await loadBootstrap();
    await loadJobs();
    renderSelftest();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
