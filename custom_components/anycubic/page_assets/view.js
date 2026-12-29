  /* The view, shared by the printer page and the dashboard card. The script it is put into
     gives it: root (where its elements are), host (the element around them), NO_KEY (what to
     say when it must stop), and call(path, options, signal), which answers as fetch does and
     gives up when the signal says so, where it can. */
  var POLL_MS = 3000;
  var CAMERA_MS = 240000;
  var UNREACHABLE = "Home Assistant did not answer. Trying again.";
  /* How long an answer may take: a question, a button, and two that wait for the printer: a
     dryer and Print again.
     Past that it is given up, and taken back if it has not left yet: a request without an end
     would keep every button off for good. */
  var ASK_MS = 15000;
  var SEND_MS = 25000;
  var DRYER_MS = 90000;
  var AGAIN_MS = 75000;
  var LATE = new Error("no answer in time");
  var NO_ANSWER = "Home Assistant did not answer in time. Check the printer before you press it again.";
  var FAILED = "The request did not succeed.";
  var CAMERA_OFF = "Camera unavailable";
  var DASH = "–";
  /* The drying entities' ranges. */
  /* Until the status says where the setpoints are: the integration's defaults. */
  var TEMP_MIN = 35, TEMP_MAX = 65, TEMP_STEP = 5, TEMP_DEFAULT = 45;
  var HOURS_MIN = 1, HOURS_MAX = 12, HOURS_DEFAULT = 4;
  /* The set times of the dryer, in minutes: to start with, and to add to a run. */
  var START_PRESETS = [120, 240, 480], ADD_PRESETS = [30, 60, 120], ADD_DEFAULT = 60;
  var AUTO_FEED = "When a spool runs out during a print, the ACE goes on with another spool of the same "
    + "material and color. Turn it on before the print starts.";
  var TIME_WRONG = "Type a time from 0:01 to 12:00, such as 1:30.";
  var LOOKS = ["mountain", "dials", "basic"];
  var SPEEDS = ["silent", "standard", "sport"];
  /* A speed change counts as done when the printer says so: asked for every SPEED_ASK_MS,
     given up on after SPEED_WAIT_MS. */
  var SPEED_ASK_MS = 1000;
  var SPEED_WAIT_MS = 10000;
  var SPEED_UNCONFIRMED = "The printer has not confirmed the new speed.";
  /* The dials' ends, in degrees. */
  var TOPS = { nozzle: 320, bed: 120, chamber: 80 };

  function $(id) { return root.getElementById(id); }
  function text(id, value) { $(id).textContent = value; }

  var state = null;
  var inFlight = false;
  var polling = false;
  var cameraAsked = 0;
  var cameraShown = false;
  var stopped = false;
  var timers = [];
  /* A button's refusal stays on screen until the next press, or this long. */
  var ACTION_MESSAGE_MS = 8000;
  var actionAt = 0;
  var lightOn = null;
  var aces = {};
  var look = "";
  var speed = { mode: null, available: false, percent: null };
  var speedWanted = null;
  var speedAsked = 0;
  var speedTimer = 0;
  /* What the drawing shows. */
  var job = { kind: "none", done: 0, at: null, label: "", left: "", layer: "" };
  var temps = {};
  /* What only the card has (see showMore). */
  var more = { fields: {}, bed: null, again: false, bedClear: false };
  var asked = null;
  /* The question or explanation that is open: its box, and the button it stands at. */
  var opened = null;

  /* How wide the view is, as classes for the styles: a card is narrower than its window. */
  var WIDTHS = { slim: 379, narrow: 860, mid: 1150 };
  function measureWidth() {
    var width = host.clientWidth, wrap = host.querySelector(".wrap");
    if (!width) { return; }
    Object.keys(WIDTHS).forEach(function (name) { wrap.classList.toggle(name, width <= WIDTHS[name]); });
    wrap.classList.toggle("full", width >= 1400);
  }
  measureWidth();
  new ResizeObserver(function () { measureWidth(); placeBox(); }).observe(host);

  /* What a refusal says, as the page shows it: only our own short plain-text answers. */
  function refusal(resp) {
    var plain = (resp.headers.get("Content-Type") || "").indexOf("text/plain") === 0;
    var ours = [400, 403, 404, 409, 502].indexOf(resp.status) >= 0;
    if (!plain || !ours) { return Promise.resolve(FAILED); }
    return resp.text().then(function (body) {
      body = body.trim();
      return body && body.length <= 300 ? body : FAILED;
    }, function () { return FAILED; });
  }

  function message(value) {
    var box = $("message");
    box.textContent = value || "";
    box.hidden = !value;
  }

  function pill(label, kind) {
    var el = $("pill");
    el.textContent = label;
    el.className = "pill" + (kind ? " " + kind : "");
  }

  function minutes(value) {
    if (typeof value !== "number" || !isFinite(value) || value < 0) { return DASH; }
    var m = Math.round(value);
    if (m < 60) { return m + " min"; }
    return Math.floor(m / 60) + " h " + (m % 60) + " min";
  }

  function degrees(value) {
    return typeof value === "number" && isFinite(value) ? Math.round(value) + "°" : DASH;
  }

  function temperature(key, label, reading) {
    var actual = reading && number(reading.actual) ? reading.actual : null;
    var target = reading && number(reading.target) ? reading.target : 0;
    text(key, degrees(actual));
    text(key + "-target", target > 0 ? "target " + degrees(target) : "");
    $(key + "-bar").style.width = (target > 0 && actual !== null
      ? clamp(actual / target * 100, 0, 100) : 0) + "%";
    $(key + "-bar").parentNode.style.visibility = target > 0 ? "visible" : "hidden";
    temps[key] = { name: label, actual: actual, target: target, top: TOPS[key] };
  }

  /* Tell the drawing what to show: numbers and a few words, nothing else. */
  function draw() {
    if (!look) { return; }
    var moving = state === "Printing";
    host.dispatchEvent(new CustomEvent("scene", { detail: {
      look: look, kind: job.kind, done: job.done, at: job.at, label: job.label, left: job.left,
      layer: job.layer, moving: moving, mode: speed.mode || "", percent: speed.percent,
      pace: { silent: 0.5, sport: 1.3 }[speed.mode] || 1,
      temps: Object.keys(temps).map(function (key) { return temps[key]; })
    } }));
  }

  function setLook(value) {
    value = LOOKS.indexOf(value) >= 0 ? value : LOOKS[0];
    if (value === look) { return; }
    look = value;
    LOOKS.forEach(function (name) {
      host.classList.toggle(name, name === look);
      $("look-" + name).setAttribute("aria-pressed", name === look ? "true" : "false");
    });
  }

  var STATES = {
    Printing: ["Printing", ""],
    Pausing: ["Pausing", "paused"],
    Paused: ["Paused", "paused"],
    Cancelling: ["Stopping", "paused"],
    Operational: ["Idle", "offline"],
    Offline: ["Offline", "offline"]
  };

  function buttons() {
    var s = state;
    var paused = s === "Paused";
    $("pause").textContent = paused ? "Resume" : "Pause";
    $("pause").disabled = inFlight || !(s === "Printing" || paused);
    var canStop = s === "Printing" || paused || s === "Pausing";
    $("stop").disabled = inFlight || !canStop;
    $("stop-yes").disabled = inFlight;
    $("stop-no").disabled = inFlight;
    var again = more.again && s === "Operational";
    $("again").hidden = !again;
    $("again").disabled = inFlight;
    $("pause").hidden = again;
    $("sure-yes").disabled = inFlight;
    if (more.bed) { more.bed.disabled = inFlight || !more.bedClear; }
    $("light").disabled = inFlight;
    LOOKS.forEach(function (name) { $("look-" + name).disabled = inFlight || stopped; });
    SPEEDS.forEach(function (mode) {
      $("speed-" + mode).disabled = inFlight || !speed.available || speedWanted !== null;
      $("speed-" + mode).classList.toggle("wait", speedWanted === mode);
    });
    text("speed-note", speedWanted !== null ? "Waiting for the printer" : "");
    draw();
    Object.keys(aces).forEach(function (id) { aceButtons(aces[id]); });
    if (opened && !inFlight && opened.button.disabled) { closeBox(); }
    placeBox();
  }

  function clearJob() {
    text("file", "");
    text("percent", "");
    text("layer", "");
    text("left", DASH);
    text("elapsed", DASH);
    $("times").hidden = true;
    $("bar").hidden = true;
    job = { kind: "none", done: 0, at: null, label: $("pill").textContent, left: "", layer: "" };
  }

  function showJob(doc) {
    var own = doc.anycubic || {};
    if (typeof own.name === "string" && own.name) {
      text("name", own.name);
      if (root === document) { document.title = own.name; }
    }
    var known = STATES[doc.state] || [String(doc.state || DASH), "offline"];
    pill(known[0], known[1]);
    state = doc.state;
    var active = ["Printing", "Pausing", "Paused", "Cancelling"].indexOf(doc.state) >= 0;
    if (!active) {
      clearJob();
      if (doc.state === "Operational") { job.kind = "idle"; }
      return;
    }
    var file = doc.job && doc.job.file && doc.job.file.display;
    text("file", typeof file === "string" && file ? file : DASH);
    var done = doc.progress && doc.progress.completion;
    done = number(done) ? Math.min(100, done) : null;
    text("percent", done === null ? "" : Math.round(done) + "%");
    var layer = number(own.layer) && number(own.layers) && own.layers > 0
      ? own.layer + " of " + own.layers : "";
    text("layer", layer);
    $("layer-box").hidden = !layer;
    text("left", minutes(own.left_minutes));
    text("elapsed", minutes(own.elapsed_minutes));
    $("times").hidden = false;
    $("bar").value = done || 0;
    $("bar").hidden = false;
    job = { kind: "job", done: done || 0, at: done === null ? null : Math.round(done), label: known[0],
            left: number(own.left_minutes) ? minutes(own.left_minutes) : "", layer: layer ? "Layer " + layer : "" };
  }

  function showTemperatures(doc) {
    var t = (doc && doc.temperature) || {};
    temperature("nozzle", "Nozzle", t.tool0);
    temperature("bed", "Bed", t.bed);
    $("chamber-box").hidden = !t.chamber;
    if (t.chamber) { temperature("chamber", "Chamber", t.chamber); } else { delete temps.chamber; }
  }

  function noCamera(note) {
    cameraShown = false;
    picture("");
    $("cam").hidden = true;
    text("camnote", note);
    $("camnote").hidden = false;
    $("zoom").disabled = true;
    viewer(false);
  }

  /* The video, in an empty frame of its own. WebKit (OrcaSlicer on a Mac, Safari) keeps the stream
     of a picture that got another address or was taken out, and it has six connections to a
     server: after a few new addresses nothing else got through, no button and no status. Taking
     its frame out does end a stream. The one before stays until the new one shows, or for
     SWAP_MS. An empty address: no video. */
  var SWAP_MS = 5000;
  var pictured = "", shown = null;
  function picture(url) {
    if (url === pictured) { return; }
    pictured = url;
    if (!url) { shown = null; }
    Array.from($("cam").children).forEach(function (old) { if (old !== shown) { old.remove(); } });
    if (!url) { return; }
    var frame = document.createElement("iframe");
    function show() {
      if (pictured !== url || shown === frame) { return; }
      if (shown) { shown.remove(); }
      shown = frame;
    }
    frame.title = "Live camera";
    frame.tabIndex = -1;
    /* Again when a dashboard moves the card: the frame is empty then. */
    frame.addEventListener("load", function () {
      var page = frame.contentDocument;
      if (pictured !== url || !page || !page.body || page.body.firstChild) { return; }
      var img = page.createElement("img");
      img.alt = "Live camera";
      Object.assign(img.style, { position: "absolute", left: "0", top: "0", width: "100%", height: "100%",
                                 objectFit: "contain" });
      img.addEventListener("load", show);
      img.addEventListener("error", function () {
        if (pictured === url && frame.isConnected) { cameraLost(); }
      });
      page.body.appendChild(img);
      img.src = url;
    });
    $("cam").appendChild(frame);
    window.setTimeout(show, SWAP_MS);
  }

  /* The video large, over the page. The same picture, moved: no second stream. */
  function viewer(open) {
    host.classList.toggle("big", open);
    $("viewer").hidden = !open;
    raise($("viewer"), open);
    raise($("zoom"), open);
    $("zoom").setAttribute("aria-label", open ? "Close the large video" : "Open the video large");
  }

  /* In a card: above the dashboard around it, whatever that is made of. */
  function raise(node, open) {
    if (root === document || !node.showPopover || open === node.hasAttribute("popover")) { return; }
    if (open) {
      node.setAttribute("popover", "manual");
      node.showPopover();
    } else {
      node.removeAttribute("popover");
    }
  }

  /* The video in a window of its own, where the program showing this page allows one. */
  function cameraWindow(url) {
    if (!cameraAddress(url)) { return; }
    window.open(url, "_blank", "noopener,width=1280,height=760");
  }

  function trouble(value) {
    actionAt = 0;
    state = null;
    pill("Error", "error");
    message(value);
    clearJob();
    showTemperatures(null);
    showStatus(null);
    if (!look) { setLook(""); }
    if (!cameraShown) { noCamera(CAMERA_OFF); }
    buttons();
  }

  /* No key, or a key Home Assistant refused: say how to open the page, and call nothing
     more until the page is loaded again. */
  function stop() {
    stopped = true;
    while (timers.length) { window.clearInterval(timers.pop()); }
    trouble(NO_KEY);
    noCamera(CAMERA_OFF);
  }

  /* An answer shown only while the page has not stopped: a poll can still be in flight
     when a button's 401 stops the page. */
  function live(show) { return function (doc) { if (!stopped) { show(doc); } }; }

  function poll() {
    if (polling || stopped) { return; }
    polling = true;
    ask("api/job").then(function (resp) {
      if (resp.status === 401) { stop(); return null; }
      if (!resp.ok) { return refusal(resp).then(live(trouble)); }
      return resp.json().then(function (job) {
        if (stopped) { return null; }
        showJob(job);
        return ask("api/printer").then(function (printer) {
          if (printer.status === 401) { stop(); return null; }
          if (printer.ok) { return printer.json().then(live(showTemperatures)); }
          showTemperatures(null);
          return null;
        });
      }).then(function () {
        if (stopped) { return null; }
        return ask("api/anycubic/status").then(function (extra) {
          if (extra.status === 401) { stop(); return null; }
          if (extra.ok) { return extra.json().then(live(showStatus)); }
          showStatus(null);
          return null;
        });
      }).then(function () {
        if (stopped) { return; }
        if (!actionAt || Date.now() - actionAt >= ACTION_MESSAGE_MS) {
          message("");
          actionAt = 0;
        }
        buttons();
        if (!cameraAsked) { camera(); }
      });
    }).catch(function () {
      if (!stopped) { trouble(UNREACHABLE); }
    }).then(function () { polling = false; });
  }

  /* Only Home Assistant's camera proxy on this server, as the API gives it: no other
     path, no way out of it, and nothing a browser would drop or turn into a slash. */
  function cameraAddress(url) {
    return typeof url === "string"
      && url.indexOf("/api/camera_proxy_stream/") === 0
      && !/[\s\u0000-\u001f\u007f]/.test(url)
      && url.indexOf("..") < 0
      && !/%2e/i.test(url)
      && url.indexOf("\\") < 0;
  }

  function camera() {
    if (stopped) { return; }
    cameraAsked = Date.now();
    ask("api/anycubic/camera").then(function (resp) {
      if (resp.status === 401) { stop(); return null; }
      if (!resp.ok) { noCamera(CAMERA_OFF); return null; }
      return resp.json().then(function (doc) {
        if (stopped) { return; }
        var url = doc && doc.url;
        text("source", doc && typeof doc.source === "string" && doc.source ? " · " + doc.source : "");
        if (!cameraAddress(url)) {
          noCamera(CAMERA_OFF);
          return;
        }
        $("cam").hidden = false;
        picture(url);
        $("camnote").hidden = true;
        $("zoom").disabled = false;
        cameraShown = true;
      });
    }).catch(function () {
      if (!stopped) { noCamera(CAMERA_OFF); }
    });
  }

  function cameraLost() {
    /* The camera's access token changes over time: ask for a new address, at most every
       ten seconds. */
    noCamera("Reconnecting the camera");
    if (!stopped && Date.now() - cameraAsked > 10000) { camera(); }
  }

  function answered(value) {
    message(value);
    actionAt = Date.now();
  }

  /* Every button but the dryer's (slowpost) goes through here: one request at a time, all buttons disabled meanwhile.
     The promise it gives tells whether the request was taken. */
  function post(rel, body, limit) {
    if (inFlight || stopped) { return; }
    inFlight = true;
    buttons();
    return send(rel, body, limit).then(function (taken) {
      inFlight = false;
      closeBox();
      buttons();
      poll();
      return taken;
    });
  }

  /* For a request the printer takes several seconds to carry out: the other buttons, Stop
     above all, work meanwhile. The caller sees to it that it is sent once. */
  function slowpost(rel, body, limit) {
    return send(rel, body, limit).then(function (taken) { poll(); return taken; });
  }

  /* call(), given up after a time. */
  function ask(rel, options, limit) {
    var control = window.AbortController ? new window.AbortController() : null;
    return new Promise(function (resolve, reject) {
      var timer = window.setTimeout(function () {
        reject(LATE);
        if (control) { control.abort(); }
      }, limit || ASK_MS);
      call(rel, options, control ? control.signal : undefined).then(function (resp) {
        window.clearTimeout(timer);
        resolve(resp);
      }, function (error) {
        window.clearTimeout(timer);
        reject(error);
      });
    });
  }

  function send(rel, body, limit) {
    message("");
    actionAt = 0;
    var taken = false;
    return ask(rel, { method: "POST", body: body }, limit || SEND_MS).then(function (resp) {
      if (resp.status === 401) { stop(); return null; }
      if (resp.ok) { taken = true; return null; }
      return refusal(resp).then(function (text) { if (!stopped) { answered(text); } });
    }).catch(function (error) {
      if (!stopped) { answered(error === LATE ? NO_ANSWER : UNREACHABLE); }
    }).then(function () { return taken && !stopped; });
  }

  /* What to do once a request was taken; nothing when it was refused or never sent. */
  function after(sent, then) {
    if (sent) { sent.then(function (taken) { if (taken) { then(); buttons(); } }); }
  }

  $("pause").addEventListener("click", function () {
    post("api/job", { command: "pause", action: state === "Paused" ? "resume" : "pause" });
  });
  $("stop").addEventListener("click", function () { openBox("confirm", $("stop")); });
  $("stop-no").addEventListener("click", closeBox);
  $("stop-yes").addEventListener("click", function () {
    yes("api/job", { command: "cancel" });
  });

  /* A question or an explanation opens at the button that was pressed, in every look: under
     it, or above it where there is no room, and never over the video. One at a time. */
  var BOX_GAP = 8, ANSWER_AFTER_MS = 500;
  function openBox(id, button) {
    if (opened && opened.button === button) { return; }
    closeBox();
    var box = $(id);
    box.hidden = false;
    var at = button.getBoundingClientRect(), around = host.getBoundingClientRect();
    var video = $("zoom").getBoundingClientRect();
    var under = at.bottom + BOX_GAP + box.offsetHeight, over = at.top - BOX_GAP - box.offsetHeight;
    var fits = under <= Math.min(around.bottom, window.innerHeight);
    var free = over >= Math.max(around.top, 0) && (over >= video.bottom || at.top <= video.top
      || at.left >= video.right);
    opened = { box: box, button: button, since: Date.now(), above: !fits && (free || under > around.bottom) };
    placeBox();
    box.scrollIntoView({ block: "nearest" });
    box.querySelector("button:last-of-type").focus({ preventScroll: true });
  }

  /* Again after every change of the page: what is above the button can grow or go. */
  function placeBox() {
    if (!opened) { return; }
    var box = opened.box, at = opened.button.getBoundingClientRect(), around = host.getBoundingClientRect();
    if (!at.width) { closeBox(); return; }
    box.style.left = box.style.top = "0";
    var zero = box.getBoundingClientRect();
    var x = clamp(at.left, around.left + BOX_GAP, Math.max(around.left + BOX_GAP, around.right - BOX_GAP - zero.width));
    var y = opened.above ? at.top - BOX_GAP - zero.height : at.bottom + BOX_GAP;
    box.style.left = x - zero.left + "px";
    box.style.top = y - zero.top + "px";
  }

  function closeBox() {
    if (!opened) { return; }
    var was = opened, inside = was.box.contains(root.activeElement);
    opened = null;
    was.box.hidden = true;
    if (inside) { was.button.focus({ preventScroll: true }); }
  }

  /* The page can move when a box opens, so the second press of a double click can land on its
     yes: no answer is taken that soon. */
  function yes(rel, body, limit) {
    if (opened && Date.now() - opened.since >= ANSWER_AFTER_MS) { post(rel, body, limit); }
  }

  /* A press anywhere else is a no. */
  host.addEventListener("click", function (event) {
    if (opened && !opened.box.contains(event.target) && !opened.button.contains(event.target)) { closeBox(); }
  });
  $("help-close").addEventListener("click", closeBox);

  /* A question before something that cannot be taken back: its button, its text, the answer, what to send. */
  function sure(button, question, label, rel) {
    text("sure-text", question);
    text("sure-yes", label);
    asked = rel;
    openBox("sure", button);
  }
  $("sure-no").addEventListener("click", closeBox);
  $("sure-yes").addEventListener("click", function () {
    yes(asked, {}, asked === "api/anycubic/print_again" ? AGAIN_MS : undefined);
  });
  $("again").addEventListener("click", function () {
    sure($("again"), "Print the last file again?", "Print again", "api/anycubic/print_again");
  });

  $("light").addEventListener("click", function () {
    post("api/anycubic/light", { on: lightOn !== true });
  });

  LOOKS.forEach(function (name) {
    $("look-" + name).addEventListener("click", function () {
      if (look === name) { return; }
      after(post("api/anycubic/look", { look: name }), function () { setLook(name); });
    });
  });

  $("zoom").addEventListener("click", function () { viewer($("viewer").hidden); });
  $("viewer-close").addEventListener("click", function () { viewer(false); });
  $("viewer-window").addEventListener("click", function () {
    cameraWindow(pictured);
    viewer(false);
  });
  /* In a card on the view itself: what is around it outlives it, and would keep it. */
  (root === document ? document : host).addEventListener("keydown", function (event) {
    if (event.key === "Escape") { viewer(false); closeBox(); }
  });

  /* --- the print speed --------------------------------------------------------------- */

  /* The switch stays where the printer is until the printer itself reports the new speed:
     one that ignores the change must not read as changed. */
  SPEEDS.forEach(function (mode) {
    $("speed-" + mode).addEventListener("click", function () {
      if (inFlight || stopped || speed.mode === mode) { return; }
      /* Shown as wanted from the press on, not only once it was taken. */
      speedWanted = mode;
      window.clearTimeout(speedTimer);
      post("api/anycubic/speed", { mode: mode }).then(function (taken) {
        if (!taken) {
          speedWanted = null;
        } else if (speedWanted === mode) {
          speedAsked = Date.now();
          speedTimer = window.setTimeout(askSpeed, SPEED_ASK_MS);
        }
        buttons();
      });
    });
  });

  function askSpeed() {
    if (stopped || speedWanted === null) { return; }
    if (Date.now() - speedAsked >= SPEED_WAIT_MS) {
      speedWanted = null;
      answered(SPEED_UNCONFIRMED);
      buttons();
      return;
    }
    poll();
    speedTimer = window.setTimeout(askSpeed, SPEED_ASK_MS);
  }

  function showSpeed(doc) {
    var known = !!doc && typeof doc === "object";
    var percent = known && doc.percent && typeof doc.percent === "object" ? doc.percent : null;
    speed = { mode: known && SPEEDS.indexOf(doc.mode) >= 0 ? doc.mode : null,
              available: known && doc.available === true, percent: percent };
    if (!speed.available || speed.mode === speedWanted) { speedWanted = null; }
    $("speed").hidden = !known;
    $("speed").className = speed.available ? "speed" : "speed off";
    $("speeds").className = "capsule " + (speed.mode || "");
    SPEEDS.forEach(function (mode) {
      var one = $("speed-" + mode);
      one.setAttribute("aria-pressed", speed.mode === mode ? "true" : "false");
      one.querySelector("em").textContent = percent && number(percent[mode])
        ? Math.round(percent[mode]) + "%" : "";
    });
  }

  /* --- the chamber light and the ACE units ------------------------------------------ */

  function el(tag, cls, value) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (value !== undefined) { node.textContent = value; }
    return node;
  }

  function button(cls, label) {
    var node = el("button", cls, label);
    node.type = "button";
    return node;
  }

  function number(value) {
    return typeof value === "number" && isFinite(value) && value >= 0;
  }

  /* Only exactly #rrggbb reaches a style. */
  function slotColor(value) {
    return typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value) ? value : null;
  }

  function clamp(value, low, high) { return Math.max(low, Math.min(high, value)); }

  function stepper(onMinus, onPlus) {
    var box = el("span", "step");
    var minus = button("", "−");
    var value = el("span", "");
    var plus = button("", "+");
    minus.addEventListener("click", onMinus);
    plus.addEventListener("click", onPlus);
    box.appendChild(minus);
    box.appendChild(value);
    box.appendChild(plus);
    return { root: box, minus: minus, value: value, plus: plus };
  }

  /* A time as typed, in minutes: 1:30, 2 h, 1.5 h, 1 h 30, 90 min. A number alone is hours
     up to the longest run, and minutes above it. Null for anything else. */
  function typedMinutes(value) {
    var t = value.trim().toLowerCase().replace(",", ".");
    var found = /^(\d{1,2}):([0-5]\d)$/.exec(t) || /^(\d{1,2}) ?h ?([0-5]?\d) ?(?:m|min)?$/.exec(t);
    var total = null;
    if (found) {
      total = Number(found[1]) * 60 + Number(found[2]);
    } else if ((found = /^(\d{1,3}(?:\.\d{1,2})?) ?(h|m|min)?$/.exec(t))) {
      var hours = found[2] === "h" || (!found[2] && (Number(found[1]) <= HOURS_MAX || t.indexOf(".") > 0));
      total = Math.round(Number(found[1]) * (hours ? 60 : 1));
    }
    return total !== null && total >= 1 && total <= HOURS_MAX * 60 ? total : null;
  }

  function clock(total) {
    var rest = total % 60;
    return Math.floor(total / 60) + ":" + (rest < 10 ? "0" : "") + rest;
  }

  function aceCard(id) {
    var v = { id: id, temp: TEMP_DEFAULT, touched: false, doc: null, running: null, adding: false, sending: false };
    v.root = el("div", "card ace");
    var head = el("div", "head");
    v.name = el("h2", "");
    v.meta = el("div", "meta");
    head.appendChild(v.name);
    head.appendChild(v.meta);
    v.root.appendChild(head);
    v.slots = el("div", "slots");
    v.root.appendChild(v.slots);
    var ctl = el("div", "acectl");
    /* Dryer: a row of set times, then the temperature (or, while it runs, Add time), a time to
       type, and Start or Stop. */
    v.dry = button("small", "Start drying");
    v.stepRow = el("div", "ctlrow three");
    v.presets = [0, 1, 2].map(function (at) {
      var preset = button("", "");
      preset.addEventListener("click", function () {
        if (dryingNow(v)) { addTime(v, ADD_PRESETS[at]); return; }
        v.time.value = clock(START_PRESETS[at]);
        v.touched = true;
      });
      v.stepRow.appendChild(preset);
      return preset;
    });
    v.tempStep = stepper(function () { setTemp(v, v.temp - TEMP_STEP); },
                         function () { setTemp(v, v.temp + TEMP_STEP); });
    v.timeBox = el("label", "step typed");
    v.time = el("input");
    v.time.type = "text";
    v.time.maxLength = 10;
    v.time.value = clock(HOURS_DEFAULT * 60);
    v.time.setAttribute("aria-label", "Drying time, hours and minutes");
    v.time.setAttribute("autocomplete", "off");
    v.timeBox.appendChild(v.time);
    v.timeBox.appendChild(el("small", "", "h:mm"));
    v.add = button("", "Add time");
    v.stepRow.appendChild(v.tempStep.root);
    v.stepRow.appendChild(v.timeBox);
    v.stepRow.appendChild(v.add);
    v.stepRow.appendChild(v.dry);
    var feedRow = el("div", "ctlrow");
    feedRow.appendChild(el("span", "", "Auto Feed"));
    v.help = button("help", "?");
    v.help.setAttribute("aria-label", "What Auto Feed does");
    v.help.addEventListener("click", function () {
      if (opened && opened.button === v.help) { closeBox(); return; }
      text("help-text", AUTO_FEED);
      openBox("help", v.help);
    });
    feedRow.appendChild(v.help);
    v.feed = button("switch");
    v.feed.setAttribute("aria-label", "Auto Feed");
    feedRow.appendChild(v.feed);
    ctl.appendChild(v.stepRow);
    ctl.appendChild(feedRow);
    v.root.appendChild(ctl);
    v.dry.addEventListener("click", function () {
      if (dryingNow(v)) {
        dryer(v, { box: v.id, action: "stop" });
      } else {
        startDrying(v);
      }
    });
    v.add.addEventListener("click", function () { addTyped(v); });
    v.time.addEventListener("input", function () { v.touched = true; });
    /* Shown as it was understood: 30 becomes 0:30. */
    v.time.addEventListener("change", function () {
      var total = typedMinutes(v.time.value);
      if (total !== null) { v.time.value = clock(total); }
    });
    v.time.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || event.repeat) { return; }
      if (dryingNow(v)) { addTyped(v); } else { startDrying(v); }
    });
    v.feed.addEventListener("click", function () {
      post("api/anycubic/ace/auto_feed", { box: v.id, on: !(v.doc && v.doc.auto_feed === true) });
    });
    showSteppers(v);
    return v;
  }

  /* While time is added the dryer is off for a moment: that is still the same run. */
  function dryingNow(v) {
    return v.adding || !!(v.doc && v.doc.drying && v.doc.drying.active === true);
  }

  function startDrying(v) {
    var total = typedMinutes(v.time.value);
    if (total === null) { answered(TIME_WRONG); return; }
    dryer(v, { box: v.id, action: "start", temp: v.temp, minutes: total });
  }

  /* Every request to a dryer: one at a time for each, as it waits for the one before it. */
  function dryer(v, body) {
    if (v.sending || inFlight || stopped) { return; }
    v.adding = body.action === "add";
    v.sending = true;
    if (v.doc) { showAce(v, v.doc); }
    slowpost("api/anycubic/ace/drying", body, DRYER_MS).then(function (taken) {
      v.adding = v.sending = false;
      /* The last status can be from before, or from the moment the dryer was off. */
      if (taken && v.doc && v.doc.drying) {
        v.doc.drying.active = body.action !== "stop";
        v.doc.drying.remaining_minutes = null;
      }
      if (!stopped && v.doc) { showAce(v, v.doc); }
    });
  }

  function addTyped(v) {
    var total = typedMinutes(v.time.value);
    if (total === null) { answered(TIME_WRONG); return; }
    addTime(v, total);
  }

  function addTime(v, total) {
    dryer(v, { box: v.id, action: "add", minutes: total });
  }

  function setTemp(v, value) {
    v.temp = clamp(value, TEMP_MIN, TEMP_MAX);
    v.touched = true;
    showSteppers(v);
  }

  function showSteppers(v) {
    v.tempStep.value.textContent = v.temp + "°";
    aceButtons(v);
  }

  function aceButtons(v) {
    v.dry.disabled = v.add.disabled = inFlight || v.sending;
    v.presets.forEach(function (preset) { preset.disabled = inFlight || v.sending; });
    v.feed.disabled = inFlight;
    v.tempStep.minus.disabled = inFlight || v.temp <= TEMP_MIN;
    v.tempStep.plus.disabled = inFlight || v.temp >= TEMP_MAX;
  }

  function slotRow(slot, loadedSlot) {
    var loaded = number(slot.index) && slot.index === loadedSlot;
    var row = el("div", loaded ? "slot loaded" : "slot");
    var dot = el("span", "sw");
    var color = slotColor(slot.color);
    if (color) { dot.style.backgroundColor = color; } else { dot.className = "sw none"; }
    if (color && number(slot.remaining)) {
      dot.style.setProperty("--left", String(clamp(Math.round(slot.remaining), 0, 100)));
    }
    row.appendChild(dot);
    row.appendChild(el("span", "n", number(slot.index) ? String(slot.index + 1) : ""));
    var material = typeof slot.material === "string" && slot.material;
    row.appendChild(el("strong", material ? "" : "empty", material || (slot.loaded ? "Unknown" : "Empty")));
    row.appendChild(el("span", "pct", number(slot.remaining) ? Math.round(slot.remaining) + "%" : ""));
    if (loaded) { row.appendChild(el("span", "tag", "LOADED")); }
    return row;
  }

  function showAce(v, doc) {
    v.doc = doc;
    v.name.textContent = typeof doc.name === "string" && doc.name ? doc.name : "ACE";
    var drying = doc.drying;
    var active = dryingNow(v);
    var parts = [];
    if (number(doc.humidity)) { parts.push(Math.round(doc.humidity) + "% humidity"); }
    if (number(doc.temp)) { parts.push(Math.round(doc.temp) + "°"); }
    var left = drying && number(drying.remaining_minutes) && drying.remaining_minutes > 0
      ? minutes(drying.remaining_minutes) : null;
    if (drying) {
      parts.push(v.adding ? "adding time" : active ? (left ? "drying, " + left + " left" : "drying")
        : "not drying");
    }
    v.meta.textContent = parts.join(" · ");
    while (v.slots.firstChild) { v.slots.removeChild(v.slots.firstChild); }
    var loadedSlot = number(doc.loaded_slot) ? doc.loaded_slot : null;
    (Array.isArray(doc.slots) ? doc.slots : []).forEach(function (slot) {
      if (slot && typeof slot === "object") { v.slots.appendChild(slotRow(slot, loadedSlot)); }
    });
    v.stepRow.hidden = !drying;
    if (drying) {
      v.dry.textContent = active ? "Stop drying" : "Start drying";
      v.dry.className = active ? "small stop" : "small";
      /* The temperature applies only to a start. */
      v.tempStep.root.hidden = active;
      v.add.hidden = !active;
      v.presets.forEach(function (preset, at) {
        preset.textContent = active ? "+" + minutes(ADD_PRESETS[at]).replace(" 0 min", "")
          : START_PRESETS[at] / 60 + " h";
      });
      /* A time typed for a start is not one to add, nor the other way around. */
      if (v.running !== active) {
        v.running = active;
        v.touched = false;
        v.time.value = clock(active ? ADD_DEFAULT : HOURS_DEFAULT * 60);
        /* So a second Enter does not add time to the run the first one started. */
        v.time.blur();
      }
      /* Untouched, the temperature and the time follow the stored setpoints, so a Start nobody
         adjusted sends what the drying entities show. */
      if (!v.touched) {
        var setTemp = drying.set_temp;
        var setHours = drying.set_hours;
        if (number(setTemp) && setTemp >= TEMP_MIN && setTemp <= TEMP_MAX
            && (setTemp - TEMP_MIN) % TEMP_STEP === 0) {
          v.temp = setTemp;
        }
        if (!active && number(setHours) && setHours >= HOURS_MIN && setHours <= HOURS_MAX
            && setHours % 1 === 0) {
          v.time.value = clock(setHours * 60);
        }
      }
    }
    v.feed.setAttribute("aria-pressed", doc.auto_feed === true ? "true" : "false");
    showSteppers(v);
  }

  /* --- targets, fans, the bed and Print again: only where the status has them (the card) --- */

  /* A number to set: typed, or a step at a time, sent when it has been left alone for a moment.
     It shows what was asked for until the printer has it, or for WANTED_MS. */
  var SEND_AFTER_MS = 900, WANTED_MS = 10000;
  function numberField(key) {
    var f = { key: key, entry: null, wanted: null, until: 0, timer: 0, typing: false };
    f.root = el("div", "f");
    f.label = el("span", "");
    f.step = stepper(function () { bump(f, -1); }, function () { bump(f, 1); });
    f.input = el("input");
    f.input.type = "text";
    f.input.maxLength = 6;
    f.input.setAttribute("inputmode", "numeric");
    f.input.setAttribute("autocomplete", "off");
    f.step.root.replaceChild(f.input, f.step.value);
    f.root.appendChild(f.label);
    f.root.appendChild(f.step.root);
    f.input.addEventListener("focus", function () { f.input.select(); });
    f.input.addEventListener("input", function () { f.typing = true; });
    f.input.addEventListener("change", function () {
      var found = /^\s*(\d{1,3})\s*(?:%|° ?[cf]?|[cf])?\s*$/i.exec(f.input.value);
      var value = found ? Number(found[1]) : null;
      f.typing = false;
      if (value === null || value < f.entry.min || value > f.entry.max) {
        answered(f.entry.label + ": type a number from " + f.entry.min + " to " + f.entry.max + ".");
        showNumber(f);
        return;
      }
      want(f, value, 0);
    });
    /* Put back as it was, there is no change. */
    f.input.addEventListener("blur", function () { f.typing = false; });
    f.input.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.repeat) { f.input.blur(); }
    });
    return f;
  }

  function bump(f, way) {
    /* Fans move in tens: one at a time would take a hundred presses. */
    var by = f.entry.unit === "%" ? 10 : f.entry.step;
    var from = f.wanted !== null ? f.wanted : f.entry.value;
    if (from === null) { from = f.entry.min; }
    var next = way > 0 ? Math.floor(from / by + 1) * by : Math.ceil(from / by - 1) * by;
    want(f, clamp(next, f.entry.min, f.entry.max), SEND_AFTER_MS);
  }

  function want(f, value, wait) {
    window.clearTimeout(f.timer);
    f.wanted = value;
    f.until = Date.now() + WANTED_MS + wait;
    f.timer = window.setTimeout(function () {
      f.timer = 0;
      if (stopped) { return; }
      /* Sent even when the last status has this value: another may be on its way. */
      slowpost("api/anycubic/number", { key: f.key, value: value }).then(function (taken) {
        /* Refused: back to what the printer has, unless another number is on its way. */
        if (!taken && !f.timer && f.wanted === value) { f.wanted = null; }
        showNumber(f);
      });
    }, wait);
    showNumber(f);
  }

  function showNumber(f) {
    var e = f.entry;
    if (f.wanted !== null && !f.timer && (f.wanted === e.value || Date.now() > f.until)) { f.wanted = null; }
    var value = f.wanted !== null ? f.wanted : e.value;
    f.label.textContent = e.label;
    f.input.setAttribute("aria-label", e.label);
    if (!f.typing) { f.input.value = value === null ? DASH : Math.round(value) + e.unit; }
    f.step.root.classList.toggle("wait", f.wanted !== null);
    f.input.disabled = !e.available;
    f.step.minus.disabled = !e.available || (value !== null && value <= e.min);
    f.step.plus.disabled = !e.available || (value !== null && value >= e.max);
  }

  function showMore(doc) {
    var known = !!doc && typeof doc === "object";
    var box = $("more");
    var seen = {};
    (known && Array.isArray(doc.numbers) ? doc.numbers : []).forEach(function (entry) {
      var f = more.fields[entry.key];
      if (!f) {
        f = more.fields[entry.key] = numberField(entry.key);
        box.insertBefore(f.root, more.bed ? more.bed.parentNode : null);
      }
      seen[entry.key] = true;
      f.entry = entry;
      showNumber(f);
    });
    Object.keys(more.fields).forEach(function (key) {
      if (!seen[key]) {
        window.clearTimeout(more.fields[key].timer);
        box.removeChild(more.fields[key].root);
        delete more.fields[key];
      }
    });
    if (known && doc.bed && !more.bed) {
      var cell = el("div", "f");
      cell.appendChild(el("span", "", "Bed"));
      more.bed = button("", "Bed is clear");
      more.bed.addEventListener("click", function () {
        sure(more.bed, "Is the bed empty?", "Bed is clear", "api/anycubic/bed_clear");
      });
      cell.appendChild(more.bed);
      box.appendChild(cell);
    }
    if (more.bed) { more.bed.parentNode.hidden = !(known && doc.bed); }
    more.bedClear = known && !!doc.bed && doc.bed.available === true;
    more.again = known && doc.again === true;
    box.hidden = !known;
    text("cool", known && typeof doc.note === "string" ? doc.note : "");
    $("cool").hidden = !$("cool").textContent;
    text("filament", known && typeof doc.filament === "string" ? doc.filament : "");
    $("filament-box").hidden = !$("filament").textContent;
  }

  function showStatus(doc) {
    /* Without a status the look stays; without one so far, the default: the buttons must show. */
    if (doc || !look) { setLook(doc && doc.look); }
    showSpeed(doc && doc.speed);
    var light = doc && doc.light;
    var available = !!(light && light.available === true);
    lightOn = available && typeof light.on === "boolean" ? light.on : null;
    var lamp = $("light");
    lamp.hidden = !available;
    lamp.setAttribute("aria-pressed", lightOn ? "true" : "false");
    var list = doc && Array.isArray(doc.ace) ? doc.ace : [];
    var seen = {};
    var box = $("aces");
    list.forEach(function (entry) {
      if (!entry || typeof entry !== "object" || typeof entry.id !== "number") { return; }
      var key = String(entry.id);
      if (seen[key]) { return; }
      seen[key] = true;
      if (!aces[key]) {
        aces[key] = aceCard(entry.id);
        box.appendChild(aces[key].root);
      }
      showAce(aces[key], entry);
    });
    Object.keys(aces).forEach(function (key) {
      if (!seen[key]) {
        box.removeChild(aces[key].root);
        delete aces[key];
      }
    });
    box.hidden = !Object.keys(aces).length;
    showMore(doc && doc.more);
  }

  function start() {
    poll();
    timers.push(window.setInterval(poll, POLL_MS));
    timers.push(window.setInterval(camera, CAMERA_MS));
  }

