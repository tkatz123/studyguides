// Study Guides frontend. Generated with AI assistance (Claude, Anthropic).
// Talks to four Azure Functions endpoints:
//   POST /api/upload?class=&filename=   raw PDF body, returns 202 {"blob": "<class>/<uuid>-<filename>"}
//   GET  /api/guides?class=             [{id, title, created_at}], newest first
//   GET  /api/guides/{id}?class=        one whole guide document
//   DELETE /api/guides/{id}?class=      deletes the guide and its uploaded PDF, returns 204 (404 if already gone)
// Process runs on its own (Event Grid), so after an upload the page polls Get
// until the guide exists.
//
// Sources:
//   Fetch API:                     https://developer.mozilla.org/en-US/docs/Web/API/Fetch_API/Using_Fetch
//   <details> for answer toggles:  https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/details
//   Drag and drop upload:          https://developer.mozilla.org/en-US/docs/Web/API/HTML_Drag_and_Drop_API
//   history.replaceState links:    https://developer.mozilla.org/en-US/docs/Web/API/History/replaceState
//   Function keys (x-functions-key header): https://learn.microsoft.com/en-us/azure/azure-functions/function-keys-how-to
//   CORS on the Function App:      https://learn.microsoft.com/en-us/azure/azure-functions/functions-how-to-use-azure-function-app-settings#cors
//   Hosting from $web:             https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-static-website

(function () {
  "use strict";

  // The five fall 2026 classes. The tabs, the class codes sent to the API and the
  // #CLASS/id links all come from this list.
  const CLASSES = [
    { code: "IST615", name: "Cloud Management" },
    { code: "IST688", name: "Building Human-Centered AI Applications" },
    { code: "IST692", name: "Responsible AI" },
    { code: "IST707", name: "Machine Learning" },
    { code: "IST736", name: "Large Language Models" },
  ];

  // After an upload, check for the finished guide every 3 seconds and give up after 2 minutes.
  const POLL_INTERVAL_MS = 3000;
  const POLL_TIMEOUT_MS = 120000;
  // Length of the uuid that starts each uploaded file's blob name and becomes the guide's id.
  const UUID_LENGTH = 36;
  // localStorage key that remembers the last class opened.
  const STORAGE_KEY = "studyguides.class";

  // config.js (written by the deploy workflow, gitignored) supplies the API base URL and the
  // Function App host key. Until a real key is in place, the page shows a banner instead of
  // making calls that would fail.
  const config = window.STUDYGUIDES_CONFIG || {};
  const apiBase = (config.apiBase || "").replace(/\/+$/, "");
  const functionKey = config.functionKey || "";
  const configured = apiBase !== "" && functionKey !== "" && !functionKey.startsWith("PASTE_");

  // Page elements, looked up once.
  const el = {
    banner: document.getElementById("config-banner"),
    tabs: document.getElementById("class-tabs"),
    className: document.getElementById("class-name"),
    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("file-input"),
    uploadStatus: document.getElementById("upload-status"),
    uploadFile: document.getElementById("upload-file"),
    uploadMessage: document.getElementById("upload-message"),
    elapsed: document.getElementById("elapsed"),
    refresh: document.getElementById("refresh-btn"),
    list: document.getElementById("guide-list"),
    empty: document.getElementById("empty-state"),
    guide: document.getElementById("guide"),
  };

  // Page state. listRequest and guideRequest count requests, so a slow, older response is
  // dropped instead of overwriting a newer one.
  const state = {
    classCode: readSavedClass(),
    guideId: null,
    uploading: false,
    listRequest: 0,
    guideRequest: 0,
  };

  // ---------- small helpers ----------

  // Builds a DOM element. attrs sets class, text, on* event handlers or plain attributes;
  // children can be nodes or strings. Text goes in through textContent, so model output is
  // never parsed as HTML.
  function h(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value);
      }
    }
    for (const child of [].concat(children || [])) {
      if (child == null) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  // Resolves after ms milliseconds; used between polls.
  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // Formats an ISO timestamp as a short local date, or "" if it cannot be parsed.
  function formatDate(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }

  // Returns the last class opened, or the first class if none is saved or storage is blocked.
  function readSavedClass() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (CLASSES.some((c) => c.code === saved)) return saved;
    } catch (e) { /* storage blocked, fall through */ }
    return CLASSES[0].code;
  }

  // Remembers the selected class; failures (for example in private browsing) are ignored.
  function saveClass(code) {
    try { localStorage.setItem(STORAGE_KEY, code); } catch (e) { /* ignore */ }
  }

  // Keep blob names simple: the Upload function rejects "/" and the name ends up in a URL path.
  function safeFileName(name) {
    const stem = name.replace(/\.pdf$/i, "");
    const cleaned = stem.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/_+/g, "_").replace(/^_|_$/g, "");
    return (cleaned || "lecture") + ".pdf";
  }

  // ---------- API ----------

  // An error carrying the HTTP status (0 when the API could not be reached).
  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.status = status;
    }
  }

  // Calls the Functions API with the host key in the x-functions-key header. A network or
  // CORS failure, or a rejected key, becomes an ApiError with a readable message.
  async function api(path, options) {
    let response;
    try {
      response = await fetch(apiBase + path, {
        ...options,
        headers: { "x-functions-key": functionKey, ...((options && options.headers) || {}) },
      });
    } catch (e) {
      throw new ApiError("Could not reach the API. Check that CORS on the Function App allows this site.", 0);
    }
    if (response.status === 401 || response.status === 403) {
      throw new ApiError("The API rejected the function key. Check the host key in config.js.", response.status);
    }
    return response;
  }

  // Get: returns one guide, or null on 404. Used both to open a guide and to poll for a new one.
  async function fetchGuide(id, classCode) {
    const response = await api(`/guides/${encodeURIComponent(id)}?class=${encodeURIComponent(classCode)}`);
    if (response.status === 404) return null;
    if (!response.ok) throw new ApiError(`Could not load the guide (HTTP ${response.status}).`, response.status);
    return response.json();
  }

  // ---------- class tabs ----------

  // Draws the five class tabs and the selected class's full name.
  function renderTabs() {
    el.tabs.replaceChildren(
      ...CLASSES.map((c) =>
        h("button", {
          class: "class-tab",
          type: "button",
          role: "tab",
          "aria-selected": String(c.code === state.classCode),
          title: `${c.code} ${c.name}`,
          text: c.code.replace("IST", ""),
          onclick: () => selectClass(c.code),
        })
      )
    );
    const current = CLASSES.find((c) => c.code === state.classCode);
    el.className.textContent = `${current.code}: ${current.name}`;
  }

  // Switches to a class and reloads its guide list. keepGuide leaves the open guide on screen,
  // which is used when an upload finishes after the user moved to another class.
  function selectClass(code, keepGuide) {
    if (code === state.classCode && !keepGuide) return;
    state.classCode = code;
    saveClass(code);
    renderTabs();
    // A finished or failed upload's status belongs to the class it ran in, so clear it.
    // An upload still running keeps its status visible until it completes.
    if (!state.uploading) resetUploadStatus();
    if (!keepGuide) showEmpty();
    loadList();
  }

  // ---------- guide list ----------

  // List: loads the guides for the selected class, newest first. If the user switches class
  // before the response arrives, requestId no longer matches and the result is dropped.
  async function loadList() {
    const requestId = ++state.listRequest;
    const classCode = state.classCode;
    el.refresh.classList.add("is-spinning");
    el.list.replaceChildren(...[1, 2, 3].map(() => h("li", { class: "skeleton" })));

    try {
      const response = await api(`/guides?class=${encodeURIComponent(classCode)}`);
      if (!response.ok) throw new ApiError(`Could not load guides (HTTP ${response.status}).`, response.status);
      const guides = await response.json();
      if (requestId !== state.listRequest) return;

      if (guides.length === 0) {
        el.list.replaceChildren(h("li", { class: "list-note", text: "No guides yet for this class. Upload a deck to make one." }));
        return;
      }
      el.list.replaceChildren(
        ...guides.map((g) =>
          h("li", null, [
            h("button", {
              class: "guide-item",
              type: "button",
              "data-id": g.id,
              "aria-current": String(g.id === state.guideId),
              onclick: () => openGuide(g.id, classCode),
            }, [
              h("span", { class: "guide-item-title", text: g.title }),
              h("span", { class: "guide-item-date", text: formatDate(g.created_at) }),
            ]),
          ])
        )
      );
    } catch (e) {
      if (requestId !== state.listRequest) return;
      el.list.replaceChildren(h("li", { class: "list-note is-error", text: e.message }));
    } finally {
      if (requestId === state.listRequest) el.refresh.classList.remove("is-spinning");
    }
  }

  // Highlights the open guide in the list.
  function markCurrentInList() {
    for (const button of el.list.querySelectorAll(".guide-item")) {
      button.setAttribute("aria-current", String(button.dataset.id === state.guideId));
    }
  }

  // ---------- guide view ----------

  // Clears the guide view and removes the guide link from the address bar.
  function showEmpty() {
    state.guideId = null;
    el.guide.hidden = true;
    el.empty.hidden = false;
    markCurrentInList();
    if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  }

  // Shows placeholder bars while a guide loads.
  function showGuideLoading() {
    el.empty.hidden = true;
    el.guide.hidden = false;
    el.guide.replaceChildren(
      h("div", { class: "guide-loading" }, [
        h("div", { class: "skeleton tall" }),
        h("div", { class: "skeleton" }),
        h("div", { class: "skeleton" }),
        h("div", { class: "skeleton" }),
      ])
    );
  }

  // Opens a guide from the list or a link: sets the address bar to #class/id, then loads and
  // renders it. requestId ignores the response if another guide was opened in the meantime.
  async function openGuide(id, classCode) {
    const requestId = ++state.guideRequest;
    state.guideId = id;
    markCurrentInList();
    history.replaceState(null, "", `#${classCode}/${id}`);
    showGuideLoading();

    try {
      const guide = await fetchGuide(id, classCode);
      if (requestId !== state.guideRequest) return;
      if (!guide) throw new ApiError("That guide was not found. It may have been deleted.", 404);
      renderGuide(guide);
    } catch (e) {
      if (requestId !== state.guideRequest) return;
      el.guide.replaceChildren(h("p", { class: "guide-error", text: e.message }));
    }
  }

  // A guide section heading, with an item count or an extra control on the right.
  function sectionHead(title, count, extra) {
    return h("div", { class: "section-head" }, [
      h("h3", { class: "section-title", text: title }),
      extra || (count != null ? h("span", { class: "section-count", text: String(count) }) : null),
    ]);
  }

  // Lays out a guide: the meta row (class, AI-generated label, date, delete), title, source
  // file, summary, key concepts, definitions, and practice questions whose answers stay
  // hidden in <details> elements until clicked.
  function renderGuide(g) {
    el.empty.hidden = true;
    el.guide.hidden = false;

    const meta = h("div", { class: "guide-meta" }, [
      h("span", { class: "pill pill-class", text: g.class }),
      h("span", { class: "pill pill-ai", title: `Generated by ${g.model || "an AI model"}`, text: "AI-generated" }),
      g.created_at ? h("span", { text: formatDate(g.created_at) }) : null,
      deleteControl(g),
    ]);

    const sourceName = (g.source_blob || "").split("/").pop().slice(UUID_LENGTH + 1);

    const summary = h(
      "div",
      { class: "summary" },
      String(g.summary || "")
        .split(/\n\s*\n/)
        .filter((p) => p.trim() !== "")
        .map((p) => h("p", { text: p.trim() }))
    );

    const concepts = h("ol", { class: "concepts" }, (g.key_concepts || []).map((c) => h("li", { text: c })));

    const definitions = h(
      "dl",
      { class: "definitions" },
      (g.definitions || []).map((d) =>
        h("div", { class: "definition" }, [h("dt", { text: d.term }), h("dd", { text: d.definition })])
      )
    );

    const questions = (g.practice_questions || []).map((q, i) => {
      const details = h("details", { class: "question" }, [
        h("summary", null, [
          h("span", { class: "q-num", text: `Q${i + 1}` }),
          h("span", { class: "q-text", text: q.question }),
          h("span", { class: "q-toggle", text: "Show answer" }),
        ]),
        h("p", { class: "answer", text: q.answer }),
      ]);
      details.addEventListener("toggle", () => {
        details.querySelector(".q-toggle").textContent = details.open ? "Hide answer" : "Show answer";
        syncRevealAll();
      });
      return details;
    });

    const revealAll = h("button", { class: "reveal-all", type: "button", text: "Show all answers" });
    // Keeps the "Show all answers" button in step with the individual questions.
    function syncRevealAll() {
      const allOpen = questions.length > 0 && questions.every((d) => d.open);
      revealAll.textContent = allOpen ? "Hide all answers" : "Show all answers";
    }
    revealAll.addEventListener("click", () => {
      const open = !questions.every((d) => d.open);
      questions.forEach((d) => { d.open = open; });
    });

    el.guide.replaceChildren(
      meta,
      h("h2", { class: "guide-title", text: g.title }),
      sourceName ? h("p", { class: "guide-source", text: `From ${sourceName}` }) : null,
      h("section", { class: "guide-section" }, [sectionHead("Summary"), summary]),
      h("section", { class: "guide-section" }, [sectionHead("Key concepts", (g.key_concepts || []).length), concepts]),
      h("section", { class: "guide-section" }, [sectionHead("Definitions", (g.definitions || []).length), definitions]),
      h("section", { class: "guide-section" }, [
        sectionHead("Practice questions", null, questions.length ? revealAll : null),
        h("div", { class: "questions" }, questions),
      ])
    );
    el.guide.parentElement.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  // ---------- delete ----------

  // Two-step delete inside the page: the first click asks, the second deletes.
  function deleteControl(g) {
    const wrap = h("div", { class: "delete-wrap" });

    // The resting state: a single "Delete guide" button.
    function showStart() {
      wrap.replaceChildren(
        h("button", { class: "delete-btn", type: "button", text: "Delete guide", onclick: showConfirm })
      );
    }

    // The confirm step, with focus on Cancel so a stray Enter does not delete.
    function showConfirm() {
      const confirmBtn = h("button", { class: "delete-btn is-danger", type: "button", text: "Delete" });
      const cancelBtn = h("button", { class: "delete-btn", type: "button", text: "Cancel", onclick: showStart });
      confirmBtn.addEventListener("click", () => runDelete(confirmBtn, cancelBtn));
      wrap.replaceChildren(h("span", { class: "delete-ask", text: "Delete this guide and its PDF?" }), confirmBtn, cancelBtn);
      cancelBtn.focus();
    }

    // Delete: on 204 or 404, clears the view and reloads the list; any other status shows
    // the error with a Dismiss button.
    async function runDelete(confirmBtn, cancelBtn) {
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      confirmBtn.textContent = "Deleting...";
      try {
        const response = await api(
          `/guides/${encodeURIComponent(g.id)}?class=${encodeURIComponent(g.class)}`,
          { method: "DELETE" }
        );
        // 404 means the guide is already gone, which is what the user asked for.
        if (response.status !== 204 && response.status !== 404) {
          throw new ApiError(`Could not delete the guide (HTTP ${response.status}).`, response.status);
        }
        if (state.guideId === g.id) showEmpty();
        if (state.classCode === g.class) loadList();
      } catch (e) {
        wrap.replaceChildren(
          h("span", { class: "delete-ask is-error", text: e.message }),
          h("button", { class: "delete-btn", type: "button", text: "Dismiss", onclick: showStart })
        );
      }
    }

    showStart();
    return wrap;
  }

  // ---------- upload ----------

  // Updates the three upload steps (Uploading, Generating guide, Ready): steps before the
  // current one are done, and the current one is active, done or failed.
  function setStep(step, status) {
    for (const li of el.uploadStatus.querySelectorAll(".steps li")) {
      li.classList.remove("is-active", "is-done", "is-failed");
    }
    const order = ["upload", "process", "done"];
    const index = order.indexOf(step);
    order.forEach((name, i) => {
      const li = el.uploadStatus.querySelector(`[data-step="${name}"]`);
      if (i < index) li.classList.add("is-done");
      if (i === index) li.classList.add(status === "failed" ? "is-failed" : status === "done" ? "is-done" : "is-active");
    });
  }

  // Hides and clears the upload progress panel.
  function resetUploadStatus() {
    el.uploadStatus.hidden = true;
    el.uploadFile.textContent = "";
    el.elapsed.textContent = "";
    setMessage("");
  }

  // Sets the message under the upload steps, styled as an error when isError is true.
  function setMessage(text, isError) {
    el.uploadMessage.textContent = text || "";
    el.uploadMessage.classList.toggle("is-error", Boolean(isError));
  }

  // Upload, then poll. Posts the PDF to Upload, which returns 202 and the blob name; the first
  // 36 characters after the class are the future guide's id. Process runs separately, so the
  // page then polls Get every 3 seconds until the guide exists, for up to 2 minutes. Only one
  // upload runs at a time.
  async function uploadFile(file) {
    if (state.uploading) return;
    if (!configured) {
      el.banner.hidden = false;
      return;
    }
    if (!file) return;
    const looksLikePdf = file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
    if (!looksLikePdf) {
      el.uploadStatus.hidden = false;
      el.uploadFile.textContent = file.name;
      setStep("upload", "failed");
      setMessage("That file is not a PDF. Export the slides as a PDF and try again.", true);
      return;
    }

    const classCode = state.classCode;
    state.uploading = true;
    el.dropzone.classList.add("is-busy");
    el.uploadStatus.hidden = false;
    el.uploadFile.textContent = `${file.name} · ${classCode}`;
    el.elapsed.textContent = "";
    setStep("upload");
    setMessage("");

    let step = "upload";
    let timer = null;
    try {
      const filename = safeFileName(file.name);
      const response = await api(
        `/upload?class=${encodeURIComponent(classCode)}&filename=${encodeURIComponent(filename)}`,
        { method: "POST", headers: { "Content-Type": "application/pdf" }, body: file }
      );
      if (response.status !== 202) {
        const detail = (await response.text()).trim();
        throw new ApiError(detail || `Upload failed (HTTP ${response.status}).`, response.status);
      }
      const { blob } = await response.json();
      const id = blob.split("/")[1].slice(0, UUID_LENGTH);

      step = "process";
      setStep("process");
      setMessage("The model is reading the slides. This usually takes under a minute.");
      const started = Date.now();
      timer = setInterval(() => {
        el.elapsed.textContent = `${Math.round((Date.now() - started) / 1000)}s`;
      }, 1000);

      let guide = null;
      while (!guide && Date.now() - started < POLL_TIMEOUT_MS) {
        await sleep(POLL_INTERVAL_MS);
        guide = await fetchGuide(id, classCode);
      }
      if (!guide) {
        throw new ApiError(
          "No guide after two minutes. It may still be processing, so refresh the list in a minute. If it never appears, check the Process logs in Application Insights.",
          0
        );
      }

      step = "done";
      setStep("done", "done");
      setMessage(`Ready: ${guide.title}`);
      if (state.classCode !== classCode) selectClass(classCode, true);
      else loadList();
      state.guideRequest++;
      state.guideId = guide.id;
      history.replaceState(null, "", `#${classCode}/${guide.id}`);
      renderGuide(guide);
    } catch (e) {
      setStep(step, "failed");
      setMessage(e.message, true);
    } finally {
      clearInterval(timer);
      state.uploading = false;
      el.dropzone.classList.remove("is-busy");
      el.fileInput.value = "";
    }
  }

  // ---------- wiring ----------

  // A PDF can be chosen with the file picker or dropped on the drop zone.
  el.fileInput.addEventListener("change", () => uploadFile(el.fileInput.files[0]));

  ["dragenter", "dragover"].forEach((type) =>
    el.dropzone.addEventListener(type, (event) => {
      event.preventDefault();
      el.dropzone.classList.add("is-over");
    })
  );
  ["dragleave", "drop"].forEach((type) =>
    el.dropzone.addEventListener(type, () => el.dropzone.classList.remove("is-over"))
  );
  el.dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    uploadFile(event.dataTransfer.files[0]);
  });
  // Stop a PDF dropped beside the drop zone from navigating away from the page.
  window.addEventListener("dragover", (event) => event.preventDefault());
  window.addEventListener("drop", (event) => event.preventDefault());

  // The refresh button reloads the guide list.
  el.refresh.addEventListener("click", loadList);

  // Start-up: show the banner if config.js has no key, follow a #CLASS/id link if present,
  // draw the tabs and load the list.
  function init() {
    if (!configured) el.banner.hidden = false;

    // A link like #IST707/<id> opens that guide directly.
    const match = location.hash.match(/^#(IST\d{3})\/([0-9a-f-]{36})$/i);
    if (match && CLASSES.some((c) => c.code === match[1].toUpperCase())) {
      state.classCode = match[1].toUpperCase();
    }
    renderTabs();
    if (!configured) {
      el.list.replaceChildren(h("li", { class: "list-note", text: "Waiting for config.js." }));
      return;
    }
    loadList();
    if (match) openGuide(match[2], state.classCode);
  }

  init();
})();
