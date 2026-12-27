/* The dashboard card "Anycubic Printer": the printer page's view (view.html, view.css, view.js,
   drawing.js) in a card of its own. Put together by card.py, which adds them where they are
   named here. It asks Home Assistant over the connection the dashboard already has, and every
   button is an action on one of the printer's entities, with the rights of the user. */
(function () {
  "use strict";
  var TAG = "anycubic-printer-card";
  var CSS = __CARD_CSS__;
  var HTML = __CARD_HTML__;
  var LOOK_NAMES = { mountain: "Mountain", dials: "Dials", basic: "Basic" };
  var OFF = "This control is not available right now.";
  var NOT_ALLOWED = "Your Home Assistant user may not do this.";

  function drawing(root, host) {
__DRAWING_JS__  }

  function view(root, host, call) {
    var NO_KEY = OFF;
__VIEW_JS__
    return {
      start: start,
      poll: poll,
      end: function () {
        stopped = true;
        while (timers.length) { window.clearInterval(timers.pop()); }
        /* Without its address the picture stops: the stream ends with the card. */
        $("cam").removeAttribute("src");
      }
    };
  }

  /* In a shadow root @font-face does nothing: the font is given to the document, once. */
  var fontsAdded = false;
  function addFonts() {
    if (fontsAdded || !document.fonts || !window.FontFace) { return; }
    fontsAdded = true;
    [["600", "__FONT_600__"], ["800", "__FONT_800__"]].forEach(function (one) {
      document.fonts.add(new window.FontFace("Barlow Condensed", "url(" + one[1] + ")", { weight: one[0] }));
    });
  }

  /* An answer in the shape view.js reads: a document, or a refusal in words. */
  function answer(status, value) {
    return {
      status: status,
      ok: status < 300,
      headers: { get: function () { return "text/plain"; } },
      text: function () { return Promise.resolve(String(value)); },
      json: function () { return Promise.resolve(value); }
    };
  }

  /* Home Assistant's own refusal has a code and a message. Anything else: it did not answer. */
  function refused(error) {
    if (!error || typeof error.message !== "string" || typeof error.code !== "string") { throw error; }
    return error.code === "unauthorized" && !/ /.test(error.message)
      ? answer(403, NOT_ALLOWED) : answer(409, error.message || OFF);
  }

  class AnycubicPrinterCard extends HTMLElement {
    static getStubConfig() { return {}; }

    static getConfigForm() {
      return {
        schema: [
          { name: "device", selector: { device: { filter: { integration: "anycubic" } } } },
          { name: "look", selector: { select: { mode: "dropdown", options: Object.keys(LOOK_NAMES).map(
            function (name) { return { value: name, label: LOOK_NAMES[name] }; }) } } }
        ],
        computeLabel: function (field) { return field.name === "device" ? "Printer" : "Look to start with"; }
      };
    }

    setConfig(config) {
      if (config.look && !Object.keys(LOOK_NAMES).includes(config.look)) {
        throw new Error("The look must be mountain, dials or basic.");
      }
      if (config.device !== undefined && config.device !== null && typeof config.device !== "string") {
        throw new Error("The device must be the id of one printer.");
      }
      var other = this._config && this._config.device !== config.device;
      this._config = config;
      if (other) { this._end(); }
      this._begin();
      if (this._view) { this._view.poll(); }
    }

    set hass(hass) {
      this._hass = hass;
      this._begin();
      this._shade();
    }

    /* Dark as the dashboard is, which follows the computer unless its user chose otherwise. */
    _shade() {
      var host = this._view && this.shadowRoot.querySelector("anycubic-view");
      if (host) { host.classList.toggle("dark", !!(this._hass.themes && this._hass.themes.darkMode)); }
    }

    getCardSize() { return 14; }
    getGridOptions() { return { columns: "full", min_columns: 6, rows: "auto" }; }

    connectedCallback() { this._begin(); }

    /* A dashboard moves its cards about: only one that stays away is taken apart. */
    disconnectedCallback() {
      var card = this;
      Promise.resolve().then(function () { if (!card.isConnected) { card._end(); } });
    }

    _begin() {
      if (this._view || !this._config || !this._hass || !this.isConnected) { return; }
      addFonts();
      var root = this.shadowRoot || this.attachShadow({ mode: "open" });
      var style = document.createElement("style");
      var host = document.createElement("anycubic-view");
      style.textContent = CSS;
      host.innerHTML = HTML;
      root.replaceChildren(style, host);
      this._doc = null;
      drawing(root, host);
      this._view = view(root, host, this._call.bind(this));
      this._shade();
      this._view.start();
    }

    _end() {
      if (!this._view) { return; }
      this._view.end();
      this._view = null;
      this.shadowRoot.replaceChildren();
    }

    /* Each phone and computer has its own look. One chosen in the card's settings since then
       counts again. */
    _lookKey() { return TAG + ":" + (this._config.device || ""); }
    _look() {
      var first = this._config.look || "mountain", kept = "";
      try { kept = window.localStorage.getItem(this._lookKey()) || ""; } catch (error) { /* none kept */ }
      kept = kept.split(" ");
      return this._chosen || (LOOK_NAMES[kept[0]] && kept[1] === first ? kept[0] : first);
    }
    _setLook(look) {
      try {
        window.localStorage.setItem(this._lookKey(), look + " " + (this._config.look || "mountain"));
        this._chosen = null;
      } catch (error) { this._chosen = look; }
    }

    /* What view.js asks for, by the paths of the printer page's API. */
    _call(path, options) {
      if (options) { return this._act(path, options.body); }
      var card = this, doc = this._doc;
      if (path === "api/job") {
        var ask = { type: "anycubic/card" };
        if (this._config.device) { ask.device_id = this._config.device; }
        return this._hass.callWS(ask).then(function (found) {
          card._doc = found;
          return answer(200, found.job);
        }, refused);
      }
      if (!doc) { return Promise.resolve(answer(409, OFF)); }
      if (path === "api/printer") {
        return Promise.resolve(doc.printer ? answer(200, doc.printer) : answer(409, OFF));
      }
      if (path === "api/anycubic/camera") { return Promise.resolve(answer(200, doc.camera)); }
      doc.status.look = this._look();
      if (!doc.entities.chamber_light) { doc.status.light = { available: false, on: null }; }
      return Promise.resolve(answer(200, doc.status));
    }

    _act(path, body) {
      var doc = this._doc, box;
      if (path === "api/anycubic/look") {
        this._setLook(body.look);
        return Promise.resolve(answer(204, ""));
      }
      if (!doc) { return Promise.resolve(answer(409, OFF)); }
      var own = doc.entities;
      box = doc.boxes[String(body.box)] || {};
      switch (path) {
        case "api/job":
          return this._do("button", "press", own[body.command === "cancel" ? "stop" : body.action]);
        case "api/anycubic/print_again": return this._do("button", "press", own.print_again);
        case "api/anycubic/bed_clear": return this._do("button", "press", own.bed_clear);
        case "api/anycubic/light":
          return this._do("light", body.on ? "turn_on" : "turn_off", own.chamber_light);
        case "api/anycubic/speed":
          return this._do("select", "select_option", own.speed_mode, { option: body.mode });
        case "api/anycubic/number":
          return this._do("number", "set_value", own[body.key], { value: body.value });
        case "api/anycubic/ace/auto_feed":
          return this._do("switch", body.on ? "turn_on" : "turn_off", box.auto_feed);
        case "api/anycubic/ace/drying":
          if (body.action === "stop") { return this._do("switch", "turn_off", box.drying); }
          if (body.action === "add") {
            return this._do("anycubic", "add_drying_time", box.drying, { minutes: body.minutes });
          }
          return this._do("anycubic", "start_drying", box.drying, { temperature: body.temp, minutes: body.minutes });
      }
      return Promise.resolve(answer(404, OFF));
    }

    /* Home Assistant passes over an entity that is unavailable without a word: said here. */
    _do(domain, action, entity, data) {
      var state = entity && this._hass.states[entity];
      if (!state || state.state === "unavailable") { return Promise.resolve(answer(409, OFF)); }
      return this._hass.callService(domain, action, data || {}, { entity_id: entity }, false)
        .then(function () { return answer(204, ""); }, refused);
    }
  }

  /* While it starts, Home Assistant puts a registry of its own in the place of the browser's
     (window.customElements): a card registered before that is one its dashboards never find.
     So this waits for its app, and asks for the registry only then. hc-main: on a cast screen. */
  Promise.race(["home-assistant", "hc-main"].map(function (app) {
    return window.customElements.whenDefined(app);
  })).then(function () {
    if (!window.customElements.get(TAG)) { window.customElements.define("anycubic-printer-card", AnycubicPrinterCard); }
  });
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: TAG,
    name: "Anycubic Printer",
    description: "Your printer, live: video, progress, temperatures, speed, fans and the ACE, in three looks.",
    documentationURL: "https://github.com/chrisfore/anycubic_ha_local"
  });
}());
